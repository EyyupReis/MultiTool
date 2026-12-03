"""v3.6: pace of YouTube pages, confirmation of lists, actions on selected downloads."""
import asyncio
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from app.downloads import ytinfo
from app.downloads.pace import BURST, HOUR, KNOWN, MAX_GAP, MIN_GAP, SMALLEST, START, Pace
from tests.test_api import IsolatedApp


class PaceTests(unittest.TestCase):
    def setUp(self):
        self.now = 1_000_000.0
        self.pace = Pace(clock=lambda: self.now)

    def read(self, count, gap=0.0):
        for _ in range(count):
            self.pace.note_read()
            self.now += gap

    def test_a_few_videos_are_never_slowed_down(self):
        for _ in range(BURST - 1):
            self.assertEqual(self.pace.wait(), 0)
            self.assertTrue(self.pace.relaxed())
            self.read(1)
        self.read(1)
        self.assertFalse(self.pace.relaxed())
        self.assertGreater(self.pace.wait(), MIN_GAP * 0.8)
        self.assertLess(self.pace.wait(), MAX_GAP * 1.3)
        self.now += MAX_GAP * 1.3
        self.assertEqual(self.pace.wait(), 0)

    def test_the_hour_is_never_exceeded(self):
        self.assertLess(START['guest'], KNOWN['guest'])
        self.assertLess(START['session'], KNOWN['session'])
        self.read(START['guest'], 1)
        self.assertGreater(self.pace.wait(), HOUR - START['guest'] - 30)
        self.pace.set_mode(True)
        self.assertLess(self.pace.wait(), 20, 'a signed-in session may read more')
        self.now += HOUR
        self.assertEqual(self.pace.wait(), 0)

    def test_learns_from_a_check_and_recovers(self):
        self.read(100, 10)
        self.pace.note_check()
        self.assertEqual(int(self.pace.limits['guest']), 70)
        self.pace.note_check()
        self.assertEqual(int(self.pace.limits['guest']), 70, 'one round of answers counts once')
        self.assertEqual(self.pace.status()['learned_limit'], 100)
        self.now += 2 * HOUR
        self.assertEqual(self.pace.wait(), 0)
        self.assertGreater(self.pace.limits['guest'], 85)
        self.now += 100 * HOUR
        self.pace.wait()
        self.assertEqual(self.pace.limits['guest'], START['guest'])

    def test_an_address_that_asks_at_once_teaches_nothing(self):
        self.read(2)
        self.pace.note_check()
        self.assertEqual(self.pace.limits['guest'], START['guest'])
        self.assertIsNone(self.pace.status()['learned_limit'])

    def test_is_remembered(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'pace.json'
            pace = Pace(path, lambda: self.now)
            for _ in range(40):
                pace.note_read()
            pace.note_check()
            again = Pace(path, lambda: self.now)
            self.assertEqual((int(again.limits['guest']), len(again.reads)), (28, 40))
            path.write_text('{kırık')
            self.assertEqual(Pace(path, lambda: self.now).limits, START)

    def test_time_of_a_list(self):
        self.assertEqual(self.pace.seconds_for(BURST), 0)
        self.assertTrue(90 * MIN_GAP < self.pace.seconds_for(100) < 100 * MAX_GAP)
        self.assertGreater(self.pace.seconds_for(START['guest'] + 10), HOUR)
        self.pace.limits['guest'] = SMALLEST
        self.assertGreaterEqual(self.pace.seconds_for(SMALLEST * 3), 2 * HOUR)


class BulkTests(IsolatedApp):
    ENTRIES = [{'id': c * 11, 'url': f'https://www.youtube.com/watch?v={c * 11}', 'title': f'Video {c}', 'duration': 600,
                'live': False, 'short': False} for c in 'abcdef']

    def manager(self):
        from app.main import app
        return app.state.downloads

    async def add(self):
        await self.client.post('/api/downloads/collection', json={
            'items': [{'url': e['url'], 'title': e['title']} for e in self.ENTRIES], 'title': 'L',
            'target_dir': self.temp.name, 'start': False})
        return [r['id'] for r in self.manager().list()]

    async def action(self, ids, action, **extra):
        return (await self.client.post('/api/downloads/bulk-action', json={'ids': ids, 'action': action, **extra})).json()

    async def test_selected_downloads(self):
        ids = await self.add()
        manager = self.manager()
        with patch('app.downloads.manager.DownloadManager._run', lambda *a: None):
            self.assertEqual((await self.action(ids[:2], 'resume'))['changed'], 2)
            self.assertEqual((await self.action([*ids[:2], ids[0], 'yok'], 'pause'))['changed'], 2)
        self.assertEqual((await self.action(ids[:3], 'cancel'))['changed'], 3)
        saved = Path(self.temp.name) / 'a.mp4'
        saved.write_bytes(b'x')
        kept = Path(self.temp.name) / 'b.mp4'
        kept.write_bytes(b'x')
        manager._update(ids[0], status='completed', saved_path=str(saved))
        manager._update(ids[1], status='completed', saved_path=str(kept))
        self.assertEqual(await self.action([ids[1]], 'remove'), {'changed': 1, 'files_deleted': 0, 'failed': 0, 'total': 1})
        result = await self.action(ids, 'remove', delete_file=True)
        self.assertEqual((result['changed'], result['files_deleted']), (5, 1))
        self.assertEqual((saved.exists(), kept.exists(), manager.list()), (False, True, []))
        self.assertEqual((await self.client.post('/api/downloads/bulk-action',
                                                 json={'ids': ids, 'action': 'format'})).status_code, 422)

    async def test_pages_wait_for_the_pace(self):
        manager, started = self.manager(), []
        for _ in range(BURST + 1):
            manager.pace.note_read()
        with patch('app.downloads.manager.DownloadManager._run', lambda self_, id, task: started.append(id)):
            ids = await self.add()
            await self.action(ids, 'resume')
            await asyncio.sleep(1.2)
            self.assertEqual(started, [])
            self.assertEqual((await self.client.get('/api/youtube')).json()['pace']['used'], BURST + 1)
            manager.settings.update({'download': {'youtube_auto_pace': False}})
            await asyncio.sleep(1.2)
            self.assertEqual(len(started), manager.settings.section('download')['max_concurrent'])

    async def state(self, id, *wanted):
        for _ in range(200):
            job = (await self.client.get(f'/api/collections/{id}')).json()
            if job['status'] in wanted:
                return job
            await asyncio.sleep(0.02)
        self.fail(job)

    async def confirm(self):
        opened = []
        data = {'kind': 'channel', 'title': 'Kanal', 'count': 6, 'entries': self.ENTRIES}
        for target, value in (('app.downloads.ytinfo.list_entries', lambda url, **kw: data),
                              ('app.desktop.open_group_window', lambda **kw: opened.append(kw)),
                              ('app.desktop.windows_disabled', lambda: False), ('app.desktop.notify', lambda *a: True),
                              ('app.downloads.manager.DownloadManager._run', lambda *a: None)):
            patcher = patch(target, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        body = {'url': 'https://www.youtube.com/@kanal', 'confirm': True, 'video_height': 720}
        job = (await self.client.post('/api/collections', json=body)).json()
        return job['id'], opened, body

    async def test_a_list_is_shown_before_it_starts(self):
        self.manager()._speed = 2_000_000.0
        id, opened, body = await self.confirm()
        job = await self.state(id, 'confirm')
        self.assertEqual((job['count'], job['output'], job['video_height'], job['speed_bps']), (6, 'video', 720, 2_000_000))
        self.assertGreater(job['estimate']['video']['720'][1], 0)
        self.assertGreater(job['free_bytes'], 0)
        self.assertEqual(opened, [{'collection': id}])
        self.assertEqual((await self.client.get('/api/downloads')).json(), [], 'nothing before the answer')
        again = (await self.client.post('/api/collections', json=body)).json()
        await asyncio.sleep(0.1)
        self.assertEqual((again['id'], len(opened)), (id, 2), 'a second click shows the same window')
        with tempfile.TemporaryDirectory() as folder:
            answer = await self.client.post(f'/api/collections/{id}/confirm', json={
                'target_dir': folder, 'output': 'audio', 'limit': 4})
            self.assertEqual(answer.status_code, 200)
            job = await self.state(id, 'done', 'failed')
            self.assertEqual((job['created'], job['progress']['kind']), (4, 'audio'))
            self.assertEqual(self.manager().settings.section('download')['last_folder'], folder)
        self.assertEqual((await self.client.post(f'/api/collections/{id}/confirm', json={})).status_code, 409)

    async def test_a_list_can_be_declined(self):
        id, _, _ = await self.confirm()
        await self.state(id, 'confirm')
        await self.client.post(f'/api/collections/{id}/cancel')
        job = await self.state(id, 'cancelled')
        self.assertIsNone(job['progress'])
        self.assertEqual((await self.client.get('/api/downloads')).json(), [])
        self.assertEqual((await self.client.post('/api/collections/yok/cancel')).status_code, 404)

    async def test_the_browser_session_has_its_own_pace(self):
        self.addCleanup(ytinfo.set_browser, 'none')
        self.manager().settings.update({'download': {'youtube_browser': 'firefox'}})
        self.assertTrue(self.manager().pace.status()['session'])


if __name__ == '__main__':
    unittest.main()
