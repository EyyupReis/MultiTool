"""Chrome native messaging host: only starts the installed MT server / app window.

Accepted messages (anything else is refused, input is never executed):

* ``{"command": "launch"}``                → start the server without a window
* ``{"command": "open", "view": "<v>"}``   → start the server and open the app window

There is no token: the API trusts the extension's fixed origin instead.
"""
import json
import os
from pathlib import Path
import struct
import subprocess
import sys

from app.identity import EXTENSION_ID

ROOT = Path(__file__).resolve().parent
VIEWS = {'downloads', 'transcripts', 'new', 'settings'}
ALLOWED_ORIGIN = f'chrome-extension://{EXTENSION_ID}/'


def launcher_arguments(message) -> list[str] | None:
    """Launcher arguments for a valid message, else ``None``."""
    if message == {'command': 'launch'}:
        return ['--no-browser']
    if isinstance(message, dict) and message.get('command') == 'open' and set(message) <= {'command', 'view'}:
        view = message.get('view')
        if view is None:
            return []
        if view in VIEWS:
            return ['--view', view]
    return None


def serve(input_stream, output_stream, origin, runner=subprocess.run):
    if origin != ALLOWED_ORIGIN:
        return 1
    header = input_stream.read(4)
    if len(header) != 4:
        return 1
    length = struct.unpack('<I', header)[0]
    if not 0 < length <= 4096:
        return 1
    try:
        raw = input_stream.read(length)
        if len(raw) != length:
            return 1
        arguments = launcher_arguments(json.loads(raw))
        if arguments is None:
            result = {'ok': False, 'error': 'Desteklenmeyen işlem.'}
        else:
            python = ROOT / ('.venv/Scripts/python.exe' if os.name == 'nt' else '.venv/bin/python')
            completed = runner([str(python), str(ROOT / 'launch.py'), *arguments], cwd=ROOT,
                               capture_output=True, timeout=40)
            result = {'ok': completed.returncode == 0}
            if not result['ok']:
                result['error'] = 'MT kurulumu veya yerel sunucu başlatılamadı.'
    except (OSError, ValueError, subprocess.SubprocessError):
        result = {'ok': False, 'error': 'MT başlatılamadı. Kurulumu kontrol edin.'}
    payload = json.dumps(result).encode('utf-8')
    output_stream.write(struct.pack('<I', len(payload)) + payload)
    output_stream.flush()
    return 0


if __name__ == '__main__':
    if os.name == 'nt':
        import msvcrt
        msvcrt.setmode(sys.stdin.fileno(), os.O_BINARY)
        msvcrt.setmode(sys.stdout.fileno(), os.O_BINARY)
    raise SystemExit(serve(sys.stdin.buffer, sys.stdout.buffer, sys.argv[1] if len(sys.argv) > 1 else ''))
