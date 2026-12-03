"""One-click downloads of a whole channel section / playlist (browser extension button).

``POST /api/collections`` returns at once; the work runs in a thread: the folder chooser
opens while the list is being read, and nothing is queued before both are known.
``GET /api/collections/{id}`` reports the state. Reading thousands of videos can take a
minute, which is longer than an extension service worker may wait for one response.

``POST /api/collections/preview`` only reads the list: how many videos, how long, about how
many gigabytes in each quality, how much is already here and how much disk space is free.
Starting afterwards reuses the list that was just read. While a list downloads, its job
carries ``progress`` (all of its groups together), so nobody has to look into the app.
"""
from __future__ import annotations

import logging
from pathlib import Path
import threading
import time
from typing import Any, Literal
import uuid

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from .. import desktop
from ..downloads import DownloadManager, DownloadNotFound, estimate, ytinfo
from ..settings import SettingsStore
from .downloads import CollectionItem, CollectionRequest, build_collection, free_bytes
from .jobs import validate_http_url

router = APIRouter()
KEEP = 50                    # finished jobs remembered
CONFIRM_TIMEOUT = 30 * 60
BUSY = frozenset({'folder', 'listing', 'queueing', 'confirm'})
OUTPUT_LABELS = {'video': 'video', 'audio': 'ses', 'transcript': 'transkript'}


class StartCollection(BaseModel):
    model_config = ConfigDict(extra='ignore')
    url: str = Field(max_length=8192)
    tab: Literal['all', 'videos', 'shorts', 'playlists'] = 'all'
    output: Literal['video', 'audio', 'transcript'] = 'video'
    video_height: int | None = Field(default=None, ge=0, le=8640)      # None = settings
    target_dir: str = Field(default='', max_length=4096)
    limit: int = Field(default=0, ge=0, le=ytinfo.MAX_LIST)             # 0 = all, else the newest N
    confirm: bool = False           # show count / size / time first; the window starts it


class ConfirmCollection(BaseModel):
    model_config = ConfigDict(extra='ignore')
    target_dir: str = Field(default='', max_length=4096)
    output: Literal['video', 'audio', 'transcript'] = 'video'
    video_height: int = Field(default=0, ge=0, le=8640)
    limit: int = Field(default=0, ge=0, le=ytinfo.MAX_LIST)


class PreviewCollection(BaseModel):
    model_config = ConfigDict(extra='ignore')
    url: str = Field(max_length=8192)
    tab: Literal['all', 'videos', 'shorts', 'playlists'] = 'all'
    limit: int = Field(default=0, ge=0, le=ytinfo.MAX_LIST)


def list_url(url: str) -> str | None:
    """The playlist / channel address behind a page (also ``watch?…&list=…``, mixes too), else ``None``."""
    if ytinfo.list_kind(url):
        return url
    return ytinfo.playlist_of(url) or ytinfo.mix_of(url)


class CollectionJobs:
    def __init__(self, manager: DownloadManager, settings: SettingsStore):
        self.manager = manager
        self.settings = settings
        self.lock = threading.Lock()
        self.jobs: dict[str, dict[str, Any]] = {}

    def start(self, body: StartCollection, url: str) -> dict[str, Any]:
        job = self._launch((url, body.tab, body.output, body.limit), self._work, body, url)
        if job['status'] == 'confirm':          # clicked again: its window was closed or is behind others
            self._open_window(job['id'])
        return job

    @staticmethod
    def _open_window(id: str) -> None:
        threading.Thread(target=desktop.open_group_window, kwargs={'collection': id}, daemon=True,
                         name='mt-list-window').start()

    def preview(self, body: PreviewCollection, url: str) -> dict[str, Any]:
        return self._launch((url, body.tab, 'preview', body.limit), self._preview, body, url)

    def _launch(self, key: tuple, work, body, url: str) -> dict[str, Any]:
        with self.lock:
            for job in self.jobs.values():
                if job['key'] == key and job['status'] in BUSY:
                    return self._public(job)            # a second click on the same button
            finished = [id for id, job in self.jobs.items() if job['status'] not in BUSY]
            for id in finished[:max(0, len(finished) - KEEP)]:
                del self.jobs[id]
            job = {'id': str(uuid.uuid4()), 'key': key, 'status': 'listing', 'title': '', 'count': None,
                   'created': 0, 'duplicates': 0, 'skipped': 0, 'folder': '', 'failed': [], 'groups': [],
                   'started': time.time(), 'message': 'Liste okunuyor…'}
            self.jobs[job['id']] = job
            public = self._public(job)
        threading.Thread(target=self._run, args=(work, job, body, url), name=f"mt-list-{job['id'][:8]}",
                         daemon=True).start()
        return public

    def get(self, id: str) -> dict[str, Any]:
        with self.lock:
            public = self._public(self.jobs[id])
        public['progress'] = self._progress(public['groups'])
        return public

    def _progress(self, groups: list[str]) -> dict[str, Any] | None:
        """All lists of one click together; ``None`` before anything is queued."""
        parts = []
        for id in groups:
            try:
                parts.append(self.manager.group_summary(id))
            except DownloadNotFound:        # removed from the download list
                continue
        if len(parts) <= 1:
            return parts[0] if parts else None
        counts = {key: sum(part['counts'][key] for part in parts) for key in parts[0]['counts']}
        total = sum(part['total'] for part in parts)
        expected = sum(part['total_bytes'] or 0 for part in parts)
        done = sum(part['downloaded_bytes'] for part in parts)
        speed = sum(part['speed_bps'] for part in parts)
        order = ('active', 'paused', 'failed', 'completed', 'cancelled')
        return {**parts[0], 'title': f'{len(parts)} oynatma listesi', 'total': total, 'counts': counts,
                'downloaded_bytes': done, 'total_bytes': expected or None, 'speed_bps': speed,
                'estimated': any(part['estimated'] for part in parts),
                'eta_seconds': int(max(0, expected - done) / speed) if speed else None,
                'percent': round(sum(part['percent'] * part['total'] for part in parts) / total, 1),
                'status': min((part['status'] for part in parts), key=order.index),
                'waiting_for': next((part['waiting_for'] for part in parts if part['waiting_for']), ''),
                'bot_wait_seconds': max(part['bot_wait_seconds'] for part in parts),
                'current': [item for part in parts for item in part['current']][:6],
                'errors': [item for part in parts for item in part['errors']][:20]}

    @staticmethod
    def _public(job: dict[str, Any]) -> dict[str, Any]:
        return {name: value for name, value in job.items() if name not in {'key', 'started', 'answered', 'answer'}}

    def _set(self, job: dict[str, Any], **fields: Any) -> None:
        with self.lock:
            job.update(fields)

    # ------------------------------------------------------------------ work
    def _run(self, work, job: dict[str, Any], body, url: str) -> None:
        try:
            work(job, body, url)
        except ValueError as exc:
            self._set(job, status='failed', message=str(exc))
        except Exception as exc:  # noqa: BLE001 - reported to the user
            from ..transfer import is_network_error
            logging.exception('Liste indirilemedi')
            if is_network_error(exc):
                message = 'Kaynağa ulaşılamadı. İnternet / VPN bağlantısını kontrol et.'
            elif ytinfo.is_bot_check(exc):
                message = ytinfo.BOT_CHECK
            elif ytinfo.is_rate_limited(exc):
                message = 'YouTube çok sık istek diyor; birkaç dakika sonra yeniden dene.'
            else:
                message = f'Liste okunamadı ({type(exc).__name__}). Liste özel olabilir.'
            self._set(job, status='failed', message=message)

    def _read(self, body, url: str) -> dict[str, Any]:
        """The list without what cannot be downloaded (yet)."""
        data = ytinfo.list_entries(url, tab=body.tab, limit=body.limit or ytinfo.MAX_LIST)
        # Streams that have not started (or are on air) cannot be downloaded as a file yet.
        numbered = [{**entry, 'index': index} for index, entry in enumerate(data['entries'], 1) if not entry.get('live')]
        return {**data, 'entries': numbered, 'count': len(numbered)}

    def _preview(self, job: dict[str, Any], body: PreviewCollection, url: str) -> None:
        data = self._read(body, url)
        if not data['entries']:
            raise ValueError('Bu bölümde indirilecek video yok.')
        folder = self.settings.section('download').get('last_folder') or self.manager.download_folder()
        self._set(job, status='ready', title=data['title'], count=data['count'], message='',
                  **self._details(data, folder, self.settings.section('download')['video_height']))

    def _details(self, data: dict[str, Any], folder, height: int) -> dict[str, Any]:
        details: dict[str, Any] = {'kind': data['kind'], 'free_bytes': free_bytes(Path(folder)), 'estimate': None,
                                   'have': 0, 'speed_bps': self.manager.typical_speed(), 'pace_seconds': 0}
        if data['kind'] != 'playlists':
            details['estimate'] = estimate.estimate(data['entries'])
            media = {'kind': 'video', 'video_height': height}
            details['have'] = sum(1 for entry in data['entries'] if self.manager.archive.has(entry['url'], media))
            if self.settings.section('download')['youtube_auto_pace']:
                details['pace_seconds'] = int(self.manager.pace.seconds_for(data['count']))
        return details

    # ------------------------------------------------------------------ confirmation window
    def _confirmed(self, job: dict[str, Any], body: StartCollection, reader, found: dict[str, Any]):
        """Show the list in its window and wait for "İndir": ``(body, folder)``, ``None`` = cancelled."""
        settings = self.settings.section('download')
        folder = settings.get('last_folder') or str(self.manager.download_folder())
        height = settings['video_height'] if body.video_height is None else body.video_height
        job['answered'] = threading.Event()
        reader.join()
        if 'error' in found:
            raise found['error']
        data = found['data']
        if not data['entries']:
            raise ValueError('Bu bölümde indirilecek video yok.')
        self._set(job, status='confirm', title=data['title'], count=data['count'], folder=folder,
                  output=body.output, video_height=height, limit=body.limit,
                  message='Açılan pencerede onaylayınca başlar.', **self._details(data, folder, height))
        if not job['answered'].wait(CONFIRM_TIMEOUT):
            return None
        answer = job.get('answer')
        if answer is None:
            return None
        if answer.target_dir.strip():
            self.settings.update({'download': {'last_folder': answer.target_dir.strip()}})
        if answer.limit and len(data['entries']) > answer.limit:
            found['data'] = {**data, 'entries': data['entries'][:answer.limit], 'count': answer.limit}
        return body.model_copy(update={'output': answer.output, 'video_height': answer.video_height}), \
            answer.target_dir.strip() or folder

    def answer(self, id: str, answer: ConfirmCollection | None) -> dict[str, Any]:
        with self.lock:
            job = self.jobs[id]
            if job['status'] != 'confirm':
                raise ValueError('Bu liste onay beklemiyor.')
            job['answer'] = answer
            job.update(status='queueing' if answer else 'cancelled',
                       message='Kuyruğa alınıyor…' if answer else 'Vazgeçildi; hiçbir şey indirilmedi.')
            job['answered'].set()
            return self._public(job)

    def _work(self, job: dict[str, Any], body: StartCollection, url: str) -> None:
        if self.settings.section('ui').get('show_progress_window', True):
            self._open_window(job['id'])
        found: dict[str, Any] = {}

        def read() -> None:
            try:
                found['data'] = self._read(body, url)
                self._set(job, title=found['data']['title'], count=found['data']['count'])
            except Exception as exc:  # noqa: BLE001 - raised below in the job thread
                found['error'] = exc
        reader = threading.Thread(target=read, name=f"mt-read-{job['id'][:8]}", daemon=True)
        reader.start()

        settings = self.settings.section('ui')
        if body.confirm and settings.get('show_progress_window', True) and not desktop.windows_disabled():
            confirmed = self._confirmed(job, body, reader, found)
            if confirmed is None:
                self._set(job, status='cancelled', message='Vazgeçildi; hiçbir şey indirilmedi.')
                return
            body, folder = confirmed
        else:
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
                    self._queue(job, body, part, folder, own_folder=True)
                except Exception:  # noqa: BLE001 - the other playlists still count
                    logging.warning('Oynatma listesi okunamadı: %s', playlist['title'], exc_info=True)
                    self._set(job, failed=[*job['failed'], playlist['title']])
            if len(job['failed']) == data['count']:
                raise ValueError('Oynatma listeleri okunamadı.')
        else:
            self._queue(job, body, data, folder)
        message = f"{job['created']} {OUTPUT_LABELS[body.output]} indirmesi başladı." if job['created'] \
            else 'Yeni bir şey yok.'
        if job['duplicates']:
            message += f" {job['duplicates']} tanesi zaten listedeydi."
        if job['skipped']:
            message += f" {job['skipped']} tanesi daha önce indirilmiş, atlandı."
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

    def _queue(self, job: dict[str, Any], body: StartCollection, data: dict[str, Any], folder: str,
               own_folder: bool = False) -> None:
        settings = self.settings.section('download')
        entries = [(entry.get('index') or number, entry) for number, entry in enumerate(data['entries'], 1)
                   if not entry.get('live')]
        if not entries:
            return
        height = settings['video_height'] if body.video_height is None else body.video_height
        request = CollectionRequest(
            items=[CollectionItem(url=entry['url'], title=entry['title'], index=index) for index, entry in entries],
            subfolder=settings['list_subfolder'] or own_folder,
            numbered=settings['list_numbered'],
            title=data['title'], target_dir=folder, video=body.output == 'video', audio=body.output == 'audio',
            transcript=body.output == 'transcript', video_height=height, video_format=settings['video_format'])
        result = build_collection(self.manager, request,
                                  [(entry['url'], entry['title'], index, entry.get('duration'), bool(entry.get('short')))
                                   for index, entry in entries])
        groups = [*job['groups'], result['group_id']] if result['group_id'] else job['groups']
        self._set(job, groups=groups, created=job['created'] + result['created'],
                  duplicates=job['duplicates'] + result['duplicates'], skipped=job['skipped'] + result['skipped'],
                  folder=job['folder'] or result['folder'])


def jobs(request: Request) -> CollectionJobs:
    return request.app.state.collections


@router.post('/api/collections', status_code=202)
async def start_collection(body: StartCollection, request: Request):
    url = list_url(validate_http_url(body.url))
    if not url:
        raise HTTPException(422, 'Bu sayfa bir kanal ya da oynatma listesi değil.')
    return jobs(request).start(body, url)


@router.post('/api/collections/preview', status_code=202)
async def preview_collection(body: PreviewCollection, request: Request):
    """How many videos and about how many gigabytes; nothing is downloaded."""
    url = list_url(validate_http_url(body.url))
    if not url:
        raise HTTPException(422, 'Bu sayfa bir kanal ya da oynatma listesi değil.')
    return jobs(request).preview(body, url)


@router.post('/api/collections/{id}/confirm')
async def confirm_collection(id: str, body: ConfirmCollection, request: Request):
    return _answer(request, id, body)


@router.post('/api/collections/{id}/cancel')
async def cancel_collection(id: str, request: Request):
    """Close the confirmation without downloading anything."""
    return _answer(request, id, None)


def _answer(request: Request, id: str, body: ConfirmCollection | None):
    try:
        return jobs(request).answer(id, body)
    except KeyError:
        raise HTTPException(404, 'Liste işi bulunamadı.') from None
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from None


@router.get('/api/collections/{id}')
async def collection_status(id: str, request: Request):
    try:
        return jobs(request).get(id)
    except KeyError:
        raise HTTPException(404, 'Liste işi bulunamadı.') from None
