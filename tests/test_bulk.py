"""v3.5: "not a bot" waiting, size estimates, archive, list progress, file enrichment, fine settings."""
import asyncio
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch

from app.downloads import enrich, estimate, fast_media, ytinfo
from app.downloads.archive import Archive, archive_key
from app.downloads.segmented import BotBlocked
from tests.test_api import IsolatedApp

FFMPEG = shutil.which('ffmpeg')
GB = 1024 ** 3


def video(letter):
    return f'https://www.youtube.com/watch?v={letter * 11}'


class BotCheckTests(unittest.TestCase):
    def setUp(self):
        ytinfo.clear()
        self.addCleanup(ytinfo.clear)
        self.addCleanup(ytinfo.set_browser, 'none')

    def test_every_spelling_is_recognised(self):
        for text in ("Sign in to confirm you're not a bot", 'Sign in to confirm you’re not a bot. Use --cookies',
                     'Bot olmadığınızı onaylayın'):
            self.assertTrue(ytinfo.is_bot_check(text.lower() if 'Bot' in text else text), text)
        self.assertFalse(ytinfo.is_bot_check('Sign in to confirm your age'))

    def test_pause_grows_once_per_round_and_success_ends_it(self):
        first = ytinfo.note_bot_check()
        self.assertAlmostEqual(first, ytinfo.BOT_PAUSES[0], delta=1)
        self.assertLessEqual(ytinfo.note_bot_check(), first, 'answers already on their way count once')
        ytinfo.bot_try_now()
        self.assertEqual((ytinfo.bot_wait_left(), ytinfo.bot_blocked()), (0.0, True))
        self.assertAlmostEqual(ytinfo.note_bot_check(), ytinfo.BOT_PAUSES[1], delta=1)
        ytinfo.bot_clear()
        self.assertEqual((ytinfo.bot_wait_left(), ytinfo.bot_blocked()), (0.0, False))

    def test_extraction_reports_the_check_both_ways(self):
        page = {'id': 'a' * 11, 'formats': []}

        def warns(config, url, reuse):
            config['logger'].warning("[youtube] Sign in to confirm you’re not a bot")
            return page

        def raises(config, url, reuse):
            raise RuntimeError("ERROR: [youtube] Sign in to confirm you're not a bot")
        for reader in (warns, raises):
            ytinfo.clear()
            with patch.object(ytinfo, '_read_page', side_effect=reader), \
                    self.assertRaises(ytinfo.BotCheck), patch('app.network.route_for', return_value=(None, None)):
                ytinfo.extract(video('a'))
            self.assertTrue(ytinfo.bot_blocked())
        self.assertFalse(ytinfo.read_ahead(video('b')), 'never reads ahead while blocked')

    def test_browser_session_is_opt_in_and_youtube_only(self):
        self.assertNotIn('cookiesfrombrowser', ytinfo.base_config(video('a'), proxy=''))
        ytinfo.set_browser('firefox')
        self.assertEqual(ytinfo.base_config(video('a'), proxy='')['cookiesfrombrowser'][0], 'firefox')
        self.assertNotIn('cookiesfrombrowser', ytinfo.base_config('https://vimeo.com/1', proxy=''))
        ytinfo.set_browser('none')
        self.assertEqual(ytinfo.browser(), '')

    def test_unreadable_browser_session_is_explained(self):
        class CookieLoadError(Exception):
            pass
        with patch.object(ytinfo, '_read_page', side_effect=CookieLoadError('x')), \
                patch('app.network.route_for', return_value=(None, None)), \
                self.assertRaisesRegex(ytinfo.NothingOffered, 'oturumu okunamadı'):
            ytinfo.extract(video('a'))

    def test_fast_path_raises_bot_blocked(self):
        def blocked(*a, **k):
            raise ytinfo.BotCheck(ytinfo.BOT_CHECK)
        with tempfile.TemporaryDirectory() as folder, self.assertRaises(BotBlocked):
            fast_media.run_fast_media(video('a'), '', {'kind': 'video'}, 4, None, Path(folder), lambda **f: None,
                                      lambda: None, extract=blocked)


class EstimateTests(unittest.TestCase):
    def test_ranges_grow_with_quality(self):
        result = estimate.estimate([{'duration': 3600}] * 2)
        self.assertEqual((result['seconds'], result['unknown'], result['shorts']), (7200, 0, 0))
        self.assertLess(result['video']['720'][1], result['video']['1080'][1])
        self.assertTrue(1 * GB < result['video']['1080'][0] < result['video']['1080'][1] < 4 * GB)
        self.assertLess(result['audio'][1], result['video']['360'][1])

    def test_shorts_have_no_duration_and_never_exceed_1080p(self):
        result = estimate.estimate([{'duration': None, 'short': True}] * 100)
        self.assertEqual((result['seconds'], result['unknown'], result['shorts']), (4000, 100, 100))
        self.assertEqual(result['video']['0'], result['video']['4320'])
        self.assertTrue(0.5 * GB < result['video']['0'][0] < 2.5 * GB)

    def test_shorts_do_not_take_the_length_of_long_videos(self):
        mixed = estimate.estimate([{'duration': 7200}, {'duration': None, 'short': True}])
        self.assertEqual(mixed['seconds'], 7240)

    def test_missing_durations_take_the_average(self):
        self.assertEqual(estimate.durations([{'duration': 100}, {'duration': None}, {'duration': 300}]), (600.0, 1))

    def test_one_video(self):
        self.assertIsNone(estimate.entry_bytes(None, {'kind': 'video'}))
        self.assertGreater(estimate.entry_bytes(None, {'kind': 'video'}, short=True), 1_000_000)
        self.assertGreater(estimate.entry_bytes(600, {'kind': 'video', 'video_height': 2160}),
                           estimate.entry_bytes(600, {'kind': 'audio'}))
        self.assertEqual(estimate.video_rate(100), estimate.VIDEO_RATES[144])
        self.assertEqual(estimate.video_rate(1200), estimate.VIDEO_RATES[1080])


class ArchiveTests(unittest.TestCase):
    def test_counts_only_while_the_file_exists(self):
        with tempfile.TemporaryDirectory() as folder:
            path, saved = Path(folder) / 'archive.json', Path(folder) / 'a.mp4'
            saved.write_bytes(b'x')
            archive = Archive(path)
            archive.add(video('a'), {'kind': 'video', 'video_height': 1080}, str(saved))
            again = Archive(path)
            self.assertTrue(again.has('https://youtu.be/' + 'a' * 11, {'kind': 'video', 'video_height': 1080}))
            self.assertFalse(again.has(video('a'), {'kind': 'video', 'video_height': 2160}), 'another quality')
            self.assertFalse(again.has(video('a'), {'kind': 'audio'}))
            saved.unlink()
            self.assertFalse(again.has(video('a'), {'kind': 'video', 'video_height': 1080}))

    def test_seed_and_damaged_file(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'archive.json'
            path.write_text('{kırık')
            archive = Archive(path)
            archive.seed([{'status': 'completed', 'kind': 'media', 'url': video('a'), 'saved_path': __file__,
                           'media_request': {'kind': 'audio'}}, {'status': 'failed', 'kind': 'media', 'url': 'x'}])
            self.assertTrue(archive.has(video('a'), {'kind': 'audio'}))
            self.assertEqual(json.loads(path.read_text())['files'], {archive_key(video('a'), {'kind': 'audio'}): __file__})


class EnrichTests(unittest.TestCase):
    INFO = {'id': 'a' * 11, 'title': 'Başlık; = #1', 'channel': 'Kanal', 'upload_date': '20260102', 'duration': 10,
            'webpage_url': video('a'), 'chapters': [{'start_time': 0, 'end_time': 4, 'title': 'Bir'},
                                                    {'start_time': 4, 'end_time': 10, 'title': 'İki'}]}

    def test_sponsors_split_chapters_without_overlap(self):
        found = enrich.with_sponsors(enrich.own_chapters(self.INFO),
                                     [{'start': 3.0, 'end': 6.0, 'title': '[Reklam]'},
                                      {'start': 5.0, 'end': 7.0, 'title': '[Giriş]'}], 10)
        self.assertEqual([(c['start'], c['end']) for c in found], [(0, 3), (3, 7), (7, 10)])
        self.assertEqual(found[1]['title'], '[Reklam]')
        alone = enrich.with_sponsors([], [{'start': 2.0, 'end': 4.0, 'title': '[Reklam]'}], 10)
        self.assertEqual([(c['start'], c['end']) for c in alone], [(0, 2), (2, 4), (4, 10)])

    def test_only_a_hash_prefix_is_sent(self):
        seen = {}

        class Answer:
            status_code = 200

            def raise_for_status(self):
                pass

            def json(self):
                return [{'videoID': 'x', 'segments': [{'segment': [0, 9], 'category': 'sponsor'}]},
                        {'videoID': 'a' * 11, 'segments': [
                            {'segment': [1, 5], 'category': 'sponsor', 'actionType': 'skip'},
                            {'segment': [0, 10], 'category': 'sponsor', 'actionType': 'full'},
                            {'segment': [6, 8], 'category': 'filler'}]}]

        def get(url, **kwargs):
            seen['url'] = url
            return Answer()
        with patch.object(enrich, '_get', side_effect=get):
            self.assertEqual(enrich.sponsor_segments('a' * 11), [{'start': 1.0, 'end': 5.0, 'title': '[Reklam]'}])
        self.assertRegex(seen['url'], r'/api/skipSegments/[0-9a-f]{4}$')

    def test_nothing_is_asked_of_other_sites_by_default(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(enrich, '_get', side_effect=AssertionError):
            files = enrich.prepare(self.INFO, {'embed_metadata': True, 'embed_cover': False, 'sponsorblock': 'off'},
                                   Path(folder))
            self.assertTrue(files['metadata'].is_file())
            self.assertIsNone(files['cover'])
            self.assertEqual(enrich.prepare(self.INFO, {}, Path(folder)), {'metadata': None, 'cover': None})

    def test_unreachable_services_never_fail(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(enrich, '_get', side_effect=OSError('x')):
            files = enrich.prepare(self.INFO, {'embed_cover': True, 'sponsorblock': 'mark', 'embed_metadata': True},
                                   Path(folder))
        self.assertIsNone(files['cover'])
        self.assertIsNotNone(files['metadata'])

    @unittest.skipUnless(FFMPEG, 'ffmpeg')
    def test_files_really_carry_chapters_tags_and_cover(self):
        with tempfile.TemporaryDirectory() as name:
            folder = Path(name)

            def make(*args):
                subprocess.run([FFMPEG, '-nostdin', '-loglevel', 'error', '-y', *args], check=True)
            picture, sound, cover = folder / 'v.mp4', folder / 'a.m4a', folder / 'cover.jpg'
            make('-f', 'lavfi', '-i', 'testsrc=d=10:s=64x64:r=5', '-pix_fmt', 'yuv420p', str(picture))
            make('-f', 'lavfi', '-i', 'sine=d=10', '-c:a', 'aac', str(sound))
            make('-f', 'lavfi', '-i', 'color=red:s=32x32', '-frames:v', '1', str(cover))
            srt = folder / 's.srt'
            srt.write_text('1\n00:00:00,000 --> 00:00:02,000\nselam\n')
            added = {'metadata': enrich.metadata_file(self.INFO, enrich.own_chapters(self.INFO), folder), 'cover': cover}

            def probe(path):
                out = subprocess.run([shutil.which('ffprobe'), '-v', 'error', '-of', 'json', '-show_streams',
                                      '-show_chapters', '-show_format', str(path)], capture_output=True, check=True)
                return json.loads(out.stdout)
            for container in ('mp4', 'mkv'):
                path, note = fast_media._merge(FFMPEG, [picture, sound], container, folder, lambda: None,
                                               subtitles=(srt, 'tr'), added=added)
                data = probe(path)
                tags = {k.lower(): v for k, v in data['format']['tags'].items()}
                self.assertEqual((path.suffix, note), ('.' + container, ''))
                self.assertEqual([c['tags']['title'] for c in data['chapters']], ['Bir', 'İki'])
                self.assertEqual((tags['title'], tags['artist']), ('Başlık; = #1', 'Kanal'))
                kinds = [s['codec_type'] for s in data['streams']]
                self.assertEqual(kinds.count('subtitle'), 1)
                self.assertTrue(any(s.get('disposition', {}).get('attached_pic') for s in data['streams'])
                                or 'attachment' in kinds, kinds)
                self.assertEqual(data['streams'][0]['codec_name'], 'h264', 'the film stays first')
            stream = fast_media.Stream('audio', '140', 'u', 'm4a', None, {}, acodec='mp4a')
            audio = probe(fast_media._extract_audio(FFMPEG, sound, stream, folder, lambda: None, added=added))
            self.assertTrue(any(s.get('disposition', {}).get('attached_pic') for s in audio['streams']))
            self.assertEqual(audio['format']['tags']['title'], 'Başlık; = #1')
            # A broken cover must not cost the video.
            cover.write_bytes(b'\xff\xd8\xff bozuk')
            path, _ = fast_media._merge(FFMPEG, [picture, sound], 'mp4', folder, lambda: None, added=added)
            self.assertEqual(sum(s['codec_type'] == 'audio' for s in probe(path)['streams']), 1)


class ListTests(IsolatedApp):
    ENTRIES = [{'id': c * 11, 'url': video(c), 'title': f'Video {c}', 'duration': 60, 'live': c == 'c', 'short': False}
               for c in 'abc']

    async def asyncSetUp(self):
        await super().asyncSetUp()
        ytinfo.clear()
        self.addCleanup(ytinfo.clear)

    def manager(self):
        from app.main import app
        return app.state.downloads

    def add(self, letters='ab', **extra):
        return {'items': [{'url': video(c), 'title': f'Video {c}', 'duration': 60} for c in letters],
                'title': 'Liste', 'target_dir': self.temp.name, 'start': False, **extra}

    async def test_rows_have_real_titles(self):
        await self.client.post('/api/downloads/collection', json=self.add())
        records = (await self.client.get('/api/downloads')).json()
        self.assertEqual({r['filename'] for r in records}, {'001 - Video a', '002 - Video b'})
        self.assertEqual({r['category'] for r in records}, {'video'})

    async def test_already_downloaded_videos_are_skipped(self):
        manager = self.manager()
        manager.archive.add(video('a'), {'kind': 'video', 'video_height': 0}, __file__)
        result = (await self.client.post('/api/downloads/collection', json=self.add())).json()
        self.assertEqual((result['created'], result['skipped']), (1, 1))
        result = (await self.client.post('/api/downloads/collection',
                                         json=self.add(skip_downloaded=False))).json()
        self.assertEqual((result['created'], result['duplicates'], result['skipped']), (1, 1, 0))

    async def test_group_progress(self):
        group = (await self.client.post('/api/downloads/collection', json=self.add('abcd'))).json()['group_id']
        manager = self.manager()
        ids = [r['id'] for r in manager.list()][::-1]
        manager._update(ids[0], status='completed', total_bytes=1000, downloaded_bytes=1000)
        manager._update(ids[1], status='failed', error='olmadı', downloaded_bytes=500, total_bytes=1000)
        manager._update(ids[2], status='cancelled')
        summary = (await self.client.get(f'/api/downloads/groups/{group}')).json()
        self.assertEqual(summary['counts'], {'completed': 1, 'running': 0, 'waiting': 0, 'paused': 1, 'failed': 1,
                                             'cancelled': 1})
        self.assertEqual((summary['status'], summary['percent'], summary['title']), ('paused', 50.0, 'Liste'))
        self.assertTrue(summary['estimated'])
        self.assertEqual(summary['errors'][0]['error'], 'olmadı')
        self.assertEqual([g['id'] for g in (await self.client.get('/api/downloads/groups')).json()], [group])
        self.assertEqual((await self.client.get('/api/downloads/groups/yok')).status_code, 404)
        with patch('app.downloads.manager.DownloadManager._run', lambda *a: None):
            result = (await self.client.post(f'/api/downloads/groups/{group}/retry')).json()
        self.assertEqual(result, {'changed': 1, 'total': 4})

    async def test_retry_everything_that_failed(self):
        await self.client.post('/api/downloads/collection', json=self.add('ab'))
        manager = self.manager()
        for record in manager.list():
            manager._update(record['id'], status='failed', error='x')
        with patch('app.downloads.manager.DownloadManager._run', lambda *a: None):
            self.assertEqual((await self.client.post('/api/downloads/retry-failed')).json(), {'changed': 2})

    async def wait(self, check, seconds=5.0):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if check():
                return True
            await asyncio.sleep(0.02)
        return False

    async def test_one_bot_check_never_fails_the_whole_list(self):
        manager, tried = self.manager(), []

        def blocked(url, *args, **kwargs):
            tried.append(url)
            ytinfo.note_bot_check()
            raise BotBlocked(ytinfo.BOT_CHECK, permanent=False)
        with patch.object(fast_media, 'run_fast_media', side_effect=blocked):
            manager.read_ahead = lambda *a: False
            await self.client.post('/api/downloads/collection', json=self.add('abcdefgh', start=True))
            self.assertTrue(await self.wait(lambda: tried and not manager.tasks))
            await asyncio.sleep(0.3)
            records = manager.list()
            self.assertLessEqual(len(tried), 3, 'only what had already started')
            self.assertEqual({r['status'] for r in records}, {'queued'})
            self.assertEqual({r['waiting_for'] for r in records}, {'bot'})
            status = (await self.client.get('/api/youtube')).json()
            self.assertEqual((status['blocked'], status['waiting']), (True, 8))
            self.assertGreater(status['wait_seconds'], 60)
            before = len(tried)
            ytinfo.bot_try_now()
            self.assertTrue(await self.wait(lambda: len(tried) > before and not manager.tasks))
            self.assertEqual(len(tried), before + 1, 'one page tries, the others wait')
            self.assertNotIn(tried[-1], tried[:before], 'another video tries first')

    async def test_success_lets_everything_go_on(self):
        manager = self.manager()
        ytinfo.note_bot_check()
        started = []

        def works(url, page, media, connections, headers, folder, update, should_stop, on_info=None, **kwargs):
            started.append(url)
            ytinfo.bot_clear()
            on_info({'id': url[-11:], 'title': f'Gerçek {url[-1]}', 'channel': 'Kanal', 'upload_date': '20260102'})
            path = folder / 'output.mp4'
            folder.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b'video')
            return fast_media.FastResult(path=path, title=f'Gerçek {url[-1]}', info={
                'id': url[-11:], 'channel': 'Kanal', 'upload_date': '20260102'})
        self.settings_update({'filename_style': 'channel_title'})
        with patch.object(fast_media, 'run_fast_media', side_effect=works):
            manager.read_ahead = lambda *a: False
            await self.client.post('/api/downloads/collection', json=self.add('abc', start=True))
            await asyncio.sleep(0.3)
            self.assertEqual(started, [], 'the pause is respected')
            await self.client.post('/api/youtube/retry')
            self.assertTrue(await self.wait(lambda: all(r['status'] == 'completed' for r in manager.list())))
        self.assertEqual(sorted(r['filename'] for r in manager.list())[0], '001 - Kanal - Gerçek a.mp4')
        self.assertTrue(manager.archive.has(video('a'), {'kind': 'video', 'video_height': 0}))

    def settings_update(self, values):
        self.manager().settings.update({'download': values})

    async def test_pause_between_videos(self):
        manager, started = self.manager(), []
        self.settings_update({'youtube_delay': 60})

        def works(url, *args, **kwargs):
            started.append(url)
            raise RuntimeError('dur')
        with patch.object(fast_media, 'run_fast_media', side_effect=works):
            await self.client.post('/api/downloads/collection', json=self.add('abc', start=True))
            await asyncio.sleep(1.0)
        self.assertEqual(len(started), 1)

    async def test_failed_by_an_older_version_come_back_with_retry(self):
        await self.client.post('/api/downloads/collection', json=self.add('ab'))
        manager = self.manager()
        for record in manager.list():
            manager._update(record['id'], status='failed', error='YouTube bu bağlantıda “bot değilim” istiyor')
        self.assertEqual((await self.client.get('/api/youtube')).json()['failed'], 2)
        with patch('app.downloads.manager.DownloadManager._run', lambda *a: None):
            await self.client.post('/api/youtube/retry')
        self.assertFalse(any(r['status'] == 'failed' for r in manager.list()))

    async def preview(self, data, **body):
        with patch.object(ytinfo, 'list_entries', side_effect=lambda url, **kw: data) as lister:
            job = (await self.client.post('/api/collections/preview',
                                          json={'url': 'https://www.youtube.com/@kanal', **body})).json()
            for _ in range(200):
                job = (await self.client.get(f"/api/collections/{job['id']}")).json()
                if job['status'] in {'ready', 'failed'}:
                    break
                await asyncio.sleep(0.02)
        return job, lister

    async def test_preview_counts_and_sizes_without_downloading(self):
        self.manager().archive.add(video('a'), {'kind': 'video', 'video_height': 0}, __file__)
        job, lister = await self.preview({'kind': 'channel', 'title': 'Kanal', 'count': 3, 'entries': self.ENTRIES},
                                         tab='videos', limit=25)
        self.assertEqual((job['status'], job['count'], job['have']), ('ready', 2, 1), 'live streams are not counted')
        self.assertEqual(lister.call_args.kwargs['limit'], 25)
        self.assertGreater(job['free_bytes'], 0)
        self.assertEqual(job['estimate']['seconds'], 120)
        self.assertIsNone(job['progress'])
        self.assertEqual((await self.client.get('/api/downloads')).json(), [])
        self.assertEqual((await self.client.post('/api/collections/preview',
                                                 json={'url': 'https://example.org'})).status_code, 422)

    async def test_preview_of_playlists_and_of_nothing(self):
        job, _ = await self.preview({'kind': 'playlists', 'title': 'K', 'count': 1, 'entries': self.ENTRIES[:1]})
        self.assertEqual((job['status'], job['estimate']), ('ready', None))
        job, _ = await self.preview({'kind': 'channel', 'title': 'K', 'count': 0, 'entries': []}, tab='shorts')
        self.assertEqual(job['status'], 'failed')

    async def test_a_started_list_opens_its_window_and_reports_progress(self):
        opened = []
        data = {'kind': 'channel', 'title': 'Kanal', 'count': 3, 'entries': self.ENTRIES}
        with patch.object(ytinfo, 'list_entries', side_effect=lambda url, **kw: data), \
                patch('app.desktop.open_group_window', side_effect=lambda **kw: opened.append(kw)), \
                patch('app.downloads.manager.DownloadManager._run', lambda *a: None):
            job = (await self.client.post('/api/collections', json={
                'url': 'https://www.youtube.com/@kanal', 'target_dir': self.temp.name})).json()
            for _ in range(200):
                state = (await self.client.get(f"/api/collections/{job['id']}")).json()
                if state['status'] in {'done', 'failed'}:
                    break
                await asyncio.sleep(0.02)
        self.assertEqual(opened, [{'collection': job['id']}])
        self.assertEqual((state['status'], state['progress']['total'], len(state['groups'])), ('done', 2, 1))

    async def test_list_answer_carries_the_rates(self):
        data = {'kind': 'channel', 'title': 'Kanal', 'count': 3, 'entries': self.ENTRIES}
        with patch.object(ytinfo, 'list_entries', side_effect=lambda url, **kw: data):
            body = (await self.client.post('/api/media/list', json={'url': 'https://www.youtube.com/@kanal'})).json()
        self.assertEqual(body['rates']['video']['1080'], list(estimate.VIDEO_RATES[1080]))
        self.assertGreater(body['free_bytes'], 0)

    async def test_fine_settings_are_validated(self):
        for bad in ({'youtube_browser': 'lynx'}, {'youtube_delay': 999}, {'filename_style': 'x'},
                    {'sponsorblock': 'remove'}, {'skip_downloaded': 'evet'}):
            self.assertEqual((await self.client.put('/api/settings', json={'download': bad})).status_code, 422, bad)


if __name__ == '__main__':
    unittest.main()
