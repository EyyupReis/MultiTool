"""Which videos are already on this computer (``<data>/archive.json``).

Survives clearing the download list, so reading a channel again only fetches what is new.
A video counts as downloaded only while its file still exists.
"""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path
import threading
from typing import Any, Iterable

from ..settings import atomic_write_json
from . import ytinfo


def archive_key(url: str, media: dict[str, Any] | None) -> str:
    """The same video in another quality, or only its sound, is something else."""
    media = media or {}
    kind = media.get('kind') or 'video'
    height = int(media.get('video_height') or 0) if kind == 'video' else 0
    return f'{ytinfo.cache_key(url)}|{kind}|{height}'


class Archive:
    def __init__(self, path: Path):
        self.path = path
        self._lock = threading.Lock()
        self._files: dict[str, str] = {}
        try:
            raw = json.loads(path.read_text(encoding='utf-8'))
            self._files = {str(k): str(v) for k, v in (raw.get('files') or {}).items()}
        except FileNotFoundError:
            pass
        except (OSError, ValueError, AttributeError):
            logging.warning('archive.json okunamadı; arşiv yeniden oluşturuluyor.')

    def seed(self, records: Iterable[dict[str, Any]]) -> None:
        changed = False
        with self._lock:
            for record in records:
                if record.get('status') == 'completed' and record.get('kind') == 'media' and record.get('saved_path'):
                    key = archive_key(record.get('url') or '', record.get('media_request') or record.get('media'))
                    if key not in self._files:
                        self._files[key] = record['saved_path']
                        changed = True
        if changed:
            self._save()

    def add(self, url: str, media: dict[str, Any] | None, saved: str) -> None:
        with self._lock:
            self._files[archive_key(url, media)] = saved
        self._save()

    def has(self, url: str, media: dict[str, Any] | None) -> bool:
        with self._lock:
            path = self._files.get(archive_key(url, media))
        return bool(path) and os.path.isfile(path)

    def _save(self) -> None:
        try:
            with self._lock:
                snapshot = dict(self._files)
                atomic_write_json(self.path, {'version': 1, 'files': snapshot})
        except OSError:
            logging.warning('Arşiv kaydedilemedi.')
