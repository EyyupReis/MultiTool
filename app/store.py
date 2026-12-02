"""Transcription job store and single-worker queue (formerly ``main.Store``).

Each job lives in ``<data>/jobs/<id>/job.json`` (atomic, 0600) next to its source media,
prepared audio and exports. Jobs that were running when the app closed come back as
``failed`` so they can be retried from the cached source.
"""
from __future__ import annotations

import copy
from datetime import datetime, timezone
import json
import logging
from pathlib import Path
import queue
import threading
from typing import Any
import uuid

from .downloads.files import copy_file
from .paths import downloads_directory
from .settings import atomic_write_json

ACTIVE = frozenset({'queued', 'downloading', 'waiting_network', 'preparing', 'loading_model', 'transcribing'})
PRIVATE_FIELDS = frozenset({'source_path', 'resume_source_path', 'url', 'media_path', 'headers'})
PRIVATE_OPTIONS = frozenset({'source_page', 'browser_profile'})


class JobNotFound(LookupError):
    pass


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def public_job(job: dict[str, Any]) -> dict[str, Any]:
    """Job without internal paths, source URL or browser-supplied headers."""
    result = {k: v for k, v in job.items() if k not in PRIVATE_FIELDS}
    result['options'] = {k: v for k, v in job.get('options', {}).items() if k not in PRIVATE_OPTIONS}
    return result


class Store:
    def __init__(self, path: Path):
        self.path = path
        self.path.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.lock = threading.RLock()
        self.jobs: dict[str, dict[str, Any]] = {}
        self.events: dict[str, threading.Event] = {}
        self.queue: queue.Queue[str] = queue.Queue()
        self.inspect_queue: queue.Queue[str] = queue.Queue()
        self.stopping = threading.Event()
        self.threads: list[threading.Thread] = []
        for file in path.glob('*/job.json'):
            try:
                job = json.loads(file.read_text(encoding='utf-8'))
                uuid.UUID(job['id'])
                if job['status'] in ACTIVE:
                    job.update(status='failed', message='Önceki oturumda işlem kesildi.',
                               error='Uygulama işlem sırasında kapandı. Yeniden dene ile önbellekteki '
                                     'dosyalardan devam edebilirsin.')
                self.jobs[job['id']] = job
                self.save(job)
            except (ValueError, OSError, KeyError, TypeError):
                logging.exception('Kayıt okunamadı: %s', file)

    # ------------------------------------------------------------------ records
    def directory(self, id: str) -> Path:
        return self.path / id

    def save(self, job: dict[str, Any]) -> None:
        directory = self.directory(job['id'])
        directory.mkdir(exist_ok=True, mode=0o700)
        atomic_write_json(directory / 'job.json', job)

    def get(self, id: str) -> dict[str, Any]:
        with self.lock:
            if id not in self.jobs:
                raise JobNotFound(id)
            return copy.deepcopy(self.jobs[id])

    def update(self, id: str, **fields: Any) -> None:
        with self.lock:
            if id not in self.jobs:
                return
            self.jobs[id].update(fields, updated_at=now())
            self.save(self.jobs[id])

    def create(self, title: str, source_type: str, options: dict[str, Any], **fields: Any) -> dict[str, Any]:
        id = str(uuid.uuid4())
        created = now()
        job = dict(id=id, title=title, source_type=source_type, options=options,
                   status='queued', progress=0, message='Sıraya alındı.', error=None,
                   created_at=created, updated_at=created, duration=0,
                   language=options['language'], segments=[], text='', **fields)
        with self.lock:
            self.jobs[id] = job
            self.events[id] = threading.Event()
            self.save(job)
        return copy.deepcopy(job)

    def discard(self, id: str) -> None:
        """Forget a job that failed during creation and remove its folder."""
        import shutil
        with self.lock:
            self.jobs.pop(id, None)
            self.events.pop(id, None)
            shutil.rmtree(self.directory(id), ignore_errors=True)

    # ------------------------------------------------------------------ workers
    def start(self) -> None:
        self.threads = [threading.Thread(target=self.work, daemon=True, name='mt-transcribe'),
                        threading.Thread(target=self.work, args=(True,), daemon=True, name='mt-inspect')]
        for thread in self.threads:
            thread.start()

    def shutdown(self, timeout: float = 6.0) -> None:
        self.stopping.set()
        for event in list(self.events.values()):
            event.set()
        for thread in self.threads:
            thread.join(timeout=timeout)

    def work(self, inspection: bool = False) -> None:
        from .engine import JobCancelled, run_job
        work_queue = self.inspect_queue if inspection else self.queue
        while not self.stopping.is_set():
            try:
                id = work_queue.get(timeout=.3)
            except queue.Empty:
                continue
            try:
                job = self.get(id)
                if job['status'] != 'queued':
                    continue
                event = self.events[id]
                if event.is_set():
                    continue
                result = run_job(job, self.directory(id), lambda **kw: self.update(id, **kw), event.is_set)
                if event.is_set():
                    raise JobCancelled()
                action = job['options'].get('action')
                if action in {'download', 'both'} and result.get('source_filename'):
                    self._publish_source(id, result)
                message = ('Kaynak seçenekleri hazır.' if action == 'inspect' else
                           'Dosya İndirilenler klasörüne kaydedildi.' if action == 'download' else
                           'Transkript hazır.' if result.get('segments') else
                           'Bu kayıtta konuşma algılanamadı. Dil seçimini ve ses izini kontrol et.')
                self.update(id, **result, status='completed', progress=100, message=message)
            except JobCancelled:
                self.update(id, status='cancelled', message='İşlem iptal edildi.')
            except JobNotFound:
                pass
            except Exception as exc:  # noqa: BLE001 - recorded on the job
                logging.exception('Transkripsiyon hatası')
                self.update(id, status='failed', error=str(exc)[:1800], message='İşlem tamamlanamadı.')
            finally:
                work_queue.task_done()

    def _publish_source(self, id: str, result: dict[str, Any]) -> None:
        """Copy the downloaded source into the user's Downloads folder (never overwrite)."""
        directory = self.directory(id).resolve()
        source = directory / result['source_filename']
        if not source.is_file() or source.resolve().parent != directory:
            return
        destination = copy_file(source, downloads_directory(), self.get(id)['title'] + source.suffix)
        result['saved_to_downloads'] = True
        result['saved_filename'] = destination.name
