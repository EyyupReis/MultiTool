"""System endpoints: health, settings, app window and browser-extension helpers."""
from __future__ import annotations

import contextlib
import importlib.util
import io
import logging
import shutil
from typing import Any, Literal
import uuid
import zipfile

from fastapi import APIRouter, Body, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict

from .. import VERSION, browser_integration, desktop
from ..settings import SettingsError, SettingsStore

router = APIRouter()
EXCLUDED_PARTS = {'tests', 'node_modules', '__pycache__'}


class OpenApp(BaseModel):
    model_config = ConfigDict(extra='ignore')
    job: str | None = None
    view: Literal['downloads', 'transcripts', 'new', 'settings'] | None = None


class OpenBrowser(BaseModel):
    model_config = ConfigDict(extra='ignore')
    browser: Literal['brave-origin', 'brave', 'chrome', 'chromium', 'edge'] | None = None


class InstallExtension(BaseModel):
    model_config = ConfigDict(extra='ignore')
    restart: bool = False
    browser: Literal['brave-origin', 'brave', 'chromium', 'google-chrome', 'microsoft-edge', 'vivaldi', 'opera',
                     'chrome', 'edge'] | None = None


def settings_store(request: Request) -> SettingsStore:
    return request.app.state.settings


@router.get('/api/health')
async def health(request: Request):
    monitor = getattr(request.app.state, 'clipboard', None)
    return {
        'status': 'ok', 'app': 'multitool', 'version': VERSION, 'device': 'cpu',
        'ffmpeg': bool(shutil.which('ffmpeg')), 'aria2': bool(shutil.which('aria2c')),
        'downloader_ready': importlib.util.find_spec('yt_dlp') is not None,
        'engine_ready': all(importlib.util.find_spec(name) is not None for name in ('faster_whisper', 'yt_dlp')),
        'clipboard': bool(monitor and monitor.active),
        'clamav': bool(desktop.clamscan_path()),
        # v3.2: where downloads go by default and whether a native folder chooser exists.
        'download_folder': str(request.app.state.downloads.download_folder()),
        'folder_picker': desktop.folder_picker_available(),
    }


@router.get('/api/settings')
async def get_settings(request: Request):
    return settings_store(request).get()


@router.put('/api/settings')
async def put_settings(request: Request, patch: Any = Body(...)):
    try:
        return settings_store(request).update(patch)
    except SettingsError as exc:
        raise HTTPException(422, str(exc)) from None


@router.post('/api/app/open')
async def open_app(request: Request, body: OpenApp | None = None):
    body = body or OpenApp()
    if body.job is not None:
        try:
            if str(uuid.UUID(body.job)) != body.job:
                raise ValueError
        except ValueError:
            raise HTTPException(422, 'Geçersiz kayıt kimliği.') from None
    opened = await run_in_threadpool(desktop.open_app_window, body.job, body.view)
    return {'opened': opened}


@router.get('/api/extension/info')
async def extension_info():
    return {'version': VERSION, 'folder': str(desktop.EXTENSION_FOLDER),
            'download_url': '/api/extension/download'}


def extension_zip() -> bytes:
    """ZIP of the extension folder (subfolders included; tests, symlinks and dotfiles excluded)."""
    folder = desktop.EXTENSION_FOLDER
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w', zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(folder.rglob('*')):
            relative = path.relative_to(folder)
            if (not path.is_file() or path.is_symlink() or any(part.startswith('.') for part in relative.parts)
                    or EXCLUDED_PARTS.intersection(relative.parts)):
                continue
            if any(parent.is_symlink() for parent in path.parents if folder in parent.parents):
                continue
            archive.writestr('browser-extension/' + relative.as_posix(), path.read_bytes())
    return buffer.getvalue()


@router.get('/api/extension/download')
async def extension_download():
    content = await run_in_threadpool(extension_zip)
    return Response(content, media_type='application/zip',
                    headers={'Content-Disposition': f'attachment; filename="MultiTool-extension-{VERSION}.zip"',
                             'Cache-Control': 'no-store'})


@router.post('/api/extension/open-browser')
async def open_browser(body: OpenBrowser | None = None):
    body = body or OpenBrowser()
    return await run_in_threadpool(desktop.open_extensions_page, body.browser)


@router.get('/api/extension/status')
async def extension_status():
    """Which browsers are installed/running, and whether they load the extension (automatically)."""
    browsers = await run_in_threadpool(browser_integration.status, desktop.EXTENSION_FOLDER)
    return {'folder': str(desktop.EXTENSION_FOLDER), 'browsers': browsers,
            'auto_supported': browser_integration.auto_supported()}


def _install_native_host() -> None:
    """Register the native-messaging host (tools/install_native_host.py), quietly."""
    spec = importlib.util.spec_from_file_location('multitool_install_native_host',
                                                  desktop.ROOT / 'tools' / 'install_native_host.py')
    if spec is None or spec.loader is None:
        raise ImportError('install_native_host.py bulunamadı.')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    with contextlib.redirect_stdout(io.StringIO()):
        module.install()


def install_extension(restart: bool, browser: str | None) -> dict:
    """Configure autoload (+ native host) and optionally restart running browsers."""
    folder = desktop.EXTENSION_FOLDER
    result: dict[str, Any] = {'configured': [], 'restarted': [], 'needs_restart': [], 'folder': str(folder),
                              'manual_steps': browser_integration.manual_steps(folder), 'errors': []}
    try:
        _install_native_host()
    except Exception as exc:  # the extension still works without the bridge (it only auto-starts MT)
        logging.exception('Yerel tarayıcı köprüsü kurulamadı.')
        result['errors'].append({'browser': None, 'message': f'Yerel köprü kurulamadı: {exc}'})
    if not browser_integration.auto_supported():
        return result
    wanted = [browser_integration.resolve_id(browser)] if browser else None
    configured = browser_integration.configure_autoload(folder, wanted)
    result['configured'] = configured['configured']
    result['errors'].extend(configured['errors'])
    for item in browser_integration.status(folder):
        if item['id'] not in result['configured'] or not item['running'] or item['loaded'] is True:
            continue
        if restart and browser_integration.restart_browser(item['id'], folder):
            result['restarted'].append(item['id'])
        else:
            result['needs_restart'].append(item['id'])
    return result


@router.post('/api/extension/install')
async def extension_install(body: InstallExtension | None = None):
    body = body or InstallExtension()
    return await run_in_threadpool(install_extension, body.restart, body.browser)
