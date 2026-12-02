"""IDM-like download manager: segmented HTTP engine, yt-dlp media task, persistent queue."""

from .manager import DownloadConflict, DownloadManager, DownloadNotFound

__all__ = ['DownloadConflict', 'DownloadManager', 'DownloadNotFound']
