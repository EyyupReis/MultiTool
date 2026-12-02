"""Map file names / MIME types to IDM-style download categories."""
from __future__ import annotations

from pathlib import PurePosixPath

CATEGORIES = ('video', 'audio', 'document', 'archive', 'program', 'image', 'other')
# Folder names used when settings.download.sort_into_folders is enabled.
FOLDER_NAMES = {'video': 'Video', 'audio': 'Ses', 'document': 'Belgeler', 'archive': 'Arşivler',
                'program': 'Programlar', 'image': 'Resimler', 'other': 'Diğer'}

EXTENSIONS: dict[str, frozenset[str]] = {
    'video': frozenset('mp4 mkv webm mov avi m4v wmv flv mpg mpeg 3gp ts m2ts ogv vob'.split()),
    'audio': frozenset('mp3 m4a aac flac wav ogg oga opus wma aiff aif alac mka weba m4b ac3'.split()),
    'document': frozenset('pdf doc docx odt rtf txt md xls xlsx ods csv ppt pptx odp epub mobi djvu tex'.split()),
    'archive': frozenset('zip rar 7z tar gz tgz bz2 tbz2 xz txz zst lz lzma cab iso img dmg'.split()),
    'program': frozenset('exe msi msix appx apk deb rpm appimage flatpak snap pkg sh bat cmd jar'.split()),
    'image': frozenset('jpg jpeg png gif webp bmp svg tif tiff heic avif ico raw psd'.split()),
}
# Extensions that are web pages or streaming manifests: never a "direct file".
PAGE_EXTENSIONS = frozenset('html htm xhtml php php3 asp aspx jsp cgi shtml m3u8 mpd'.split())


def extension_of(name: str) -> str:
    suffix = PurePosixPath(name or '').suffix.lower().lstrip('.')
    return suffix if len(suffix) <= 12 else ''


def category_for(name: str, content_type: str | None = None) -> str:
    """Category from the file extension, falling back to the MIME type."""
    extension = extension_of(name)
    for category, extensions in EXTENSIONS.items():
        if extension in extensions:
            return category
    mime = (content_type or '').split(';', 1)[0].strip().lower()
    major = mime.split('/', 1)[0]
    if major in {'video', 'audio', 'image'}:
        return major
    if mime in {'application/pdf', 'application/msword', 'application/epub+zip'} or mime.startswith(
            ('application/vnd.openxmlformats', 'application/vnd.oasis', 'application/vnd.ms-')):
        return 'document'
    if mime in {'application/zip', 'application/x-7z-compressed', 'application/x-rar-compressed',
                'application/vnd.rar', 'application/gzip', 'application/x-tar', 'application/x-xz'}:
        return 'archive'
    if mime in {'application/x-msdownload', 'application/x-msi', 'application/vnd.android.package-archive',
                'application/x-debian-package', 'application/x-rpm'}:
        return 'program'
    return 'other'


def is_direct_file_name(name: str) -> bool:
    """True when the extension alone identifies a downloadable file (not a page/manifest)."""
    extension = extension_of(name)
    return bool(extension) and extension not in PAGE_EXTENSIONS and any(
        extension in extensions for extensions in EXTENSIONS.values())
