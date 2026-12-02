"""Engine contracts and real FFmpeg conversion; no model download required."""
import math
from pathlib import Path
import shutil
import struct
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import wave

from app.engine import (
    JobCancelled, _download, _extract_audio, _audio_blocks, _perform, _segment, run_job, validate_options, validate_url,
)


class EngineTests(unittest.TestCase):
    def test_pcm_reader_uses_real_samples_without_pyav_metadata_api(self):
        import numpy as np
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'prepared.wav'
            values = [-32768, -16384, 0, 16384, 32767]
            with wave.open(str(path), 'wb') as out:
                out.setnchannels(1)
                out.setsampwidth(2)
                out.setframerate(16000)
                out.writeframes(struct.pack('<5h', *values))
            with patch('av.open', side_effect=TypeError('metadata_errors unsupported')) as pyav:
                [(offset, samples)] = _audio_blocks(path)
            pyav.assert_not_called()
            self.assertEqual(offset, 0.0)
            self.assertEqual(samples.dtype, np.float32)
            np.testing.assert_allclose(samples, np.array(values, dtype=np.float32) / 32768)

    def test_pcm_reader_rejects_truncated_and_unprepared_audio(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'prepared.wav'
            with wave.open(str(path), 'wb') as out:
                out.setnchannels(1)
                out.setsampwidth(2)
                out.setframerate(16000)
                out.writeframes(b'\0' * 100)
            path.write_bytes(path.read_bytes()[:-10])
            with self.assertRaisesRegex(RuntimeError, 'eksik'):
                list(_audio_blocks(path))
            with wave.open(str(path), 'wb') as out:
                out.setnchannels(2)
                out.setsampwidth(2)
                out.setframerate(8000)
                out.writeframes(b'\0' * 100)
            with self.assertRaisesRegex(RuntimeError, 'PCM'):
                list(_audio_blocks(path))
    def test_url_rejects_local_protocol_and_embedded_credentials(self):
        for url in ("file:///etc/passwd", "ftp://host/media", "javascript:alert(1)",
                    "https://user:password@example.org/video", "https://", "https://host:bad/video"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                validate_url(url)
        self.assertEqual(validate_url(" https://example.org/a?token=123 "),
                         "https://example.org/a?token=123")

    def test_options_reject_unsupported_model_and_browser(self):
        self.assertEqual(validate_options({})["model"], "small")
        for options in ({"model": "../../custom"}, {"browser": "shell"},
                        {"language": "invalid"}, {"hotwords": "x" * 2001}):
            with self.subTest(options=options), self.assertRaises(ValueError):
                validate_options(options)

    def test_cancelled_job_does_not_start_worker(self):
        with self.assertRaises(JobCancelled):
            run_job({}, Path("/nonexistent"), lambda **fields: None, lambda: True)

    def test_uncertainty_is_preserved_without_discarding_speech(self):
        segment = SimpleNamespace(id=2, start=0.1, end=1.2, text=" fizik ",
                                  avg_logprob=-0.1, no_speech_prob=0.01,
                                  words=[SimpleNamespace(start=0.1, end=1.2, word=" fizik", probability=0.3)])
        result = _segment(segment)
        self.assertTrue(result["uncertain"])
        self.assertEqual(result["text"], "fizik")
        self.assertEqual(result["words"][0]["probability"], 0.3)

    def test_download_only_never_loads_speech_model(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict("sys.modules", {"faster_whisper": None}):
            directory = Path(folder)
            source = directory / "lesson.opus"
            source.write_bytes(b"already downloaded media")
            updates = []
            result = _perform({"source_type": "file", "source_path": str(source),
                               "options": {"action": "download"}}, directory,
                              lambda **fields: updates.append(fields))
            self.assertEqual(result["segments"], [])
            self.assertIsNone(result["model"])
            self.assertEqual(result["source_filename"], "lesson.opus")
            self.assertTrue(result["media_download_available"])
            self.assertFalse((directory / "audio.wav").exists())

    def test_retry_reuses_prepared_audio_and_only_loads_verified_local_model(self):
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder)
            audio = directory / 'audio.wav'
            with wave.open(str(audio), 'wb') as output:
                output.setnchannels(1)
                output.setsampwidth(2)
                output.setframerate(16000)
                output.writeframes(b'\0' * 32000)
            updates = []
            model_args = []
            class LocalModel:
                def __init__(self, path, **kwargs):
                    model_args.append((path, kwargs))
                def transcribe(self, path, **kwargs):
                    import numpy as np
                    if not isinstance(path, np.ndarray) or path.dtype != np.float32:
                        raise AssertionError('Prepared audio must bypass the incompatible file decoder')
                    return iter([]), SimpleNamespace(language='tr')
            def ready(name, cache, update):
                update(status='loading_model', download={'phase': 'model', 'percent': 50})
                return '/verified/local/snapshot'
            with patch('app.engine._download') as remote, patch('app.engine._extract_audio') as convert, \
                 patch('app.model_download.ensure_model', side_effect=ready), \
                 patch.dict('sys.modules', {'faster_whisper': SimpleNamespace(WhisperModel=LocalModel)}):
                result = _perform({'source_type': 'url', 'url': 'https://example.org/lesson',
                                   'resume_source_path': str(audio), 'options': {}}, directory,
                                  lambda **fields: updates.append(fields))
            remote.assert_not_called()
            convert.assert_not_called()
            self.assertEqual(result['duration'], 1)
            self.assertEqual(model_args[0][0], '/verified/local/snapshot')
            self.assertTrue(model_args[0][1]['local_files_only'])
            self.assertTrue(any(x.get('progress') == 34 for x in updates))

    def test_wrapper_download_retries_generic_and_returns_completed_file(self):
        captured = {}
        calls = []

        class Downloader:
            def __init__(self, config):
                captured.update(config)

            def __enter__(self):
                return self

            def __exit__(self, *args):
                pass

            def extract_info(self, url, **kwargs):
                calls.append((url, kwargs))
                if not kwargs["force_generic_extractor"]:
                    raise RuntimeError("unsupported site extractor")
                path = Path(captured["outtmpl"].replace("%(ext)s", "opus"))
                path.write_bytes(b"downloaded audio fixture")
                return {"title": "Lecture", "ext": "opus", "filepath": str(path)}

            def prepare_filename(self, metadata):
                return metadata["filepath"]

        with tempfile.TemporaryDirectory() as temp, patch.dict("sys.modules", {"yt_dlp": SimpleNamespace(YoutubeDL=Downloader)}):
            wrapper = "https://ubys.example/record?url=https%3A%2F%2Fmedia.example%2Flesson.opus"
            source, title = _download(wrapper, Path(temp), validate_options({"action": "both"}), lambda **fields: None)
            self.assertTrue(source.is_file())
            self.assertEqual(source.name, "source.opus")
            self.assertEqual(title, "Lecture")
            self.assertEqual(captured["http_headers"]["Referer"], wrapper)
            self.assertNotIn("cookiesfrombrowser", captured)
            self.assertEqual(len(calls), 2)
            self.assertEqual(calls[1][0], "https://media.example/lesson.opus")

    @unittest.skipUnless(shutil.which("ffmpeg"), "FFmpeg required")
    def test_actual_conversion_is_playable_16khz_mono(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "input with spaces.wav"
            output = Path(folder) / "audio.wav"
            samples = b"".join(struct.pack("<hh", int(10000 * math.sin(i * 2 * math.pi * 440 / 8000)), 0)
                               for i in range(8000))
            with wave.open(str(source), "wb") as audio:
                audio.setnchannels(2)
                audio.setsampwidth(2)
                audio.setframerate(8000)
                audio.writeframes(samples)
            duration = _extract_audio(source, output, lambda: False)
            self.assertAlmostEqual(duration, 1, places=2)
            with wave.open(str(output), "rb") as audio:
                self.assertEqual(audio.getnchannels(), 1)
                self.assertEqual(audio.getframerate(), 16000)

    @unittest.skipUnless(shutil.which("ffmpeg"), "FFmpeg required")
    def test_invalid_media_produces_actionable_failure(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "invalid.mp4"
            source.write_text("not media")
            with self.assertRaisesRegex(RuntimeError, "Ses çözümlenemedi"):
                _extract_audio(source, Path(folder) / "audio.wav", lambda: False)


class SpeechDeviceTests(unittest.TestCase):
    def test_card_only_when_usable_and_cpu_when_it_fails(self):
        from app import engine
        fake = SimpleNamespace(get_cuda_device_count=lambda: 1, get_supported_compute_types=lambda d: {'int8', 'int8_float16'})
        with patch.dict('sys.modules', {'ctranslate2': fake}), patch.dict('os.environ', {'MULTITOOL_CPU': ''}):
            with patch.object(engine, '_cuda_libraries', return_value=None):
                self.assertEqual(engine.speech_device(), ('cpu', 'int8'), 'card without its libraries')
            with patch.object(engine, '_cuda_libraries', return_value=[]), patch.object(engine.os, 'name', 'posix'):
                self.assertEqual(engine.speech_device(), ('cuda', 'int8_float16'))
        used = []

        def load(path, device, compute):
            used.append(device)
            return device

        def transcribe(model):
            if model == 'cuda':
                raise RuntimeError('CUDA out of memory')
            return 'metin'
        with patch.object(engine, 'speech_device', return_value=('cuda', 'int8_float16')), \
                patch.object(engine, '_load_model', side_effect=load):
            self.assertEqual(engine._recognise('m', transcribe, lambda **f: None), ('metin', 'cpu'))
            self.assertEqual(used, ['cuda', 'cpu'])
            self.assertEqual(engine._recognise('m', lambda model: 'ok', lambda **f: None), ('ok', 'cuda'))


if __name__ == "__main__":
    unittest.main()
