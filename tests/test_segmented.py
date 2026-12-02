"""Segmented HTTP engine and filename helpers against local test servers (no internet)."""
import json
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest

from app.downloads.files import (choose_filename, parse_content_disposition, publish_file, sanitize_filename,
                                 unique_path)
from app.downloads.segmented import (LINK_EXPIRED, DownloadFailed, DownloadStopped, RateLimiter, Segment,
                                     SegmentedDownloader, build_headers, display_segments, make_client, open_stream)
from app.network import Candidate, NetworkMonitor
from tests.http_fixture import FileServer, ForwardProxy, fake_url

PAYLOAD = os.urandom(2 * 1024 * 1024 + 4321)


class EngineCase(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name)

    def downloader(self, url, name='file', **kwargs):
        kwargs.setdefault('min_split', 64 * 1024)
        kwargs.setdefault('backoff', 0.05)
        return SegmentedDownloader(url, self.folder / f'{name}.mtpart', self.folder / f'{name}.mtstate', **kwargs)


class SegmentedDownloadTests(EngineCase):
    def test_multi_connection_download_is_byte_exact(self):
        with FileServer(PAYLOAD) as server:
            progress = []
            engine = self.downloader(server.url, connections=6, on_progress=progress.append,
                                     headers={'cookie': 'a=1', 'user_agent': 'TestUA/1'})
            probe = engine.run()
            self.assertEqual(probe.size, len(PAYLOAD))
            self.assertTrue(probe.ranges)
            self.assertEqual((self.folder / 'file.mtpart').read_bytes(), PAYLOAD)
            self.assertFalse((self.folder / 'file.mtstate').exists())
            ranged = [r for r in server.requests if r['range'] and r['range'] != 'bytes=0-0']
            self.assertGreaterEqual(len(ranged), 6)
            self.assertTrue(all(r['if_range'] == '"v1"' for r in ranged))
            self.assertTrue(all(r['cookie'] == 'a=1' and r['user_agent'] == 'TestUA/1' for r in server.requests))
            final = progress[-1]
            self.assertEqual(final['downloaded_bytes'], len(PAYLOAD))
            self.assertTrue(final['resumable'])
            self.assertLessEqual(len(final['segments']), 32)

    def test_dynamic_split_keeps_connections_busy(self):
        with FileServer(PAYLOAD, chunk=16 * 1024, delay=0.01) as server:
            server.slow_from = len(PAYLOAD) // 2  # the upper half is slow, so idle workers split it
            engine = self.downloader(server.url, connections=4)
            engine.run()
            self.assertEqual((self.folder / 'file.mtpart').read_bytes(), PAYLOAD)
            # 4 initial segments; finished workers split the largest remaining range.
            self.assertGreater(len(engine.segments), 4)
            starts = sorted(int(r.split('=')[1].split('-')[0]) for r in server.ranged_requests())
            self.assertGreater(len(set(starts)), 4)
            ordered = sorted(engine.segments, key=lambda s: s.start)
            self.assertEqual(ordered[0].start, 0)
            self.assertEqual(ordered[-1].end, len(PAYLOAD) - 1)
            for left, right in zip(ordered, ordered[1:]):
                self.assertEqual(left.end + 1, right.start)

    def test_server_without_ranges_uses_single_connection(self):
        with FileServer(PAYLOAD, ranges=False) as server:
            engine = self.downloader(server.url, connections=8)
            probe = engine.run()
            self.assertFalse(probe.ranges)
            self.assertTrue(engine.single)
            self.assertEqual((self.folder / 'file.mtpart').read_bytes(), PAYLOAD)
            self.assertFalse(engine.snapshot()['resumable'])

    def test_unknown_size_streams_until_close(self):
        with FileServer(PAYLOAD[:300_000], ranges=False, send_length=False) as server:
            engine = self.downloader(server.url)
            probe = engine.run()
            self.assertIsNone(probe.size)
            self.assertEqual((self.folder / 'file.mtpart').read_bytes(), PAYLOAD[:300_000])

    def test_pause_then_resume_from_state_after_restart(self):
        with FileServer(PAYLOAD, chunk=16 * 1024, delay=0.05) as server:
            stop = threading.Event()
            engine = self.downloader(server.url, connections=4, save_interval=0.1,
                                     should_stop=lambda: 'pause' if stop.is_set() else None)
            timer = threading.Timer(0.3, stop.set)
            timer.start()
            with self.assertRaises(DownloadStopped) as stopped:
                engine.run()
            timer.cancel()
            self.assertEqual(stopped.exception.reason, 'pause')
            state = self.folder / 'file.mtstate'
            self.assertTrue(state.exists())
            if os.name != 'nt':
                self.assertEqual(state.stat().st_mode & 0o777, 0o600)
            partial = engine.downloaded
            self.assertGreater(partial, 0)
            self.assertLess(partial, len(PAYLOAD))
            server.delay = 0
            before = len(server.requests)
            saved = json.loads(state.read_text())
            completed = [(a, a + done - 1) for a, _, done in saved['segments'] if done]
            self.assertEqual(sum(done for _, _, done in saved['segments']), partial)
            # A brand-new instance simulates an application restart.
            resumed = self.downloader(server.url, connections=4)
            resumed.run()
            self.assertEqual((self.folder / 'file.mtpart').read_bytes(), PAYLOAD)
            new_ranges = [r['range'] for r in server.requests[before:] if r['range'] and r['range'] != 'bytes=0-0']
            self.assertTrue(new_ranges)
            # Resuming never asks for bytes that were already saved before the restart.
            # (Requested ranges may overlap each other after dynamic splits; that is not re-downloading.)
            for start, end in (map(int, r.split('=')[1].split('-')) for r in new_ranges):
                for done_start, done_end in completed:
                    self.assertFalse(start <= done_end and done_start <= end,
                                     f'bytes {start}-{end} overlap saved part {done_start}-{done_end}')
            self.assertFalse(state.exists())

    def test_changed_etag_restarts_from_scratch(self):
        with FileServer(PAYLOAD, chunk=16 * 1024, delay=0.05) as server:
            stop = threading.Event()
            engine = self.downloader(server.url, connections=2,
                                     should_stop=lambda: 'pause' if stop.is_set() else None)
            threading.Timer(0.3, stop.set).start()
            with self.assertRaises(DownloadStopped):
                engine.run()
            changed = os.urandom(len(PAYLOAD))
            server.payload, server.etag, server.delay = changed, '"v2"', 0
            self.downloader(server.url, connections=2).run()
            self.assertEqual((self.folder / 'file.mtpart').read_bytes(), changed)

    def test_if_range_mismatch_during_transfer_restarts(self):
        with FileServer(PAYLOAD) as server:
            engine = self.downloader(server.url, connections=3)
            engine.probe()
            server.etag = '"v2"'  # file replaced between probe and segment requests
            engine.run()
            self.assertEqual((self.folder / 'file.mtpart').read_bytes(), PAYLOAD)

    def test_transient_errors_are_retried(self):
        with FileServer(PAYLOAD) as server:
            server.fail_statuses = [503, 503]
            server.drop_after = 100_000
            self.downloader(server.url, connections=3).run()
            self.assertEqual((self.folder / 'file.mtpart').read_bytes(), PAYLOAD)

    def test_client_errors_fail_permanently(self):
        with FileServer(PAYLOAD) as server:
            server.fail_statuses = [404]
            with self.assertRaises(DownloadFailed) as failed:
                self.downloader(server.url).run()
            self.assertTrue(failed.exception.permanent)
            self.assertIn('404', str(failed.exception))
            self.assertNotIn(server.url, str(failed.exception))
            self.assertEqual(len(server.requests), 1)

    def test_failing_segment_retires_its_connection_while_others_continue(self):
        with FileServer(PAYLOAD) as server:
            server.fail_from = len(PAYLOAD) // 2   # the upper segment keeps answering 503 …
            server.fail_from_count = 3              # … for a while
            engine = self.downloader(server.url, connections=2, max_retries=1)
            engine.run()
            self.assertEqual((self.folder / 'file.mtpart').read_bytes(), PAYLOAD)
            self.assertEqual(server.fail_from_count, 0)

    def test_retries_are_bounded(self):
        with FileServer(PAYLOAD) as server:
            server.fail_statuses = [503] * 50
            with self.assertRaises(DownloadFailed) as failed:
                self.downloader(server.url, max_retries=2).run()
            self.assertFalse(failed.exception.permanent)
            self.assertLessEqual(len(server.requests), 4)

    def test_speed_limit_throttles_total_rate(self):
        data = PAYLOAD[:200_000]
        with FileServer(data) as server:
            started = time.monotonic()
            self.downloader(server.url, connections=4, limiter=RateLimiter(400_000)).run()
            self.assertGreaterEqual(time.monotonic() - started, 0.3)
            self.assertEqual((self.folder / 'file.mtpart').read_bytes(), data)

    def test_cookie_is_dropped_on_cross_origin_redirect(self):
        with FileServer(PAYLOAD[:1000]) as target, FileServer(PAYLOAD[:1000]) as origin:
            origin.redirect_to = target.url.replace('127.0.0.1', 'localhost')
            url = origin.base() + '/redirect'
            with make_client(url) as client:
                response = open_stream(client, url, build_headers({'cookie': 'session=1'}))
                response.read()
                response.close()
            self.assertEqual(origin.requests[0]['cookie'], 'session=1')
            self.assertIsNone(target.requests[0]['cookie'])

    def test_display_segments_are_bounded(self):
        segments = [Segment(i * 10, i * 10 + 9, 5) for i in range(100)]
        shown = display_segments(segments)
        self.assertLessEqual(len(shown), 32)
        self.assertEqual(shown[0]['start'], 0)
        self.assertEqual(shown[-1]['end'], 999)


def proxy_monitor(*proxies, direct=lambda: False):
    """NetworkMonitor whose candidates are local ForwardProxy instances (VPN stand-ins)."""
    by_url = {proxy.url: proxy for proxy in proxies}
    candidates = [Candidate(proxy.url, 'system') for proxy in proxies] + [Candidate(None, 'direct')]
    monitor = NetworkMonitor(candidates=lambda: candidates, signature=lambda ports: (), failure_recheck=0,
                             offline_ttl=0.05,
                             probe=lambda c: by_url[c.proxy].enabled if c.proxy else direct())
    reports = []

    def route_for(url):
        route = monitor.get_route()
        return route, route.proxy_for(url)

    def report(route):
        reports.append(route)
        monitor.report_failure(route)

    return monitor, route_for, report, reports


class NetworkRouteTests(EngineCase):
    """Proxy/VPN switching and outages, simulated with local servers and forward proxies."""

    def network_downloader(self, url, route_for, report, **kwargs):
        kwargs.setdefault('backoff', 0.05)
        kwargs.setdefault('max_backoff', 0.2)
        kwargs.setdefault('timeout', 3)
        return self.downloader(url, route_for=route_for, report_failure=report, **kwargs)

    def wait_bytes(self, engine, minimum, timeout=10):
        deadline = time.monotonic() + timeout
        while engine.downloaded < minimum and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertGreaterEqual(engine.downloaded, minimum)

    def test_download_works_only_through_the_proxy(self):
        with FileServer(PAYLOAD) as server, ForwardProxy(server.httpd.server_address[1]) as vpn:
            monitor, route_for, report, _ = proxy_monitor(vpn)
            engine = self.network_downloader(fake_url(server), route_for, report, connections=4)
            engine.run()
            self.assertEqual((self.folder / 'file.mtpart').read_bytes(), PAYLOAD)
            self.assertGreater(vpn.requests, 4)
            self.assertEqual(monitor.peek().label, "Sistem proxy'si (127.0.0.1:%d)" % vpn.httpd.server_address[1])

    def test_long_outage_then_recovery_completes(self):
        with FileServer(PAYLOAD, chunk=16 * 1024, delay=0.01) as server, \
                ForwardProxy(server.httpd.server_address[1]) as vpn:
            _, route_for, report, reports = proxy_monitor(vpn)
            messages = []
            engine = self.network_downloader(fake_url(server), route_for, report, connections=4,
                                             max_retries=1, stall_timeout=30, on_message=messages.append)
            result = {}
            thread = threading.Thread(target=lambda: result.setdefault('probe', engine.run()))
            thread.start()
            self.wait_bytes(engine, 200_000)
            vpn.enabled = False          # VPN / network gone: far more attempts than max_retries
            time.sleep(2.0)
            stalled_at = engine.downloaded
            self.assertLess(stalled_at, len(PAYLOAD))
            self.assertTrue(thread.is_alive(), 'network errors must not fail the download')
            server.delay = 0
            vpn.enabled = True           # network is back
            thread.join(timeout=20)
            self.assertFalse(thread.is_alive())
            self.assertIn('probe', result)
            self.assertEqual((self.folder / 'file.mtpart').read_bytes(), PAYLOAD)
            self.assertTrue(reports, 'failures must be reported to the network monitor')
            self.assertTrue(any(text and 'Bağlantı kesildi' in text for text in messages))
            self.assertIsNone(messages[-1], 'the waiting notice is cleared once data flows again')

    def test_route_switch_mid_download(self):
        with FileServer(PAYLOAD, chunk=16 * 1024, delay=0.01) as server, \
                ForwardProxy(server.httpd.server_address[1]) as first, \
                ForwardProxy(server.httpd.server_address[1]) as second:
            monitor, route_for, report, _ = proxy_monitor(first, second)
            engine = self.network_downloader(fake_url(server), route_for, report, connections=3)
            thread = threading.Thread(target=engine.run)
            thread.start()
            self.wait_bytes(engine, 150_000)
            self.assertEqual(second.requests, 0)
            server.delay = 0
            first.enabled = False        # e.g. the VPN client was closed; the gateway proxy still works
            thread.join(timeout=20)
            self.assertFalse(thread.is_alive())
            self.assertEqual((self.folder / 'file.mtpart').read_bytes(), PAYLOAD)
            self.assertGreater(second.requests, 0)
            self.assertEqual(monitor.peek().proxy, second.url)

    def test_vpn_off_falls_back_to_direct(self):
        with FileServer(PAYLOAD, chunk=16 * 1024, delay=0.01) as server, \
                ForwardProxy(server.httpd.server_address[1], hostname=None) as vpn:
            # The real server is on 127.0.0.1, so "direct" works for this URL once chosen.
            _, route_for, report, _ = proxy_monitor(vpn, direct=lambda: True)
            vpn_route = {}

            def route_for_local(url):
                route, proxy = route_for(url)
                vpn_route.setdefault('first', route.proxy)
                return route, route.proxy  # force even the loopback URL through the chosen route

            engine = self.network_downloader(server.url, route_for_local, report, connections=3)
            thread = threading.Thread(target=engine.run)
            thread.start()
            self.wait_bytes(engine, 150_000)
            server.delay = 0
            vpn.enabled = False
            thread.join(timeout=20)
            self.assertFalse(thread.is_alive())
            self.assertEqual(vpn_route['first'], vpn.url)
            self.assertEqual((self.folder / 'file.mtpart').read_bytes(), PAYLOAD)

    def test_outage_longer_than_stall_timeout_fails_resumable(self):
        with FileServer(PAYLOAD) as server, ForwardProxy(server.httpd.server_address[1]) as vpn:
            vpn.enabled = False
            _, route_for, report, _ = proxy_monitor(vpn)
            engine = self.network_downloader(fake_url(server), route_for, report, stall_timeout=1.0)
            started = time.monotonic()
            with self.assertRaises(DownloadFailed) as failed:
                engine.run()
            self.assertGreaterEqual(time.monotonic() - started, 0.9)
            self.assertFalse(failed.exception.permanent)
            self.assertTrue(failed.exception.network)
            self.assertIn('dakikadır', str(failed.exception))

            # The same happens when the network disappears mid-download; partial data stays.
            vpn.enabled = True
            server.delay, server.chunk = 0.02, 16 * 1024
            engine = self.network_downloader(fake_url(server), route_for, report, stall_timeout=1.0,
                                             connections=2, save_interval=0.1)
            thread_error = {}

            def run():
                try:
                    engine.run()
                except DownloadFailed as exc:
                    thread_error['error'] = exc

            thread = threading.Thread(target=run)
            thread.start()
            self.wait_bytes(engine, 100_000)
            vpn.enabled = False
            thread.join(timeout=20)
            self.assertTrue(thread_error['error'].network)
            self.assertTrue((self.folder / 'file.mtstate').exists())
            vpn.enabled = True
            server.delay = 0
            before = engine.downloaded
            resumed = self.network_downloader(fake_url(server), route_for, report)
            resumed.run()
            self.assertEqual((self.folder / 'file.mtpart').read_bytes(), PAYLOAD)
            self.assertGreater(before, 0)

    def test_forbidden_after_progress_means_link_expired(self):
        with FileServer(PAYLOAD, chunk=16 * 1024, delay=0.02) as server:
            engine = self.downloader(server.url, connections=2, save_interval=0.1)
            errors = {}

            def run():
                try:
                    engine.run()
                except DownloadFailed as exc:
                    errors['error'] = exc

            thread = threading.Thread(target=run)
            thread.start()
            deadline = time.monotonic() + 10
            while engine.downloaded < 100_000 and time.monotonic() < deadline:
                time.sleep(0.01)
            server.force_status = 403   # the signed link expired
            thread.join(timeout=10)
            self.assertEqual(str(errors['error']), LINK_EXPIRED)
            self.assertTrue(errors['error'].permanent)
            self.assertTrue((self.folder / 'file.mtstate').exists(), 'downloaded part is kept')
            # Resuming later with the dead link gives the same clear message at probe time.
            with self.assertRaises(DownloadFailed) as failed:
                self.downloader(server.url).run()
            self.assertEqual(str(failed.exception), LINK_EXPIRED)
            # Without any progress a 403 stays the generic access-denied message.
            server.force_status = 403
            with self.assertRaises(DownloadFailed) as fresh:
                self.downloader(server.url, name='other').run()
            self.assertIn('403', str(fresh.exception))


class FilenameTests(EngineCase):
    def test_sanitize_filename(self):
        cases = {
            '../../etc/passwd': 'passwd',
            'C:\\Windows\\evil.exe': 'evil.exe',
            'a<b>c:"d|e?f*.mp4': 'a-b-c--d-e-f-.mp4',
            'CON.txt': 'MT-CON.txt',
            '  .hidden. ': 'hidden',
            '': 'indirme',
            '..': 'indirme',
            'Ders kaydı – ğüşıöç.mp4': 'Ders kaydı – ğüşıöç.mp4',
            'line\nbreak.pdf': 'line-break.pdf',
        }
        for raw, expected in cases.items():
            with self.subTest(raw=raw):
                self.assertEqual(sanitize_filename(raw), expected)
        long = sanitize_filename('ş' * 300 + '.mkv')
        self.assertTrue(long.endswith('.mkv'))
        self.assertLessEqual(len(long.encode()), 200)

    def test_content_disposition_parsing(self):
        self.assertEqual(parse_content_disposition("attachment; filename*=UTF-8''Ders%20%C3%B6zeti.pdf"),
                         ('attachment', 'Ders özeti.pdf'))
        self.assertEqual(parse_content_disposition('attachment; filename="fallback.pdf"; '
                                                   "filename*=utf-8''ger%C3%A7ek.pdf")[1], 'gerçek.pdf')
        self.assertEqual(parse_content_disposition('inline; filename="a \\"q\\".txt"'), ('inline', 'a "q".txt'))
        self.assertEqual(parse_content_disposition('attachment; filename=plain.zip')[1], 'plain.zip')
        self.assertEqual(parse_content_disposition("attachment; filename*=iso-8859-1'en'%E9t%E9.txt")[1], 'été.txt')
        self.assertEqual(parse_content_disposition(None), (None, None))

    def test_choose_filename_priority_and_extension(self):
        self.assertEqual(choose_filename(suggested='kendi.mp4', disposition='attachment; filename=x.zip',
                                         url='https://e.org/y.bin'), 'kendi.mp4')
        self.assertEqual(choose_filename(disposition='attachment; filename="../x.zip"', url='https://e.org/y.bin'), 'x.zip')
        self.assertEqual(choose_filename(url='https://e.org/a/%C3%B6dev.pdf?x=1'), 'ödev.pdf')
        self.assertEqual(choose_filename(url='https://e.org/download', content_type='application/pdf'), 'download.pdf')
        self.assertEqual(choose_filename(url='https://e.org/'), 'indirme')

    def test_probe_reads_rfc5987_filename(self):
        with FileServer(PAYLOAD[:1000], disposition="attachment; filename*=UTF-8''%C3%96rnek%20dosya.zip") as server:
            probe = self.downloader(server.url).probe()
            self.assertEqual(choose_filename(disposition=probe.disposition, url=server.url), 'Örnek dosya.zip')

    def test_unique_path_and_publish_never_overwrite(self):
        (self.folder / 'a.zip').write_bytes(b'old')
        (self.folder / 'a (1).zip').write_bytes(b'old1')
        self.assertEqual(unique_path(self.folder, 'a.zip').name, 'a (2).zip')
        (self.folder / 'b.tar.gz').write_bytes(b'x')
        self.assertEqual(unique_path(self.folder, 'b.tar.gz').name, 'b (1).tar.gz')
        source = self.folder / 'part'
        source.write_bytes(b'new')
        target = self.folder / 'out'
        target.mkdir()
        (target / 'a.zip').write_bytes(b'existing')
        saved = publish_file(source, target, 'a.zip')
        self.assertEqual(saved.name, 'a (1).zip')
        self.assertEqual(saved.read_bytes(), b'new')
        self.assertEqual((target / 'a.zip').read_bytes(), b'existing')
        self.assertFalse(source.exists())


if __name__ == '__main__':
    unittest.main()
