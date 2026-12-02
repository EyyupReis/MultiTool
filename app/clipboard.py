"""Clipboard monitoring (IDM "monitor clipboard"): offer copied download links.

Every :data:`POLL_INTERVAL` seconds the clipboard text is read — Wayland ``wl-paste -n``,
X11 ``xclip -o -selection clipboard`` / ``xsel -bo``, Windows through ``ctypes`` — and when
it changed to a new http(s) URL that

* ends with a known downloadable extension (video, audio, archive, program, document …;
  web pages, scripts, plain text and images are ignored), or
* is a supported video page (YouTube watch / shorts / youtu.be, Vimeo, Dailymotion,
  Twitch videos and clips …),

the mini window opens in "add" mode (``/mini?add=<url>``). Each URL is offered once (the
last :data:`MEMORY` URLs are remembered) and whatever is on the clipboard when the monitor
starts — or is re-enabled — is ignored. Without a clipboard tool the monitor stays off.

``MULTITOOL_NO_CLIPBOARD=1`` keeps it from starting (test / development servers).
"""
from __future__ import annotations

from collections import OrderedDict
import logging
import os
import re
import shutil
import subprocess
import threading
from typing import Callable
from urllib.parse import unquote, urlsplit

from .downloads.categories import EXTENSIONS, PAGE_EXTENSIONS, extension_of

POLL_INTERVAL = 1.5
MEMORY = 200
MAX_TEXT = 8192
# Extensions worth offering: every known file type except images and text-like documents
# (copying an image or a README link is almost never meant as a download).
IGNORED_EXTENSIONS = PAGE_EXTENSIONS | EXTENSIONS['image'] | frozenset(
    'txt md csv tex json xml js css sh bat cmd'.split())
DOWNLOAD_EXTENSIONS = frozenset().union(*EXTENSIONS.values()) - IGNORED_EXTENSIONS
VIDEO_PAGES = (
    (re.compile(r'(?:^|\.)youtube\.com$'), re.compile(r'^/(?:watch|shorts/[\w-]{6,}|live/[\w-]{6,}|embed/[\w-]{6,})')),
    (re.compile(r'^youtu\.be$'), re.compile(r'^/[\w-]{6,}')),
    (re.compile(r'(?:^|\.)vimeo\.com$'), re.compile(r'^/(?:\d+|video/\d+|channels/[\w-]+/\d+)(?:/|$)')),
    (re.compile(r'(?:^|\.)dailymotion\.com$'), re.compile(r'^/video/\w+')),
    (re.compile(r'^dai\.ly$'), re.compile(r'^/\w+')),
    (re.compile(r'(?:^|\.)twitch\.tv$'), re.compile(r'^/(?:videos/\d+|[\w-]+/clip/[\w-]+|[\w-]+/v/\d+)')),
    (re.compile(r'^clips\.twitch\.tv$'), re.compile(r'^/[\w-]+')),
)
Reader = Callable[[], 'str | None']


def is_video_page(url: str) -> bool:
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    host = (parts.hostname or '').lower()
    for host_pattern, path_pattern in VIDEO_PAGES:
        if host_pattern.search(host) and path_pattern.search(parts.path or '/'):
            if host.endswith('youtube.com') and parts.path.startswith('/watch') and 'v=' not in parts.query:
                return False
            return True
    return False


def downloadable_url(text: str | None) -> str | None:
    """The URL in ``text`` when it is worth offering for download, else ``None``."""
    if not text:
        return None
    value = text.strip()
    if not value or len(value) > 4096 or any(char.isspace() for char in value):
        return None
    try:
        parts = urlsplit(value)
        _ = parts.port
    except ValueError:
        return None
    if parts.scheme.lower() not in {'http', 'https'} or not parts.hostname or parts.username or parts.password:
        return None
    if any(ord(char) < 32 for char in value):
        return None
    host = parts.hostname.lower()
    if host in {'127.0.0.1', 'localhost', '::1'}:
        return None
    name = unquote(next((part for part in reversed(parts.path.split('/')) if part), ''))
    if extension_of(name) in DOWNLOAD_EXTENSIONS or is_video_page(value):
        return value
    return None


# --------------------------------------------------------------------------- readers
def _run(command: list[str]) -> str | None:
    try:
        result = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True, timeout=2)
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        return None
    return result.stdout[:MAX_TEXT].decode('utf-8', 'replace')


def _windows_reader() -> str | None:
    import ctypes
    from ctypes import wintypes

    user32, kernel32 = ctypes.windll.user32, ctypes.windll.kernel32  # type: ignore[attr-defined]
    user32.OpenClipboard.argtypes = [wintypes.HWND]
    user32.GetClipboardData.restype = wintypes.HANDLE
    user32.GetClipboardData.argtypes = [wintypes.UINT]
    kernel32.GlobalLock.restype = wintypes.LPVOID
    kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
    if not user32.OpenClipboard(None):
        return None
    try:
        handle = user32.GetClipboardData(13)  # CF_UNICODETEXT
        if not handle:
            return None
        pointer = kernel32.GlobalLock(handle)
        if not pointer:
            return None
        try:
            return ctypes.wstring_at(pointer)[:MAX_TEXT]
        finally:
            kernel32.GlobalUnlock(handle)
    finally:
        user32.CloseClipboard()


def system_reader() -> Reader | None:
    """The clipboard reader for this desktop, or ``None`` when no tool is available."""
    if os.name == 'nt':
        return _windows_reader
    if os.getenv('WAYLAND_DISPLAY') and shutil.which('wl-paste'):
        tool = shutil.which('wl-paste')
        return lambda: _run([tool, '-n', '--type', 'text'])
    if os.getenv('DISPLAY'):
        if shutil.which('xclip'):
            tool = shutil.which('xclip')
            return lambda: _run([tool, '-o', '-selection', 'clipboard'])
        if shutil.which('xsel'):
            tool = shutil.which('xsel')
            return lambda: _run([tool, '-bo'])
    return None


def disabled_by_env() -> bool:
    return os.getenv('MULTITOOL_NO_CLIPBOARD', '').strip().lower() in {'1', 'true', 'yes', 'on'}


# --------------------------------------------------------------------------- monitor
class ClipboardMonitor:
    """Background poller. ``reader``/``opener``/``enabled``/``known`` are injectable."""

    def __init__(self, *, reader: Reader | None, opener: Callable[[str], object],
                 enabled: Callable[[], bool] = lambda: True, known: Callable[[str], bool] = lambda url: False,
                 interval: float = POLL_INTERVAL):
        self.reader = reader
        self.opener = opener
        self.enabled = enabled
        self.known = known
        self.interval = interval
        self._seen: OrderedDict[str, None] = OrderedDict()
        self._last: str | None = None
        self._baseline = False
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    @property
    def active(self) -> bool:
        """Monitoring right now: a reader exists, the thread runs and the setting is on."""
        return bool(self.reader and self._thread and self._thread.is_alive() and self._enabled())

    def _enabled(self) -> bool:
        try:
            return bool(self.enabled())
        except Exception:  # noqa: BLE001
            return False

    def start(self) -> bool:
        if not self.reader or self._thread:
            return False
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name='mt-clipboard', daemon=True)
        self._thread.start()
        return True

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=3)
            self._thread = None

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.poll()
            except Exception:  # noqa: BLE001
                logging.debug('Pano okunamadı', exc_info=True)
            self._stop.wait(self.interval)

    def _read(self) -> str | None:
        try:
            return self.reader() if self.reader else None
        except Exception:  # noqa: BLE001 - a broken tool must not stop the monitor
            return None

    def poll(self) -> str | None:
        """One check; returns the URL that was offered (or ``None``)."""
        if not self._enabled():
            self._baseline = False  # re-enabling ignores what is on the clipboard by then
            return None
        text = self._read()
        if not self._baseline:
            self._baseline = True
            self._last = text
            url = downloadable_url(text)
            if url:
                self._remember(url)
            return None
        if text is None or text == self._last:
            return None
        self._last = text
        url = downloadable_url(text)
        if not url or url in self._seen:
            return None
        self._remember(url)
        try:
            if self.known(url):
                return None
        except Exception:  # noqa: BLE001
            pass
        self.opener(url)
        return url

    def _remember(self, url: str) -> None:
        self._seen[url] = None
        self._seen.move_to_end(url)
        while len(self._seen) > MEMORY:
            self._seen.popitem(last=False)
