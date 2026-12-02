"""MultiTool FastAPI application: wires settings, stores, routers, security and static UI.

Background services started by the lifespan: transcription worker, download manager,
queue scheduler (``app.scheduler``) and clipboard monitor (``app.clipboard``; skipped
with ``MULTITOOL_NO_CLIPBOARD=1`` or when no clipboard tool exists).
"""
from __future__ import annotations

from contextlib import asynccontextmanager
import logging
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from . import VERSION, clipboard, desktop
from .api import downloads, jobs, network as network_api, scheduler as scheduler_api, system
from .api import collections as collections_api
from .downloads import DownloadManager, ytinfo
from .downloads.stats import StatsStore
from .paths import data_directory
from .scheduler import Scheduler
from .security import LocalSecurityMiddleware
from .settings import SettingsStore
from .store import Store

ROOT = Path(__file__).resolve().parent.parent


def make_transcriber(store: Store, settings: SettingsStore):
    """Speech-to-text fallback for videos without captions: queue a local Whisper job."""
    def transcribe(path: Path, title: str) -> str | None:
        import os
        import shutil
        from .api.jobs import ALLOWED_EXT, Options

        suffix = path.suffix.lower()
        if suffix not in ALLOWED_EXT or not path.is_file():
            return None
        options = Options().checked(settings.section('transcribe'))
        job = store.create((title or path.stem)[:250] or 'Video', 'file', options)
        destination = store.directory(job['id']) / ('source' + suffix)
        try:
            os.link(path, destination)
        except OSError:
            shutil.copyfile(path, destination)
        store.update(job['id'], source_path=str(destination), size=destination.stat().st_size)
        store.queue.put(job['id'])
        return job['id']
    return transcribe


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Resolved at startup so MULTITOOL_DATA_DIR / MULTITOOL_DOWNLOAD_DIR apply to tests and dev runs.
    data = data_directory()
    data.mkdir(parents=True, exist_ok=True, mode=0o700)
    settings = SettingsStore(data / 'settings.json')
    store = Store(data / 'jobs')
    manager = DownloadManager(data / 'downloads', settings, stats=StatsStore(data / 'stats.json'),
                              transcriber=make_transcriber(store, settings))
    ytinfo.warm_up()
    scheduler = Scheduler(manager, settings)
    monitor = clipboard.ClipboardMonitor(
        reader=None if clipboard.disabled_by_env() else clipboard.system_reader(),
        opener=lambda url: desktop.open_mini_window_async(add_url=url),
        enabled=lambda: settings.section('download')['monitor_clipboard'],
        known=manager.has_unfinished_url)
    app.state.data = data
    app.state.settings = settings
    app.state.store = store
    app.state.downloads = manager
    app.state.collections = collections_api.CollectionJobs(manager, settings)
    app.state.scheduler = scheduler
    app.state.clipboard = monitor
    store.start()
    manager.start()
    scheduler.start()
    monitor.start()
    try:
        yield
    finally:
        monitor.stop()
        scheduler.shutdown()
        manager.shutdown()
        store.shutdown()


app = FastAPI(title='MultiTool', version=VERSION, lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
app.add_middleware(LocalSecurityMiddleware)
app.include_router(system.router)
app.include_router(jobs.router)
app.include_router(downloads.router)
app.include_router(collections_api.router)
app.include_router(network_api.router)
app.include_router(scheduler_api.router)
class RevalidatedStaticFiles(StaticFiles):
    """Static UI files are revalidated on every load (ETag → 304), so an update is never
    hidden behind a stale cached script or stylesheet."""

    def file_response(self, *args, **kwargs):
        response = super().file_response(*args, **kwargs)
        response.headers['Cache-Control'] = 'no-cache'
        return response


app.mount('/static', RevalidatedStaticFiles(directory=ROOT / 'static'), name='static')


@app.get('/')
async def index():
    return FileResponse(ROOT / 'static/index.html', headers={'Cache-Control': 'no-cache'})


@app.get('/mini')
async def mini_window():
    """IDM-style mini window: ``/mini?id=<download>`` (progress) or ``/mini?add=<url>`` (add link)."""
    page = ROOT / 'static/mini.html'
    if not page.is_file():
        raise HTTPException(404, 'Mini pencere sayfası bulunamadı.')
    return FileResponse(page, headers={'Cache-Control': 'no-cache'})


logging.getLogger('httpx').setLevel(logging.WARNING)
