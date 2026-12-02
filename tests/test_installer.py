"""Exercise the real shell installer in disposable fixtures with fake external tools."""
from pathlib import Path
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

PROJECT = Path(__file__).resolve().parents[1]


@unittest.skipIf(os.name == 'nt', 'Arch shell installer; Windows uses setup.ps1')
class InstallerTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix='transkript-installer-test-')
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.project = self.root / 'project with spaces'
        self.project.mkdir()
        shutil.copyfile(PROJECT / 'setup.sh', self.project / 'setup.sh')
        self.tools = self.root / 'tools'
        self.tools.mkdir()
        self.trace = self.root / 'trace'
        self.env = os.environ.copy()
        self.env.update(PATH=f'{self.tools}:/usr/bin:/bin', HOME=str(self.root / 'home'), XDG_DATA_HOME=str(self.root / 'data'), XDG_CACHE_HOME=str(self.root / 'cache'), TEST_TRACE=str(self.trace))
        self.user_data = self.root / 'data/transkript/jobs/test-job/job.json'
        self.user_data.parent.mkdir(parents=True)
        self.user_data.write_text('{"text":"Ders geçmişi"}')
        self.model = self.root / 'cache/transkript/models/existing-model'
        self.model.parent.mkdir(parents=True)
        self.model.write_text('model cache')
        self.runtime_script = '#!/bin/bash\nprintf "runtime:%s\\n" "$*" >> "$TEST_TRACE"\nexit "${RUNTIME_RESULT:-0}"\n'
        self.write_tool('python3', '#!/bin/bash\nprintf "preflight\\n" >> "$TEST_TRACE"\ncat >/dev/null\nexit "${PREFLIGHT_RESULT:-0}"\n')
        self.write_tool('uv', f'''#!{sys.executable}
import os
from pathlib import Path
import sys
with open(os.environ['TEST_TRACE'], 'a') as out:
    out.write('uv:' + ' '.join(sys.argv[1:]) + '\\n')
root = Path.cwd()
(root / '.venv/bin').mkdir(parents=True, exist_ok=True)
(root / '.venv/partial-install').write_text('new')
if os.environ.get('UV_RESULT'):
    raise SystemExit(int(os.environ['UV_RESULT']))
python = root / '.venv/bin/python'
python.write_text({self.runtime_script!r})
python.chmod(0o755)
''')
        self.write_tool('ffmpeg', '#!/bin/bash\nexit 0\n')
        self.write_tool('flock', '#!/bin/bash\nexit "${FLOCK_RESULT:-0}"\n')
        (self.project / 'install.sh').write_text('#!/bin/bash\nprintf "desktop-install\\n" >> "$TEST_TRACE"\nexit "${INSTALL_RESULT:-0}"\n')
        self.old_runtime = self.project / '.venv'
        (self.old_runtime / 'bin').mkdir(parents=True)
        (self.old_runtime / 'old-marker').write_text('existing environment')
        (self.old_runtime / 'bin/python').write_text(self.runtime_script)
        (self.old_runtime / 'bin/python').chmod(0o755)

    def write_tool(self, name, content):
        path = self.tools / name
        path.write_text(content)
        path.chmod(0o755)

    def run_setup(self, *arguments, **overrides):
        env = self.env | overrides
        return subprocess.run(['/bin/bash', str(self.project / 'setup.sh'), *arguments], cwd=self.root, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=20)

    def assert_data_preserved(self):
        self.assertEqual(self.user_data.read_text(), '{"text":"Ders geçmişi"}')
        self.assertEqual(self.model.read_text(), 'model cache')

    def test_help_does_not_run_tools_or_touch_runtime(self):
        result = self.run_setup('--help')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('--reinstall', result.stdout)
        self.assertFalse(self.trace.exists())
        self.assertTrue((self.old_runtime / 'old-marker').exists())

    def test_unknown_argument_rejected_before_changes(self):
        result = self.run_setup('--erase-everything')
        self.assertEqual(result.returncode, 2)
        self.assertIn('Bilinmeyen', result.stderr)
        self.assertFalse(self.trace.exists())
        self.assert_data_preserved()

    def test_failed_preflight_preserves_existing_runtime(self):
        result = self.run_setup('--reinstall', PREFLIGHT_RESULT='1')
        self.assertEqual(result.returncode, 1)
        self.assertTrue((self.old_runtime / 'old-marker').exists())
        self.assertNotIn('uv:', self.trace.read_text())
        self.assertFalse(list(self.project.glob('.venv.rollback.*')))
        self.assert_data_preserved()

    def test_reinstall_rolls_back_partial_environment_when_uv_fails(self):
        result = self.run_setup('--reinstall', '--offline', '--no-browser', UV_RESULT='17')
        self.assertEqual(result.returncode, 17, result.stderr)
        self.assertTrue((self.old_runtime / 'old-marker').exists())
        self.assertFalse((self.old_runtime / 'partial-install').exists())
        self.assertIn('geri yüklendi', result.stderr)
        self.assertFalse(list(self.project.glob('.venv.rollback.*')))
        self.assert_data_preserved()

    def test_successful_reinstall_replaces_runtime_preserves_user_data(self):
        result = self.run_setup('--reinstall', '--offline', '--no-browser')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse((self.old_runtime / 'old-marker').exists())
        self.assertTrue((self.old_runtime / 'partial-install').exists())
        trace = self.trace.read_text()
        self.assertIn('uv:sync --locked --offline', trace)
        self.assertIn('runtime:launch.py --stop', trace)
        self.assertIn('runtime:launch.py --no-browser', trace)
        self.assertIn('desktop-install', trace)
        self.assertFalse(list(self.project.glob('.venv.rollback.*')))
        self.assert_data_preserved()

    def test_desktop_install_failure_also_restores_previous_runtime(self):
        result = self.run_setup('--reinstall', '--no-browser', INSTALL_RESULT='12')
        self.assertEqual(result.returncode, 12, result.stderr)
        self.assertTrue((self.old_runtime / 'old-marker').exists())
        self.assertFalse((self.old_runtime / 'partial-install').exists())
        self.assertNotIn('runtime:launch.py --no-browser', self.trace.read_text())
        self.assert_data_preserved()


if __name__ == '__main__':
    unittest.main()
