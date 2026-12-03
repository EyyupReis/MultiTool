"""API integration tests with isolated data/download folders and a deterministic worker.

Real FFmpeg/engine behaviour is covered separately; no speech-quality claims here.
"""
import asyncio
import io
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch
import zipfile

from httpx import ASGITransport, AsyncClient

from app import VERSION, main
from app.api import jobs as jobs_api
from app.identity import EXTENSION_ORIGIN
from app.store import Store

ROOT = Path(__file__).resolve().parents[1]


class IsolatedApp(unittest.IsolatedAsyncioTestCase):
    """Runs the real lifespan against temporary data and download folders."""

    start_workers = False

    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.data = Path(self.temp.name) / 'data'
        self.downloads = Path(self.temp.name) / 'Downloads'
        # Never open real windows / notifications, read the real clipboard or power off.
        self.env = patch.dict(os.environ, {'MULTITOOL_DATA_DIR': str(self.data),
                                           'MULTITOOL_DOWNLOAD_DIR': str(self.downloads),
                                           'MULTITOOL_NO_WINDOWS': '1', 'MULTITOOL_NO_CLIPBOARD': '1',
                                           'MULTITOOL_NO_POWER': '1'})
        self.env.start()
        self.patches = []
        if not self.start_workers:
            self.patches.append(patch.object(Store, 'start', lambda self: None))
        for item in self.patches:
            item.start()
        self.lifespan = main.lifespan(main.app)
        await self.lifespan.__aenter__()
        self.client = AsyncClient(transport=ASGITransport(app=main.app), base_url='http://testserver')

    async def asyncTearDown(self):
        await self.client.aclose()
        await self.lifespan.__aexit__(None, None, None)
        for item in reversed(self.patches):
            item.stop()
        self.env.stop()
        self.temp.cleanup()

    @property
    def store(self) -> Store:
        return main.app.state.store

    def drain_pending(self):
        queue = self.store.queue
        while not queue.empty():
            queue.get_nowait()
            queue.task_done()

    async def completed(self):
        response = await self.client.post('/api/jobs/file', files={'file': ('Ders.wav', b'RIFF-example', 'audio/wav')})
        assert response.status_code == 201
        job = response.json()
        segments = [{'id': 1, 'start': 1.25, 'end': 4.5, 'text': 'Merhaba dünya.', 'uncertain': False, 'words': []}]
        self.store.update(job['id'], status='completed', progress=100, segments=segments, text='Merhaba dünya.')
        return job['id']


class SecurityTests(IsolatedApp):
    async def test_health_reports_version_and_tools(self):
        import tomllib
        health = (await self.client.get('/api/health')).json()
        self.assertEqual(health['app'], 'multitool')
        self.assertEqual(health['version'], '3.6.1')
        self.assertEqual(health['version'], VERSION)
        self.assertEqual(main.app.version, VERSION)
        self.assertEqual(tomllib.loads((ROOT / 'pyproject.toml').read_text())['project']['version'], VERSION)
        self.assertIsInstance(health['aria2'], bool)
        self.assertIsInstance(health['ffmpeg'], bool)

    async def test_foreign_origins_and_hosts_are_rejected(self):
        for headers in [{'Origin': 'https://evil.example'}, {'Origin': 'null'},
                        {'Origin': 'chrome-extension://' + 'a' * 32},
                        {'Origin': 'moz-extension://12345678-1234-1234-1234-123456789012'},
                        {'Host': 'evil.example'}, {'Host': '127.0.0.1.evil.example'},
                        {'Sec-Fetch-Site': 'cross-site'}]:
            with self.subTest(headers=headers):
                response = await self.client.get('/api/jobs', headers=headers)
                self.assertEqual(response.status_code, 403)
                self.assertNotIn('access-control-allow-origin', response.headers)
        preflight = await self.client.options('/api/settings', headers={
            'Origin': 'https://evil.example', 'Access-Control-Request-Method': 'PUT'})
        self.assertEqual(preflight.status_code, 403)

    async def test_extension_origin_needs_no_token(self):
        headers = {'Origin': EXTENSION_ORIGIN, 'Sec-Fetch-Site': 'cross-site'}
        response = await self.client.get('/api/settings', headers=headers)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers['access-control-allow-origin'], EXTENSION_ORIGIN)
        self.assertEqual(response.headers['vary'], 'Origin')
        self.assertEqual(response.headers['access-control-allow-private-network'], 'true')
        preflight = await self.client.options('/api/downloads', headers={
            'Origin': EXTENSION_ORIGIN, 'Access-Control-Request-Method': 'POST',
            'Access-Control-Request-Headers': 'content-type'})
        self.assertEqual(preflight.status_code, 204)
        self.assertEqual(preflight.headers['access-control-allow-origin'], EXTENSION_ORIGIN)
        self.assertIn('PUT', preflight.headers['access-control-allow-methods'])
        self.assertIn('DELETE', preflight.headers['access-control-allow-methods'])
        self.assertEqual(preflight.headers['access-control-allow-headers'], 'Content-Type')
        put = await self.client.put('/api/settings', headers=headers, json={'ui': {'theme': 'light'}})
        self.assertEqual(put.status_code, 200)

    async def test_same_origin_and_originless_requests_are_allowed(self):
        for headers in [{}, {'Origin': 'http://127.0.0.1:8765'}, {'Origin': 'http://localhost:8765'},
                        {'Origin': 'http://testserver'}, {'Sec-Fetch-Site': 'same-origin'}]:
            with self.subTest(headers=headers):
                self.assertEqual((await self.client.get('/api/jobs', headers=headers)).status_code, 200)

    async def test_security_headers_and_removed_token_routes(self):
        response = await self.client.get('/api/health')
        self.assertIn("default-src 'self'", response.headers['content-security-policy'])
        self.assertEqual(response.headers['x-content-type-options'], 'nosniff')
        self.assertEqual(response.headers['referrer-policy'], 'no-referrer')
        self.assertNotIn('access-control-allow-origin', response.headers)
        for path in ['/api/browser/key', '/api/browser/extension/info']:
            self.assertEqual((await self.client.get(path)).status_code, 404)
        self.assertFalse((self.data / 'browser-token').exists())


class SettingsTests(IsolatedApp):
    async def test_defaults_match_contract(self):
        settings = (await self.client.get('/api/settings')).json()
        self.assertEqual(settings['transcribe'], {'model': 'small', 'language': 'tr',
                                                  'transcription_profile': 'lecture', 'hotwords': ''})
        self.assertEqual(settings['download'], {'connections': 8, 'max_concurrent': 3, 'media_kind': 'video',
                                                'audio_format': 'auto', 'video_format': 'mp4', 'video_height': 0,
                                                'speed_limit_kbps': 0, 'sort_into_folders': False, 'folder': '',
                                                'notify_on_complete': True, 'scan_with_clamav': False,
                                                'monitor_clipboard': True, 'ask_folder': True, 'last_folder': '',
                                                'save_transcript': False, 'save_audio_too': False,
                                                'whisper_fallback': True, 'youtube_browser': 'none',
                                                'youtube_auto_pace': True, 'youtube_delay': 0, 'skip_downloaded': True, 'list_subfolder': True,
                                                'list_numbered': True, 'filename_style': 'title',
                                                'embed_metadata': True, 'embed_cover': False,
                                                'sponsorblock': 'off'})
        self.assertEqual(settings['capture'], {'enabled': True, 'min_size_mb': 1,
                                               'skip_extensions': ['html', 'htm', 'php', 'json', 'xml', 'txt']})
        self.assertEqual(settings['ui'], {'theme': 'dark', 'last_view': 'downloads',
                                          'show_progress_window': True, 'close_window_on_complete': False})
        self.assertEqual(settings['scheduler'], {'enabled': False, 'start_time': '', 'stop_time': '',
                                                 'days': [0, 1, 2, 3, 4, 5, 6], 'after_done': 'none'})

    async def test_partial_update_deep_merges_and_persists(self):
        response = await self.client.put('/api/settings', json={'transcribe': {'model': 'medium'},
                                                               'download': {'connections': 16}})
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(body['transcribe']['model'], 'medium')
        self.assertEqual(body['transcribe']['language'], 'tr')
        self.assertEqual(body['download']['connections'], 16)
        self.assertEqual(body['download']['max_concurrent'], 3)
        stored = json.loads((self.data / 'settings.json').read_text())
        self.assertEqual(stored['transcribe']['model'], 'medium')
        if os.name != 'nt':
            self.assertEqual((self.data / 'settings.json').stat().st_mode & 0o777, 0o600)
        # A fresh store (as after a restart) reads the same values.
        from app.settings import SettingsStore
        self.assertEqual(SettingsStore(self.data / 'settings.json').get()['transcribe']['model'], 'medium')

    async def test_invalid_updates_are_rejected_without_changes(self):
        for patch_body in [{'transcribe': {'model': 'huge'}}, {'download': {'connections': 17}},
                           {'download': {'connections': True}}, {'download': {'max_concurrent': 0}},
                           {'download': {'audio_format': 'aac'}}, {'capture': {'skip_extensions': 'html'}},
                           {'capture': {'skip_extensions': ['../x']}}, {'ui': {'last_view': 'admin'}},
                           {'transcribe': 'medium'}, ['not', 'an', 'object']]:
            with self.subTest(patch=patch_body):
                response = await self.client.put('/api/settings', json=patch_body)
                self.assertEqual(response.status_code, 422, response.text)
        self.assertEqual((await self.client.get('/api/settings')).json()['transcribe']['model'], 'small')

    async def test_corrupt_settings_file_falls_back_per_field(self):
        from app.settings import SettingsStore
        path = self.data / 'alt-settings.json'
        path.write_text(json.dumps({'transcribe': {'model': 'turbo', 'language': 'xx'},
                                    'download': {'connections': 99}}))
        values = SettingsStore(path).get()
        self.assertEqual(values['transcribe']['model'], 'turbo')
        self.assertEqual(values['transcribe']['language'], 'tr')
        self.assertEqual(values['download']['connections'], 8)
        path.write_text('{broken')
        self.assertEqual(SettingsStore(path).get()['transcribe']['model'], 'small')

    async def test_transcribe_uses_last_settings_and_hides_headers(self):
        await self.client.put('/api/settings', json={'transcribe': {'model': 'medium', 'language': 'auto',
                                                                    'hotwords': 'entropi'}})
        with patch.object(jobs_api.desktop, 'open_app_window') as opening:
            response = await self.client.post('/api/transcribe', headers={'Origin': EXTENSION_ORIGIN}, json={
                'url': 'https://cdn.example.org/lesson.m3u8', 'page_url': 'https://example.org/course',
                'title': 'Tarayıcıdan ders', 'open_app': True,
                'headers': {'cookie': 'session=secret', 'user_agent': 'UA/1', 'referer': 'https://example.org/'}})
            for _ in range(50):
                if opening.called:
                    break
                await asyncio.sleep(0.01)
        self.assertEqual(response.status_code, 201, response.text)
        body = response.json()
        self.assertEqual(body['settings_used'], {'model': 'medium', 'language': 'auto',
                                                 'transcription_profile': 'lecture', 'hotwords': 'entropi'})
        job = body['job']
        self.assertEqual(job['title'], 'Tarayıcıdan ders')
        self.assertEqual(job['options']['model'], 'medium')
        self.assertNotIn('secret', json.dumps(body))
        self.assertNotIn('headers', job)
        self.assertNotIn('url', job)
        opening.assert_called_once_with(job=job['id'], view=None)
        saved = self.store.get(job['id'])
        self.assertEqual(saved['headers']['cookie'], 'session=secret')
        self.assertEqual(saved['options']['source_page'], 'https://example.org/course')
        listed = (await self.client.get('/api/jobs')).json()
        self.assertNotIn('secret', json.dumps(listed))
        self.assertNotIn('secret', (await self.client.get(f"/api/jobs/{job['id']}")).text)

    async def test_jobs_without_options_use_settings_but_explicit_options_win(self):
        await self.client.put('/api/settings', json={'transcribe': {'model': 'large-v3', 'transcription_profile': 'verbatim'}})
        default = (await self.client.post('/api/jobs/url', json={'url': 'https://example.org/a.mp4'})).json()
        self.assertEqual(default['options']['model'], 'large-v3')
        self.assertEqual(default['options']['transcription_profile'], 'verbatim')
        explicit = (await self.client.post('/api/jobs/url', json={'url': 'https://example.org/a.mp4',
                                                                   'options': {'model': 'tiny'}})).json()
        self.assertEqual(explicit['options']['model'], 'tiny')
        self.assertEqual(explicit['options']['transcription_profile'], 'verbatim')
        uploaded = (await self.client.post('/api/jobs/file', files={'file': ('a.wav', b'abc')})).json()
        self.assertEqual(uploaded['options']['model'], 'large-v3')

    async def test_transcribe_rejects_bad_input(self):
        for body in [{'url': 'file:///etc/passwd'}, {'url': 'https://example.org/a', 'page_url': 'javascript:x'},
                     {'url': 'https://example.org/a', 'headers': {'cookie': 'a\r\nX: y'}}]:
            with self.subTest(body=body):
                self.assertEqual((await self.client.post('/api/transcribe', json=body)).status_code, 422)


class SystemEndpointTests(IsolatedApp):
    async def test_extension_info_and_zip(self):
        response = await self.client.get('/api/extension/info')
        self.assertEqual(response.status_code, 200)
        info = response.json()
        self.assertEqual(info['version'], VERSION)
        self.assertEqual(info['folder'], str(ROOT / 'browser-extension'))
        self.assertEqual(info['download_url'], '/api/extension/download')
        downloaded = await self.client.get(info['download_url'])
        self.assertEqual(downloaded.headers['content-type'], 'application/zip')
        with zipfile.ZipFile(io.BytesIO(downloaded.content)) as archive:
            names = archive.namelist()
            manifest = json.loads(archive.read('browser-extension/manifest.json'))
        self.assertEqual(manifest['manifest_version'], 3)
        self.assertTrue(all(name.startswith('browser-extension/') for name in names))
        self.assertFalse(any('/tests/' in name or '..' in name for name in names))
        expected = {'browser-extension/' + p.relative_to(ROOT / 'browser-extension').as_posix()
                    for p in (ROOT / 'browser-extension').rglob('*')
                    if p.is_file() and 'tests' not in p.relative_to(ROOT / 'browser-extension').parts
                    and not any(part.startswith('.') for part in p.relative_to(ROOT / 'browser-extension').parts)}
        self.assertEqual(set(names), expected)
        forbidden = await self.client.get('/api/extension/info', headers={'Origin': 'https://evil.example'})
        self.assertEqual(forbidden.status_code, 403)

    async def test_open_browser_picks_first_installed_and_scheme(self):
        from app import desktop
        installed = {'google-chrome-stable': '/usr/bin/google-chrome-stable', 'brave-browser': '/usr/bin/brave-browser'}
        with patch.object(desktop.shutil, 'which', side_effect=installed.get), \
                patch.object(desktop.os, 'name', 'posix'), \
                patch.object(desktop.Path, 'exists', return_value=False), \
                patch.object(desktop, '_detached_popen') as spawn:
            result = (await self.client.post('/api/extension/open-browser', json={})).json()
            self.assertEqual(result['browser'], 'brave')
            self.assertTrue(result['opened'])
            self.assertEqual(spawn.call_args.args[0], ['/usr/bin/brave-browser', 'brave://extensions'])
            self.assertEqual(result['folder'], str(ROOT / 'browser-extension'))
            chrome = (await self.client.post('/api/extension/open-browser', json={'browser': 'chrome'})).json()
            self.assertEqual(chrome['browser'], 'chrome')
            self.assertEqual(spawn.call_args.args[0], ['/usr/bin/google-chrome-stable', 'chrome://extensions'])
        with patch.object(desktop.shutil, 'which', side_effect={'microsoft-edge': '/usr/bin/microsoft-edge'}.get), \
                patch.object(desktop.Path, 'exists', return_value=False), \
                patch.object(desktop, '_detached_popen') as spawn:
            edge = (await self.client.post('/api/extension/open-browser')).json()
            self.assertEqual(spawn.call_args.args[0], ['/usr/bin/microsoft-edge', 'edge://extensions'])
            self.assertEqual(edge['browser'], 'edge')
        with patch.object(desktop.shutil, 'which', return_value=None), \
                patch.object(desktop.Path, 'exists', return_value=False), \
                patch.object(desktop, '_detached_popen') as spawn:
            none = (await self.client.post('/api/extension/open-browser')).json()
            self.assertEqual(none['opened'], False)
            spawn.assert_not_called()
        bad = await self.client.post('/api/extension/open-browser', json={'browser': 'evil; rm'})
        self.assertEqual(bad.status_code, 422)

    async def test_app_open_passes_job_and_view(self):
        from app import desktop
        with patch.object(desktop, 'open_app_window', return_value=True) as opening:
            response = await self.client.post('/api/app/open', json={'view': 'downloads'},
                                              headers={'Origin': EXTENSION_ORIGIN})
            self.assertEqual(response.json(), {'opened': True})
            opening.assert_called_with(None, 'downloads')
            job = '0b6f5a2e-5f41-4a8c-9b6c-1b2f3c4d5e6f'
            await self.client.post('/api/app/open', json={'job': job})
            opening.assert_called_with(job, None)
            self.assertEqual((await self.client.post('/api/app/open', json={'job': '../x'})).status_code, 422)
            self.assertEqual((await self.client.post('/api/app/open', json={'view': 'evil'})).status_code, 422)


class JobAPITests(IsolatedApp):
    async def test_upload_validation_and_cancel(self):
        client = self.client
        self.assertEqual((await client.post('/api/jobs/file', files={'file': ('script.exe', b'x')})).status_code, 415)
        self.assertEqual((await client.post('/api/jobs/file', files={'file': ('empty.mp3', b'')})).status_code, 422)
        self.assertEqual((await client.post('/api/jobs/file', files={'file': ('x.wav', b'abc')},
                                            data={'options': '{broken'})).status_code, 422)
        job = (await client.post('/api/jobs/file', files={'file': ('../test.wav', b'abc')})).json()
        self.assertEqual(job['title'], 'test')
        self.assertNotIn('source_path', job)
        self.assertEqual((await client.delete('/api/jobs/' + job['id'])).status_code, 409)
        self.assertEqual((await client.post('/api/jobs/' + job['id'] + '/cancel')).json()['status'], 'cancelled')
        self.assertEqual((await client.delete('/api/jobs/' + job['id'])).status_code, 200)
        self.assertEqual((await client.get('/api/jobs/' + job['id'])).status_code, 404)

    async def test_url_options_and_non_http_rejection(self):
        for url in ['file:///etc/passwd', 'javascript:alert(1)', 'https://user:pass@example.org/video',
                    'https://example.org:broken/video']:
            self.assertEqual((await self.client.post('/api/jobs/url', json={'url': url})).status_code, 422)
        self.assertEqual((await self.client.post('/api/jobs/url', json={
            'url': 'https://example.org/x.mp4', 'options': {'model': 'invented'}})).status_code, 422)
        self.assertEqual((await self.client.post('/api/jobs/url', json={
            'url': 'https://example.org/video', 'options': {'source_page': 'file:///etc/passwd'}})).status_code, 422)
        response = await self.client.post('/api/jobs/url', json={'url': 'https://example.org/x.mp4'})
        self.assertEqual(response.status_code, 201)
        self.assertNotIn('url', response.json())

    async def test_edit_export_and_reload(self):
        id = await self.completed()
        client = self.client
        self.assertIn('00:00:01,250 --> 00:00:04,500', (await client.get(f'/api/jobs/{id}/export?format=srt')).text)
        self.assertTrue((await client.get(f'/api/jobs/{id}/export?format=vtt')).text.startswith('WEBVTT'))
        self.assertEqual((await client.get(f'/api/jobs/{id}/export?format=json')).json()['id'], id)
        self.assertEqual((await client.get(f'/api/jobs/{id}/export?format=bad')).status_code, 422)
        self.assertEqual((await client.patch(f'/api/jobs/{id}', json={'segments': []})).status_code, 422)
        response = await client.patch(f'/api/jobs/{id}', json={'title': 'Yeni başlık',
                                                               'segments': [{'text': 'Düzeltilmiş metin.', 'start': 999}]})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['segments'][0]['start'], 1.25)
        self.assertIn('Düzeltilmiş metin.', (await client.get(f'/api/jobs/{id}/export?format=txt')).text)
        reloaded = Store(self.data / 'jobs')
        self.assertEqual(reloaded.get(id)['title'], 'Yeni başlık')
        self.assertEqual(reloaded.get(id)['text'], 'Düzeltilmiş metin.')
        if os.name != 'nt':
            self.assertEqual((self.data / 'jobs' / id / 'job.json').stat().st_mode & 0o777, 0o600)

    async def test_interrupted_job_recovers_as_failed(self):
        job = (await self.client.post('/api/jobs/url', json={'url': 'https://example.org/video.mp4'})).json()
        self.assertEqual(Store(self.data / 'jobs').get(job['id'])['status'], 'failed')

    async def test_subtitle_rounding_carries_minutes(self):
        self.assertEqual(jobs_api.timestamp(59.9999), '00:01:00,000')
        self.assertEqual(jobs_api.timestamp(3600.123, '.'), '01:00:00.123')

    async def test_media_endpoint_requires_prepared_audio(self):
        id = await self.completed()
        self.assertEqual((await self.client.get(f'/api/jobs/{id}/media')).status_code, 404)
        (self.store.directory(id) / 'audio.wav').write_bytes(b'RIFF')
        response = await self.client.get(f'/api/jobs/{id}/media')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers['content-type'], 'audio/wav')

    async def test_download_options_and_source_path_safety(self):
        response = await self.client.post('/api/jobs/url', json={
            'url': 'https://example.org/video',
            'options': {'action': 'download', 'download_kind': 'video', 'browser': 'brave-origin'}})
        self.assertEqual(response.status_code, 201)
        id = response.json()['id']
        self.assertEqual(response.json()['options']['action'], 'download')
        self.assertEqual((await self.client.get(f'/api/jobs/{id}/download')).status_code, 404)
        self.store.update(id, status='completed', source_filename='../outside.mp4', media_download_available=True)
        self.assertEqual((await self.client.get(f'/api/jobs/{id}/download')).status_code, 404)
        (self.store.directory(id) / 'source.mp4').write_bytes(b'media-test')
        self.store.update(id, source_filename='source.mp4')
        result = await self.client.get(f'/api/jobs/{id}/download')
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.content, b'media-test')
        self.assertIn('attachment', result.headers['content-disposition'])
        self.assertEqual((await self.client.post('/api/jobs/file', files={'file': ('test.mp4', b'x')},
                                                 data={'options': '{"action":"download"}'})).status_code, 422)

    async def test_inspection_queue_is_hidden(self):
        response = await self.client.post('/api/media/inspect', json={'url': 'https://example.org/a',
                                                                      'options': {'audio_format': 'opus'}})
        self.assertEqual(response.status_code, 201, response.text)
        job = response.json()
        self.assertEqual(job['options']['action'], 'inspect')
        self.assertTrue(job['hidden'])
        self.assertEqual((await self.client.get('/api/jobs')).json(), [])
        self.assertEqual(self.store.inspect_queue.get_nowait(), job['id'])
        self.store.inspect_queue.task_done()

    async def test_download_job_finishes_in_downloads_and_preserves_source(self):
        job = (await self.client.post('/api/jobs/url', json={'url': 'https://example.org/media',
                                                             'options': {'action': 'download'}})).json()
        store = self.store
        source = store.directory(job['id']) / 'source.opus'
        source.write_bytes(b'audio fixture')
        self.downloads.mkdir()
        (self.downloads / 'example.org.opus').write_bytes(b'existing')

        def perform(*args):
            store.stopping.set()
            return {'source_filename': 'source.opus', 'media_download_available': True, 'segments': [], 'text': ''}

        with patch('app.engine.run_job', side_effect=perform):
            store.work()
        result = store.get(job['id'])
        self.assertEqual(result['status'], 'completed')
        self.assertTrue(result['saved_to_downloads'])
        self.assertEqual(result['saved_filename'], 'example.org (1).opus')
        saved = self.downloads / result['saved_filename']
        self.assertEqual(saved.read_bytes(), b'audio fixture')
        self.assertEqual((self.downloads / 'example.org.opus').read_bytes(), b'existing')
        saved.write_bytes(b'edited copy')
        self.assertEqual(source.read_bytes(), b'audio fixture')

    async def test_retry_failed_upload_preserves_original_and_options(self):
        payload = b'original media must stay byte-for-byte intact'
        options = {'model': 'medium', 'language': 'tr', 'hotwords': 'termodinamik, entropi'}
        response = await self.client.post('/api/jobs/file', files={'file': ('ders.wav', payload)},
                                          data={'options': json.dumps(options)})
        self.assertEqual(response.status_code, 201)
        id = response.json()['id']
        store = self.store
        before = store.get(id)
        source = Path(before['source_path'])
        self.drain_pending()
        store.events[id].set()
        store.update(id, status='failed', error='Temporary model transfer failure', progress=25)
        response = await self.client.post(f'/api/jobs/{id}/retry')
        self.assertEqual(response.status_code, 200, response.text)
        retried = response.json()
        self.assertEqual(retried['status'], 'queued')
        self.assertIsNone(retried['error'])
        self.assertEqual(source.read_bytes(), payload)
        self.assertEqual(store.get(id)['options'], before['options'])
        self.assertFalse(store.events[id].is_set())
        self.assertEqual(store.queue.get_nowait(), id)
        store.queue.task_done()
        self.assertNotIn('source_path', retried)
        self.assertNotIn('resume_source_path', retried)

    async def test_retry_downloaded_url_reuses_saved_source_marker(self):
        response = await self.client.post('/api/jobs/url', json={
            'url': 'https://example.org/lesson.mp4', 'options': {'action': 'both', 'download_kind': 'audio'}})
        id = response.json()['id']
        source = self.store.directory(id) / 'source.opus'
        source.write_bytes(b'complete downloaded media')
        self.drain_pending()
        self.store.update(id, status='failed', source_filename=source.name, media_download_available=True)
        retried = await self.client.post(f'/api/jobs/{id}/retry')
        self.assertEqual(retried.status_code, 200, retried.text)
        self.assertEqual(Path(self.store.get(id)['resume_source_path']).resolve(), source.resolve())
        self.assertNotIn('url', retried.json())

    async def test_retry_rejects_active_and_completed_jobs(self):
        id = (await self.client.post('/api/jobs/url', json={'url': 'https://example.org/lecture'})).json()['id']
        for status in ['queued', 'downloading', 'waiting_network', 'loading_model', 'transcribing', 'completed']:
            with self.subTest(status=status):
                self.store.update(id, status=status)
                self.assertEqual((await self.client.post(f'/api/jobs/{id}/retry')).status_code, 409)

    async def test_retry_missing_upload_fails_but_url_can_download_again(self):
        id = (await self.client.post('/api/jobs/file', files={'file': ('lost.mp3', b'original')})).json()['id']
        Path(self.store.get(id)['source_path']).unlink()
        self.store.update(id, status='failed', error='interrupted')
        self.assertEqual((await self.client.post(f'/api/jobs/{id}/retry')).status_code, 404)
        url_id = (await self.client.post('/api/jobs/url', json={'url': 'https://example.org/recording'})).json()['id']
        self.store.update(url_id, status='cancelled')
        retried = await self.client.post(f'/api/jobs/{url_id}/retry')
        self.assertEqual(retried.status_code, 200, retried.text)
        self.assertFalse(self.store.get(url_id).get('resume_source_path'))

    async def test_retry_never_reuses_paths_outside_job_directory(self):
        id = (await self.client.post('/api/jobs/file', files={'file': ('original.mp3', b'original')})).json()['id']
        Path(self.store.get(id)['source_path']).unlink()
        outside = self.data / 'outside.mp3'
        outside.write_bytes(b'must not become job source')
        self.store.update(id, status='failed', source_path=str(outside), source_filename='../outside.mp3')
        self.assertEqual((await self.client.post(f'/api/jobs/{id}/retry')).status_code, 404)
        self.assertEqual(outside.read_bytes(), b'must not become job source')

    async def test_waiting_network_is_cancellable_and_restart_preserves_saved_work(self):
        id = (await self.client.post('/api/jobs/url', json={'url': 'https://example.org/recording'})).json()['id']
        source = self.store.directory(id) / 'source.opus'
        source.write_bytes(b'already downloaded source')
        segments = [{'id': 0, 'start': 0.0, 'end': 1.0, 'text': 'Kaydedilmiş bölüm.'}]
        self.store.update(id, status='waiting_network', source_filename=source.name, segments=segments)
        cancelled = await self.client.post(f'/api/jobs/{id}/cancel')
        self.assertEqual(cancelled.status_code, 200)
        self.assertTrue(self.store.events[id].is_set())
        reloaded = Store(self.data / 'jobs')
        self.assertEqual(reloaded.get(id)['status'], 'failed')
        self.assertEqual(reloaded.get(id)['segments'], segments)
        self.assertEqual(source.read_bytes(), b'already downloaded source')

    async def test_cancelled_queued_job_retry_runs_once(self):
        id = (await self.client.post('/api/jobs/url', json={'url': 'https://example.org/recording'})).json()['id']
        self.assertEqual((await self.client.post(f'/api/jobs/{id}/cancel')).json()['status'], 'cancelled')
        self.assertEqual((await self.client.post(f'/api/jobs/{id}/retry')).status_code, 200)
        calls = []

        def perform(job, directory, update, cancelled):
            calls.append(job['id'])
            return {'segments': [], 'text': '', 'duration': 0, 'language': 'tr'}

        store = self.store
        with patch('app.engine.run_job', side_effect=perform):
            worker = threading.Thread(target=store.work, daemon=True)
            worker.start()
            drained = threading.Event()
            threading.Thread(target=lambda: (store.queue.join(), drained.set()), daemon=True).start()
            for _ in range(200):
                if drained.is_set():
                    break
                await asyncio.sleep(0.01)
            store.stopping.set()
            worker.join(timeout=1)
        self.assertTrue(drained.is_set(), 'Worker did not drain pending queue')
        self.assertEqual(calls, [id], 'Retry must not execute stale queued entries a second time')


if __name__ == '__main__':
    unittest.main()
