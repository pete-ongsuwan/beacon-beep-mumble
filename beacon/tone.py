"""Generate the beep as raw PCM audio in the format Mumble expects.

Format: 48000 Hz, signed 16-bit little-endian, mono. pymumble encodes it with Opus.
"""

from __future__ import annotations

import math
import sys
from array import array

SAMPLE_RATE = 48000
BYTES_PER_SAMPLE = 2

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
    """
    tone = _sine(frequency, duration, volume, fade_ms, sample_rate)
    silence = array("h", bytes(int(round(gap * sample_rate)) * BYTES_PER_SAMPLE))
    tail = array("h", bytes(int(round(TAIL_SILENCE * sample_rate)) * BYTES_PER_SAMPLE))

    samples = array("h")
    for i in range(repeat):
        if i:
            samples.extend(silence)
        samples.extend(tone)
    samples.extend(tail)

    if sys.byteorder == "big":
        samples.byteswap()
    return samples.tobytes()


def _sine(frequency: float, duration: float, volume: float, fade_ms: float,
          sample_rate: int) -> array:
    n = int(round(duration * sample_rate))
    fade = int(round(fade_ms / 1000 * sample_rate))
    amplitude = volume * 32767
    step = 2 * math.pi * frequency / sample_rate

    out = array("h", bytes(n * BYTES_PER_SAMPLE))
    for i in range(n):
        env = 1.0
        if fade:
            # raised-cosine fade in and fade out
            if i < fade:
                env = 0.5 - 0.5 * math.cos(math.pi * i / fade)
            elif i >= n - fade:
                env = 0.5 - 0.5 * math.cos(math.pi * (n - 1 - i) / fade)
        out[i] = int(round(amplitude * env * math.sin(step * i)))
    return out


def pcm_duration(pcm: bytes, sample_rate: int = SAMPLE_RATE) -> float:
    """Length of mono 16-bit PCM in seconds."""
    return len(pcm) / BYTES_PER_SAMPLE / sample_rate
