"""Speech recognition must never exhaust the computer's memory."""
import os
from pathlib import Path
import struct
import tempfile
import types
import unittest
from unittest.mock import patch
import wave

from app import engine, memory

GB = 1024 ** 3


def write_wav(path, samples, rate=16000):
    with wave.open(str(path), 'wb') as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(rate)
        out.writeframes(samples)


class GuardTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.model = Path(self.folder.name)
        with (self.model / 'model.bin').open('wb') as out:
            out.truncate(GB)          # sparse: takes no space

    def test_model_size_is_read_from_the_file(self):
        self.assertEqual(memory.model_bytes(self.model), GB + memory.MODEL_OVERHEAD)
        self.assertEqual(memory.model_bytes(self.model / 'missing'), 0)
        self.assertEqual(memory.model_bytes(None), 0)

    def test_enough_memory_starts_at_once(self):
        with patch.object(memory, 'available_bytes', return_value=8 * GB):
            memory.wait_for_model(self.model, self.fail, sleep=self.fail)

    def test_waits_until_memory_is_free(self):
        free, messages = iter([GB // 2, GB // 2, 4 * GB]), []
        with patch.object(memory, 'available_bytes', side_effect=lambda: next(free)):
            memory.wait_for_model(self.model, lambda **f: messages.append(f['message']), sleep=lambda s: None)
        self.assertEqual(len(messages), 2)
        self.assertIn('Bellek bekleniyor', messages[0])

    def test_refuses_instead_of_crashing_the_desktop(self):
        with patch.object(memory, 'available_bytes', return_value=GB // 2):
            with self.assertRaises(memory.NotEnoughMemory) as caught:
                memory.wait_for_model(self.model, lambda **f: None, wait=6, sleep=lambda s: None)
        self.assertIn('Bellek yetersiz', str(caught.exception))
        self.assertIn('0,5 GB', str(caught.exception))

    def test_unknown_memory_never_blocks(self):
        with patch.object(memory, 'available_bytes', return_value=None):
            memory.wait_for_model(self.model, self.fail, sleep=self.fail)
        with patch.object(memory, 'MEMINFO', self.model / 'nothing'):
            self.assertIsNone(memory.available_bytes())

    def test_kill_by_the_system_is_explained(self):
        self.assertIn('Bellek dolduğu', memory.killed_message(-9))
        self.assertIn('kod 3', memory.killed_message(3))

    def test_both_devices_are_guarded_and_no_memory_error_never_falls_back(self):
        calls = []
        with patch.object(engine, 'speech_device', return_value=('cuda', 'int8_float16')), \
                patch.object(engine, '_load_model', side_effect=lambda *a: calls.append(a[1]) or object()), \
                patch.object(memory, 'wait_for_model', side_effect=memory.NotEnoughMemory('dolu')):
            with self.assertRaises(memory.NotEnoughMemory):
                engine._recognise(self.model, lambda model: None, lambda **f: None)
        self.assertEqual(calls, [])


class BlockTests(unittest.TestCase):
    def blocks(self, samples, **sizes):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'prepared.wav'
            write_wav(path, samples)
            with patch.multiple(engine, **sizes):
                return [(offset, len(data)) for offset, data in engine._audio_blocks(path)]

    def test_short_audio_is_one_block(self):
        self.assertEqual(self.blocks(b"\1\0" * 16000, BLOCK_SECONDS=600), [(0.0, 16000)])

    def test_long_audio_is_cut_in_silence_and_loses_nothing(self):
        # 20 s of tone with silence at 9–10 s; blocks of 10 s must be cut inside that silence.
        import numpy as np
        tone = (np.sin(np.arange(20 * 16000) * 0.3) * 12000).astype('<i2')
        tone[9 * 16000:10 * 16000] = 0
        found = self.blocks(tone.tobytes(), BLOCK_SECONDS=10, CUT_WINDOW_SECONDS=5)
        self.assertEqual(found[0][0], 0.0)
        self.assertEqual(sum(length for _, length in found), 20 * 16000)
        self.assertTrue(9 <= found[1][0] <= 10, found)

    def test_no_tiny_last_block(self):
        found = self.blocks(b'\1\0' * (12 * 16000), BLOCK_SECONDS=10)
        self.assertEqual(found, [(0.0, 12 * 16000)])

    def test_segments_carry_the_time_of_the_whole_recording(self):
        word = types.SimpleNamespace(start=1.0, end=1.5, word=' a', probability=0.9)
        segment = types.SimpleNamespace(id=7, start=1.0, end=2.0, text=' a ', words=[word], avg_logprob=-0.1,
                                        no_speech_prob=0.0)
        item = engine._segment(segment, 600.0, 42)
        self.assertEqual((item['id'], item['start'], item['end'], item['text']), (42, 601.0, 602.0, 'a'))
        self.assertEqual(item['words'][0]['start'], 601.0)
        self.assertEqual(engine._segment(segment)['id'], 7)


if __name__ == '__main__':
    unittest.main()
