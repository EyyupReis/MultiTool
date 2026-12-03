"""Download manager endpoints: ``/api/downloads*``, ``/api/media/probe``, ``/api/stats``.

v3.1 (docs/ARCHITECTURE.md "v3.1"): duplicates, ``start`` / ``auth`` / speed limit on
create, bulk add, batch patterns, link refresh, per-download limit, queue order and
start/stop, checksum, rename, export / import, statistics and the mini progress window.
Literal paths (``/bulk``, ``/export`` …) are registered before ``/{id}`` routes.
"""
from __future__ import annotations

import asyncio
from pathlib import Path
import shutil
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from .. import desktop
from ..downloads import DownloadConflict, DownloadManager, DownloadNotFound, estimate
from ..downloads.batch import PatternError, expand_pattern
from ..downloads.manager import RefreshFailed
from ..downloads.media_task import probe_media
from ..media import AUDIO_FORMATS, FORMAT_ID, VIDEO_FORMATS
from .jobs import BrowserHeaders, open_window_async, validate_http_url

router = APIRouter()
PROBE_TIMEOUT = 45.0
LIST_TIMEOUT = 180.0
REFRESH_TIMEOUT = 40.0
MAX_BULK = 500
MAX_IMPORT = 5000


class MediaChoice(BaseModel):
    model_config = ConfigDict(extra='ignore')
    kind: Literal['audio', 'video', 'transcript'] = 'video'
    audio_format: str = 'auto'
    video_format: str = 'auto'
    video_height: int = Field(default=0, ge=0, le=8640)
    format_id: str = Field(default='', max_length=120)
    subtitles: bool = False          # also save the source captions as a transcript (.srt + .txt)
    also_audio: bool = False         # video: also keep the audio as its own file
    whisper_fallback: bool = False   # no captions → local speech-to-text job

    def checked(self) -> dict[str, Any]:
        if self.audio_format not in AUDIO_FORMATS:
            raise HTTPException(422, 'Geçersiz ses biçimi.')
        if self.video_format not in VIDEO_FORMATS:
            raise HTTPException(422, 'Geçersiz video biçimi.')
        if self.format_id and not FORMAT_ID.fullmatch(self.format_id):
            raise HTTPException(422, 'Geçersiz kaynak biçimi kimliği.')
        return self.model_dump()


class Credentials(BaseModel):
    """HTTP authentication for sites that ask for a user name and password (never returned)."""
    model_config = ConfigDict(extra='ignore')
    username: str = Field(default='', max_length=1024)
    password: str = Field(default='', max_length=4096)

    def cleaned(self) -> dict[str, str] | None:
        if any(char in self.username + self.password for char in '\r\n\x00') or ':' in self.username:
            raise HTTPException(422, 'Geçersiz kullanıcı adı veya parola.')
        return {'username': self.username, 'password': self.password} if self.username or self.password else None


class CreateDownload(BaseModel):
    model_config = ConfigDict(extra='ignore')
    url: str = Field(max_length=8192)
    page_url: str = Field(default='', max_length=8192)
    filename: str = Field(default='', max_length=1024)
    mode: Literal['auto', 'file', 'media'] = 'auto'
    headers: BrowserHeaders = Field(default_factory=BrowserHeaders)
    connections: int | None = Field(default=None, ge=1, le=16)
    media: MediaChoice | None = None
    source: Literal['app', 'extension', 'capture'] = 'app'
    open_app: bool = False
    start: bool = True
    auth: Credentials | None = None
    speed_limit_kbps: int = Field(default=0, ge=0, le=10_000_000)
    target_dir: str = Field(default='', max_length=4096)   # '' = default folder
    ask_folder: bool | None = None                          # None = settings (extension / capture only)


class FolderRequest(BaseModel):
    model_config = ConfigDict(extra='ignore')
    target_dir: str = Field(default='', max_length=4096)
    start: bool = True


class PickFolderRequest(BaseModel):
    model_config = ConfigDict(extra='ignore')
    initial: str = Field(default='', max_length=4096)
    title: str = Field(default='İndirilecek klasörü seç', max_length=200)


class ListRequest(BaseModel):
    model_config = ConfigDict(extra='ignore')
    url: str = Field(max_length=8192)
    tab: Literal['all', 'videos', 'shorts', 'playlists'] = 'videos'
    limit: int = Field(default=5000, ge=1, le=10000)
    refresh: bool = False


class CollectionItem(BaseModel):
    model_config = ConfigDict(extra='ignore')
    url: str = Field(max_length=8192)
    title: str = Field(default='', max_length=300)
    duration: float | None = Field(default=None, ge=0, le=10_000_000)
    short: bool = False
    index: int | None = Field(default=None, ge=1, le=100000)


class CollectionRequest(BaseModel):
    """Many page videos at once (playlist / channel): video, audio and / or transcript."""
    model_config = ConfigDict(extra='ignore')
    items: list[CollectionItem] = Field(min_length=1, max_length=10000)
    title: str = Field(default='', max_length=200)
    target_dir: str = Field(default='', max_length=4096)
    subfolder: bool = True
    numbered: bool = True
    video: bool = True
    audio: bool = False
    transcript: bool = False
    whisper_fallback: bool = False
    video_height: int = Field(default=0, ge=0, le=8640)
    video_format: str = 'mp4'
    start: bool = True
    connections: int | None = Field(default=None, ge=1, le=16)
    skip_downloaded: bool | None = None                      # None = settings


class BulkItem(BaseModel):
    model_config = ConfigDict(extra='ignore')
    url: str = Field(max_length=8192)
    filename: str = Field(default='', max_length=1024)
    page_url: str = Field(default='', max_length=8192)
    headers: BrowserHeaders = Field(default_factory=BrowserHeaders)


class BulkRequest(BaseModel):
    model_config = ConfigDict(extra='ignore')
    items: list[BulkItem] = Field(max_length=MAX_BULK)
    start: bool = True
    mode: Literal['auto', 'file', 'media'] = 'auto'
    source: Literal['app', 'extension'] = 'app'
    target_dir: str = Field(default='', max_length=4096)
    ask_folder: bool | None = None          # None = settings


class ImportRequest(BaseModel):
    model_config = ConfigDict(extra='ignore')
    items: list[BulkItem] = Field(max_length=MAX_IMPORT)
    start: bool = False
    target_dir: str = Field(default='', max_length=4096)
    ask_folder: bool | None = None


class PatternRequest(BaseModel):
    model_config = ConfigDict(extra='ignore')
    pattern: str = Field(max_length=8192)


class RefreshRequest(BaseModel):
    model_config = ConfigDict(extra='ignore')
    url: str = Field(max_length=8192)
    headers: BrowserHeaders = Field(default_factory=BrowserHeaders)


class LimitRequest(BaseModel):
    model_config = ConfigDict(extra='ignore')
    speed_limit_kbps: int = Field(ge=0, le=10_000_000, strict=True)


class MoveRequest(BaseModel):
    model_config = ConfigDict(extra='ignore')
    to: Literal['up', 'down', 'top', 'bottom']


class ChecksumRequest(BaseModel):
    model_config = ConfigDict(extra='ignore')
    algo: Literal['md5', 'sha1', 'sha256'] = 'sha256'


class EditDownload(BaseModel):
    model_config = ConfigDict(extra='ignore')
    filename: str = Field(min_length=1, max_length=1024)


class ProbeRequest(BaseModel):
    model_config = ConfigDict(extra='ignore')
    url: str = Field(max_length=8192)
    page_url: str = Field(default='', max_length=8192)
    headers: BrowserHeaders = Field(default_factory=BrowserHeaders)


def manager(request: Request) -> DownloadManager:
    return request.app.state.downloads


def free_bytes(folder: Path) -> int | None:
    """Free space of the disk ``folder`` is (or will be) on."""
    for path in (folder, *folder.parents):
        try:
            return shutil.disk_usage(path).free
        except OSError:
            continue
    return None


def call(action, *args, **kwargs):
    """Run a manager action, mapping its errors to HTTP status codes."""
    try:
        return action(*args, **kwargs)
    except DownloadNotFound:
        raise HTTPException(404, 'İndirme kaydı bulunamadı.') from None
    except DownloadConflict as exc:
        raise HTTPException(409, str(exc)) from None
    except RefreshFailed as exc:
        raise HTTPException(422, str(exc)) from None
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None


def progress_window_enabled(request: Request) -> bool:
    return bool(request.app.state.settings.section('ui').get('show_progress_window'))


def clean_items(items: list[BulkItem]) -> list[dict[str, Any]]:
    """Validate bulk / import items; a bad entry rejects the request (422 names its index)."""
    result = []
    for index, item in enumerate(items):
        try:
            url = validate_http_url(item.url)
            page_url = validate_http_url(item.page_url) if item.page_url.strip() else ''
            headers = item.headers.cleaned()
        except HTTPException as exc:
            raise HTTPException(422, f'{index + 1}. öğe: {exc.detail}') from None
        if '\x00' in item.filename:
            raise HTTPException(422, f'{index + 1}. öğe: Geçersiz dosya adı.')
        result.append({'url': url, 'page_url': page_url, 'filename': item.filename, 'headers': headers})
    return result


@router.get('/api/downloads')
async def list_downloads(request: Request):
    return manager(request).list()


@router.post('/api/downloads', status_code=201)
async def create_download(body: CreateDownload, request: Request):
    url = validate_http_url(body.url)
    page_url = validate_http_url(body.page_url) if body.page_url.strip() else ''
    if any(char in body.filename for char in '\x00'):
        raise HTTPException(422, 'Geçersiz dosya adı.')
    settings = request.app.state.settings.section('download')
    # Browser hand-overs ask where to save first (IDM / "Save as" — but nothing is
    # transferred until a folder is chosen). The app's own dialog asks before posting.
    ask = body.ask_folder if body.ask_folder is not None else (
        body.source in {'extension', 'capture'} and settings.get('ask_folder', True))
    awaiting = bool(ask and not body.target_dir.strip())
    record = await run_in_threadpool(call, manager(request).create,
        url=url, page_url=page_url, filename=body.filename, mode=body.mode, headers=body.headers.cleaned(),
        connections=body.connections, media=body.media.checked() if body.media else None, source=body.source,
        start=body.start, auth=body.auth.cleaned() if body.auth else None, speed_limit_kbps=body.speed_limit_kbps,
        target_dir=body.target_dir, awaiting_folder=awaiting)
    if body.open_app:
        open_window_async(view='downloads')
    if record['duplicate']:
        return JSONResponse(record, status_code=200)
    if awaiting or (body.start and progress_window_enabled(request)):
        desktop.open_mini_window_async(record['id'])
    return record


@router.post('/api/downloads/collection', status_code=201)
async def create_collection(body: CollectionRequest, request: Request):
    """Queue every item of a playlist / channel with the chosen outputs."""
    if not (body.video or body.audio or body.transcript):
        raise HTTPException(422, 'Video, ses veya transkriptten en az birini seç.')
    if body.video_format not in VIDEO_FORMATS:
        raise HTTPException(422, 'Geçersiz video biçimi.')
    items = []
    for position, item in enumerate(body.items, 1):
        try:
            items.append((validate_http_url(item.url), item.title.strip(), item.index or position, item.duration, item.short))
        except HTTPException as exc:
            raise HTTPException(422, f'{position}. öğe: {exc.detail}') from None
    return await run_in_threadpool(call, build_collection, manager(request), body, items)


def build_collection(downloads: DownloadManager, body: CollectionRequest,
                     items: list[tuple[str, str, int, float | None, bool]]) -> dict[str, Any]:
    import uuid
    from ..downloads.files import sanitize_filename
    from ..downloads.manager import clean_target_dir, ensure_writable

    base = clean_target_dir(body.target_dir) or str(downloads.download_folder())
    title = body.title.strip() or 'Liste'
    folder = str(Path(base) / sanitize_filename(title.replace('/', '-').replace('\\', '-'), 'Liste')) \
        if body.subfolder else base
    ensure_writable(folder)
    if body.video:
        media = {'kind': 'video', 'audio_format': 'auto', 'video_format': body.video_format,
                 'video_height': body.video_height, 'format_id': '', 'subtitles': body.transcript,
                 'also_audio': body.audio, 'whisper_fallback': body.whisper_fallback}
    elif body.audio:
        media = {'kind': 'audio', 'audio_format': 'auto', 'video_format': 'auto', 'video_height': 0,
                 'format_id': '', 'subtitles': body.transcript, 'whisper_fallback': body.whisper_fallback}
    else:
        media = {'kind': 'transcript', 'audio_format': 'auto', 'video_format': 'auto', 'video_height': 0,
                 'format_id': '', 'subtitles': True, 'whisper_fallback': body.whisper_fallback}
    group_id = str(uuid.uuid4())
    width = max(3, len(str(max(item[2] for item in items))))
    created, duplicates, skipped = 0, 0, 0
    first: list[dict] = []
    skip = body.skip_downloaded if body.skip_downloaded is not None \
        else downloads.settings.section('download')['skip_downloaded']
    for url, item_title, index, duration, short in items:
        if skip and downloads.archive.has(url, media):
            skipped += 1
            continue
        record = downloads.create(
            url=url, mode='media', media=media, source='app', start=body.start, connections=body.connections,
            filename='', target_dir=folder, name_prefix=f'{index:0{width}d} - ' if body.numbered else '',
            title=item_title, duration=duration, short=short,
            group={'id': group_id, 'title': title[:200], 'index': index, 'total': len(items)})
        if record.pop('duplicate'):
            duplicates += 1
        else:
            created += 1
            if len(first) < 3:
                first.append(record)
    return {'created': created, 'duplicates': duplicates, 'skipped': skipped, 'folder': folder,
            'group_id': group_id if created else None, 'records': first}


@router.post('/api/downloads/bulk')
async def bulk_downloads(body: BulkRequest, request: Request):
    return await add_many(request, body, mode=body.mode, source=body.source)


async def add_many(request: Request, body: BulkRequest | ImportRequest, *, mode: str, source: str):
    """Bulk / import: nothing starts before a folder is known (one choice for all of them)."""
    items = clean_items(body.items)
    ask = body.ask_folder if body.ask_folder is not None else \
        request.app.state.settings.section('download').get('ask_folder', True)
    awaiting = bool(ask and not body.target_dir.strip())
    result = await run_in_threadpool(call, manager(request).bulk, items, start=body.start, mode=mode, source=source,
                                     target_dir=body.target_dir, awaiting_folder=awaiting)
    if awaiting and result['created']:
        desktop.open_mini_window_async(result['created'][0]['id'])
    return result


@router.post('/api/downloads/import')
async def import_downloads(body: ImportRequest, request: Request):
    return await add_many(request, body, mode='auto', source='app')


@router.get('/api/downloads/export')
async def export_downloads(request: Request):
    return JSONResponse(manager(request).export(),
                        headers={'Content-Disposition': 'attachment; filename="multitool-indirmeler.json"',
                                 'Cache-Control': 'no-store'})


@router.post('/api/downloads/batch-preview')
async def batch_preview(body: PatternRequest):
    try:
        urls = expand_pattern(body.pattern)
    except PatternError as exc:
        raise HTTPException(422, str(exc)) from None
    for url in urls:
        validate_http_url(url)
    return {'urls': urls, 'count': len(urls)}


@router.post('/api/downloads/start-queue')
async def start_queue(request: Request):
    return manager(request).start_queue()


@router.post('/api/downloads/stop-queue')
async def stop_queue(request: Request):
    return manager(request).stop_queue()


class BulkAction(BaseModel):
    ids: list[str] = Field(min_length=1, max_length=20000)
    action: Literal['pause', 'resume', 'cancel', 'retry', 'remove']
    delete_file: bool = False


@router.post('/api/downloads/bulk-action')
async def bulk_action(body: BulkAction, request: Request):
    """One action for the selected downloads."""
    return await run_in_threadpool(manager(request).bulk_action, body.ids, body.action, body.delete_file)


@router.post('/api/youtube/verify')
async def youtube_verify():
    """Open YouTube in the user's own browser, so that they can answer its question themselves."""
    return {'opened': await run_in_threadpool(desktop.open_in_browser, 'https://www.youtube.com/')}


@router.post('/api/downloads/retry-failed')
async def retry_failed(request: Request):
    return await run_in_threadpool(call, manager(request).retry_failed)


@router.get('/api/downloads/groups')
async def list_groups(request: Request):
    """Progress of every playlist / channel in the list."""
    return await run_in_threadpool(manager(request).groups)


@router.get('/api/downloads/groups/{group_id}')
async def group_progress(group_id: str, request: Request):
    return await run_in_threadpool(call, manager(request).group_summary, group_id)


@router.post('/api/downloads/groups/{group_id}/window')
async def group_window(group_id: str, request: Request):
    await run_in_threadpool(call, manager(request).group_summary, group_id)
    return {'opened': await run_in_threadpool(desktop.open_group_window, group_id)}


@router.post('/api/downloads/groups/{group_id}/reveal')
async def group_reveal(group_id: str, request: Request):
    summary = await run_in_threadpool(call, manager(request).group_summary, group_id)
    folder = Path(summary['folder'])
    if not folder.is_dir():
        raise HTTPException(404, 'Klasör taşınmış veya silinmiş.')
    try:
        desktop.open_path(folder)
    except OSError:
        raise HTTPException(500, 'Klasör açılamadı.') from None
    return {'opened': True}


@router.post('/api/downloads/groups/{group_id}/{action}')
async def group_action(group_id: str, action: Literal['pause', 'resume', 'cancel', 'retry'], request: Request):
    """Pause / resume / cancel a whole playlist or channel; ``retry`` its failed videos."""
    return await run_in_threadpool(call, manager(request).group_action, group_id, action)


@router.get('/api/youtube')
async def youtube_status(request: Request):
    """State of YouTube's "not a bot" check for this connection."""
    return manager(request).youtube_status()


@router.post('/api/youtube/retry')
async def youtube_retry(request: Request):
    return await run_in_threadpool(manager(request).youtube_retry)


@router.get('/api/stats')
async def download_stats(request: Request):
    return manager(request).stats_summary()


@router.post('/api/downloads/clear')
async def clear_downloads(request: Request):
    return manager(request).clear()


@router.get('/api/downloads/{id}')
async def get_download(id: str, request: Request):
    return call(manager(request).get, id)


@router.post('/api/downloads/{id}/pause')
async def pause_download(id: str, request: Request):
    return call(manager(request).pause, id)


@router.post('/api/downloads/{id}/resume')
async def resume_download(id: str, request: Request):
    return call(manager(request).resume, id)


@router.post('/api/downloads/{id}/cancel')
async def cancel_download(id: str, request: Request):
    return call(manager(request).cancel, id)


@router.post('/api/downloads/{id}/retry')
async def retry_download(id: str, request: Request):
    return call(manager(request).retry, id)


@router.delete('/api/downloads/{id}')
async def delete_download(id: str, request: Request, delete_file: bool = False):
    return call(manager(request).delete, id, delete_file)


@router.patch('/api/downloads/{id}')
async def edit_download(id: str, body: EditDownload, request: Request):
    if '\x00' in body.filename or not body.filename.strip():
        raise HTTPException(422, 'Geçerli bir dosya adı gir.')
    try:
        return await run_in_threadpool(call, manager(request).rename, id, body.filename)
    except OSError:
        raise HTTPException(500, 'Dosya yeniden adlandırılamadı.') from None
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None


@router.post('/api/downloads/{id}/refresh')
async def refresh_download(id: str, body: RefreshRequest, request: Request):
    url = validate_http_url(body.url)
    headers = body.headers.cleaned()
    try:
        return await asyncio.wait_for(run_in_threadpool(call, manager(request).refresh, id, url, headers),
                                      REFRESH_TIMEOUT)
    except asyncio.TimeoutError:
        raise HTTPException(504, 'Yeni bağlantı zamanında denetlenemedi.') from None


@router.post('/api/downloads/{id}/folder')
async def choose_download_folder(id: str, body: FolderRequest, request: Request):
    """Pick where a download is saved ('' = default) and start it (``awaiting_folder`` ends)."""
    record = await run_in_threadpool(call, manager(request).choose_folder, id, body.target_dir, body.start)
    if body.target_dir.strip():
        try:
            request.app.state.settings.update({'download': {'last_folder': body.target_dir.strip()}})
        except ValueError:
            pass
    return record


@router.post('/api/system/pick-folder')
async def pick_folder(body: PickFolderRequest, request: Request):
    """Native folder chooser (kdialog / zenity / Windows / macOS); waits for the user."""
    settings = request.app.state.settings.section('download')
    initial = body.initial.strip() or settings.get('last_folder') or str(manager(request).download_folder())
    result = await run_in_threadpool(desktop.pick_folder, initial, body.title or 'İndirilecek klasörü seç')
    if result.get('path'):
        try:
            request.app.state.settings.update({'download': {'last_folder': result['path']}})
        except ValueError:
            pass
    return result


@router.post('/api/media/list')
async def list_media(body: ListRequest, request: Request):
    """Videos of a playlist / channel (flat, fast): ``{kind,title,uploader,url,count,entries}``."""
    from ..downloads import ytinfo

    url = validate_http_url(body.url)
    try:
        data = await asyncio.wait_for(run_in_threadpool(ytinfo.list_entries, url, tab=body.tab, limit=body.limit,
                                                        refresh=body.refresh), LIST_TIMEOUT)
        return {**data, 'rates': estimate.rates(), 'free_bytes': free_bytes(manager(request).download_folder()),
                'speed_bps': manager(request).typical_speed(),
                'pace_seconds': int(manager(request).pace.seconds_for(len(data['entries'])))}
    except asyncio.TimeoutError:
        raise HTTPException(504, 'Liste zamanında okunamadı; daha küçük bir sınırla yeniden dene.') from None
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    except Exception as exc:  # noqa: BLE001 - yt-dlp errors
        from ..transfer import is_network_error
        if is_network_error(exc):
            raise HTTPException(503, 'Kaynağa ulaşılamadı. İnternet / VPN bağlantısını kontrol et.') from None
        raise HTTPException(422, f'Liste okunamadı ({type(exc).__name__}).') from None


@router.post('/api/downloads/{id}/limit')
async def limit_download(id: str, body: LimitRequest, request: Request):
    return call(manager(request).set_limit, id, body.speed_limit_kbps)


@router.post('/api/downloads/{id}/move')
async def move_download(id: str, body: MoveRequest, request: Request):
    return call(manager(request).move, id, body.to)


@router.post('/api/downloads/{id}/checksum', status_code=202)
async def checksum_download(id: str, body: ChecksumRequest, request: Request):
    return call(manager(request).checksum, id, body.algo)


@router.post('/api/downloads/{id}/window')
async def download_window(id: str, request: Request):
    call(manager(request).get, id)
    opened = await run_in_threadpool(desktop.open_mini_window, id)
    return {'opened': opened}


@router.post('/api/downloads/{id}/open')
async def open_download(id: str, request: Request):
    path = call(manager(request).saved_file, id)
    try:
        desktop.open_path(path)
    except OSError:
        raise HTTPException(500, 'Dosya açılamadı.') from None
    return {'opened': True}


@router.post('/api/downloads/{id}/reveal')
async def reveal_download(id: str, request: Request):
    path = call(manager(request).saved_file, id)
    try:
        desktop.reveal_path(path)
    except OSError:
        raise HTTPException(500, 'Klasör açılamadı.') from None
    return {'opened': True}


@router.post('/api/media/probe')
async def probe(body: ProbeRequest):
    url = validate_http_url(body.url)
    page_url = validate_http_url(body.page_url) if body.page_url.strip() else ''
    headers = body.headers.cleaned()
    try:
        return await asyncio.wait_for(run_in_threadpool(probe_media, url, page_url, headers), PROBE_TIMEOUT)
    except asyncio.TimeoutError:
        raise HTTPException(504, 'Kaynak 45 saniyede incelenemedi. Daha sonra yeniden dene.') from None
    except LookupError as exc:
        raise HTTPException(422, str(exc)) from None
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
