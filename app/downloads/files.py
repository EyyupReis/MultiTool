"""Filename handling shared by downloads and transcription jobs.

Everything that turns remote input (URL paths, ``Content-Disposition``, media titles)
into a local file name goes through :func:`sanitize_filename`, and every final file is
placed with :func:`publish_file`, which never overwrites an existing file.
"""
from __future__ import annotations

import errno
import mimetypes
import os
from pathlib import Path
import re
import shutil
from urllib.parse import unquote, urlsplit

INVALID_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f\x7f]')
RESERVED_NAMES = re.compile(r'^(con|prn|aux|nul|com[1-9]|lpt[1-9])(\..*)?$', re.IGNORECASE)
# Leave room for " (999)" and the ".mtpart" suffix within the common 255-byte limit.
MAX_NAME_BYTES = 200
GENERIC_TYPES = {'application/octet-stream', 'binary/octet-stream', 'application/force-download',
                 'application/download', 'application/x-download'}


def _truncate_utf8(text: str, limit: int) -> str:
    encoded = text.encode('utf-8')
    if len(encoded) <= limit:
        return text
    return encoded[:limit].decode('utf-8', 'ignore')


def sanitize_filename(name: str | None, fallback: str = 'indirme') -> str:
    """Return a safe single path component for Linux and Windows.

    Directory parts are discarded, reserved characters become ``-``, leading/trailing
    dots and spaces are stripped, Windows device names are prefixed and the length is
    bounded in UTF-8 bytes while preserving a short extension.
    """
    text = str(name or '').replace('\\', '/').split('/')[-1]
    text = INVALID_CHARS.sub('-', text)
    text = re.sub(r'\s+', ' ', text).strip(' .')
    if not text or text in {'.', '..'}:
        text = fallback
    if RESERVED_NAMES.match(text):
        text = 'MT-' + text
    stem, dot, extension = text.rpartition('.')
    if not dot or not stem or len(extension) > 12 or ' ' in extension:
        stem, extension = text, ''
    suffix = '.' + extension if extension else ''
    stem = _truncate_utf8(stem, MAX_NAME_BYTES - len(suffix.encode('utf-8'))).rstrip(' .') or fallback
    return stem + suffix


def filename_from_url(url: str) -> str:
    """Last non-empty path segment of ``url`` (percent-decoded), or ``''``."""
    try:
        path = urlsplit(url).path
    except ValueError:
        return ''
    segment = next((part for part in reversed(path.split('/')) if part), '')
    return unquote(segment, errors='replace')


def _rfc5987(value: str) -> str | None:
    """Decode an RFC 5987 ``charset'lang'percent-encoded`` value."""
    match = re.fullmatch(r"([A-Za-z0-9!#$&+\-^_`{}~]*)'[A-Za-z0-9-]*'(.*)", value.strip())
    if not match:
        return None
    charset = match.group(1) or 'utf-8'
    try:
        return unquote(match.group(2), encoding=charset, errors='strict')
    except (LookupError, UnicodeDecodeError):
        return unquote(match.group(2), encoding='utf-8', errors='replace')


def parse_content_disposition(header: str | None) -> tuple[str | None, str | None]:
    """Return ``(disposition_type, filename)`` from a ``Content-Disposition`` header.

    ``filename*`` (RFC 6266 / RFC 5987) wins over ``filename``. Quoted strings with
    backslash escapes and bare tokens are supported.
    """
    if not header:
        return None, None
    disposition = header.split(';', 1)[0].strip().lower() or None
    parameters: dict[str, str] = {}
    for match in re.finditer(r';\s*([^\s=;]+)\s*=\s*("(?:[^"\\]|\\.)*"|[^;]*)', header):
        key = match.group(1).lower()
        value = match.group(2).strip()
        if value.startswith('"') and value.endswith('"') and len(value) >= 2:
            value = re.sub(r'\\(.)', r'\1', value[1:-1])
        parameters.setdefault(key, value)
    filename = None
    if 'filename*' in parameters:
        filename = _rfc5987(parameters['filename*'])
    if not filename and parameters.get('filename'):
        filename = parameters['filename']
        # Some servers send raw UTF-8 bytes that were decoded as latin-1 by the HTTP stack.
        try:
            filename = filename.encode('latin-1').decode('utf-8')
        except (UnicodeEncodeError, UnicodeDecodeError):
            pass
        if '%' in filename and re.search(r'%[0-9A-Fa-f]{2}', filename):
            filename = unquote(filename)
    return disposition, filename


def guess_extension(content_type: str | None) -> str:
    mime = (content_type or '').split(';', 1)[0].strip().lower()
    if not mime or mime in GENERIC_TYPES:
        return ''
    overrides = {'audio/mpeg': '.mp3', 'audio/mp4': '.m4a', 'video/mp4': '.mp4', 'audio/ogg': '.ogg',
                 'video/webm': '.webm', 'audio/webm': '.weba', 'application/zip': '.zip', 'text/plain': '.txt',
                 'image/jpeg': '.jpg', 'video/x-matroska': '.mkv', 'application/x-matroska': '.mkv'}
    return overrides.get(mime) or mimetypes.guess_extension(mime) or ''


def choose_filename(*, suggested: str = '', disposition: str | None = None, url: str = '',
                    content_type: str | None = None, fallback: str = 'indirme') -> str:
    """Pick the best file name for a download and make sure it has an extension."""
    _, from_header = parse_content_disposition(disposition)
    name = suggested.strip() or from_header or filename_from_url(url) or fallback
    name = sanitize_filename(name, fallback)
    if '.' not in name.strip('.'):
        name = sanitize_filename(name + guess_extension(content_type), fallback)
    return name


def unique_path(directory: Path, name: str) -> Path:
    """First non-existing ``directory/name`` using ``name (1).ext`` style suffixes."""
    candidate = directory / name
    stem, suffix = Path(name).stem, Path(name).suffix
    if name.lower().endswith(('.tar.gz', '.tar.bz2', '.tar.xz', '.tar.zst')):
        stem, suffix = name[:-len(Path(Path(name).stem).suffix + suffix)], Path(Path(name).stem).suffix + suffix
    counter = 1
    while candidate.exists() or candidate.is_symlink():
        candidate = directory / f'{stem} ({counter}){suffix}'
        counter += 1
    return candidate


def publish_file(source: Path, directory: Path, name: str) -> Path:
    """Move ``source`` into ``directory`` under a collision-free version of ``name``.

    The destination is reserved with ``O_EXCL`` first, so concurrent publishers never
    overwrite each other or an existing user file.
    """
    directory.mkdir(parents=True, exist_ok=True)
    name = sanitize_filename(name)
    while True:
        destination = unique_path(directory, name)
        try:
            descriptor = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
        except FileExistsError:
            continue
        os.close(descriptor)
        break
    try:
        try:
            os.replace(source, destination)
        except OSError as exc:
            if exc.errno != errno.EXDEV:
                raise
            # Different filesystems: copy into the reserved file, then drop the source.
            with source.open('rb') as reader, destination.open('wb') as writer:
                shutil.copyfileobj(reader, writer, 4 * 1024 * 1024)
            source.unlink()
    except BaseException:
        destination.unlink(missing_ok=True)
        raise
    if os.name != 'nt':
        # Partial files are private (0600); the finished file gets normal user-file permissions.
        try:
            os.chmod(destination, 0o644)
        except OSError:
            pass
    return destination


def copy_file(source: Path, directory: Path, name: str) -> Path:
    """Copy ``source`` into ``directory`` without overwriting (reflink when possible)."""
    directory.mkdir(parents=True, exist_ok=True)
    name = sanitize_filename(name)
    while True:
        destination = unique_path(directory, name)
        try:
            writer = destination.open('xb')
        except FileExistsError:
            continue
        break
    try:
        with source.open('rb') as reader, writer:
            cloned = False
            if os.name != 'nt':
                try:
                    import fcntl
                    fcntl.ioctl(writer.fileno(), 0x40049409, reader.fileno())  # FICLONE
                    cloned = True
                except (OSError, ImportError):
                    pass
            if not cloned:
                shutil.copyfileobj(reader, writer, 1024 * 1024)
    except BaseException:
        destination.unlink(missing_ok=True)
        raise
    return destination
