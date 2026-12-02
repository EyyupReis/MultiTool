"""Multi-connection HTTP download engine (IDM style).

How it works

1. :meth:`SegmentedDownloader.probe` sends ``GET`` with ``Range: bytes=0-0`` to learn the
   size, whether byte ranges are honoured, the validators (ETag / Last-Modified), the
   content type and the server-suggested file name.
2. When ranges and the size are known, the ``.mtpart`` file is sized up front and split
   into up to N segments. Each worker thread downloads its own ``[start, end]`` range and
   writes it at the right offset (``os.pwrite``; ``seek`` + ``write`` on Windows).
3. When a worker runs out of work it splits the largest remaining segment in half and
   takes the upper half (dynamic splitting), so all connections stay busy until the end.
4. Progress is persisted to a ``.mtstate`` JSON file (0600) about once per second, so a
   pause or an application restart resumes where it left off. If the remote file changed
   (size / validator mismatch or ``If-Range`` answered with 200) the download restarts.
5. Network errors never fail a download while the network can still recover (IDM style):
   each connection retries with exponential backoff (capped at 30 s), reports the failure
   to :mod:`app.network` and re-resolves the route (system proxy / VPN / direct), so
   switching a VPN on or off mid-download just continues. The download fails only after
   ``stall_timeout`` (10 min) without a single byte — still resumable. A connection whose
   segment keeps getting transient HTTP errors retires while the others keep going.
   4xx responses other than 408/425/429 fail permanently; 401/403/410 after progress mean
   the (signed) link expired.
6. Servers without range support or without a known size get a single connection.
7. Speed limits: every chunk passes the global token bucket (settings) and, when set,
   the download's own bucket (``limit``); both can change while the download runs.
8. Progress snapshots carry per-segment ``active`` / ``speed_bps`` (IDM connection view)
   and the label of the network route in use.
9. Link refresh (``POST /api/downloads/{id}/refresh``): :func:`rebind_state` moves the
   saved state to a new URL with ``trust_size``, so the next run continues the existing
   ``.mtpart`` when only the size matches (new signed links usually change validators).
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
import errno
import ipaddress
import json
import logging
import os
from pathlib import Path
import re
import threading
import time
from typing import Any, Callable
from urllib.parse import urljoin, urlsplit

import httpx

from .. import network
from ..settings import atomic_write_json

MIN_SPLIT = 1024 * 1024
CHUNK_SIZE = 64 * 1024
STATE_VERSION = 1
MAX_DISPLAY_SEGMENTS = 32
MAX_REDIRECTS = 10
DEFAULT_USER_AGENT = ('Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) '
                      'Chrome/130.0 Safari/537.36 MultiTool/3.1')
STALL_TIMEOUT = 600.0   # fail after this long without any progress while the network is down
MAX_BACKOFF = 30.0
LINK_EXPIRED = 'İndirme bağlantısının süresi doldu. Sayfadan indirmeyi yeniden başlat; inen kısım korunur.'
WAITING_NETWORK = ('Bağlantı kesildi ({route}); ağ yolu yeniden denetleniyor. Bağlantı gelince kendiliğinden '
                   'devam eder; inen kısım korunuyor.')
_AUTO = object()
NETWORK_ERRNOS = {errno.ENETDOWN, errno.ENETUNREACH, errno.EHOSTUNREACH, errno.ECONNRESET,
                  errno.ECONNABORTED, errno.ECONNREFUSED, errno.ETIMEDOUT, errno.EPIPE}


class DownloadStopped(Exception):
    """The caller asked the download to stop (``pause``, ``cancel`` or ``shutdown``)."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


class DownloadFailed(Exception):
    """A download error with a user-facing (Turkish) message."""

    def __init__(self, message: str, *, permanent: bool = True, status: int | None = None,
                 network: bool = False):
        super().__init__(message)
        self.permanent = permanent
        self.status = status
        self.network = network  # the network was unreachable (auto-resumed when it returns)


class BotBlocked(DownloadFailed):
    """YouTube asks for the "not a bot" check; the manager waits instead of failing."""


class HTTPStatusFailure(Exception):
    """Unexpected HTTP status; retryable for 408/425/429/5xx."""

    def __init__(self, status: int):
        super().__init__(f'HTTP {status}')
        self.status = status


class _Restart(Exception):
    """Internal: the remote file changed or ranges stopped working; start over."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


@dataclass
class ProbeResult:
    size: int | None
    ranges: bool
    etag: str | None = None
    last_modified: str | None = None
    content_type: str | None = None
    disposition: str | None = None
    final_url: str = ''

    @property
    def validator(self) -> str | None:
        """Value usable in ``If-Range``: a strong ETag, else Last-Modified."""
        if self.etag and not self.etag.startswith('W/'):
            return self.etag
        return self.last_modified


@dataclass
class Segment:
    start: int
    end: int  # inclusive
    done: int = 0
    busy: bool = field(default=False, compare=False)       # a connection is working on it
    speed: float = field(default=0.0, compare=False)       # bytes/s (smoothed, supervisor-updated)
    last_done: int = field(default=0, compare=False)       # ``done`` at the previous speed sample

    @property
    def position(self) -> int:
        return self.start + self.done

    @property
    def remaining(self) -> int:
        return max(0, self.end - self.position + 1)


class RateLimiter:
    """Token bucket shared by every connection of every download. 0 = unlimited."""

    def __init__(self, bytes_per_second: int = 0):
        self._lock = threading.Lock()
        self._rate = max(0, int(bytes_per_second))
        self._tokens = 0.0
        self._stamp = time.monotonic()

    @property
    def rate(self) -> int:
        return self._rate

    def set_rate(self, bytes_per_second: int) -> None:
        with self._lock:
            self._rate = max(0, int(bytes_per_second))
            self._tokens = 0.0
            self._stamp = time.monotonic()

    def consume(self, amount: int, stopped: Callable[[], bool] = lambda: False) -> None:
        with self._lock:
            rate = self._rate
            if rate <= 0:
                return
            now = time.monotonic()
            # Allow at most ~0.25 s of burst, then go into "debt" and sleep it off.
            self._tokens = min(rate * 0.25, self._tokens + (now - self._stamp) * rate) - amount
            self._stamp = now
            delay = -self._tokens / rate if self._tokens < 0 else 0.0
        deadline = time.monotonic() + delay
        while not stopped() and (remaining := deadline - time.monotonic()) > 0:
            time.sleep(min(0.1, remaining))


def is_loopback(url: str) -> bool:
    host = (urlsplit(url).hostname or '').lower()
    if host == 'localhost':
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def is_retryable(error: BaseException) -> bool:
    """Network-level failures and transient HTTP statuses are retried."""
    if isinstance(error, HTTPStatusFailure):
        return error.status in {408, 425, 429} or error.status >= 500
    if isinstance(error, (httpx.UnsupportedProtocol, httpx.LocalProtocolError)):
        return False
    if isinstance(error, httpx.TransportError):
        return True
    if isinstance(error, (ConnectionError, TimeoutError)):
        return True
    if isinstance(error, OSError) and error.errno in NETWORK_ERRNOS:
        return True
    return False


def is_network_class(error: BaseException) -> bool:
    """Transport-level failure (no HTTP answer): the route may be broken, not the server."""
    return is_retryable(error) and not isinstance(error, HTTPStatusFailure)


def stalled_message(seconds: float) -> str:
    minutes = max(1, round(seconds / 60))
    return (f'İnternet bağlantısı {minutes} dakikadır kurulamadı. İndirilen kısım korunuyor; bağlantı '
            'gelince indirme kendiliğinden sürer, istersen “Devam”a da basabilirsin.')


def failure_message(error: BaseException) -> DownloadFailed:
    """Translate an exception into a user-facing failure (never includes the URL)."""
    if isinstance(error, DownloadFailed):
        return error
    if isinstance(error, HTTPStatusFailure):
        status = error.status
        if status == 404 or status == 410:
            text = f'Dosya sunucuda bulunamadı (HTTP {status}).'
        elif status in {401, 403}:
            text = (f'Sunucu erişimi reddetti (HTTP {status}). Bağlantının süresi dolmuş veya oturum '
                    'gerekiyor olabilir; indirmeyi tarayıcıdan yeniden başlat.')
        elif status >= 500 or status in {408, 425, 429}:
            text = f'Sunucu geçici olarak yanıt vermiyor (HTTP {status}). Daha sonra devam ettirebilirsin.'
        else:
            text = f'Sunucu isteği kabul etmedi (HTTP {status}).'
        return DownloadFailed(text, permanent=not is_retryable(error), status=status)
    if isinstance(error, OSError) and error.errno == errno.ENOSPC:
        return DownloadFailed('Diskte yeterli boş alan yok.')
    if isinstance(error, httpx.UnsupportedProtocol):
        return DownloadFailed('Bu bağlantı türü desteklenmiyor.')
    if isinstance(error, httpx.TooManyRedirects) or isinstance(error, _TooManyRedirects):
        return DownloadFailed('Bağlantı çok fazla yönlendirme yapıyor.')
    if is_retryable(error):
        return DownloadFailed('Bağlantı tekrar tekrar koptu. Ağı kontrol edip devam ettir; indirilen kısım korunuyor.',
                              permanent=False)
    if isinstance(error, OSError):
        return DownloadFailed(f'Dosya yazılamadı ({error.strerror or type(error).__name__}).')
    return DownloadFailed(f'İndirme tamamlanamadı ({type(error).__name__}).')


class _TooManyRedirects(Exception):
    pass


def parse_content_range(value: str | None) -> tuple[int | None, int | None, int | None]:
    """``bytes a-b/total`` → (a, b, total); unknown parts are ``None``."""
    match = re.fullmatch(r'\s*bytes\s+(?:(\d+)-(\d+)|\*)/(\d+|\*)\s*', value or '', re.IGNORECASE)
    if not match:
        return None, None, None
    start = int(match.group(1)) if match.group(1) else None
    end = int(match.group(2)) if match.group(2) else None
    total = int(match.group(3)) if match.group(3) != '*' else None
    return start, end, total


def build_headers(headers: dict[str, str] | None) -> dict[str, str]:
    """Browser-like request headers from extension-supplied cookie / UA / referer."""
    headers = headers or {}
    result = {'User-Agent': headers.get('user_agent') or DEFAULT_USER_AGENT,
              'Accept': '*/*', 'Accept-Encoding': 'identity'}
    if headers.get('cookie'):
        result['Cookie'] = headers['cookie']
    if headers.get('authorization'):
        result['Authorization'] = headers['authorization']
    if headers.get('referer'):
        result['Referer'] = headers['referer']
    return result


def make_client(url: str, connections: int = 1, timeout: float = 20.0, proxy: Any = _AUTO) -> httpx.Client:
    """httpx client for ``url`` using the automatically detected route.

    ``proxy`` defaults to :func:`app.network.route_for` (system proxy / VPN client /
    direct; loopback and private hosts always direct). Environment proxy variables are
    never applied implicitly (``trust_env=False``): the route decides.
    """
    if proxy is _AUTO:
        _, proxy = network.route_for(url)
    return httpx.Client(
        proxy=proxy,
        follow_redirects=False,
        trust_env=False,
        timeout=httpx.Timeout(timeout, connect=min(timeout, 15.0)),
        limits=httpx.Limits(max_connections=connections + 2, max_keepalive_connections=connections + 2),
    )


def open_stream(client: httpx.Client, url: str, headers: dict[str, str], method: str = 'GET') -> httpx.Response:
    """Send a streamed request, following redirects manually.

    Cookies and credentials supplied for the original site are dropped (``Cookie`` and
    ``Authorization``) as soon as a redirect leaves the original origin.
    The caller must close the returned response.
    """
    origin = urlsplit(url)[:2]
    current = url
    for _ in range(MAX_REDIRECTS + 1):
        request_headers = dict(headers)
        if urlsplit(current)[:2] != origin:
            request_headers.pop('Cookie', None)
            request_headers.pop('Authorization', None)
        response = client.send(client.build_request(method, current, headers=request_headers), stream=True)
        if response.status_code in {301, 302, 303, 307, 308} and response.headers.get('location'):
            location = urljoin(current, response.headers['location'])
            response.close()
            if urlsplit(location).scheme not in {'http', 'https'}:
                raise DownloadFailed('Bağlantı desteklenmeyen bir adrese yönlendiriyor.')
            current = location
            continue
        return response
    raise _TooManyRedirects()


def probe_url(client: httpx.Client, url: str, headers: dict[str, str]) -> ProbeResult:
    """Learn size / range support / validators with ``GET Range: bytes=0-0``."""
    response = open_stream(client, url, {**headers, 'Range': 'bytes=0-0'})
    try:
        status = response.status_code
        h = response.headers
        result = ProbeResult(size=None, ranges=False, etag=h.get('etag'), last_modified=h.get('last-modified'),
                             content_type=h.get('content-type'), disposition=h.get('content-disposition'),
                             final_url=str(response.url))
        if status == 416:
            _, _, total = parse_content_range(h.get('content-range'))
            result.size, result.ranges = (total, True) if total is not None else (None, False)
            return result
        if status >= 400:
            raise HTTPStatusFailure(status)
        if status == 206:
            _, _, total = parse_content_range(h.get('content-range'))
            result.size, result.ranges = total, total is not None
        else:
            length = h.get('content-length')
            if length and length.isdigit() and not h.get('content-encoding'):
                result.size = int(length)
        return result
    finally:
        response.close()


ProgressCallback = Callable[[dict[str, Any]], None]


class SegmentedDownloader:
    """Download one URL into ``part_path`` with resumable multi-connection transfer."""

    def __init__(self, url: str, part_path: Path, state_path: Path, *,
                 headers: dict[str, str] | None = None, connections: int = 8,
                 limiter: RateLimiter | None = None, limit: RateLimiter | None = None, on_progress: ProgressCallback | None = None,
                 should_stop: Callable[[], str | None] | None = None,
                 min_split: int = MIN_SPLIT, max_retries: int = 8, backoff: float = 1.0,
                 timeout: float = 20.0, progress_interval: float = 0.5, save_interval: float = 1.0,
                 stall_timeout: float = STALL_TIMEOUT, max_backoff: float = MAX_BACKOFF,
                 route_for: Callable[[str], tuple[Any, str | None]] | None = None,
                 report_failure: Callable[[Any], None] | None = None,
                 on_message: Callable[[str | None], None] | None = None,
                 max_request: int = 0, state_key: str | None = None, trust_size: bool = False):
        """``max_retries`` bounds consecutive transient *HTTP* errors (5xx/429) per connection;
        network errors are retried until ``stall_timeout`` passes without progress.
        ``route_for`` / ``report_failure`` default to :mod:`app.network`; ``on_message``
        receives a waiting-for-network notice (``None`` once data flows again).

        ``max_request`` caps the bytes asked for in one HTTP request (0 = whole segment);
        YouTube / googlevideo throttles long ranges, so its streams use ~10 MB requests on
        many connections. ``state_key`` identifies the saved state instead of the URL (signed
        stream URLs change when re-extracted) and ``trust_size`` resumes when only the size
        matches."""
        self.url = url
        self.part_path = Path(part_path)
        self.state_path = Path(state_path)
        self.request_headers = build_headers(headers)
        self.connections = max(1, min(32, int(connections)))
        self.limiter = limiter or RateLimiter(0)
        # Global bucket first, then this download's own bucket (per-download speed limit).
        self.limiters = [self.limiter] + ([limit] if limit is not None else [])
        self.on_progress = on_progress or (lambda snapshot: None)
        self.should_stop = should_stop or (lambda: None)
        self.min_split = max(1, int(min_split))
        self.max_retries = max_retries
        self.backoff = backoff
        self.timeout = timeout
        self.progress_interval = progress_interval
        self.save_interval = save_interval
        self.stall_timeout = stall_timeout
        self.max_backoff = max_backoff
        self.route_for = route_for or network.route_for
        self.report_failure = report_failure or network.report_failure
        self.on_message = on_message or (lambda text: None)
        self.max_request = max(0, int(max_request or 0))
        self.state_key = state_key or url
        self.trust_size = trust_size

        self.probe_result: ProbeResult | None = None
        self.segments: list[Segment] = []
        self.single = False
        self.downloaded = 0
        self._lock = threading.Lock()
        self._abort = threading.Event()
        self._stop_reason: str | None = None
        self._errors: list[BaseException] = []
        self._fd: int | None = None
        self._active = 0
        self._responses: set[httpx.Response] = set()
        self._samples: deque[tuple[float, int]] = deque(maxlen=64)
        # Route handling: one client per proxy; a failed route is re-resolved by the next request.
        self._route_lock = threading.Lock()
        self._route: Any = None
        self._proxy: str | None = None
        self._clients: dict[str | None, httpx.Client] = {}
        self._live = 0                      # workers that have not retired
        self._worker_state = threading.local()
        self._trouble_since: float | None = None  # first network error since the last progress
        self._trouble_label = ''                   # route that failed (for the waiting notice)
        self._last_error: BaseException | None = None
        self._stalled = False

    # ------------------------------------------------------------------ public API
    def probe(self) -> ProbeResult:
        """Probe the URL and remember the result.

        Transient HTTP errors are retried a few times; network errors are retried (with
        route re-detection) until ``stall_timeout`` passes, so starting or resuming while
        the VPN / Wi-Fi is still connecting simply waits.
        """
        attempt = 0
        started = time.monotonic()
        waiting = False
        try:
            while True:
                self._check_stop()
                client, route = self._client()
                try:
                    self.probe_result = probe_url(client, self.url, self.request_headers)
                    if waiting:
                        self.on_message(None)
                    return self.probe_result
                except Exception as exc:
                    if isinstance(exc, DownloadFailed) or not is_retryable(exc):
                        if isinstance(exc, HTTPStatusFailure) and exc.status in {401, 403, 410} and self._had_progress():
                            raise DownloadFailed(LINK_EXPIRED, status=exc.status) from exc
                        raise failure_message(exc) from exc
                    attempt += 1
                    if is_network_class(exc):
                        self._network_trouble(route)
                        if time.monotonic() - started >= self.stall_timeout:
                            raise DownloadFailed(stalled_message(self.stall_timeout), permanent=False,
                                                 network=True) from exc
                        if not waiting:
                            waiting = True
                            self.on_message(WAITING_NETWORK.format(route=getattr(route, 'label', '') or 'ağ'))
                    elif attempt > min(3, self.max_retries):
                        raise failure_message(exc) from exc
                    self._sleep(self._delay(attempt), self._check_stop_flag)
        finally:
            self._close_clients()

    def run(self) -> ProbeResult:
        """Download completely into ``part_path``; raises DownloadStopped/DownloadFailed."""
        try:
            return self._run()
        finally:
            self._close_clients()

    def _run(self) -> ProbeResult:
        probe = self.probe_result or self.probe()
        for _ in range(3):
            try:
                if probe.ranges and probe.size:
                    self._run_segmented(probe)
                else:
                    self._run_single(probe)
                self.state_path.unlink(missing_ok=True)
                return probe
            except _Restart as restart:
                logging.info('İndirme baştan başlatılıyor: %s', restart.reason)
                self.discard()
                probe = self.probe()
                if restart.reason == 'no_ranges':
                    probe.ranges = False
        raise DownloadFailed('Sunucudaki dosya indirme sırasında sürekli değişiyor.')

    def discard(self) -> None:
        """Remove partial data and state."""
        self.part_path.unlink(missing_ok=True)
        self.state_path.unlink(missing_ok=True)
        with self._lock:
            self.segments = []
            self.downloaded = 0

    def snapshot(self) -> dict[str, Any]:
        """Current progress in the shape of the download record fields."""
        with self._lock:
            total = self.probe_result.size if self.probe_result else None
            downloaded = self.downloaded
            active = self._active
            segments = display_segments(self.segments)
        speed = self._speed(downloaded)
        eta = round((total - downloaded) / speed) if total and speed > 0 else None
        snapshot = {'downloaded_bytes': downloaded, 'total_bytes': total, 'speed_bps': speed,
                    'eta_seconds': eta, 'active_connections': active, 'segments': segments,
                    'resumable': bool(self.probe_result and self.probe_result.ranges and self.probe_result.size)}
        label = getattr(self._route, 'label', None)
        if label:
            snapshot['route_label'] = label
        return snapshot

    # ------------------------------------------------------------------ segmented mode
    def _run_segmented(self, probe: ProbeResult) -> None:
        size = probe.size
        assert size
        state = self._load_state()
        resumed = False
        if (state and state.get('mode') == 'segmented' and state.get('size') == size
                and (state.get('trust_size') or self.trust_size or self._validators_match(state, probe)) and self.part_path.is_file()
                and self.part_path.stat().st_size == size):
            try:
                segments = [Segment(int(a), int(b), int(c)) for a, b, c in state['segments']]
                if all(0 <= s.start <= s.end + 1 and 0 <= s.done <= s.end - s.start + 1 and s.end < size
                       for s in segments):
                    self.segments = segments
                    resumed = True
            except (TypeError, ValueError, KeyError):
                resumed = False
        if not resumed:
            self.discard()
            self.part_path.parent.mkdir(parents=True, exist_ok=True)
            self.segments = self._initial_segments(size)
        self.downloaded = sum(segment.done for segment in self.segments)
        self._fd = os.open(self.part_path, os.O_RDWR | os.O_CREAT | getattr(os, 'O_BINARY', 0), 0o600)
        try:
            if not resumed:
                os.ftruncate(self._fd, size)  # sized (sparse) up front; workers write in place
            self._save_state()
            workers = min(self.connections, max(1, sum(1 for s in self.segments if s.remaining)))
            self._supervise([self._segment_worker] * workers)
            if any(segment.remaining for segment in self.segments):
                raise DownloadFailed('İndirme eksik kaldı; devam ettirerek tamamlayabilirsin.', permanent=False)
            os.fsync(self._fd)
        finally:
            self._close_fd()

    def _initial_segments(self, size: int) -> list[Segment]:
        count = max(1, min(self.connections, size // self.min_split or 1))
        step = size // count
        segments = []
        for index in range(count):
            start = index * step
            end = size - 1 if index == count - 1 else start + step - 1
            segments.append(Segment(start, end))
        return segments

    def _claim(self) -> Segment | None:
        """Assign an idle segment, or split the largest busy one (dynamic splitting)."""
        with self._lock:
            for segment in self.segments:
                if not segment.busy and segment.remaining:
                    segment.busy = True
                    return segment
            candidates = [s for s in self.segments if s.busy and s.remaining >= 2 * self.min_split]
            if not candidates:
                return None
            largest = max(candidates, key=lambda s: s.remaining)
            middle = largest.position + largest.remaining // 2
            new = Segment(middle, largest.end, busy=True)
            largest.end = middle - 1
            self.segments.insert(self.segments.index(largest) + 1, new)
            return new

    def _segment_worker(self) -> None:
        validator = self.probe_result.validator if self.probe_result else None
        while not self._abort.is_set():
            segment = self._claim()
            if segment is None:
                return
            try:
                if not self._fetch_segment(segment, validator):
                    return  # this connection retired; the segment goes back to the pool
            finally:
                with self._lock:
                    segment.busy = False

    def _fetch_segment(self, segment: Segment, validator: str | None) -> bool:
        """Download one segment; False when this connection retires (others continue)."""
        attempt = 0
        size = self.probe_result.size if self.probe_result else None
        while not self._abort.is_set():
            with self._lock:
                start, end = segment.position, segment.end
            if start > end:
                return True
            request_end = min(end, start + self.max_request - 1) if self.max_request else end
            headers = {**self.request_headers, 'Range': f'bytes={start}-{request_end}'}
            if validator:
                headers['If-Range'] = validator
            client, route = self._client()
            progressed = False
            try:
                response = self._open(client, headers)
                try:
                    if response.status_code == 200:
                        raise _Restart('changed' if validator else 'no_ranges')
                    if response.status_code == 416:
                        raise _Restart('changed')
                    if response.status_code != 206:
                        raise HTTPStatusFailure(response.status_code)
                    first, _, total = parse_content_range(response.headers.get('content-range'))
                    if total is not None and size is not None and total != size:
                        raise _Restart('changed')
                    if first != start:
                        raise _Restart('no_ranges')
                    for chunk in response.iter_raw(CHUNK_SIZE):
                        if self._abort.is_set():
                            return True
                        self._throttle(len(chunk))
                        written, finished = self._write_segment(segment, chunk)
                        if written:
                            progressed = True
                        if finished:
                            return True
                finally:
                    self._release(response)
                if self._abort.is_set():
                    return True
                with self._lock:
                    if not segment.remaining:
                        return True
                    position = segment.position
                if request_end < end and position > request_end:
                    attempt = 0  # this request's slice is done; ask for the next one
                    continue
                raise httpx.ReadError('Sunucu bağlantıyı parça tamamlanmadan kapattı.')
            except _Restart:
                raise
            except Exception as exc:
                if self._abort.is_set():
                    return True
                attempt = self._handle_error(exc, route, attempt, progressed)
                if attempt < 0:
                    return False
                self._sleep(self._delay(attempt), self._abort.is_set)
        return True

    def _write_segment(self, segment: Segment, chunk: bytes) -> tuple[int, bool]:
        """Write ``chunk`` at the segment position, clamped to the (possibly split) end."""
        with self._lock:
            if self._abort.is_set() or self._fd is None:
                return 0, True
            allowed = segment.remaining
            data = chunk[:allowed]
            if data:
                self._pwrite(data, segment.position)
                segment.done += len(data)
                self.downloaded += len(data)
            return len(data), segment.remaining == 0

    def _pwrite(self, data: bytes, offset: int) -> None:
        assert self._fd is not None
        view = memoryview(data)
        if hasattr(os, 'pwrite'):
            while view:
                written = os.pwrite(self._fd, view, offset)
                view, offset = view[written:], offset + written
        else:  # Windows: the caller holds self._lock, so seek + write is safe.
            os.lseek(self._fd, offset, os.SEEK_SET)
            while view:
                written = os.write(self._fd, view)
                view = view[written:]

    # ------------------------------------------------------------------ single connection
    def _run_single(self, probe: ProbeResult) -> None:
        state = self._load_state()
        offset = 0
        if (probe.ranges and state and state.get('mode') == 'single' and state.get('size') == probe.size
                and (state.get('trust_size') or self.trust_size or self._validators_match(state, probe)) and self.part_path.is_file()):
            offset = min(int(state.get('done') or 0), self.part_path.stat().st_size)
        else:
            self.discard()
        self.part_path.parent.mkdir(parents=True, exist_ok=True)
        self.single = True
        self._fd = os.open(self.part_path, os.O_RDWR | os.O_CREAT | getattr(os, 'O_BINARY', 0), 0o600)
        try:
            os.ftruncate(self._fd, offset)
            end = (probe.size - 1) if probe.size else -1
            self.segments = [Segment(0, end if end >= 0 else max(offset - 1, 0), offset)]
            self.downloaded = offset
            self._save_state()
            self._supervise([self._single_worker])
            if probe.size is not None and self.downloaded != probe.size:
                raise DownloadFailed('İndirme eksik kaldı; devam ettirerek tamamlayabilirsin.', permanent=False)
            os.fsync(self._fd)
        finally:
            self._close_fd()

    def _single_worker(self) -> None:
        with self._lock:
            if self.segments:
                self.segments[0].busy = True
        try:
            self._single_loop()
        finally:
            with self._lock:
                if self.segments:
                    self.segments[0].busy = False

    def _single_loop(self) -> None:
        probe = self.probe_result
        assert probe is not None
        attempt = 0
        while not self._abort.is_set():
            client, route = self._client()
            headers = dict(self.request_headers)
            with self._lock:
                offset = self.downloaded
            if offset and probe.ranges:
                headers['Range'] = f'bytes={offset}-'
                if probe.validator:
                    headers['If-Range'] = probe.validator
            progressed = False
            try:
                response = self._open(client, headers)
                try:
                    if response.status_code >= 400:
                        raise HTTPStatusFailure(response.status_code)
                    if response.status_code == 200 and offset:
                        self._reset_single()  # server sent the whole file again
                    elif response.status_code == 206:
                        first, _, _ = parse_content_range(response.headers.get('content-range'))
                        if first != offset:
                            self._reset_single()
                            continue
                    for chunk in response.iter_raw(CHUNK_SIZE):
                        if self._abort.is_set():
                            return
                        self._throttle(len(chunk))
                        with self._lock:
                            if self._abort.is_set() or self._fd is None:
                                return
                            self._pwrite(chunk, self.downloaded)
                            self.downloaded += len(chunk)
                            segment = self.segments[0]
                            segment.done = self.downloaded
                            if probe.size is None:
                                segment.end = max(segment.end, self.downloaded - 1)
                        progressed = True
                finally:
                    self._release(response)
                if self._abort.is_set():
                    return
                if probe.size is None or self.downloaded >= probe.size:
                    return
                raise httpx.ReadError('Sunucu bağlantıyı dosya tamamlanmadan kapattı.')
            except Exception as exc:
                if self._abort.is_set():
                    return
                attempt = self._handle_error(exc, route, attempt, progressed, may_retire=False)
                if not probe.ranges:
                    self._reset_single()
                self._sleep(self._delay(attempt), self._abort.is_set)

    def _reset_single(self) -> None:
        with self._lock:
            if self._fd is not None:
                os.ftruncate(self._fd, 0)
            self.downloaded = 0
            if self.segments:
                self.segments[0].done = 0

    # ------------------------------------------------------------------ supervision
    def _supervise(self, targets: list[Callable[[], None]]) -> None:
        """Run worker threads, publish progress, persist state and honour stop requests.

        Also the IDM-style watchdog: while the network is down the workers keep retrying;
        after ``stall_timeout`` without any new byte the download fails (resumable).
        """
        self._abort.clear()
        self._errors = []
        self._stalled = False
        self._trouble_since = None
        self._samples.clear()
        self._samples.append((time.monotonic(), self.downloaded))
        with self._lock:
            self._live = len(targets)
            for segment in self.segments:
                segment.last_done, segment.speed = segment.done, 0.0
        sampled_at = time.monotonic()
        threads = [threading.Thread(target=self._guard, args=(target,), daemon=True,
                                    name=f'mt-segment-{index}') for index, target in enumerate(targets)]
        for thread in threads:
            thread.start()
        last_progress = last_save = 0.0
        progress_bytes, progress_at = self.downloaded, time.monotonic()
        notified = False
        while any(thread.is_alive() for thread in threads):
            reason = self.should_stop()
            if reason and not self._abort.is_set():
                self._stop_reason = reason
                self._abort_all()
            now = time.monotonic()
            if self.downloaded != progress_bytes:
                progress_bytes, progress_at = self.downloaded, now
                with self._lock:
                    self._trouble_since = None
                if notified:
                    notified = False
                    self.on_message(None)
            trouble = self._trouble_since
            if trouble is not None and not notified and not self._abort.is_set():
                notified = True
                self.on_message(WAITING_NETWORK.format(route=self._trouble_label or 'ağ'))
            if (trouble is not None and now - progress_at >= self.stall_timeout
                    and not self._abort.is_set()):
                self._stalled = True
                self._abort_all()
            if now - last_progress >= self.progress_interval:
                last_progress = now
                self._samples.append((now, self.downloaded))
                self._sample_segments(now - sampled_at)
                sampled_at = now
                self._publish()
            if now - last_save >= self.save_interval:
                last_save = now
                self._save_state()
            time.sleep(0.05)
        with self._lock:
            self._active = 0
            for segment in self.segments:
                segment.speed = 0.0
        if notified and self.downloaded != progress_bytes:
            self.on_message(None)  # data flowed again right before the workers finished
        self._save_state()
        if self._stop_reason:
            self._publish()
            raise DownloadStopped(self._stop_reason)
        restart = next((error for error in self._errors if isinstance(error, _Restart)), None)
        if restart:
            raise restart
        if self._stalled:
            self._publish()
            raise DownloadFailed(stalled_message(self.stall_timeout), permanent=False, network=True)
        if self._errors:
            error = self._errors[0]
            if isinstance(error, HTTPStatusFailure) and error.status in {401, 403, 410} and self.downloaded > 0:
                raise DownloadFailed(LINK_EXPIRED, status=error.status) from error
            raise failure_message(error) from error
        self._samples.append((time.monotonic(), self.downloaded))
        self._publish()

    def _sample_segments(self, elapsed: float) -> None:
        """Per-segment speed (exponentially smoothed) for the connection view."""
        if elapsed <= 0:
            return
        with self._lock:
            for segment in self.segments:
                current = max(0, segment.done - segment.last_done) / elapsed
                segment.last_done = segment.done
                if not segment.remaining:
                    segment.speed = 0.0
                elif segment.speed:
                    segment.speed = 0.6 * current + 0.4 * segment.speed
                else:
                    segment.speed = current

    def _throttle(self, amount: int) -> None:
        for limiter in self.limiters:
            limiter.consume(amount, self._abort.is_set)

    def _guard(self, target: Callable[[], None]) -> None:
        with self._lock:
            self._active += 1
        self._worker_state.retired = False
        try:
            target()
        except BaseException as exc:  # noqa: BLE001 - reported by the supervisor
            if not self._abort.is_set() or isinstance(exc, _Restart):
                self._errors.append(exc)
            self._abort_all()
        finally:
            with self._lock:
                self._active -= 1
                if not self._worker_state.retired:
                    self._live -= 1

    # ------------------------------------------------------------------ errors and routes
    def _handle_error(self, exc: BaseException, route: Any, attempt: int, progressed: bool,
                      may_retire: bool = True) -> int:
        """Classify a request failure; returns the next attempt number (-1 = retire).

        Raises for permanent errors. Network-class errors never raise here: the route is
        reported and re-resolved, and the supervisor's stall watchdog decides when to stop.
        """
        if not is_retryable(exc):
            raise exc
        self._last_error = exc
        attempt = 1 if progressed else attempt + 1
        if is_network_class(exc):
            self._network_trouble(route)
            return attempt
        if attempt > self.max_retries:
            if may_retire and self._retire():
                return -1
            raise exc
        return attempt

    def _retire(self) -> bool:
        """Let this connection stop if others are still working (they take over its segment)."""
        with self._lock:
            if self._live > 1:
                self._live -= 1
                self._worker_state.retired = True
                return True
        return False

    def _client(self) -> tuple[httpx.Client, Any]:
        """HTTP client for the current route (resolved lazily; blocking detection is fine here)."""
        with self._route_lock:
            if self._route is None:
                self._route, self._proxy = self.route_for(self.url)
            client = self._clients.get(self._proxy)
            if client is None:
                client = make_client(self.url, self.connections, self.timeout, proxy=self._proxy)
                self._clients[self._proxy] = client
            return client, self._route

    def _network_trouble(self, route: Any) -> None:
        """A request on ``route`` failed at network level: report it and re-resolve once."""
        with self._lock:
            if self._trouble_since is None:
                self._trouble_since = time.monotonic()
                self._trouble_label = getattr(route, 'label', '') or ''
        with self._route_lock:
            if route is not self._route:
                return  # another connection already re-resolved the route
            try:
                self.report_failure(route)
            except Exception:  # noqa: BLE001
                logging.debug('Ağ hatası bildirilemedi', exc_info=True)
            self._route = None

    def _close_clients(self) -> None:
        with self._route_lock:
            clients = list(self._clients.values())
            self._clients.clear()
            self._route = None
        for client in clients:
            try:
                client.close()
            except Exception:  # noqa: BLE001
                pass

    def _had_progress(self) -> bool:
        if self.downloaded > 0:
            return True
        state = self._load_state()
        if not state:
            return False
        if state.get('mode') == 'single':
            return bool(state.get('done'))
        return any(int(done) > 0 for _, _, done in state.get('segments') or [])

    def _abort_all(self) -> None:
        self._abort.set()
        with self._lock:
            responses = list(self._responses)
        for response in responses:  # unblock reads so pause/cancel is immediate
            try:
                response.close()
            except Exception:
                pass

    def _open(self, client: httpx.Client, headers: dict[str, str]) -> httpx.Response:
        response = open_stream(client, self.url, headers)
        with self._lock:
            self._responses.add(response)
        if self._abort.is_set():
            self._release(response)
            raise DownloadStopped('abort')
        return response

    def _release(self, response: httpx.Response) -> None:
        with self._lock:
            self._responses.discard(response)
        try:
            response.close()
        except Exception:
            pass

    def _publish(self) -> None:
        try:
            self.on_progress(self.snapshot())
        except Exception:
            logging.exception('İlerleme bildirimi başarısız oldu.')

    def _speed(self, downloaded: int) -> int:
        samples = [sample for sample in self._samples if time.monotonic() - sample[0] <= 4]
        if len(samples) < 2:
            return 0
        (t0, b0), (t1, b1) = samples[0], samples[-1]
        return max(0, int((b1 - b0) / (t1 - t0))) if t1 > t0 else 0

    # ------------------------------------------------------------------ state file
    def _validators_match(self, state: dict, probe: ProbeResult) -> bool:
        if state.get('etag') and probe.etag:
            return state['etag'] == probe.etag
        if state.get('last_modified') and probe.last_modified:
            return state['last_modified'] == probe.last_modified
        return not state.get('etag') and not probe.etag

    def _load_state(self) -> dict | None:
        try:
            state = json.loads(self.state_path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            return None
        if not isinstance(state, dict) or state.get('version') != STATE_VERSION or state.get('url') != self.state_key:
            return None
        return state

    def _save_state(self) -> None:
        probe = self.probe_result
        if probe is None:
            return
        with self._lock:
            state = {'version': STATE_VERSION, 'url': self.state_key, 'size': probe.size,
                     'etag': probe.etag, 'last_modified': probe.last_modified, 'ranges': probe.ranges}
            if self.single:
                state.update(mode='single', done=self.downloaded)
            else:
                state.update(mode='segmented',
                             segments=[[s.start, s.end, s.done] for s in coalesce(self.segments)])
        try:
            atomic_write_json(self.state_path, state)
        except OSError:
            logging.warning('İndirme durumu kaydedilemedi.')

    # ------------------------------------------------------------------ helpers
    def _close_fd(self) -> None:
        with self._lock:
            if self._fd is not None:
                os.close(self._fd)
                self._fd = None

    def _delay(self, attempt: int) -> float:
        return min(self.max_backoff, self.backoff * (2 ** max(0, min(attempt, 30) - 1)))

    def _check_stop_flag(self) -> bool:
        return bool(self.should_stop())

    def _check_stop(self) -> None:
        reason = self.should_stop()
        if reason:
            raise DownloadStopped(reason)

    @staticmethod
    def _sleep(seconds: float, stopped: Callable[[], bool]) -> None:
        deadline = time.monotonic() + seconds
        while not stopped() and (remaining := deadline - time.monotonic()) > 0:
            time.sleep(min(0.1, remaining))


def coalesce(segments: list[Segment]) -> list[Segment]:
    """Merge a fully downloaded segment into the contiguous segment that follows it."""
    ordered = sorted(segments, key=lambda s: s.start)
    result: list[Segment] = []
    for segment in ordered:
        current = Segment(segment.start, segment.end, segment.done, busy=segment.busy, speed=segment.speed)
        if result and result[-1].remaining == 0 and result[-1].end + 1 == current.start:
            previous = result.pop()
            current = Segment(previous.start, current.end, previous.done + current.done,
                              busy=current.busy, speed=current.speed)
        result.append(current)
    return result


def display_segments(segments: list[Segment], limit: int = MAX_DISPLAY_SEGMENTS) -> list[dict[str, Any]]:
    """At most ``limit`` segments for the IDM-like progress bar / connection table."""
    merged = coalesce(segments)
    if len(merged) > limit:
        size = -(-len(merged) // limit)
        grouped = []
        for index in range(0, len(merged), size):
            group = merged[index:index + size]
            grouped.append(Segment(group[0].start, group[-1].end, sum(s.done for s in group),
                                   busy=any(s.busy for s in group), speed=sum(s.speed for s in group)))
        merged = grouped
    return [{'start': s.start, 'end': s.end, 'done': s.done, 'active': bool(s.busy and s.remaining),
             'speed_bps': int(s.speed) if s.busy and s.remaining else 0} for s in merged]


def rebind_state(state_path: Path, new_url: str) -> bool:
    """Point a saved ``.mtstate`` at ``new_url`` (link refresh).

    The size was already checked by the caller; ``trust_size`` lets the next run keep the
    partial data even when the new link reports different validators. The flag is
    dropped by the next state save (which records the new validators).
    """
    try:
        state = json.loads(Path(state_path).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return False
    if not isinstance(state, dict) or state.get('version') != STATE_VERSION:
        return False
    state.update(url=new_url, trust_size=True)
    atomic_write_json(Path(state_path), state)
    return True
