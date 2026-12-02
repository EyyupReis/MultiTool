"""Automatic route detection (app/network.py) without touching the real network.

System settings come from temporary kioslaverc files, stubbed gsettings output and
registry dictionaries; probes are stubbed or point at local servers.
"""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
from pathlib import Path
import socket
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from app import network
from app.network import (Candidate, FixedMonitor, NetworkMonitor, bypasses_proxy, env_candidates,
                         gnome_candidates, gnome_values, heuristic_candidates, kde_candidates, normalize_proxy,
                         parse_pac, probe_candidate, windows_candidates)
from tests.test_api import IsolatedApp

CLASH_PAC = 'function FindProxyForURL(url, host) {\n  return "PROXY 127.0.0.1:7897; SOCKS5 127.0.0.1:7897; DIRECT;";\n}'


def write_kioslaverc(folder: Path, body: str) -> Path:
    path = folder / 'kioslaverc'
    path.write_text(body, encoding='utf-8')
    return path


class ParsingTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name)

    def test_normalize_proxy_spellings(self):
        cases = {
            '127.0.0.1:7897': 'http://127.0.0.1:7897',
            'http://127.0.0.1 7897': 'http://127.0.0.1:7897',  # old KDE format
            'socks://127.0.0.1:7897': 'socks5h://127.0.0.1:7897',
            'socks5://10.0.0.1:1080': 'socks5h://10.0.0.1:1080',
            'http://user:pw@proxy.example:3128': 'http://user:pw@proxy.example:3128',
            'https://proxy.example': 'https://proxy.example:443',
            '': None, 'DIRECT': None, 'ftp://x:21': None, 'http://:80': None,
        }
        for raw, expected in cases.items():
            with self.subTest(raw=raw):
                self.assertEqual(normalize_proxy(raw), expected)
        self.assertEqual(normalize_proxy('h:1080', 'socks5h'), 'socks5h://h:1080')

    def test_kde_manual_proxy_with_keys_before_first_group(self):
        path = write_kioslaverc(self.folder, (
            'ProxyUrlDisplayFlags=15\n\n[Proxy Settings]\n'
            'NoProxyFor=localhost,127.0.0.1,192.168.0.0/16,10.0.0.0/8\n'
            'Proxy Config Script=http://127.0.0.1:34509/commands/pac\nProxyType=1\n'
            'ftpProxy=ftp://10.97.72.244:1080\nhttpProxy=http://127.0.0.1:7897\n'
            'httpsProxy=http://127.0.0.1:7897\nsocksProxy=socks://127.0.0.1:7897\n'
            '\n[Other]\nhttpProxy=http://wrong:1\n'))
        candidates = kde_candidates(path, pac_fetcher=lambda url: self.fail('PAC must not be fetched'))
        self.assertEqual([c.proxy for c in candidates], ['http://127.0.0.1:7897', 'socks5h://127.0.0.1:7897'])
        self.assertTrue(all(c.source == 'system' for c in candidates))
        self.assertIn('10.0.0.0/8', candidates[0].bypass)
        self.assertEqual(candidates[0].label, "Sistem proxy'si (127.0.0.1:7897)")
        self.assertEqual(candidates[1].label, "Sistem proxy'si (SOCKS 127.0.0.1:7897)")

    def test_kde_pac_and_env_modes_and_disabled(self):
        pac = write_kioslaverc(self.folder, '[Proxy Settings]\nProxyType=2\n'
                                            'Proxy Config Script=http://127.0.0.1:34509/commands/pac\n')
        fetched = []
        candidates = kde_candidates(pac, pac_fetcher=lambda url: fetched.append(url) or CLASH_PAC)
        self.assertEqual(fetched, ['http://127.0.0.1:34509/commands/pac'])
        self.assertEqual([c.proxy for c in candidates], ['http://127.0.0.1:7897', 'socks5h://127.0.0.1:7897'])

        env = write_kioslaverc(self.folder, '[Proxy Settings]\nProxyType=4\nhttpProxy=HTTP_PROXY\n'
                                            'httpsProxy=HTTPS_PROXY\nNoProxyFor=NO_PROXY\n')
        candidates = kde_candidates(env, environ={'HTTPS_PROXY': 'http://10.1.1.1:3128', 'NO_PROXY': 'corp.local'})
        self.assertEqual([c.proxy for c in candidates], ['http://10.1.1.1:3128'])
        self.assertEqual(candidates[0].bypass, ('corp.local',))

        off = write_kioslaverc(self.folder, '[Proxy Settings]\nProxyType=0\nhttpProxy=http://127.0.0.1:7897\n')
        self.assertEqual(kde_candidates(off), [])
        self.assertEqual(kde_candidates(self.folder / 'missing'), [])

    def test_parse_pac_tokens_without_running_javascript(self):
        script = ('function FindProxyForURL(url, host) { if (isPlainHostName(host)) return "DIRECT";\n'
                  'return "HTTPS secure.example:443; PROXY 10.0.0.2:8080; SOCKS 10.0.0.3:1080; '
                  'PROXY 10.0.0.2:8080; DIRECT"; }')
        self.assertEqual(parse_pac(script), ['https://secure.example:443', 'http://10.0.0.2:8080',
                                             'socks5h://10.0.0.3:1080'])
        self.assertEqual(parse_pac(CLASH_PAC), ['http://127.0.0.1:7897', 'socks5h://127.0.0.1:7897'])
        self.assertEqual(parse_pac(''), [])

    def test_gnome_manual_and_auto(self):
        output = ("org.gnome.system.proxy autoconfig-url 'http://127.0.0.1:34509/commands/pac'\n"
                  "org.gnome.system.proxy ignore-hosts ['localhost', '127.0.0.1', '10.0.0.0/8']\n"
                  "org.gnome.system.proxy mode 'manual'\n"
                  "org.gnome.system.proxy.http host '127.0.0.1'\norg.gnome.system.proxy.http port 7897\n"
                  "org.gnome.system.proxy.https host '127.0.0.1'\norg.gnome.system.proxy.https port 7897\n"
                  "org.gnome.system.proxy.socks host ''\norg.gnome.system.proxy.socks port 0\n")
        values = gnome_values(runner=lambda command: output)
        self.assertEqual(values['mode'], "'manual'")
        candidates = gnome_candidates(values, pac_fetcher=lambda url: self.fail('no PAC in manual mode'))
        self.assertEqual([c.proxy for c in candidates], ['http://127.0.0.1:7897'])
        self.assertEqual(candidates[0].bypass, ('localhost', '127.0.0.1', '10.0.0.0/8'))
        auto = gnome_values(runner=lambda command: output.replace("'manual'", "'auto'"))
        self.assertEqual([c.proxy for c in gnome_candidates(auto, pac_fetcher=lambda url: CLASH_PAC)],
                         ['http://127.0.0.1:7897', 'socks5h://127.0.0.1:7897'])
        none = gnome_values(runner=lambda command: output.replace("'manual'", "'none'"))
        self.assertEqual(gnome_candidates(none), [])

    def test_windows_registry_values(self):
        self.assertEqual([c.proxy for c in windows_candidates({'ProxyEnable': 1, 'ProxyServer': '127.0.0.1:7890'})],
                         ['http://127.0.0.1:7890'])
        split = {'ProxyEnable': 1, 'ProxyServer': 'http=10.0.0.1:80;https=10.0.0.1:443;socks=10.0.0.1:1080',
                 'ProxyOverride': '<local>;*.corp'}
        candidates = windows_candidates(split)
        self.assertEqual([c.proxy for c in candidates], ['http://10.0.0.1:443', 'http://10.0.0.1:80',
                                                         'socks5h://10.0.0.1:1080'])
        self.assertEqual(candidates[0].bypass, ('<local>', '*.corp'))
        self.assertEqual(windows_candidates({'ProxyEnable': 0, 'ProxyServer': '127.0.0.1:7890'}), [])
        pac = windows_candidates({'AutoConfigURL': 'http://127.0.0.1:33331/pac'}, pac_fetcher=lambda url: CLASH_PAC)
        self.assertEqual(pac[0].proxy, 'http://127.0.0.1:7897')

    def test_environment_any_case_and_no_proxy(self):
        candidates = env_candidates({'https_proxy': 'http://10.29.255.240:1080', 'ALL_PROXY': 'socks5://127.0.0.1:1080',
                                     'no_proxy': 'localhost,.intra'})
        self.assertEqual([c.proxy for c in candidates], ['http://10.29.255.240:1080', 'socks5h://127.0.0.1:1080'])
        self.assertEqual(candidates[0].label, "Ortam değişkeni proxy'si (10.29.255.240:1080)")
        self.assertEqual(candidates[0].bypass, ('localhost', '.intra'))
        self.assertEqual(env_candidates({}), [])

    def test_heuristics_only_listening_ports(self):
        open_ports = {('127.0.0.1', 7897), ('10.29.255.240', 1080)}
        candidates = heuristic_candidates('10.29.255.240', listening=lambda host, port: (host, port) in open_ports)
        self.assertEqual([c.proxy for c in candidates], ['http://127.0.0.1:7897', 'http://10.29.255.240:1080',
                                                         'socks5h://10.29.255.240:1080'])
        self.assertEqual(candidates[0].label, 'VPN istemcisi (127.0.0.1:7897)')
        self.assertEqual(candidates[1].label, "Ağ geçidi proxy'si (10.29.255.240:1080)")
        self.assertEqual(heuristic_candidates('', listening=lambda host, port: False), [])

    def test_loopback_private_and_no_proxy_hosts_go_direct(self):
        for url in ['http://127.0.0.1:8765/api', 'http://localhost/x', 'http://[::1]/x', 'http://192.168.1.10/f',
                    'http://10.2.3.4/f', 'http://172.20.0.1/f', 'http://printer.local/', 'http://nas/share']:
            with self.subTest(url=url):
                self.assertTrue(bypasses_proxy(url))
        self.assertFalse(bypasses_proxy('https://www.youtube.com/watch?v=1'))
        self.assertFalse(bypasses_proxy('http://8.8.8.8/'))
        self.assertTrue(bypasses_proxy('https://git.corp.example/x', ['corp.example']))
        self.assertTrue(bypasses_proxy('https://a.intra/x', ['.intra']))
        self.assertTrue(bypasses_proxy('http://100.64.1.1/x', ['100.64.0.0/10']))
        self.assertFalse(bypasses_proxy('https://notcorp.example/x', ['corp.example']))
        route = network.Route('http://127.0.0.1:7897', 'x', 'proxy', bypass=('corp.example',))
        self.assertIsNone(route.proxy_for('http://192.168.0.5/a'))
        self.assertIsNone(route.proxy_for('https://wiki.corp.example/a'))
        self.assertEqual(route.proxy_for('https://www.youtube.com/'), 'http://127.0.0.1:7897')


class FakeClock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


class MonitorTests(unittest.TestCase):
    def build(self, candidates, works, delays=None, **kwargs):
        self.probed = []
        self.signature = ['a']
        delays = delays or {}

        def probe(candidate):
            self.probed.append(candidate.proxy)
            time.sleep(delays.get(candidate.proxy, 0))
            return works(candidate)

        kwargs.setdefault('signature_interval', 0)
        return NetworkMonitor(candidates=lambda: list(candidates), probe=probe,
                              signature=lambda ports: tuple(self.signature), **kwargs)

    def test_highest_priority_working_candidate_wins_not_the_fastest(self):
        candidates = [Candidate('http://127.0.0.1:7897', 'system'), Candidate('http://10.0.0.1:1080', 'env'),
                      Candidate(None, 'direct'), Candidate('http://127.0.0.1:7890', 'heuristic')]
        monitor = self.build(candidates, works=lambda c: c.source != 'system',
                             delays={'http://10.0.0.1:1080': 0.3})
        route = monitor.get_route()
        self.assertEqual(route.proxy, 'http://10.0.0.1:1080')
        self.assertEqual(route.mode, 'proxy')
        self.assertEqual(route.label, "Ortam değişkeni proxy'si (10.0.0.1:1080)")
        self.assertEqual(route.public()['proxy'], 'http://10.0.0.1:1080')
        self.assertEqual(set(route.public()), {'mode', 'label', 'proxy', 'checked_at'})

    def test_direct_and_offline(self):
        state = {'ok': True}
        monitor = self.build([Candidate('http://127.0.0.1:7897', 'system'), Candidate(None, 'direct')],
                             works=lambda c: state['ok'] and c.proxy is None, failure_recheck=0)
        route = monitor.get_route()
        self.assertEqual((route.mode, route.proxy, route.label), ('direct', None, 'Doğrudan bağlantı'))
        state['ok'] = False
        monitor.report_failure(route)
        offline = monitor.get_route()
        self.assertEqual(offline.mode, 'offline')
        self.assertFalse(offline.online)
        self.assertIsNone(offline.public()['proxy'])

    def test_offline_keeps_last_working_proxy_for_retries(self):
        state = {'ok': True}
        monitor = self.build([Candidate('http://127.0.0.1:7897', 'system')], works=lambda c: state['ok'],
                             failure_recheck=0)
        first = monitor.get_route()
        state['ok'] = False
        monitor.report_failure(first)
        offline = monitor.get_route()
        self.assertEqual(offline.mode, 'offline')
        self.assertEqual(offline.proxy, 'http://127.0.0.1:7897')
        self.assertIsNone(offline.public()['proxy'])

    def test_cache_ttl_signature_and_failure_invalidation(self):
        clock = FakeClock()
        monitor = self.build([Candidate(None, 'direct')], works=lambda c: True, clock=clock, ttl=60,
                             failure_recheck=3)
        first = monitor.get_route()
        self.assertEqual(len(self.probed), 1)
        clock.now += 30
        self.assertIs(monitor.get_route(), first)  # cached
        self.assertEqual(len(self.probed), 1)
        clock.now += 31
        second = monitor.get_route()  # TTL expired
        self.assertEqual(len(self.probed), 2)
        self.assertGreater(second.generation, first.generation)

        self.signature[0] = 'b'  # e.g. VPN changed the routing table
        monitor.get_route()
        self.assertEqual(len(self.probed), 3)

        monitor.report_failure(first)  # stale generation: ignored
        monitor.get_route()
        self.assertEqual(len(self.probed), 3)
        current = monitor.peek()
        monitor.report_failure(current)
        monitor.get_route()  # within failure_recheck: no probe storm
        self.assertEqual(len(self.probed), 3)
        clock.now += 3
        monitor.get_route()
        self.assertEqual(len(self.probed), 4)
        monitor.report_failure(network.DIRECT_ROUTE)  # local bypass route says nothing
        clock.now += 10
        monitor.get_route()
        self.assertEqual(len(self.probed), 4)

    def test_refresh_forces_detection(self):
        monitor = self.build([Candidate(None, 'direct')], works=lambda c: True)
        monitor.get_route()
        monitor.refresh()
        self.assertEqual(len(self.probed), 2)

    def test_concurrent_callers_share_one_detection(self):
        monitor = self.build([Candidate(None, 'direct')], works=lambda c: True, delays={None: 0.3})
        results = []
        threads = [threading.Thread(target=lambda: results.append(monitor.get_route())) for _ in range(6)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(len(self.probed), 1)
        self.assertEqual(len({id(route) for route in results}), 1)

    def test_listeners_and_fixed_monitor(self):
        monitor = self.build([Candidate(None, 'direct')], works=lambda c: True)
        seen = []
        monitor.subscribe(seen.append)
        monitor.get_route()
        self.assertEqual(len(seen), 1)
        fixed = FixedMonitor('http://127.0.0.1:7897')
        self.assertEqual(fixed.get_route().mode, 'proxy')
        self.assertEqual(FixedMonitor(None).get_route().label, 'Doğrudan bağlantı')

    def test_route_for_never_detects_for_local_hosts(self):
        calls = []
        previous = network.set_monitor(self.build([Candidate(None, 'direct')], works=lambda c: calls.append(c) or True))
        try:
            route, proxy = network.route_for('http://127.0.0.1:9/file')
            self.assertIsNone(proxy)
            self.assertEqual(calls, [])
            route, proxy = network.route_for('https://example.org/file')
            self.assertEqual(len(calls), 1)
        finally:
            network.set_monitor(previous)

    def test_override_environment_variable(self):
        with patch.dict(os.environ, {'MULTITOOL_PROXY': 'socks5://127.0.0.1:1080'}):
            route = network._initial_monitor().get_route()
        self.assertEqual(route.proxy, 'socks5h://127.0.0.1:1080')
        with patch.dict(os.environ, {'MULTITOOL_PROXY': 'direct'}):
            self.assertEqual(network._initial_monitor().get_route().mode, 'direct')


class _NoContent(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        self.send_response(204 if self.path == '/generate_204' else 200)
        self.send_header('Content-Length', '0')
        self.end_headers()


class ProbeTests(unittest.TestCase):
    def setUp(self):
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), _NoContent)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.base = f'http://127.0.0.1:{self.server.server_address[1]}'

    def test_real_probe_needs_204_and_a_listening_proxy(self):
        self.assertTrue(probe_candidate(Candidate(None, 'direct'), [self.base + '/generate_204'], timeout=2))
        # A captive portal answers 200 with a login page: not internet.
        self.assertFalse(probe_candidate(Candidate(None, 'direct'), [self.base + '/portal'], timeout=2))
        with socket.socket() as closed:
            closed.bind(('127.0.0.1', 0))
            port = closed.getsockname()[1]
        started = time.monotonic()
        self.assertFalse(probe_candidate(Candidate(f'http://127.0.0.1:{port}', 'system'),
                                         [self.base + '/generate_204'], timeout=2))
        self.assertLess(time.monotonic() - started, 1.5)
        # Falls back to the next endpoint when the first one fails.
        self.assertTrue(probe_candidate(Candidate(None, 'direct'),
                                        [f'http://127.0.0.1:{port}/generate_204', self.base + '/generate_204'],
                                        timeout=2))


class NetworkAPITests(IsolatedApp):
    async def test_network_endpoint_and_refresh(self):
        previous = network.set_monitor(FixedMonitor('http://127.0.0.1:7897'))
        try:
            body = (await self.client.get('/api/network')).json()
            self.assertEqual(body['mode'], 'proxy')
            self.assertEqual(body['proxy'], 'http://127.0.0.1:7897')
            self.assertEqual(body['label'], 'Elle ayarlanan proxy (127.0.0.1:7897)')
            self.assertIn('checked_at', body)
            refreshed = await self.client.post('/api/network/refresh')
            self.assertEqual(refreshed.status_code, 200)
            self.assertEqual(refreshed.json()['mode'], 'proxy')
        finally:
            network.set_monitor(previous)


if __name__ == '__main__':
    unittest.main()
