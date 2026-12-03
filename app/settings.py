"""Persistent user settings (``<data>/settings.json``).

The file is rewritten atomically. Loading is forgiving: a missing, corrupt or partially
invalid file falls back to defaults field by field, so a bad value never prevents the
app from starting. Updates (``PUT /api/settings``) are strict: they are deep-merged
into the current settings and rejected with a Turkish message when invalid.
"""
from __future__ import annotations

import copy
import json
import logging
import os
from pathlib import Path
import re
import threading
from typing import Any, Callable

from .media import AUDIO_FORMATS, VIDEO_FORMATS
from .sources import BROWSERS

MODELS = ('tiny', 'turbo', 'small', 'medium', 'large-v3')
MODEL_LABELS = {'tiny': 'Deneme', 'turbo': 'Hızlı', 'small': 'Dengeli', 'medium': 'Detaylı', 'large-v3': 'En detaylı'}
LANGUAGES = ('tr', 'en', 'auto')
PROFILES = ('lecture', 'verbatim')
VIEWS = ('downloads', 'transcripts', 'new', 'settings')
THEMES = ('dark', 'light', 'system')

DEFAULTS: dict[str, dict[str, Any]] = {
    'transcribe': {'model': 'small', 'language': 'tr', 'transcription_profile': 'lecture', 'hotwords': ''},
    'download': {
        'connections': 8,
        'max_concurrent': 3,
        'media_kind': 'video',
        'audio_format': 'auto',
        'video_format': 'mp4',
        'video_height': 0,
        'speed_limit_kbps': 0,
        'sort_into_folders': False,
        'folder': '',               # '' = system Downloads / İndirilenler folder
        'notify_on_complete': True,     # desktop notification (notify-send) when a download completes
        'scan_with_clamav': False,      # scan finished files with clamscan (only when installed)
        'monitor_clipboard': True,      # offer copied download links in the mini window (IDM style)
        'ask_folder': True,             # ask where to save before a download starts (nothing transfers before)
        'last_folder': '',              # last folder chosen in the folder dialog
        'save_transcript': False,       # page videos: also save the source captions as .srt + .txt
        'save_audio_too': False,        # page videos: also save the audio as its own file
        'whisper_fallback': True,       # no captions → local speech-to-text (Whisper) job
        # v3.5 fine tuning
        'youtube_browser': 'none',      # read YouTube with this browser's session ("not a bot" check)
        'youtube_auto_pace': True,     # keep below YouTube's hourly limit (pace.py)
        'youtube_delay': 0,             # seconds between two YouTube videos of the queue
        'skip_downloaded': True,        # lists: skip videos whose file is already on this computer
        'list_subfolder': True,         # lists: own folder named after the list
        'list_numbered': True,          # lists: "001 - " before the file names
        'filename_style': 'title',      # title | channel_title | date_title | title_id
        'embed_metadata': True,         # title, channel, date and chapters inside the file
        'embed_cover': False,           # the thumbnail as the file's cover picture
        'sponsorblock': 'off',          # off | mark (SponsorBlock parts as chapters)
    },
    'capture': {
        'enabled': True,
        'min_size_mb': 1,
        'skip_extensions': ['html', 'htm', 'php', 'json', 'xml', 'txt'],
    },
    'ui': {'theme': 'dark', 'last_view': 'downloads', 'show_progress_window': True,
           'close_window_on_complete': False},
    # Queue scheduler: start / stop the queue at HH:MM on the selected days (0 = Monday) and
    # an optional action once every active download has finished.
    'scheduler': {'enabled': False, 'start_time': '', 'stop_time': '', 'days': [0, 1, 2, 3, 4, 5, 6],
                  'after_done': 'none'},
}
FILENAME_STYLES = ('title', 'channel_title', 'date_title', 'title_id')
AFTER_DONE = ('none', 'notify', 'sleep', 'shutdown')


class SettingsError(ValueError):
    """Raised for an invalid settings update; the message is user-facing (Turkish)."""


def _choice(options) -> Callable[[Any], Any]:
    def check(value):
        if not isinstance(value, str) or value not in options:
            raise SettingsError('geçersiz seçim')
        return value
    return check


def _integer(minimum: int, maximum: int) -> Callable[[Any], int]:
    def check(value):
        if type(value) is not int or not minimum <= value <= maximum:
            raise SettingsError(f'{minimum}–{maximum} arasında tam sayı olmalı')
        return value
    return check


def _boolean(value):
    if type(value) is not bool:
        raise SettingsError('açık/kapalı (true/false) olmalı')
    return value


def _hotwords(value):
    if not isinstance(value, str) or len(value) > 2000:
        raise SettingsError('en fazla 2000 karakterlik metin olmalı')
    return value


def _folder(value):
    """Download folder: '' (system Downloads) or an absolute path; ``~`` is expanded."""
    if not isinstance(value, str) or len(value) > 4096 or any(c in value for c in '\x00\r\n'):
        raise SettingsError('klasör yolu metin olmalı')
    text = value.strip()
    if not text:
        return ''
    path = os.path.expanduser(text)
    if not os.path.isabs(path):
        raise SettingsError('tam (mutlak) bir klasör yolu olmalı, ör. /home/kullanici/İndirilenler')
    return os.path.normpath(path)


def ensure_folder(path: str) -> None:
    """Create the download folder when missing; a Turkish SettingsError when impossible."""
    if not path:
        return
    try:
        Path(path).mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise SettingsError(f'Geçersiz ayar download.folder: klasör oluşturulamadı ({exc.strerror or exc}).') from None
    if not os.path.isdir(path) or not os.access(path, os.W_OK):
        raise SettingsError('Geçersiz ayar download.folder: klasöre yazılamıyor.')


def _size_mb(value):
    if type(value) not in (int, float) or not 0 <= value <= 1_000_000 or value != value:
        raise SettingsError('0 veya daha büyük bir sayı olmalı')
    return value


def _extensions(value):
    if not isinstance(value, list) or len(value) > 200:
        raise SettingsError('uzantı listesi olmalı')
    result: list[str] = []
    for item in value:
        if not isinstance(item, str):
            raise SettingsError('uzantılar metin olmalı')
        extension = item.strip().lower().lstrip('.')
        if not re.fullmatch(r'[a-z0-9_+-]{1,16}', extension):
            raise SettingsError(f'geçersiz uzantı: {item[:20]!r}')
        if extension not in result:
            result.append(extension)
    return result


def _clock_time(value):
    """'' (not set) or a 24-hour ``HH:MM`` time."""
    if not isinstance(value, str):
        raise SettingsError('SS:DD biçiminde saat olmalı')
    text = value.strip()
    if not text:
        return ''
    match = re.fullmatch(r'([01]?\d|2[0-3]):([0-5]\d)', text)
    if not match:
        raise SettingsError('SS:DD biçiminde saat olmalı (ör. 02:30)')
    return f'{int(match.group(1)):02d}:{match.group(2)}'


def _days(value):
    """Weekdays 0 (Monday) … 6 (Sunday), unique and sorted."""
    if not isinstance(value, list) or len(value) > 7 or any(type(day) is not int or not 0 <= day <= 6 for day in value):
        raise SettingsError('0 (Pazartesi) ile 6 (Pazar) arasındaki günlerin listesi olmalı')
    return sorted(set(value))


VALIDATORS: dict[str, dict[str, Callable[[Any], Any]]] = {
    'transcribe': {
        'model': _choice(MODELS),
        'language': _choice(LANGUAGES),
        'transcription_profile': _choice(PROFILES),
        'hotwords': _hotwords,
    },
    'download': {
        'connections': _integer(1, 16),
        'max_concurrent': _integer(1, 8),
        'media_kind': _choice(('audio', 'video')),
        'audio_format': _choice(AUDIO_FORMATS),
        'video_format': _choice(VIDEO_FORMATS),
        'video_height': _integer(0, 8640),
        'speed_limit_kbps': _integer(0, 10_000_000),
        'sort_into_folders': _boolean,
        'folder': _folder,
        'notify_on_complete': _boolean,
        'scan_with_clamav': _boolean,
        'monitor_clipboard': _boolean,
        'ask_folder': _boolean,
        'last_folder': _folder,
        'save_transcript': _boolean,
        'save_audio_too': _boolean,
        'whisper_fallback': _boolean,
        'youtube_browser': _choice(tuple(sorted(BROWSERS))),
        'youtube_auto_pace': _boolean,
        'youtube_delay': _integer(0, 120),
        'skip_downloaded': _boolean,
        'list_subfolder': _boolean,
        'list_numbered': _boolean,
        'filename_style': _choice(FILENAME_STYLES),
        'embed_metadata': _boolean,
        'embed_cover': _boolean,
        'sponsorblock': _choice(('off', 'mark')),
    },
    'capture': {
        'enabled': _boolean,
        'min_size_mb': _size_mb,
        'skip_extensions': _extensions,
    },
    'ui': {
        'theme': _choice(THEMES),
        'last_view': _choice(VIEWS),
        'show_progress_window': _boolean,
        'close_window_on_complete': _boolean,
    },
    'scheduler': {
        'enabled': _boolean,
        'start_time': _clock_time,
        'stop_time': _clock_time,
        'days': _days,
        'after_done': _choice(AFTER_DONE),
    },
}


def validate_patch(patch: Any) -> dict[str, dict[str, Any]]:
    """Validate a partial settings object; unknown sections/keys are ignored."""
    if not isinstance(patch, dict):
        raise SettingsError('Ayarlar bir JSON nesnesi olmalı.')
    clean: dict[str, dict[str, Any]] = {}
    for section, values in patch.items():
        validators = VALIDATORS.get(section)
        if validators is None:
            continue
        if not isinstance(values, dict):
            raise SettingsError(f'"{section}" ayarları bir nesne olmalı.')
        for key, value in values.items():
            validator = validators.get(key)
            if validator is None:
                continue
            try:
                clean.setdefault(section, {})[key] = validator(value)
            except SettingsError as exc:
                raise SettingsError(f'Geçersiz ayar {section}.{key}: {exc}.') from None
    return clean


def sanitize(raw: Any) -> dict[str, dict[str, Any]]:
    """Defaults overlaid with every individually valid value from ``raw``."""
    result = copy.deepcopy(DEFAULTS)
    if not isinstance(raw, dict):
        return result
    for section, validators in VALIDATORS.items():
        values = raw.get(section)
        if not isinstance(values, dict):
            continue
        for key, validator in validators.items():
            if key in values:
                try:
                    result[section][key] = validator(values[key])
                except SettingsError:
                    logging.warning('Geçersiz kayıtlı ayar yok sayıldı: %s.%s', section, key)
    return result


def atomic_write_json(path: Path, value: Any, mode: int = 0o600) -> None:
    """Write JSON to ``path`` via a private temporary file and an atomic rename."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f'.{path.name}.{os.getpid()}.{threading.get_ident()}.tmp')
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, 'O_BINARY', 0), mode)
    try:
        with os.fdopen(descriptor, 'w', encoding='utf-8') as output:
            json.dump(value, output, ensure_ascii=False)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, path)
    except BaseException:
        try:
            temporary.unlink()
        except OSError:
            pass
        raise


class SettingsStore:
    """Thread-safe access to the persisted settings."""

    def __init__(self, path: Path):
        self.path = path
        self._lock = threading.RLock()
        self._listeners: list[Callable[[dict], None]] = []
        raw = None
        try:
            raw = json.loads(path.read_text(encoding='utf-8'))
        except FileNotFoundError:
            pass
        except (OSError, ValueError):
            logging.warning('settings.json okunamadı; varsayılan ayarlar kullanılıyor.')
        self._values = sanitize(raw)

    def get(self) -> dict[str, dict[str, Any]]:
        with self._lock:
            return copy.deepcopy(self._values)

    def section(self, name: str) -> dict[str, Any]:
        with self._lock:
            return copy.deepcopy(self._values[name])

    def update(self, patch: Any) -> dict[str, dict[str, Any]]:
        """Deep-merge a validated partial update, persist it and return the full settings."""
        clean = validate_patch(patch)
        ensure_folder(clean.get('download', {}).get('folder', ''))
        with self._lock:
            merged = copy.deepcopy(self._values)
            for section, values in clean.items():
                merged[section].update(values)
            atomic_write_json(self.path, merged)
            self._values = merged
            listeners = list(self._listeners)
            snapshot = copy.deepcopy(merged)
        for listener in listeners:
            try:
                listener(snapshot)
            except Exception:
                logging.exception('Ayar dinleyicisi başarısız oldu.')
        return copy.deepcopy(snapshot)

    def subscribe(self, listener: Callable[[dict], None]) -> None:
        with self._lock:
            self._listeners.append(listener)
