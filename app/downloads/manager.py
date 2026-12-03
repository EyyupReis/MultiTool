"""Persistent download queue with a concurrent executor (IDM-like manager).

Layout on disk (``<data>/downloads/<id>/``):

* ``record.json``  – the record (public fields + a few internal ones), atomically written
* ``secret.json``  – cookie / user agent / referer for resuming (0600, never returned)
* ``download.mtpart`` / ``download.mtstate`` – partial file and segment state
* ``media/``       – yt-dlp working folder for page / stream downloads

Partial data stays in this private folder while downloading; the finished file is moved
to ``target_dir`` (settings ``download.folder``, default the system Downloads folder),
which every record exposes from creation on so the UI can show where it will be saved.

Network: engines follow the automatic route of :mod:`app.network`. A download that
failed because the network was gone (``network_failure``) is re-queued automatically
once the route comes back or changes (VPN switched on/off), at most
``MAX_AUTO_RESUMES`` times.

Status machine::

    queued → probing → downloading → (merging) → completed
       ↑         ↘ paused ↔ queued          ↘ failed / cancelled → (retry) queued

v3.1 additions (see docs/ARCHITECTURE.md "v3.1"):

* Queue: every record has an internal ``order``; waiting downloads start by that order
  and ``queue_position`` is the 1-based rank among unfinished records (``move``).
  ``in_queue`` marks the "download later" queue that ``start_queue`` / ``stop_queue``
  (and the scheduler) start and stop. ``start=False`` adds a record paused in that queue.
* Duplicates: creating a URL that already has an unfinished record returns that record
  with ``duplicate: True`` instead of a new one.
* Per-download speed limit (``speed_limit_kbps``) on top of the global one.
* Timing: ``started_at``, ``elapsed_seconds`` (active time over all runs) and
  ``average_speed_bps``; completions are added to :class:`StatsStore`.
* Completion: optional desktop notification and ClamAV scan (``scan``); on demand
  ``checksum`` (md5 / sha1 / sha256) in a worker thread.
* Link refresh, rename (also on disk once completed), export / bulk import.

v3.2 additions:

* ``awaiting_folder``: the download waits (paused) until the user picks where to save it
  (:meth:`choose_folder`); nothing is transferred before that. ``target_dir`` may be
  chosen per download (``user_target_dir``).
* Page videos on known sites use :mod:`.fast_media` (video + audio streams in parallel,
  many ranged connections each, then an ffmpeg stream copy); the yt-dlp child process is
  the fallback. ``media.subtitles`` saves a transcript from the source captions
  (``.srt`` + ``.txt``), ``media.also_audio`` the audio as its own file, ``kind:
  "transcript"`` only the transcript. Extra files are listed in ``extra_files``.
* ``group``: playlist / channel downloads carry ``{"id","title","index","total"}``.
* Without captions and with ``media.whisper_fallback``, the audio goes to the local
  speech-to-text queue (``transcriber`` callback).
"""
from __future__ import annotations

import copy
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import os
import logging
from pathlib import Path
import shutil
import threading
import time
from typing import Any, Callable
import uuid

from .. import desktop, network
from ..paths import downloads_directory
from ..settings import SettingsStore, atomic_write_json
from .categories import FOLDER_NAMES, category_for, is_direct_file_name
from .files import choose_filename, filename_from_url, publish_file, sanitize_filename
from . import captions, estimate, fast_media, ytinfo
from .archive import Archive
from .pace import Pace
from .media_task import detect_direct, run_media_download
from .segmented import (MIN_SPLIT, STALL_TIMEOUT, BotBlocked, DownloadFailed, DownloadStopped, HTTPStatusFailure, RateLimiter,
                        SegmentedDownloader, build_headers, make_client, probe_url, rebind_state)
from .stats import StatsStore

RUNNING = frozenset({'probing', 'downloading', 'merging'})
ACTIVE = RUNNING | {'queued'}
FINISHED = frozenset({'completed', 'failed', 'cancelled'})
# Unfinished (shown in the queue order); duplicates are detected against UNFINISHED_DUP.
UNFINISHED = frozenset({'queued', 'probing', 'downloading', 'paused', 'merging', 'failed'})
UNFINISHED_DUP = frozenset({'queued', 'probing', 'downloading', 'paused', 'merging'})
PUBLIC_FIELDS = ('id', 'url', 'page_url', 'filename', 'kind', 'category', 'status', 'total_bytes',
                 'downloaded_bytes', 'speed_bps', 'eta_seconds', 'connections', 'active_connections',
                 'resumable', 'segments', 'media', 'error', 'message', 'saved_path', 'created_at',
                 'updated_at', 'finished_at', 'source', 'target_dir',
                 # v3.1
                 'speed_limit_kbps', 'in_queue', 'queue_position', 'route_label', 'started_at',
                 'elapsed_seconds', 'average_speed_bps', 'fragments', 'checksum', 'scan',
                 # v3.2
                 'awaiting_folder', 'extra_files', 'group', 'transcript_job',
                 # v3.5
                 'waiting_for')
COMPUTED_FIELDS = frozenset({'queue_position', 'elapsed_seconds', 'average_speed_bps', 'waiting_for'})
MAX_AUTO_RESUMES = 5
MAX_SPEED_LIMIT_KBPS = 10_000_000
CHECKSUM_ALGORITHMS = ('md5', 'sha1', 'sha256')
QUEUE_WAITING = 'Kuyrukta bekliyor'
PROGRESS_FIELDS = frozenset({'downloaded_bytes', 'total_bytes', 'speed_bps', 'eta_seconds',
                             'active_connections', 'segments', 'resumable', 'route_label', 'fragments'})
# Defaults for fields added in v3.1 (records written by 3.0 lack them).
V31_DEFAULTS: dict[str, Any] = {'speed_limit_kbps': 0, 'in_queue': False, 'route_label': '', 'started_at': None,
                                'fragments': None, 'checksum': None, 'scan': None, 'active_seconds': 0.0,
                                'active_bytes': 0, 'run_started': None, 'run_bytes': 0,
                                # v3.2
                                'awaiting_folder': False, 'extra_files': [], 'group': None, 'transcript_job': None,
                                'user_target_dir': '', 'name_prefix': '', 'folder_batch': '',
                                # v3.5
                                'estimated_bytes': None, 'bot_waits': 0}
AWAITING_FOLDER = 'Kaydedilecek yeri seç: klasörü seçince indirme başlar.'
BOT_WAITING = 'YouTube “bot değilim” doğrulaması istiyor; sırada bekliyor, kendiliğinden yeniden denenecek.'
MAX_BOT_WAITS = 24         # tries of one video before it is given up
MEDIA_CATEGORIES = {'video': 'video', 'audio': 'audio', 'transcript': 'document'}
LIGHT_SLOTS = 4            # transcript-only downloads at the same time
READ_AHEAD = 4             # queued page videos whose pages are read in advance…
READ_AHEAD_WORKERS = 1     # …one at a time, so it never delays a running download
MEDIA_KINDS = ('video', 'audio', 'transcript')


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def valid_id(value: str) -> bool:
    try:
        return str(uuid.UUID(value)) == value
    except (ValueError, TypeError, AttributeError):
        return False


def clean_target_dir(value: str | None) -> str:
    """'' or an absolute, normalised folder path (``~`` expanded). Raises ValueError."""
    text = str(value or '').strip()
    if not text:
        return ''
    if len(text) > 4096 or any(char in text for char in '\x00\r\n'):
        raise ValueError('Geçersiz klasör yolu.')
    path = os.path.normpath(os.path.expanduser(text))
    if not os.path.isabs(path):
        raise ValueError('Tam (mutlak) bir klasör yolu gerekli.')
    return path


def sanitize_prefix(value: str | None) -> str:
    """File-name prefix such as ``"007 - "`` (playlist order)."""
    text = str(value or '')[:16]
    return text if text and text == sanitize_filename(text + 'x')[:-1] else ''


def ensure_writable(path: str) -> None:
    try:
        Path(path).mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise ValueError(f'Klasör oluşturulamadı ({exc.strerror or exc}).') from None
    if not os.path.isdir(path) or not os.access(path, os.W_OK):
        raise ValueError('Bu klasöre yazılamıyor; başka bir klasör seç.')


def basic_authorization(auth: dict[str, str] | None) -> str | None:
    """``Basic <base64(user:password)>`` for HTTP authentication, or ``None``."""
    if not auth or not (auth.get('username') or auth.get('password')):
        return None
    import base64
    token = f"{auth.get('username', '')}:{auth.get('password', '')}".encode('utf-8')
    return 'Basic ' + base64.b64encode(token).decode('ascii')


class DownloadNotFound(LookupError):
    pass


class DownloadConflict(ValueError):
    """The requested action does not fit the current status (HTTP 409)."""


class RefreshFailed(ValueError):
    """The new link of a refresh could not be checked (HTTP 422)."""


@dataclass
class Task:
    thread: threading.Thread | None = None
    stop: str | None = None


class DownloadManager:
    def __init__(self, root: Path, settings: SettingsStore,
                 destination: Callable[[], Path] = downloads_directory, *, min_split: int = MIN_SPLIT,
                 save_interval: float = 1.0, network_watch_interval: float = 10.0,
                 stall_timeout: float = STALL_TIMEOUT, stats: StatsStore | None = None,
                 notifier: Callable[[str, str], object] | None = None,
                 scanner: Callable[[Path], dict] | None = None,
                 scanner_available: Callable[[], bool] | None = None,
                 transcriber: Callable[[Path, str], str | None] | None = None):
        """``notifier`` / ``scanner`` default to :mod:`app.desktop` (notify-send, clamscan)."""
        self.root = root
        self.settings = settings
        self.destination = destination
        self.min_split = min_split
        self.save_interval = save_interval
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.lock = threading.RLock()
        self.wake = threading.Condition(self.lock)
        self.records: dict[str, dict[str, Any]] = {}
        self.tasks: dict[str, Task] = {}
        self.pending_delete: set[str] = set()
        self._saved_at: dict[str, float] = {}
        self._stopping = threading.Event()
        self._scheduler: threading.Thread | None = None
        self._watcher: threading.Thread | None = None
        self.network_watch_interval = network_watch_interval
        self.stall_timeout = stall_timeout
        self.limiter = RateLimiter(self._rate_limit(settings.get()))
        self.limits: dict[str, RateLimiter] = {}      # per-download buckets (speed_limit_kbps)
        self.stats = stats or StatsStore(root.parent / 'stats.json')
        self.notifier = notifier or desktop.notify
        self.scanner = scanner or desktop.scan_file
        self.scanner_available = scanner_available or (lambda: bool(desktop.clamscan_path()))
        self._completed = 0                            # completions since start (scheduler)
        self._checksums: set[str] = set()
        self._by_source: dict[str, list[str]] = {}      # ytinfo.cache_key(url) → record ids
        # Page videos waiting in the queue are read ahead, so each starts downloading at once.
        self.read_ahead = ytinfo.read_ahead
        self._read_ahead_done: set[str] = set()
        self._read_ahead_running = 0
        # YouTube pages being read right now, and when the next one may start (youtube_delay).
        self._reading: set[str] = set()
        self._youtube_next = 0.0
        self.pace = Pace(root.parent / 'pace.json')
        ytinfo.set_pace(self.pace)
        self._speed = 0.0                               # usual total speed, see typical_speed()
        self.archive = Archive(root.parent / 'archive.json')
        self._set_browser(settings.section('download')['youtube_browser'])
        # Speech-to-text fallback for videos without captions: (audio file, title) → job id.
        self.transcriber = transcriber
        settings.subscribe(self._settings_changed)
        self._load()
        self.stats.seed(self.records.values())
        self.archive.seed(self.records.values())

    # ------------------------------------------------------------------ lifecycle
    def _load(self) -> None:
        for file in sorted(self.root.glob('*/record.json')):
            try:
                record = json.loads(file.read_text(encoding='utf-8'))
                if not valid_id(record.get('id', '')) or file.parent.name != record['id']:
                    continue
                record.setdefault('target_dir', str(self._target_directory(record.get('category', 'other'), record)))
                for key, value in V31_DEFAULTS.items():
                    record.setdefault(key, copy.deepcopy(value))
                record['run_started'] = None  # an interrupted run's time is unknown
                if isinstance(record.get('checksum'), dict) and record['checksum'].get('status') == 'running':
                    record['checksum'] = None
                if isinstance(record.get('scan'), dict) and record['scan'].get('status') == 'running':
                    record['scan'] = None
                if record.get('status') in RUNNING:
                    record.update(status='paused', speed_bps=0, eta_seconds=None, active_connections=0,
                                  message='Uygulama kapandığı için duraklatıldı; devam ettirebilirsin.')
                self.records[record['id']] = record
                self._index(record)
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                logging.exception('İndirme kaydı okunamadı: %s', file)
        # Queue order: keep the stored one, older records (3.0) follow their creation time.
        for record in sorted(self.records.values(), key=lambda r: (r.get('order') is None, r.get('order') or 0,
                                                                   r.get('created_at', ''))):
            if not isinstance(record.get('order'), int):
                record['order'] = self._next_order()
        for record in self.records.values():
            self._write(record, force=True)

    def start(self) -> None:
        self._stopping.clear()
        self._scheduler = threading.Thread(target=self._schedule, name='mt-download-scheduler', daemon=True)
        self._scheduler.start()
        self._watcher = threading.Thread(target=self._watch_network, name='mt-download-network', daemon=True)
        self._watcher.start()

    def shutdown(self, timeout: float = 6.0) -> None:
        """Stop scheduling, pause running downloads (resumable on next start), flush records."""
        self._stopping.set()
        with self.wake:
            for task in self.tasks.values():
                task.stop = 'shutdown'
            threads = [task.thread for task in self.tasks.values() if task.thread]
            self.wake.notify_all()
        deadline = time.monotonic() + timeout
        for thread in threads:
            thread.join(timeout=max(0.1, deadline - time.monotonic()))
        if self._scheduler:
            self._scheduler.join(timeout=2)
        if self._watcher:
            self._watcher.join(timeout=2)
        with self.lock:
            for record in self.records.values():
                self._write(record, force=True)

    def _next_order(self) -> int:
        return max((r.get('order') for r in self.records.values() if isinstance(r.get('order'), int)), default=0) + 1

    def _set_browser(self, browser: str) -> None:
        ytinfo.set_browser(browser)
        self.pace.set_mode(bool(ytinfo.browser()))

    def _settings_changed(self, values: dict) -> None:
        self.limiter.set_rate(self._rate_limit(values))
        self._set_browser(values['download']['youtube_browser'])
        with self.wake:
            self.wake.notify_all()

    @staticmethod
    def _rate_limit(values: dict) -> int:
        return int(values['download']['speed_limit_kbps']) * 1024

    # ------------------------------------------------------------------ records
    def public(self, record: dict[str, Any], positions: dict[str, int] | None = None) -> dict[str, Any]:
        """API view of a record: no headers / internal fields, computed timing and queue rank."""
        result = {key: copy.deepcopy(record.get(key)) for key in PUBLIC_FIELDS if key not in COMPUTED_FIELDS}
        if positions is None:
            positions = self._positions()
        elapsed, transferred = self._activity(record)
        result['speed_limit_kbps'] = int(record.get('speed_limit_kbps') or 0)
        result['in_queue'] = bool(record.get('in_queue'))
        result['route_label'] = record.get('route_label') or ''
        result['queue_position'] = positions.get(record['id'])
        waiting = record.get('status') == 'queued' and self._is_youtube(record) and ytinfo.bot_blocked()
        result['waiting_for'] = 'bot' if waiting else ''
        if waiting:
            result['message'] = BOT_WAITING
        result['elapsed_seconds'] = round(elapsed, 1)
        # While running, wait half a second before showing an average (first samples are noisy);
        # a finished download always reports its real average, even a very fast one.
        settled = elapsed >= 0.5 or (elapsed > 0 and record.get('status') not in RUNNING)
        result['average_speed_bps'] = int(transferred / elapsed) if settled else 0
        return {key: result[key] for key in PUBLIC_FIELDS}

    def _positions(self) -> dict[str, int]:
        """1-based queue rank of every unfinished record (by ``order``)."""
        pending = sorted((r for r in self.records.values() if r.get('status') in UNFINISHED),
                         key=lambda r: (r.get('order') or 0, r.get('created_at', '')))
        return {record['id']: index for index, record in enumerate(pending, 1)}

    @staticmethod
    def _activity(record: dict[str, Any]) -> tuple[float, int]:
        """(active seconds, bytes transferred while active) including the current run."""
        elapsed = float(record.get('active_seconds') or 0.0)
        transferred = int(record.get('active_bytes') or 0)
        if record.get('run_started'):
            elapsed += max(0.0, time.time() - float(record['run_started']))
            transferred += max(0, int(record.get('downloaded_bytes') or 0) - int(record.get('run_bytes') or 0))
        return elapsed, transferred

    def directory(self, id: str) -> Path:
        return self.root / id

    def _write(self, record: dict[str, Any], force: bool = False) -> None:
        id = record['id']
        if id in self.pending_delete or not self.directory(id).exists() and not force:
            return
        stamp = time.monotonic()
        if not force and stamp - self._saved_at.get(id, 0.0) < self.save_interval:
            return
        self._saved_at[id] = stamp
        try:
            atomic_write_json(self.directory(id) / 'record.json', record)
        except OSError:
            logging.warning('İndirme kaydı yazılamadı.')

    def _secret(self, id: str) -> dict[str, str]:
        try:
            value = json.loads((self.directory(id) / 'secret.json').read_text(encoding='utf-8'))
            return {k: v for k, v in value.get('headers', {}).items() if isinstance(v, str)}
        except (OSError, ValueError, AttributeError):
            return {}

    def list(self) -> list[dict[str, Any]]:
        with self.lock:
            ordered = sorted(self.records.values(), key=lambda r: r['created_at'], reverse=True)
            positions = self._positions()
            return [self.public(record, positions) for record in ordered]

    def get(self, id: str) -> dict[str, Any]:
        with self.lock:
            record = self.records.get(id)
            if record is None:
                raise DownloadNotFound(id)
            return self.public(record)

    def _record(self, id: str) -> dict[str, Any]:
        record = self.records.get(id)
        if record is None:
            raise DownloadNotFound(id)
        return record

    def _update(self, id: str, **fields: Any) -> None:
        with self.lock:
            record = self.records.get(id)
            if record is None:
                return
            status_changed = 'status' in fields and fields['status'] != record.get('status')
            if status_changed:
                self._track_run(record, record.get('status'), fields['status'], fields)
            record.update(fields, updated_at=now())
            self._write(record, force=status_changed or not PROGRESS_FIELDS.issuperset(fields))

    @staticmethod
    def _track_run(record: dict[str, Any], old: str | None, new: str, fields: dict[str, Any]) -> None:
        """Accumulate active time / bytes when a record enters or leaves a running status."""
        if new in RUNNING and old not in RUNNING:
            fields.setdefault('run_started', time.time())
            fields.setdefault('run_bytes', int(record.get('downloaded_bytes') or 0))
            if not record.get('started_at'):
                fields.setdefault('started_at', now())
        elif old in RUNNING and new not in RUNNING and record.get('run_started'):
            downloaded = int(fields.get('downloaded_bytes', record.get('downloaded_bytes')) or 0)
            fields['active_seconds'] = float(record.get('active_seconds') or 0.0) + max(
                0.0, time.time() - float(record['run_started']))
            fields['active_bytes'] = int(record.get('active_bytes') or 0) + max(
                0, downloaded - int(record.get('run_bytes') or 0))
            fields['run_started'] = None

    def _task_update(self, id: str, task: Task, **fields: Any) -> None:
        """Updates coming from a worker; ignored for status once a stop was requested.

        ``message=None`` means "back to the normal downloading message" (engines use it
        when data flows again after waiting for the network).
        """
        with self.lock:
            if self.tasks.get(id) is not task:
                return
            if 'message' in fields and fields['message'] is None:
                record = self.records.get(id) or {}
                fields['message'] = self._downloading_message(record.get('target_dir', ''),
                                                              media=record.get('kind') == 'media')
            if task.stop:
                fields = {k: v for k, v in fields.items() if k in PROGRESS_FIELDS - {'active_connections'}}
            self._update(id, **fields)

    # ------------------------------------------------------------------ creation
    def create(self, *, url: str, page_url: str = '', filename: str = '', mode: str = 'auto',
               headers: dict[str, str] | None = None, connections: int | None = None,
               media: dict[str, Any] | None = None, source: str = 'app', start: bool = True,
               auth: dict[str, str] | None = None, speed_limit_kbps: int = 0,
               dedupe: bool = True, target_dir: str = '', name_prefix: str = '',
               awaiting_folder: bool = False, group: dict[str, Any] | None = None,
               folder_batch: str = '', title: str = '', duration: float | None = None,
               short: bool = False) -> dict[str, Any]:
        """Add a download; returns its public record plus ``duplicate``.

        ``start=False`` adds it paused to the "download later" queue (``in_queue``).
        ``auth`` (``username`` / ``password``) becomes a Basic ``Authorization`` header kept
        only in ``secret.json`` (0600). When ``dedupe`` and the URL already has an
        unfinished record, that record is returned with ``duplicate: True``. ``title`` /
        ``duration`` of a page video (known from its list) name it until its page is read.
        """
        defaults = self.settings.section('download')
        if media is None:
            kind_default = defaults['media_kind']
            # Audio has no format / quality choice (v3.1): the original best stream is kept.
            media = {'kind': kind_default,
                     'audio_format': 'auto' if kind_default == 'audio' else defaults['audio_format'],
                     'video_format': defaults['video_format'], 'video_height': defaults['video_height'],
                     'format_id': ''}
        kind_choice = media.get('kind', 'video') if media.get('kind') in MEDIA_KINDS else 'video'
        media_choice = {'kind': kind_choice,
                        'audio_format': media.get('audio_format', 'auto'),
                        'video_format': media.get('video_format', 'auto'),
                        'video_height': int(media.get('video_height') or 0),
                        'format_id': media.get('format_id') or '',
                        'subtitles': bool(media.get('subtitles')) or kind_choice == 'transcript',
                        'also_audio': bool(media.get('also_audio')) and kind_choice == 'video',
                        'whisper_fallback': bool(media.get('whisper_fallback'))}
        if kind_choice == 'transcript':
            mode = 'media'
        with self.lock:
            if dedupe:
                existing = self._find_unfinished(url, kind_choice)
                if existing is not None:
                    return {**self.public(existing), 'duplicate': True}
        user_name = sanitize_filename(filename) if filename.strip() else ''
        guessed = user_name or sanitize_filename(filename_from_url(url) or 'indirme')
        if mode == 'auto' and is_direct_file_name(filename_from_url(url)):
            mode = 'file'
        kind = 'media' if mode == 'media' else 'file'
        category = category_for(guessed)
        if kind == 'media':
            if title.strip() and not user_name:
                guessed = sanitize_filename(sanitize_prefix(name_prefix) + title.strip(), 'medya')
            category = MEDIA_CATEGORIES[kind_choice]
        id = str(uuid.uuid4())
        stamp = now()
        record = {
            'id': id, 'url': url, 'page_url': page_url, 'filename': guessed, 'kind': kind,
            'category': category, 'status': 'queued' if start and not awaiting_folder else 'paused',
            'total_bytes': None,
            'downloaded_bytes': 0, 'speed_bps': 0, 'eta_seconds': None,
            'connections': connections or defaults['connections'], 'active_connections': 0,
            'resumable': kind == 'media', 'segments': [], 'media': media_choice if kind == 'media' else None,
            'error': None, 'saved_path': None,
            'message': AWAITING_FOLDER if awaiting_folder else 'Sıraya alındı.' if start else QUEUE_WAITING,
            'created_at': stamp, 'updated_at': stamp, 'finished_at': None, 'source': source,
            **copy.deepcopy(V31_DEFAULTS),
            'estimated_bytes': estimate.entry_bytes(duration, media_choice, short) if kind == 'media' else None,
            'speed_limit_kbps': max(0, min(MAX_SPEED_LIMIT_KBPS, int(speed_limit_kbps or 0))),
            'in_queue': not start,
            'awaiting_folder': bool(awaiting_folder),
            'folder_batch': folder_batch if awaiting_folder else '',   # one folder choice for all of them
            'group': copy.deepcopy(group) if group else None,
            # internal (never public)
            'mode': mode, 'user_filename': bool(user_name), 'media_request': media_choice,
            'user_target_dir': clean_target_dir(target_dir), 'name_prefix': sanitize_prefix(name_prefix),
        }
        record['target_dir'] = str(self._target_directory(record['category'], record))
        directory = self.directory(id)
        directory.mkdir(parents=True, mode=0o700)
        clean_headers = {k: v for k, v in (headers or {}).items() if v}
        authorization = basic_authorization(auth)
        if authorization:
            clean_headers['authorization'] = authorization
        if clean_headers:
            atomic_write_json(directory / 'secret.json', {'headers': clean_headers})
        with self.wake:
            if dedupe:  # re-check: another request may have added the same URL meanwhile
                existing = self._find_unfinished(url, kind_choice)
                if existing is not None:
                    shutil.rmtree(directory, ignore_errors=True)
                    return {**self.public(existing), 'duplicate': True}
            record['order'] = self._next_order()
            self.records[id] = record
            self._index(record)
            self._write(record, force=True)
            self.wake.notify_all()
        if folder_batch:
            pass        # hundreds may be added at once: they are read when their turn comes
        elif awaiting_folder and kind == 'media':
            # Read the page while the user chooses a folder: the download then starts at once.
            ytinfo.prefetch(url, page_url, clean_headers)
        elif awaiting_folder and mode != 'media':
            # Show the real file name / size while the user chooses (redirects such as GitHub's
            # carry only an opaque id in the URL). Headers only; no data is transferred.
            threading.Thread(target=self._describe_waiting, args=(id, url, clean_headers, bool(user_name)),
                             name=f'mt-describe-{id[:8]}', daemon=True).start()
        with self.lock:
            return {**self.public(record), 'duplicate': False}

    def _describe_waiting(self, id: str, url: str, headers: dict[str, str], keep_name: bool) -> None:
        try:
            direct = detect_direct(url, headers)
        except Exception:  # noqa: BLE001 - only cosmetic
            return
        if direct is None:
            return
        with self.lock:
            record = self.records.get(id)
            if record is None or not record.get('awaiting_folder'):
                return
            fields: dict[str, Any] = {'total_bytes': direct.filesize}
            if not keep_name and not record.get('user_filename'):
                category = category_for(direct.filename, direct.content_type)
                fields.update(filename=direct.filename, category=category,
                              target_dir=str(self._target_directory(category, record)))
            self._update(id, **fields)

    def _index(self, record: dict[str, Any]) -> None:
        self._by_source.setdefault(ytinfo.cache_key(record.get('url') or ''), []).append(record['id'])

    def _find_unfinished(self, url: str, media_kind: str = '') -> dict[str, Any] | None:
        """Unfinished record of the same file / video (``youtu.be`` = ``watch?v=``).

        With ``media_kind``, the video, the sound and the transcript of one page are
        different downloads; plain files ignore it.
        """
        key = ytinfo.cache_key(url)
        ids = [id for id in self._by_source.get(key, ())
               if id in self.records and ytinfo.cache_key(self.records[id].get('url') or '') == key]
        if not ids:
            self._by_source.pop(key, None)
            return None
        self._by_source[key] = ids
        for id in ids:
            record = self.records[id]
            if record.get('status') not in UNFINISHED_DUP:
                continue
            other = (record.get('media_request') or {}).get('kind') or media_kind
            if media_kind and record.get('mode') == 'media' and other != media_kind:
                continue
            return record
        return None

    def bulk(self, items: list[dict[str, Any]], *, start: bool = True, mode: str = 'auto',
             source: str = 'app', target_dir: str = '', awaiting_folder: bool = False) -> dict[str, Any]:
        """Add many downloads (grabber, batch, import); duplicates are counted, not added.

        ``awaiting_folder``: nothing starts until a folder is chosen for one of them; that
        choice applies to all.
        """
        created, duplicates = [], 0
        batch = str(uuid.uuid4()) if awaiting_folder else ''
        for item in items:
            record = self.create(url=item['url'], page_url=item.get('page_url', ''),
                                 filename=item.get('filename', ''), mode=mode, headers=item.get('headers'),
                                 source=source, start=start, target_dir=target_dir,
                                 awaiting_folder=awaiting_folder, folder_batch=batch)
            if record.pop('duplicate'):
                duplicates += 1
            else:
                created.append(record)
        return {'created': created, 'duplicates': duplicates}

    def export(self) -> list[dict[str, str]]:
        """Download list for ``GET /api/downloads/export`` (queue order; never headers/cookies)."""
        with self.lock:
            ordered = sorted(self.records.values(), key=lambda r: (r.get('order') or 0, r.get('created_at', '')))
            return [{'url': r['url'], 'filename': r.get('filename') or '', 'page_url': r.get('page_url') or ''}
                    for r in ordered]

    # ------------------------------------------------------------------ actions
    def pause(self, id: str) -> dict[str, Any]:
        with self.wake:
            record = self._record(id)
            status = record['status']
            if status == 'paused':
                if record.get('in_queue'):      # taken out of the "download later" queue
                    self._update(id, in_queue=False, message='Duraklatıldı.')
                return self.public(record)
            if status not in ACTIVE:
                raise DownloadConflict('Bu indirme duraklatılamaz.')
            task = self.tasks.get(id)
            if task:
                task.stop = 'pause'
            message = 'Duraklatıldı.' if record.get('resumable') or status == 'queued' else \
                'Duraklatıldı. Sunucu kaldığı yerden devam etmeyi desteklemiyor; devam edince baştan başlar.'
            self._update(id, status='paused', speed_bps=0, eta_seconds=None, active_connections=0, message=message,
                         in_queue=False)
            return self.public(record)

    def resume(self, id: str) -> dict[str, Any]:
        with self.wake:
            record = self._record(id)
            if record['status'] in ACTIVE:
                return self.public(record)
            if record['status'] != 'paused':
                raise DownloadConflict('Yalnızca duraklatılmış indirmeler devam ettirilebilir.')
            if record.get('awaiting_folder'):
                raise DownloadConflict('Önce kaydedilecek yeri seç; indirme klasör seçilince başlar.')
            self._update(id, status='queued', message='Sıraya alındı.', error=None)
            self.wake.notify_all()
            return self.public(record)

    def choose_folder(self, id: str, target_dir: str = '', start: bool = True) -> dict[str, Any]:
        """Set where this download is saved ('' = default folder) and start it.

        This is the only way an ``awaiting_folder`` download starts transferring. Downloads
        added together (``folder_batch``) get the same folder; those meant for the queue
        stay in the queue, with their folder known.
        """
        folder = clean_target_dir(target_dir)
        if folder:
            ensure_writable(folder)
        with self.wake:
            record = self._record(id)
            if record['status'] == 'completed':
                raise DownloadConflict('Tamamlanan indirmenin klasörü değiştirilemez.')
            if record['status'] in RUNNING and not record.get('awaiting_folder'):
                raise DownloadConflict('İndirme sürerken klasör değiştirilemez; önce duraklat.')
            batch = record.get('folder_batch') if record.get('awaiting_folder') else ''
            together = [other for other in self.records.values()
                        if other is not record and batch and other.get('folder_batch') == batch
                        and other.get('awaiting_folder') and other['status'] == 'paused']
            for item in (record, *together):
                self._apply_folder(item, folder, start)
            self.wake.notify_all()
            return self.public(record)

    def _apply_folder(self, record: dict[str, Any], folder: str, start: bool) -> None:
        waiting = record.get('awaiting_folder')
        record['user_target_dir'] = folder
        fields: dict[str, Any] = {'awaiting_folder': False, 'folder_batch': '',
                                  'target_dir': str(self._target_directory(record['category'], record))}
        if waiting and record.get('in_queue'):
            fields.update(message=QUEUE_WAITING)
        elif start and record['status'] in {'paused', 'failed'}:
            fields.update(status='queued', message='Sıraya alındı.', error=None, in_queue=False)
        elif not start:
            fields.update(message=QUEUE_WAITING if record.get('in_queue') else record.get('message') or '')
        self._update(record['id'], **fields)

    def retry(self, id: str) -> dict[str, Any]:
        with self.wake:
            record = self._record(id)
            if record['status'] not in {'failed', 'cancelled'}:
                raise DownloadConflict('Yalnızca hata veren veya iptal edilen indirmeler yeniden denenebilir.')
            fields: dict[str, Any] = {'status': 'queued', 'message': 'Yeniden deneniyor.', 'error': None,
                                      'finished_at': None, 'speed_bps': 0, 'eta_seconds': None,
                                      'network_failure': False, 'auto_resumes': 0}
            if record['status'] == 'cancelled':
                fields.update(downloaded_bytes=0, segments=[])
            if record.get('awaiting_folder'):      # cancelled before a folder was chosen: ask again
                fields.update(status='paused', message=AWAITING_FOLDER)
            self._update(id, **fields)
            self.wake.notify_all()
            return self.public(record)

    def cancel(self, id: str) -> dict[str, Any]:
        with self.wake:
            record = self._record(id)
            if record['status'] == 'cancelled':
                return self.public(record)
            if record['status'] not in ACTIVE | {'paused', 'failed'}:
                raise DownloadConflict('Tamamlanan indirme iptal edilemez.')
            task = self.tasks.get(id)
            if task:
                task.stop = 'cancel'
            else:
                self._remove_partial(id)
            self._update(id, status='cancelled', message='İndirme iptal edildi.', speed_bps=0, eta_seconds=None,
                         active_connections=0, downloaded_bytes=0, segments=[], finished_at=now())
            return self.public(record)

    def delete(self, id: str, delete_file: bool = False, wait: bool = True) -> dict[str, Any]:
        with self.wake:
            record = self._record(id)
            removed_file = False
            if delete_file and record['status'] == 'completed' and record.get('saved_path'):
                path = Path(record['saved_path'])
                if path.is_file() and not path.is_symlink():
                    path.unlink()
                    removed_file = True
            task = self.tasks.get(id)
            del self.records[id]
            self._saved_at.pop(id, None)
            self.limits.pop(id, None)
            if task:
                task.stop = 'cancel'
                self.pending_delete.add(id)  # the worker removes the folder when it exits
                # A finished (or quickly stopping) worker exits within moments: wait for it so the
                # folder is gone when this call returns; slow workers clean up on their own.
                if wait:
                    self.wake.wait_for(lambda: id not in self.tasks, timeout=3.0)
                if id not in self.tasks:
                    self.pending_delete.discard(id)
                    shutil.rmtree(self.directory(id), ignore_errors=True)
            else:
                shutil.rmtree(self.directory(id), ignore_errors=True)
            return {'deleted': True, 'file_deleted': removed_file}

    def bulk_action(self, ids: list[str], action: str, delete_file: bool = False) -> dict[str, int]:
        """``pause`` / ``resume`` / ``cancel`` / ``retry`` / ``remove`` for the chosen downloads."""
        allowed = {'pause': ACTIVE, 'resume': {'paused'}, 'cancel': ACTIVE | {'paused', 'failed'},
                   'retry': {'failed', 'cancelled'}}
        if action != 'remove' and action not in allowed:
            raise ValueError(action)
        changed = files = failed = 0
        for id in dict.fromkeys(ids):
            with self.wake:
                record = self.records.get(id)
                if record is None:
                    continue
                queued = action == 'pause' and record['status'] == 'paused' and record.get('in_queue')
                if action != 'remove' and not queued and (record['status'] not in allowed[action] or
                                           (action == 'resume' and record.get('awaiting_folder'))):
                    continue
                try:
                    if action == 'remove':
                        files += self.delete(id, delete_file, wait=False)['file_deleted']
                    else:
                        getattr(self, action)(id)
                    changed += 1
                except (DownloadConflict, OSError):
                    failed += 1
        return {'changed': changed, 'files_deleted': files, 'failed': failed, 'total': len(ids)}

    def clear(self) -> dict[str, int]:
        with self.wake:
            ids = [id for id, record in self.records.items()
                   if record['status'] in {'completed', 'cancelled'} and id not in self.tasks]
            for id in ids:
                del self.records[id]
                self._saved_at.pop(id, None)
                shutil.rmtree(self.directory(id), ignore_errors=True)
            return {'removed': len(ids)}

    def saved_file(self, id: str) -> Path:
        with self.lock:
            record = self._record(id)
            path = Path(record['saved_path']) if record.get('saved_path') else None
        if record['status'] != 'completed' or path is None:
            raise DownloadConflict('İndirme henüz tamamlanmadı.')
        if not path.exists():
            raise DownloadNotFound('Dosya taşınmış veya silinmiş.')
        return path

    # ------------------------------------------------------------------ v3.1 actions
    def set_limit(self, id: str, kbps: int) -> dict[str, Any]:
        """Per-download speed limit in KiB/s (0 = none); applies immediately."""
        kbps = max(0, min(MAX_SPEED_LIMIT_KBPS, int(kbps)))
        with self.lock:
            record = self._record(id)
            self._update(id, speed_limit_kbps=kbps)
            limiter = self.limits.get(id)
            if limiter is not None:
                limiter.set_rate(kbps * 1024)
            return self.public(record)

    def _limit_for(self, id: str) -> RateLimiter:
        with self.lock:
            limiter = self.limits.get(id)
            kbps = int(self.records.get(id, {}).get('speed_limit_kbps') or 0)
            if limiter is None:
                limiter = self.limits[id] = RateLimiter(kbps * 1024)
            return limiter

    def _media_rate(self, id: str) -> int:
        """Bytes/s for yt-dlp: the stricter of the global and the per-download limit."""
        with self.lock:
            own = int(self.records.get(id, {}).get('speed_limit_kbps') or 0) * 1024
        rates = [rate for rate in (self.limiter.rate, own) if rate > 0]
        return min(rates) if rates else 0

    def move(self, id: str, to: str) -> dict[str, Any]:
        """Move an unfinished download ``up`` / ``down`` / ``top`` / ``bottom`` in the queue."""
        if to not in {'up', 'down', 'top', 'bottom'}:
            raise ValueError(to)
        with self.wake:
            record = self._record(id)
            if record['status'] not in UNFINISHED:
                raise DownloadConflict('Tamamlanan veya iptal edilen indirme kuyrukta taşınamaz.')
            pending = sorted((r for r in self.records.values() if r.get('status') in UNFINISHED),
                             key=lambda r: (r.get('order') or 0, r.get('created_at', '')))
            slots = [r.get('order') or 0 for r in pending]
            index = pending.index(record)
            pending.pop(index)
            target = {'up': max(0, index - 1), 'down': min(len(pending), index + 1),
                      'top': 0, 'bottom': len(pending)}[to]
            pending.insert(target, record)
            if len(set(slots)) != len(slots):  # repair duplicate orders (hand-edited files)
                slots = list(range(min(slots or [1]), min(slots or [1]) + len(slots)))
            for item, order in zip(pending, slots):
                if item.get('order') != order:
                    item['order'] = order
                    self._write(item, force=True)
            self.wake.notify_all()
            return self.public(record)

    def start_queue(self) -> dict[str, int]:
        """Start every paused / failed download of the "download later" queue."""
        with self.wake:
            started = 0
            for record in self.records.values():
                if record.get('in_queue') and record['status'] in {'paused', 'failed'} \
                        and not record.get('awaiting_folder'):
                    self._update(record['id'], status='queued', message='Sıraya alındı.', error=None,
                                 finished_at=None)
                    started += 1
            self.wake.notify_all()
            return {'started': started}

    def stop_queue(self) -> dict[str, int]:
        """Pause every running / waiting download of the queue (they stay in the queue)."""
        with self.wake:
            stopped = 0
            for record in list(self.records.values()):
                if record.get('in_queue') and record['status'] in ACTIVE:
                    task = self.tasks.get(record['id'])
                    if task:
                        task.stop = 'pause'
                    self._update(record['id'], status='paused', speed_bps=0, eta_seconds=None,
                                 active_connections=0, message=QUEUE_WAITING)
                    stopped += 1
            self.wake.notify_all()
            return {'stopped': stopped}

    def group_action(self, group_id: str, action: str) -> dict[str, int]:
        """Pause / resume / cancel every download of one playlist or channel."""
        allowed = {'pause': ACTIVE, 'resume': {'paused'}, 'cancel': ACTIVE | {'paused', 'failed'},
                   'retry': {'failed'}}
        if action not in allowed:
            raise ValueError(action)
        with self.wake:
            members = [r for r in self.records.values() if (r.get('group') or {}).get('id') == group_id]
            if not members:
                raise DownloadNotFound(group_id)
            changed = 0
            for record in members:
                if record['status'] not in allowed[action] or \
                        (action == 'resume' and record.get('awaiting_folder')):
                    continue
                getattr(self, action)(record['id'])
                changed += 1
            return {'changed': changed, 'total': len(members)}

    def retry_failed(self) -> dict[str, int]:
        """Put every failed download back into the queue."""
        with self.wake:
            failed = [id for id, record in self.records.items() if record['status'] == 'failed']
            for id in failed:
                self.retry(id)
            return {'changed': len(failed)}

    def groups(self) -> list[dict[str, Any]]:
        """Summaries of every playlist / channel in the list, newest first."""
        with self.lock:
            members: dict[str, list[dict[str, Any]]] = {}
            for record in self.records.values():
                id = (record.get('group') or {}).get('id')
                if id:
                    members.setdefault(id, []).append(record)
            result = [self._group(id, records) for id, records in members.items()]
        return sorted(result, key=lambda group: group['created_at'], reverse=True)

    def group_summary(self, group_id: str) -> dict[str, Any]:
        with self.lock:
            records = [r for r in self.records.values() if (r.get('group') or {}).get('id') == group_id]
            if not records:
                raise DownloadNotFound(group_id)
            return self._group(group_id, records)

    def _group(self, id: str, records: list[dict[str, Any]]) -> dict[str, Any]:
        """Progress of one list (lock held). Sizes not known yet are estimated."""
        counts = {'completed': 0, 'running': 0, 'waiting': 0, 'paused': 0, 'failed': 0, 'cancelled': 0}
        done = speed = 0
        totals: list[int | None] = []
        fractions = 0.0
        for record in records:
            status = record['status']
            counts['running' if status in RUNNING else 'waiting' if status == 'queued' else status] += 1
            if status == 'cancelled':
                continue
            known = record.get('total_bytes') or None
            got = int(record.get('downloaded_bytes') or 0)
            done += got
            totals.append(max(got, known or record.get('estimated_bytes') or 0) or None)
            fractions += 1 if status == 'completed' else min(1.0, got / known) if known else 0
            if status in RUNNING:
                speed += int(record.get('speed_bps') or 0)
        sure = [value for value in totals if value]
        average = sum(sure) / len(sure) if sure else 0
        expected = int(sum(value or average for value in totals))
        left = max(0, expected - done)
        eta = left / speed if speed > 0 else None
        unread = sum(1 for r in records if r['status'] == 'queued' and self._is_youtube(r))
        if unread and eta is not None and self.settings.section('download')['youtube_auto_pace']:
            eta = max(eta, self.pace.seconds_for(unread))
        active = counts['running'] + counts['waiting']
        wanted = len(totals)
        bot = any(r['status'] == 'queued' and self._is_youtube(r) for r in records) and ytinfo.bot_blocked()
        ordered = sorted(records, key=lambda r: (r.get('group') or {}).get('index') or 0)
        return {
            'id': id, 'title': str(ordered[0]['group'].get('title') or 'Liste'), 'total': len(records),
            'counts': counts, 'downloaded_bytes': done, 'total_bytes': expected or None,
            'estimated': any(not r.get('total_bytes') for r in records if r['status'] != 'cancelled'),
            'speed_bps': speed, 'eta_seconds': None if eta is None else int(eta),
            'percent': round(100 * fractions / wanted, 1) if wanted else 0.0,
            'status': 'active' if active else 'paused' if counts['paused'] else 'failed' if counts['failed'] else
                      'completed' if counts['completed'] else 'cancelled',
            'waiting_for': 'bot' if bot else '', 'bot_wait_seconds': int(ytinfo.bot_wait_left()) if bot else 0,
            'folder': ordered[0].get('target_dir') or '', 'kind': (ordered[0].get('media_request') or {}).get('kind') or '',
            'created_at': min(r['created_at'] for r in records),
            'current': [{'id': r['id'], 'filename': r['filename'], 'status': r['status'],
                         'downloaded_bytes': r.get('downloaded_bytes') or 0, 'total_bytes': r.get('total_bytes'),
                         'speed_bps': r.get('speed_bps') or 0, 'message': r.get('message') or ''}
                        for r in ordered if r['status'] in RUNNING][:6],
            'errors': [{'id': r['id'], 'filename': r['filename'], 'error': r.get('error') or ''}
                       for r in ordered if r['status'] == 'failed'][:20],
        }

    def youtube_status(self) -> dict[str, Any]:
        with self.lock:
            waiting = sum(1 for r in self.records.values() if r['status'] == 'queued' and self._is_youtube(r))
            failed = sum(1 for r in self.records.values()
                         if r['status'] == 'failed' and self._is_youtube(r) and 'bot değilim' in str(r.get('error')))
        blocked = ytinfo.bot_blocked()
        return {'blocked': blocked, 'wait_seconds': int(ytinfo.bot_wait_left()), 'waiting': waiting if blocked else 0,
                'failed': failed, 'browser': ytinfo.browser() or 'none', 'pace': self.pace.status()}

    def youtube_retry(self) -> dict[str, Any]:
        """Try YouTube now (one video first), including the ones the check had failed before."""
        ytinfo.bot_try_now()
        with self.wake:
            for id, record in list(self.records.items()):
                if record['status'] == 'failed' and self._is_youtube(record) and 'bot değilim' in str(record.get('error')):
                    self.retry(id)
            for record in self.records.values():
                record['bot_waits'] = 0
            self.wake.notify_all()
        return self.youtube_status()

    def queue_running(self) -> bool:
        with self.lock:
            return any(r.get('in_queue') and r['status'] in ACTIVE for r in self.records.values())

    def has_active(self) -> bool:
        with self.lock:
            return bool(self.tasks) or any(r['status'] in ACTIVE for r in self.records.values())

    def has_unfinished_url(self, url: str) -> bool:
        with self.lock:
            return self._find_unfinished(url) is not None

    def completed_count(self) -> int:
        with self.lock:
            return self._completed

    def rename(self, id: str, filename: str) -> dict[str, Any]:
        """Change the file name; a completed file is renamed on disk without overwriting."""
        name = sanitize_filename(filename) if filename and filename.strip() else ''
        if not name:
            raise ValueError('Geçerli bir dosya adı gir.')
        with self.lock:
            record = self._record(id)
            if record['status'] != 'completed':
                if record['status'] == 'merging':
                    raise DownloadConflict('Dosya şu anda birleştiriliyor; biraz sonra yeniden dene.')
                self._update(id, filename=name, user_filename=True, category=category_for(name))
                return self.public(record)
            current = Path(record['saved_path']) if record.get('saved_path') else None
        if current is None or not current.is_file():
            raise DownloadNotFound('Dosya taşınmış veya silinmiş.')
        if name == current.name:
            return self.get(id)
        renamed = publish_file(current, current.parent, name)
        with self.lock:
            record = self._record(id)
            self._update(id, filename=renamed.name, saved_path=str(renamed), user_filename=True,
                         category=category_for(renamed.name))
            return self.public(record)

    def refresh(self, id: str, url: str, headers: dict[str, str] | None = None) -> dict[str, Any]:
        """Swap in a fresh link for an expired one and continue from the partial data.

        For files the new address is probed first; a known size must stay identical
        (``DownloadConflict`` otherwise). Blocking (network): call it from a worker thread.
        """
        with self.lock:
            record = copy.deepcopy(self._record(id))
            if record['status'] not in {'paused', 'failed', 'queued'} or id in self.tasks:
                raise DownloadConflict('Bağlantı yalnızca duraklatılmış veya hata vermiş indirmede yenilenebilir.')
        secret = self._secret(id)
        merged = {**secret, **{k: v for k, v in (headers or {}).items() if v}}
        if record['kind'] == 'file' or record.get('mode') == 'file':
            try:
                with make_client(url, 1, 15.0) as client:
                    probe = probe_url(client, url, build_headers(merged))
            except HTTPStatusFailure as exc:
                raise RefreshFailed(f'Yeni bağlantı kullanılamıyor (HTTP {exc.status}).') from None
            except Exception as exc:  # noqa: BLE001 - network / protocol errors
                raise RefreshFailed(f'Yeni bağlantıya ulaşılamadı ({type(exc).__name__}).') from None
            known = record.get('total_bytes')
            if known and probe.size != known:
                found = 'bilinmiyor' if probe.size is None else f'{probe.size} bayt'
                raise DownloadConflict(f'Yeni bağlantıdaki dosya farklı: boyut {found}, beklenen {known} bayt.')
        with self.wake:
            record = self._record(id)
            if record['status'] not in {'paused', 'failed', 'queued'} or id in self.tasks:
                raise DownloadConflict('İndirme bu arada yeniden başladı; bağlantı yenilenmedi.')
            if merged != secret:
                atomic_write_json(self.directory(id) / 'secret.json', {'headers': merged})
            rebind_state(self.directory(id) / 'download.mtstate', url)
            waiting = record.get('awaiting_folder')
            self._update(id, url=url, status='paused' if waiting else 'queued', error=None, finished_at=None,
                         network_failure=False, auto_resumes=0,
                         message=AWAITING_FOLDER if waiting else 'Bağlantı yenilendi; kaldığı yerden devam ediyor.')
            self._index(record)
            self.wake.notify_all()
            return self.public(record)

    def checksum(self, id: str, algo: str) -> dict[str, Any]:
        """Start hashing the completed file in a thread; progress is in ``record.checksum``."""
        if algo not in CHECKSUM_ALGORITHMS:
            raise ValueError(algo)
        path = self.saved_file(id)
        with self.lock:
            record = self._record(id)
            if id in self._checksums:
                return self.public(record)
            self._checksums.add(id)
            self._update(id, checksum={'algo': algo, 'status': 'running', 'value': None, 'progress': 0})
            snapshot = self.public(record)
        threading.Thread(target=self._hash_file, args=(id, path, algo), name=f'mt-checksum-{id[:8]}',
                         daemon=True).start()
        return snapshot

    def _hash_file(self, id: str, path: Path, algo: str) -> None:
        digest = hashlib.new(algo)
        try:
            size = max(1, path.stat().st_size)
            done, reported = 0, time.monotonic()
            with path.open('rb') as reader:
                while chunk := reader.read(4 * 1024 * 1024):
                    if self._stopping.is_set():
                        raise OSError('stopped')
                    digest.update(chunk)
                    done += len(chunk)
                    if time.monotonic() - reported >= 0.5:
                        reported = time.monotonic()
                        self._update(id, checksum={'algo': algo, 'status': 'running', 'value': None,
                                                   'progress': min(99, int(done * 100 / size))})
            result = {'algo': algo, 'status': 'done', 'value': digest.hexdigest(), 'progress': 100}
        except OSError:
            result = {'algo': algo, 'status': 'error', 'value': None, 'progress': 0}
        finally:
            with self.lock:
                self._checksums.discard(id)
        self._update(id, checksum=result)

    def stats_summary(self) -> dict[str, Any]:
        return self.stats.summary()

    def _remove_partial(self, id: str) -> None:
        directory = self.directory(id)
        for name in ('download.mtpart', 'download.mtstate'):
            (directory / name).unlink(missing_ok=True)
        shutil.rmtree(directory / 'media', ignore_errors=True)
        shutil.rmtree(directory / 'fast', ignore_errors=True)

    # ------------------------------------------------------------------ scheduling
    def _schedule(self) -> None:
        while not self._stopping.is_set():
            with self.wake:
                limit = self.settings.section('download')['max_concurrent']
                self._measure_speed()
                # Videos the "not a bot" check stopped go behind the others.
                queued = sorted((r for r in self.records.values() if r['status'] == 'queued' and r['id'] not in self.tasks),
                                key=lambda r: (r.get('bot_waits') or 0, r.get('order') or 0, r['created_at']))
                # Transcripts are a few kilobytes: they have their own lane and never wait
                # behind big videos (nor take their places).
                light = sum(1 for id in self.tasks if self._is_light(self.records.get(id)))
                free = {False: max(0, limit - (len(self.tasks) - light)), True: max(0, LIGHT_SLOTS - light)}
                chosen, waiting = [], []
                for record in queued:
                    lane = self._is_light(record)
                    if free[lane] > 0 and not self._youtube_ready(record):
                        continue        # other sites go on meanwhile
                    if free[lane] > 0:
                        free[lane] -= 1
                        chosen.append(record)
                        if self._is_youtube(record):
                            self._reading.add(record['id'])
                            self._youtube_next = time.monotonic() + self.settings.section('download')['youtube_delay']
                    else:
                        waiting.append(record)
                for record in chosen:
                    task = Task()
                    task.thread = threading.Thread(target=self._run, args=(record['id'], task),
                                                   name=f"mt-download-{record['id'][:8]}", daemon=True)
                    self.tasks[record['id']] = task
                    self._update(record['id'], status='probing', message='Bağlantı inceleniyor…', error=None)
                    task.thread.start()
                self._read_next(waiting)
                self.wake.wait(timeout=0.5)

    @staticmethod
    def _is_youtube(record: dict[str, Any]) -> bool:
        return record.get('mode') == 'media' and ytinfo.is_youtube(record.get('url') or '')

    def _youtube_ready(self, record: dict[str, Any]) -> bool:
        """Whether this download may start now (lock held): pause after a "not a bot" check,
        then a single try, and the user's own pause between videos."""
        if not self._is_youtube(record):
            return True
        if ytinfo.bot_blocked() and (ytinfo.bot_wait_left() > 0 or self._reading):
            return False
        if time.monotonic() < self._youtube_next:
            return False
        if not self.settings.section('download')['youtube_auto_pace'] or ytinfo.has(record['url']):
            return True
        # One page at a time once more than a handful was read, below YouTube's hourly limit.
        return self.pace.wait() <= 0 and (not self._reading or self.pace.relaxed())

    def _measure_speed(self) -> None:
        """Usual total speed while downloading (a slow moving average; lock held)."""
        speed = sum(int(r.get('speed_bps') or 0) for id in self.tasks
                    if (r := self.records.get(id)) and r['status'] == 'downloading')
        if speed > 50_000:
            self._speed = speed if not self._speed else self._speed * 0.97 + speed * 0.03

    def typical_speed(self) -> int:
        """Bytes per second to expect; 0 before anything was ever downloaded."""
        with self.lock:
            if self._speed:
                return int(self._speed)
            done = sorted((r for r in self.records.values()
                           if r['status'] == 'completed' and (r.get('total_bytes') or 0) > 1_000_000),
                          key=lambda r: r.get('finished_at') or '')[-20:]
            speeds = sorted(value for r in done if (value := self.public(r).get('average_speed_bps')))
        return int(speeds[len(speeds) // 2]) if speeds else 0

    @staticmethod
    def _is_light(record: dict[str, Any] | None) -> bool:
        return bool(record) and record.get('mode') == 'media' \
            and (record.get('media_request') or {}).get('kind') == 'transcript'

    def _read_next(self, waiting: list[dict[str, Any]]) -> None:
        """Read the pages of the next few queued videos while others download (lock held)."""
        if self.settings.section('download')['youtube_delay']:
            return
        for record in waiting[:READ_AHEAD]:
            if self._read_ahead_running >= READ_AHEAD_WORKERS:
                return
            id = record['id']
            if record.get('mode') != 'media' or id in self._read_ahead_done:
                continue
            if self._is_youtube(record) and self.settings.section('download')['youtube_auto_pace'] \
                    and not self.pace.relaxed() and (self._reading or self.pace.wait() > 0):
                return
            self._read_ahead_done.add(id)
            self._read_ahead_running += 1
            threading.Thread(target=self._read_one, args=(record['url'], record.get('page_url', ''), self._secret(id)),
                             name=f'mt-ahead-{id[:8]}', daemon=True).start()

    def _read_one(self, url: str, page_url: str, headers: dict[str, str]) -> None:
        try:
            self.read_ahead(url, page_url, headers)
        except Exception:  # noqa: BLE001 - only a speed-up
            logging.debug('Ön inceleme başarısız', exc_info=True)
        finally:
            with self.wake:
                self._read_ahead_running -= 1
                self.wake.notify_all()

    def _run(self, id: str, task: Task) -> None:
        try:
            with self.lock:
                record = copy.deepcopy(self._record(id))
            headers = self._secret(id)
            if record['mode'] == 'auto':
                direct = detect_direct(record['url'], headers)
                if task.stop:
                    raise DownloadStopped(task.stop)
                mode = 'file' if direct else 'media'
                fields: dict[str, Any] = {'mode': mode, 'kind': mode, 'resumable': mode == 'media',
                                          'media': record['media_request'] if mode == 'media' else None}
                if direct and not record['user_filename']:
                    fields.update(filename=direct.filename, category=category_for(direct.filename, direct.content_type))
                if direct:
                    fields['total_bytes'] = direct.filesize
                self._task_update(id, task, **fields)
                with self.lock:
                    record = copy.deepcopy(self._record(id))
            if record['mode'] == 'media':
                self._run_media(id, task, record, headers)
            else:
                self._run_file(id, task, record, headers)
        except DownloadStopped as stopped:
            self._stopped(id, task, stopped.reason)
        except DownloadNotFound:
            pass
        except BotBlocked as failure:
            self._bot_blocked(id, task, str(failure))
        except DownloadFailed as failure:
            self._failed(id, task, str(failure), network_failure=failure.network)
        except Exception as exc:  # noqa: BLE001 - recorded on the item
            logging.exception('İndirme hatası')
            self._failed(id, task, f'İndirme tamamlanamadı ({type(exc).__name__}).')
        finally:
            with self.wake:
                if self.tasks.get(id) is task:
                    del self.tasks[id]
                    self._reading.discard(id)
                if id in self.pending_delete:
                    self.pending_delete.discard(id)
                    shutil.rmtree(self.directory(id), ignore_errors=True)
                self.wake.notify_all()

    def _stop_reason(self, task: Task) -> Callable[[], str | None]:
        return lambda: task.stop

    def _run_file(self, id: str, task: Task, record: dict, headers: dict[str, str]) -> None:
        directory = self.directory(id)
        engine = SegmentedDownloader(
            record['url'], directory / 'download.mtpart', directory / 'download.mtstate', headers=headers,
            connections=record['connections'], limiter=self.limiter, limit=self._limit_for(id),
            min_split=self.min_split,
            on_progress=lambda snapshot: self._task_update(id, task, **snapshot),
            on_message=lambda text: self._task_update(id, task, message=text),
            stall_timeout=self.stall_timeout, should_stop=self._stop_reason(task))
        probe = engine.probe()
        fields: dict[str, Any] = {'total_bytes': probe.size, 'resumable': bool(probe.ranges and probe.size)}
        filename = record['filename']
        if not record['user_filename']:
            filename = choose_filename(disposition=probe.disposition, url=probe.final_url or record['url'],
                                       content_type=probe.content_type)
        elif '.' not in filename.strip('.'):
            filename = choose_filename(suggested=filename, content_type=probe.content_type)
        category = category_for(filename, probe.content_type)
        connections = record['connections'] if fields['resumable'] else 1
        target = str(self._target_directory(category, record))
        self._task_update(id, task, **fields, filename=filename, category=category, status='downloading',
                          target_dir=target, message=self._downloading_message(target, single=connections == 1))
        engine.run()
        if task.stop:
            raise DownloadStopped(task.stop)
        self._finish(id, task, directory / 'download.mtpart', filename, category)

    def _run_media(self, id: str, task: Task, record: dict, headers: dict[str, str]) -> None:
        media = record['media'] or record['media_request']
        self._task_update(id, task, status='downloading', active_connections=record['connections'],
                          message=self._downloading_message(record.get('target_dir', ''), media=True))
        if fast_media.eligible(record['url']):
            try:
                self._run_fast(id, task, record, headers, media)
                return
            except fast_media.FastPathUnavailable as reason:
                logging.info('Hızlı medya yolu kullanılamadı (%s); yt-dlp ile indiriliyor.', reason)
                if task.stop:
                    raise DownloadStopped(task.stop) from None
                self._task_update(id, task, segments=[], downloaded_bytes=0, total_bytes=None,
                                  message=self._downloading_message(record.get('target_dir', ''), media=True))
        if media.get('kind') == 'transcript':
            # Sites without the fast path: fetch the audio and let speech-to-text write the transcript.
            media = {**media, 'kind': 'audio', 'audio_format': 'auto', 'subtitles': False}
            record = {**record, 'media': media}
            self._run_media_ytdlp(id, task, record, headers, transcript_only=True)
            return
        self._run_media_ytdlp(id, task, record, headers)

    def _page_read(self, id: str, task: Task, info: dict) -> None:
        """The page answered: the next one may be read; show the real title."""
        with self.wake:
            self._reading.discard(id)
            record = self.records.get(id)
            if record is None or self.tasks.get(id) is not task:
                return
            fields: dict[str, Any] = {'bot_waits': 0}
            if not record.get('user_filename'):
                name = (record.get('name_prefix') or '') + self._styled(info)
                fields['filename'] = sanitize_filename(name, 'medya')
            self._task_update(id, task, **fields)
            self.wake.notify_all()

    def _styled(self, info: dict, title: str = '') -> str:
        """File name (without extension) in the style chosen in the settings."""
        title = title or str(info.get('title') or 'medya')[:200]
        style = self.settings.section('download')['filename_style']
        channel = str(info.get('channel') or info.get('uploader') or '').strip()[:60]
        date = str(info.get('upload_date') or '')
        if style == 'channel_title' and channel:
            return f'{channel} - {title}'
        if style == 'date_title' and len(date) == 8 and date.isdigit():
            return f'{date[:4]}-{date[4:6]}-{date[6:]} {title}'
        if style == 'title_id' and info.get('id'):
            return f'{title[:180]} [{str(info["id"])[:40]}]'
        return title

    def _run_fast(self, id: str, task: Task, record: dict, headers: dict[str, str], media: dict) -> None:
        directory = self.directory(id) / 'fast'
        settings = self.settings.section('download')
        enrichment = {key: settings[key] for key in ('embed_metadata', 'embed_cover', 'sponsorblock')}
        try:
            result = fast_media.run_fast_media(
                record['url'], record.get('page_url', ''), media, record['connections'], headers, directory,
                update=lambda **fields: self._task_update(id, task, **fields),
                should_stop=self._stop_reason(task), limiter=self.limiter, limit=self._limit_for(id),
                stall_timeout=self.stall_timeout, min_split=self.min_split,
                on_info=lambda info: self._page_read(id, task, info), extras=enrichment)
        except fast_media.NoCaptions:
            if not (media.get('whisper_fallback') and self.transcriber):
                raise DownloadFailed('Bu videoda altyazı yok. Transkript için “Altyazı yoksa Whisper” seçeneğini aç.',
                                     permanent=True) from None
            # Download the audio, hand it to speech-to-text and keep no audio file.
            audio_media = {**media, 'kind': 'audio', 'subtitles': False, 'also_audio': False}
            result = fast_media.run_fast_media(
                record['url'], record.get('page_url', ''), audio_media, record['connections'], headers, directory,
                update=lambda **fields: self._task_update(id, task, **fields),
                should_stop=self._stop_reason(task), limiter=self.limiter, limit=self._limit_for(id),
                stall_timeout=self.stall_timeout, min_split=self.min_split)
            self._transcribe_and_finish(id, task, result.path, result.title)
            shutil.rmtree(directory, ignore_errors=True)
            return
        if task.stop:
            raise DownloadStopped(task.stop)
        prefix = record.get('name_prefix') or ''
        title = result.title
        with self.lock:  # the user may have renamed it while it was downloading
            current = copy.deepcopy(self.records.get(id) or record)
        stem = Path(current['filename']).stem if current.get('user_filename') \
            else prefix + self._styled(result.info or {}, title)
        stem = sanitize_filename(stem, 'medya')
        filename = sanitize_filename(stem + result.path.suffix.lower(), 'medya')
        category = 'document' if media.get('kind') == 'transcript' else category_for(filename)
        extras = [(path, stem + suffix) for path, suffix in result.extras]
        if media.get('kind') == 'transcript':
            srt = result.path.with_suffix('.srt')
            if srt.is_file():
                extras.append((srt, stem + '.srt'))
        job = None
        if result.captions_missing and media.get('whisper_fallback') and self.transcriber:
            audio = next((path for path, _ in result.extras if path.suffix in {'.m4a', '.opus', '.ogg', '.mp3'}), None)
            job = self._send_to_transcriber(audio or result.path, title)
        self._finish(id, task, result.path, filename, category, note=result.note, extras=extras,
                     transcript_job=job, work_dir=directory)

    def _send_to_transcriber(self, path: Path | None, title: str) -> str | None:
        if not path or not self.transcriber:
            return None
        try:
            return self.transcriber(path, title)
        except Exception:  # noqa: BLE001 - the download itself succeeded
            logging.exception('Transkripsiyon işi oluşturulamadı')
            return None

    def _transcribe_and_finish(self, id: str, task: Task, audio: Path | None, title: str) -> None:
        job = self._send_to_transcriber(audio, title)
        if not job:
            raise DownloadFailed('Altyazı yok ve ses transkripsiyon kuyruğuna eklenemedi.', permanent=False)
        if task.stop:
            raise DownloadStopped(task.stop)
        self._task_update(id, task, status='completed', saved_path=None, network_failure=False, speed_bps=0,
                          eta_seconds=0, active_connections=0, error=None, finished_at=now(), transcript_job=job,
                          message='Altyazı yoktu; ses Whisper ile yazıya dökülmek üzere Transkriptler kuyruğuna eklendi.')

    def _run_media_ytdlp(self, id: str, task: Task, record: dict, headers: dict[str, str],
                         transcript_only: bool = False) -> None:
        options = record['media'] or record['media_request']
        if ytinfo.is_youtube(record['url']) and ytinfo.browser() and not headers.get('cookie'):
            options = {**options, 'browser': ytinfo.browser()}
        result = run_media_download(record['url'], record.get('page_url', ''), options,
                                    record['connections'], headers, self.directory(id) / 'media',
                                    update=lambda **fields: self._task_update(id, task, **fields),
                                    should_stop=self._stop_reason(task), rate_limit=lambda: self._media_rate(id))
        if transcript_only:
            self._transcribe_and_finish(id, task, result.path, result.title)
            shutil.rmtree(self.directory(id) / 'media', ignore_errors=True)
            return
        filename = (record.get('name_prefix') or '') + result.filename
        with self.lock:  # the user may have renamed it while it was downloading
            current = copy.deepcopy(self.records.get(id) or record)
        if current.get('user_filename'):
            filename = sanitize_filename(Path(current['filename']).stem + result.path.suffix.lower())
        filename = sanitize_filename(filename, 'medya')
        category = category_for(filename)
        job = None
        note = result.note
        extras: list[tuple[Path, str]] = []
        media = record.get('media') or {}
        if media.get('subtitles'):
            extras = self._captions_of(record, headers, result.path.parent, Path(filename).stem)
            if not extras and media.get('whisper_fallback'):
                job = self._send_to_transcriber(result.path, result.title)
            elif not extras:
                note = f'{note} Altyazı bulunamadı.'.strip()
        self._finish(id, task, result.path, filename, category, note=note, extras=extras, transcript_job=job,
                     work_dir=self.directory(id) / 'media')

    @staticmethod
    def _captions_of(record: dict, headers: dict[str, str], folder: Path, stem: str) -> list[tuple[Path, str]]:
        """Caption files for a video that had to be downloaded by yt-dlp (HLS etc.)."""
        url = record['url']
        if not ytinfo.known_media_site(url):
            return []
        try:
            files = captions.transcript_files(ytinfo.extract(url, record.get('page_url', ''), headers), stem)
            if not files:
                return []
            srt, txt = folder / 'transcript.srt', folder / 'transcript.txt'
            srt.write_text(files['srt'], encoding='utf-8')
            txt.write_text(files['txt'], encoding='utf-8')
            return [(srt, f'{stem}.{files["language"]}.srt'), (txt, f'{stem}.txt')]
        except Exception:  # noqa: BLE001 - the video itself succeeded
            logging.warning('Altyazı alınamadı', exc_info=True)
            return []

    @staticmethod
    def _downloading_message(target_dir: str, *, media: bool = False, single: bool = False) -> str:
        """E.g. "İndiriliyor… Tamamlanınca İndirilenler klasörüne kaydedilecek." """
        start = 'Medya indiriliyor…' if media else 'Tek bağlantıyla indiriliyor…' if single else 'İndiriliyor…'
        name = Path(target_dir).name if target_dir else ''
        return f'{start} Tamamlanınca {name} klasörüne kaydedilecek.' if name else start

    def download_folder(self) -> Path:
        """The base folder: settings ``download.folder`` or the system Downloads folder."""
        folder = str(self.settings.section('download').get('folder') or '').strip()
        return Path(folder) if folder else Path(self.destination())

    def _target_directory(self, category: str, record: dict[str, Any] | None = None) -> Path:
        if record and record.get('user_target_dir'):
            return Path(record['user_target_dir'])
        base = self.download_folder()
        if self.settings.section('download')['sort_into_folders']:
            base = base / 'MultiTool' / FOLDER_NAMES.get(category, FOLDER_NAMES['other'])
        return base

    def _finish(self, id: str, task: Task, source: Path, filename: str, category: str, note: str = '',
                extras: list[tuple[Path, str]] | None = None, transcript_job: str | None = None,
                work_dir: Path | None = None) -> None:
        with self.lock:
            if self.tasks.get(id) is not task or task.stop:
                raise DownloadStopped(task.stop or 'cancel')
            current = self.records.get(id) or {}
            if current.get('kind') == 'file' and current.get('user_filename') and current.get('filename') != filename:
                # Renamed (PATCH) while downloading: the user's name wins, keeping the extension.
                renamed = current['filename']
                if '.' not in renamed.strip('.') and Path(filename).suffix:
                    renamed = sanitize_filename(renamed + Path(filename).suffix)
                filename, category = renamed, category_for(renamed)
        with self.lock:
            target = self._target_directory(category, self.records.get(id))
        saved = publish_file(source, target, filename)
        size = saved.stat().st_size
        extra_files = []
        for path, name in extras or []:
            if path.is_file():
                try:
                    extra = publish_file(path, saved.parent, name)
                    extra_files.append({'path': str(extra), 'name': extra.name, 'size': extra.stat().st_size})
                except OSError:
                    logging.warning('Ek dosya kaydedilemedi: %s', name)
        (self.directory(id) / 'secret.json').unlink(missing_ok=True)
        if work_dir is not None:        # before "completed", so finished really means finished
            shutil.rmtree(work_dir, ignore_errors=True)
        message = 'İndirme tamamlandı.' + (f' {note}' if note else '')
        if transcript_job:
            message += ' Altyazı olmadığı için ses Whisper transkripsiyon kuyruğuna eklendi.'
        with self.lock:
            record = self.records.get(id)
            segments = record.get('segments') if record else []
        if segments:
            segments = [{'start': 0, 'end': max(0, size - 1), 'done': size, 'active': False, 'speed_bps': 0}]
        self._task_update(id, task, status='completed', saved_path=str(saved), filename=saved.name,
                          category=category, target_dir=str(saved.parent), network_failure=False, total_bytes=size, downloaded_bytes=size, speed_bps=0,
                          eta_seconds=0, active_connections=0, segments=segments, message=message,
                          error=None, finished_at=now(), extra_files=extra_files, transcript_job=transcript_job)
        if current.get('kind') == 'media':
            self.archive.add(current.get('url') or '', current.get('media_request'), str(saved))
        self._completed_hooks(id, saved, size)

    def _completed_hooks(self, id: str, saved: Path, size: int) -> None:
        """Statistics, desktop notification and the optional ClamAV scan of a finished file."""
        with self.lock:
            record = self.records.get(id)
            if record is None or record.get('status') != 'completed':
                return
            self._completed += 1
            seconds, _ = self._activity(record)
            self.limits.pop(id, None)
        self.stats.record(size, seconds)
        settings = self.settings.section('download')
        if settings.get('notify_on_complete'):
            try:
                self.notifier('İndirme tamamlandı', saved.name)
            except Exception:  # noqa: BLE001
                logging.debug('Bildirim gösterilemedi', exc_info=True)
        if settings.get('scan_with_clamav') and self.scanner_available():
            self._update(id, scan={'status': 'running', 'detail': ''})
            threading.Thread(target=self._scan, args=(id, saved), name=f'mt-scan-{id[:8]}', daemon=True).start()

    def _scan(self, id: str, path: Path) -> None:
        try:
            result = self.scanner(path)
        except Exception as exc:  # noqa: BLE001
            result = {'status': 'error', 'detail': f'Virüs taraması başarısız ({type(exc).__name__}).'}
        status = result.get('status') if result.get('status') in {'clean', 'infected', 'error'} else 'error'
        self._update(id, scan={'status': status, 'detail': str(result.get('detail') or '')[:300]})
        if status == 'infected':
            try:
                self.notifier('Virüs bulundu!', f'{path.name}: {result.get("detail") or ""}'.strip())
            except Exception:  # noqa: BLE001
                pass

    def _stopped(self, id: str, task: Task, reason: str) -> None:
        with self.lock:
            record = self.records.get(id)
            if record is None:
                return
            if reason == 'cancel':
                self._remove_partial(id)
                return
            if record['status'] == 'queued':  # resumed again before the worker exited
                return
            message = ('Uygulama kapandığı için duraklatıldı; devam ettirebilirsin.' if reason == 'shutdown'
                       else record.get('message') or 'Duraklatıldı.')
            self._update(id, status='paused', speed_bps=0, eta_seconds=None, active_connections=0, message=message)

    def _bot_blocked(self, id: str, task: Task, message: str) -> None:
        """Back into the queue (behind the others) until YouTube answers again."""
        ytinfo.note_bot_check()
        with self.wake:
            record = self.records.get(id)
            if record is None or task.stop:
                self._failed(id, task, message)
                return
            waits = int(record.get('bot_waits') or 0) + 1
            if waits > MAX_BOT_WAITS:
                self._failed(id, task, message)
                return
            self._update(id, status='queued', message=BOT_WAITING, error=None, bot_waits=waits, speed_bps=0,
                         eta_seconds=None, active_connections=0)
            self._read_ahead_done.discard(id)

    def _failed(self, id: str, task: Task, message: str, network_failure: bool = False) -> None:
        route = network.monitor().peek() if network_failure else None
        with self.lock:
            record = self.records.get(id)
            if record is None or task.stop == 'cancel' or record['status'] == 'cancelled':
                return
            if task.stop:
                self._stopped(id, task, task.stop)
                return
            extra: dict[str, Any] = {'network_failure': network_failure}
            if network_failure:
                extra.update(failed_route_mode=route.mode if route else 'offline',
                             failed_route_proxy=route.proxy if route else None)
            self._update(id, status='failed', error=message,
                         message=('Ağ bağlantısı yok; bağlantı gelince otomatik devam edecek.' if network_failure
                                  else 'İndirme başarısız oldu.'),
                         speed_bps=0, eta_seconds=None, active_connections=0, finished_at=now(), **extra)

    # ------------------------------------------------------------------ network recovery
    def _watch_network(self) -> None:
        """Re-queue downloads that failed for lack of network once a working route appears."""
        while not self._stopping.wait(self.network_watch_interval):
            try:
                self._resume_network_failures()
            except Exception:  # noqa: BLE001
                logging.exception('Ağ izleyicisi hatası')

    def _resume_network_failures(self) -> int:
        with self.lock:
            waiting = [dict(r) for r in self.records.values()
                       if r['status'] == 'failed' and r.get('network_failure')
                       and int(r.get('auto_resumes') or 0) < MAX_AUTO_RESUMES]
        if not waiting:
            return 0
        route = network.get_route()  # blocking detection, outside the lock
        if not route.online:
            return 0
        resumed = 0
        with self.wake:
            for item in waiting:
                record = self.records.get(item['id'])
                if record is None or record['status'] != 'failed' or not record.get('network_failure'):
                    continue
                if record.get('failed_route_mode') != 'offline' and record.get('failed_route_proxy') == route.proxy:
                    continue  # same working route as when it failed: nothing changed
                self._update(record['id'], status='queued', error=None, finished_at=None, network_failure=False,
                             auto_resumes=int(record.get('auto_resumes') or 0) + 1,
                             message=f'Ağ bağlantısı geri geldi ({route.label}); indirme sürüyor.')
                resumed += 1
            if resumed:
                self.wake.notify_all()
        return resumed
