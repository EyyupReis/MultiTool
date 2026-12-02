"""Download manager lifecycle and /api/downloads endpoints against local servers."""
import asyncio
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from app.downloads import DownloadConflict, DownloadManager, DownloadNotFound
from app.downloads import media_task
from app.downloads.media_task import MediaResult, detect_direct
from app.identity import EXTENSION_ORIGIN
from app import network
from app.network import Candidate, NetworkMonitor
from app.settings import SettingsError, SettingsStore
from tests.http_fixture import FileServer, ForwardProxy, fake_url
from tests.test_api import IsolatedApp

PAYLOAD = os.urandom(1024 * 1024 + 777)


def wait_until(predicate, timeout=10.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return False


class ManagerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        base = Path(self.temp.name)
        self.target = base / 'Downloads'
        self.settings = SettingsStore(base / 'settings.json')
        self.managers = []

    def manager(self, **kwargs):
        kwargs.setdefault('min_split', 32 * 1024)
        kwargs.setdefault('notifier', lambda title, body: None)
        manager = DownloadManager(Path(self.temp.name) / 'downloads', self.settings, lambda: self.target, **kwargs)
        manager.start()
        self.managers.append(manager)
        self.addCleanup(manager.shutdown)
        return manager

    def status(self, manager, id):
        return manager.get(id)['status']

    def test_file_download_completes_with_collision_safe_name(self):
        self.target.mkdir()
        (self.target / 'ders.bin').write_bytes(b'user file')
        with FileServer(PAYLOAD, disposition='attachment; filename="ders.bin"') as server:
            manager = self.manager()
            record = manager.create(url=server.url, headers={'cookie': 'k=v', 'user_agent': 'UA'}, source='capture')
            self.assertEqual(record['status'], 'queued')
            self.assertNotIn('cookie', json.dumps(record))
            secret = Path(self.temp.name) / 'downloads' / record['id'] / 'secret.json'
            if os.name != 'nt':
                self.assertEqual(secret.stat().st_mode & 0o777, 0o600)
            self.assertTrue(wait_until(lambda: self.status(manager, record['id']) == 'completed'))
            done = manager.get(record['id'])
            self.assertEqual(done['filename'], 'ders (1).bin')
            self.assertEqual(Path(done['saved_path']), self.target / 'ders (1).bin')
            self.assertEqual(Path(done['saved_path']).read_bytes(), PAYLOAD)
            self.assertEqual((self.target / 'ders.bin').read_bytes(), b'user file')
            self.assertEqual(done['downloaded_bytes'], len(PAYLOAD))
            self.assertEqual(done['total_bytes'], len(PAYLOAD))
            self.assertEqual(done['kind'], 'file')
            self.assertEqual(done['source'], 'capture')
            self.assertTrue(done['resumable'])
            self.assertIsNotNone(done['finished_at'])
            self.assertFalse(secret.exists())
            self.assertTrue(all(r['cookie'] == 'k=v' for r in server.requests))
            self.assertEqual(set(done), {'id', 'url', 'page_url', 'filename', 'kind', 'category', 'status',
                                         'total_bytes', 'downloaded_bytes', 'speed_bps', 'eta_seconds',
                                         'connections', 'active_connections', 'resumable', 'segments', 'media',
                                         'error', 'message', 'saved_path', 'created_at', 'updated_at',
                                         'finished_at', 'source', 'target_dir',
                                         # v3.1 (docs/ARCHITECTURE.md §2)
                                         'speed_limit_kbps', 'in_queue', 'queue_position', 'route_label',
                                         'started_at', 'elapsed_seconds', 'average_speed_bps', 'fragments',
                                         'checksum', 'scan',
                                         # v3.2
                                         'awaiting_folder', 'extra_files', 'group', 'transcript_job', 'waiting_for'})
            self.assertIsNotNone(done['started_at'])
            self.assertGreater(done['elapsed_seconds'], 0)
            self.assertGreater(done['average_speed_bps'], 0)
            self.assertIsNone(done['queue_position'], 'finished downloads leave the queue')
            self.assertFalse(done['in_queue'])
            self.assertEqual(Path(record['target_dir']), self.target)
            self.assertEqual(Path(done['target_dir']), self.target)

    def test_pause_resume_cancel_retry_delete_clear(self):
        with FileServer(PAYLOAD, chunk=16 * 1024, delay=0.1) as server:
            manager = self.manager()
            id = manager.create(url=server.url, connections=4)['id']
            self.assertTrue(wait_until(lambda: manager.get(id)['downloaded_bytes'] > 0))
            paused = manager.pause(id)
            self.assertEqual(paused['status'], 'paused')
            self.assertTrue(wait_until(lambda: id not in manager.tasks))
            partial = manager.get(id)['downloaded_bytes']
            self.assertTrue((manager.directory(id) / 'download.mtstate').exists())
            self.assertEqual(self.status(manager, id), 'paused')
            server.delay = 0
            self.assertEqual(manager.resume(id)['status'], 'queued')
            self.assertTrue(wait_until(lambda: self.status(manager, id) == 'completed'))
            self.assertGreater(partial, 0)
            self.assertEqual(Path(manager.get(id)['saved_path']).read_bytes(), PAYLOAD)
            with self.assertRaises(DownloadConflict):
                manager.resume(id)
            with self.assertRaises(DownloadConflict):
                manager.cancel(id)

            server.delay = 0.1
            second = manager.create(url=server.url, filename='ikinci.bin')['id']
            self.assertTrue(wait_until(lambda: manager.get(second)['downloaded_bytes'] > 0))
            self.assertEqual(manager.cancel(second)['status'], 'cancelled')
            self.assertTrue(wait_until(lambda: second not in manager.tasks))
            self.assertEqual(self.status(manager, second), 'cancelled')
            self.assertFalse((manager.directory(second) / 'download.mtpart').exists())
            server.delay = 0
            self.assertEqual(manager.retry(second)['status'], 'queued')
            self.assertTrue(wait_until(lambda: self.status(manager, second) == 'completed'))
            self.assertEqual(manager.get(second)['filename'], 'ikinci.bin')

            saved = Path(manager.get(second)['saved_path'])
            self.assertEqual(manager.delete(second, delete_file=True), {'deleted': True, 'file_deleted': True})
            self.assertFalse(saved.exists())
            self.assertFalse(manager.directory(second).exists())
            with self.assertRaises(DownloadNotFound):
                manager.get(second)
            kept = Path(manager.get(id)['saved_path'])
            self.assertEqual(manager.clear(), {'removed': 1})
            self.assertEqual(manager.list(), [])
            self.assertTrue(kept.exists())

    def test_restart_turns_running_into_paused_and_resumes(self):
        with FileServer(PAYLOAD, chunk=16 * 1024, delay=0.03) as server:
            first = self.manager()
            id = first.create(url=server.url, connections=3)['id']
            self.assertTrue(wait_until(lambda: first.get(id)['downloaded_bytes'] > 100_000))
            first.shutdown()
            self.assertEqual(self.status(first, id), 'paused')
            # Simulate a crash snapshot as well: the record says "downloading".
            record_path = first.directory(id) / 'record.json'
            record = json.loads(record_path.read_text())
            record['status'] = 'downloading'
            record_path.write_text(json.dumps(record))
            server.delay = 0
            before = len(server.requests)
            second = self.manager()
            loaded = second.get(id)
            self.assertEqual(loaded['status'], 'paused')
            self.assertIn('devam', loaded['message'])
            second.resume(id)
            self.assertTrue(wait_until(lambda: self.status(second, id) == 'completed'))
            self.assertEqual(Path(second.get(id)['saved_path']).read_bytes(), PAYLOAD)
            resumed = [r['range'] for r in server.requests[before:] if r['range'] and r['range'] != 'bytes=0-0']
            self.assertTrue(resumed)
            self.assertFalse(any(r.startswith('bytes=0-') for r in resumed))

    def test_max_concurrent_is_respected(self):
        self.settings.update({'download': {'max_concurrent': 1}})
        with FileServer(PAYLOAD, chunk=16 * 1024, delay=0.01) as server:
            manager = self.manager()
            # Distinct URLs: the same URL three times would be one record (duplicate detection).
            ids = [manager.create(url=f'{server.url}?n={n}', connections=2)['id'] for n in range(3)]
            self.assertEqual(len(set(ids)), 3)
            peak = 0
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline:
                states = [self.status(manager, id) for id in ids]
                peak = max(peak, sum(s in {'probing', 'downloading'} for s in states))
                if all(s == 'completed' for s in states):
                    break
                time.sleep(0.01)
            self.assertEqual([self.status(manager, id) for id in ids], ['completed'] * 3)
            self.assertEqual(peak, 1)

    def test_sort_into_category_folders(self):
        self.settings.update({'download': {'sort_into_folders': True}})
        with FileServer(PAYLOAD[:5000], content_type='application/zip') as server:
            manager = self.manager()
            id = manager.create(url=server.base() + '/arsiv.zip')['id']
            self.assertTrue(wait_until(lambda: self.status(manager, id) == 'completed'))
            record = manager.get(id)
            self.assertEqual(record['category'], 'archive')
            self.assertEqual(Path(record['saved_path']), self.target / 'MultiTool' / 'Arşivler' / 'arsiv.zip')

    def test_download_folder_setting_and_target_dir(self):
        custom = Path(self.temp.name) / 'Yeni klasör' / 'İndirmeler'
        with self.assertRaises(SettingsError):
            self.settings.update({'download': {'folder': 'göreli/yol'}})
        with self.assertRaises(SettingsError):
            self.settings.update({'download': {'folder': 5}})
        self.assertEqual(self.settings.update({'download': {'folder': str(custom)}})['download']['folder'],
                         str(custom))
        self.assertTrue(custom.is_dir(), 'the folder is created when missing')
        with FileServer(PAYLOAD[:5000], content_type='application/zip') as server:
            manager = self.manager()
            record = manager.create(url=server.base() + '/arsiv.zip')
            self.assertEqual(Path(record['target_dir']), custom)
            self.assertTrue(wait_until(lambda: self.status(manager, record['id']) == 'completed'))
            done = manager.get(record['id'])
            self.assertEqual(Path(done['saved_path']), custom / 'arsiv.zip')
            self.assertEqual(Path(done['target_dir']), custom)
        self.settings.update({'download': {'folder': ''}})
        self.assertEqual(manager.download_folder(), self.target)
        home = SettingsStore(Path(self.temp.name) / 'other.json')
        with patch.dict(os.environ, {'HOME': self.temp.name}):
            value = home.update({'download': {'folder': '~/MT'}})['download']['folder']
        self.assertEqual(value, str(Path(self.temp.name) / 'MT'))

    def test_downloading_message_names_the_target_folder(self):
        with FileServer(PAYLOAD, chunk=16 * 1024, delay=0.05) as server:
            manager = self.manager()
            id = manager.create(url=server.url, connections=2)['id']
            self.assertTrue(wait_until(lambda: self.status(manager, id) == 'downloading'))
            self.assertEqual(manager.get(id)['message'],
                             f'İndiriliyor… Tamamlanınca {self.target.name} klasörüne kaydedilecek.')
            manager.cancel(id)

    def test_network_failure_is_auto_resumed_when_the_route_returns(self):
        with FileServer(PAYLOAD) as server, ForwardProxy(server.httpd.server_address[1]) as vpn:
            vpn.enabled = False
            monitor = NetworkMonitor(candidates=lambda: [Candidate(vpn.url, 'system')], signature=lambda ports: (),
                                     probe=lambda c: vpn.enabled, failure_recheck=0, offline_ttl=0.05)
            previous = network.set_monitor(monitor)
            self.addCleanup(network.set_monitor, previous)
            manager = self.manager(stall_timeout=1.0, network_watch_interval=0.1)
            id = manager.create(url=fake_url(server), mode='file')['id']
            self.assertTrue(wait_until(lambda: self.status(manager, id) == 'failed', timeout=15))
            failed = manager.get(id)
            self.assertIn('dakikadır', failed['error'])
            self.assertIn('otomatik', failed['message'])
            time.sleep(0.4)
            self.assertEqual(self.status(manager, id), 'failed', 'no resume while still offline')
            vpn.enabled = True  # VPN switched on: the watcher re-queues it
            self.assertTrue(wait_until(lambda: self.status(manager, id) == 'completed', timeout=15))
            self.assertEqual(Path(manager.get(id)['saved_path']).read_bytes(), PAYLOAD)

    def test_http_error_marks_failed_and_retry_works(self):
        with FileServer(PAYLOAD[:5000]) as server:
            server.fail_statuses = [403]
            manager = self.manager()
            id = manager.create(url=server.url, mode='file')['id']
            self.assertTrue(wait_until(lambda: self.status(manager, id) == 'failed'))
            self.assertIn('403', manager.get(id)['error'])
            manager.retry(id)
            self.assertTrue(wait_until(lambda: self.status(manager, id) == 'completed'))

    def test_auto_mode_routes_pages_to_media_task(self):
        with FileServer(b'x') as server:
            server.html_paths.add('/watch')
            manager = self.manager()
            calls = []

            def fake_media(url, page_url, media, connections, headers, work_dir, update, should_stop, **kwargs):
                calls.append((url, media, headers))
                work_dir.mkdir(parents=True, exist_ok=True)
                path = work_dir / 'media.mp4'
                path.write_bytes(b'video')
                update(status='merging', message='birleştiriliyor')
                return MediaResult(path=path, filename='Ders 1.mp4', title='Ders 1', note='')

            with patch('app.downloads.manager.run_media_download', side_effect=fake_media):
                id = manager.create(url=server.base() + '/watch', headers={'referer': 'https://example.org/'})['id']
                self.assertTrue(wait_until(lambda: self.status(manager, id) == 'completed'))
            record = manager.get(id)
            self.assertEqual(record['kind'], 'media')
            self.assertEqual(record['media']['kind'], 'video')
            self.assertEqual(record['media']['video_format'], 'mp4')  # settings.download defaults
            self.assertEqual(record['filename'], 'Ders 1.mp4')
            self.assertEqual(record['category'], 'video')
            self.assertEqual(calls[0][2], {'referer': 'https://example.org/'})
            self.assertFalse((manager.directory(id) / 'media').exists())

    def test_direct_detection(self):
        with FileServer(b'%PDF-1.4', content_type='application/pdf') as server:
            server.html_paths.add('/page')
            self.assertIsNotNone(detect_direct(server.url))
            info = detect_direct(server.base() + '/belge')
            self.assertEqual(info.filename, 'belge.pdf')
            self.assertEqual(info.filesize, 8)
            self.assertIsNone(detect_direct(server.base() + '/page'))
            server.content_type = 'text/html'
            server.disposition = 'attachment; filename="rapor.html"'
            self.assertEqual(detect_direct(server.base() + '/x').filename, 'rapor.html')


class DownloadAPITests(IsolatedApp):
    async def wait_status(self, id, status, timeout=10.0):
        deadline = time.monotonic() + timeout
        record = None
        while time.monotonic() < deadline:
            record = (await self.client.get(f'/api/downloads/{id}')).json()
            if record['status'] == status:
                return record
            await asyncio.sleep(0.05)
        self.fail(f'status {status!r} not reached: {record}')

    async def test_create_list_and_complete_from_extension(self):
        with FileServer(PAYLOAD) as server:
            response = await self.client.post('/api/downloads', headers={'Origin': EXTENSION_ORIGIN}, json={
                'url': server.url, 'filename': 'video.mp4', 'source': 'extension', 'connections': 4,
                'headers': {'cookie': 'sid=gizli', 'user_agent': 'UA', 'referer': 'https://example.org/'}})
            self.assertEqual(response.status_code, 201, response.text)
            self.assertEqual(response.headers['access-control-allow-origin'], EXTENSION_ORIGIN)
            record = response.json()
            self.assertEqual(record['connections'], 4)
            self.assertEqual(record['category'], 'video')
            # v3.2: browser hand-overs wait for a folder; nothing is transferred before that.
            self.assertTrue(record['awaiting_folder'])
            self.assertEqual(record['status'], 'paused')
            await asyncio.sleep(0.3)
            self.assertEqual((await self.client.get(f"/api/downloads/{record['id']}")).json()['downloaded_bytes'], 0)
            # Only a HEAD for the real name / size; no data before a folder is chosen.
            self.assertEqual([r for r in server.requests if r['method'] != 'HEAD'], [])
            chosen = self.downloads / 'Seçilen'
            response = await self.client.post(f"/api/downloads/{record['id']}/folder",
                                              json={'target_dir': str(chosen)})
            self.assertEqual(response.status_code, 200, response.text)
            self.assertFalse(response.json()['awaiting_folder'])
            self.assertEqual(response.json()['target_dir'], str(chosen))
            done = await self.wait_status(record['id'], 'completed')
            self.assertEqual(Path(done['saved_path']), chosen / 'video.mp4')
            settings = (await self.client.get('/api/settings')).json()
            self.assertEqual(settings['download']['last_folder'], str(chosen))
            listing = await self.client.get('/api/downloads')
            self.assertEqual([item['id'] for item in listing.json()], [record['id']])
            self.assertNotIn('gizli', listing.text)
            self.assertNotIn('gizli', (await self.client.get(f"/api/downloads/{record['id']}")).text)

    async def test_actions_and_errors(self):
        with FileServer(PAYLOAD, chunk=16 * 1024, delay=0.03) as server:
            id = (await self.client.post('/api/downloads', json={'url': server.url})).json()['id']
            self.assertEqual((await self.client.post(f'/api/downloads/{id}/pause')).json()['status'], 'paused')
            self.assertEqual((await self.client.post(f'/api/downloads/{id}/resume')).json()['status'], 'queued')
            self.assertEqual((await self.client.post(f'/api/downloads/{id}/cancel')).json()['status'], 'cancelled')
            self.assertEqual((await self.client.post(f'/api/downloads/{id}/resume')).status_code, 409)
            self.assertEqual((await self.client.post(f'/api/downloads/{id}/open')).status_code, 409)
            server.delay = 0
            self.assertEqual((await self.client.post(f'/api/downloads/{id}/retry')).json()['status'], 'queued')
            await self.wait_status(id, 'completed')
            from app import desktop
            with patch.object(desktop, 'open_path') as opening, patch.object(desktop, 'reveal_path') as revealing:
                self.assertEqual((await self.client.post(f'/api/downloads/{id}/open')).json(), {'opened': True})
                self.assertEqual((await self.client.post(f'/api/downloads/{id}/reveal')).json(), {'opened': True})
            opening.assert_called_once()
            revealing.assert_called_once()
            self.assertEqual((await self.client.post('/api/downloads/clear')).json(), {'removed': 1})
            self.assertEqual((await self.client.get(f'/api/downloads/{id}')).status_code, 404)
            self.assertTrue((self.downloads / 'file.bin').exists())
        missing = '00000000-0000-4000-8000-000000000000'
        for method, path in [('get', ''), ('post', '/pause'), ('post', '/resume'), ('post', '/cancel'),
                             ('post', '/retry'), ('delete', '')]:
            response = await getattr(self.client, method)(f'/api/downloads/{missing}{path}')
            self.assertEqual(response.status_code, 404, (method, path))

    async def test_delete_with_file(self):
        with FileServer(PAYLOAD[:2000]) as server:
            id = (await self.client.post('/api/downloads', json={'url': server.url, 'mode': 'file'})).json()['id']
            done = await self.wait_status(id, 'completed')
            response = await self.client.delete(f'/api/downloads/{id}?delete_file=true')
            self.assertEqual(response.json(), {'deleted': True, 'file_deleted': True})
            self.assertFalse(Path(done['saved_path']).exists())

    async def test_invalid_requests(self):
        for body in [{'url': 'file:///etc/passwd'}, {'url': 'https://e.org/a', 'connections': 17},
                     {'url': 'https://e.org/a', 'connections': 0}, {'url': 'https://e.org/a', 'mode': 'shell'},
                     {'url': 'https://e.org/a', 'source': 'web'},
                     {'url': 'https://e.org/a', 'media': {'kind': 'video', 'format_id': 'a/b'}},
                     {'url': 'https://e.org/a', 'media': {'audio_format': 'aac'}},
                     {'url': 'https://e.org/a', 'headers': {'user_agent': 'x\ny'}},
                     {'url': 'https://e.org/a', 'page_url': 'javascript:1'}]:
            with self.subTest(body=body):
                self.assertEqual((await self.client.post('/api/downloads', json=body)).status_code, 422)
        self.assertEqual((await self.client.post('/api/downloads', json={'url': 'https://e.org/a'},
                                                 headers={'Origin': 'https://evil.example'})).status_code, 403)

    async def test_media_request_uses_settings_defaults(self):
        await self.client.put('/api/settings', json={'download': {'media_kind': 'audio', 'audio_format': 'opus',
                                                                  'connections': 5}})
        seen = []

        def idle_media(url, page_url, media, connections, headers, work_dir, update, should_stop, **kwargs):
            seen.append((media, connections))
            while not should_stop():  # behaves like a long download until paused
                time.sleep(0.02)
            raise media_task.DownloadStopped(should_stop())

        with patch('app.downloads.manager.run_media_download', side_effect=idle_media):
            response = await self.client.post('/api/downloads', json={'url': 'https://example.org/watch?v=1',
                                                                      'mode': 'media'})
            record = response.json()
            self.assertEqual(record['kind'], 'media')
            self.assertEqual(record['connections'], 5)
            # v3.1 §1: audio has no format choice; the best original stream is kept (no re-encode).
            self.assertEqual(record['media'], {'kind': 'audio', 'audio_format': 'auto', 'video_format': 'mp4',
                                               'video_height': 0, 'format_id': '', 'subtitles': False,
                                               'also_audio': False, 'whisper_fallback': False})
            await self.wait_status(record['id'], 'downloading')
            await self.client.post(f"/api/downloads/{record['id']}/pause")
            manager = main_manager()
            for _ in range(200):
                if record['id'] not in manager.tasks:
                    break
                await asyncio.sleep(0.02)
        self.assertEqual(seen[0], (record['media'], 5))
        self.assertEqual((await self.client.get(f"/api/downloads/{record['id']}")).json()['status'], 'paused')

    async def test_probe_direct_and_catalog(self):
        with FileServer(PAYLOAD[:4096], disposition="attachment; filename*=UTF-8''not%C4%B1.pdf") as server:
            response = await self.client.post('/api/media/probe', headers={'Origin': EXTENSION_ORIGIN},
                                              json={'url': server.url})
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.json(), {'title': 'notı', 'duration': None, 'direct': True,
                                               'filename': 'notı.pdf', 'filesize': 4096, 'video': [], 'audio': [],
                                               'source_note': '', 'is_list': False, 'playlist_url': None,
                                               'has_captions': False})
            server.html_paths.add('/watch')

            class FakeYDL:
                def __init__(self, config):
                    self.config = config

                def __enter__(self):
                    return self

                def __exit__(self, *exc):
                    return False

                def extract_info(self, url, download, force_generic_extractor):
                    assert download is False
                    assert self.config['http_headers']['Cookie'] == 'sid=1'
                    return {'title': 'Ders', 'duration': 61, 'formats': [
                        {'format_id': 'a1', 'vcodec': 'none', 'acodec': 'opus', 'ext': 'webm', 'abr': 128,
                         'url': 'https://secret.invalid/a'},
                        {'format_id': 'v1', 'vcodec': 'avc1', 'acodec': 'none', 'ext': 'mp4', 'height': 1080,
                         'width': 1920, 'fps': 30, 'filesize': 1000, 'url': 'https://secret.invalid/v'}]}

            with patch('yt_dlp.YoutubeDL', FakeYDL):
                response = await self.client.post('/api/media/probe', json={
                    'url': server.base() + '/watch', 'headers': {'cookie': 'sid=1'}})
            self.assertEqual(response.status_code, 200, response.text)
            catalog = response.json()
            self.assertFalse(catalog['direct'])
            self.assertEqual(catalog['title'], 'Ders')
            self.assertEqual(catalog['duration'], 61)
            self.assertEqual(catalog['video'][0]['height'], 1080)
            for key in ['id', 'ext', 'height', 'width', 'fps', 'codec', 'filesize', 'has_audio']:
                self.assertIn(key, catalog['video'][0])
            for key in ['id', 'ext', 'abr', 'codec', 'filesize', 'contains_video']:
                self.assertIn(key, catalog['audio'][0])
            self.assertNotIn('secret.invalid', response.text)

            class FailingYDL(FakeYDL):
                def extract_info(self, *args, **kwargs):
                    raise RuntimeError('unsupported')

            with patch('yt_dlp.YoutubeDL', FailingYDL):
                response = await self.client.post('/api/media/probe', json={'url': server.base() + '/watch'})
            self.assertEqual(response.status_code, 422)

    async def test_probe_times_out(self):
        from app.api import downloads as downloads_api

        def slow(*args):
            time.sleep(0.5)

        with patch.object(downloads_api, 'PROBE_TIMEOUT', 0.1), patch.object(downloads_api, 'probe_media', slow):
            response = await self.client.post('/api/media/probe', json={'url': 'https://example.org/v'})
        self.assertEqual(response.status_code, 504)


def main_manager():
    from app import main
    return main.app.state.downloads


class MediaTaskConfigTests(unittest.TestCase):
    DASH_ONLY = {
        'id': 'x', 'title': 'Ders', 'extractor': 'youtube', 'extractor_key': 'Youtube',
        'webpage_url': 'https://www.youtube.com/watch?v=x', 'formats': [
            {'format_id': '140', 'url': 'https://rr1.googlevideo.com/a', 'ext': 'm4a', 'vcodec': 'none',
             'acodec': 'mp4a.40.2', 'abr': 129, 'protocol': 'https'},
            {'format_id': '251', 'url': 'https://rr1.googlevideo.com/b', 'ext': 'webm', 'vcodec': 'none',
             'acodec': 'opus', 'abr': 160, 'protocol': 'https'},
            {'format_id': '137', 'url': 'https://rr1.googlevideo.com/c', 'ext': 'mp4', 'vcodec': 'avc1.640028',
             'acodec': 'none', 'height': 1080, 'width': 1920, 'protocol': 'https'},
            {'format_id': '313', 'url': 'https://rr1.googlevideo.com/d', 'ext': 'webm', 'vcodec': 'vp9',
             'acodec': 'none', 'height': 2160, 'width': 3840, 'protocol': 'https'}]}

    def test_probe_config_never_requires_a_progressive_format(self):
        """Regression: inspect mode used format "best", which YouTube (DASH only) never has."""
        from yt_dlp import YoutubeDL
        from app.media import catalog_from_metadata, downloader_options

        resolved = {'url': 'https://www.youtube.com/watch?v=x', 'referer': '', 'kind': 'media'}
        config = downloader_options({'connections': 1}, resolved, video=True, inspect=True, proxy='')
        self.assertNotIn('format', config)
        config.update(quiet=True, simulate=True)
        with YoutubeDL(config) as ydl:
            info = ydl.process_ie_result(json.loads(json.dumps(self.DASH_ONLY)), download=False)
        catalog = catalog_from_metadata(info)
        self.assertEqual([v['height'] for v in catalog['video']], [2160, 1080])
        self.assertEqual(len(catalog['audio']), 2)

    def test_download_selectors_match_dash_only_sources(self):
        """Resolution wins over the container: MP4 must not turn a VP9-only 4K video into 1080p."""
        from app.downloads import ytinfo
        from app.downloads.media_task import ytdlp_config

        url = 'https://www.youtube.com/watch?v=aaaaaaaaaaa'
        cases = [({'video_format': 'mp4', 'video_height': 0}, {'313', '140'}),
                 ({'video_format': 'mp4', 'video_height': 2160}, {'313', '140'}),
                 ({'video_format': 'mp4', 'video_height': 1080}, {'137', '140'}),
                 ({'video_format': 'auto', 'video_height': 0}, {'313', '251'}),
                 ({'video_format': 'webm', 'video_height': 1080}, None),
                 ({'video_format': 'mkv', 'video_height': 720}, None)]
        for options, expected in cases:
            with self.subTest(options=options):
                config, _, _ = ytdlp_config(url, '', {'kind': 'video', **options}, 4, None)
                chosen = ytinfo.select_formats(json.loads(json.dumps(self.DASH_ONLY)), config)
                ids = {part['format_id'] for part in chosen.get('requested_formats') or [chosen]}
                self.assertTrue(ids, 'a DASH-only source must always yield a selection')
                if expected:
                    self.assertEqual(ids, expected)
        config, _, _ = ytdlp_config(url, '', {'kind': 'audio'}, 4, None)
        self.assertEqual(ytinfo.select_formats(json.loads(json.dumps(self.DASH_ONLY)), config)['format_id'], '251')

    def test_quality_is_the_shorter_side_and_silent_videos_work(self):
        from app.downloads import ytinfo
        from app.downloads.media_task import ytdlp_config

        def video(id, width, height, ext='mp4', codec='avc1.64'):
            return {'format_id': id, 'url': f'https://x/{id}', 'ext': ext, 'protocol': 'https', 'vcodec': codec,
                    'acodec': 'none', 'width': width, 'height': height, 'fps': 30}

        def pick(formats, **media):
            info = {'id': 'x', 'title': 't', 'extractor': 'youtube', 'webpage_url': 'https://x', 'formats': formats}
            config, _, _ = ytdlp_config('https://www.youtube.com/shorts/aaaaaaaaaaa', '', {'kind': 'video', **media}, 4, None)
            chosen = ytinfo.select_formats(info, config)
            return [part['format_id'] for part in chosen.get('requested_formats') or [chosen]]
        vertical = [video('s', 608, 1080), video('m', 720, 1280), video('l', 1080, 1920), video('xl', 2160, 3840)]
        self.assertEqual(pick(vertical, video_format='mp4', video_height=1080), ['l'])
        self.assertEqual(pick(vertical, video_format='auto', video_height=720), ['m'])
        self.assertEqual(pick(vertical, video_format='mp4', video_height=0), ['xl'])
        self.assertEqual(pick(vertical, video_format='mp4', video_height=360), ['s'], 'nothing smaller: the smallest')
        # Real cached pages remember yt-dlp's own first choice and offer a ready-made 360p file.
        high, low = video('401', 3840, 2160), video('134', 640, 360)
        sound = {'format_id': '140', 'url': 'https://x/140', 'ext': 'm4a', 'protocol': 'https', 'vcodec': 'none',
                 'acodec': 'mp4a.40.2', 'abr': 128}
        ready = {**video('18', 640, 360), 'acodec': 'mp4a.40.2'}
        for formats, expected in (([ready, low, sound, high], ['134', '140']), ([ready, high], ['18'])):
            for container in ('mp4', 'auto'):
                info = {'id': 'x', 'title': 't', 'extractor': 'youtube', 'webpage_url': 'https://x',
                        'formats': formats, 'requested_formats': [high, sound], 'format_id': '401+140',
                        'height': 2160, 'filesize': 1}
                config, _, _ = ytdlp_config('https://youtu.be/aaaaaaaaaaa', '', {
                    'kind': 'video', 'video_format': container, 'video_height': 360}, 4, None)
                chosen = ytinfo.select_formats(info, config)
                self.assertEqual([f['format_id'] for f in chosen.get('requested_formats') or [chosen]], expected)
                self.assertEqual(chosen.get('filesize'), None)
        eight_k = [video('av1', 7680, 4320, codec='av01.0'), video('vp9', 3840, 2160, 'webm', 'vp9')]
        for container in ('mp4', 'webm', 'mkv', 'auto'):
            self.assertEqual(pick(eight_k, video_format=container, video_height=0), ['av1'], container)

    def test_route_and_downloader_choice(self):
        from app.media import downloader_options

        youtube = {'url': 'https://www.youtube.com/watch?v=x', 'referer': '', 'kind': 'media'}
        other = {'url': 'https://cdn.example.org/ders.mp4', 'referer': '', 'kind': 'media'}
        options = {'connections': 8, 'download_kind': 'video', 'video_format': 'mp4'}
        with patch('app.media.shutil.which', side_effect=lambda name: f'/usr/bin/{name}'):
            config = downloader_options(options, youtube, video=True, proxy='http://127.0.0.1:7897')
            self.assertNotIn('external_downloader', config, 'never aria2c for YouTube / googlevideo')
            self.assertEqual(config['proxy'], 'http://127.0.0.1:7897')
            self.assertEqual(config['concurrent_fragment_downloads'], 8)
            self.assertEqual(config['http_chunk_size'], 10 * 1024 * 1024)
            self.assertEqual(set(config['js_runtimes']), {'deno', 'node', 'bun'})
            config = downloader_options(options, other, video=True, proxy='http://127.0.0.1:7897')
            self.assertIn('--all-proxy=http://127.0.0.1:7897', config['external_downloader_args']['aria2c'])
            direct = downloader_options(options, other, video=True, proxy='')
            self.assertEqual(direct['proxy'], '')
            self.assertIn('--all-proxy=', direct['external_downloader_args']['aria2c'])
            socks = downloader_options(options, other, video=True, proxy='socks5h://127.0.0.1:7897')
            self.assertNotIn('external_downloader', socks, 'aria2c cannot use SOCKS proxies')
        with patch('app.media.shutil.which', return_value=None):
            self.assertNotIn('js_runtimes', downloader_options(options, other, video=True))

    def test_media_download_restarts_child_on_a_new_route(self):
        """Network errors restart the yt-dlp child with the re-resolved route; .part files stay."""
        from app.downloads.media_task import run_media_download

        routes = iter([network.Route('http://127.0.0.1:1', 'VPN A', 'proxy', generation=1),
                       network.Route('http://127.0.0.1:2', 'VPN B', 'proxy', generation=2)])
        current = {'route': next(routes)}
        reported, updates = [], []

        def route_for(url):
            return current['route'], current['route'].proxy

        def report(route):
            reported.append(route)
            current['route'] = next(routes, current['route'])

        with tempfile.TemporaryDirectory() as temp, \
                patch.object(media_task.network, 'route_for', route_for), \
                patch.object(media_task.network, 'report_failure', report):
            result = run_media_download('https://www.youtube.com/watch?v=x', '', {'kind': 'video'}, 4, None,
                                        Path(temp) / 'media', update=lambda **f: updates.append(f),
                                        should_stop=lambda: None, backoff=0.01, worker=fake_media_child)
            self.assertEqual(result.path.read_bytes(), b'http://127.0.0.1:2')
        self.assertEqual([r.label for r in reported], ['VPN A'])
        self.assertTrue(any('Bağlantı kesildi' in (u.get('message') or '') for u in updates))

    def test_media_download_stall_timeout(self):
        from app.downloads.media_task import run_media_download

        route = network.Route('http://127.0.0.1:1', 'VPN', 'proxy', generation=1)
        with tempfile.TemporaryDirectory() as temp, \
                patch.object(media_task.network, 'route_for', lambda url: (route, route.proxy)), \
                patch.object(media_task.network, 'report_failure', lambda r: None):
            with self.assertRaises(media_task.DownloadFailed) as failed:
                run_media_download('https://www.youtube.com/watch?v=x', '', {'kind': 'video'}, 4, None,
                                   Path(temp) / 'media', update=lambda **f: None, should_stop=lambda: None,
                                   stall_timeout=0.5, backoff=0.05, worker=always_offline_child)
        self.assertTrue(failed.exception.network)
        self.assertFalse(failed.exception.permanent)

    def test_headers_and_options_reach_ytdlp(self):
        config, attempts, _ = media_task.ytdlp_config(
            'https://example.org/watch', 'https://example.org/course',
            {'kind': 'video', 'video_format': 'mp4', 'video_height': 720, 'audio_format': 'auto', 'format_id': ''},
            12, {'cookie': 'a=b', 'user_agent': 'UA/2', 'referer': 'https://example.org/r'})
        self.assertEqual(config['http_headers']['Cookie'], 'a=b')
        self.assertEqual(config['http_headers']['User-Agent'], 'UA/2')
        self.assertEqual(config['http_headers']['Referer'], 'https://example.org/r')
        self.assertEqual(config['concurrent_fragment_downloads'], 12)
        self.assertIn('res:720', config['format_sort'])
        self.assertEqual(attempts[0][0], 'https://example.org/watch')


def fake_media_child(url, page_url, media, connections, headers, work_dir, messages, proxy=None):
    """Spawned child stand-in: only works through the second proxy, like a VPN switch."""
    if proxy != 'http://127.0.0.1:2':
        messages.put(('progress', {'downloaded_bytes': 10, 'total_bytes': 100, 'speed_bps': 0, 'eta_seconds': None}))
        messages.put(('error', {'type': 'network', 'message': 'offline', 'network': True}))
        return
    path = Path(work_dir) / 'media.mp4'
    path.write_bytes(proxy.encode())
    messages.put(('result', {'path': str(path), 'title': 'Ders', 'note': ''}))


def always_offline_child(url, page_url, media, connections, headers, work_dir, messages, proxy=None):
    messages.put(('error', {'type': 'network', 'message': 'offline', 'network': True}))


if __name__ == '__main__':
    unittest.main()
