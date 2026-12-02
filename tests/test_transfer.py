"""Transport recovery tests use deterministic downloader fixtures; no real network."""
import errno
import itertools
import types
from pathlib import Path
import socket
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import httpx
from app.engine import _download, validate_options
from app.transfer import is_network_error


class StatusError(Exception):
    def __init__(self, status):
        super().__init__('fixture HTTP error')
        self.status = status


class TransferTests(unittest.TestCase):
    def test_retry_classification_distinguishes_transport_and_permanent_failures(self):
        for error in [ConnectionError('offline'), TimeoutError('timeout'), socket.gaierror('DNS'),
                      OSError(errno.ENETUNREACH, 'network down'), httpx.ConnectError('connect'),
                      StatusError(408), StatusError(429), StatusError(503)]:
            with self.subTest(error=type(error).__name__, status=getattr(error, 'status', None)):
                self.assertTrue(is_network_error(error))
        for error in [StatusError(401), StatusError(403), StatusError(404),
                      OSError(errno.ENOSPC, 'disk full'), PermissionError('local permission'),
                      ValueError('invalid source')]:
            with self.subTest(error=type(error).__name__, status=getattr(error, 'status', None)):
                self.assertFalse(is_network_error(error))

    def test_wrapped_transport_errors_are_found_without_looping_on_cycles(self):
        inner = ConnectionError('offline')
        outer = RuntimeError('wrapped download failure')
        outer.__cause__ = inner
        self.assertTrue(is_network_error(outer))
        cyclic = ValueError('cycle')
        cyclic.__cause__ = cyclic
        self.assertFalse(is_network_error(cyclic))

    def test_tls_trust_failure_is_not_retried_as_offline(self):
        import ssl
        error = httpx.ConnectError('Connection failed')
        error.__cause__ = ssl.SSLCertVerificationError('certificate not trusted')
        self.assertFalse(is_network_error(error))

    def test_transient_media_failure_retries_same_candidate_and_preserves_partial(self):
        calls, configs, updates = [], [], []
        class Downloader:
            def __init__(self, config):
                self.config = config
                configs.append(config)
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False
            def extract_info(self, url, **kwargs):
                calls.append((url, kwargs))
                path = Path(self.config['outtmpl'].replace('%(ext)s', 'opus'))
                partial = path.with_suffix('.opus.part')
                hook = self.config['progress_hooks'][0]
                if len(calls) == 1:
                    partial.write_bytes(b'abc')
                    hook({'status': 'downloading', 'downloaded_bytes': 3, 'speed': None, 'eta': None})
                    raise ConnectionError('fixture temporary connection drop')
                if partial.read_bytes() != b'abc':
                    raise AssertionError('downloaded prefix was not retained')
                path.write_bytes(partial.read_bytes() + b'def')
                hook({'status': 'finished', 'downloaded_bytes': 6, 'total_bytes': 6, 'speed': 0, 'eta': 0})
                return {'title': 'Lecture', 'filepath': str(path)}
            def prepare_filename(self, info):
                return info['filepath']
        # Hermetic: the real route detection (system proxy / VPN / direct) must not change the outcome.
        fixed_route = (types.SimpleNamespace(label='Doğrudan bağlantı'), None)
        with tempfile.TemporaryDirectory() as temp, patch('yt_dlp.YoutubeDL', Downloader), patch('app.engine.time.sleep'), \
                patch('app.engine.time.monotonic', side_effect=itertools.count(100, 2)), \
                patch('app.network.route_for', return_value=fixed_route), patch('app.network.report_failure'):
            source, title = _download('https://media.example/lecture.opus', Path(temp), validate_options({}),
                                      lambda **fields: updates.append(fields))
            self.assertEqual(source.read_bytes(), b'abcdef')
            self.assertEqual(title, 'Lecture')
            self.assertEqual(len(calls), 2)
            self.assertEqual(calls[0], calls[1])
            self.assertEqual(len(configs), 1, 'transport retry must keep the same candidate context')
            self.assertTrue(configs[0]['continuedl'])
            self.assertFalse(configs[0]['overwrites'])
            waiting = [u for u in updates if u.get('status') == 'waiting_network']
            self.assertTrue(waiting)
            self.assertTrue(all(u['download']['downloaded_bytes'] == 3 for u in waiting))
            self.assertTrue(all(u['download']['percent'] is None for u in waiting))
            self.assertTrue(all(u['download']['total_bytes'] is None for u in waiting))
            self.assertTrue(all(u['download']['eta_seconds'] is None for u in waiting))
            self.assertEqual(updates[-1]['download']['state'], 'complete')
            self.assertEqual(updates[-1]['download']['percent'], 100)

    def test_unauthorized_source_uses_bounded_fallback_without_network_retry(self):
        calls, configs, updates = [], [], []
        class Downloader:
            def __init__(self, config):
                configs.append(config)
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False
            def extract_info(self, url, **kwargs):
                calls.append((url, kwargs))
                raise StatusError(401)
        with tempfile.TemporaryDirectory() as temp, patch('yt_dlp.YoutubeDL', Downloader), patch('app.engine.time.sleep') as sleep:
            with self.assertRaisesRegex(RuntimeError, 'Bağlantı alınamadı'):
                _download('https://media.example/lecture.opus', Path(temp), validate_options({}),
                          lambda **fields: updates.append(fields))
            self.assertEqual(len(calls), 2)
            self.assertEqual(len(configs), 2)
            self.assertFalse(calls[0][1]['force_generic_extractor'])
            self.assertTrue(calls[1][1]['force_generic_extractor'])
            self.assertNotEqual(configs[0]['outtmpl'], configs[1]['outtmpl'])
            self.assertFalse(any(u.get('status') == 'waiting_network' for u in updates))
            sleep.assert_not_called()


if __name__ == '__main__':
    unittest.main()
