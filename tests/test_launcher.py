"""Dependency-free checks for desktop launch safety; run via unittest or pytest."""
import importlib.util
import io
import json
import os
from pathlib import Path
import tempfile
import types
import unittest
from unittest.mock import patch

# Never let the launcher module point at the user's real data directory / PID file.
_STATE = tempfile.TemporaryDirectory(prefix="mt-launcher-test-")
with patch.dict(os.environ, {"MULTITOOL_DATA_DIR": _STATE.name}):
    spec = importlib.util.spec_from_file_location("transkript_launcher", Path(__file__).resolve().parents[1] / "launch.py")
    launcher = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(launcher)


class LauncherTests(unittest.TestCase):
    def test_health_rejects_another_service(self):
        for data, expected in [
            ({"status": "ok", "app": "multitool", "version": launcher.VERSION}, True),
            ({"status": "ok", "app": "multitool", "version": "2.0.0"}, False),
            ({"status": "ok", "app": "transkript", "version": "1.0.0"}, False),
            ({"status": "ok", "app": "other", "version": "1.0.0"}, False),
            ({"status": "ok", "version": "1.0.0"}, False),
            ({"status": "failed", "app": "transkript", "version": "1.0.0"}, False),
        ]:
            with self.subTest(data=data), patch.object(launcher.OPENER, "open", return_value=io.BytesIO(json.dumps(data).encode())):
                self.assertEqual(launcher.healthy(), expected)

    def test_unreachable_health_is_false(self):
        with patch.object(launcher.OPENER, "open", side_effect=OSError("offline")):
            self.assertFalse(launcher.healthy())

    def test_unknown_process_is_never_owned(self):
        self.assertFalse(launcher.own_process(999999999))

    def test_browser_launch_is_argument_list(self):
        with patch.object(launcher.shutil, "which", side_effect=lambda value: "/usr/bin/brave-origin" if value == "brave-origin" else None), patch.object(launcher, "own_window_python", return_value=None), patch.object(launcher.subprocess, "Popen") as spawn:
            launcher.open_window()
            args = spawn.call_args.args[0]
            self.assertEqual(args[0], "/usr/bin/brave-origin")
            self.assertIn("--app=http://127.0.0.1:8765/", args)
            self.assertTrue(any(value.startswith("--user-data-dir=") for value in args))
            self.assertNotIn("shell", spawn.call_args.kwargs)
            self.assertIn("--class=multitool", args, "name of the desktop file, for the icon on Wayland")

    def test_own_window_is_preferred_and_falls_back(self):
        with patch.object(launcher, "own_window_python", return_value="/usr/bin/python3"), \
                patch.object(launcher.subprocess, "Popen") as spawn, \
                patch.object(launcher, "find_app_browser", return_value="/usr/bin/brave"):
            spawn.return_value.wait.side_effect = launcher.subprocess.TimeoutExpired("x", 1)
            launcher.open_window()
            self.assertEqual(spawn.call_count, 1)
            args = spawn.call_args.args[0]
            self.assertEqual(args[:2], ["/usr/bin/python3", "-I"])
            self.assertEqual(Path(args[2]), launcher.ROOT / "app" / "window.py")
            self.assertEqual(args[3], "http://127.0.0.1:8765/")
            spawn.return_value.wait.side_effect = None
            spawn.return_value.wait.return_value = 1            # Qt could not start
            launcher.open_window()
            self.assertEqual(spawn.call_args.args[0][0], "/usr/bin/brave")
        with patch.dict(launcher.os.environ, {"MULTITOOL_BROWSER_WINDOW": "1"}):
            self.assertIsNone(launcher.own_window_python())

    def test_window_url_carries_job_and_view(self):
        self.assertEqual(launcher.app_url(), "http://127.0.0.1:8765/")
        self.assertEqual(launcher.app_url(view="downloads"), "http://127.0.0.1:8765/?view=downloads")
        self.assertEqual(launcher.app_url("abc-1", "settings"), "http://127.0.0.1:8765/?job=abc-1&view=settings")
        self.assertEqual(launcher.app_url(view="evil"), "http://127.0.0.1:8765/")
        with patch.object(launcher.shutil, "which", side_effect=lambda value: "/usr/bin/brave" if value == "brave" else None), patch.object(launcher, "own_window_python", return_value=None), patch.object(launcher.subprocess, "Popen") as spawn:
            launcher.open_window(job_id="j1", view="transcripts")
            self.assertIn("--app=http://127.0.0.1:8765/?job=j1&view=transcripts", spawn.call_args.args[0])

    def test_state_is_isolated_from_real_data(self):
        self.assertEqual(launcher.STATE, Path(_STATE.name))

    def test_missing_dependencies_do_not_spawn_server(self):
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            python = state / "python"
            python.touch()
            failed = types.SimpleNamespace(returncode=1, stderr="ModuleNotFoundError: uvicorn")
            with patch.object(launcher, "STATE", state), patch.object(launcher, "PID", state / "server.pid"), patch.object(launcher, "PYTHON", python), patch.object(launcher, "healthy", return_value=False), patch.object(launcher.subprocess, "run", return_value=failed), patch.object(launcher.subprocess, "Popen") as spawn, patch.object(launcher.sys, "argv", ["launch.py", "--no-browser"]), patch.object(launcher.sys, "stderr", io.StringIO()):
                self.assertEqual(launcher.main(), 1)
                spawn.assert_not_called()

    def test_stale_pid_does_not_kill_unrelated_process(self):
        with tempfile.TemporaryDirectory() as directory:
            pid = Path(directory) / "server.pid"
            pid.write_text("999999999")
            with patch.object(launcher, "PID", pid), patch.object(launcher.os, "kill") as kill:
                self.assertEqual(launcher.stop(), 0)
                kill.assert_not_called()
                self.assertFalse(pid.exists())


if __name__ == "__main__":
    unittest.main()
