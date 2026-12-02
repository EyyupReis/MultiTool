"""Browser autoload integration, run entirely inside temporary HOME/XDG folders.

Nothing here touches the real ~/.local, the real browser or the real /proc.
"""
import json
import os
from pathlib import Path
import signal
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from app import browser_integration as bi
from app.identity import EXTENSION_ID

SYSTEM_BRAVE = """[Desktop Entry]
Version=1.0
Name=Brave Origin
Exec=brave-origin %U
Terminal=false
Actions=new-window;new-private-window;

[Desktop Action new-window]
Name=New Window
Exec=brave-origin

[Desktop Action new-private-window]
Name=New Private Window
Exec=brave-origin --incognito
"""
FLAGS = '--disable-features=DisableLoadExtensionCommandLineSwitch'


@unittest.skipIf(os.name == 'nt', 'Linux desktop integration')
class Fixture(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='mt-browser-')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.home = self.root / 'home'
        self.system = self.root / 'usr/share'
        self.system_bin = self.root / 'usr/bin'
        for folder in (self.home, self.system / 'applications', self.system_bin):
            folder.mkdir(parents=True)
        self.extension = self.root / 'Multi Tool/browser-extension'
        self.extension.mkdir(parents=True)
        self.env = bi.Environment(
            home=self.home, data_home=self.home / '.local/share', data_dirs=[self.system],
            config_home=self.home / '.config', bin_dir=self.home / '.local/bin',
            path=os.pathsep.join([str(self.home / '.local/bin'), str(self.system_bin)]),
            proc=self.root / 'proc', run_tools=False)
        (self.root / 'proc').mkdir()
        (self.system / 'applications/brave-origin.desktop').write_text(SYSTEM_BRAVE)
        self.trace = self.root / 'trace'
        self.real = self.system_bin / 'brave-origin'
        # Fake "real browser": records its arguments, one per line.
        self.real.write_text('#!/bin/sh\nfor a in "$@"; do printf "%s\\n" "$a"; done > "$MT_TRACE"\n')
        self.real.chmod(0o755)

    @property
    def override(self):
        return self.env.applications / 'brave-origin.desktop'

    @property
    def wrapper(self):
        return self.env.bin_dir / 'brave-origin'

    def exec_lines(self, text):
        return [line[len('Exec='):] for line in text.splitlines() if line.startswith('Exec=')]

    def fake_process(self, pid, exe, args, environ=b'DISPLAY=:1\0WAYLAND_DISPLAY=wayland-0\0CHROME_WRAPPER=x\0'):
        folder = self.env.proc / str(pid)
        folder.mkdir()
        os.symlink(exe, folder / 'exe')
        (folder / 'cmdline').write_bytes(b'\0'.join(arg.encode() for arg in args) + b'\0')
        (folder / 'environ').write_bytes(environ)
        return folder


class ExecRewriteTests(Fixture):
    def test_every_exec_line_gets_flags_after_executable_and_keeps_arguments(self):
        result = bi.configure_autoload(self.extension, env=self.env)
        self.assertEqual(result['configured'], ['brave-origin'])
        text = self.override.read_text()
        quoted = f'"--load-extension={self.extension}"'     # path has a space → whole argument quoted
        self.assertEqual(self.exec_lines(text), [
            f'brave-origin {quoted} {FLAGS} %U',
            f'brave-origin {quoted} {FLAGS}',
            f'brave-origin {quoted} {FLAGS} --incognito',
        ])
        self.assertIn('X-MultiTool-Autoload=3', text.split('[Desktop Action')[0])
        decoded = [token.value for token in bi.split_exec(self.exec_lines(text)[0])]
        self.assertEqual(decoded, ['brave-origin', f'--load-extension={self.extension}', FLAGS, '%U'])
        self.assertTrue(bi.autoload_configured(bi.BROWSER_BY_ID['brave-origin'], self.extension, self.env))

    def test_idempotent_and_replaces_previous_folder(self):
        bi.configure_autoload(self.extension, env=self.env)
        first = self.override.read_text()
        bi.configure_autoload(self.extension, env=self.env)
        self.assertEqual(self.override.read_text(), first)
        moved = self.root / 'moved/browser-extension'
        moved.mkdir(parents=True)
        bi.configure_autoload(moved, env=self.env)
        text = self.override.read_text()
        self.assertNotIn(str(self.extension), text)
        self.assertEqual(self.exec_lines(text)[0], f'brave-origin --load-extension={moved} {FLAGS} %U')
        self.assertEqual(text.count('X-MultiTool-Autoload=3'), 1)

    def test_quoting_and_field_codes(self):
        value = 'env GDK_BACKEND=x11 "/opt/My Browser/brave" --foo=%%x "--bar=a \\\\"b\\\\"" %U'
        rewritten = bi.rewrite_exec(value, '/ext dir$')
        tokens = [token.value for token in bi.split_exec(rewritten)]
        self.assertEqual(tokens, ['env', 'GDK_BACKEND=x11', '/opt/My Browser/brave', '--load-extension=/ext dir$',
                                  FLAGS, '--foo=%x', '--bar=a "b"', '%U'])
        self.assertEqual(bi.rewrite_exec(rewritten, '/ext dir$'), rewritten)
        self.assertEqual(bi.rewrite_exec(rewritten, None, {'/ext dir$'}), value)
        self.assertEqual(bi.rewrite_exec('flatpak run com.brave.Browser %U', '/x'), 'flatpak run com.brave.Browser %U')

    def test_foreign_load_extension_folders_are_kept(self):
        rewritten = bi.rewrite_exec('chromium --load-extension=/other/ext %U', '/mt/ext')
        self.assertEqual(rewritten, f'chromium --load-extension=/mt/ext,/other/ext {FLAGS} %U')
        self.assertEqual(bi.rewrite_exec(rewritten, None, {'/mt/ext'}), 'chromium --load-extension=/other/ext %U')

    def test_existing_user_override_is_extended_and_restored(self):
        user = SYSTEM_BRAVE.replace('Name=Brave Origin', 'Name=Benim Brave').replace('%U', '--force-dark-mode %U')
        self.override.parent.mkdir(parents=True)
        self.override.write_text(user)
        bi.configure_autoload(self.extension, env=self.env)
        text = self.override.read_text()
        self.assertIn('Name=Benim Brave', text)
        self.assertIn('X-MultiTool-Autoload-Base=user', text)
        self.assertIn(f'{FLAGS} --force-dark-mode %U', text)
        bi.configure_autoload(self.extension, env=self.env)            # still user-based on refresh
        self.assertIn('Name=Benim Brave', self.override.read_text())
        self.assertEqual(bi.remove_autoload(self.env), [str(self.override), str(self.wrapper)])
        self.assertEqual(self.override.read_text(), user)

    def test_remove_deletes_only_marked_files(self):
        bi.configure_autoload(self.extension, env=self.env)
        foreign = self.env.applications / 'brave-browser.desktop'
        foreign.write_text('[Desktop Entry]\nExec=brave --load-extension=/x\n')
        removed = bi.remove_autoload(self.env)
        self.assertIn(str(self.override), removed)
        self.assertIn(str(self.wrapper), removed)
        self.assertFalse(self.override.exists())
        self.assertFalse(self.wrapper.exists())
        self.assertTrue(foreign.exists())
        self.assertEqual(bi.remove_autoload(self.env), [])


class WrapperTests(Fixture):
    def run_wrapper(self, *args):
        subprocess.run([str(self.wrapper), *args], env={'MT_TRACE': str(self.trace), 'PATH': '/usr/bin:/bin'},
                       check=True, timeout=10)
        return self.trace.read_text().splitlines()

    def test_wrapper_adds_flags_except_for_separate_profiles(self):
        bi.configure_autoload(self.extension, env=self.env)
        self.assertTrue(os.access(self.wrapper, os.X_OK))
        self.assertIn(f'MT_REAL_BROWSER={self.real}', self.wrapper.read_text())
        self.assertEqual(self.run_wrapper('https://a b'), [f'--load-extension={self.extension}', FLAGS, 'https://a b'])
        self.assertEqual(self.run_wrapper(), [f'--load-extension={self.extension}', FLAGS])
        for args in (['--app=http://127.0.0.1:8765/', '--user-data-dir=/tmp/p'], ['--user-data-dir=/p'],
                     ['--headless=new', 'x'], ['--headless'], ['--load-extension=/other']):
            self.assertEqual(self.run_wrapper(*args), args)

    def test_wrapper_resolves_real_binary_outside_its_own_folder(self):
        self.env.bin_dir.mkdir(parents=True)
        bi.configure_autoload(self.extension, env=self.env)
        bi.configure_autoload(self.extension, env=self.env)        # our own wrapper is never "the real binary"
        self.assertIn(f'MT_REAL_BROWSER={self.real}', self.wrapper.read_text())

    def test_never_overwrites_foreign_files(self):
        self.env.bin_dir.mkdir(parents=True)
        self.wrapper.write_text('#!/bin/sh\necho kullanıcının betiği\n')
        result = bi.configure_autoload(self.extension, env=self.env)
        self.assertEqual(self.wrapper.read_text(), '#!/bin/sh\necho kullanıcının betiği\n')
        self.assertEqual(result['skipped'], [str(self.wrapper)])
        self.assertEqual(result['configured'], ['brave-origin'])            # desktop entry still done
        self.wrapper.unlink()
        os.symlink(self.real, self.wrapper)
        bi.configure_autoload(self.extension, env=self.env)
        self.assertTrue(self.wrapper.is_symlink())
        bi.remove_autoload(self.env)
        self.assertTrue(self.wrapper.is_symlink())

    def test_not_installed_browsers_are_left_alone(self):
        (self.system / 'applications/brave-origin.desktop').unlink()
        self.real.unlink()
        result = bi.configure_autoload(self.extension, env=self.env)
        self.assertEqual(result['configured'], [])
        self.assertFalse(self.env.applications.exists())


class StatusTests(Fixture):
    def write_preferences(self, path, profile='Default', **entry):
        folder = self.env.config_home / 'BraveSoftware/Brave-Origin' / profile
        folder.mkdir(parents=True, exist_ok=True)
        settings = {EXTENSION_ID: {'path': str(path), 'location': 4, 'disable_reasons': [], **entry}}
        (folder / 'Preferences').write_text(json.dumps({'extensions': {'settings': settings}}))

    def brave(self):
        return next(item for item in bi.status(self.extension, self.env) if item['id'] == 'brave-origin')

    def test_status_reports_installed_configured_running_loaded(self):
        item = self.brave()
        self.assertEqual(item, {'id': 'brave-origin', 'name': 'Brave Origin', 'installed': True,
                                'autoload_configured': False, 'running': False, 'loaded': None})
        bi.configure_autoload(self.extension, env=self.env)
        self.fake_process(100, '/opt/brave-origin-bin/brave', ['/opt/brave-origin-bin/brave'])
        self.fake_process(101, '/opt/brave-origin-bin/brave', ['/opt/brave-origin-bin/brave --type=renderer --x'])
        self.fake_process(102, '/opt/brave-origin-bin/brave',
                          ['/opt/brave-origin-bin/brave', '--app=http://127.0.0.1:8765/', '--user-data-dir=/p'])
        self.fake_process(103, '/opt/brave-origin-bin/chrome_crashpad_handler', ['crashpad'])
        self.assertEqual(bi.main_processes(bi.BROWSER_BY_ID['brave-origin'], self.env), [100])
        item = self.brave()
        self.assertTrue(item['autoload_configured'])
        self.assertTrue(item['running'])
        self.assertIs(item['loaded'], None)                     # no Preferences yet
        self.write_preferences('/somewhere/else')
        self.assertIs(self.brave()['loaded'], False)
        self.write_preferences(self.extension, disable_reasons=[1])
        self.assertIs(self.brave()['loaded'], False)
        self.write_preferences(self.extension)
        self.assertIs(self.brave()['loaded'], True)
        self.assertEqual(bi.main_processes(bi.BROWSER_BY_ID['brave'], self.env), [])

    def test_loaded_from_command_line_and_last_used_profile(self):
        self.fake_process(100, '/opt/brave-origin-bin/brave', ['/opt/brave-origin-bin/brave', f'--load-extension=/a,{self.extension}'])
        self.assertIs(self.brave()['loaded'], True)
        (self.env.proc / '100/cmdline').write_bytes(b'/opt/brave-origin-bin/brave\0')
        root = self.env.config_home / 'BraveSoftware/Brave-Origin'
        root.mkdir(parents=True)
        (root / 'Local State').write_text(json.dumps({'profile': {'last_used': 'Profile 1'}}))
        self.write_preferences(self.extension, profile='Profile 1')
        self.assertIs(self.brave()['loaded'], True)

    def test_installed_first(self):
        items = bi.status(self.extension, self.env)
        self.assertEqual(items[0]['id'], 'brave-origin')
        self.assertEqual({item['id'] for item in items}, set(bi.BROWSER_BY_ID))


class RestartTests(Fixture):
    def test_restart_signals_only_main_process_and_relaunches_with_flags(self):
        self.fake_process(100, '/opt/brave-origin-bin/brave', ['/opt/brave-origin-bin/brave'])
        self.fake_process(102, '/opt/brave-origin-bin/brave', ['/opt/brave-origin-bin/brave', '--user-data-dir=/p'])
        signalled = []

        def fake_kill(pid, sig):
            signalled.append((pid, sig))
            for child in (self.env.proc / str(pid)).iterdir():
                child.unlink()
            (self.env.proc / str(pid)).rmdir()

        with patch.object(bi.os, 'kill', side_effect=fake_kill), patch.object(bi, '_spawn') as spawn, \
                patch.object(bi.time, 'sleep'):
            self.assertTrue(bi.restart_browser('brave-origin', self.extension, self.env))
        self.assertEqual(signalled, [(100, signal.SIGTERM)])
        command, environment, cwd = spawn.call_args.args
        self.assertEqual(command, [str(self.real), f'--load-extension={self.extension}', FLAGS, '--restore-last-session'])
        self.assertEqual(environment['WAYLAND_DISPLAY'], 'wayland-0')
        self.assertNotIn('CHROME_WRAPPER', environment)
        self.assertEqual(cwd, self.home)

    def test_restart_gives_up_without_forcing(self):
        self.fake_process(100, '/opt/brave-origin-bin/brave', ['/opt/brave-origin-bin/brave'])
        with patch.object(bi.os, 'kill') as kill, patch.object(bi, '_spawn') as spawn:
            self.assertFalse(bi.restart_browser('brave-origin', self.extension, self.env, timeout=0.3))
        kill.assert_called_once_with(100, signal.SIGTERM)
        spawn.assert_not_called()

    def test_not_running_is_not_restarted(self):
        with patch.object(bi.os, 'kill') as kill, patch.object(bi, '_spawn') as spawn:
            self.assertFalse(bi.restart_browser('brave-origin', self.extension, self.env))
            self.assertFalse(bi.restart_browser('evil', self.extension, self.env))
        kill.assert_not_called()
        spawn.assert_not_called()


class ApiTests(unittest.TestCase):
    def setUp(self):
        from app.api import system
        from fastapi import FastAPI
        self.system = system
        application = FastAPI()
        application.include_router(system.router)
        self.client = TestClient(application)
        self.folder = str(system.desktop.EXTENSION_FOLDER)
        self.browsers = [
            {'id': 'brave-origin', 'name': 'Brave Origin', 'installed': True, 'autoload_configured': True,
             'running': True, 'loaded': False},
            {'id': 'chromium', 'name': 'Chromium', 'installed': True, 'autoload_configured': True,
             'running': True, 'loaded': True},
            {'id': 'google-chrome', 'name': 'Google Chrome', 'installed': True, 'autoload_configured': True,
             'running': False, 'loaded': None},
        ]
        for target, value in [('status', lambda folder: self.browsers), ('auto_supported', lambda: True)]:
            patcher = patch.object(bi, target, side_effect=value)
            patcher.start()
            self.addCleanup(patcher.stop)
        native = patch.object(system, '_install_native_host')
        self.native = native.start()
        self.addCleanup(native.stop)

    def test_status_shape(self):
        response = self.client.get('/api/extension/status')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {'folder': self.folder, 'browsers': self.browsers, 'auto_supported': True})

    def test_install_without_restart(self):
        configured = {'supported': True, 'configured': ['brave-origin', 'chromium', 'google-chrome'],
                      'files': [], 'skipped': [], 'errors': []}
        with patch.object(bi, 'configure_autoload', return_value=configured) as configure, \
                patch.object(bi, 'restart_browser') as restart:
            body = self.client.post('/api/extension/install', json={}).json()
        configure.assert_called_once_with(self.system.desktop.EXTENSION_FOLDER, None)
        restart.assert_not_called()
        self.native.assert_called_once()
        self.assertEqual(body['configured'], ['brave-origin', 'chromium', 'google-chrome'])
        self.assertEqual(body['restarted'], [])
        self.assertEqual(body['needs_restart'], ['brave-origin'])          # chromium already loaded, chrome closed
        self.assertEqual(body['folder'], self.folder)
        self.assertTrue(any(self.folder in step for step in body['manual_steps']))
        self.assertTrue(any('Paketlenmemiş öğe yükle' in step for step in body['manual_steps']))

    def test_install_with_restart_and_browser_alias(self):
        configured = {'supported': True, 'configured': ['brave-origin'], 'files': [], 'skipped': [], 'errors': []}
        with patch.object(bi, 'configure_autoload', return_value=configured) as configure, \
                patch.object(bi, 'restart_browser', return_value=True) as restart:
            body = self.client.post('/api/extension/install', json={'restart': True, 'browser': 'brave-origin'}).json()
        configure.assert_called_once_with(self.system.desktop.EXTENSION_FOLDER, ['brave-origin'])
        restart.assert_called_once_with('brave-origin', self.system.desktop.EXTENSION_FOLDER)
        self.assertEqual((body['restarted'], body['needs_restart']), (['brave-origin'], []))
        with patch.object(bi, 'configure_autoload', return_value=configured) as configure, \
                patch.object(bi, 'restart_browser', return_value=False):
            body = self.client.post('/api/extension/install', json={'restart': True, 'browser': 'chrome'}).json()
        configure.assert_called_once_with(self.system.desktop.EXTENSION_FOLDER, ['google-chrome'])
        self.assertEqual((body['restarted'], body['needs_restart']), ([], ['brave-origin']))
        bad = self.client.post('/api/extension/install', json={'browser': 'evil; rm -rf'})
        self.assertEqual(bad.status_code, 422)

    def test_install_on_unsupported_system_returns_manual_steps(self):
        with patch.object(bi, 'auto_supported', return_value=False), \
                patch.object(bi, 'configure_autoload') as configure:
            body = self.client.post('/api/extension/install', json={'restart': True}).json()
        configure.assert_not_called()
        self.assertEqual(body['configured'], [])
        self.assertEqual(len(body['manual_steps']), len(bi.MANUAL_STEPS_TEMPLATE))


class ManifestTests(unittest.TestCase):
    def test_content_script_excluded_from_multitool_window(self):
        manifest = json.loads((bi.ROOT / 'browser-extension/manifest.json').read_text())
        self.assertEqual(manifest['content_scripts'][0]['exclude_matches'],
                         ['http://127.0.0.1:8765/*', 'http://localhost:8765/*'])


if __name__ == '__main__':
    unittest.main()
