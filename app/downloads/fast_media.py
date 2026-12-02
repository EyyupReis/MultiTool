"""IDM-style fast path for page videos (YouTube and other yt-dlp sites).

yt-dlp downloads a DASH video with one connection per stream, video first, then audio.
YouTube throttles each connection (~5 MB/s here) but not the number of connections, so
this path:

1. takes the page info from :mod:`.ytinfo` (usually already cached by the quality
   dialog, so no second extraction),
2. selects the formats offline with the same yt-dlp selector the slow path uses,
3. downloads the **video and audio streams at the same time**, each split into many
   ranged connections by :class:`~.segmented.SegmentedDownloader` (10 MB requests,
   which googlevideo serves at full speed) — 5–6× faster in practice,
4. fetches the caption track at the same time when a transcript is asked (:mod:`.captions`),
5. joins picture, sound and subtitles with ``ffmpeg -c copy`` (no re-encoding) into the
   chosen container; the subtitles are also kept as ``.srt`` + ``.txt``.

Pause / resume keep each stream's ``.mtpart`` + ``.mtstate`` (keyed by video id and
format id, so re-extracted signed URLs continue the same bytes). An expired link
(403/410) re-extracts once. Anything unusual (HLS-only, DRM, cookies bound to the
format, no ffmpeg) raises :class:`FastPathUnavailable` and the manager falls back to the
yt-dlp child process.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import logging
from pathlib import Path
import shutil
import subprocess
import threading
import time
from typing import Any, Callable

from . import captions, enrich, ytinfo
from .files import sanitize_filename
from .segmented import (MIN_SPLIT, STALL_TIMEOUT, BotBlocked, DownloadFailed, DownloadStopped, RateLimiter,
                        SegmentedDownloader, display_segments, Segment)

YOUTUBE_REQUEST = 10 * 1024 * 1024
HTTP_PROTOCOLS = {'https', 'http'}
AUDIO_EXT_FOR_CODEC = {'opus': 'opus', 'mp4a': 'm4a', 'aac': 'm4a', 'vorbis': 'ogg', 'mp3': 'mp3', 'flac': 'flac',
                       'ac-3': 'ac3', 'ec-3': 'eac3'}


SUBTITLE_CODECS = {'mp4': 'mov_text', 'webm': 'webvtt', 'mkv': 'srt'}
ISO_LANGUAGES = {'tr': 'tur', 'en': 'eng', 'de': 'deu', 'fr': 'fra', 'es': 'spa', 'it': 'ita', 'pt': 'por',
                 'ru': 'rus', 'ar': 'ara', 'ja': 'jpn', 'ko': 'kor', 'zh': 'zho', 'nl': 'nld', 'pl': 'pol',
                 'uk': 'ukr', 'az': 'aze', 'hi': 'hin', 'fa': 'fas', 'el': 'ell', 'sv': 'swe'}


def iso_language(code: str) -> str:
    """Three-letter language tag players show next to an embedded subtitle track."""
    return ISO_LANGUAGES.get(str(code or '').split('-')[0].lower(), 'und')


class FastPathUnavailable(Exception):
    """This source needs the yt-dlp downloader (HLS, DRM, cookies, …)."""


@dataclass
class Stream:
    role: str            # video | audio | av
    format_id: str
    url: str
    ext: str
    size: int | None
    headers: dict[str, str]
    vcodec: str = ''
    acodec: str = ''
    available_at: float = 0.0    # YouTube: signed URLs answer 403 until this Unix time


@dataclass
class FastResult:
    path: Path | None
    title: str
    note: str = ''
    extras: list[tuple[Path, str]] = field(default_factory=list)   # (file, suffix such as ".srt")
    info: dict | None = None
    captions_missing: bool = False


def eligible(url: str) -> bool:
    return ytinfo.known_media_site(url)


def _stream(fmt: dict, role: str) -> Stream:
    protocol = str(fmt.get('protocol') or '')
    if protocol not in HTTP_PROTOCOLS or not fmt.get('url') or fmt.get('fragments') or fmt.get('has_drm'):
        raise FastPathUnavailable(protocol or 'format')
    if fmt.get('cookies') and not ytinfo.is_youtube(str(fmt.get('url'))):
        raise FastPathUnavailable('cookies')
    headers = {str(k): str(v) for k, v in (fmt.get('http_headers') or {}).items()
               if isinstance(v, str) and k.lower() not in {'accept-encoding', 'range', 'host'}}
    return Stream(role=role, format_id=str(fmt.get('format_id') or role), url=str(fmt['url']),
                  ext=str(fmt.get('ext') or 'bin'), size=fmt.get('filesize') or None, headers=headers,
                  vcodec=str(fmt.get('vcodec') or ''), acodec=str(fmt.get('acodec') or ''),
                  available_at=float(fmt.get('available_at') or 0))


def plan(selected: dict, kind: str) -> list[Stream]:
    """Streams to fetch for the yt-dlp-selected result."""
    requested = selected.get('requested_formats')
    if requested:
        streams = []
        for fmt in requested:
            has_video = (fmt.get('vcodec') or 'none') != 'none'
            streams.append(_stream(fmt, 'video' if has_video else 'audio'))
        return streams
    has_video = (selected.get('vcodec') or 'none') != 'none'
    has_audio = (selected.get('acodec') or 'none') != 'none'
    role = 'av' if has_video and has_audio else 'video' if has_video else 'audio'
    if kind == 'audio' and role != 'audio' and not has_audio:
        raise FastPathUnavailable('no-audio')
    return [_stream(selected, role)]


def container_for(video_format: str, streams: list[Stream]) -> str:
    if video_format in {'mp4', 'mkv', 'webm'}:
        return video_format
    exts = {s.ext for s in streams}
    if exts <= {'mp4', 'm4a'}:
        return 'mp4'
    if exts <= {'webm'}:
        return 'webm'
    return 'mkv'


def audio_extension(stream: Stream) -> str:
    codec = (stream.acodec or '').split('.')[0].lower()
    if stream.ext in {'m4a', 'mp3', 'opus', 'ogg', 'flac'}:
        return stream.ext
    return AUDIO_EXT_FOR_CODEC.get(codec, 'mka')


class _Combined:
    """Aggregates the progress of the parallel stream downloads into one record update."""

    def __init__(self, streams: list[Stream], update: Callable[..., None], connections: int):
        self.streams = streams
        self.update = update
        self.snapshots: dict[str, dict] = {}
        self.lock = threading.Lock()
        self.last = 0.0
        self.connections = connections

    def __call__(self, key: str, snapshot: dict) -> None:
        with self.lock:
            self.snapshots[key] = snapshot
            now = time.monotonic()
            if now - self.last < 0.4:
                return
            self.last = now
            self.update(**self.fields())

    def fields(self) -> dict[str, Any]:
        downloaded = speed = active = 0
        total = 0
        known = True
        segments: list[dict] = []
        offset = 0
        for stream in self.streams:
            snap = self.snapshots.get(stream.format_id) or {}
            size = snap.get('total_bytes') or stream.size
            downloaded += int(snap.get('downloaded_bytes') or 0)
            speed += int(snap.get('speed_bps') or 0)
            active += int(snap.get('active_connections') or 0)
            if size:
                total += int(size)
                for part in snap.get('segments') or []:
                    segments.append({**part, 'start': part['start'] + offset, 'end': part['end'] + offset})
                offset += int(size)
            else:
                known = False
        remaining = max(0, total - downloaded) if known and total else None
        return {'downloaded_bytes': downloaded, 'total_bytes': total if known and total else None,
                'speed_bps': speed, 'active_connections': active,
                'eta_seconds': int(remaining / speed) if remaining is not None and speed > 0 else None,
                'segments': _limit_segments(segments), 'resumable': True}


def _limit_segments(segments: list[dict], limit: int = 32) -> list[dict]:
    if len(segments) <= limit:
        return segments
    parts = [Segment(s['start'], s['end'], s.get('done', 0)) for s in segments]
    shown = display_segments(parts, limit)
    return shown


def run_fast_media(url: str, page_url: str, media: dict, connections: int, headers: dict | None,
                   work_dir: Path, update: Callable[..., None], should_stop: Callable[[], str | None], *,
                   limiter: RateLimiter | None = None, limit: RateLimiter | None = None,
                   stall_timeout: float = STALL_TIMEOUT, min_split: int = MIN_SPLIT,
                   extract: Callable[..., dict] | None = None,
                   ffmpeg: str | None = None, on_info: Callable[[dict], None] | None = None,
                   extras: dict | None = None) -> FastResult:
    """Download one page video / audio / transcript; see the module docstring.

    ``on_info`` gets the page info as soon as it is known; ``extras`` are the
    :mod:`.enrich` options (tags, chapters, cover).
    """
    from .media_task import ytdlp_config

    extract = extract or ytinfo.extract
    kind = media.get('kind', 'video')
    want_subs = bool(media.get('subtitles')) or kind == 'transcript'
    ffmpeg = ffmpeg or shutil.which('ffmpeg')
    work_dir.mkdir(parents=True, exist_ok=True)

    def check_stop():
        reason = should_stop()
        if reason:
            raise DownloadStopped(reason)

    if not ytinfo.cached(url):
        update(message='Kaynak inceleniyor…')
    info = _extract_patiently(lambda: extract(url, page_url, headers), update, check_stop)
    check_stop()
    title = str(info.get('title') or 'medya')[:200]
    if on_info:
        on_info(info)
    result = FastResult(path=None, title=title, info=info)
    if kind == 'transcript':
        files = _captions_patiently(info, title, CAPTION_WAITS, check_stop,
                                    lambda text: update(message=text))
        result.path, note = _transcript_only(files, work_dir)
        result.note = note
        return result
    if not ffmpeg:
        raise FastPathUnavailable('ffmpeg')
    config, _, _ = ytdlp_config(url, page_url, {**media, 'kind': kind}, connections, headers)
    try:
        selected = ytinfo.select_formats(info, config)
    except Exception as exc:  # noqa: BLE001
        raise FastPathUnavailable(f'select: {type(exc).__name__}') from exc
    streams = plan(selected, kind)
    if kind == 'audio':
        streams = [s for s in streams if s.role in {'audio', 'av'}][:1]
    video_id = str(info.get('id') or ytinfo.cache_key(url))
    _check_space(streams, work_dir, merge=kind != 'audio')
    subtitles = _CaptionJob(info, title) if want_subs else None
    expired_once = False
    while True:
        _wait_available(streams, update, check_stop)
        try:
            _download_streams(streams, video_id, connections, work_dir, update, should_stop,
                              limiter=limiter, limit=limit, stall_timeout=stall_timeout, min_split=min_split)
            break
        except DownloadFailed as failure:
            if failure.status in {401, 403, 410} and not expired_once:
                # Signed stream URLs expired (or were bound to another session): re-extract, keep bytes.
                expired_once = True
                update(message='Akış adresleri yenileniyor…')
                try:
                    info = extract(url, page_url, headers, refresh=True)
                except ytinfo.BotCheck as exc:
                    raise BotBlocked(str(exc), permanent=False) from None
                selected = ytinfo.select_formats(info, config)
                fresh = {s.format_id: s for s in plan(selected, kind)}
                streams = [fresh.get(s.format_id, s) for s in streams]
                continue
            raise
    check_stop()
    files = {s.format_id: work_dir / f'{s.format_id}.mtpart' for s in streams}
    track = None
    if subtitles:
        files_found = subtitles.result(check_stop)
        if subtitles.limited:      # the track exists: no speech-to-text, just say so
            result.note = f'{result.note} Altyazı alınamadı: {CAPTIONS_LIMITED}'.strip()
        else:
            track = _add_transcript(files_found, work_dir, result)
    update(status='merging', message='Akışlar birleştiriliyor (yeniden kodlama yok)…', speed_bps=0,
           eta_seconds=None, active_connections=0)
    added = enrich.prepare(info, extras or {}, work_dir)
    check_stop()
    if kind == 'audio':
        stream = streams[0]
        result.path = _extract_audio(ffmpeg, files[stream.format_id], stream, work_dir, should_stop, added=added)
        return result
    video = next((s for s in streams if s.role in {'video', 'av'}), None)
    audio = next((s for s in streams if s.role == 'audio'), None)
    if video is None:
        raise FastPathUnavailable('no-video')
    container = container_for(media.get('video_format', 'auto'), streams)
    inputs = [files[video.format_id]] + ([files[audio.format_id]] if audio else [])
    result.path, note = _merge(ffmpeg, inputs, container, work_dir, should_stop, subtitles=track, added=added)
    if note:
        result.note = f'{note} {result.note}'.strip()
    if audio and media.get('also_audio'):
        try:
            extra = _extract_audio(ffmpeg, files[audio.format_id], audio, work_dir, should_stop, name='ayri-ses',
                                   added=added)
            result.extras.append((extra, extra.suffix))
            (work_dir / 'ffmpeg.log').unlink(missing_ok=True)
        except DownloadStopped:
            raise
        except Exception:  # noqa: BLE001 - the video is what matters
            logging.warning('Ayrı ses dosyası çıkarılamadı', exc_info=True)
    for path in inputs:
        path.unlink(missing_ok=True)
    return result


RATE_LIMIT_WAITS = (30.0, 90.0, 180.0)


def _extract_patiently(extract: Callable[[], dict], update: Callable[..., None],
                       check_stop: Callable[[], None]) -> dict:
    """Read the page; when the site answers "too many requests", wait instead of failing."""
    for wait in (*RATE_LIMIT_WAITS, None):
        try:
            return extract()
        except ytinfo.BotCheck as exc:
            raise BotBlocked(str(exc), permanent=False) from None
        except ytinfo.NothingOffered as exc:
            raise DownloadFailed(str(exc), permanent=False) from None
        except ValueError:
            raise
        except Exception as exc:  # noqa: BLE001 - the yt-dlp path reports the real error
            if wait is None or not ytinfo.is_rate_limited(exc):
                raise FastPathUnavailable(f'extract: {type(exc).__name__}') from exc
        ready = time.monotonic() + wait
        while (left := ready - time.monotonic()) > 0:
            check_stop()
            update(message=f'Kaynak çok sık istek diyor; {int(left) + 1} sn sonra yeniden denenecek…')
            time.sleep(min(1.0, left))
    raise AssertionError('unreachable')


def _check_space(streams: list[Stream], work_dir: Path, *, merge: bool) -> None:
    """Fail early (with a clear message) instead of filling the disk half-way."""
    total = sum(s.size or 0 for s in streams)
    parts = [path.stat() for path in work_dir.glob('*.mtpart')]
    done = sum(part.st_blocks * 512 if hasattr(part, 'st_blocks') else part.st_size for part in parts)
    needed = max(0, total - done) + (total if merge else 0)      # parts + joined file
    free = shutil.disk_usage(work_dir).free
    if total and needed > free:
        raise DownloadFailed(f'Diskte yeterli yer yok: {needed / 1024 ** 3:.1f} GB gerekli, '
                             f'{free / 1024 ** 3:.1f} GB boş.', permanent=True)


CAPTION_WAITS = (25.0, 60.0, 120.0)        # transcript only: it is all the user asked for
CAPTION_WAITS_VIDEO = (25.0,)              # next to a video: do not hold the video back for long
CAPTIONS_LIMITED = 'Kaynak altyazı isteklerini geçici olarak sınırladı; birkaç dakika sonra yeniden dene.'


def _captions_patiently(info: dict, title: str, waits: tuple[float, ...], check_stop: Callable[[], None],
                        say: Callable[[str], None]) -> dict | None:
    for wait in (*waits, None):
        try:
            return captions.transcript_files(info, title)
        except captions.CaptionsLimited:
            if wait is None:
                raise DownloadFailed(CAPTIONS_LIMITED, permanent=False) from None
        ready = time.monotonic() + wait
        while (left := ready - time.monotonic()) > 0:
            check_stop()
            say(f'Altyazı sunucusu çok sık istek diyor; {int(left) + 1} sn sonra yeniden denenecek…')
            time.sleep(min(1.0, left))
    raise AssertionError('unreachable')


class _CaptionJob:
    """Fetches the caption track while the streams download."""

    def __init__(self, info: dict, title: str):
        self.files: dict | None = None
        self.limited = False
        self.halt = threading.Event()
        self.thread = threading.Thread(target=self._run, args=(info, title), name='mt-captions', daemon=True)
        self.thread.start()

    def _run(self, info: dict, title: str) -> None:
        try:
            self.files = _captions_patiently(info, title, CAPTION_WAITS_VIDEO, self._check, lambda text: None)
        except DownloadStopped:
            pass
        except DownloadFailed:
            self.limited = True
        except Exception:  # noqa: BLE001 - a missing transcript never fails the video
            logging.warning('Altyazı alınamadı', exc_info=True)

    def _check(self) -> None:
        if self.halt.is_set():
            raise DownloadStopped('cancel')

    def result(self, check_stop: Callable[[], None]) -> dict | None:
        try:
            while self.thread.is_alive():
                check_stop()
                self.thread.join(timeout=0.2)
        finally:
            self.halt.set()
        return self.files


def _wait_available(streams: list[Stream], update: Callable[..., None], check_stop: Callable[[], None]) -> None:
    """Wait for ``available_at`` (a few seconds right after extraction; usually already passed)."""
    ready = max((s.available_at for s in streams), default=0.0)
    shown = None
    while (left := ready - time.time()) > 0:
        check_stop()
        if shown != int(left):
            shown = int(left)
            update(message=f'Kaynak akışı hazırlanıyor… {int(left) + 1} sn')
        time.sleep(min(0.2, left))


def _download_streams(streams: list[Stream], video_id: str, connections: int, work_dir: Path,
                      update: Callable[..., None], should_stop: Callable[[], str | None], *,
                      limiter, limit, stall_timeout: float, min_split: int) -> None:
    combined = _Combined(streams, update, connections)
    failure: list[BaseException] = []
    halt = threading.Event()

    def stop_reason():
        reason = should_stop()
        if reason:
            return reason
        return 'pause' if halt.is_set() else None

    def worker(stream: Stream, count: int):
        youtube = 'googlevideo.com' in stream.url or ytinfo.is_youtube(stream.url)
        engine = SegmentedDownloader(
            stream.url, work_dir / f'{stream.format_id}.mtpart', work_dir / f'{stream.format_id}.mtstate',
            headers={'user_agent': stream.headers.get('User-Agent', ''), 'referer': stream.headers.get('Referer', '')},
            connections=count, limiter=limiter, limit=limit, min_split=min_split,
            on_progress=lambda snapshot: combined(stream.format_id, snapshot),
            on_message=lambda text: update(message=text),
            stall_timeout=stall_timeout, should_stop=stop_reason,
            max_request=YOUTUBE_REQUEST if youtube else 0,
            state_key=f'{video_id}:{stream.format_id}:{stream.size or 0}', trust_size=True)
        for key, value in stream.headers.items():
            if key.lower() not in {'user-agent', 'referer', 'cookie', 'authorization'}:
                engine.request_headers[key] = value
        try:
            engine.run()
        except BaseException as exc:  # noqa: BLE001
            failure.append(exc)
            halt.set()

    total = sum(s.size or 0 for s in streams) or 1
    threads = []
    for stream in streams:
        share = (stream.size or total / len(streams)) / total
        # The big video stream gets most connections; audio still gets a few so both finish together.
        count = max(2, round(connections * 1.5 * share)) if len(streams) > 1 else connections
        threads.append(threading.Thread(target=worker, args=(stream, min(16, count)),
                                        name=f'mt-stream-{stream.format_id}', daemon=True))
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    update(**combined.fields())
    if not failure:
        return
    reason = should_stop()
    if reason:
        raise DownloadStopped(reason)
    real = [exc for exc in failure if not isinstance(exc, DownloadStopped)]
    raise real[0] if real else failure[0]


def _run_ffmpeg(command: list[str], should_stop: Callable[[], str | None], log: Path) -> int:
    with log.open('w+') as output:
        process = subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=output,
                                   stdin=subprocess.DEVNULL)
        try:
            while process.poll() is None:
                reason = should_stop()
                if reason:
                    raise DownloadStopped(reason)
                time.sleep(0.1)
            return process.returncode
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()


def _merge(ffmpeg: str, inputs: list[Path], container: str, work_dir: Path,
           should_stop: Callable[[], str | None],
           subtitles: tuple[Path, str] | None = None, added: dict | None = None) -> tuple[Path, str]:
    """Join the streams; ``subtitles`` is ``(srt file, language)`` to embed as a track,
    ``added`` the files of :func:`.enrich.prepare`."""
    note = ''
    targets = [container] + (['mkv'] if container != 'mkv' else [])
    # Subtitles, cover and chapters must never cost the video: each container is also tried without them.
    added = {key: value for key, value in (added or {}).items() if value}
    variants = [(subtitles, added)] if subtitles or added else []
    if subtitles and added:
        variants.append((subtitles, {}))
    attempts = [(target, *variant) for target in targets for variant in [*variants, (None, {})]]
    for target, subs, files in attempts:
        output = work_dir / f'output.{target}'
        temporary = work_dir / f'output.part.{target}'
        temporary.unlink(missing_ok=True)
        command = [ffmpeg, '-nostdin', '-hide_banner', '-loglevel', 'error', '-y']
        for path in inputs:
            command += ['-i', str(path)]
        if subs:
            command += ['-i', str(subs[0])]
        more, flags = enrich.ffmpeg_inputs(files, target, len(inputs) + bool(subs))
        command += more
        command += ['-map', '0:v:0']
        if len(inputs) > 1:
            command += ['-map', '1:a:0']
        else:
            command += ['-map', '0:a?']
        if subs:
            command += ['-map', f'{len(inputs)}:s:0']
        command += ['-c', 'copy']
        if subs:
            command += ['-c:s', SUBTITLE_CODECS.get(target, 'srt'),
                        '-metadata:s:s:0', f'language={iso_language(subs[1])}']
        command += flags
        if target == 'mp4':
            command += ['-movflags', '+faststart'] if sum(p.stat().st_size for p in inputs) < 300 * 1024 ** 2 else []
            command += ['-f', 'mp4']
        elif target == 'webm':
            command += ['-f', 'webm']
        else:
            command += ['-f', 'matroska']
        command.append(str(temporary))
        code = _run_ffmpeg(command, should_stop, work_dir / 'ffmpeg.log')
        if code == 0 and temporary.is_file() and temporary.stat().st_size > 0:
            temporary.replace(output)
            (work_dir / 'ffmpeg.log').unlink(missing_ok=True)
            if target != container:
                note = f'Seçilen {container.upper()} kabı bu akışları taşıyamadığı için MKV olarak kaydedildi.'
            return output, note
        temporary.unlink(missing_ok=True)
    raise DownloadFailed('Görüntü ve ses birleştirilemedi (ffmpeg).', permanent=False)


def _extract_audio(ffmpeg: str, source: Path, stream: Stream, work_dir: Path,
                   should_stop: Callable[[], str | None], name: str = 'audio', added: dict | None = None) -> Path:
    """The original audio stream in its natural file type (no re-encoding)."""
    extension = audio_extension(stream)
    output = work_dir / f'{name}.{extension}'
    temporary = work_dir / f'{name}.part.{extension}'
    formats = {'m4a': 'ipod', 'opus': 'opus', 'ogg': 'ogg', 'mp3': 'mp3', 'flac': 'flac', 'mka': 'matroska',
               'ac3': 'ac3', 'eac3': 'eac3'}
    start = [ffmpeg, '-nostdin', '-hide_banner', '-loglevel', 'error', '-y', '-i', str(source)]
    more, flags = enrich.ffmpeg_inputs(added or {}, extension, 1)
    code = 1
    for inputs, output_flags in ([(more, flags)] if flags else []) + [([], [])]:
        temporary.unlink(missing_ok=True)
        command = [*start, *inputs, '-map', '0:a:0', *([] if '-c:v:0' in output_flags else ['-vn']), '-c:a', 'copy',
                   *output_flags, '-f', formats.get(extension, 'matroska'), str(temporary)]
        code = _run_ffmpeg(command, should_stop, work_dir / 'ffmpeg.log')
        if code == 0:
            break
    if code != 0 or not temporary.is_file() or temporary.stat().st_size == 0:
        temporary.unlink(missing_ok=True)
        if stream.role == 'audio':
            # Container quirk: keep the stream file as it came.
            fallback = work_dir / f'{name}.{stream.ext}'
            shutil.copyfile(source, fallback)
            return fallback
        raise DownloadFailed('Ses akışı ayrılamadı (ffmpeg).', permanent=False)
    temporary.replace(output)
    return output


def _transcript_only(files: dict | None, work_dir: Path) -> tuple[Path, str]:
    if not files:
        raise NoCaptions('Bu videoda altyazı / otomatik altyazı yok.')
    txt = work_dir / 'transcript.txt'
    txt.write_text(files['txt'], encoding='utf-8')
    (work_dir / 'transcript.srt').write_text(files['srt'], encoding='utf-8')
    kind = 'otomatik altyazı' if files['automatic'] else 'altyazı'
    return txt, f'Transkript kaynağın {kind} kaydından alındı ({files["language"]}).'


class NoCaptions(Exception):
    """The source offers no caption track (a speech-to-text job can be used instead)."""


def _add_transcript(files: dict | None, work_dir: Path, result: FastResult) -> tuple[Path, str] | None:
    """Write the caption files; returns ``(srt, language)`` for embedding."""
    if not files:
        result.note = (result.note + ' ' if result.note else '') + 'Altyazı bulunamadı.'
        result.captions_missing = True
        return None
    srt = work_dir / 'transcript.srt'
    txt = work_dir / 'transcript.txt'
    srt.write_text(files['srt'], encoding='utf-8')
    txt.write_text(files['txt'], encoding='utf-8')
    result.extras += [(srt, f'.{files["language"]}.srt'), (txt, '.txt')]
    kind = 'otomatik altyazı' if files['automatic'] else 'altyazı'
    result.note = (result.note + ' ' if result.note else '') + f'Transkript {kind} kaydından alındı ({files["language"]}).'
    return srt, str(files['language'])


def media_title_filename(title: str, suffix: str, prefix: str = '') -> str:
    return sanitize_filename(prefix + sanitize_filename(title, 'medya') + suffix, 'medya')


