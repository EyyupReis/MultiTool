"""How fast YouTube pages may be read without being asked "are you a bot?".

yt-dlp's documentation puts YouTube's limit at about 300 videos an hour for a guest and about
2000 for a signed-in session, and recommends 5–10 seconds between downloads
(https://github.com/yt-dlp/yt-dlp/wiki/Extractors). MultiTool stays below that:

* a few videos at once are never slowed down (``BURST``);
* after that the pause between videos grows with what was read in the last hour and the
  hour's budget is never exceeded;
* when the check appears anyway, the number read in the hour before it becomes the new
  limit (a bit less, in fact). Every clean hour the limit recovers a little.

Nothing here tries to get past the check; it only keeps from provoking it.
"""
from __future__ import annotations

from collections import deque
import json
import logging
import os
from pathlib import Path
import random
import threading
import time
from typing import Any, Callable

HOUR = 3600.0
KNOWN = {'guest': 300, 'session': 2000}      # documented limits per hour
START = {'guest': 240, 'session': 720}       # what MultiTool allows itself (an account is worth more care)
SMALLEST = 12
BURST = 8
MIN_GAP, MAX_GAP = 5.0, 10.0
SAFETY = 0.7                                 # of what was read before a check
RECOVERY = 1.15                              # per clean hour


class Pace:
    """Thread-safe. ``mode`` is ``guest`` or ``session`` (a browser's own YouTube session)."""

    def __init__(self, path: Path | None = None, clock: Callable[[], float] = time.time):
        self.path = path
        self.clock = clock
        self.lock = threading.Lock()
        self.mode = 'guest'
        self.reads: deque[float] = deque()
        self.limits: dict[str, float] = dict(START)
        self.learned: dict[str, dict[str, Any]] = {}      # mode → {'count', 'at'} of the last check
        self.checked_at = 0.0
        self.grown_at = clock()
        self.spread = 1.0         # of the current pause, see wait()
        self._load()

    # ------------------------------------------------------------------ state
    def _load(self) -> None:
        if self.path is None:
            return
        try:
            data = json.loads(self.path.read_text(encoding='utf-8'))
            now = self.clock()
            for mode in START:
                value = data['limits'].get(mode)
                if isinstance(value, (int, float)):
                    self.limits[mode] = min(max(float(value), SMALLEST), START[mode])
            self.learned = {mode: dict(value) for mode, value in data.get('learned', {}).items() if mode in START}
            self.reads = deque(float(at) for at in data.get('reads', []) if now - HOUR < float(at) <= now)
            # Hours without MultiTool count as clean ones.
            self.grown_at = min(now, float(data.get('grown_at', now)))
        except FileNotFoundError:
            pass
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            logging.warning('YouTube temposu okunamadı; varsayılanlar kullanılıyor.')

    def _save(self) -> None:
        if self.path is None:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temp = self.path.with_suffix('.tmp')
            temp.write_text(json.dumps({'limits': self.limits, 'learned': self.learned, 'grown_at': self.grown_at,
                                        'reads': [round(at, 1) for at in self.reads]}), encoding='utf-8')
            os.replace(temp, self.path)
        except OSError:
            logging.debug('YouTube temposu yazılamadı', exc_info=True)

    def _tidy(self, now: float) -> None:
        while self.reads and self.reads[0] <= now - HOUR:
            self.reads.popleft()
        hours = int((now - self.grown_at) // HOUR)
        if hours > 0:
            self.grown_at += hours * HOUR
            for mode, limit in self.limits.items():
                self.limits[mode] = min(START[mode], limit * RECOVERY ** min(hours, 200))

    # ------------------------------------------------------------------ events
    def set_mode(self, session: bool) -> None:
        with self.lock:
            self.mode = 'session' if session else 'guest'

    def note_read(self) -> None:
        """A video page was asked for."""
        with self.lock:
            now = self.clock()
            self._tidy(now)
            self.reads.append(now)
            self.spread = random.uniform(0.85, 1.25)
            self._save()

    def note_check(self) -> None:
        """YouTube asked: from now on fewer an hour (once per round of answers)."""
        with self.lock:
            now = self.clock()
            self._tidy(now)
            if now - self.checked_at < 60:
                return
            self.checked_at = self.grown_at = now
            count = len(self.reads)
            # An address that asks right away (a busy VPN exit) says nothing about numbers.
            if count >= SMALLEST:
                self.learned[self.mode] = {'count': count, 'at': now}
                self.limits[self.mode] = max(SMALLEST, min(self.limits[self.mode], count * SAFETY))
            self._save()

    # ------------------------------------------------------------------ answers
    def _gap(self, position: int, limit: float) -> float:
        """Pause before the ``position``-th video of an hour."""
        if position < BURST:
            return 0.0
        return min(MAX_GAP, MIN_GAP + (MAX_GAP - MIN_GAP) * position / max(1.0, limit))

    def wait(self) -> float:
        """Seconds until the next page may be asked for (0 = now)."""
        with self.lock:
            now = self.clock()
            self._tidy(now)
            limit = self.limits[self.mode]
            count = len(self.reads)
            if count >= int(limit):
                return max(0.0, self.reads[count - int(limit)] + HOUR - now)
            if not self.reads:
                return 0.0
            # Slightly uneven, so several computers behind one address do not fall into step.
            return max(0.0, self.reads[-1] + self._gap(count, limit) * self.spread - now)

    def relaxed(self) -> bool:
        """Only a handful of pages was read in the last hour."""
        with self.lock:
            self._tidy(self.clock())
            return len(self.reads) < BURST

    def seconds_for(self, videos: int) -> float:
        """About how long ``videos`` pages take at this pace (the pauses alone)."""
        with self.lock:
            now = self.clock()
            self._tidy(now)
            limit = max(1, int(self.limits[self.mode]))
            count = len(self.reads)
        total, left = 0.0, max(0, int(videos))
        while left:
            room = max(0, limit - count)
            step = min(left, room)
            total += sum(self._gap(count + i, limit) for i in range(step))
            left -= step
            count += step
            if left:
                hours_spent = total / HOUR
                total = (int(hours_spent) + 1) * HOUR
                count = 0
        return total

    def status(self) -> dict[str, Any]:
        wait = self.wait()
        with self.lock:
            learned = self.learned.get(self.mode) or {}
            return {'per_hour': int(self.limits[self.mode]), 'used': len(self.reads), 'next_seconds': int(wait),
                    'learned_limit': learned.get('count'), 'known_limit': KNOWN[self.mode],
                    'session': self.mode == 'session'}
