"""How much disk space a list of videos will take, from durations only (no extra requests).

The numbers are typical YouTube bit rates (picture + sound), so every answer is a range and
the UI says "yaklaşık". Opening each page for exact sizes would cost one request per video,
which is what makes YouTube ask for a "not a bot" check.
"""
from __future__ import annotations

from typing import Any, Iterable

# bits per second, picture + sound: (compact, rich)
VIDEO_RATES: dict[int, tuple[int, int]] = {
    4320: (18_000_000, 36_000_000), 2160: (8_000_000, 18_000_000), 1440: (4_500_000, 9_000_000),
    1080: (1_500_000, 4_000_000), 720: (900_000, 2_200_000), 480: (500_000, 1_100_000),
    360: (350_000, 750_000), 240: (220_000, 420_000), 144: (150_000, 250_000),
}
AUDIO_RATE = (110_000, 150_000)
TRANSCRIPT_BYTES = 60_000
SHORT_SECONDS = 180              # vertical videos up to here never exceed 1080p
UNKNOWN_SECONDS = 600
UNKNOWN_SHORT_SECONDS = 40


def video_rate(height: int) -> tuple[int, int]:
    """The rate of the nearest known quality at or below ``height`` (0 = best: 1080p – 4K)."""
    if not height:
        return VIDEO_RATES[1080][0], VIDEO_RATES[2160][1]
    for known in sorted(VIDEO_RATES, reverse=True):
        if known <= height:
            return VIDEO_RATES[known]
    return VIDEO_RATES[144]


def durations(entries: Iterable[dict[str, Any]], *, shorts: bool = False) -> tuple[float, int]:
    """``(seconds of all entries, how many had no duration)``; missing ones take the average.

    YouTube gives no durations in lists of Shorts.
    """
    known, missing = [], 0
    for entry in entries:
        value = entry.get('duration')
        if isinstance(value, (int, float)) and value > 0:
            known.append(float(value))
        else:
            missing += 1
    average = sum(known) / len(known) if known else UNKNOWN_SHORT_SECONDS if shorts else UNKNOWN_SECONDS
    return sum(known) + average * missing, missing


def estimate(entries: list[dict[str, Any]]) -> dict[str, Any]:
    """Sizes for every output: ``{"seconds", "unknown", "video": {"1080": [low, high]}, …}``."""
    long_seconds, long_missing = durations(entry for entry in entries if not entry.get('short'))
    short_seconds, short_missing = durations((entry for entry in entries if entry.get('short')), shorts=True)

    def size(rate: tuple[int, int], short_rate: tuple[int, int]) -> list[int]:
        return [int((long_seconds * rate[i] + short_seconds * short_rate[i]) / 8) for i in (0, 1)]

    video = {str(height): size(video_rate(height), video_rate(min(height, 1080))) for height in VIDEO_RATES}
    video['0'] = size(video_rate(0), VIDEO_RATES[1080])
    return {'seconds': int(long_seconds + short_seconds), 'unknown': long_missing + short_missing,
            'shorts': sum(1 for entry in entries if entry.get('short')),
            'video': video, 'audio': size(AUDIO_RATE, AUDIO_RATE),
            'transcript': [len(entries) * TRANSCRIPT_BYTES // 3, len(entries) * TRANSCRIPT_BYTES]}


def rates() -> dict[str, Any]:
    """The table for the UI (it sums the selected rows itself)."""
    return {'video': {'0': list(video_rate(0)), **{str(k): list(v) for k, v in VIDEO_RATES.items()}},
            'audio': list(AUDIO_RATE), 'transcript_bytes': TRANSCRIPT_BYTES,
            'unknown_seconds': UNKNOWN_SECONDS, 'short_seconds': UNKNOWN_SHORT_SECONDS}


def entry_bytes(duration: float | None, media: dict[str, Any], short: bool = False) -> int | None:
    """Middle estimate for one video, used for the progress of a whole list."""
    kind = media.get('kind')
    if kind == 'transcript':
        return TRANSCRIPT_BYTES // 2
    if not duration or duration <= 0:
        if not short:
            return None
        duration = UNKNOWN_SHORT_SECONDS
    if kind == 'audio':
        low, high = AUDIO_RATE
    else:
        height = int(media.get('video_height') or 0)
        low, high = VIDEO_RATES[1080] if not height or duration <= SHORT_SECONDS and height > 1080 else video_rate(height)
    return int(duration * (low + high) / 2 / 8)
