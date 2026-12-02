"""Extras written into a finished media file: title / channel / date, chapters and the cover.

Everything is a stream copy (no re-encoding) and best effort: a missing cover or an
unreachable SponsorBlock server never costs the video.
"""
from __future__ import annotations

import hashlib
import json
import logging
from pathlib import Path
import re
from typing import Any
from urllib.parse import urlsplit

import httpx

from .. import network

SPONSOR_API = 'https://sponsor.ajay.app/api/skipSegments/'
SPONSOR_LABELS = {'sponsor': 'Reklam', 'selfpromo': 'Kendi tanıtımı', 'interaction': 'Abone ol / beğen',
                  'intro': 'Giriş', 'outro': 'Kapanış', 'preview': 'Özet', 'music_offtopic': 'Müzik dışı'}
COVER_HOSTS = ('ytimg.com', 'ggpht.com', 'googleusercontent.com', 'vimeocdn.com')
COVER_LIMIT = 8 * 1024 * 1024
COVER_CONTAINERS = frozenset({'mp4', 'm4a', 'mkv', 'mp3'})
TIMEOUT = 12.0


def _get(url: str, **kwargs) -> httpx.Response:
    _, proxy = network.route_for(url)
    with httpx.Client(proxy=proxy, timeout=TIMEOUT, follow_redirects=False, trust_env=False) as client:
        return client.get(url, **kwargs)


# --------------------------------------------------------------------------- chapters
def own_chapters(info: dict[str, Any]) -> list[dict[str, Any]]:
    result = []
    for item in info.get('chapters') or []:
        start, end = item.get('start_time'), item.get('end_time')
        if isinstance(start, (int, float)) and isinstance(end, (int, float)) and end > start >= 0:
            result.append({'start': float(start), 'end': float(end), 'title': str(item.get('title') or 'Bölüm')[:200]})
    return result


def sponsor_segments(video_id: str) -> list[dict[str, Any]]:
    """SponsorBlock segments; only the first characters of the id's hash leave this computer."""
    digest = hashlib.sha256(video_id.encode()).hexdigest()
    response = _get(SPONSOR_API + digest[:4], params={'categories': json.dumps(list(SPONSOR_LABELS))})
    if response.status_code == 404:
        return []
    response.raise_for_status()
    found = []
    for video in response.json():
        if video.get('videoID') != video_id:
            continue
        for segment in video.get('segments') or []:
            start, end = (segment.get('segment') or [0, 0])[:2]
            label = SPONSOR_LABELS.get(segment.get('category'))
            if label and segment.get('actionType', 'skip') == 'skip' and end - start >= 1:
                found.append({'start': float(start), 'end': float(end), 'title': f'[{label}]'})
    return sorted(found, key=lambda item: item['start'])


def with_sponsors(chapters: list[dict], sponsors: list[dict], duration: float) -> list[dict]:
    """Chapters with the sponsored parts marked; the list covers the video without overlaps."""
    if not sponsors:
        return chapters
    base = chapters or [{'start': 0.0, 'end': float(duration or 0) or sponsors[-1]['end'], 'title': 'Video'}]
    merged: list[dict] = []
    for sponsor in sponsors:
        if merged and sponsor['start'] < merged[-1]['end']:
            merged[-1]['end'] = max(merged[-1]['end'], sponsor['end'])
        else:
            merged.append(dict(sponsor))
    result: list[dict] = []
    for chapter in base:
        at = chapter['start']
        for sponsor in merged:
            if sponsor['end'] <= at or sponsor['start'] >= chapter['end']:
                continue
            if sponsor['start'] - at >= 1:
                result.append({'start': at, 'end': sponsor['start'], 'title': chapter['title']})
            at = sponsor['end']
        if chapter['end'] - at >= 1:
            result.append({'start': at, 'end': chapter['end'], 'title': chapter['title']})
    return sorted(result + merged, key=lambda item: item['start'])


# --------------------------------------------------------------------------- ffmpeg input
def _escape(value: object) -> str:
    text = str(value).replace('\r', '')
    return re.sub(r'([=;#\\\n])', r'\\\1', text)


def tags(info: dict[str, Any]) -> dict[str, str]:
    date = str(info.get('upload_date') or '')
    values = {'title': info.get('title'), 'artist': info.get('artist') or info.get('channel') or info.get('uploader'),
              'album': info.get('album'), 'date': f'{date[:4]}-{date[4:6]}-{date[6:8]}' if len(date) == 8 else '',
              'comment': info.get('webpage_url'), 'description': str(info.get('description') or '')[:4000]}
    return {key: str(value) for key, value in values.items() if value}


def metadata_file(info: dict[str, Any], chapters: list[dict], folder: Path) -> Path:
    lines = [';FFMETADATA1', *(f'{key}={_escape(value)}' for key, value in tags(info).items())]
    for chapter in chapters:
        lines += ['[CHAPTER]', 'TIMEBASE=1/1000', f"START={int(chapter['start'] * 1000)}",
                  f"END={int(chapter['end'] * 1000)}", f"title={_escape(chapter['title'])}"]
    path = folder / 'metadata.txt'
    path.write_text('\n'.join(lines) + '\n', encoding='utf-8')
    return path


def _cover_url(info: dict[str, Any]) -> str:
    """A JPEG cover (WebP is not accepted inside MP4 files)."""
    video = str(info.get('id') or '')
    if str(info.get('extractor_key') or info.get('extractor') or '').lower().startswith('youtube') \
            and re.fullmatch(r'[A-Za-z0-9_-]{11}', video):
        return f'https://i.ytimg.com/vi/{video}/hqdefault.jpg'
    url = str(info.get('thumbnail') or '')
    host = (urlsplit(url).hostname or '').lower()
    known = any(host == name or host.endswith('.' + name) for name in COVER_HOSTS)
    return url if url.startswith('https://') and known else ''


def cover_file(info: dict[str, Any], folder: Path) -> Path | None:
    candidates = [_cover_url(info)]
    if candidates[0].endswith('/hqdefault.jpg'):
        candidates.insert(0, candidates[0].replace('hqdefault', 'maxresdefault'))
    for url in filter(None, candidates):
        try:
            response = _get(url)
            data = response.content
            if response.status_code == 200 and data[:3] == b'\xff\xd8\xff' and len(data) <= COVER_LIMIT:
                path = folder / 'cover.jpg'
                path.write_bytes(data)
                return path
        except Exception:  # noqa: BLE001 - only a picture
            logging.debug('Kapak alınamadı', exc_info=True)
    return None


def prepare(info: dict[str, Any], options: dict[str, Any], folder: Path) -> dict[str, Path | None]:
    """Files for the join step: ``{"metadata": path, "cover": path}`` (each may be ``None``)."""
    result: dict[str, Path | None] = {'metadata': None, 'cover': None}
    try:
        chapters = own_chapters(info)
        if options.get('sponsorblock') == 'mark' and re.fullmatch(r'[A-Za-z0-9_-]{11}', str(info.get('id') or '')):
            try:
                chapters = with_sponsors(chapters, sponsor_segments(str(info['id'])), info.get('duration') or 0)
            except Exception:  # noqa: BLE001 - optional service
                logging.info('SponsorBlock yanıt vermedi')
        if options.get('embed_metadata') or (chapters and options.get('sponsorblock') == 'mark'):
            result['metadata'] = metadata_file(info, chapters, folder)
        if options.get('embed_cover'):
            result['cover'] = cover_file(info, folder)
    except Exception:  # noqa: BLE001 - never costs the video
        logging.warning('Dosya bilgileri hazırlanamadı', exc_info=True)
    return result


def ffmpeg_inputs(files: dict[str, Path | None], container: str, next_input: int) -> tuple[list[str], list[str]]:
    """``(input arguments, output arguments)`` that add the metadata and the cover."""
    inputs: list[str] = []
    output: list[str] = []
    if files.get('metadata'):
        inputs += ['-f', 'ffmetadata', '-i', str(files['metadata'])]
        output += ['-map_metadata', str(next_input), '-map_chapters', str(next_input)]
        next_input += 1
    cover = files.get('cover')
    if cover and container in COVER_CONTAINERS:
        if container == 'mkv':
            output += ['-attach', str(cover), '-metadata:s:t', 'mimetype=image/jpeg', '-metadata:s:t', 'filename=cover.jpg']
        else:
            inputs += ['-i', str(cover)]
            position = 'v:0' if container in {'m4a', 'mp3'} else 'v:1'
            output += ['-map', f'{next_input}:v:0', f'-c:{position}', 'copy', f'-disposition:{position}', 'attached_pic']
    return inputs, output
