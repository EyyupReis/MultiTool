"""One-click downloads of a whole channel section / playlist (browser extension button).

``POST /api/collections`` returns at once; the work runs in a thread: the folder chooser
opens while the list is being read, and nothing is queued before both are known.
``GET /api/collections/{id}`` reports the state. Reading thousands of videos can take a
minute, which is longer than an extension service worker may wait for one response.
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Any, Literal
import uuid

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from .. import desktop
from ..downloads import DownloadManager, ytinfo
from ..settings import SettingsStore
from .downloads import CollectionItem, CollectionRequest, build_collection
from .jobs import validate_http_url

router = APIRouter()
KEEP = 50                    # finished jobs remembered
BUSY = frozenset({'folder', 'listing', 'queueing'})
OUTPUT_LABELS = {'video': 'video', 'audio': 'ses', 'transcript': 'transkript'}


class StartCollection(BaseModel):
    model_config = ConfigDict(extra='ignore')
    url: str = Field(max_length=8192)
    tab: Literal['all', 'videos', 'shorts', 'streams', 'playlists'] = 'all'
    output: Literal['video', 'audio', 'transcript'] = 'video'
    video_height: int | None = Field(default=None, ge=0, le=8640)      # None = settings
    target_dir: str = Field(default='', max_length=4096)


def list_url(url: str) -> str | None:
    """The playlist / channel address behind a page (also ``watch?…&list=…``), else ``None``."""
    if ytinfo.list_kind(url):
        return url
    return ytinfo.playlist_of(url)


class CollectionJobs:
    def __init__(self, manager: DownloadManager, settings: SettingsStore):
        self.manager = manager
        self.settings = settings
        self.lock = threading.Lock()
        self.jobs: dict[str, dict[str, Any]] = {}

    def start(self, body: StartCollection, url: str) -> dict[str, Any]:
        key = (url, body.tab, body.output)
        with self.lock:
            for job in self.jobs.values():
                if job['key'] == key and job['status'] in BUSY:
                    return self._public(job)            # a second click on the same button
            finished = [id for id, job in self.jobs.items() if job['status'] not in BUSY]
            for id in finished[:max(0, len(finished) - KEEP)]:
                del self.jobs[id]
            job = {'id': str(uuid.uuid4()), 'key': key, 'status': 'listing', 'title': '', 'count': None,
                   'created': 0, 'duplicates': 0, 'folder': '', 'failed': [], 'started': time.time(),
                   'message': 'Liste okunuyor…'}
            self.jobs[job['id']] = job
            public = self._public(job)
        threading.Thread(target=self._run, args=(job, body, url), name=f"mt-list-{job['id'][:8]}", daemon=True).start()
        return public

    def get(self, id: str) -> dict[str, Any]:
        with self.lock:
            return self._public(self.jobs[id])

    @staticmethod
    def _public(job: dict[str, Any]) -> dict[str, Any]:
        return {name: value for name, value in job.items() if name not in {'key', 'started'}}

    def _set(self, job: dict[str, Any], **fields: Any) -> None:
        with self.lock:
            job.update(fields)

    # ------------------------------------------------------------------ work
    def _run(self, job: dict[str, Any], body: StartCollection, url: str) -> None:
        try:
            self._work(job, body, url)
        except ValueError as exc:
            self._set(job, status='failed', message=str(exc))
        except Exception as exc:  # noqa: BLE001 - reported to the user
            from ..transfer import is_network_error
            logging.exception('Liste indirilemedi')
            if is_network_error(exc):
                message = 'Kaynağa ulaşılamadı. İnternet / VPN bağlantısını kontrol et.'
            elif ytinfo.is_rate_limited(exc):
                message = 'YouTube çok sık istek diyor; birkaç dakika sonra yeniden dene.'
            else:
                message = f'Liste okunamadı ({type(exc).__name__}). Liste özel olabilir.'
            self._set(job, status='failed', message=message)

    def _work(self, job: dict[str, Any], body: StartCollection, url: str) -> None:
        found: dict[str, Any] = {}

        def read() -> None:
            try:
                found['data'] = ytinfo.list_entries(url, tab=body.tab, limit=ytinfo.MAX_LIST)
                self._set(job, title=found['data']['title'], count=found['data']['count'])
            except Exception as exc:  # noqa: BLE001 - raised below in the job thread
                found['error'] = exc
        reader = threading.Thread(target=read, name=f"mt-read-{job['id'][:8]}", daemon=True)
        reader.start()

        folder = body.target_dir.strip() or self._ask_folder(job)
        if folder is None:
            self._set(job, status='cancelled', message='Klasör seçilmedi; hiçbir şey indirilmedi.')
            return
        self._set(job, status='listing', message='Liste okunuyor…')
        reader.join()
        if 'error' in found:
            raise found['error']
        data = found['data']
        if not data['entries']:
            raise ValueError('Bu bölümde indirilecek video yok.')
        self._set(job, status='queueing', title=data['title'], count=data['count'], message='Kuyruğa alınıyor…')
        if data['kind'] == 'playlists':
            for number, playlist in enumerate(data['entries'], 1):
                self._set(job, message=f'Liste {number}/{data["count"]} okunuyor…')
                try:
                    part = ytinfo.list_entries(playlist['url'], limit=ytinfo.MAX_LIST)
                    self._queue(job, body, part, folder)
                except Exception:  # noqa: BLE001 - the other playlists still count
                    logging.warning('Oynatma listesi okunamadı: %s', playlist['title'], exc_info=True)
                    self._set(job, failed=[*job['failed'], playlist['title']])
            if len(job['failed']) == data['count']:
                raise ValueError('Oynatma listeleri okunamadı.')
        else:
            self._queue(job, body, data, folder)
        message = f"{job['created']} {OUTPUT_LABELS[body.output]} indirmesi başladı."
        if job['duplicates']:
            message += f" {job['duplicates']} tanesi zaten listedeydi."
        if job['failed']:
            message += f" Okunamayan liste: {', '.join(job['failed'][:5])}."
        self._set(job, status='done', message=message)
        if self.settings.section('download').get('notify_on_complete'):
            desktop.notify(data['title'] or 'MultiTool', message)

    def _ask_folder(self, job: dict[str, Any]) -> str | None:
        """Chosen folder, '' = default folder (asking is switched off), None = cancelled."""
        settings = self.settings.section('download')
        if not settings.get('ask_folder', True):
            return ''
        self._set(job, status='folder', message='Açılan pencereden kaydedilecek klasörü seç…')
        result = desktop.pick_folder(settings.get('last_folder') or str(self.manager.download_folder()),
                                     'Liste nereye kaydedilsin?')
        if result.get('busy'):
            raise ValueError('Klasör seçme penceresi zaten açık; önce onu kapat.')
        if not result.get('available'):
            raise ValueError('Bu sistemde klasör seçme penceresi yok. Listeyi MultiTool penceresinden indir.')
        if result.get('path'):
            self.settings.update({'download': {'last_folder': result['path']}})
        return result.get('path') or None

    def _queue(self, job: dict[str, Any], body: StartCollection, data: dict[str, Any], folder: str) -> None:
        settings = self.settings.section('download')
        # Streams that have not started (or are on air) cannot be downloaded as a file yet.
        entries = [(index, entry) for index, entry in enumerate(data['entries'], 1) if not entry.get('live')]
        if not entries:
            return
        height = settings['video_height'] if body.video_height is None else body.video_height
        request = CollectionRequest(
            items=[CollectionItem(url=entry['url'], title=entry['title'], index=index) for index, entry in entries],
            title=data['title'], target_dir=folder, video=body.output == 'video', audio=body.output == 'audio',
            transcript=body.output == 'transcript', video_height=height, video_format=settings['video_format'])
        result = build_collection(self.manager, request,
                                  [(entry['url'], entry['title'], index) for index, entry in entries])
        self._set(job, created=job['created'] + result['created'], duplicates=job['duplicates'] + result['duplicates'],
                  folder=job['folder'] or result['folder'])


def jobs(request: Request) -> CollectionJobs:
    return request.app.state.collections


@router.post('/api/collections', status_code=202)
async def start_collection(body: StartCollection, request: Request):
    url = list_url(validate_http_url(body.url))
    if not url:
        raise HTTPException(422, 'Bu sayfa bir kanal ya da oynatma listesi değil.')
    return jobs(request).start(body, url)


@router.get('/api/collections/{id}')
async def collection_status(id: str, request: Request):
    try:
        return jobs(request).get(id)
    except KeyError:
        raise HTTPException(404, 'Liste işi bulunamadı.') from None
