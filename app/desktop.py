"""Desktop integration: app / mini windows, notifications, files, virus scan, power.

Every external program is started with an argument list (never a shell) and fully
detached from the server process.

Environment switches (for test / development servers):

* ``MULTITOOL_NO_WINDOWS=1``  never open app or mini windows and never show desktop
  notifications (calls return ``False``).
* ``MULTITOOL_NO_POWER=1``    never suspend / power off; the action is only logged.
* ``MULTITOOL_URL``           base address used for windows (default ``http://127.0.0.1:8765``).

Tests replace :data:`window_opener` / :data:`power_executor` (see :func:`set_window_opener`).
"""
from __future__ import annotations

import importlib.util
import logging
import os
from pathlib import Path
import shutil
import subprocess
import sys
import threading
from types import ModuleType
from typing import Callable
from urllib.parse import urlencode

ROOT = Path(__file__).resolve().parent.parent
EXTENSION_FOLDER = ROOT / 'browser-extension'

# (name, executables, extensions-page scheme) in preference order.
BROWSERS: list[tuple[str, tuple[str, ...], str]] = [
    ('brave-origin', ('brave-origin', 'brave-origin-beta', 'brave-origin-nightly'), 'brave'),
    ('brave', ('brave', 'brave-browser', 'brave-bin'), 'brave'),
    ('chromium', ('chromium', 'chromium-browser'), 'chrome'),
    ('chrome', ('google-chrome', 'google-chrome-stable'), 'chrome'),
    ('edge', ('microsoft-edge', 'microsoft-edge-stable'), 'edge'),
]
WINDOWS_BROWSERS = {
    'brave-origin': ['BraveSoftware/Brave-Origin/Application/brave.exe'],
    'brave': ['BraveSoftware/Brave-Browser/Application/brave.exe'],
    'chromium': ['Chromium/Application/chrome.exe'],
    'chrome': ['Google/Chrome/Application/chrome.exe'],
    'edge': ['Microsoft/Edge/Application/msedge.exe'],
}

_launcher: ModuleType | None = None


def _detached_popen(arguments: list[str]) -> None:
    kwargs: dict = {'stdin': subprocess.DEVNULL, 'stdout': subprocess.DEVNULL, 'stderr': subprocess.DEVNULL}
    if os.name == 'nt':
        kwargs['creationflags'] = getattr(subprocess, 'DETACHED_PROCESS', 0) | getattr(subprocess, 'CREATE_NO_WINDOW', 0)
    else:
        kwargs['start_new_session'] = True
    subprocess.Popen(arguments, **kwargs)


def launcher() -> ModuleType:
    """The project's ``launch.py`` module (imported once)."""
    global _launcher
    if _launcher is None:
        spec = importlib.util.spec_from_file_location('multitool_launch', ROOT / 'launch.py')
        if spec is None or spec.loader is None:
            raise ImportError('launch.py bulunamadı.')
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        _launcher = module
    return _launcher


def windows_disabled() -> bool:
    return os.getenv('MULTITOOL_NO_WINDOWS', '').strip().lower() in {'1', 'true', 'yes', 'on'}


def app_base_url() -> str:
    return (os.getenv('MULTITOOL_URL') or 'http://127.0.0.1:8765').rstrip('/')


MINI_WINDOW_SIZE = '560,460'


def _launch_window(url: str, size: str) -> None:
    launcher().open_url_window(url, size)


# (url, "width,height") -> None. Replaced in tests so no real window is ever spawned.
window_opener: Callable[[str, str], None] = _launch_window


def set_window_opener(opener: Callable[[str, str], None] | None) -> Callable[[str, str], None]:
    """Install a window opener (``None`` restores the real one); returns the previous one."""
    global window_opener
    previous = window_opener
    window_opener = opener or _launch_window
    return previous


def mini_url(download_id: str | None = None, add_url: str | None = None, *, group: str | None = None,
             collection: str | None = None) -> str:
    """``/mini?id=`` (one download), ``?add=`` (add a link), ``?group=`` / ``?collection=`` (a whole list)."""
    query = {'id': download_id} if download_id else {'add': add_url} if add_url else \
        {'group': group} if group else {'collection': collection} if collection else {}
    return app_base_url() + '/mini' + ('?' + urlencode(query) if query else '')


def open_mini_window(download_id: str | None = None, add_url: str | None = None) -> bool:
    """Open the IDM-style mini window (560×460) in the MT browser profile."""
    if windows_disabled():
        return False
    try:
        window_opener(mini_url(download_id, add_url), MINI_WINDOW_SIZE)
        return True
    except Exception:
        logging.exception('Mini indirme penceresi açılamadı.')
        return False


def open_mini_window_async(download_id: str | None = None, add_url: str | None = None) -> None:
    threading.Thread(target=open_mini_window, args=(download_id, add_url), daemon=True,
                     name='mt-mini-window').start()


def open_group_window(group: str | None = None, collection: str | None = None) -> bool:
    """The progress window of a whole playlist / channel."""
    if windows_disabled():
        return False
    try:
        window_opener(mini_url(group=group, collection=collection), MINI_WINDOW_SIZE)
        return True
    except Exception:
        logging.exception('Liste ilerleme penceresi açılamadı.')
        return False


def notify(title: str, body: str = '') -> bool:
    """Desktop notification (``notify-send`` on Linux); False when unavailable/disabled."""
    if windows_disabled() or os.name == 'nt':
        return False
    tool = shutil.which('notify-send')
    if not tool:
        return False
    try:
        _detached_popen([tool, '--app-name=MultiTool', '--icon=multitool', title, body[:300]])
        return True
    except OSError:
        return False


def clamscan_path() -> str | None:
    return shutil.which('clamscan')


def scan_file(path: Path, timeout: float = 1800.0) -> dict:
    """Scan ``path`` with ClamAV → ``{"status": "clean|infected|error", "detail": ""}``."""
    tool = clamscan_path()
    if not tool:
        return {'status': 'error', 'detail': 'ClamAV (clamscan) kurulu değil.'}
    try:
        result = subprocess.run([tool, '--no-summary', '--stdout', str(path)], stdin=subprocess.DEVNULL,
                                capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return {'status': 'error', 'detail': 'Virüs taraması zaman aşımına uğradı.'}
    except OSError as exc:
        return {'status': 'error', 'detail': f'Virüs taraması başlatılamadı ({exc.strerror or exc}).'}
    if result.returncode == 0:
        return {'status': 'clean', 'detail': 'Tehdit bulunmadı.'}
    if result.returncode == 1:
        found = [line.rsplit(':', 1)[-1].replace('FOUND', '').strip()
                 for line in result.stdout.splitlines() if line.rstrip().endswith('FOUND')]
        return {'status': 'infected', 'detail': ', '.join(found)[:300] or 'Tehdit bulundu.'}
    return {'status': 'error', 'detail': 'Virüs taraması tamamlanamadı.'}


def power_command(action: str) -> list[str]:
    """Command for ``sleep`` / ``shutdown`` on this platform."""
    if os.name == 'nt':
        return ['shutdown', '/h'] if action == 'sleep' else ['shutdown', '/s', '/t', '0']
    return ['systemctl', 'suspend' if action == 'sleep' else 'poweroff']


def _run_power(action: str) -> None:
    if action not in {'sleep', 'shutdown'}:
        raise ValueError(action)
    if os.getenv('MULTITOOL_NO_POWER', '').strip().lower() in {'1', 'true', 'yes', 'on'}:
        logging.warning('Güç eylemi atlandı (MULTITOOL_NO_POWER): %s', action)
        return
    _detached_popen(power_command(action))


# action ("sleep" | "shutdown") -> None. Tests always replace it.
power_executor: Callable[[str], None] = _run_power


def open_app_window(job: str | None = None, view: str | None = None) -> bool:
    """Open (or focus) the MT app window; returns False when it could not be started."""
    if windows_disabled():
        return False
    try:
        launcher().open_window(job_id=job, view=view)
        return True
    except Exception:
        logging.exception('MT penceresi açılamadı.')
        return False


def open_in_browser(url: str) -> bool:
    """Open a page in the user's own browser."""
    if windows_disabled():
        return False
    try:
        if os.name != 'nt' and shutil.which('xdg-open'):
            _detached_popen(['xdg-open', url])
            return True
        import webbrowser
        return webbrowser.open(url)
    except OSError:
        logging.exception('Tarayıcı açılamadı.')
        return False


def open_path(path: Path) -> None:
    """Open a file with the system default application."""
    if os.name == 'nt':
        os.startfile(str(path))  # type: ignore[attr-defined]
    elif sys.platform == 'darwin':
        _detached_popen(['open', str(path)])
    else:
        _detached_popen(['xdg-open', str(path)])


def reveal_path(path: Path) -> None:
    """Show the file selected in the file manager (folder fallback)."""
    if os.name == 'nt':
        _detached_popen(['explorer', '/select,', str(path)])
        return
    if sys.platform == 'darwin':
        _detached_popen(['open', '-R', str(path)])
        return
    gdbus = shutil.which('gdbus')
    if gdbus:
        try:
            result = subprocess.run(
                [gdbus, 'call', '--session', '--dest', 'org.freedesktop.FileManager1',
                 '--object-path', '/org/freedesktop/FileManager1',
                 '--method', 'org.freedesktop.FileManager1.ShowItems', f"['{path.resolve().as_uri()}']", ''],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5)
            if result.returncode == 0:
                return
        except (OSError, subprocess.SubprocessError):
            pass
    _detached_popen(['xdg-open', str(path.parent)])


def find_browser(preferred: str | None = None) -> tuple[str, str, str] | None:
    """Return ``(name, executable, scheme)`` of the first installed Chromium-family browser."""
    order = sorted(BROWSERS, key=lambda item: item[0] != preferred) if preferred else BROWSERS
    for name, executables, scheme in order:
        for executable in executables:
            found = shutil.which(executable)
            if found:
                return name, found, scheme
        if os.name == 'nt':
            roots = [Path(os.getenv('PROGRAMFILES', 'C:/Program Files')),
                     Path(os.getenv('PROGRAMFILES(X86)', 'C:/Program Files (x86)')),
                     Path(os.getenv('LOCALAPPDATA', Path.home() / 'AppData/Local'))]
            for root in roots:
                for relative in WINDOWS_BROWSERS.get(name, []):
                    if (root / relative).is_file():
                        return name, str(root / relative), scheme
        elif name == 'brave' and Path('/opt/brave-bin/brave').exists():
            return name, '/opt/brave-bin/brave', scheme
    return None


def open_extensions_page(preferred: str | None = None) -> dict:
    """Open ``<scheme>://extensions`` in the first installed browser."""
    found = find_browser(preferred)
    result = {'opened': False, 'browser': None, 'folder': str(EXTENSION_FOLDER), 'url': None}
    if not found:
        return result
    name, executable, scheme = found
    url = f'{scheme}://extensions'
    result.update(browser=name, url=url)
    try:
        _detached_popen([executable, url])
        result['opened'] = True
    except OSError:
        logging.exception('Tarayıcı açılamadı.')
    return result


# --------------------------------------------------------------------------- folder chooser
PICK_FOLDER_TIMEOUT = 30 * 60
_picker_lock = threading.Lock()


def folder_picker_command(initial: str, title: str) -> list[str] | None:
    """Argument list of the native "choose folder" dialog, or ``None`` when none exists.

    KDE → kdialog, other Linux desktops → zenity (or kdialog / yad), Windows → PowerShell
    FolderBrowserDialog, macOS → osascript. The dialog prints the chosen path on stdout.
    """
    initial = initial if initial and os.path.isdir(initial) else str(Path.home())
    if os.name == 'nt':
        script = (
            'Add-Type -AssemblyName System.Windows.Forms;'
            '$d = New-Object System.Windows.Forms.FolderBrowserDialog;'
            f'$d.Description = "{title.replace(chr(34), "")}";'
            '$d.ShowNewFolderButton = $true;'
            f'$d.SelectedPath = "{initial.replace(chr(34), "")}";'
            '$owner = New-Object System.Windows.Forms.Form -Property @{TopMost=$true};'
            'if ($d.ShowDialog($owner) -eq "OK") { [Console]::OutputEncoding = [Text.Encoding]::UTF8; $d.SelectedPath }')
        return ['powershell', '-NoProfile', '-STA', '-Command', script]
    if sys.platform == 'darwin':
        script = (f'POSIX path of (choose folder with prompt "{title.replace(chr(34), "")}" '
                  f'default location POSIX file "{initial.replace(chr(34), "")}")')
        return ['osascript', '-e', script]
    desktop = (os.environ.get('XDG_CURRENT_DESKTOP') or '').lower()
    kdialog, zenity = shutil.which('kdialog'), shutil.which('zenity')
    if kdialog and ('kde' in desktop or not zenity):
        # The desktop file gives the dialog MultiTool's icon (Wayland shows a yellow "W" without one).
        return [kdialog, '--title', title, '--desktopfile', 'multitool', '--getexistingdirectory', initial]
    if zenity:
        return [zenity, '--file-selection', '--directory', '--title', title,
                f'--filename={initial.rstrip(os.sep)}{os.sep}']
    yad = shutil.which('yad')
    if yad:
        return [yad, '--file', '--directory', '--title', title, f'--filename={initial.rstrip(os.sep)}{os.sep}']
    return None


def folder_picker_available() -> bool:
    return not windows_disabled() and folder_picker_command('', 'MultiTool') is not None


def pick_folder(initial: str = '', title: str = 'İndirilecek klasörü seç') -> dict:
    """Show the native folder chooser and wait: ``{"path": str | None, "available": bool}``.

    ``path`` is ``None`` when the user cancelled. One dialog at a time.
    """
    command = None if windows_disabled() else folder_picker_command(initial, title)
    if command is None:
        return {'path': None, 'available': False}
    if not _picker_lock.acquire(blocking=False):
        return {'path': None, 'available': True, 'busy': True}
    try:
        result = subprocess.run(command, capture_output=True, timeout=PICK_FOLDER_TIMEOUT,
                                stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        logging.exception('Klasör seçme penceresi açılamadı.')
        return {'path': None, 'available': False}
    finally:
        _picker_lock.release()
    text = result.stdout.decode('utf-8', 'replace').strip().splitlines()
    path = text[-1].strip() if result.returncode == 0 and text else ''
    if path and os.path.isabs(path):
        return {'path': os.path.normpath(path), 'available': True}
    return {'path': None, 'available': True}
