#!/usr/bin/env python3
"""Remove obsolete MultiTool / Transkript release leftovers from the Desktop.

Only exact, known release artifacts (archives, checksums, old shortcuts and the old
re-install helper) are removed. The MultiTool folder itself, any directory, user
data (~/.local/share/...), downloads and model caches are never touched.

    python tools/cleanup_legacy.py                 # remove leftovers next to the project
    python tools/cleanup_legacy.py --dry-run       # only list what would be removed
    python tools/cleanup_legacy.py --after-restart # also drop the Transkript -> MultiTool link
    python tools/cleanup_legacy.py --desktop DIR   # operate on another folder (testing)
"""
from __future__ import annotations

import argparse
from pathlib import Path
import re
import tomllib

ROOT = Path(__file__).resolve().parent.parent

# Transkript 1.x predecessor packages.
TRANSKRIPT_RELEASE = re.compile(
    r'Transkript-(?:1\.1\.[012]-ArchLinux\.tar\.gz|Uzanti-1\.1\.2\.zip)(?:\.sha256)?'
)
# MultiTool release packages; removed only when older than the running version.
MULTITOOL_RELEASE = re.compile(
    r'MultiTool-(?:Uzanti-(?P<ext>\d+\.\d+\.\d+)\.zip'
    r'|(?P<app>\d+\.\d+\.\d+)-(?:ArchLinux\.tar\.gz|Windows\.zip))(?:\.sha256)?'
)
# Exact obsolete helper files from earlier releases.
OBSOLETE_FILES = frozenset({
    'Transkript.desktop',
    'MultiTool-Yeniden-Kur.sh',  # 2.0.0 re-install helper; would unpack 2.0.0 over 3.x
})


def current_version(root: Path = ROOT) -> str:
    try:
        return tomllib.loads((root / 'pyproject.toml').read_text(encoding='utf-8'))['project']['version']
    except (OSError, KeyError, tomllib.TOMLDecodeError):
        return '0.0.0'


def _version_tuple(text: str) -> tuple[int, ...]:
    return tuple(int(part) for part in text.split('.'))


def is_legacy_artifact(name: str, version: str) -> bool:
    """True when *name* is a known release leftover older than *version*."""
    if name in OBSOLETE_FILES or TRANSKRIPT_RELEASE.fullmatch(name):
        return True
    match = MULTITOOL_RELEASE.fullmatch(name)
    if match:
        found = match.group('app') or match.group('ext')
        return _version_tuple(found) < _version_tuple(version)
    return False


def cleanup(desktop: Path, after_restart: bool = False, dry_run: bool = False,
            version: str | None = None, root: Path = ROOT) -> list[str]:
    """Remove legacy artifacts directly inside *desktop*; return the removed names.

    Directories are never removed. Symlinks are only unlinked (their target is kept).
    With ``dry_run`` nothing is changed; the would-be removals are returned.
    """
    version = version or current_version(root)
    desktop = Path(desktop)
    removed: list[str] = []
    if not desktop.is_dir():
        return removed
    root = root.resolve()
    for path in sorted(desktop.iterdir()):
        if path.is_dir() and not path.is_symlink():
            continue  # never touch folders (MultiTool itself, projects, data)
        if path.is_symlink() and path.resolve() == root:
            continue  # handled below, only after a successful restart
        if not is_legacy_artifact(path.name, version):
            continue
        if not dry_run:
            path.unlink()
        removed.append(path.name)
    # Temporary Transkript -> MultiTool path link: removed only after a successful setup.
    alias = desktop / 'Transkript'
    if after_restart and alias.is_symlink() and alias.resolve() == root:
        if not dry_run:
            alias.unlink()
        removed.append('Transkript (uyumluluk bağlantısı)')
    return removed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description='Eski MultiTool/Transkript sürüm dosyalarını temizler.')
    parser.add_argument('--after-restart', action='store_true', help='Transkript uyumluluk bağlantısını da kaldır')
    parser.add_argument('--dry-run', action='store_true', help='Hiçbir şeyi silme, yalnızca listele')
    parser.add_argument('--desktop', type=Path, default=ROOT.parent, help='Taranacak klasör (varsayılan: proje klasörünün üstü)')
    args = parser.parse_args(argv)
    label = 'Silinecek' if args.dry_run else 'Eski sürüm dosyası kaldırıldı'
    for name in cleanup(args.desktop, after_restart=args.after_restart, dry_run=args.dry_run):
        print(f'{label}: {name}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
