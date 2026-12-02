"""Keep speech recognition from exhausting the computer's memory.

A Whisper model needs 1-4 GB. When that does not fit, the kernel kills whatever it likes -
the browser, the terminal, the desktop. So the worker (1) checks before loading, (2) waits
for memory to become free, and (3) volunteers to be the first process to be killed.
"""
from __future__ import annotations

import os
from pathlib import Path
import time
from typing import Callable

# Measured with faster-whisper (CPU and CUDA): peak while loading ~ model file + 450 MB;
# the rest covers one block of audio (engine.BLOCK_SECONDS) and the spectrogram made from it.
MODEL_OVERHEAD = 800 * 1024 * 1024
WAIT_SECONDS = 90.0
MEMINFO = Path('/proc/meminfo')


class NotEnoughMemory(MemoryError):
    """User-facing (Turkish) explanation."""


def available_bytes() -> int | None:
    """Memory that can be used without swapping; ``None`` where it cannot be read."""
    try:
        for line in MEMINFO.read_text().splitlines():
            if line.startswith('MemAvailable:'):
                return int(line.split()[1]) * 1024
    except (OSError, ValueError, IndexError):
        pass
    return None


def model_bytes(model_path) -> int:
    """Memory needed to load and use the model (0 = unknown)."""
    try:
        return (Path(model_path) / 'model.bin').stat().st_size + MODEL_OVERHEAD
    except (OSError, TypeError):
        return 0


def _gb(value: float) -> str:
    return f'{value / 1024 ** 3:.1f}'.replace('.', ',') + ' GB'


def wait_for_model(model_path, update: Callable[..., None], *, wait: float = WAIT_SECONDS,
                   sleep: Callable[[float], None] = time.sleep) -> None:
    """Return when the model fits; raise :class:`NotEnoughMemory` when it does not after ``wait``."""
    needed = model_bytes(model_path)
    waited = 0.0
    while needed:
        free = available_bytes()
        if free is None or free >= needed:
            return
        if waited >= wait:
            raise NotEnoughMemory(
                f'Bellek yetersiz: bu model için yaklaşık {_gb(needed)} gerekiyor, boşta {_gb(free)} var. '
                'Bilgisayar donmasın diye başlatılmadı. Açık programları (özellikle tarayıcı sekmelerini) kapat ya da '
                'daha küçük bir model seçip yeniden dene; hazırlanan ses korunuyor.')
        update(message=f'Bellek bekleniyor: {_gb(needed)} gerekli, {_gb(free)} boş…')
        sleep(3.0)
        waited += 3.0


def volunteer() -> None:
    """Ask the kernel to kill this process first (never the desktop) when memory runs out."""
    try:
        Path('/proc/self/oom_score_adj').write_text('900')
    except OSError:
        pass


def killed_message(exitcode: int | None) -> str:
    if exitcode == -9:
        return ('Bellek dolduğu için işletim sistemi ses işlemeyi durdurdu. Açık programları kapat ya da daha küçük bir '
                'model seçip yeniden dene; hazırlanan ses korunuyor.')
    return f'Ses işleme süreci beklenmedik biçimde kapandı (kod {exitcode}).'
