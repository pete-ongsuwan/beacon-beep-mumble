"""Generate the beep as raw PCM audio in the format Mumble expects.

Format: 48000 Hz, signed 16-bit little-endian, mono. pymumble encodes it with Opus.
The beep is generated once at start, so plain Python (no numpy) is fast enough.
"""

from __future__ import annotations

import math
import sys
from array import array
from typing import Sequence

SAMPLE_RATE = 48000
BYTES_PER_SAMPLE = 2
MAX_AMPLITUDE = 32767  # largest positive 16-bit sample value

# Silence after the last beep, so the Opus decoder does not cut the end of the tone.
TAIL_SILENCE = 0.06


def per_beep(values: float | Sequence[float], repeat: int) -> list[float]:
    """One value for each of the `repeat` beeps.

    - a single value (or a list with one value) is used for every beep,
    - a longer list gives one value per beep; values after the first `repeat` are ignored,
    - a list with 2 or more values but fewer than `repeat` is an error
      (config.py reports it as a config error before this is called).
    """
    if isinstance(values, (int, float)):
        values = [values]
    values = list(values)
    if not values:
        raise ValueError("at least one value is needed")
    if len(values) == 1:
        return values * repeat
    if len(values) < repeat:
        raise ValueError(f"{len(values)} values, but repeat = {repeat} needs at least {repeat}")
    return values[:repeat]


def make_beep(
    frequency: float | Sequence[float] = 1000.0,
    duration: float | Sequence[float] = 0.3,
    volume: float = 0.4,
    fade_ms: float = 10.0,
    repeat: int = 1,
    gap: float = 0.15,
    sample_rate: int = SAMPLE_RATE,
) -> bytes:
    """Return PCM bytes: `repeat` sine beeps with `gap` seconds of silence between them.

    `frequency` and `duration` are a single value (used for every beep) or a list
    with one value per beep (see per_beep()). Each beep fades in and out over
    `fade_ms` to avoid audible clicks. The parameter names match the [tone] config
    section.
    """
    frequencies = per_beep(frequency, repeat)
    durations = per_beep(duration, repeat)
    gap_silence = _silence(gap, sample_rate)
    tones: dict[tuple[float, float], array] = {}  # beeps with the same values are made once

    samples = array("h")
    for i, key in enumerate(zip(frequencies, durations)):
        if i:
            samples.extend(gap_silence)
        if key not in tones:
            tones[key] = _sine(key[0], key[1], volume, fade_ms, sample_rate)
        samples.extend(tones[key])
    samples.extend(_silence(TAIL_SILENCE, sample_rate))

    if sys.byteorder == "big":  # Mumble expects little-endian samples
        samples.byteswap()
    return samples.tobytes()


def pcm_duration(pcm: bytes, sample_rate: int = SAMPLE_RATE) -> float:
    """Length of mono 16-bit PCM in seconds."""
    return len(pcm) / BYTES_PER_SAMPLE / sample_rate


def _sine(frequency: float, duration: float, volume: float, fade_ms: float,
          sample_rate: int) -> array:
    """One sine beep with fade in/out, as 16-bit samples."""
    n = round(duration * sample_rate)
    fade = round(fade_ms / 1000 * sample_rate)
    amplitude = volume * MAX_AMPLITUDE
    step = 2 * math.pi * frequency / sample_rate  # phase change per sample

    out = array("h", bytes(n * BYTES_PER_SAMPLE))
    for i in range(n):
        out[i] = round(amplitude * _envelope(i, n, fade) * math.sin(step * i))
    return out


def _envelope(i: int, n: int, fade: int) -> float:
    """Volume factor 0..1 for sample `i` of `n`: raised-cosine fade over `fade` samples."""
    if i < fade:  # fade in
        return 0.5 - 0.5 * math.cos(math.pi * i / fade)
    if fade and i >= n - fade:  # fade out
        return 0.5 - 0.5 * math.cos(math.pi * (n - 1 - i) / fade)
    return 1.0


def _silence(seconds: float, sample_rate: int) -> array:
    return array("h", bytes(round(seconds * sample_rate) * BYTES_PER_SAMPLE))
