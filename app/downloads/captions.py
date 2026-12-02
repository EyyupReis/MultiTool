"""Transcripts from the source's own captions (YouTube subtitles / auto captions).

Much faster than speech recognition: the caption track is a few kilobytes. The track
is chosen as: manual subtitles in the video's language → Turkish → English → any manual
track → automatic captions in the original language → Turkish → English. It is written
as ``.srt`` (timed) and ``.txt`` (plain transcript, one paragraph per ~minute).
"""
from __future__ import annotations

from dataclasses import dataclass
import html
import json
import re
import threading
import time
from typing import Any

import httpx

from .. import network
from .segmented import make_client

PREFERRED = ('tr', 'en')
FORMAT_ORDER = ('json3', 'vtt', 'srv3', 'srv1', 'ttml')
MAX_TRACK_BYTES = 20 * 1024 * 1024
PARALLEL = 2               # the caption server answers 429 to bursts: a few at a time, spaced out
SPACING = 0.35
LIMIT_PAUSE = 20.0         # everyone waits this long after a 429

_slots = threading.BoundedSemaphore(PARALLEL)
_gate = threading.Lock()
_next_at = 0.0


class CaptionsLimited(Exception):
    """The caption server asked us to slow down (HTTP 429); the track does exist."""


def pause_left() -> float:
    return max(0.0, _next_at - time.monotonic())


def _reserve() -> float:
    """Seconds to wait before this request (requests are spaced ``SPACING`` apart)."""
    global _next_at
    with _gate:
        stamp = time.monotonic()
        wait = max(0.0, _next_at - stamp)
        if wait <= SPACING * 4:
            _next_at = max(stamp, _next_at) + SPACING
        return wait


@dataclass
class Track:
    language: str
    url: str
    ext: str
    automatic: bool
    name: str = ''


@dataclass
class Cue:
    start: float
    end: float
    text: str


def _base(code: str) -> str:
    return code.split('-')[0].lower()


def _pick_format(entries: list[dict]) -> tuple[str, str] | None:
    usable = [e for e in entries or [] if isinstance(e, dict) and str(e.get('url') or '').startswith('http')]
    for wanted in FORMAT_ORDER:
        for entry in usable:
            if entry.get('ext') == wanted:
                return entry['url'], wanted
    return None


def choose_track(info: dict, preferred: tuple[str, ...] = PREFERRED) -> Track | None:
    """Best caption track for a transcript, or ``None`` when the source has none."""
    original = str(info.get('language') or '').lower()
    manual = {k: v for k, v in (info.get('subtitles') or {}).items() if k != 'live_chat'}
    automatic = info.get('automatic_captions') or {}

    def find(tracks: dict, code: str, auto: bool) -> Track | None:
        if not code:
            return None
        names = [name for name in tracks if name.lower() == code] + \
                [name for name in tracks if _base(name) == _base(code) and name.lower() != code]
        for name in names:
            picked = _pick_format(tracks[name])
            if picked:
                return Track(name, picked[0], picked[1], auto, str((tracks[name][0] or {}).get('name') or ''))
        return None

    for code in (original, *preferred):
        track = find(manual, code, False)
        if track:
            return track
    for name in manual:
        track = find(manual, name.lower(), False)
        if track:
            return track
    # YouTube marks the spoken-language ASR track "<lang>-orig"; the others are machine translations.
    origin = next((name for name in automatic if name.endswith('-orig')), '')
    for code in (origin.lower(), original, *preferred):
        track = find(automatic, code, True)
        if track:
            return track
    return None


def fetch(track: Track, timeout: float = 20.0) -> str:
    """Download the caption text through the automatic network route."""
    global _next_at
    with _slots:
        wait = _reserve()
        if wait > SPACING * 4:
            raise CaptionsLimited('Altyazı sunucusu geçici olarak sınırladı.')
        time.sleep(wait)
        try:
            return _fetch(track, timeout)
        except CaptionsLimited:
            with _gate:
                _next_at = max(_next_at, time.monotonic() + LIMIT_PAUSE)
            raise


def _fetch(track: Track, timeout: float) -> str:
    route, proxy = network.route_for(track.url)
    try:
        with make_client(track.url, 1, timeout, proxy=proxy) as client:
            response = client.get(track.url, follow_redirects=True)
            if response.status_code == 429:
                raise CaptionsLimited('Altyazı sunucusu geçici olarak sınırladı.')
            response.raise_for_status()
            if len(response.content) > MAX_TRACK_BYTES:
                raise ValueError('Altyazı dosyası çok büyük.')
            return response.text
    except httpx.TransportError:
        network.report_failure(route)
        raise


def _clean(text: str) -> str:
    # srv1/srv3 escape twice (&amp;#39;); tags such as <c>/<font> are dropped.
    text = html.unescape(html.unescape(re.sub(r'<[^>]+>', '', text)))
    return re.sub(r'\s+', ' ', text).strip()


def parse_json3(text: str) -> list[Cue]:
    data = json.loads(text)
    cues: list[Cue] = []
    for event in data.get('events') or []:
        segs = event.get('segs')
        if not segs or event.get('aAppend'):
            continue
        words = _clean(''.join(str(seg.get('utf8') or '') for seg in segs))
        if not words:
            continue
        start = float(event.get('tStartMs') or 0) / 1000
        end = start + float(event.get('dDurationMs') or 0) / 1000
        cues.append(Cue(start, max(end, start + 0.2), words))
    return _tidy(cues)


TIMESTAMP = re.compile(r'(?:(\d+):)?(\d{1,2}):(\d{2})[.,](\d{1,3})')


def _seconds(match: re.Match) -> float:
    hours, minutes, seconds, fraction = match.groups()
    return int(hours or 0) * 3600 + int(minutes) * 60 + int(seconds) + int(fraction.ljust(3, '0')) / 1000


def parse_vtt(text: str) -> list[Cue]:
    cues: list[Cue] = []
    for block in re.split(r'\r?\n\r?\n', text):
        lines = [line for line in block.splitlines() if line.strip()]
        for index, line in enumerate(lines):
            if '-->' in line:
                stamps = TIMESTAMP.findall(line)
                parts = list(TIMESTAMP.finditer(line))
                if len(parts) < 2:
                    break
                words = _clean(' '.join(lines[index + 1:]))
                if words:
                    cues.append(Cue(_seconds(parts[0]), _seconds(parts[1]), words))
                del stamps
                break
    return _tidy(cues)


def parse_xml(text: str) -> list[Cue]:
    """srv1/srv3/ttml: ``<text start dur>`` or ``<p t d>`` / ``<p begin end>`` elements."""
    cues: list[Cue] = []
    for match in re.finditer(r'<(text|p)\b([^>]*)>(.*?)</\1>', text, re.S):
        attrs = dict(re.findall(r'(\w+)="([^"]*)"', match.group(2)))
        words = _clean(match.group(3).replace('<br />', ' '))
        if not words:
            continue
        try:
            if 'start' in attrs:
                start = float(attrs['start'])
                end = start + float(attrs.get('dur') or 0)
            elif 't' in attrs:
                start = int(attrs['t']) / 1000
                end = start + int(attrs.get('d') or 0) / 1000
            else:
                begin = TIMESTAMP.search(attrs.get('begin', ''))
                finish = TIMESTAMP.search(attrs.get('end', ''))
                start = _seconds(begin) if begin else 0.0
                end = _seconds(finish) if finish else start
        except ValueError:
            continue
        cues.append(Cue(start, max(end, start + 0.2), words))
    return _tidy(cues)


def _tidy(cues: list[Cue]) -> list[Cue]:
    """Sort, drop rolling duplicates (auto captions repeat the previous line) and overlaps."""
    cues.sort(key=lambda cue: cue.start)
    result: list[Cue] = []
    for cue in cues:
        if result and cue.text == result[-1].text:
            result[-1].end = max(result[-1].end, cue.end)
            continue
        if result and result[-1].end > cue.start:
            result[-1].end = cue.start
        result.append(cue)
    return [cue for cue in result if cue.end > cue.start]


def parse(text: str, ext: str) -> list[Cue]:
    if ext == 'json3':
        return parse_json3(text)
    if ext == 'vtt':
        return parse_vtt(text)
    return parse_xml(text)


def _stamp(seconds: float) -> str:
    millis = int(round(seconds * 1000))
    hours, rest = divmod(millis, 3_600_000)
    minutes, rest = divmod(rest, 60_000)
    secs, millis = divmod(rest, 1000)
    return f'{hours:02d}:{minutes:02d}:{secs:02d},{millis:03d}'


def to_srt(cues: list[Cue]) -> str:
    return '\n'.join(f'{index}\n{_stamp(cue.start)} --> {_stamp(cue.end)}\n{cue.text}\n'
                     for index, cue in enumerate(cues, 1))


def to_text(cues: list[Cue], title: str = '', paragraph_seconds: float = 60.0) -> str:
    """Plain transcript; a new paragraph about every minute (or after a long pause)."""
    paragraphs: list[str] = []
    current: list[str] = []
    started = None
    last_end = 0.0
    for cue in cues:
        if current and (cue.start - (started or 0) >= paragraph_seconds or cue.start - last_end > 4):
            paragraphs.append(' '.join(current))
            current, started = [], None
        if started is None:
            started = cue.start
        current.append(cue.text)
        last_end = cue.end
    if current:
        paragraphs.append(' '.join(current))
    header = f'{title}\n\n' if title else ''
    return header + '\n\n'.join(paragraphs) + '\n'


def transcript_files(info: dict, title: str = '') -> dict[str, Any] | None:
    """``{"srt", "txt", "language", "automatic"}`` for the best track, or ``None``."""
    track = choose_track(info)
    if track is None:
        return None
    cues = parse(fetch(track), track.ext)
    if not cues:
        return None
    return {'srt': to_srt(cues), 'txt': to_text(cues, title), 'language': track.language,
            'automatic': track.automatic}
