"""Portable locations; retain existing Transkript data without copying large models."""
import os
from pathlib import Path


def data_directory():
    override = os.getenv('MULTITOOL_DATA_DIR') or os.getenv('TRANSKRIPT_DATA_DIR')
    if override:
        return Path(override)
    if os.name == 'nt':
        return Path(os.getenv('LOCALAPPDATA', Path.home() / 'AppData/Local')) / 'MultiTool'
    base = Path(os.getenv('XDG_DATA_HOME', Path.home() / '.local/share'))
    return base / ('transkript' if (base / 'transkript').exists() else 'multitool')


def model_directory():
    if os.name == 'nt':
        return data_directory() / 'Cache/models'
    old = Path.home() / '.cache/transkript/models'
    return old if old.exists() else Path(os.getenv('XDG_CACHE_HOME', Path.home() / '.cache')) / 'multitool/models'


def downloads_directory():
    override = os.getenv('MULTITOOL_DOWNLOAD_DIR')
    if override:
        return Path(override)
    if os.name == 'nt':
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r'Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders') as key:
                location = winreg.QueryValueEx(key, '{374DE290-123F-4565-9164-39C4925E467B}')[0]
                return Path(os.path.expandvars(location))
        except (OSError, ImportError):
            pass
    if os.name != 'nt':
        config = Path.home() / '.config/user-dirs.dirs'
        if config.exists():
            for line in config.read_text().splitlines():
                if line.startswith('XDG_DOWNLOAD_DIR='):
                    value = line.split('=', 1)[1].strip().strip('"').replace('$HOME', str(Path.home()))
                    candidate = Path(value)
                    if candidate.is_absolute():
                        return candidate
    return Path.home() / 'Downloads'
