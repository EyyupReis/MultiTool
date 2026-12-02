"""Page / stream downloads through yt-dlp, plus direct-file detection and probing.

The actual yt-dlp download runs in a spawned child process (its own process group),
so pause / cancel terminate it immediately together with any ffmpeg or aria2c
children. yt-dlp keeps its ``.part`` files, so a resumed download continues.

Network routes: the parent resolves the route (system proxy / VPN / direct, see
:mod:`app.network`) and hands the proxy to the child. When the child hits a network
error it exits with a ``network`` flag; the parent reports the failure, re-resolves the
route and starts a new child that continues the ``.part`` files — this is how a VPN
switched on or off mid-download recovers. Only ``STALL_TIMEOUT`` without progress fails.

Progress carries ``fragments`` (``{"done", "total"}`` over HLS/DASH fragments, summed over
the video and audio streams) and ``route_label``. A speed limit (``rate_limit``, bytes/s,
re-read while running) is passed to yt-dlp as ``ratelimit``; when it changes the child is
restarted on the same ``.part`` files, so the new limit applies within a second or two.
"""
from __future__ import annotations

from dataclasses import dataclass
import logging
import multiprocessing as mp
import os
from pathlib import Path
import queue
import shutil
import signal
import subprocess
import time
from typing import Any, Callable

import httpx

from .. import network
from .categories import is_direct_file_name
from .files import choose_filename, filename_from_url, parse_content_disposition, sanitize_filename
from .segmented import (STALL_TIMEOUT, WAITING_NETWORK, BotBlocked, DownloadFailed, DownloadStopped, build_headers,
                        make_client, open_stream, parse_content_range, stalled_message)

HTML_TYPES = {'text/html', 'application/xhtml+xml'}
MANIFEST_TYPES = {'application/vnd.apple.mpegurl', 'application/x-mpegurl', 'audio/mpegurl', 'audio/x-mpegurl',
                  'application/dash+xml', 'video/vnd.mpeg.dash.mpd'}
NOT_FILE_TYPES = HTML_TYPES | MANIFEST_TYPES | {'application/json', 'text/xml', 'application/xml',
                                                'text/javascript', 'application/javascript'}


@dataclass
class DirectInfo:
    filename: str
    filesize: int | None
    content_type: str | None


def _mime(value: str | None) -> str:
    return (value or '').split(';', 1)[0].strip().lower()


def classify_response(content_type: str | None, disposition: str | None) -> bool | None:
    """True = direct file, False = page/manifest, None = undecided."""
    kind, _ = parse_content_disposition(disposition)
    if kind == 'attachment':
        return True
    mime = _mime(content_type)
    if mime in NOT_FILE_TYPES:
        return False
    if mime.split('/', 1)[0] in {'video', 'audio', 'image', 'application', 'font', 'model'}:
        return True
    return None if not mime else False


def detect_direct(url: str, headers: dict[str, str] | None = None, timeout: float = 10.0) -> DirectInfo | None:
    """Return file details when ``url`` serves a file directly (not a web page / stream).

    The URL extension decides first; otherwise a ``HEAD`` request (falling back to a
    ``GET Range: bytes=0-0`` when HEAD is refused) inspects the response headers.
    """
    by_name = is_direct_file_name(filename_from_url(url))
    request_headers = build_headers(headers)
    content_type = disposition = None
    size: int | None = None
    verdict: bool | None = None
    try:
        with make_client(url, 1, timeout) as client:
            response = open_stream(client, url, request_headers, method='HEAD')
            response.close()
            if response.status_code < 400:
                content_type = response.headers.get('content-type')
                disposition = response.headers.get('content-disposition')
                length = response.headers.get('content-length')
                if length and length.isdigit() and not response.headers.get('content-encoding'):
                    size = int(length)
                verdict = classify_response(content_type, disposition)
            if response.status_code >= 400 or verdict is None:
                ranged = open_stream(client, url, {**request_headers, 'Range': 'bytes=0-0'})
                ranged.close()
                if ranged.status_code < 400:
                    content_type = ranged.headers.get('content-type')
                    disposition = ranged.headers.get('content-disposition')
                    if ranged.status_code == 206:
                        size = parse_content_range(ranged.headers.get('content-range'))[2]
                    verdict = classify_response(content_type, disposition)
    except (httpx.HTTPError, DownloadFailed, OSError, ValueError):
        verdict = None
    if not (verdict or (by_name and verdict is not False)):
        return None
    name = choose_filename(disposition=disposition, url=url, content_type=content_type)
    return DirectInfo(filename=name, filesize=size, content_type=content_type)


def media_options(media: dict[str, Any], connections: int, page_url: str = '') -> dict[str, Any]:
    """Options in the shape understood by :mod:`app.media` helpers."""
    return {'download_kind': media.get('kind', 'video'), 'audio_format': media.get('audio_format', 'auto'),
            'video_format': media.get('video_format', 'auto'), 'video_height': int(media.get('video_height') or 0),
            'format_id': media.get('format_id') or '', 'connections': max(1, min(16, int(connections))),
            'source_page': page_url or '', 'browser': media.get('browser') or 'none', 'browser_profile': ''}


def http_headers(headers: dict[str, str] | None) -> dict[str, str]:
    """Extension-supplied cookie / UA / referer as yt-dlp ``http_headers``."""
    headers = headers or {}
    result = {}
    if headers.get('user_agent'):
        result['User-Agent'] = headers['user_agent']
    if headers.get('referer'):
        result['Referer'] = headers['referer']
    if headers.get('cookie'):
        # yt-dlp scopes header cookies to the domain of the downloaded URL.
        result['Cookie'] = headers['cookie']
    if headers.get('authorization'):
        result['Authorization'] = headers['authorization']
    return result


def ytdlp_config(url: str, page_url: str, media: dict, connections: int, headers: dict | None,
                 *, inspect: bool = False, proxy: str | None = None) -> tuple[dict, list[tuple[str, bool]], dict]:
    """yt-dlp options; ``proxy`` as in :func:`app.media.downloader_options` (``''`` = direct)."""
    from ..media import downloader_options, source_attempts

    options = media_options(media, connections, page_url)
    resolved, attempts = source_attempts(url, options)
    config = downloader_options(options, resolved, video=options['download_kind'] == 'video', inspect=inspect,
                                proxy=proxy)
    config['http_headers'] = {**config.get('http_headers', {}), **http_headers(headers)}
    config['socket_timeout'] = 15
    return config, attempts, resolved


def probe_media(url: str, page_url: str = '', headers: dict | None = None) -> dict[str, Any]:
    """Catalog for ``POST /api/media/probe`` (blocking; run it in a worker thread).

    Fast path: known media sites (YouTube, Vimeo, … — any site with its own yt-dlp
    extractor) skip the direct-file HEAD check and use the shared, cached extraction of
    :mod:`.ytinfo`, so the download that follows starts without a second extraction.
    Playlist / channel URLs return ``{"is_list": true, "list_kind": ...}`` (list them with
    ``POST /api/media/list``). Otherwise: direct-file detection, then yt-dlp with
    fallbacks; after a network error the route is re-detected and tried once more.
    """
    from . import ytinfo

    kind = ytinfo.list_kind(url)
    if kind:
        return {'title': '', 'duration': None, 'direct': False, 'filename': None, 'filesize': None,
                'video': [], 'audio': [], 'source_note': '', 'is_list': True, 'list_kind': kind,
                'list_url': url, 'playlist_url': None, 'has_captions': False}
    if ytinfo.known_media_site(url):
        try:
            return catalog_response(ytinfo.extract(url, page_url, headers), url)
        except ValueError:
            raise
        except Exception:  # noqa: BLE001 - fall back to the generic path below (it maps errors)
            logging.debug('Hızlı inceleme başarısız; genel yol deneniyor', exc_info=True)
    direct = detect_direct(url, headers)
    if direct:
        return {'title': Path(direct.filename).stem, 'duration': None, 'direct': True,
                'filename': direct.filename, 'filesize': direct.filesize, 'video': [], 'audio': [],
                'source_note': '', 'is_list': False, 'playlist_url': None, 'has_captions': False}
    from yt_dlp import YoutubeDL
    from ..transfer import is_network_error

    route, proxy = network.route_for(url)
    config, attempts, resolved = ytdlp_config(url, page_url, {'kind': 'video'}, 1, headers, inspect=True,
                                              proxy=network.ytdlp_proxy(proxy))
    last_error: Exception | None = None
    network_failed = False
    for index, (candidate, generic) in enumerate(attempts):
        for _ in range(2):  # second round only when the route changed after a network error
            try:
                with YoutubeDL(config) as downloader:
                    metadata = downloader.extract_info(candidate, download=False, force_generic_extractor=generic)
                if not metadata or metadata.get('_type') in {'playlist', 'multi_video'}:
                    raise ValueError('Tek bir kayıt bağlantısı kullanın.')
                return catalog_response(metadata, url, bbb_component=resolved['kind'] == 'bigbluebutton' and index >= 2)
            except Exception as exc:  # noqa: BLE001 - try the next candidate
                last_error = exc
                if not is_network_error(exc):
                    break
                network_failed = True
                network.report_failure(route)
                new_route, new_proxy = network.route_for(url)
                if new_proxy == proxy:
                    break
                route, proxy = new_route, new_proxy
                config['proxy'] = network.ytdlp_proxy(proxy)
        if network_failed and index == 0:
            break  # the site itself is unreachable; generic fallbacks would fail the same way
    if network_failed:
        raise LookupError(f'Kaynağa ulaşılamadı ({route.label}). İnternet / VPN bağlantısını kontrol edip '
                          'yeniden dene.')
    raise LookupError('Bu bağlantıda indirilebilir medya bulunamadı. Sayfa oturum istiyor olabilir; '
                      f'uzantıdan oynayan medyayı göndermeyi dene. ({type(last_error).__name__})')


def catalog_response(metadata: dict, url: str, *, bbb_component: bool = False) -> dict[str, Any]:
    """API shape of a probe result (see docs/ARCHITECTURE.md)."""
    from ..media import catalog_from_metadata, catalog_has_formats
    from . import captions, ytinfo

    if not metadata or metadata.get('_type') in {'playlist', 'multi_video'}:
        raise ValueError('Tek bir kayıt bağlantısı kullanın.')
    catalog = catalog_from_metadata(metadata, bbb_component=bbb_component)
    if not catalog_has_formats(catalog):
        raise ValueError('Kaynakta indirilebilir biçim bulunamadı.')
    track = captions.choose_track(metadata)
    thumbnail = str(metadata.get('thumbnail') or '')
    return {'title': catalog['title'], 'duration': catalog.get('duration'), 'direct': False,
            'filename': None, 'filesize': None, 'video': catalog['video'], 'audio': catalog['audio'],
            'source_note': catalog['source_note'], 'is_list': False, 'playlist_url': ytinfo.playlist_of(url),
            'has_captions': track is not None,
            'captions': ({'language': track.language, 'automatic': track.automatic} if track else None),
            'thumbnail': thumbnail if thumbnail.startswith('https://') else '',
            'uploader': str(metadata.get('uploader') or metadata.get('channel') or '')[:200]}


# --------------------------------------------------------------------------- child process
class _NetworkTrouble(Exception):
    """Child: the source was unreachable at network level; the parent re-resolves the route."""


def _media_worker(url: str, page_url: str, media: dict, connections: int, headers: dict | None,
                  work_dir: str, messages, proxy: str | None = None, rate: int = 0) -> None:
    if hasattr(os, 'setsid'):
        os.setsid()
    # The parent decided the route; tools started by yt-dlp (aria2c, ffmpeg) must not pick
    # up whatever proxy the server's launching terminal happened to export.
    for name in network.ENV_NAMES:
        os.environ.pop(name, None)
    try:
        messages.put(('result', _download_media(url, page_url, media, connections, headers, Path(work_dir),
                                                messages, proxy, rate)))
    except _NetworkTrouble as exc:
        messages.put(('error', {'type': 'network', 'message': str(exc)[:1500], 'network': True}))
    except Exception as exc:  # noqa: BLE001 - forwarded to the parent
        from .ytinfo import BotCheck
        messages.put(('error', {'type': type(exc).__name__, 'message': str(exc)[:1500],
                                'bot': isinstance(exc, BotCheck)}))


def fragment_totals(fragments: dict[str, tuple[int, int]]) -> dict[str, int] | None:
    """``{"done", "total"}`` summed over streams that report fragments, else ``None``."""
    if not fragments:
        return None
    return {'done': sum(done for done, _ in fragments.values()),
            'total': sum(total for _, total in fragments.values())}


def _download_media(url: str, page_url: str, media: dict, connections: int, headers: dict | None,
                    folder: Path, messages, proxy: str | None = None, rate: int = 0) -> dict:
    from yt_dlp import YoutubeDL
    from ..media import export_audio
    from ..transfer import is_network_error

    config, attempts, _ = ytdlp_config(url, page_url, media, connections, headers,
                                       proxy=network.ytdlp_proxy(proxy))
    streams: dict[str, tuple[int, int | None]] = {}
    fragments: dict[str, tuple[int, int]] = {}
    last = [0.0]

    def progress(event: dict) -> None:
        if event.get('status') not in {'downloading', 'finished'}:
            return
        total = event.get('total_bytes') or event.get('total_bytes_estimate')
        name = str(event.get('filename'))
        streams[name] = (int(event.get('downloaded_bytes') or 0), int(total) if total else None)
        count = event.get('fragment_count')
        if isinstance(count, int) and count > 0:
            index = event.get('fragment_index')
            done = count if event.get('status') == 'finished' else max(0, min(count, int(index or 0)))
            fragments[name] = (done, count)
        if time.monotonic() - last[0] < 0.5 and event.get('status') != 'finished':
            return
        last[0] = time.monotonic()
        totals = [value[1] for value in streams.values()]
        messages.put(('progress', {
            'downloaded_bytes': sum(value[0] for value in streams.values()),
            'total_bytes': sum(totals) if all(totals) else None,
            'speed_bps': max(0, int(event.get('speed') or 0)),
            'eta_seconds': int(event['eta']) if event.get('eta') is not None else None,
            'fragments': fragment_totals(fragments),
        }))

    def postprocess(event: dict) -> None:
        if event.get('status') == 'started':
            messages.put(('phase', {'status': 'merging', 'message': 'Akışlar birleştiriliyor / dönüştürülüyor…'}))

    config.update(outtmpl=str(folder / 'media.%(ext)s'), progress_hooks=[progress],
                  postprocessor_hooks=[postprocess], continuedl=True, overwrites=False)
    if rate > 0:
        config['ratelimit'] = int(rate)
    last_error: Exception | None = None
    for candidate, generic in attempts:
        try:
            with YoutubeDL(config) as downloader:
                metadata = downloader.extract_info(candidate, download=True, force_generic_extractor=generic)
                if not metadata or metadata.get('_type') in {'playlist', 'multi_video'}:
                    raise ValueError('Tek bir video veya ses bağlantısı kullanın.')
                values = [metadata.get('filepath'), downloader.prepare_filename(metadata)]
                values += [item.get('filepath') for item in metadata.get('requested_downloads') or []]
        except Exception as exc:  # noqa: BLE001
            if is_network_error(exc):
                # Fallback extractors would fail the same way; let the parent fix the route.
                raise _NetworkTrouble(f'{type(exc).__name__}: {exc}') from exc
            last_error = exc
            continue
        values += [str(path) for path in folder.glob('media.*')
                   if path.suffix.lower() not in {'.part', '.ytdl', '.json', '.temp', '.aria2'}]
        path = next((Path(v) for v in values if v and Path(v).is_file() and Path(v).resolve().parent == folder.resolve()), None)
        if path is None:
            raise RuntimeError('İndirilen medya dosyası bulunamadı.')
        note = ''
        if media.get('kind') == 'audio' and media.get('audio_format', 'auto') != 'auto':
            messages.put(('phase', {'status': 'merging', 'message': 'Ses biçimi dönüştürülüyor…'}))
            path, note = export_audio(path, folder, media['audio_format'])
        return {'path': str(path), 'title': str(metadata.get('title') or 'medya')[:200], 'note': note}
    from . import ytinfo
    if ytinfo.is_youtube(url) and ytinfo.is_bot_check(last_error):
        raise ytinfo.BotCheck(ytinfo.BOT_CHECK)
    raise RuntimeError('Medya indirilemedi. Sayfa oturum istiyor, DRM korumalı veya desteklenmiyor olabilir. '
                       f'({type(last_error).__name__ if last_error else "kaynak yok"})')


def _kill_group(process) -> None:
    if not process.is_alive():
        return
    if os.name == 'nt':
        try:
            subprocess.run(['taskkill', '/PID', str(process.pid), '/T', '/F'], stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, timeout=5)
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


@dataclass
class MediaResult:
    path: Path
    filename: str
    title: str
    note: str


def run_media_download(url: str, page_url: str, media: dict, connections: int, headers: dict | None,
                       work_dir: Path, update: Callable[..., None],
                       should_stop: Callable[[], str | None], *, stall_timeout: float = STALL_TIMEOUT,
                       backoff: float = 1.0, max_backoff: float = 30.0,
                       worker: Callable | None = None,
                       rate_limit: Callable[[], int] | None = None) -> MediaResult:
    """Run one yt-dlp download in a child process; raises DownloadStopped / DownloadFailed.

    Network failures restart the child on a freshly resolved route (``.part`` files are
    kept, so it continues) until ``stall_timeout`` passes without any progress.
    ``rate_limit`` returns the current limit in bytes/s (0 = none); a change restarts the
    child with the new limit. ``worker`` replaces the child's target in tests.
    """
    work_dir.mkdir(parents=True, exist_ok=True)
    rate_limit = rate_limit or (lambda: 0)
    attempt = 0
    best = -1
    progress_at = time.monotonic()
    while True:
        route, proxy = network.route_for(url)
        update(route_label=route.label)
        outcome, payload, advanced = _run_child(url, page_url, media, connections, headers, work_dir, update,
                                                should_stop, proxy, best, worker or _media_worker, rate_limit)
        if advanced > best:
            best, progress_at, attempt = advanced, time.monotonic(), 0
        if outcome == 'restart':
            continue  # the speed limit changed: continue the .part files with the new limit
        if outcome == 'result':
            path = Path(payload['path'])
            filename = sanitize_filename(payload['title'], 'medya') + path.suffix.lower()
            return MediaResult(path=path, filename=sanitize_filename(filename, 'medya'),
                               title=payload['title'], note=payload.get('note', ''))
        if payload.get('bot'):
            raise BotBlocked(payload['message'], permanent=False)
        if not payload.get('network'):
            raise DownloadFailed(payload['message'], permanent=False)
        network.report_failure(route)
        if time.monotonic() - progress_at >= stall_timeout:
            raise DownloadFailed(stalled_message(stall_timeout), permanent=False, network=True)
        attempt += 1
        new_route, new_proxy = network.route_for(url)
        update(status='downloading', speed_bps=0, eta_seconds=None,
               message=WAITING_NETWORK.format(route=new_route.label))
        if new_proxy != proxy and attempt == 1:
            continue  # the route changed (VPN on/off): retry right away
        deadline = time.monotonic() + min(max_backoff, backoff * 2 ** (attempt - 1))
        while time.monotonic() < deadline:
            reason = should_stop()
            if reason:
                raise DownloadStopped(reason)
            time.sleep(0.1)


def _run_child(url, page_url, media, connections, headers, work_dir, update, should_stop, proxy, best,
               target, rate_limit: Callable[[], int] = lambda: 0) -> tuple[str, dict, int]:
    """One child run → ``(outcome, payload, highest downloaded_bytes seen)``.

    ``outcome`` is ``result``, ``error`` or ``restart`` (speed limit changed while merging
    had not started yet).
    """
    context = mp.get_context('spawn')
    messages = context.Queue()
    rate = max(0, int(rate_limit()))
    args = (url, page_url, media, connections, headers, str(work_dir), messages, proxy)
    if rate:
        args += (rate,)
    process = context.Process(target=target, daemon=False, args=args)
    process.start()
    advanced = best
    restored = False
    merging = False
    try:
        while True:
            reason = should_stop()
            if reason:
                raise DownloadStopped(reason)
            if not merging and max(0, int(rate_limit())) != rate:
                return 'restart', {}, advanced
            try:
                kind, payload = messages.get(timeout=0.2)
            except queue.Empty:
                if not process.is_alive():
                    raise DownloadFailed('İndirme süreci beklenmedik biçimde kapandı.', permanent=False)
                continue
            if kind == 'progress':
                advanced = max(advanced, int(payload.get('downloaded_bytes') or 0))
                if not restored and advanced > best:
                    restored = True
                    payload = {**payload, 'message': None}  # None = the caller's normal downloading message
                update(**payload)
            elif kind == 'phase':
                merging = merging or payload.get('status') == 'merging'
                update(**payload)
            elif kind in {'error', 'result'}:
                return kind, payload, advanced
    finally:
        _kill_group(process)
        process.join(timeout=3)
        messages.close()
        messages.join_thread()


def remove_tree(path: Path) -> None:
    shutil.rmtree(path, ignore_errors=True)
