"""Persistent download statistics (``<data>/stats.json``).

Completed downloads are added per local calendar day::

    {"version": 1, "days": {"2026-11-26": {"bytes": 123, "count": 2, "seconds": 9.5, "timed_bytes": 100}}}

``timed_bytes`` counts only downloads whose active time is known, so the average speed
is not inflated by seeded records from before v3.1 (no timing).

so totals survive clearing the download list. The first start seeds the file from the
already completed records (see :meth:`StatsStore.seed`).
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
import json
import logging
from pathlib import Path
import threading
from typing import Any, Callable, Iterable

from ..settings import atomic_write_json

VERSION = 1


def _local_day(value: datetime | None) -> str:
    moment = value or datetime.now().astimezone()
    if moment.tzinfo is not None:
        moment = moment.astimezone()
    return moment.date().isoformat()


class StatsStore:
    def __init__(self, path: Path, clock: Callable[[], datetime] = lambda: datetime.now().astimezone()):
        self.path = path
        self.clock = clock
        self._lock = threading.Lock()
        self._days: dict[str, dict[str, float]] = {}
        self.existed = False
        try:
            raw = json.loads(path.read_text(encoding='utf-8'))
            self.existed = True
            for key, value in (raw.get('days') or {}).items():
                date.fromisoformat(key)
                self._days[key] = {'bytes': int(value.get('bytes') or 0), 'count': int(value.get('count') or 0),
                                   'seconds': float(value.get('seconds') or 0.0),
                                   'timed_bytes': int(value.get('timed_bytes') or 0)}
        except FileNotFoundError:
            pass
        except (OSError, ValueError, TypeError, AttributeError):
            logging.warning('stats.json okunamadı; istatistikler sıfırdan başlıyor.')

    def _save(self) -> None:
        try:
            atomic_write_json(self.path, {'version': VERSION, 'days': self._days})
        except OSError:
            logging.warning('İstatistikler kaydedilemedi.')

    def record(self, size: int, seconds: float = 0.0, when: datetime | None = None) -> None:
        """Add one completed download of ``size`` bytes that was active for ``seconds``."""
        key = _local_day(when or self.clock())
        with self._lock:
            self._add(key, size, seconds)
            self._save()

    def _add(self, key: str, size: Any, seconds: Any) -> None:
        day = self._days.setdefault(key, {'bytes': 0, 'count': 0, 'seconds': 0.0, 'timed_bytes': 0})
        size, seconds = max(0, int(size or 0)), max(0.0, float(seconds or 0.0))
        day['bytes'] += size
        day['count'] += 1
        if seconds > 0:
            day['seconds'] += seconds
            day['timed_bytes'] += size

    def seed(self, records: Iterable[dict[str, Any]]) -> None:
        """Initialise a new stats file from completed records (only when no file existed)."""
        if self.existed:
            return
        with self._lock:
            for record in records:
                if record.get('status') != 'completed':
                    continue
                try:
                    finished = datetime.fromisoformat(record.get('finished_at') or record.get('updated_at'))
                except (TypeError, ValueError):
                    continue
                self._add(_local_day(finished), record.get('total_bytes') or record.get('downloaded_bytes'),
                          record.get('active_seconds'))
            self._save()
            self.existed = True

    def summary(self) -> dict[str, Any]:
        """``GET /api/stats``: today / last 7 days / all time, plus a 7-day series."""
        now = self.clock()
        today = (now.astimezone() if now.tzinfo else now).date()
        week = [(today - timedelta(days=offset)).isoformat() for offset in range(6, -1, -1)]
        with self._lock:
            days = {key: dict(value) for key, value in self._days.items()}
        total_bytes = sum(int(value['bytes']) for value in days.values())
        total_seconds = sum(float(value['seconds']) for value in days.values())
        timed_bytes = sum(int(value.get('timed_bytes') or 0) for value in days.values())
        empty = {'bytes': 0, 'count': 0, 'seconds': 0.0}
        return {
            'today_bytes': int(days.get(today.isoformat(), empty)['bytes']),
            'week_bytes': sum(int(days.get(key, empty)['bytes']) for key in week),
            'total_bytes': total_bytes,
            'completed_count': sum(int(value['count']) for value in days.values()),
            'average_speed_bps': int(timed_bytes / total_seconds) if total_seconds > 0 else 0,
            'days': [{'date': key, 'bytes': int(days.get(key, empty)['bytes']),
                      'count': int(days.get(key, empty)['count'])} for key in week],
        }
