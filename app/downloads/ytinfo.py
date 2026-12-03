"""Fast page / stream metadata: cached yt-dlp extraction, format selection and lists.

Why this exists (speed):

* ``POST /api/media/probe`` used to spend ~1 s on a HEAD request even for YouTube
  pages and ~3.5 s in yt-dlp. Known media sites now skip the direct-file check, the
  yt-dlp import and extractor tables are warmed at start-up, and concurrent probes of the
  same video share one extraction.
* The extracted info (with signed stream URLs) is cached for ``CACHE_TTL`` seconds, so
  the download that follows the quality dialog starts instantly instead of extracting
  the page a second time. Format selection on cached info runs offline
  (:func:`select_formats`).
* Playlists and channels are listed with flat extraction (:func:`list_entries`): only
  ids / titles / durations, ~100 entries per request.
"""
from __future__ import annotations

from collections import deque
import copy
import logging
import re
import threading
import time
from typing import Any
from urllib.parse import parse_qs, urlsplit, urlunsplit

from .. import network

CACHE_TTL = 25 * 60          # signed googlevideo URLs live ~6 h; keep a safe margin
LIST_TTL = 10 * 60
MAX_CACHE = 64
MAX_LIST = 10000
MIX_LIMIT = 200              # a mix never ends: YouTube keeps adding videos to it
YOUTUBE_HOSTS = ('youtube.com', 'youtu.be', 'youtube-nocookie.com', 'music.youtube.com')
VIDEO_ID = re.compile(r'[A-Za-z0-9_-]{11}\Z')
CHANNEL_PATH = re.compile(r'^/(@[^/]+|channel/[^/]+|c/[^/]+|user/[^/]+)(/(videos|shorts|streams|live|featured|playlists|releases|podcasts))?/?$')
CHANNEL_TABS = ('videos', 'shorts')       # live streams are never part of a channel download
PLAYLIST_TABS = ('playlists', 'releases', 'podcasts')   # tabs that list playlists, not videos
# A channel's uploads as playlists: 100 entries per page instead of ~30 on the channel tab.
# ``all`` reads both one after the other; the plain uploads playlist (UU) would add past live streams.
UPLOAD_PREFIXES = {'videos': 'UULF', 'shorts': 'UUSH'}
MISSING_LIST = re.compile(r'does not exist|does not have an? |unviewable|HTTP Error 404', re.IGNORECASE)
# Reading pages: a warm yt-dlp session keeps connections and the solved player script
# (≈ 4.9 s → 2.8 s per video); a few pages may be read at once, never a flood.
EXTRACT_PARALLEL = 4
SESSION_TTL = 20 * 60
SESSION_USES = 60
RATE_LIMIT_PAUSE = 90.0
CHANNEL_ID = re.compile(r'UC[A-Za-z0-9_-]{22}\Z')

_lock = threading.Lock()
_cache: dict[str, tuple[float, dict]] = {}
_lists: dict[str, tuple[float, dict]] = {}
_inflight: dict[str, threading.Event] = {}
_extractors: list | None = None
_warm = threading.Event()
_extract_slots = threading.BoundedSemaphore(EXTRACT_PARALLEL)
_sessions: deque[dict] = deque()         # idle warm yt-dlp sessions
_limited_until = 0.0                     # YouTube asked us to slow down (429)
# "Sign in to confirm you're not a bot": this address is asked to prove itself. Asking again
# and again only makes it last longer, so every YouTube page waits; then one page tries.
BOT_PAUSES = (120.0, 300.0, 600.0, 1200.0, 1800.0)
_bot_until = 0.0
_bot_streak = 0
_pace = None            # set by the download manager: counts pages, learns from checks (pace.py)
# Browser whose YouTube session is used (the user's choice in the settings; '' = none).
_browser = ''


# --------------------------------------------------------------------------- URL helpers
def _host(url: str) -> str:
    try:
        return (urlsplit(url).hostname or '').lower()
    except ValueError:
        return ''


def is_youtube(url: str) -> bool:
    host = _host(url)
    return any(host == name or host.endswith('.' + name) for name in YOUTUBE_HOSTS)


def youtube_id(url: str) -> str | None:
    """The 11-character video id of a YouTube watch / short / embed / youtu.be URL."""
    if not is_youtube(url):
        return None
    parts = urlsplit(url)
    host = (parts.hostname or '').lower()
    candidate = ''
    if host.endswith('youtu.be'):
        candidate = parts.path.strip('/').split('/')[0]
    elif parts.path == '/watch':
        candidate = (parse_qs(parts.query).get('v') or [''])[0]
    else:
        match = re.match(r'^/(shorts|embed|live|v)/([^/?#]+)', parts.path)
        candidate = match.group(2) if match else ''
    return candidate if VIDEO_ID.fullmatch(candidate or '') else None


def cache_key(url: str) -> str:
    video = youtube_id(url)
    return f'youtube:{video}' if video else url


def list_kind(url: str) -> str | None:
    """``playlist`` / ``channel`` for list URLs (YouTube), else ``None``.

    A watch URL that also carries ``list=`` is a single video first; the UI offers the
    list separately (:func:`playlist_of`).
    """
    if not is_youtube(url):
        return None
    parts = urlsplit(url)
    query = parse_qs(parts.query)
    if parts.path.rstrip('/') == '/playlist' and query.get('list'):
        return 'playlist'
    if CHANNEL_PATH.match(parts.path):
        return 'channel'
    return None


def playlist_of(url: str) -> str | None:
    """``https://www.youtube.com/playlist?list=…`` for a watch URL with ``list=``."""
    if not is_youtube(url):
        return None
    values = parse_qs(urlsplit(url).query).get('list') or []
    value = values[0] if values else ''
    if not re.fullmatch(r'[A-Za-z0-9_-]{2,64}', value) or value.startswith('RD'):  # RD… = endless mixes
        return None
    return f'https://www.youtube.com/playlist?list={value}'


def mix_of(url: str) -> str | None:
    """``watch?v=…&list=RD…`` (a mix YouTube made around a video), without other parameters."""
    video = youtube_id(url)
    if not video or urlsplit(url).path != '/watch':
        return None
    value = (parse_qs(urlsplit(url).query).get('list') or [''])[0]
    if not re.fullmatch(r'RD[A-Za-z0-9_-]{2,62}', value):
        return None
    return f'https://www.youtube.com/watch?v={video}&list={value}'


def channel_tab_url(url: str, tab: str = 'videos') -> str:
    """Channel root → its ``/videos`` (or ``/shorts``) tab."""
    parts = urlsplit(url)
    match = CHANNEL_PATH.match(parts.path)
    if not match:
        return url
    if tab == 'playlists':
        own = match.group(3) if match.group(3) in PLAYLIST_TABS else 'playlists'
        return urlunsplit(('https', 'www.youtube.com', f'/{match.group(1)}/{own}', '', ''))
    if tab == 'all':
        return urlunsplit(('https', 'www.youtube.com', f'/{match.group(1)}', '', ''))
    tab = tab if tab in CHANNEL_TABS else 'videos'
    return urlunsplit(('https', 'www.youtube.com', f'/{match.group(1)}/{tab}', '', ''))


def watch_url(video_id: str) -> str:
    return f'https://www.youtube.com/watch?v={video_id}'


# --------------------------------------------------------------------------- warm-up
def _load_extractors() -> list:
    global _extractors
    if _extractors is None:
        from yt_dlp.extractor import gen_extractor_classes
        _extractors = [ie for ie in gen_extractor_classes() if ie.ie_key() != 'Generic' and ie.working()]
    return _extractors


def warm_up() -> None:
    """Import yt-dlp and build the extractor table in the background (first probe is faster)."""
    def run():
        try:
            started = time.monotonic()
            _load_extractors()
            for ie in _extractors or []:
                if ie.ie_key() == 'Youtube':
                    ie.suitable('https://www.youtube.com/watch?v=aaaaaaaaaaa')
            import yt_dlp  # noqa: F401
            logging.debug('yt-dlp hazır (%.2f sn)', time.monotonic() - started)
        except Exception:  # noqa: BLE001 - best effort
            logging.debug('yt-dlp ön yüklemesi başarısız', exc_info=True)
        finally:
            _warm.set()
    threading.Thread(target=run, name='mt-ytdlp-warm', daemon=True).start()


def known_media_site(url: str) -> bool:
    """A site with its own yt-dlp extractor (a page, not a plain file): skip HEAD probing."""
    if is_youtube(url):
        return True
    try:
        return any(ie.suitable(url) for ie in _load_extractors())
    except Exception:  # noqa: BLE001
        return False


# --------------------------------------------------------------------------- cache
def _fresh(entry: tuple[float, dict] | None, ttl: float) -> dict | None:
    if entry and time.monotonic() - entry[0] < ttl:
        return entry[1]
    return None


def cached(url: str) -> dict | None:
    with _lock:
        info = _fresh(_cache.get(cache_key(url)), CACHE_TTL)
        return copy.deepcopy(info) if info else None


def remember(url: str, info: dict) -> None:
    with _lock:
        _cache[cache_key(url)] = (time.monotonic(), info)
        if len(_cache) > MAX_CACHE:
            oldest = sorted(_cache.items(), key=lambda item: item[1][0])[: len(_cache) - MAX_CACHE]
            for key, _ in oldest:
                _cache.pop(key, None)


def forget(url: str) -> None:
    with _lock:
        _cache.pop(cache_key(url), None)


def clear() -> None:
    global _limited_until
    with _lock:
        _cache.clear()
        _lists.clear()
        _limited_until = 0.0
    bot_clear()


def has(url: str) -> bool:
    """Whether fresh info is cached (without copying it)."""
    with _lock:
        return _fresh(_cache.get(cache_key(url)), CACHE_TTL) is not None


# --------------------------------------------------------------------------- rate limits
def is_rate_limited(exc: BaseException) -> bool:
    text = str(exc).lower()
    return 'http error 429' in text or 'too many requests' in text or 'rate-limited' in text


def rate_limit_left() -> float:
    """Seconds until pages should be read again after a 429 (0 = now)."""
    return max(0.0, _limited_until - time.monotonic())


def _note_rate_limit(exc: BaseException) -> None:
    global _limited_until
    if is_rate_limited(exc):
        _limited_until = time.monotonic() + RATE_LIMIT_PAUSE


# --------------------------------------------------------------------------- "not a bot"
def is_bot_check(text: object) -> bool:
    low = str(text).lower().replace('\u2019', "'")
    return 'not a bot' in low or 'bot olmadığınızı' in low


def set_pace(pace) -> None:
    global _pace
    _pace = pace


def bot_wait_left() -> float:
    """Seconds until a YouTube page should be tried again (0 = now)."""
    return max(0.0, _bot_until - time.monotonic())


def bot_blocked() -> bool:
    """The last answer of YouTube was the "not a bot" check (one page at a time may try)."""
    return _bot_streak > 0


def note_bot_check() -> float:
    """Remember the check; returns the pause. Answers of pages already on their way count once."""
    global _bot_until, _bot_streak
    with _lock:
        if _bot_until <= time.monotonic():
            _bot_until = time.monotonic() + BOT_PAUSES[min(_bot_streak, len(BOT_PAUSES) - 1)]
            _bot_streak += 1
    if _pace is not None:
        _pace.note_check()
    return bot_wait_left()


def bot_clear() -> None:
    """A page was read (or the user wants to try now): no more waiting."""
    global _bot_until, _bot_streak
    with _lock:
        _bot_until, _bot_streak = 0.0, 0


def bot_try_now() -> None:
    """End the pause but stay careful: one page first."""
    global _bot_until
    with _lock:
        _bot_until = 0.0


def set_browser(browser: str) -> None:
    """Read YouTube with this browser's own session (opt-in); '' / 'none' = without any."""
    global _browser
    value = '' if browser == 'none' else browser
    if value == _browser:
        return
    _browser = value
    with _lock:
        stale = list(_sessions)
        _sessions.clear()
    for session in stale:
        _close_session(session)
    bot_try_now()


def browser() -> str:
    return _browser


# --------------------------------------------------------------------------- empty pages
class NothingOffered(ValueError):
    """The page was read but offers no stream; the message says why (never cached)."""


class BotCheck(NothingOffered):
    """YouTube wants this address to prove that it is not a bot."""


_reasons = threading.local()


class _ReasonLogger:
    """Keeps the warnings yt-dlp gives for a page without formats (per thread)."""

    def debug(self, message):
        pass

    info = debug

    def warning(self, message):
        _reasons.lines = [*getattr(_reasons, 'lines', [])[-9:], str(message)]

    error = warning


BOT_CHECK = ('YouTube bu bağlantıda “bot değilim / oturum aç” doğrulaması istiyor. VPN / proxy sunucusunu değiştir ya da '
             'Ayarlar → İnce ayarlar bölümünden kendi YouTube oturumunu seç.')
BROWSER_FAILED = ('Seçili tarayıcının YouTube oturumu okunamadı. Tarayıcıda YouTube’a giriş yaptığından emin ol ya da '
                  'Ayarlar → İnce ayarlar → YouTube oturumu seçimini değiştir.')


def require_streams(info: dict, reason: str) -> None:
    if info.get('_type') in {'playlist', 'multi_video'} or info.get('formats') or info.get('url') \
            or info.get('subtitles') or info.get('automatic_captions'):
        return
    text = re.sub(r'https?://\S+', '', reason)
    if is_bot_check(text):
        raise BotCheck(BOT_CHECK)
    text = re.sub(r'^\s*(\[[^]]*\]\s*)?[\w-]*:?\s*', '', text).strip()[:200]
    raise NothingOffered('Kaynakta indirilebilir biçim bulunamadı.' + (f' ({text})' if text else ''))


# --------------------------------------------------------------------------- sessions
def _take_session(config: dict):
    """An idle warm session for this proxy, or a new one."""
    from yt_dlp import YoutubeDL

    proxy, stamp = (config.get('proxy'), config.get('cookiesfrombrowser')), time.monotonic()
    old = []
    found = None
    with _lock:
        for session in list(_sessions):
            if stamp - session['born'] > SESSION_TTL or session['uses'] >= SESSION_USES:
                _sessions.remove(session)
                old.append(session)
            elif found is None and session['proxy'] == proxy:
                _sessions.remove(session)
                found = session
    for session in old:
        _close_session(session)
    return found or {'ydl': YoutubeDL(config), 'proxy': proxy, 'born': stamp, 'uses': 0}


def _give_session(session: dict) -> None:
    session['uses'] += 1
    with _lock:
        if len(_sessions) < EXTRACT_PARALLEL:
            _sessions.append(session)
            return
    _close_session(session)


def _close_session(session: dict) -> None:
    try:
        session['ydl'].close()
    except Exception:  # noqa: BLE001 - best effort
        logging.debug('yt-dlp oturumu kapatılamadı', exc_info=True)


def _read_page(config: dict, url: str, reuse: bool) -> dict:
    from yt_dlp import YoutubeDL

    if not reuse:
        with YoutubeDL(config) as downloader:
            info = downloader.extract_info(url, download=False)
            return downloader.sanitize_info(info) if info else {}
    session = _take_session(config)
    try:
        info = session['ydl'].extract_info(url, download=False)
        info = session['ydl'].sanitize_info(info) if info else {}
    except BaseException:
        _close_session(session)          # never reuse a session that just failed
        raise
    _give_session(session)
    return info


# --------------------------------------------------------------------------- extraction
def base_config(url: str, page_url: str = '', headers: dict | None = None, proxy: str | None = None) -> dict:
    """yt-dlp options for metadata only (every format, no download)."""
    from .media_task import ytdlp_config

    config, _, _ = ytdlp_config(url, page_url, {'kind': 'video'}, 1, headers, inspect=True, proxy=proxy)
    config['logger'] = _ReasonLogger()
    add_session(url, config, headers)
    return config


def add_session(url: str, config: dict, headers: dict | None = None) -> None:
    """The browser session chosen in the settings, for YouTube only."""
    if _browser and is_youtube(url) and not (headers or {}).get('cookie') and not config.get('cookiesfrombrowser'):
        from ..sources import cookies_from_browser
        try:
            config['cookiesfrombrowser'] = cookies_from_browser(_browser)
        except ValueError as exc:
            raise NothingOffered(f'{BROWSER_FAILED} ({exc})') from None


def extract(url: str, page_url: str = '', headers: dict | None = None, *, refresh: bool = False,
            single: bool = True) -> dict:
    """Full (sanitized) yt-dlp info for ``url`` — from the cache unless ``refresh``.

    Concurrent calls for the same video wait for one extraction. Raises the yt-dlp error
    on failure (callers map it); ``ValueError`` for playlists when ``single``.
    """
    key = cache_key(url)
    while True:
        if not refresh:
            info = cached(url)
            if info is not None:
                return info
        with _lock:
            event = _inflight.get(key)
            if event is None:
                event = _inflight[key] = threading.Event()
                owner = True
            else:
                owner = False
        if owner:
            break
        event.wait(timeout=90)
        refresh = False  # the other extraction just refreshed it
        if cached(url) is None:
            # It failed: extract ourselves (once) so the caller sees the real error.
            with _lock:
                if key not in _inflight:
                    _inflight[key] = event = threading.Event()
                    break
    try:
        info = _extract_now(url, page_url, headers)
        if single and info.get('_type') in {'playlist', 'multi_video'}:
            raise ValueError('Tek bir kayıt bağlantısı kullanın.')
        remember(url, info)
        return copy.deepcopy(info)
    finally:
        with _lock:
            _inflight.pop(key, None)
        event.set()


def _extract_now(url: str, page_url: str, headers: dict | None) -> dict:
    with _extract_slots:
        return _extract_slot(url, page_url, headers)


def _extract_slot(url: str, page_url: str, headers: dict | None) -> dict:
    from ..transfer import is_network_error

    route, proxy = network.route_for(url)
    config = base_config(url, page_url, headers, network.ytdlp_proxy(proxy))
    # Sessions are shared only when nothing of one request (cookies, referer) belongs to them;
    # the chosen browser session is the same for all of YouTube.
    reuse = is_youtube(url) and not any((headers or {}).values())
    youtube = is_youtube(url)
    for attempt in range(2):
        try:
            _reasons.lines = []
            if youtube and _pace is not None:
                _pace.note_read()
            info = _read_page(config, url, reuse)
            if not info:
                raise ValueError('Kaynakta bilgi bulunamadı.')
            lines = getattr(_reasons, 'lines', [])
            bot = next((line for line in lines if is_bot_check(line)), '')
            require_streams(info, bot or (lines[-1] if lines else ''))
            if youtube:
                bot_clear()
            return info
        except Exception as exc:
            if youtube and not isinstance(exc, NothingOffered) and is_bot_check(exc):
                exc = BotCheck(BOT_CHECK)
            if isinstance(exc, BotCheck):
                note_bot_check()
                raise exc from None
            if type(exc).__name__ == 'CookieLoadError':
                raise NothingOffered(BROWSER_FAILED) from None
            _note_rate_limit(exc)
            if attempt or not is_network_error(exc):
                raise
            network.report_failure(route)
            new_route, new_proxy = network.route_for(url)
            if new_proxy == proxy:
                raise
            route, proxy = new_route, new_proxy
            config['proxy'] = network.ytdlp_proxy(proxy)
    raise RuntimeError('unreachable')


def read_ahead(url: str, page_url: str = '', headers: dict | None = None) -> bool:
    """Fill the cache (blocking); ``False`` when it was not possible or not welcome now."""
    try:
        if has(url):
            return True
        if rate_limit_left() or not known_media_site(url) or (is_youtube(url) and bot_blocked()):
            return False
        extract(url, page_url, headers)
        return True
    except Exception:  # noqa: BLE001 - the download reports real errors later
        logging.debug('Ön inceleme başarısız', exc_info=True)
        return False


def prefetch(url: str, page_url: str = '', headers: dict | None = None) -> None:
    """Warm the cache in the background (e.g. while the user picks a folder)."""
    def run():
        read_ahead(url, page_url, headers)
    threading.Thread(target=run, name='mt-prefetch', daemon=True).start()


STALE_SELECTION = ('requested_formats', 'requested_downloads', 'requested_subtitles', 'format', 'format_id',
                   'format_note', 'url', 'ext', 'protocol', 'vcodec', 'acodec', 'width', 'height', 'resolution',
                   'fps', 'tbr', 'vbr', 'abr', 'filesize', 'filesize_approx', 'fragments', 'http_headers',
                   'cookies', 'has_drm', 'available_at', 'manifest_url', 'downloader_options')


def select_formats(info: dict, config: dict) -> dict:
    """Run yt-dlp's format selection (``config['format']``) on cached info, offline.

    Returns the processed info: ``requested_formats`` for video+audio pairs, or the
    single chosen format's fields at top level.
    """
    from yt_dlp import YoutubeDL

    options = {key: value for key, value in config.items()
               if key in {'format', 'format_sort', 'format_sort_force', 'merge_output_format', 'logger', 'quiet',
                          'no_warnings', 'allow_multiple_video_streams', 'allow_multiple_audio_streams'}}
    options.update(skip_download=True, simulate=True, check_formats=False, noplaylist=True)
    info = copy.deepcopy(info)
    if info.get('formats'):
        # The cached page carries the selection yt-dlp made while reading it; left in place it
        # would win over a single-file choice (asked 360p → got the remembered 4K streams).
        for key in STALE_SELECTION:
            info.pop(key, None)
    with YoutubeDL(options) as downloader:
        return downloader.process_ie_result(info, download=False)


# --------------------------------------------------------------------------- lists
def _thumbnail(entry: dict) -> str:
    thumbs = entry.get('thumbnails') or []
    for thumb in thumbs:
        url = str(thumb.get('url') or '')
        if url.startswith('https://') and (thumb.get('width') or 0) >= 300:
            return url
    if thumbs:
        url = str(thumbs[-1].get('url') or '')
        return url if url.startswith('https://') else ''
    video = entry.get('id')
    return f'https://i.ytimg.com/vi/{video}/mqdefault.jpg' if isinstance(video, str) and VIDEO_ID.fullmatch(video) else ''


def _entry(entry: dict) -> dict | None:
    if not isinstance(entry, dict):
        return None
    video = str(entry.get('id') or '')
    url = str(entry.get('url') or entry.get('webpage_url') or '')
    if VIDEO_ID.fullmatch(video) and (not url or 'youtube' in url or url == video):
        url = watch_url(video)
    if not url.startswith(('http://', 'https://')):
        return None
    title = str(entry.get('title') or '').strip()
    if title in {'[Private video]', '[Deleted video]'}:
        return None
    duration = entry.get('duration')
    return {'id': video, 'url': url, 'title': title[:300] or video, 'duration': duration if isinstance(duration, (int, float)) else None,
            'thumbnail': _thumbnail(entry), 'channel': str(entry.get('channel') or entry.get('uploader') or '')[:200],
            'live': entry.get('live_status') in {'is_live', 'is_upcoming'},
            'short': bool(entry.get('short')) or '/shorts/' in str(entry.get('url') or ''),
            'was_live': entry.get('live_status') in {'was_live', 'post_live'}}


def _tag_shorts(entries: Any, tab: str) -> None:
    for entry in (entries or []) if tab == 'shorts' else []:
        if isinstance(entry, dict):
            entry['short'] = True


def _channel_uploads(config: dict, target: str, tab: str, limit: int) -> dict:
    """Channel tab → its uploads playlist (UULF / UUSH + channel id), ~3× faster.

    Returns ``{}`` when it cannot be used (the caller then lists the channel tab).
    """
    from yt_dlp import YoutubeDL

    try:
        head_config = {**config, 'playlistend': 1}
        with YoutubeDL(head_config) as downloader:
            head = downloader.extract_info(target, download=False) or {}
        channel = str(head.get('channel_id') or head.get('id') or '')
        if not CHANNEL_ID.fullmatch(channel):
            return {}
        info: dict = {}
        for part in (CHANNEL_TABS if tab == 'all' else (tab,)):
            left = limit - len(info.get('entries') or [])
            if left <= 0:
                break
            playlist = f'https://www.youtube.com/playlist?list={UPLOAD_PREFIXES.get(part, "UULF")}{channel[2:]}'
            try:
                with YoutubeDL({**config, 'playlistend': left}) as downloader:
                    read = downloader.extract_info(playlist, download=False)
                    read = downloader.sanitize_info(read) if read else {}
            except Exception as exc:  # noqa: BLE001
                # A channel without Shorts (or without videos) is fine; a lost connection is
                # not: half a channel must never pass for the whole.
                if tab == 'all' and MISSING_LIST.search(str(exc)):
                    continue
                raise
            if read.get('entries'):
                _tag_shorts(read['entries'], part)
                info = {**read, **info, 'entries': [*(info.get('entries') or []), *read['entries']]}
        if not info.get('entries'):
            return {}
        name = str(head.get('channel') or head.get('uploader') or head.get('title') or '')
        info['title'] = name or info.get('title')
        info['uploader'] = name or info.get('uploader')
        return info
    except Exception:  # noqa: BLE001 - fall back to the channel tab
        logging.debug('Kanal yükleme listesi okunamadı', exc_info=True)
        return {}


def _channel_tabs(config: dict, url: str) -> dict:
    """Fallback for ``all``: videos, then Shorts (a tab the channel does not have is skipped)."""
    from yt_dlp import YoutubeDL

    merged: dict = {}
    error: Exception | None = None
    for tab in CHANNEL_TABS:
        try:
            with YoutubeDL(config) as downloader:
                info = downloader.extract_info(channel_tab_url(url, tab), download=False)
                info = downloader.sanitize_info(info) if info else {}
        except Exception as exc:  # noqa: BLE001
            if not MISSING_LIST.search(str(exc)):
                raise
            error = exc
            continue
        _tag_shorts(info.get('entries'), tab)
        if not merged:
            merged = {**info, '_type': 'playlist', 'entries': []}
        merged['entries'] += info.get('entries') or []
    if not merged and error:
        raise error
    return merged


def list_entries(url: str, *, tab: str = 'videos', limit: int = MAX_LIST, refresh: bool = False) -> dict:
    """Entries of a playlist / channel / any yt-dlp list URL (flat, fast).

    Returns ``{"kind","title","uploader","url","count","entries":[{id,url,title,duration,thumbnail,channel}]}``.
    """
    from yt_dlp import YoutubeDL

    kind = list_kind(url) or 'playlist'
    target = channel_tab_url(url, tab) if kind == 'channel' else (mix_of(url) or playlist_of(url) or url)
    limit = max(1, min(MIX_LIMIT if mix_of(url) else MAX_LIST, int(limit)))
    key = f'{target}|{limit}'
    if not refresh:
        with _lock:
            hit = _fresh(_lists.get(key), LIST_TTL) or _fresh(_lists.get(f'{target}|complete'), LIST_TTL)
            if hit and hit['count'] > limit:
                hit = None
        if hit:
            return copy.deepcopy(hit)
    route, proxy = network.route_for(target)
    try:
        info = _list_info(url, target, kind, tab, limit, network.ytdlp_proxy(proxy))
    except Exception as exc:
        if type(exc).__name__ != 'CookieLoadError':
            raise
        # Lists are public: the browser session is only needed for the videos.
        info = _list_info(url, target, kind, tab, limit, network.ytdlp_proxy(proxy), session=False)
    if info.get('_type') not in {'playlist', 'multi_video'}:
        raise ValueError('Bu bağlantı bir oynatma listesi ya da kanal değil.')
    result = _list_result(info, target, kind, tab, limit)
    with _lock:
        _lists[key] = (time.monotonic(), result)
        if result['count'] < limit:      # everything fits: any larger limit has the same answer
            _lists[f'{target}|complete'] = _lists[key]
    return copy.deepcopy(result)


def _list_info(url: str, target: str, kind: str, tab: str, limit: int, proxy: str, *, session: bool = True) -> dict:
    from yt_dlp import YoutubeDL

    config = base_config(target, '', None, proxy)
    if not session:
        config.pop('cookiesfrombrowser', None)
    config.update(extract_flat='in_playlist', noplaylist=False, playlistend=limit, lazy_playlist=False)
    info: dict = {}
    if kind == 'channel' and tab != 'playlists':
        info = _channel_uploads(config, target, tab, limit)
    if not info and kind == 'channel' and tab == 'all':
        info = _channel_tabs(config, url)
    elif not info:
        with YoutubeDL(config) as downloader:
            info = downloader.extract_info(target, download=False)
            info = downloader.sanitize_info(info) if info else {}
        _tag_shorts(info.get('entries'), tab if kind == 'channel' else '')
    return info


def _list_result(info: dict, target: str, kind: str, tab: str, limit: int) -> dict:
    entries: list[dict] = []
    seen: set[str] = set()
    playlists = kind == 'channel' and tab == 'playlists'

    def walk(items):
        for item in items or []:
            if isinstance(item, dict) and item.get('_type') == 'playlist' and item.get('entries'):
                walk(item['entries'])  # channel root → nested tabs
                continue
            entry = _entry(item)
            if entry and playlists and list_kind(entry['url']) != 'playlist':
                continue
            if entry and kind == 'channel' and (entry['live'] or entry['was_live']):
                continue
            if entry and entry['url'] not in seen:
                seen.add(entry['url'])
                entries.append(entry)
            if len(entries) >= limit:
                return
    walk(info.get('entries'))
    title = str(info.get('title') or info.get('channel') or info.get('uploader') or 'Liste').strip()
    for suffix in (' - Videos', ' - Shorts', ' - Live', ' - Playlists', ' - Releases', ' - Podcasts'):
        if title.endswith(suffix):
            title = title[: -len(suffix)]
    return {'kind': 'playlists' if playlists else kind, 'title': title[:200], 'uploader': str(info.get('uploader') or info.get('channel') or '')[:200],
            'url': target, 'count': len(entries), 'entries': entries}
