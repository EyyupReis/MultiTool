#!/usr/bin/env python3
"""Build MultiTool release packages next to the project folder.

Outputs (in the parent directory of the project, e.g. ~/Desktop):
    MultiTool-<version>-ArchLinux.tar.gz   source installer for Arch Linux
    MultiTool-<version>-Windows.zip        same files for Windows (setup.cmd)
    MultiTool-Uzanti-<version>.zip         browser extension only (no tests)
each with a matching ``.sha256`` file.

Only source files are packaged: never the virtualenv, caches, user data, install
state, private keys or symlinks.

    python tools/build_release.py [--output DIR]
"""
from __future__ import annotations

import argparse
import hashlib
from pathlib import Path
import tarfile
import tomllib
import zipfile

ROOT = Path(__file__).resolve().parent.parent

TOP_LEVEL_FILES = [
    'README.md', 'CHANGELOG.md', 'VERIFICATION.md', 'pyproject.toml', 'uv.lock', '.gitignore',
    'setup.sh', 'install.sh', 'start.sh', 'update.sh', 'setup.ps1', 'setup.cmd', 'start.cmd',
    'launch.py', 'native_host.py',
]
DIRECTORIES = ['app', 'static', 'assets', 'docs', 'tests', 'browser-extension', 'tools']

# Never packaged, wherever they appear. (User data lives outside the project;
# a top-level data/ folder is not in DIRECTORIES, so it is never collected.)
EXCLUDED_PARTS = {'.venv', '__pycache__', '.install', 'node_modules', '.pytest_cache', '.git'}
EXCLUDED_SUFFIXES = {'.pyc', '.pyo', '.log', '.pem', '.key', '.mtpart', '.mtstate'}
EXCLUDED_NAMES = {'.DS_Store', '.env', 'browser-token'}

EXTENSION_DIR = 'browser-extension'
EXTENSION_EXCLUDED_PARTS = {'tests'}
EXTENSION_SUFFIXES = {'.js', '.json', '.html', '.css', '.png', '.svg', '.md'}


def project_version(root: Path = ROOT) -> str:
    return tomllib.loads((root / 'pyproject.toml').read_text(encoding='utf-8'))['project']['version']


def _excluded(relative: Path) -> bool:
    return (
        any(part in EXCLUDED_PARTS or part.startswith('.venv') for part in relative.parts)
        or relative.suffix in EXCLUDED_SUFFIXES
        or relative.name in EXCLUDED_NAMES
    )


def collect_files(root: Path = ROOT) -> list[str]:
    """Relative POSIX paths of every file that belongs in the app packages."""
    files = {name for name in TOP_LEVEL_FILES if (root / name).is_file()}
    for directory in DIRECTORIES:
        base = root / directory
        if not base.is_dir():
            continue
        for path in base.rglob('*'):
            relative = path.relative_to(root)
            if _excluded(relative):
                continue
            if path.is_symlink():
                raise RuntimeError(f'Sürüm paketinde sembolik bağlantı olamaz: {relative}')
            if path.is_file():
                files.add(relative.as_posix())
    return sorted(files)


def collect_extension_files(root: Path = ROOT) -> list[str]:
    """Extension files (with subfolders) relative to browser-extension/, without tests."""
    base = root / EXTENSION_DIR
    files = []
    for path in base.rglob('*'):
        relative = path.relative_to(base)
        if _excluded(relative) or EXTENSION_EXCLUDED_PARTS.intersection(relative.parts):
            continue
        if path.is_symlink():
            raise RuntimeError(f'Uzantıda sembolik bağlantı olamaz: {relative}')
        if path.is_file() and path.suffix in EXTENSION_SUFFIXES:
            files.append(relative.as_posix())
    return sorted(files)


def write_checksum(archive: Path) -> None:
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    archive.with_name(archive.name + '.sha256').write_text(f'{digest}  {archive.name}\n', encoding='utf-8')


def build(output: Path, root: Path = ROOT) -> list[Path]:
    version = project_version(root)
    files = collect_files(root)
    output.mkdir(parents=True, exist_ok=True)
    archives = []

    arch = output / f'MultiTool-{version}-ArchLinux.tar.gz'
    with tarfile.open(arch, 'w:gz') as tar:
        for name in files:
            tar.add(root / name, arcname=f'MultiTool/{name}', recursive=False)
    archives.append(arch)

    windows = output / f'MultiTool-{version}-Windows.zip'
    with zipfile.ZipFile(windows, 'w', zipfile.ZIP_DEFLATED) as archive:
        for name in files:
            archive.write(root / name, f'MultiTool/{name}')
    archives.append(windows)

    extension = output / f'MultiTool-Uzanti-{version}.zip'
    with zipfile.ZipFile(extension, 'w', zipfile.ZIP_DEFLATED) as archive:
        for name in collect_extension_files(root):
            archive.write(root / EXTENSION_DIR / name, f'{EXTENSION_DIR}/{name}')
    archives.append(extension)

    for archive in archives:
        write_checksum(archive)
    return archives


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description='MultiTool sürüm paketlerini oluşturur.')
    parser.add_argument('--output', type=Path, default=ROOT.parent,
                        help='Paketlerin yazılacağı klasör (varsayılan: proje klasörünün üstü)')
    args = parser.parse_args(argv)
    for archive in build(args.output.resolve()):
        print(archive)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
