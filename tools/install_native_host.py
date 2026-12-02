"""Register a per-user Chrome-family native host; never alter browser extensions."""
import json
import os
from pathlib import Path
import shlex
import sys

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from app.identity import HOST_NAME, EXTENSION_ID
from app.paths import data_directory

def install():
    state = data_directory() / 'native-host'
    state.mkdir(parents=True, exist_ok=True)
    if os.name == 'nt':
        wrapper = state / 'multitool-host.cmd'
        python = ROOT / '.venv/Scripts/python.exe'
        wrapper.write_text(f'@echo off\r\nchcp 65001 >nul\r\n"{python}" "{ROOT / "native_host.py"}" %*\r\n', encoding='utf-8')
    else:
        wrapper = state / 'multitool-host.sh'
        python = ROOT / '.venv/bin/python'
        wrapper.write_text('#!/bin/sh\nexec ' + shlex.quote(str(python)) + ' ' + shlex.quote(str(ROOT / 'native_host.py')) + ' "$@"\n')
        wrapper.chmod(0o755)
    manifest = {'name': HOST_NAME, 'description': 'MultiTool desktop bridge', 'path': str(wrapper),
                'type': 'stdio', 'allowed_origins': [f'chrome-extension://{EXTENSION_ID}/']}
    if os.name == 'nt':
        import winreg
        path = state / (HOST_NAME + '.json')
        path.write_text(json.dumps(manifest), encoding='utf-8')
        for prefix in ['Google\\Chrome', 'Chromium', 'Microsoft\\Edge', 'BraveSoftware\\Brave-Browser', 'BraveSoftware\\Brave-Origin']:
            with winreg.CreateKey(winreg.HKEY_CURRENT_USER, f'Software\\{prefix}\\NativeMessagingHosts\\{HOST_NAME}') as key:
                winreg.SetValueEx(key, '', 0, winreg.REG_SZ, str(path))
    else:
        base = Path(os.getenv('XDG_CONFIG_HOME', Path.home() / '.config'))
        for browser in ['google-chrome', 'chromium', 'BraveSoftware/Brave-Browser', 'BraveSoftware/Brave-Origin', 'microsoft-edge', 'opera', 'vivaldi', str(data_directory() / 'browser-profile')]:
            folder = base / browser / 'NativeMessagingHosts'
            folder.mkdir(parents=True, exist_ok=True)
            (folder / (HOST_NAME + '.json')).write_text(json.dumps(manifest), encoding='utf-8')
    print('MT yerel tarayıcı köprüsü kuruldu.')

if __name__ == '__main__':
    install()
