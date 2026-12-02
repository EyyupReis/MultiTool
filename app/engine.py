"""Local speech recognition worker. No audio is sent to a transcription service."""
from __future__ import annotations

import gc
import multiprocessing as mp
import os
from pathlib import Path
import queue
import shutil
import subprocess
import time
from typing import Callable, Iterator
from datetime import datetime, timezone
import wave

from . import memory
from .paths import model_directory
from .sources import BROWSERS, cookies_from_browser, normalize_source, validate_url
from .media import (AUDIO_FORMATS, VIDEO_FORMATS, FORMAT_ID, catalog_from_metadata,
                    downloader_options, export_audio, resolve_catalog, source_attempts)


MODELS = {"tiny", "small", "medium", "large-v3", "turbo"}
LANGUAGES = {"tr", "en", "auto"}


class JobCancelled(Exception):
    """Raised when the user cancels a running job."""


def validate_options(options: dict | None) -> dict:
    result = {"model": "small", "language": "tr", "hotwords": "", "browser": "none",
              "browser_profile": "", "action": "transcribe", "download_kind": "audio", "source_page": "",
              "audio_format": "auto", "video_height": 0, "video_format": "auto", "format_id": "",
              "connections": 4, "transcription_profile": "lecture"}
    result.update(options or {})
    for field, allowed in (("model", MODELS), ("language", LANGUAGES), ("browser", BROWSERS),
                           ("action", {"transcribe", "download", "both", "inspect"}),
                           ("download_kind", {"audio", "video"}), ("audio_format", AUDIO_FORMATS),
                           ("video_format", VIDEO_FORMATS), ("transcription_profile", {"verbatim", "lecture"})):
        if not isinstance(result[field], str) or result[field] not in allowed:
            raise ValueError(f"Geçersiz {field} seçimi.")
    for field, minimum, maximum in (("video_height", 0, 8640), ("connections", 1, 8)):
        if type(result[field]) is not int or not minimum <= result[field] <= maximum:
            raise ValueError(f"Geçersiz {field} seçimi.")
    if not isinstance(result["format_id"], str) or (result["format_id"] and not FORMAT_ID.fullmatch(result["format_id"])):
        raise ValueError("Geçersiz kaynak biçimi kimliği.")
    if not isinstance(result["hotwords"], str) or len(result["hotwords"]) > 2000:
        raise ValueError("Terim listesi en fazla 2000 karakter olabilir.")
    if not isinstance(result["browser_profile"], str) or len(result["browser_profile"]) > 4096 or any(
        c in result["browser_profile"] for c in "\r\n\x00"
    ):
        raise ValueError("Geçersiz tarayıcı profili.")
    if result["source_page"]:
        result["source_page"] = validate_url(result["source_page"])
    return result


def _check_cancel(cancelled: Callable[[], bool]) -> None:
    if cancelled():
        raise JobCancelled("İşlem iptal edildi.")


def _extract_audio(source: Path, destination: Path, cancelled: Callable[[], bool]) -> float:
    executable = shutil.which("ffmpeg")
    if not executable:
        raise RuntimeError("FFmpeg bulunamadı. Arch Linux: sudo pacman -S ffmpeg")
    _check_cancel(cancelled)
    # File paths are passed as arguments; names cannot become shell commands.
    with destination.with_suffix(".ffmpeg.log").open("w+") as log:
        process = subprocess.Popen(
            [executable, "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
             "-i", str(source.resolve()), "-map", "0:a:0", "-vn", "-ac", "1",
             "-ar", "16000", "-c:a", "pcm_s16le", str(destination.resolve())],
            stdout=subprocess.DEVNULL, stderr=log,
        )
        try:
            while process.poll() is None:
                _check_cancel(cancelled)
                time.sleep(0.15)
            if process.returncode:
                log.seek(0)
                detail = log.read()[-1200:].strip()
                raise RuntimeError("Ses çözümlenemedi. Dosya bozuk, korumalı veya ses izi içermiyor olabilir. " + detail)
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
    destination.with_suffix(".ffmpeg.log").unlink(missing_ok=True)
    with wave.open(str(destination), "rb") as audio:
        duration = audio.getnframes() / audio.getframerate()
    if duration <= 0:
        raise RuntimeError("Dosyada işlenebilir ses bulunamadı.")
    return duration


RATE = 16000
# The spectrogram of a whole recording needs ~1.5 GB per hour: long ones are recognised in
# blocks, cut at the quietest moment near the end of each block (never inside a word).
BLOCK_SECONDS = 600
CUT_WINDOW_SECONDS = 45


def _quietest_cut(samples) -> int:
    """Sample index of the quietest 0.5 s in the last ``CUT_WINDOW_SECONDS`` of a block."""
    import numpy as np

    step = RATE // 10
    start = max(0, len(samples) - CUT_WINDOW_SECONDS * RATE)
    tail = samples[start:start + (len(samples) - start) // step * step].astype(np.float32)
    energy = np.square(tail.reshape(-1, step)).mean(axis=1)
    if len(energy) < 5:
        return len(samples)
    smooth = np.convolve(energy, np.ones(5), mode='valid')
    return start + (int(smooth.argmin()) * step + 5 * step // 2)


def _audio_blocks(path: Path) -> Iterator[tuple[float, object]]:
    """``(offset seconds, float32 samples)`` of our normalized WAV, a block at a time.

    Read directly: avoids a second decoder and its API drift.
    """
    import numpy as np

    with wave.open(str(path), 'rb') as audio:
        if (audio.getnchannels(), audio.getsampwidth(), audio.getframerate(), audio.getcomptype()) != (1, 2, RATE, 'NONE'):
            raise RuntimeError('Hazırlanan ses 16 kHz mono PCM değil. Kaynak dosyayı yeniden ekle.')
        frames = audio.getnframes()
        if not frames:
            raise RuntimeError('Hazırlanan ses kaydı boş veya eksik. Kaynak dosyayı yeniden ekle.')
        position, block = 0, BLOCK_SECONDS * RATE
        while position < frames:
            left = frames - position
            count = left if left <= block * 5 // 4 else block      # no tiny last block
            audio.setpos(position)
            raw = audio.readframes(count)
            if len(raw) != count * 2:
                raise RuntimeError('Hazırlanan ses kaydı boş veya eksik. Kaynak dosyayı yeniden ekle.')
            pcm = np.frombuffer(raw, dtype='<i2')
            if count < left:
                pcm = pcm[:_quietest_cut(pcm)]
            samples = pcm.astype(np.float32)
            samples /= 32768.0
            yield position / RATE, samples
            position += len(pcm)


class _DownloadLogger:
    # yt-dlp messages can contain signed URLs and account identifiers.
    def debug(self, message):
        pass

    info = debug
    warning = debug
    error = debug


def _download(url: str, folder: Path, options: dict, update: Callable,
              headers: dict | None = None) -> tuple[Path, str]:
    from yt_dlp import YoutubeDL

    resolved, attempts = source_attempts(url, options)
    download_only = options["action"] == "download"
    video = options["download_kind"] == "video" and options["action"] in {"download", "both"}
    staging = folder / "_source"
    staging.mkdir(exist_ok=True)

    transfer = {"phase": "media", "state": "downloading", "downloaded_bytes": 0,
                "total_bytes": None, "speed_bps": 0, "eta_seconds": None,
                "percent": None, "attempt": 0, "last_activity_at": None}
    last_emit = [0.0]

    def report(state="downloading", message=None, force=False):
        if not force and time.monotonic() - last_emit[0] < 1:
            return
        last_emit[0] = time.monotonic()
        transfer["state"] = state
        update(download=transfer.copy(), status="waiting_network" if state == "waiting_network" else "downloading",
               message=message or ("Video indiriliyor…" if video else "Kaynak ses indiriliyor…"))

    def progress(event):
        if event.get("status") in {"downloading", "finished"}:
            total = event.get("total_bytes") or event.get("total_bytes_estimate")
            downloaded = int(event.get("downloaded_bytes") or 0)
            transfer.update(downloaded_bytes=downloaded, total_bytes=total,
                            speed_bps=max(0, event.get("speed") or 0),
                            eta_seconds=event.get("eta"),
                            percent=min(100, downloaded * 100 / total) if total else None,
                            total_is_estimate=not bool(event.get("total_bytes")) and bool(total),
                            last_activity_at=datetime.now(timezone.utc).isoformat())
            ratio = min(1, downloaded / total) if total else 0
            if time.monotonic() - last_emit[0] >= 1 or event.get("status") == "finished":
                update(progress=round(2 + ratio * (93 if download_only else 16), 1))
                report(force=True)

    def candidate_config(proxy: str | None, outtmpl: str) -> dict:
        # The proxy comes from the automatic route (system proxy / VPN / direct).
        config = downloader_options(options, resolved, video=video, proxy=network.ytdlp_proxy(proxy))
        if headers:
            # Cookie / User-Agent / Referer handed over by the browser extension.
            from .downloads.media_task import http_headers
            config["http_headers"] = {**config.get("http_headers", {}), **http_headers(headers)}
        config.update(outtmpl=outtmpl, progress_hooks=[progress])
        return config

    from . import network
    from .transfer import is_network_error
    transfer["connection_limit"] = options["connections"]
    last_error = None
    try:
        for index, (candidate_url, generic) in enumerate(attempts):
            candidate_staging = staging / f"attempt-{index}"
            candidate_staging.mkdir(exist_ok=True)
            outtmpl = str(candidate_staging / "source.%(ext)s")
            try:
                if index:
                    update(status="downloading", progress=2, message="Alternatif medya kaynağı deneniyor…")
                retry_count = 0
                extracted = False
                while not extracted:
                    route, proxy = network.route_for(candidate_url)
                    # One downloader per route; a VPN switch while waiting rebuilds it with the new proxy.
                    with YoutubeDL(candidate_config(proxy, outtmpl)) as downloader:
                        # Preserve partial files on transport failures; yt-dlp resumes where supported.
                        while True:
                            try:
                                report(force=True)
                                metadata = downloader.extract_info(candidate_url, download=True,
                                                                   force_generic_extractor=generic)
                                extracted = True
                                break
                            except Exception as network_error:
                                if not is_network_error(network_error):
                                    raise
                                network.report_failure(route)
                                retry_count += 1
                                transfer.update(attempt=retry_count, speed_bps=0, eta_seconds=None)
                                delay = min(30, 2 ** min(retry_count, 5))
                                for remaining in range(delay, 0, -1):
                                    report("waiting_network", f"Bağlantı kesildi veya medya sunucusuna ulaşılamıyor. {remaining} sn sonra otomatik yeniden denenecek; alınan veri korunuyor.", force=True)
                                    time.sleep(1)
                                route, new_proxy = network.route_for(candidate_url)
                                if new_proxy != proxy:
                                    break
                        if not extracted:
                            continue
                        if not metadata or metadata.get("_type") in {"playlist", "multi_video"}:
                            raise ValueError("Tek bir video veya ses bağlantısı kullanın.")
                        requested = metadata.get("requested_downloads") or []
                        candidates = [metadata.get("filepath"), downloader.prepare_filename(metadata)]
                        candidates.extend(item.get("filepath") for item in requested)
                        candidates.extend(str(path) for path in candidate_staging.glob("source.*")
                                          if path.suffix.lower() not in {".part", ".ytdl", ".json", ".temp", ".aria2"})
                        path = next((Path(value) for value in candidates if value and Path(value).is_file()
                                     and Path(value).resolve().parent == candidate_staging.resolve()), None)
                        if path is None:
                            raise RuntimeError("İndirilen medya dosyası bulunamadı.")
                        destination = folder / ("source" + path.suffix)
                        shutil.move(str(path), str(destination))
                        title = str(metadata.get("title") or "Bağlantı kaydı")[:300]
                        source_catalog = catalog_from_metadata(metadata, bbb_component=resolved["kind"] == "bigbluebutton" and index >= 2)
                        if source_catalog["source_note"]:
                            update(source_note=source_catalog["source_note"])
                        if resolved["kind"] == "bigbluebutton" and index >= 2:
                            title = "Ders kaydı · " + title
                        saved_size = destination.stat().st_size
                        transfer.update(state="complete", downloaded_bytes=saved_size, total_bytes=saved_size,
                                        total_is_estimate=False, speed_bps=0, eta_seconds=0, percent=100)
                        update(download=transfer.copy())
                        shutil.rmtree(staging, ignore_errors=True)
                        return destination, title
            except Exception as exc:
                last_error = exc
        raise last_error or RuntimeError("Medya kaynağı bulunamadı.")
    except Exception as exc:
        raise RuntimeError(
            "Bağlantı alınamadı. Site kaynağı, genel medya ayrıştırıcısı ve varsa ders kaydı bileşenleri denendi. "
            "Giriş isteyen kayıtlarda doğru tarayıcı/profili seçin veya tarayıcı uzantısıyla oynayan medyayı gönderin. "
            "DRM koruması ve siteye özel erişim engelleri desteklenmez. "
            f"({type(exc).__name__})"
        ) from exc


def _segment(segment, offset: float = 0.0, number: int | None = None) -> dict:
    words = [
        {"start": round(float(word.start) + offset, 3), "end": round(float(word.end) + offset, 3),
         "word": word.word, "probability": round(float(word.probability), 4)}
        for word in (segment.words or [])
    ]
    uncertain = (
        segment.avg_logprob < -0.8 or segment.no_speech_prob > 0.6
        or any(word["probability"] < 0.5 for word in words)
    )
    return {"id": int(segment.id) if number is None else number, "start": round(float(segment.start) + offset, 3),
            "end": round(float(segment.end) + offset, 3), "text": segment.text.strip(),
            "words": words, "uncertain": bool(uncertain)}


def _perform(job: dict, folder: Path, update: Callable) -> dict:
    options = validate_options(job.get("options"))
    folder.mkdir(parents=True, exist_ok=True)
    outer_update = update
    source_notes = [job["source_note"]] if job.get("source_note") else []
    def update(**fields):
        if fields.get("source_note"):
            if fields["source_note"] not in source_notes:
                source_notes.append(fields["source_note"])
            fields["source_note"] = " ".join(source_notes)
        outer_update(**fields)
    source_type = job.get("source_type", "file")
    if options["action"] == "inspect":
        if source_type != "url":
            raise ValueError("Kaynak inceleme için bir bağlantı kullanın.")
        catalog = resolve_catalog(job.get("url", ""), options, update)
        return {"catalog": catalog, "title": catalog["title"], "duration": catalog.get("duration") or 0,
                "source_note": catalog["source_note"], "segments": [], "text": "",
                "language": None, "model": None, "device": None}
    resume = Path(job["resume_source_path"]) if job.get("resume_source_path") else None
    if resume and resume.is_file() and resume.resolve().parent == folder.resolve():
        source = resume
        update(status="preparing", progress=20, message="Önceki denemeden alınan kayıt kullanılıyor…")
    elif source_type == "url":
        update(status="downloading", progress=1, message="Bağlantı açılıyor…")
        source, remote_title = _download(job.get("url", ""), folder, options, update, job.get("headers"))
        update(title=remote_title)
    elif source_type == "file":
        source = Path(job["source_path"])
        if not source.is_file():
            raise FileNotFoundError("Kaynak dosya bulunamadı.")
    else:
        raise ValueError("Geçersiz kaynak türü.")
    update(source_path=str(source))
    download_fields = {}
    if options["action"] in {"download", "both"}:
        # Uploaded files are normally inside the job directory; normalize older jobs too.
        if source.resolve().parent != folder.resolve():
            destination = folder / ("source" + source.suffix)
            shutil.copy2(source, destination)
            source = destination
        exported = source
        if options["download_kind"] == "audio":
            update(status="preparing", message="Ses çıktısı hazırlanıyor…")
            exported, note = export_audio(source, folder, options["audio_format"])
            update(source_note=note)
        download_fields = {"source_filename": exported.name, "media_download_available": True}
        update(**download_fields)
    if options["action"] == "download":
        return {"segments": [], "language": None, "duration": 0, "text": "",
                "model": None, "device": None, "source_note": " ".join(source_notes), **download_fields}
    update(status="preparing", progress=20, message="Ses hazırlanıyor…")
    audio_path = folder / "audio.wav"
    if source.resolve() == audio_path.resolve() or (job.get("audio_prepared") and audio_path.is_file()):
        try:
            with wave.open(str(audio_path), "rb") as prepared:
                duration = prepared.getnframes() / prepared.getframerate()
                if duration <= 0:
                    raise ValueError("Hazır ses kaydı boş.")
        except (wave.Error, EOFError, ValueError):
            if source.resolve() == audio_path.resolve():
                raise RuntimeError("Önceki ses kaydı bozuk. Kaynak dosyayı yeniden ekle.")
            duration = _extract_audio(source, audio_path, lambda: False)
    else:
        duration = _extract_audio(source, audio_path, lambda: False)
    update(duration=duration, media_path=str(audio_path), audio_prepared=True,
           status="loading_model", progress=25, message="Model dosyaları kontrol ediliyor…")
    from .model_download import ensure_model
    def model_update(**fields):
        percent = (fields.get('download') or {}).get('percent')
        if isinstance(percent, (int, float)):
            fields['progress'] = round(25 + min(100, max(0, percent)) * .18, 1)
        update(**fields)
    model_path = ensure_model(options["model"], model_directory(), model_update)
    update(status="loading_model", progress=44, download=None,
           message="Model indirildi. Belleğe yükleniyor; bu aşama internet gerektirmez.")

    def transcribe(model):
        update(status="transcribing", progress=45, message="Konuşma yazıya dökülüyor…")
        result_segments: list[dict] = []
        language = None if options["language"] == "auto" else options["language"]
        found = None
        sent = 0.0
        for offset, samples in _audio_blocks(audio_path):
            segments, info = model.transcribe(
                samples, language=language or found,
                task="transcribe", beam_size=5, word_timestamps=True,
                vad_filter=options["transcription_profile"] == "lecture",
                vad_parameters={"min_silence_duration_ms": 500, "speech_pad_ms": 750},
                condition_on_previous_text=False, hotwords=options["hotwords"] or None,
                hallucination_silence_threshold=2,
            )
            for segment in segments:
                item = _segment(segment, offset, len(result_segments) + 1)
                if item["text"]:
                    result_segments.append(item)
                    found = info.language      # later blocks keep the language of the first speech
                # The whole record is rewritten on every update: long transcripts report less often.
                if time.monotonic() - sent >= min(8.0, 1.0 + len(result_segments) / 400):
                    sent = time.monotonic()
                    update(status="transcribing", message="Konuşma yazıya dökülüyor…", segments=result_segments[:],
                           progress=round(min(99, 45 + ((offset + segment.end) / duration) * 54), 1),
                           language=info.language, duration=duration)
        return result_segments, found or info.language

    (result_segments, language), device = _recognise(model_path, transcribe, update)
    return {"segments": result_segments, "language": language, "duration": duration,
            "text": "\n".join(item["text"] for item in result_segments),
            "model": options["model"], "device": device, "media_path": str(audio_path),
            "source_note": " ".join(source_notes), **download_fields}


def _cuda_libraries() -> list[Path] | None:
    """NVIDIA libraries CTranslate2 needs (system or pip wheels), loaded; ``None`` when missing."""
    import ctypes
    import sys

    needed = ("libcublas.so.12", "libcudnn.so.9")
    roots = [Path(path) / "nvidia" for path in sys.path if path]
    loaded: list[Path] = []
    for name in needed:
        candidates = [file for root in roots for file in root.glob(f"*/lib/{name}")]
        for candidate in [*candidates, Path(name)]:
            try:
                # Global: CTranslate2 looks the library up by name afterwards.
                ctypes.CDLL(str(candidate), mode=ctypes.RTLD_GLOBAL)
                loaded.append(candidate)
                break
            except OSError:
                continue
        else:
            return None
    return loaded


def speech_device() -> tuple[str, str]:
    """``(device, compute_type)``: an NVIDIA card when it is really usable, else the CPU."""
    if os.name == "nt" or os.getenv("MULTITOOL_CPU") == "1":
        return "cpu", "int8"
    try:
        import ctranslate2
        if ctranslate2.get_cuda_device_count() < 1 or _cuda_libraries() is None:
            return "cpu", "int8"
        types = ctranslate2.get_supported_compute_types("cuda")
        return "cuda", next(kind for kind in ("int8_float16", "float16", "float32") if kind in types)
    except Exception:  # noqa: BLE001 - the CPU always works
        return "cpu", "int8"


def _load_model(model_path, device: str, compute_type: str):
    from faster_whisper import WhisperModel
    return WhisperModel(model_path, device=device, compute_type=compute_type, local_files_only=True,
                        cpu_threads=min(8, max(1, (os.cpu_count() or 2) - 1)), num_workers=1)


def _recognise(model_path, transcribe, update):
    """Run ``transcribe(model)`` on the card, or on the CPU when the card fails (e.g. full memory)."""
    device, compute_type = speech_device()
    if device == "cuda":
        try:
            memory.wait_for_model(model_path, update)
            update(message="Model ekran kartına yükleniyor…")
            return transcribe(_load_model(model_path, device, compute_type)), device
        except RuntimeError:
            update(message="Ekran kartı kullanılamadı; işlemciyle sürüyor…", segments=[])
            gc.collect()        # the model that failed must be gone before the next one is loaded
    memory.wait_for_model(model_path, update)
    return transcribe(_load_model(model_path, "cpu", "int8")), "cpu"


def _worker(job, folder, messages):
    # Isolate model allocation/download and network calls so cancellation also works there.
    if hasattr(os, "setsid"):
        os.setsid()
    memory.volunteer()
    try:
        result = _perform(job, Path(folder), lambda **fields: messages.put(("update", fields)))
        messages.put(("result", result))
    except Exception as exc:
        messages.put(("error", {"type": type(exc).__name__, "message": str(exc)[:2000]}))


def run_job(job: dict, job_dir: Path, update: Callable, cancelled: Callable[[], bool]) -> dict:
    """Run one job; update is called with fields and cancellation terminates all work."""
    _check_cancel(cancelled)
    validate_options(job.get("options"))
    if job.get("source_type") == "url":
        validate_url(job.get("url", ""))
    context = mp.get_context("spawn")
    messages = context.Queue()
    process = context.Process(target=_worker, args=(job, str(job_dir), messages), daemon=False)
    process.start()
    last_heartbeat = time.monotonic()
    try:
        while True:
            _check_cancel(cancelled)
            try:
                kind, payload = messages.get(timeout=0.2)
            except queue.Empty:
                if not process.is_alive():
                    raise RuntimeError(memory.killed_message(process.exitcode))
                if time.monotonic() - last_heartbeat >= 5:
                    update(heartbeat_at=datetime.now(timezone.utc).isoformat())
                    last_heartbeat = time.monotonic()
                continue
            if kind == "update":
                update(**payload)
            elif kind == "result":
                return payload
            elif kind == "error":
                raise RuntimeError(payload["message"])
    finally:
        # The worker has its own process group, including ffmpeg if it is still running.
        if process.is_alive():
            import signal
            if os.name == 'nt':
                try:
                    subprocess.run(['taskkill', '/PID', str(process.pid), '/T', '/F'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5)
                except (OSError, subprocess.SubprocessError):
                    process.terminate()
            else:
                try:
                    os.killpg(process.pid, signal.SIGTERM)
                except (ProcessLookupError, PermissionError):
                    process.terminate()
            process.join(timeout=3)
            if process.is_alive():
                process.kill()
        process.join(timeout=3)
        messages.close()
        messages.join_thread()
