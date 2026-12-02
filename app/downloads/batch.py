"""Batch download patterns (IDM "Add batch download").

``https://x/img[001-120].jpg`` expands to ``img001.jpg … img120.jpg``. Supported sets:

* ``[1-20]``   numbers, no padding
* ``[01-20]``  zero padded to the width of the written bounds (``01 … 20``)
* ``[a-z]`` / ``[A-Z]``  letters (both bounds in the same case)

Several sets multiply (``[1-3]/[a-b]`` → 6 URLs, the first set varies slowest);
descending ranges count down. Other bracketed text (an IPv6 host such as ``[::1]``) is
left untouched. More than :data:`MAX_URLS` results is an error.
"""
from __future__ import annotations

import itertools
import re

MAX_URLS = 1000
_SET = re.compile(r'\[(?:(\d{1,9})-(\d{1,9})|([a-z])-([a-z])|([A-Z])-([A-Z]))\]')


class PatternError(ValueError):
    """Invalid or too large pattern; the message is user-facing (Turkish)."""


def _values(match: re.Match) -> list[str]:
    if match.group(1) is not None:
        first, last = match.group(1), match.group(2)
        start, end = int(first), int(last)
        padded = (len(first) > 1 and first.startswith('0')) or (len(last) > 1 and last.startswith('0'))
        width = max(len(first), len(last)) if padded else 0
        step = 1 if end >= start else -1
        return [str(number).zfill(width) for number in range(start, end + step, step)]
    first, last = (match.group(3), match.group(4)) if match.group(3) else (match.group(5), match.group(6))
    step = 1 if ord(last) >= ord(first) else -1
    return [chr(code) for code in range(ord(first), ord(last) + step, step)]


def expand_pattern(pattern: str, limit: int = MAX_URLS) -> list[str]:
    """All URLs described by ``pattern`` (the pattern itself when it has no set)."""
    text = (pattern or '').strip()
    if not text:
        raise PatternError('Bir bağlantı deseni gir, ör. https://site.com/resim[001-120].jpg')
    matches = list(_SET.finditer(text))
    if not matches:
        return [text]
    sets = [_values(match) for match in matches]
    total = 1
    for values in sets:
        total *= len(values)
        if total > limit:
            raise PatternError(f'Desen en fazla {limit} bağlantı üretebilir; bu desen daha fazlasını üretiyor.')
    literals = []
    position = 0
    for match in matches:
        literals.append(text[position:match.start()])
        position = match.end()
    tail = text[position:]
    urls = []
    for combination in itertools.product(*sets):
        urls.append(''.join(part + value for part, value in zip(literals, combination)) + tail)
    return urls
