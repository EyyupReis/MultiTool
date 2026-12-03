"""v3.2: fast page-video path, captions → transcript, list URLs, folder choice, collections."""
import asyncio
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from app.downloads import captions, fast_media, ytinfo
from app.downloads.segmented import DownloadStopped, SegmentedDownloader
from tests.http_fixture import FileServer
from tests.test_api import IsolatedApp

PAYLOAD = os.urandom(1024 * 1024 + 777)
FFMPEG = shutil.which('ffmpeg')


class RequestCapTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name)

    def engine(self, url, **kwargs):
        kwargs.setdefault('min_split', 64 * 1024)
        kwargs.setdefault('backoff', 0.05)
        return SegmentedDownloader(url, self.folder / 'f.mtpart', self.folder / 'f.mtstate', **kwargs)

    def test_max_request_splits_ranges_and_stays_byte_exact(self):
        with FileServer(PAYLOAD) as server:
            self.engine(server.url, connections=3, max_request=100 * 1024).run()
            self.assertEqual((self.folder / 'f.mtpart').read_bytes(), PAYLOAD)
            sizes = []
            for value in server.ranged_requests():
                start, end = value.split('=')[1].split('-')
                sizes.append(int(end) - int(start) + 1)
            self.assertTrue(sizes)
            self.assertLessEqual(max(sizes), 100 * 1024)
            self.assertGreaterEqual(len(sizes), len(PAYLOAD) // (100 * 1024))

    def test_state_key_resumes_on_a_new_signed_url(self):
        with FileServer(PAYLOAD, chunk=16 * 1024, delay=0.01, etag=None) as server:
            stop = {'reason': None}
            progress = []

            def watch(snapshot):
                progress.append(snapshot['downloaded_bytes'])
                if snapshot['downloaded_bytes'] > 200 * 1024:
                    stop['reason'] = 'pause'
            first = self.engine(server.url + '?sig=1', connections=2, state_key='vid:137:1', trust_size=True,
                                on_progress=watch, should_stop=lambda: stop['reason'], progress_interval=0.05)
            with self.assertRaises(DownloadStopped):
                first.run()
            kept = json.loads((self.folder / 'f.mtstate').read_text())
            self.assertEqual(kept['url'], 'vid:137:1')
            done_before = sum(segment[2] for segment in kept['segments'])
            self.assertGreater(done_before, 0)
            server.delay = 0
            server.requests.clear()
            second = self.engine(server.url + '?sig=2', connections=2, state_key='vid:137:1', trust_size=True)
            second.run()
            self.assertEqual((self.folder / 'f.mtpart').read_bytes(), PAYLOAD)
            fetched = 0
            for value in server.ranged_requests():
                start, end = value.split('=')[1].split('-')
                fetched += int(end) - int(start) + 1
            self.assertLess(fetched, len(PAYLOAD), "resumed, not restarted")


class CaptionTests(unittest.TestCase):
    JSON3 = json.dumps({'events': [
        {'tStartMs': 0, 'dDurationMs': 3000, 'segs': [{'utf8': 'Merhaba'}, {'utf8': ' dünya'}]},
        {'tStartMs': 2500, 'dDurationMs': 10, 'aAppend': 1, 'segs': [{'utf8': '\n'}]},
        {'tStartMs': 2000, 'dDurationMs': 4000, 'segs': [{'utf8': 'ikinci &amp; satır'}]},
        {'tStartMs': 5000, 'dDurationMs': 1000, 'segs': [{'utf8': 'ikinci &amp; satır'}]},
        {'tStartMs': 70000, 'dDurationMs': 2000, 'segs': [{'utf8': 'sonra'}]},
    ]})

    def test_json3_to_srt_and_text(self):
        cues = captions.parse_json3(self.JSON3)
        self.assertEqual([c.text for c in cues], ['Merhaba dünya', 'ikinci & satır', 'sonra'])
        self.assertEqual(cues[0].end, 2.0, 'overlap clipped to the next cue')
        self.assertEqual(cues[1].end, 6.0, 'rolling duplicate merged')
        srt = captions.to_srt(cues)
        self.assertTrue(srt.startswith('1\n00:00:00,000 --> 00:00:02,000\nMerhaba dünya\n'))
        text = captions.to_text(cues, 'Başlık')
        self.assertEqual(text, 'Başlık\n\nMerhaba dünya ikinci & satır\n\nsonra\n')

    def test_vtt_and_xml(self):
        vtt = ('WEBVTT\n\n00:00:01.000 --> 00:00:02.500 align:start\n<c>Bir</c> iki\n\n'
               '00:01:00.000 --> 00:01:01.000\nüç\n')
        self.assertEqual([(c.start, c.end, c.text) for c in captions.parse_vtt(vtt)],
                         [(1.0, 2.5, 'Bir iki'), (60.0, 61.0, 'üç')])
        xml = '<transcript><text start="1.5" dur="2">a &amp;#39;b</text><p t="5000" d="1000">c</p></transcript>'
        self.assertEqual([c.text for c in captions.parse_xml(xml)], ["a 'b", 'c'])

    def test_track_preference(self):
        def track(ext='json3'):
            return [{'ext': 'vtt', 'url': 'https://x/vtt'}, {'ext': ext, 'url': f'https://x/{ext}'}]
        info = {'language': 'de', 'subtitles': {'en': track(), 'de-DE': track()},
                'automatic_captions': {'de-orig': track(), 'tr': track()}}
        chosen = captions.choose_track(info)
        self.assertEqual((chosen.language, chosen.automatic, chosen.ext), ('de-DE', False, 'json3'))
        info = {'subtitles': {'live_chat': track()}, 'automatic_captions': {'fr': track(), 'en-orig': track(), 'tr': track()}}
        chosen = captions.choose_track(info)
        self.assertEqual((chosen.language, chosen.automatic), ('en-orig', True))
        self.assertIsNone(captions.choose_track({'subtitles': {}, 'automatic_captions': {}}))


class UrlTests(unittest.TestCase):
    def test_youtube_urls(self):
        self.assertEqual(ytinfo.youtube_id('https://www.youtube.com/watch?v=dQw4w9WgXcQ&t=3'), 'dQw4w9WgXcQ')
        self.assertEqual(ytinfo.youtube_id('https://youtu.be/dQw4w9WgXcQ?si=x'), 'dQw4w9WgXcQ')
        self.assertEqual(ytinfo.youtube_id('https://m.youtube.com/shorts/dQw4w9WgXcQ'), 'dQw4w9WgXcQ')
        self.assertIsNone(ytinfo.youtube_id('https://example.com/watch?v=dQw4w9WgXcQ'))
        self.assertEqual(ytinfo.cache_key('https://youtu.be/dQw4w9WgXcQ'),
                         ytinfo.cache_key('https://www.youtube.com/watch?v=dQw4w9WgXcQ'))
        self.assertEqual(ytinfo.list_kind('https://www.youtube.com/playlist?list=PLabc123'), 'playlist')
        self.assertEqual(ytinfo.list_kind('https://www.youtube.com/@kanal'), 'channel')
        self.assertEqual(ytinfo.list_kind('https://www.youtube.com/@kanal/videos'), 'channel')
        self.assertEqual(ytinfo.list_kind('https://www.youtube.com/channel/UC123/'), 'channel')
        self.assertIsNone(ytinfo.list_kind('https://www.youtube.com/watch?v=dQw4w9WgXcQ&list=PLabc123'))
        self.assertEqual(ytinfo.playlist_of('https://www.youtube.com/watch?v=dQw4w9WgXcQ&list=PLabc123'),
                         'https://www.youtube.com/playlist?list=PLabc123')
        self.assertIsNone(ytinfo.playlist_of('https://www.youtube.com/watch?v=dQw4w9WgXcQ&list=RDdQw4w9WgXcQ'))
        self.assertEqual(ytinfo.mix_of('https://www.youtube.com/watch?v=dQw4w9WgXcQ&list=RDEMab-_1&start_radio=1&t=3'),
                         'https://www.youtube.com/watch?v=dQw4w9WgXcQ&list=RDEMab-_1')
        for url in ('https://www.youtube.com/watch?v=dQw4w9WgXcQ&list=PLabc123', 'https://www.youtube.com/watch?v=x&list=RDabc',
                    'https://www.youtube.com/playlist?list=RDabc', 'https://example.com/watch?v=dQw4w9WgXcQ&list=RDabc'):
            self.assertIsNone(ytinfo.mix_of(url), url)
        with patch.object(ytinfo, '_list_info', return_value={'_type': 'playlist', 'title': 'Mix', 'entries': []}) as read:
            ytinfo.list_entries('https://www.youtube.com/watch?v=dQw4w9WgXcQ&list=RDdQw4w9WgXcQ&t=1', refresh=True)
        self.assertEqual(read.call_args.args[1], 'https://www.youtube.com/watch?v=dQw4w9WgXcQ&list=RDdQw4w9WgXcQ')
        self.assertEqual(read.call_args.args[4], ytinfo.MIX_LIMIT)
        self.assertEqual(ytinfo.channel_tab_url('https://youtube.com/@kanal/featured', 'shorts'),
                         'https://www.youtube.com/@kanal/shorts')
        self.assertTrue(ytinfo.known_media_site('https://www.youtube.com/watch?v=dQw4w9WgXcQ'))
        self.assertFalse(ytinfo.known_media_site('http://127.0.0.1:9/dosya'))

    def test_extract_is_cached_and_shared(self):
        ytinfo.clear()
        calls = []

        def fake(url, page_url, headers):
            calls.append(url)
            time.sleep(0.1)
            return {'id': 'dQw4w9WgXcQ', 'title': 'T', 'formats': []}
        with patch.object(ytinfo, '_extract_now', side_effect=fake):
            import threading
            results = []
            threads = [threading.Thread(target=lambda: results.append(
                ytinfo.extract('https://youtu.be/dQw4w9WgXcQ'))) for _ in range(4)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
            self.assertEqual(len(calls), 1)
            self.assertEqual(len(results), 4)
            ytinfo.extract('https://www.youtube.com/watch?v=dQw4w9WgXcQ')
            self.assertEqual(len(calls), 1)
            ytinfo.extract('https://www.youtube.com/watch?v=dQw4w9WgXcQ', refresh=True)
            self.assertEqual(len(calls), 2)
        ytinfo.clear()


class PlanTests(unittest.TestCase):
    def test_plan_and_container(self):
        video = {'format_id': '401', 'protocol': 'https', 'url': 'https://v', 'ext': 'mp4', 'vcodec': 'av01',
                 'acodec': 'none', 'filesize': 10, 'available_at': 123}
        audio = {'format_id': '251', 'protocol': 'https', 'url': 'https://a', 'ext': 'webm', 'vcodec': 'none',
                 'acodec': 'opus', 'filesize': 2}
        streams = fast_media.plan({'requested_formats': [video, audio]}, 'video')
        self.assertEqual([(s.role, s.format_id, s.available_at) for s in streams],
                         [('video', '401', 123.0), ('audio', '251', 0.0)])
        self.assertEqual(fast_media.container_for('auto', streams), 'mkv')
        self.assertEqual(fast_media.container_for('mp4', streams), 'mp4')
        self.assertEqual(fast_media.audio_extension(streams[1]), 'opus')
        with self.assertRaises(fast_media.FastPathUnavailable):
            fast_media.plan({**video, 'protocol': 'm3u8_native'}, 'video')
        with self.assertRaises(fast_media.FastPathUnavailable):
            fast_media.plan({**video, 'has_drm': True}, 'video')


@unittest.skipUnless(FFMPEG, 'ffmpeg gerekli')
class FastDownloadTests(unittest.TestCase):
    """Video + audio streams from a local server, merged by ffmpeg, plus captions."""

    @classmethod
    def setUpClass(cls):
        cls.media = tempfile.TemporaryDirectory()
        folder = Path(cls.media.name)
        run = lambda *args: subprocess.run([FFMPEG, '-nostdin', '-loglevel', 'error', '-y', *args], check=True)
        run('-f', 'lavfi', '-i', 'testsrc=size=160x90:rate=10', '-t', '2', '-c:v', 'libx264' if cls.has_x264() else 'mpeg4',
            '-an', str(folder / 'v.mp4'))
        run('-f', 'lavfi', '-i', 'sine=frequency=440', '-t', '2', '-c:a', 'aac', '-vn', str(folder / 'a.m4a'))
        cls.video = (folder / 'v.mp4').read_bytes()
        cls.audio = (folder / 'a.m4a').read_bytes()

    @classmethod
    def tearDownClass(cls):
        cls.media.cleanup()

    @staticmethod
    def has_x264():
        result = subprocess.run([FFMPEG, '-hide_banner', '-encoders'], capture_output=True, text=True)
        return 'libx264' in result.stdout

    def test_parallel_streams_merge_and_transcript(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        work = Path(temp.name) / 'work'
        with FileServer(self.video) as vs, FileServer(self.audio) as aus, \
                FileServer(CaptionTests.JSON3.encode()) as cs:
            info = {'id': 'abcdefghijk', 'title': 'Deneme: video/1', 'extractor': 'youtube', 'webpage_url': 'x',
                    'formats': [
                        {'format_id': '137', 'url': vs.url, 'ext': 'mp4', 'protocol': 'http', 'vcodec': 'avc1',
                         'acodec': 'none', 'height': 90, 'width': 160, 'filesize': len(self.video), 'tbr': 100},
                        {'format_id': '140', 'url': aus.url, 'ext': 'm4a', 'protocol': 'http', 'vcodec': 'none',
                         'acodec': 'mp4a.40.2', 'filesize': len(self.audio), 'abr': 128}],
                    'subtitles': {'tr': [{'ext': 'json3', 'url': cs.url}]}, 'automatic_captions': {}}
            updates = []
            result = fast_media.run_fast_media(
                'https://www.youtube.com/watch?v=abcdefghijk', '',
                {'kind': 'video', 'video_format': 'mp4', 'video_height': 0, 'subtitles': True, 'also_audio': True},
                4, None, work, update=lambda **f: updates.append(f), should_stop=lambda: None,
                min_split=1024, extract=lambda *a, **k: json.loads(json.dumps(info)))
            self.assertEqual(result.path.suffix, '.mp4')
            probe = subprocess.run(['ffprobe', '-v', 'error', '-show_entries', 'stream=codec_type', '-of', 'csv=p=0',
                                    str(result.path)], capture_output=True, text=True)
            self.assertEqual(sorted(probe.stdout.split()), ['audio', 'subtitle', 'video'], 'captions are embedded too')
            suffixes = [suffix for _, suffix in result.extras]
            self.assertEqual(suffixes, ['.tr.srt', '.txt', '.m4a'])
            self.assertIn('Merhaba dünya', Path(result.extras[1][0]).read_text(encoding='utf-8'))
            self.assertTrue(any(u.get('status') == 'merging' for u in updates))
            totals = [u['total_bytes'] for u in updates if u.get('total_bytes')]
            self.assertEqual(totals[-1], len(self.video) + len(self.audio))
            self.assertTrue(vs.ranged_requests() and aus.ranged_requests())

    def test_transcript_only_and_no_captions(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        with FileServer(CaptionTests.JSON3.encode()) as cs:
            info = {'id': 'abcdefghijk', 'title': 'T', 'formats': [], 'subtitles': {},
                    'automatic_captions': {'en-orig': [{'ext': 'json3', 'url': cs.url}]}}
            result = fast_media.run_fast_media('https://youtu.be/abcdefghijk', '', {'kind': 'transcript'}, 4, None,
                                               Path(temp.name), update=lambda **f: None, should_stop=lambda: None,
                                               extract=lambda *a, **k: info)
            self.assertEqual(result.path.name, 'transcript.txt')
            self.assertIn('otomatik altyazı', result.note)
            with self.assertRaises(fast_media.NoCaptions):
                fast_media.run_fast_media('https://youtu.be/abcdefghijk', '', {'kind': 'transcript'}, 4, None,
                                          Path(temp.name), update=lambda **f: None, should_stop=lambda: None,
                                          extract=lambda *a, **k: {**info, 'automatic_captions': {}})


class ManagerFastPathTests(unittest.TestCase):
    def setUp(self):
        from app.downloads import DownloadManager
        from app.settings import SettingsStore
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        base = Path(self.temp.name)
        self.target = base / 'Downloads'
        self.jobs = []
        self.manager = DownloadManager(base / 'downloads', SettingsStore(base / 'settings.json'), lambda: self.target,
                                       notifier=lambda *a: None,
                                       transcriber=lambda path, title: self.jobs.append((path.suffix, title)) or 'job-1')
        self.manager.start()
        self.addCleanup(self.manager.shutdown)

    def wait(self, id, status):
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            record = self.manager.get(id)
            if record['status'] == status:
                return record
            time.sleep(0.05)
        self.fail(self.manager.get(id))

    def fake_run(self, captions_missing=False):
        def run(url, page_url, media, connections, headers, work_dir, update, should_stop, **kwargs):
            work_dir.mkdir(parents=True, exist_ok=True)
            update(downloaded_bytes=5, total_bytes=10, speed_bps=5)
            main = work_dir / 'output.mp4'
            main.write_bytes(b'video')
            extras = []
            if not captions_missing:
                (work_dir / 'transcript.srt').write_text('1')
                (work_dir / 'transcript.txt').write_text('metin')
                extras = [(work_dir / 'transcript.srt', '.tr.srt'), (work_dir / 'transcript.txt', '.txt')]
            audio = work_dir / 'ayri-ses.m4a'
            audio.write_bytes(b'audio')
            extras.append((audio, '.m4a'))
            return fast_media.FastResult(path=main, title='Şarkı: Bir', note='Not.', extras=extras,
                                         captions_missing=captions_missing)
        return run

    def test_fast_path_publishes_video_and_extras_into_chosen_folder(self):
        folder = Path(self.temp.name) / 'Seçtiğim'
        with patch.object(fast_media, 'run_fast_media', side_effect=self.fake_run()):
            record = self.manager.create(url='https://www.youtube.com/watch?v=ccccccccccc', mode='media',
                                         media={'kind': 'video', 'subtitles': True, 'also_audio': True},
                                         target_dir=str(folder), name_prefix='007 - ')
            done = self.wait(record['id'], 'completed')
        self.assertEqual(Path(done['saved_path']), folder / '007 - Şarkı- Bir.mp4')
        self.assertEqual(sorted(item['name'] for item in done['extra_files']),
                         ['007 - Şarkı- Bir.m4a', '007 - Şarkı- Bir.tr.srt', '007 - Şarkı- Bir.txt'])
        self.assertTrue(all(Path(item['path']).is_file() for item in done['extra_files']))
        self.assertIsNone(done['transcript_job'])
        self.assertFalse((self.manager.directory(record['id']) / 'fast').exists())

    def test_missing_captions_go_to_whisper_and_awaiting_folder_waits(self):
        with patch.object(fast_media, 'run_fast_media', side_effect=self.fake_run(captions_missing=True)) as run:
            record = self.manager.create(url='https://www.youtube.com/watch?v=ddddddddddd', mode='media',
                                         media={'kind': 'video', 'subtitles': True, 'whisper_fallback': True},
                                         awaiting_folder=True)
            time.sleep(0.6)
            self.assertEqual(self.manager.get(record['id'])['status'], 'paused')
            self.assertTrue(self.manager.get(record['id'])['awaiting_folder'])
            run.assert_not_called()
            self.manager.choose_folder(record['id'], '')
            done = self.wait(record['id'], 'completed')
        self.assertEqual(done['transcript_job'], 'job-1')
        self.assertEqual(self.jobs, [('.m4a', 'Şarkı: Bir')])
        self.assertIn('Whisper', done['message'])

    def test_waiting_file_learns_its_real_name_without_downloading(self):
        payload = os.urandom(300 * 1024)
        with FileServer(payload, disposition='attachment; filename="gercek-ad.zip"') as server:
            record = self.manager.create(url=server.url + '?id=67dfd4de', awaiting_folder=True)
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline and self.manager.get(record['id'])['filename'] != 'gercek-ad.zip':
                time.sleep(0.05)
            waiting = self.manager.get(record['id'])
            self.assertEqual(waiting['filename'], 'gercek-ad.zip')
            self.assertEqual(waiting['total_bytes'], len(payload))
            self.assertEqual((waiting['status'], waiting['downloaded_bytes']), ('paused', 0))
            self.assertEqual(server.ranged_requests(), [], 'no data before a folder is chosen')

    def test_unavailable_fast_path_falls_back_to_ytdlp(self):
        from app.downloads.media_task import MediaResult
        work = Path(self.temp.name) / 'ytdlp.webm'
        work.write_bytes(b'x')
        with patch.object(fast_media, 'run_fast_media', side_effect=fast_media.FastPathUnavailable('m3u8')), \
                patch('app.downloads.manager.run_media_download',
                      return_value=MediaResult(path=work, filename='Baslik.webm', title='Baslik', note='')) as slow:
            record = self.manager.create(url='https://www.youtube.com/watch?v=eeeeeeeeeee', mode='media',
                                         media={'kind': 'video'})
            done = self.wait(record['id'], 'completed')
        slow.assert_called_once()
        self.assertEqual(Path(done['saved_path']).name, 'Baslik.webm')


class ReadAheadTests(unittest.TestCase):
    """Waiting page videos are read ahead; transcripts have their own lane."""

    def setUp(self):
        from app.downloads import DownloadManager
        from app.settings import SettingsStore
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        base = Path(self.temp.name)
        settings = SettingsStore(base / 'settings.json')
        settings.update({'download': {'max_concurrent': 1}})
        self.manager = DownloadManager(base / 'downloads', settings, lambda: base / 'out', notifier=lambda *a: None)
        self.read = []
        self.manager.read_ahead = lambda url, page, headers: self.read.append(url)
        self.release = threading.Event()
        self.running = []

    def run_media(self, id, task, record, headers):
        self.running.append(record['media_request']['kind'])
        while not self.release.wait(0.02):
            if task.stop:
                raise DownloadStopped(task.stop)
        raise DownloadStopped('pause')

    def add(self, letter, kind='video'):
        return self.manager.create(url=f'https://www.youtube.com/watch?v={letter * 11}', mode='media',
                                   media={'kind': kind}, target_dir=self.temp.name)

    def wait_for(self, check):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and not check():
            time.sleep(0.02)
        self.assertTrue(check())

    def test_next_pages_are_read_once_and_transcripts_do_not_wait(self):
        with patch.object(self.manager, '_run_media', side_effect=self.run_media):
            for letter in 'abcdefgh':
                self.add(letter)
            self.add('t', 'transcript')
            self.manager.start()
            self.addCleanup(self.manager.shutdown)
            self.wait_for(lambda: len(self.read) >= 4 and len(self.running) >= 2)
            time.sleep(0.7)
            self.assertEqual(sorted(self.running), ['transcript', 'video'], 'one video slot + the transcript lane')
            self.assertEqual(sorted(url[-1] for url in self.read), list('bcde'), 'only the next few, once each')
            self.release.set()

    def test_page_reading_is_bounded_and_a_429_pauses_it(self):
        ytinfo.clear()
        self.addCleanup(ytinfo.clear)
        active, peak, lock = [0], [0], threading.Lock()

        def slow(url, page_url, headers):
            with lock:
                active[0] += 1
                peak[0] = max(peak[0], active[0])
            time.sleep(0.05)
            with lock:
                active[0] -= 1
            return {'id': url}
        # Own slots: a background read of another test must not hold one of them.
        with patch.object(ytinfo, '_extract_slot', side_effect=slow), \
                patch.object(ytinfo, '_extract_slots', threading.BoundedSemaphore(ytinfo.EXTRACT_PARALLEL)):
            threads = [threading.Thread(target=ytinfo.extract, args=(f'https://youtu.be/{i:011d}',)) for i in range(12)]
            [t.start() for t in threads]
            [t.join() for t in threads]
        self.assertEqual(peak[0], ytinfo.EXTRACT_PARALLEL)
        ytinfo._note_rate_limit(RuntimeError('HTTP Error 429: Too Many Requests'))
        self.assertGreater(ytinfo.rate_limit_left(), 0)
        with patch.object(ytinfo, '_extract_slot') as extract:
            self.assertFalse(ytinfo.read_ahead('https://youtu.be/zzzzzzzzzzz'))
            extract.assert_not_called()

    def test_rate_limited_page_waits_instead_of_failing(self):
        answers = [RuntimeError('HTTP Error 429: Too Many Requests'), {'id': 'x'}]

        def extract():
            answer = answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer
        messages = []
        with patch.object(fast_media, 'RATE_LIMIT_WAITS', (0.05,)):
            info = fast_media._extract_patiently(extract, lambda **f: messages.append(f['message']), lambda: None)
        self.assertEqual(info, {'id': 'x'})
        self.assertTrue(messages)

    def test_caption_429_waits_and_never_becomes_whisper_work(self):
        info = {'subtitles': {'tr': [{'ext': 'json3', 'url': 'https://example.org/c'}]}}
        answers = [captions.CaptionsLimited('429'), CaptionTests.JSON3]

        def fetch(track, timeout=20.0):
            answer = answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer
        with patch.object(captions, 'fetch', side_effect=fetch):
            files = fast_media._captions_patiently(info, 't', (0.05,), lambda: None, lambda text: None)
        self.assertEqual(files['language'], 'tr')
        with patch.object(captions, 'fetch', side_effect=captions.CaptionsLimited('429')), \
                patch.object(fast_media, 'CAPTION_WAITS_VIDEO', (0.02,)):
            job = fast_media._CaptionJob(info, 't')
            self.assertIsNone(job.result(lambda: None))
            self.assertTrue(job.limited)
            with self.assertRaises(fast_media.DownloadFailed):
                fast_media._captions_patiently(info, 't', (0.02,), lambda: None, lambda text: None)

    def test_caption_requests_are_spaced_and_pause_after_a_429(self):
        track = captions.Track('tr', 'https://example.org/c', 'json3', False)
        self.addCleanup(setattr, captions, '_next_at', 0.0)
        with patch.object(captions, '_next_at', 0.0), patch.object(captions, 'SPACING', 0.05):
            with patch.object(captions, '_fetch', return_value='x'):
                started = time.monotonic()
                for _ in range(3):
                    captions.fetch(track)
                self.assertGreaterEqual(time.monotonic() - started, 0.09)
            with patch.object(captions, '_fetch', side_effect=captions.CaptionsLimited('429')) as fetch:
                for _ in range(2):
                    with self.assertRaises(captions.CaptionsLimited):
                        captions.fetch(track)
                self.assertEqual(fetch.call_count, 1, 'no request while the pause lasts')

    def test_full_disk_is_reported_before_downloading(self):
        stream = fast_media.Stream('video', '1', 'https://x', 'mp4', 10 ** 18, {})
        with self.assertRaises(fast_media.DownloadFailed) as caught:
            fast_media._check_space([stream], Path(self.temp.name), merge=True)
        self.assertIn('yeterli yer yok', str(caught.exception))


class EmptyPageTests(unittest.TestCase):
    def test_a_page_without_streams_explains_itself_and_is_never_cached(self):
        ytinfo.clear()
        self.addCleanup(ytinfo.clear)
        url = 'https://www.youtube.com/watch?v=nnnnnnnnnnn'
        answers = [("[youtube] nnnnnnnnnnn: Sign in to confirm you’re not a bot. https://x/y", {'id': 'n'}),
                   ('[youtube] nnnnnnnnnnn: This live event will begin in 2 hours.', {'id': 'n', 'formats': []}),
                   ('', {'id': 'n', 'formats': [{'format_id': '1'}]})]

        def read(config, target, reuse):
            reason, info = answers.pop(0)
            if reason:
                config['logger'].warning(reason)
            return info
        with patch.object(ytinfo, '_read_page', side_effect=read), \
                patch.object(ytinfo.network, 'route_for', return_value=(None, None)):
            with self.assertRaises(ytinfo.NothingOffered) as caught:
                ytinfo.extract(url)
            self.assertIn('bot', str(caught.exception))
            self.assertFalse(ytinfo.has(url))
            with self.assertRaises(fast_media.DownloadFailed) as caught:
                fast_media._extract_patiently(lambda: ytinfo.extract(url), lambda **f: None, lambda: None)
            self.assertIn('begin in 2 hours', str(caught.exception))
            self.assertEqual(ytinfo.extract(url)['formats'], [{'format_id': '1'}])
        self.assertTrue(ytinfo.has(url))


class ChannelPlaylistTests(unittest.TestCase):
    def test_playlists_tab_lists_playlists_only(self):
        ytinfo.clear()
        self.addCleanup(ytinfo.clear)
        self.assertEqual(ytinfo.channel_tab_url('https://www.youtube.com/@k/videos', 'playlists'),
                         'https://www.youtube.com/@k/playlists')
        self.assertEqual(ytinfo.channel_tab_url('https://www.youtube.com/@k/podcasts', 'playlists'),
                         'https://www.youtube.com/@k/podcasts')
        seen = []

        class FakeYDL:
            def __init__(self, config):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def extract_info(self, url, download=False):
                seen.append(url)
                return {'_type': 'playlist', 'title': 'Kanal - Playlists', 'entries': [
                    {'id': 'PLabc', 'url': 'https://www.youtube.com/playlist?list=PLabc', 'title': 'Bir'},
                    {'id': 'aaaaaaaaaaa', 'url': 'https://www.youtube.com/watch?v=aaaaaaaaaaa', 'title': 'video'}]}

            def sanitize_info(self, info):
                return info
        with patch('yt_dlp.YoutubeDL', FakeYDL):
            result = ytinfo.list_entries('https://www.youtube.com/@k', tab='playlists')
        self.assertEqual(seen, ['https://www.youtube.com/@k/playlists'])
        self.assertEqual((result['kind'], result['title']), ('playlists', 'Kanal'))
        self.assertEqual([e['url'] for e in result['entries']], ['https://www.youtube.com/playlist?list=PLabc'])


class FolderFirstTests(IsolatedApp):
    """No path may start a download before its folder is known."""

    def manager(self):
        from app import main
        return main.app.state.downloads

    async def test_bulk_and_import_wait_for_one_folder(self):
        target = Path(self.temp.name) / 'Secilen'
        for path, start in (('bulk', True), ('import', False)):
            with self.subTest(path=path):
                items = [{'url': f'https://example.org/{path}{i}.zip'} for i in range(3)]
                with patch('app.desktop.open_mini_window_async') as mini:
                    body = (await self.client.post(f'/api/downloads/{path}', json={'items': items, 'start': start})).json()
                mini.assert_called_once_with(body['created'][0]['id'])
                self.assertTrue(all(r['status'] == 'paused' and r['awaiting_folder'] for r in body['created']))
                ids = [r['id'] for r in body['created']]
                await self.client.post('/api/downloads/start-queue')
                self.assertTrue(all(self.manager().get(id)['status'] == 'paused' for id in ids), 'queue start waits too')
                await self.client.post(f'/api/downloads/{ids[0]}/folder', json={'target_dir': str(target)})
                records = [self.manager().get(id) for id in ids]
                self.assertEqual({r['target_dir'] for r in records}, {str(target)}, 'one choice for all')
                self.assertFalse(any(r['awaiting_folder'] for r in records))
                self.assertEqual({r['in_queue'] for r in records}, {not start})
                if not start:
                    self.assertEqual({r['status'] for r in records}, {'paused'}, 'meant for the queue: stays there')

    async def test_bulk_with_a_folder_or_without_asking_starts(self):
        for extra in ({'target_dir': self.temp.name}, {'ask_folder': False}):
            body = (await self.client.post('/api/downloads/bulk', json={
                'items': [{'url': f'https://example.org/{len(extra)}{list(extra)[0]}.zip'}], **extra})).json()
            self.assertFalse(body['created'][0]['awaiting_folder'])
        bad = await self.client.post('/api/downloads/bulk', json={
            'items': [{'url': 'https://example.org/x.zip'}], 'target_dir': 'goreli'})
        self.assertEqual(bad.status_code, 422)

    async def test_resume_retry_and_refresh_cannot_skip_the_folder(self):
        manager = self.manager()
        id = manager.create(url='https://example.org/bekle.zip', awaiting_folder=True)['id']
        self.assertEqual((await self.client.post(f'/api/downloads/{id}/resume')).status_code, 409)
        manager.cancel(id)
        record = (await self.client.post(f'/api/downloads/{id}/retry')).json()
        self.assertEqual((record['status'], record['awaiting_folder']), ('paused', True))
        manager.choose_folder(id, self.temp.name)
        self.assertFalse(manager.get(id)['awaiting_folder'])

    async def test_same_video_other_output_is_not_a_duplicate(self):
        manager = self.manager()
        def add(url, kind):
            return manager.create(url=url, mode='media', media={'kind': kind}, start=False)['duplicate']
        self.assertFalse(add('https://www.youtube.com/watch?v=kkkkkkkkkkk', 'video'))
        self.assertTrue(add('https://youtu.be/kkkkkkkkkkk?si=1', 'video'))
        self.assertFalse(add('https://youtu.be/kkkkkkkkkkk', 'transcript'))
        self.assertTrue(manager.has_unfinished_url('https://www.youtube.com/shorts/kkkkkkkkkkk'))

    async def test_group_actions(self):
        items = [{'url': f'https://www.youtube.com/watch?v=gggggggggg{i}'} for i in range(3)]
        group = (await self.client.post('/api/downloads/collection', json={
            'items': items, 'start': False, 'target_dir': self.temp.name})).json()['group_id']
        result = (await self.client.post(f'/api/downloads/groups/{group}/cancel')).json()
        self.assertEqual(result, {'changed': 3, 'total': 3})
        self.assertEqual({r['status'] for r in (await self.client.get('/api/downloads')).json()}, {'cancelled'})
        self.assertEqual((await self.client.post('/api/downloads/groups/yok/pause')).status_code, 404)
        self.assertEqual((await self.client.post(f'/api/downloads/groups/{group}/sil')).status_code, 422)


class OneClickCollectionTests(IsolatedApp):
    """Extension button on a channel / playlist: folder first, then the whole section."""

    LIST = {'kind': 'channel', 'title': 'Kanal', 'uploader': '', 'url': 'u', 'count': 3, 'entries': [
        {'id': c * 11, 'url': f'https://www.youtube.com/watch?v={c * 11}', 'title': c, 'live': c == 'c'} for c in 'abc']}

    async def run_job(self, body, *, entries=None, picked=None, picker=None):
        picker = picker or (lambda initial, title: {'path': picked, 'available': True})
        # Nothing may really be downloaded in these tests.
        with patch.object(ytinfo, 'list_entries', side_effect=entries or (lambda url, **kw: self.LIST)) as lister, \
                patch('app.desktop.pick_folder', side_effect=picker), patch('app.desktop.notify'), \
                patch('app.downloads.manager.DownloadManager._run', lambda *a: None):
            response = await self.client.post('/api/collections', json=body)
            if response.status_code != 202:
                return response, lister
            job = response.json()
            for _ in range(200):
                job = (await self.client.get(f"/api/collections/{job['id']}")).json()
                if job['status'] in {'done', 'failed', 'cancelled'}:
                    break
                await asyncio.sleep(0.02)
        return job, lister

    async def records(self):
        return (await self.client.get('/api/downloads')).json()

    async def test_each_output_and_section_goes_into_the_chosen_folder(self):
        for output, tab in (('video', 'videos'), ('audio', 'shorts'), ('transcript', 'all')):
            folder = Path(self.temp.name) / output
            job, lister = await self.run_job({'url': 'https://www.youtube.com/@kanal', 'tab': tab, 'output': output,
                                              'video_height': 720}, picked=str(folder))
            self.assertEqual((job['status'], job['created'], job['title']), ('done', 2, 'Kanal'), job)
            self.assertEqual(lister.call_args.kwargs['tab'], tab)
            made = [r for r in await self.records() if r['media']['kind'] == output]
            self.assertEqual({r['target_dir'] for r in made}, {str(folder / 'Kanal')})
            self.assertEqual(sorted(r['url'][-1] for r in made), ['a', 'b'], 'a running live stream is skipped')
            if output == 'video':
                self.assertEqual({r['media']['video_height'] for r in made}, {720})

    async def test_cancelled_folder_downloads_nothing(self):
        job, _ = await self.run_job({'url': 'https://www.youtube.com/playlist?list=PLabc'}, picked=None)
        self.assertEqual((job['status'], job['created']), ('cancelled', 0))
        self.assertEqual(await self.records(), [])
        job, _ = await self.run_job({'url': 'https://www.youtube.com/playlist?list=PLabc'},
                                    picker=lambda *a: {'path': None, 'available': False})
        self.assertEqual(job['status'], 'failed')
        self.assertEqual(await self.records(), [])

    async def test_playlists_of_a_channel_and_watch_pages(self):
        def entries(url, **kw):
            if kw.get('tab') == 'playlists':
                return {'kind': 'playlists', 'title': 'Kanal', 'count': 2, 'entries': [
                    {'url': 'https://www.youtube.com/playlist?list=PL1', 'title': 'Bir'},
                    {'url': 'https://www.youtube.com/playlist?list=PL2', 'title': 'Bozuk'}]}
            if url.endswith('PL2'):
                raise RuntimeError('x')
            return {**self.LIST, 'kind': 'playlist', 'title': 'Bir'}
        job, _ = await self.run_job({'url': 'https://www.youtube.com/@kanal', 'tab': 'playlists', 'output': 'audio'},
                                    entries=entries, picked=self.temp.name)
        self.assertEqual((job['status'], job['created'], job['failed']), ('done', 2, ['Bozuk']))
        job, lister = await self.run_job({'url': 'https://www.youtube.com/watch?v=aaaaaaaaaaa&list=PLq', 'output': 'video'},
                                         picked=self.temp.name)
        self.assertEqual(lister.call_args.args[0], 'https://www.youtube.com/playlist?list=PLq')

    async def test_errors_and_double_click(self):
        response, _ = await self.run_job({'url': 'https://www.youtube.com/watch?v=aaaaaaaaaaa'})
        self.assertEqual(response.status_code, 422)
        self.assertEqual((await self.client.get('/api/collections/yok')).status_code, 404)

        def broken(url, **kw):
            raise RuntimeError('HTTP Error 429: Too Many Requests')
        job, _ = await self.run_job({'url': 'https://www.youtube.com/@k'}, entries=broken, picked=self.temp.name)
        self.assertEqual(job['status'], 'failed')
        self.assertIn('çok sık', job['message'])
        gate = threading.Event()

        def waiting(initial, title):
            gate.wait(5)
            return {'path': None, 'available': True}
        with patch.object(ytinfo, 'list_entries', side_effect=lambda url, **kw: self.LIST), \
                patch('app.desktop.pick_folder', side_effect=waiting):
            body = {'url': 'https://www.youtube.com/@k', 'output': 'audio'}
            first = (await self.client.post('/api/collections', json=body)).json()
            second = (await self.client.post('/api/collections', json=body)).json()
            self.assertEqual(first['id'], second['id'], 'a second click does not queue everything twice')
            gate.set()
            await asyncio.sleep(0.2)


class CollectionAPITests(IsolatedApp):
    async def test_collection_creates_grouped_numbered_downloads(self):
        target = Path(self.temp.name) / 'Hedef'
        items = [{'url': f'https://www.youtube.com/watch?v=aaaaaaaaaa{i}', 'title': f'Şarkı {i}'} for i in range(1, 4)]
        response = await self.client.post('/api/downloads/collection', json={
            'items': items, 'title': 'Benim/Listem', 'target_dir': str(target), 'video': False, 'audio': True,
            'transcript': True, 'start': False})
        self.assertEqual(response.status_code, 201, response.text)
        body = response.json()
        self.assertEqual((body['created'], body['duplicates']), (3, 0))
        self.assertEqual(body['folder'], str(target / 'Benim-Listem'))
        records = (await self.client.get('/api/downloads')).json()
        self.assertEqual(len(records), 3)
        self.assertEqual({r['media']['kind'] for r in records}, {'audio'})
        self.assertTrue(all(r['media']['subtitles'] for r in records))
        self.assertEqual({r['target_dir'] for r in records}, {str(target / 'Benim-Listem')})
        self.assertEqual(sorted(r['group']['index'] for r in records), [1, 2, 3])
        self.assertTrue(all(r['status'] == 'paused' and r['in_queue'] for r in records))
        again = await self.client.post('/api/downloads/collection', json={
            'items': items, 'video': False, 'audio': True, 'start': False})
        self.assertEqual(again.json()['duplicates'], 3)
        bad = await self.client.post('/api/downloads/collection', json={'items': items, 'video': False})
        self.assertEqual(bad.status_code, 422)
        manager = self.app_manager()
        internal = next(iter(manager.records.values()))
        self.assertRegex(internal['name_prefix'], r'^00\d - $')

    async def test_transcript_only_collection_and_list_endpoint(self):
        response = await self.client.post('/api/downloads/collection', json={
            'items': [{'url': 'https://www.youtube.com/watch?v=bbbbbbbbbbb'}], 'video': False, 'transcript': True,
            'start': False, 'subfolder': False, 'numbered': False})
        self.assertEqual(response.status_code, 201, response.text)
        record = (await self.client.get('/api/downloads')).json()[0]
        self.assertEqual(record['media']['kind'], 'transcript')
        self.assertEqual(record['target_dir'], str(self.downloads))
        listing = {'kind': 'playlist', 'title': 'L', 'uploader': '', 'url': 'u', 'count': 1,
                   'entries': [{'id': 'x', 'url': 'https://www.youtube.com/watch?v=xxxxxxxxxxx', 'title': 'x'}]}
        with patch.object(ytinfo, 'list_entries', return_value=listing) as lister:
            response = await self.client.post('/api/media/list', json={'url': 'https://www.youtube.com/@k', 'tab': 'shorts'})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()['count'], 1)
        self.assertEqual(lister.call_args.kwargs['tab'], 'shorts')
        probe = await self.client.post('/api/media/probe', json={'url': 'https://www.youtube.com/playlist?list=PLx1'})
        self.assertEqual(probe.json()['is_list'], True)
        self.assertEqual(probe.json()['list_kind'], 'playlist')

    async def test_pick_folder_without_windows_and_bad_folder(self):
        response = await self.client.post('/api/system/pick-folder', json={})
        self.assertEqual(response.json(), {'path': None, 'available': False})
        id = (await self.client.post('/api/downloads', json={
            'url': 'https://example.org/a.zip', 'start': False})).json()['id']
        bad = await self.client.post(f'/api/downloads/{id}/folder', json={'target_dir': 'göreli/yol'})
        self.assertEqual(bad.status_code, 422)

    def app_manager(self):
        from app import main
        return main.app.state.downloads


if __name__ == '__main__':
    unittest.main()


class FolderPickerCommandTests(unittest.TestCase):
    def test_windows_uses_an_sta_powershell_folder_dialog(self):
        from app import desktop
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        with patch.object(desktop.os, 'name', 'nt'):
            command = desktop.folder_picker_command(folder, 'Nereye "kaydedilsin"?')
        self.assertIn(f'$d.SelectedPath = "{folder}"', command[4])
        self.assertEqual(command[:4], ['powershell', '-NoProfile', '-STA', '-Command'])
        script = command[4]
        self.assertIn('FolderBrowserDialog', script)
        self.assertIn('$d.ShowDialog($owner) -eq "OK"', script)
        self.assertIn('Nereye kaydedilsin?', script, 'quotes are stripped from the title')
        self.assertEqual(script.count('"') % 2, 0, 'balanced quotes')

    def test_linux_prefers_kdialog_on_kde_and_zenity_elsewhere(self):
        from app import desktop
        tools = {'kdialog': '/usr/bin/kdialog', 'zenity': '/usr/bin/zenity'}
        with patch.object(desktop.shutil, 'which', side_effect=tools.get), \
                patch.dict(os.environ, {'XDG_CURRENT_DESKTOP': 'KDE'}):
            self.assertEqual(desktop.folder_picker_command('/tmp', 'T')[:2], ['/usr/bin/kdialog', '--title'])
        with patch.object(desktop.shutil, 'which', side_effect=tools.get), \
                patch.dict(os.environ, {'XDG_CURRENT_DESKTOP': 'GNOME'}):
            self.assertEqual(desktop.folder_picker_command('/tmp', 'T')[0], '/usr/bin/zenity')
