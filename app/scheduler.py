"""Queue scheduler and the "when all downloads are done" action (IDM scheduler).

``settings.scheduler``::

    {"enabled": false, "start_time": "02:00", "stop_time": "07:30",
     "days": [0, 1, 2, 3, 4, 5, 6], "after_done": "none|notify|sleep|shutdown"}

* While ``enabled``, the queue (``in_queue`` downloads) is started at ``start_time`` and
  stopped at ``stop_time`` on the selected weekdays (0 = Monday), local time. A time that
  passed while the computer slept is applied on wake-up (events between the previous and
  the current check fire in order).
* ``after_done``: when downloads were running and at least one completed, and now none is
  queued / running, ``notify`` shows a desktop notification at once; ``sleep`` /
  ``shutdown`` start a :data:`COUNTDOWN` second countdown (``pending_action``) that
  ``POST /api/scheduler/cancel-action`` — or a new download starting — cancels. When the
  scheduler itself is disabled (a one-off "shut down when done"), ``after_done`` is reset
  to ``none`` once the power action has been executed, so it never surprises later.

Everything is injectable (clock, executor, notifier) and :meth:`Scheduler.tick` does one
step, so tests drive time by hand and never run a real power action.
"""
from __future__ import annotations

from datetime import datetime, timedelta
import logging
import threading
from typing import Any, Callable

from . import desktop
from .settings import SettingsStore

COUNTDOWN = 60.0
MAX_CATCH_UP = timedelta(days=2)
ACTION_LABELS = {'sleep': 'uyku moduna geçecek', 'shutdown': 'kapanacak'}


def local_now() -> datetime:
    return datetime.now().astimezone()


def parse_clock(value: str) -> tuple[int, int] | None:
    if not value:
        return None
    hours, minutes = value.split(':')
    return int(hours), int(minutes)


def occurrences(clock: str, days: list[int], after: datetime, until: datetime) -> list[datetime]:
    """Scheduled moments ``after < t <= until`` for ``HH:MM`` on ``days``."""
    parsed = parse_clock(clock)
    if parsed is None or not days or until <= after:
        return []
    result = []
    day = after.date()
    while day <= until.date():
        moment = datetime(day.year, day.month, day.day, parsed[0], parsed[1], tzinfo=after.tzinfo)
        if moment.weekday() in days and after < moment <= until:
            result.append(moment)
        day += timedelta(days=1)
    return result


def next_occurrence(clock: str, days: list[int], now: datetime) -> datetime | None:
    """First scheduled moment strictly after ``now`` (within the next 8 days)."""
    found = occurrences(clock, days, now, now + timedelta(days=8))
    return found[0] if found else None


class Scheduler:
    def __init__(self, manager: Any, settings: SettingsStore, *, clock: Callable[[], datetime] = local_now,
                 executor: Callable[[str], None] | None = None,
                 notifier: Callable[[str, str], object] | None = None,
                 countdown: float = COUNTDOWN, interval: float = 1.0):
        self.manager = manager
        self.settings = settings
        self.clock = clock
        self.executor = executor or (lambda action: desktop.power_executor(action))
        self.notifier = notifier or desktop.notify
        self.countdown = countdown
        self.interval = interval
        self._lock = threading.RLock()
        self._last_check: datetime | None = None
        self._busy = False
        self._completed_at_busy = 0
        self._pending: dict[str, Any] | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    # ------------------------------------------------------------------ thread
    def start(self) -> None:
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name='mt-scheduler', daemon=True)
        self._thread.start()

    def shutdown(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=3)
            self._thread = None

    def _loop(self) -> None:
        while not self._stop.wait(self.interval):
            try:
                self.tick()
            except Exception:  # noqa: BLE001
                logging.exception('Zamanlayıcı hatası')

    # ------------------------------------------------------------------ one step
    def tick(self) -> None:
        now = self.clock()
        config = self.settings.section('scheduler')
        with self._lock:
            previous = self._last_check
            self._last_check = now
        if previous is not None and config['enabled']:
            self._fire_scheduled(config, max(previous, now - MAX_CATCH_UP), now)
        self._watch_activity(config, now)

    def _fire_scheduled(self, config: dict, after: datetime, now: datetime) -> None:
        events = [(moment, 'start') for moment in occurrences(config['start_time'], config['days'], after, now)]
        events += [(moment, 'stop') for moment in occurrences(config['stop_time'], config['days'], after, now)]
        for _, kind in sorted(events):
            if kind == 'start':
                started = self.manager.start_queue()
                logging.info('Zamanlayıcı kuyruğu başlattı (%s indirme).', started.get('started'))
            else:
                stopped = self.manager.stop_queue()
                logging.info('Zamanlayıcı kuyruğu durdurdu (%s indirme).', stopped.get('stopped'))

    def _watch_activity(self, config: dict, now: datetime) -> None:
        busy = self.manager.has_active()
        completed = self.manager.completed_count()
        execute = None
        with self._lock:
            if busy:
                if not self._busy:
                    self._busy, self._completed_at_busy = True, completed
                if self._pending:
                    logging.info('Yeni indirme başladı; bekleyen güç eylemi iptal edildi.')
                    self._pending = None
            elif self._busy:
                self._busy = False
                if completed > self._completed_at_busy:
                    self._after_done(config['after_done'], now)
            if self._pending and now >= self._pending['deadline']:
                execute, self._pending = self._pending['action'], None
        if execute:
            self._execute(execute, config)

    def _after_done(self, action: str, now: datetime) -> None:
        if action == 'notify':
            self._notify('İndirmeler tamamlandı', 'Tüm indirmeler bitti.')
        elif action in {'sleep', 'shutdown'}:
            self._pending = {'action': action, 'deadline': now + timedelta(seconds=self.countdown)}
            self._notify('İndirmeler tamamlandı',
                         f'Bilgisayar {int(self.countdown)} saniye içinde {ACTION_LABELS[action]}. '
                         'İptal etmek için MultiTool penceresini kullan.')

    def _execute(self, action: str, config: dict) -> None:
        logging.warning('İndirmeler bitti; güç eylemi uygulanıyor: %s', action)
        if not config['enabled']:
            try:
                self.settings.update({'scheduler': {'after_done': 'none'}})
            except Exception:  # noqa: BLE001
                logging.exception('after_done sıfırlanamadı.')
        try:
            self.executor(action)
        except Exception:  # noqa: BLE001
            logging.exception('Güç eylemi uygulanamadı: %s', action)

    def _notify(self, title: str, body: str) -> None:
        try:
            self.notifier(title, body)
        except Exception:  # noqa: BLE001
            logging.debug('Bildirim gösterilemedi', exc_info=True)

    # ------------------------------------------------------------------ API
    def cancel_action(self) -> dict[str, Any]:
        with self._lock:
            cancelled = self._pending is not None
            self._pending = None
        return {'cancelled': cancelled}

    def status(self) -> dict[str, Any]:
        now = self.clock()
        config = self.settings.section('scheduler')
        next_start = next_stop = None
        if config['enabled']:
            next_start = next_occurrence(config['start_time'], config['days'], now)
            next_stop = next_occurrence(config['stop_time'], config['days'], now)
        with self._lock:
            pending = dict(self._pending) if self._pending else None
        return {
            'queue_running': self.manager.queue_running(),
            'next_start': next_start.isoformat() if next_start else None,
            'next_stop': next_stop.isoformat() if next_stop else None,
            'pending_action': ({'action': pending['action'], 'deadline': pending['deadline'].isoformat()}
                               if pending else None),
        }
