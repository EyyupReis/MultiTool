"""Make Chromium-family browsers load the MultiTool extension on every start (per user, no root).

Chromium does not let a program silently *install* an extension, but it does load an unpacked
extension given with ``--load-extension=<folder>`` — without any prompt — for as long as the
browser runs. The flag is not remembered, so it has to be present on **every** launch. This
module arranges that, entirely inside the user's home directory:

* **Desktop entry override** — ``~/.local/share/applications/<same name>.desktop`` shadows the
  system entry (menus, task bar pins, ``xdg-open``). Every ``Exec=`` line (main + actions) gets
  ``--load-extension=<folder> --disable-features=DisableLoadExtensionCommandLineSwitch`` right
  after the executable. The second flag is a no-op on Brave but needed by Chrome-branded builds
  ≥137, which otherwise ignore ``--load-extension``.
* **PATH wrapper** — ``~/.local/bin/<binary>`` adds the same flags when the browser is started
  from a terminal or another program, but passes the arguments through untouched for separate
  profiles (``--user-data-dir``), app windows (``--app``) and ``--headless`` runs — MultiTool's
  own window and headless tools use those.

Every file we write carries a marker (``X-MultiTool-Autoload=3`` / ``# X-MultiTool-Autoload=3``)
so it can be recognised, refreshed and removed; files without the marker are never overwritten
(an existing user override is *extended*, and restored on removal).

All locations are taken from an :class:`Environment` so tests can run against temporary folders.
Windows is not automated (shortcut patching is not implemented): the functions return a
"manual" result and the UI shows the step-by-step guide instead.

Run ``python -m app.browser_integration configure|remove|status`` from the project folder.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import fnmatch
import json
import logging
import os
from pathlib import Path
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time

from .identity import EXTENSION_ID

ROOT = Path(__file__).resolve().parent.parent
EXTENSION_FOLDER = ROOT / 'browser-extension'

MARKER_KEY = 'X-MultiTool-Autoload'
MARKER_VERSION = '3'
PATH_KEY = 'X-MultiTool-Autoload-Path'
BASE_KEY = 'X-MultiTool-Autoload-Base'      # "user" when we extended the user's own override
WRAPPER_MARKER = f'# {MARKER_KEY}={MARKER_VERSION}'
FEATURE = 'DisableLoadExtensionCommandLineSwitch'
DISABLE_FLAG = f'--disable-features={FEATURE}'
LOAD_PREFIX = '--load-extension='
# Arguments that mean "not the user's everyday browser": keep the wrapper out of those launches.
PASSTHROUGH_PATTERNS = ('--user-data-dir', '--user-data-dir=*', '--app', '--app=*', '--headless', '--headless=*')
# Environment that belongs to the old launch and must not leak into the relaunched browser.
STALE_ENV = ('CHROME_WRAPPER', 'CHROME_VERSION_EXTRA', 'GIO_LAUNCHED_DESKTOP_FILE',
             'GIO_LAUNCHED_DESKTOP_FILE_PID', 'DESKTOP_STARTUP_ID', 'XDG_ACTIVATION_TOKEN')

MANUAL_STEPS_TEMPLATE = [
    'Tarayıcınızda uzantılar sayfasını açın: Brave için brave://extensions, Chrome için '
    'chrome://extensions, Edge için edge://extensions adresini adres çubuğuna yazın.',
    'Sayfanın sağ üst köşesindeki “Geliştirici modu” anahtarını açın.',
    '“Paketlenmemiş öğe yükle” düğmesine tıklayın.',
    'Açılan pencerede şu klasörü seçin: {folder}',
    'MultiTool uzantısı listede görünür; isterseniz araç çubuğundaki yapboz simgesinden sabitleyin.',
]


@dataclass(frozen=True)
class Browser:
    """One Chromium-family browser: how to find it, its profile and its main process."""
    id: str
    name: str
    desktop_files: tuple[str, ...]
    binaries: tuple[str, ...]
    config_dir: str                 # relative to XDG_CONFIG_HOME
    process_patterns: tuple[str, ...]  # fnmatch patterns for the real path of the main executable
    scheme: str = 'chrome'


BROWSERS: tuple[Browser, ...] = (
    Browser('brave-origin', 'Brave Origin', ('brave-origin.desktop',), ('brave-origin',),
            'BraveSoftware/Brave-Origin', ('*/brave-origin*/brave',), 'brave'),
    Browser('brave', 'Brave', ('brave-browser.desktop', 'brave.desktop'), ('brave', 'brave-browser'),
            'BraveSoftware/Brave-Browser',
            ('*/brave-bin/brave', '*/brave.com/brave/brave', '*/lib/brave/brave', '*/lib/brave-browser/brave'), 'brave'),
    Browser('chromium', 'Chromium', ('chromium.desktop', 'chromium-browser.desktop'), ('chromium', 'chromium-browser'),
            'chromium', ('*/chromium/chromium', '*/chromium-browser/chromium-browser', '*/chromium/chrome')),
    Browser('google-chrome', 'Google Chrome', ('google-chrome.desktop',), ('google-chrome-stable', 'google-chrome'),
            'google-chrome', ('*/google/chrome/chrome',)),
    Browser('microsoft-edge', 'Microsoft Edge', ('microsoft-edge.desktop',), ('microsoft-edge-stable', 'microsoft-edge'),
            'microsoft-edge', ('*/microsoft/msedge/msedge',), 'edge'),
    Browser('vivaldi', 'Vivaldi', ('vivaldi-stable.desktop', 'vivaldi.desktop'), ('vivaldi-stable', 'vivaldi'),
            'vivaldi', ('*/vivaldi/vivaldi-bin',)),
    Browser('opera', 'Opera', ('opera.desktop',), ('opera',), 'opera', ('*/opera/opera',)),
)
BROWSER_BY_ID = {browser.id: browser for browser in BROWSERS}
ALIASES = {'chrome': 'google-chrome', 'edge': 'microsoft-edge'}   # ids used by /api/extension/open-browser


def resolve_id(browser_id: str) -> str:
    return ALIASES.get(browser_id, browser_id)


def auto_supported() -> bool:
    """Automatic loading is implemented for Linux desktops only."""
    return os.name != 'nt' and sys.platform.startswith('linux')


def manual_steps(folder: Path | str = EXTENSION_FOLDER) -> list[str]:
    """Turkish step-by-step fallback guide ("Load unpacked")."""
    return [step.format(folder=folder) for step in MANUAL_STEPS_TEMPLATE]


@dataclass
class Environment:
    """Every location this module reads or writes; ``Environment.current()`` uses the real session."""
    home: Path
    data_home: Path                 # XDG_DATA_HOME
    data_dirs: list[Path]           # XDG_DATA_DIRS (system desktop entries live in <dir>/applications)
    config_home: Path               # XDG_CONFIG_HOME (browser profiles)
    bin_dir: Path                   # where PATH wrappers go (~/.local/bin)
    path: str                       # PATH used to find the real browser binaries
    proc: Path = Path('/proc')
    run_tools: bool = True          # refresh desktop databases after changes
    extra: dict = field(default_factory=dict)

    @classmethod
    def current(cls) -> 'Environment':
        home = Path.home()
        data_home = Path(os.environ.get('XDG_DATA_HOME') or home / '.local/share')
        dirs = [Path(item) for item in (os.environ.get('XDG_DATA_DIRS') or '/usr/local/share:/usr/share').split(':') if item]
        config_home = Path(os.environ.get('XDG_CONFIG_HOME') or home / '.config')
        # A desktop session may start the server with a short PATH; always look in the usual places too.
        path = os.pathsep.join([os.environ.get('PATH', ''), '/usr/local/bin', '/usr/bin', '/bin', '/opt/bin'])
        return cls(home=home, data_home=data_home, data_dirs=dirs, config_home=config_home,
                   bin_dir=home / '.local/bin', path=path)

    @property
    def applications(self) -> Path:
        return self.data_home / 'applications'

    def system_desktop_file(self, name: str) -> Path | None:
        """First ``<data dir>/applications/<name>`` outside the user's own data folder."""
        for directory in self.data_dirs:
            if _same_path(directory, self.data_home):
                continue
            candidate = directory / 'applications' / name
            if candidate.is_file():
                return candidate
        return None

    def real_binary(self, name: str) -> str | None:
        """``shutil.which`` over PATH, skipping our wrapper folder (so a wrapper never wraps itself)."""
        folders = [item for item in self.path.split(os.pathsep)
                   if item and not _same_path(Path(item), self.bin_dir)]
        return shutil.which(name, path=os.pathsep.join(folders)) if folders else None


def _same_path(first: Path, second: Path) -> bool:
    try:
        return os.path.realpath(first) == os.path.realpath(second)
    except OSError:
        return False


# --------------------------------------------------------------------------- Exec= handling

_RESERVED = set(' \t\n"\'\\><~|&;$*?#()`')


@dataclass
class Token:
    raw: str        # exactly as written in the .desktop file
    value: str      # the argument the launcher will pass


def _unescape_string(raw: str) -> str:
    """Key-file level unescaping (``\\s``, ``\\n``, ``\\t``, ``\\r``, ``\\\\``)."""
    mapping = {'s': ' ', 'n': '\n', 't': '\t', 'r': '\r', '\\': '\\'}
    out, index = [], 0
    while index < len(raw):
        char = raw[index]
        if char == '\\' and index + 1 < len(raw) and raw[index + 1] in mapping:
            out.append(mapping[raw[index + 1]])
            index += 2
            continue
        out.append(char)
        index += 1
    return ''.join(out)


def _decode_argument(raw: str) -> str:
    """Key-file unescape, then Exec-level unquoting (``"…"`` with ``\\"``, ``\\$`` … inside)."""
    text, out, quoted, index = _unescape_string(raw), [], False, 0
    while index < len(text):
        char = text[index]
        if char == '"':
            quoted = not quoted
        elif quoted and char == '\\' and index + 1 < len(text):
            out.append(text[index + 1])
            index += 1
        else:
            out.append(char)
        index += 1
    return ''.join(out).replace('%%', '%')


def split_exec(value: str) -> list[Token]:
    """Split an ``Exec=`` value into arguments, keeping each one's original spelling."""
    tokens: list[Token] = []
    current: list[str] = []
    quoted = False
    index = 0
    while index < len(value):
        char = value[index]
        if char == '\\' and index + 1 < len(value):
            pair = value[index:index + 2]
            current.append(pair)
            index += 2
            # Raw "\\" is one Exec-level backslash; inside quotes it escapes the next character.
            if pair == '\\\\' and quoted and index < len(value):
                step = 2 if value[index] == '\\' and index + 1 < len(value) else 1
                current.append(value[index:index + step])
                index += step
            continue
        if char == '"':
            quoted = not quoted
        if char in ' \t' and not quoted:
            if current:
                raw = ''.join(current)
                tokens.append(Token(raw, _decode_argument(raw)))
                current = []
        else:
            current.append(char)
        index += 1
    if current:
        raw = ''.join(current)
        tokens.append(Token(raw, _decode_argument(raw)))
    return tokens


def encode_argument(value: str) -> str:
    """One argument in desktop-entry ``Exec`` syntax (quoted when needed, ``%`` doubled, key-file escaped)."""
    text = value
    if any(char in _RESERVED for char in text):
        text = '"' + ''.join('\\' + char if char in '"`$\\' else char for char in text) + '"'
    return text.replace('%', '%%').replace('\\', '\\\\')


def _executable_index(tokens: list[Token]) -> int | None:
    """Index of the browser executable (skips an ``env VAR=value`` prefix); None for flatpak/snap."""
    index = 0
    if tokens and os.path.basename(tokens[0].value) == 'env':
        index = 1
        while index < len(tokens) and re.match(r'^[A-Za-z_][A-Za-z0-9_]*=', tokens[index].value):
            index += 1
    if index >= len(tokens):
        return None
    if os.path.basename(tokens[index].value) in {'flatpak', 'snap'}:
        return None
    return index


def _strip_our_flags(tokens: list[Token], our_dirs: set[str]) -> tuple[list[Token], list[str]]:
    """Remove our flags; returns (remaining tokens, extension folders that belong to someone else)."""
    kept: list[Token] = []
    foreign: list[str] = []
    for token in tokens:
        if token.value == DISABLE_FLAG:
            continue
        if token.value.startswith(LOAD_PREFIX):
            for folder in token.value[len(LOAD_PREFIX):].split(','):
                if folder and folder not in our_dirs and folder not in foreign:
                    foreign.append(folder)
            continue
        kept.append(token)
    return kept, foreign


def rewrite_exec(value: str, extension_dir: str | None, previous_dirs: set[str] = frozenset()) -> str:
    """Return ``value`` with our flags injected right after the executable (or removed when
    ``extension_dir`` is None). Idempotent; other arguments (``%U`` …) keep their spelling."""
    tokens = split_exec(value)
    position = _executable_index(tokens)
    if position is None:
        return value
    our_dirs = set(previous_dirs) | ({extension_dir} if extension_dir else set())
    kept, foreign = _strip_our_flags(tokens, our_dirs)
    position = _executable_index(kept)
    if position is None:
        return value
    folders = ([extension_dir] if extension_dir else []) + foreign
    inserted: list[str] = []
    if folders:
        inserted.append(encode_argument(LOAD_PREFIX + ','.join(folders)))
    if extension_dir:
        inserted.append(encode_argument(DISABLE_FLAG))
    raws = [token.raw for token in kept]
    return ' '.join(raws[:position + 1] + inserted + raws[position + 1:])


_EXEC_LINE = re.compile(r'^(\s*Exec\s*=\s*)(.*?)\s*$')
_KEY_LINE = re.compile(r'^\s*([A-Za-z0-9-]+)\s*=\s*(.*?)\s*$')


def _desktop_keys(text: str) -> dict[str, str]:
    """Our marker keys from the ``[Desktop Entry]`` group."""
    keys: dict[str, str] = {}
    group = None
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith('[') and stripped.endswith(']'):
            group = stripped[1:-1]
            continue
        match = _KEY_LINE.match(line)
        if group == 'Desktop Entry' and match and match.group(1).startswith(MARKER_KEY):
            keys[match.group(1)] = match.group(2)
    return keys


def is_ours(text: str) -> bool:
    return MARKER_KEY in _desktop_keys(text)


def render_desktop(base_text: str, extension_dir: str | None, previous_dirs: set[str] = frozenset(),
                   base_kind: str = 'system') -> str:
    """Rewrite every ``Exec=`` line and (re)write our marker keys after ``[Desktop Entry]``.

    With ``extension_dir=None`` our flags and markers are removed (used to restore a user file).
    """
    lines = []
    for line in base_text.splitlines():
        match = _KEY_LINE.match(line)
        if match and match.group(1).startswith(MARKER_KEY):
            continue                                    # old markers: re-added below
        exec_match = _EXEC_LINE.match(line)
        if exec_match:
            line = exec_match.group(1) + rewrite_exec(exec_match.group(2), extension_dir, previous_dirs)
        lines.append(line)
    if extension_dir:
        markers = [f'{MARKER_KEY}={MARKER_VERSION}', f'{PATH_KEY}={extension_dir.replace(chr(92), chr(92) * 2)}']
        if base_kind == 'user':
            markers.append(f'{BASE_KEY}=user')
        for index, line in enumerate(lines):
            if line.strip() == '[Desktop Entry]':
                lines[index + 1:index + 1] = markers
                break
    return '\n'.join(lines) + '\n'


def _atomic_write(path: Path, text: str, mode: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(dir=path.parent, prefix='.' + path.name + '.', suffix='.tmp')
    try:
        with os.fdopen(handle, 'w', encoding='utf-8') as output:
            output.write(text)
        os.chmod(temporary, mode)
        os.replace(temporary, path)          # replaces a symlink itself, never its target
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def _read(path: Path) -> str | None:
    try:
        return path.read_text(encoding='utf-8')
    except (OSError, UnicodeDecodeError):
        return None


# --------------------------------------------------------------------------- wrapper

def render_wrapper(real_binary: str, extension_dir: str) -> str:
    """POSIX shell wrapper that adds our flags except for separate profiles / app windows / headless."""
    passthrough = '|'.join(PASSTHROUGH_PATTERNS) + '|--load-extension=*'
    return '\n'.join([
        '#!/bin/sh',
        WRAPPER_MARKER,
        '# MultiTool: tarayıcı her açılışta MultiTool uzantısını yüklesin diye eklendi.',
        '# Kaldırmak için: python -m app.browser_integration remove (MultiTool klasöründe)',
        f'MT_REAL_BROWSER={shlex.quote(real_binary)}',
        f'MT_EXTENSION_DIR={shlex.quote(extension_dir)}',
        'for mt_argument in "$@"; do',
        '  case "$mt_argument" in',
        f'    {passthrough}) exec "$MT_REAL_BROWSER" "$@" ;;',
        '  esac',
        'done',
        f'exec "$MT_REAL_BROWSER" "--load-extension=$MT_EXTENSION_DIR" "{DISABLE_FLAG}" "$@"',
        '',
    ])


def _wrapper_extension_dir(text: str) -> str | None:
    for line in text.splitlines():
        if line.startswith('MT_EXTENSION_DIR='):
            try:
                parts = shlex.split(line[len('MT_EXTENSION_DIR='):])
            except ValueError:
                return None
            return parts[0] if parts else None
    return None


def wrapper_is_ours(text: str | None) -> bool:
    return bool(text) and WRAPPER_MARKER in text.splitlines()[:3]


# --------------------------------------------------------------------------- detection

def _installed_parts(browser: Browser, env: Environment) -> tuple[list[tuple[str, Path]], list[tuple[str, str]]]:
    desktops = [(name, found) for name in browser.desktop_files if (found := env.system_desktop_file(name))]
    binaries = [(name, found) for name in browser.binaries if (found := env.real_binary(name))]
    return desktops, binaries


def installed_browsers(env: Environment | None = None) -> list[Browser]:
    env = env or Environment.current()
    return [browser for browser in BROWSERS if any(_installed_parts(browser, env))]


def _process_args(pid_dir: Path) -> list[str] | None:
    try:
        return [part.decode('utf-8', 'replace') for part in (pid_dir / 'cmdline').read_bytes().split(b'\0') if part]
    except OSError:
        return None


def _process_exe(pid_dir: Path) -> str | None:
    try:
        target = os.readlink(pid_dir / 'exe')
    except OSError:
        return None
    return target[:-len(' (deleted)')] if target.endswith(' (deleted)') else target


def main_processes(browser: Browser, env: Environment | None = None) -> list[int]:
    """PIDs of the browser's main process for the *default* user-data folder.

    Child processes (``--type=…``), separate profiles (``--user-data-dir``, e.g. MultiTool's own
    app window) and headless instances are excluded, so they are never touched.
    """
    env = env or Environment.current()
    pids = []
    try:
        entries = list(env.proc.iterdir())
    except OSError:
        return []
    for entry in entries:
        if not entry.name.isdigit():
            continue
        exe = _process_exe(entry)
        if not exe or not any(fnmatch.fnmatch(exe, pattern) for pattern in browser.process_patterns):
            continue
        args = _process_args(entry)
        if args is None:
            continue
        # Chromium children rewrite their title: all arguments end up space-joined in argv[0].
        flags = args[1:] + args[0].split()[1:] if args else []
        if any(arg.startswith(('--type=', '--user-data-dir', '--headless')) for arg in flags):
            continue
        pids.append(int(entry.name))
    return sorted(pids)


def _profile_preferences(browser: Browser, env: Environment) -> list[Path]:
    """``Preferences`` / ``Secure Preferences`` of the last used and the default profile."""
    root = env.config_home / browser.config_dir
    profiles = ['Default']
    try:
        state = json.loads((root / 'Local State').read_text(encoding='utf-8'))
        last = state.get('profile', {}).get('last_used')
        if isinstance(last, str) and last and '/' not in last and last not in profiles:
            profiles.insert(0, last)
    except (OSError, ValueError, AttributeError):
        pass
    return [root / profile / name for profile in profiles for name in ('Secure Preferences', 'Preferences')]


def extension_loaded(browser: Browser, extension_dir: Path | str, env: Environment | None = None) -> bool | None:
    """Best effort: does the profile list our extension, from ``extension_dir`` and enabled?
    None when no preferences could be read."""
    env = env or Environment.current()
    wanted = os.path.realpath(extension_dir)
    for pid in main_processes(browser, env):      # started with our --load-extension → loaded
        for arg in _process_args(env.proc / str(pid)) or []:
            if arg.startswith(LOAD_PREFIX) and wanted in {
                    os.path.realpath(item) for item in arg[len(LOAD_PREFIX):].split(',') if item}:
                return True
    readable = False
    for path in _profile_preferences(browser, env):
        try:
            data = json.loads(path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            continue
        readable = True
        settings = (data.get('extensions') or {}).get('settings') or {}
        entry = settings.get(EXTENSION_ID) if isinstance(settings, dict) else None
        if not isinstance(entry, dict) or not entry.get('path'):
            continue
        if os.path.realpath(entry['path']) == wanted and not entry.get('disable_reasons') and entry.get('state', 1) != 0:
            return True
    return False if readable else None


def _desktop_targets(browser: Browser, env: Environment) -> list[tuple[Path, Path]]:
    """(system entry, user override path) pairs for the browser."""
    desktops, _ = _installed_parts(browser, env)
    return [(found, env.applications / name) for name, found in desktops]


def autoload_configured(browser: Browser, extension_dir: Path | str, env: Environment | None = None) -> bool:
    env = env or Environment.current()
    folder = str(extension_dir)
    desktops, binaries = _installed_parts(browser, env)
    if desktops:
        for name, _ in desktops:
            text = _read(env.applications / name)
            if text and is_ours(text) and _desktop_keys(text).get(PATH_KEY, '').replace('\\\\', '\\') == folder:
                return True
        return False
    for name, _ in binaries:
        text = _read(env.bin_dir / name)
        if wrapper_is_ours(text) and _wrapper_extension_dir(text) == folder:
            return True
    return False


def status(extension_dir: Path | str = EXTENSION_FOLDER, env: Environment | None = None) -> list[dict]:
    """State of every known browser (installed ones first)."""
    supported = auto_supported() if env is None else True
    env = env or Environment.current()
    result = []
    for browser in BROWSERS:
        installed = bool(any(_installed_parts(browser, env))) if supported else False
        running = bool(main_processes(browser, env)) if installed else False
        result.append({
            'id': browser.id,
            'name': browser.name,
            'installed': installed,
            'autoload_configured': autoload_configured(browser, extension_dir, env) if installed else False,
            'running': running,
            # Preferences of a closed browser may be stale: only trust them while it runs.
            'loaded': extension_loaded(browser, extension_dir, env) if running else None,
        })
    result.sort(key=lambda item: not item['installed'])
    return result


# --------------------------------------------------------------------------- configure / remove

def _refresh_menus(env: Environment) -> None:
    """Let desktop environments notice changed entries (all optional, quiet, bounded)."""
    if not env.run_tools:
        return
    commands = [['update-desktop-database', str(env.applications)], ['kbuildsycoca6'], ['kbuildsycoca5']]
    for command in commands:
        executable = shutil.which(command[0])
        if not executable:
            continue
        try:
            subprocess.run([executable, *command[1:]], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           timeout=30, check=False)
        except (OSError, subprocess.SubprocessError):
            pass
        if command[0].startswith('kbuildsycoca'):
            break


def _configure_desktop(system_file: Path, override: Path, folder: str) -> str:
    """Write one override; returns "created", "updated" or raises OSError."""
    existing = _read(override) if override.exists() or override.is_symlink() else None
    previous: set[str] = set()
    if existing is not None and is_ours(existing):
        keys = _desktop_keys(existing)
        previous = {keys.get(PATH_KEY, '').replace('\\\\', '\\')} - {''}
        if keys.get(BASE_KEY) == 'user':
            base, kind = existing, 'user'         # keep the user's own customisations
        else:
            base, kind = system_file.read_text(encoding='utf-8'), 'system'   # pick up package updates
    elif existing is not None:
        base, kind = existing, 'user'
    else:
        base, kind = system_file.read_text(encoding='utf-8'), 'system'
    _atomic_write(override, render_desktop(base, folder, previous, kind), 0o644)
    return 'updated' if existing is not None else 'created'


def _configure_wrapper(name: str, real: str, wrapper: Path, folder: str) -> bool:
    """Write ``~/.local/bin/<name>``; False when a foreign file is in the way."""
    if wrapper.is_symlink() or (wrapper.exists() and not wrapper_is_ours(_read(wrapper))):
        return False
    _atomic_write(wrapper, render_wrapper(real, folder), 0o755)
    return True


def configure_autoload(extension_dir: Path | str = EXTENSION_FOLDER, browsers: list[str] | None = None,
                       env: Environment | None = None) -> dict:
    """Arrange that each installed (or each requested) browser loads ``extension_dir`` on every start.

    Returns ``{"supported", "configured": [ids], "files": [paths], "skipped": [paths], "errors": [...]}``.
    """
    if env is None and not auto_supported():
        return {'supported': False, 'configured': [], 'files': [], 'skipped': [], 'errors': []}
    env = env or Environment.current()
    folder = str(Path(extension_dir).resolve())
    result: dict = {'supported': True, 'configured': [], 'files': [], 'skipped': [], 'errors': []}
    if ',' in folder or '\n' in folder:
        result['errors'].append({'browser': None, 'message': f'Uzantı klasörünün yolunda virgül olamaz: {folder}'})
        return result
    wanted = {resolve_id(item) for item in browsers} if browsers else None
    for browser in BROWSERS:
        if wanted is not None and browser.id not in wanted:
            continue
        desktops, binaries = _installed_parts(browser, env)
        done = False
        try:
            for name, system_file in desktops:
                override = env.applications / name
                _configure_desktop(system_file, override, folder)
                result['files'].append(str(override))
                done = True
            for name, real in binaries:
                wrapper = env.bin_dir / name
                if _configure_wrapper(name, real, wrapper, folder):
                    result['files'].append(str(wrapper))
                    done = True
                else:
                    result['skipped'].append(str(wrapper))
        except (OSError, UnicodeDecodeError) as exc:
            logging.exception('%s için otomatik yükleme ayarlanamadı.', browser.name)
            result['errors'].append({'browser': browser.id, 'message': str(exc)})
        if done:
            result['configured'].append(browser.id)
    if result['files']:
        _refresh_menus(env)
    return result


def remove_autoload(env: Environment | None = None) -> list[str]:
    """Undo :func:`configure_autoload`; only files carrying our marker are touched."""
    if env is None and not auto_supported():
        return []
    env = env or Environment.current()
    removed: list[str] = []
    for browser in BROWSERS:
        for name in browser.desktop_files:
            override = env.applications / name
            text = _read(override)
            if text is None or not is_ours(text):
                continue
            keys = _desktop_keys(text)
            if keys.get(BASE_KEY) == 'user':
                previous = {keys.get(PATH_KEY, '').replace('\\\\', '\\')} - {''}
                _atomic_write(override, render_desktop(text, None, previous), 0o644)
            else:
                override.unlink()
            removed.append(str(override))
        for name in browser.binaries:
            wrapper = env.bin_dir / name
            if not wrapper.is_symlink() and wrapper_is_ours(_read(wrapper)):
                wrapper.unlink()
                removed.append(str(wrapper))
    if removed:
        _refresh_menus(env)
    return removed


# --------------------------------------------------------------------------- restart

def _process_environment(pid: int, env: Environment) -> dict[str, str] | None:
    try:
        raw = (env.proc / str(pid) / 'environ').read_bytes()
    except OSError:
        return None
    values = {}
    for item in raw.split(b'\0'):
        key, sep, value = item.partition(b'=')
        if sep:
            values[key.decode('utf-8', 'replace')] = value.decode('utf-8', 'replace')
    return values or None


def _still_running(pid: int, browser: Browser, env: Environment) -> bool:
    return pid in main_processes(browser, env)


def _spawn(command: list[str], environment: dict[str, str], cwd: Path) -> None:
    """Start fully detached (own session, like ``setsid -f``)."""
    subprocess.Popen(command, env=environment, cwd=str(cwd), stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)


def restart_browser(browser_id: str, extension_dir: Path | str = EXTENSION_FOLDER,
                    env: Environment | None = None, timeout: float = 20.0) -> bool:
    """Gracefully restart the user's everyday browser so the extension is loaded now.

    Only the main process of the default profile receives SIGTERM (Chromium then shuts down
    cleanly, like "Exit" from the menu). MultiTool's ``--app`` window and any ``--user-data-dir``
    instance are never touched. If the browser does not exit within ``timeout`` seconds (e.g. a
    page asks "leave site?"), nothing is forced and False is returned.

    The browser is relaunched with ``--restore-last-session`` so open tabs come back even when
    "continue where you left off" is off, and with our flags so the extension loads right away.
    (``gio launch`` cannot pass extra flags, so the launcher is started directly, in its own
    session, with the old browser's environment: DISPLAY / WAYLAND_DISPLAY / DBUS …)
    """
    if os.name == 'nt':
        return False
    env = env or Environment.current()
    browser = BROWSER_BY_ID.get(resolve_id(browser_id))
    if browser is None:
        return False
    pids = main_processes(browser, env)
    if not pids:
        return False
    launcher = next((found for name in browser.binaries if (found := env.real_binary(name))), None)
    if launcher is None:
        return False
    environment = _process_environment(pids[0], env) or dict(os.environ)
    for key in STALE_ENV:
        environment.pop(key, None)
    for pid in pids:
        if _still_running(pid, browser, env):      # re-check right before signalling
            try:
                os.kill(pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            except PermissionError:
                return False
    deadline = time.monotonic() + timeout
    while any(_still_running(pid, browser, env) for pid in pids):
        if time.monotonic() > deadline:
            logging.warning('%s %s sn içinde kapanmadı; yeniden başlatılmadı.', browser.name, timeout)
            return False
        time.sleep(0.2)
    time.sleep(0.5)                                # let the profile lock go away
    folder = str(Path(extension_dir).resolve())
    command = [launcher, LOAD_PREFIX + folder, DISABLE_FLAG, '--restore-last-session']
    try:
        _spawn(command, environment, env.home)
    except OSError:
        logging.exception('%s yeniden açılamadı.', browser.name)
        return False
    return True


# --------------------------------------------------------------------------- command line

def main(argv: list[str] | None = None) -> int:
    import argparse
    parser = argparse.ArgumentParser(description='MultiTool uzantısını tarayıcılarda otomatik yükleme')
    parser.add_argument('action', choices=['configure', 'remove', 'status'])
    args = parser.parse_args(argv)
    if not auto_supported():
        print('Bu sistemde otomatik yükleme desteklenmiyor. Uzantıyı elle yükleyin:')
        for number, step in enumerate(manual_steps(), 1):
            print(f'  {number}. {step}')
        return 0
    if args.action == 'configure':
        result = configure_autoload()
        names = {browser.id: browser.name for browser in BROWSERS}
        for browser_id in result['configured']:
            print(f'{names[browser_id]}: MultiTool uzantısı her açılışta otomatik yüklenecek.')
        for path in result['skipped']:
            print(f'Atlandı (başka bir programa ait dosya): {path}')
        for error in result['errors']:
            print(f'Hata ({error["browser"]}): {error["message"]}', file=sys.stderr)
        if result['configured']:
            print('Uzantının hemen görünmesi için tarayıcıyı tamamen kapatıp yeniden açın '
                  '(ya da MultiTool içindeki uzantı kurulum düğmesi tarayıcıyı sizin için yeniden başlatır).')
        else:
            print('Desteklenen bir Chromium tarayıcısı bulunamadı. Uzantıyı elle yüklemek için:')
            for number, step in enumerate(manual_steps(), 1):
                print(f'  {number}. {step}')
        return 1 if result['errors'] else 0
    if args.action == 'remove':
        removed = remove_autoload()
        for path in removed:
            print(f'Kaldırıldı: {path}')
        if not removed:
            print('MultiTool otomatik yükleme ayarı bulunamadı.')
        return 0
    for item in status():
        if item['installed']:
            print(f"{item['name']}: ayarlı={item['autoload_configured']} açık={item['running']} yüklü={item['loaded']}")
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
