"""Generate the beep as raw PCM audio in the format Mumble expects.

Format: 48000 Hz, signed 16-bit little-endian, mono. pymumble encodes it with Opus.
The beep is generated once at start, so plain Python (no numpy) is fast enough.
"""

from __future__ import annotations

import math
import sys
from array import array

SAMPLE_RATE = 48000
BYTES_PER_SAMPLE = 2
MAX_AMPLITUDE = 32767  # largest positive 16-bit sample value

# Silence after the last beep, so the Opus decoder does not cut the end of the tone.
TAIL_SILENCE = 0.06


def make_beep(
    frequency: float = 1000.0,
    duration: float = 0.3,
    volume: float = 0.4,
    fade_ms: float = 10.0,
    repeat: int = 1,
    gap: float = 0.15,
    sample_rate: int = SAMPLE_RATE,
) -> bytes:
    """Return PCM bytes: `repeat` sine beeps with `gap` seconds of silence between them.

    Each beep fades in and out over `fade_ms` to avoid audible clicks.
    The parameter names match the [tone] config section.
    """
    tone = _sine(frequency, duration, volume, fade_ms, sample_rate)
    gap_silence = _silence(gap, sample_rate)

    samples = array("h")
    for i in range(repeat):
        if i:
            samples.extend(gap_silence)
        samples.extend(tone)
    samples.extend(_silence(TAIL_SILENCE, sample_rate))

    if sys.byteorder == "big":  # Mumble expects little-endian samples
        samples.byteswap()
    return samples.tobytes()


def pcm_duration(pcm: bytes, sample_rate: int = SAMPLE_RATE) -> float:
    """Length of mono 16-bit PCM in seconds."""
    return len(pcm) / BYTES_PER_SAMPLE / sample_rate


def _sine(frequency: float, duration: float, volume: float, fade_ms: float,
          sample_rate: int) -> array:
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
