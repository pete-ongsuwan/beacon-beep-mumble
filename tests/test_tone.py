import math
from array import array

from beacon.tone import SAMPLE_RATE, TAIL_SILENCE, make_beep, pcm_duration


def samples(pcm):
    a = array("h")
    a.frombytes(pcm)
    return a


def test_length_single_beep():
    pcm = make_beep(duration=0.3)
    assert len(pcm) % 2 == 0
    assert math.isclose(pcm_duration(pcm), 0.3 + TAIL_SILENCE, abs_tol=1 / SAMPLE_RATE)


def test_length_repeat_with_gap():
    pcm = make_beep(duration=0.2, repeat=3, gap=0.1)
    assert math.isclose(pcm_duration(pcm), 3 * 0.2 + 2 * 0.1 + TAIL_SILENCE,
                        abs_tol=3 / SAMPLE_RATE)


def test_volume_and_range():
    s = samples(make_beep(volume=0.5))
    peak = max(abs(x) for x in s)
    assert 0.49 * 32767 <= peak <= 0.5 * 32767 + 1
    s = samples(make_beep(volume=1.0))
    assert max(s) <= 32767 and min(s) >= -32768


def test_fade_starts_and_ends_quiet():
    s = samples(make_beep(duration=0.3, fade_ms=10, volume=1.0))
    beep_len = int(0.3 * SAMPLE_RATE)
    assert abs(s[0]) == 0
    assert max(abs(x) for x in s[:24]) < 0.05 * 32767   # first 0.5 ms
    assert abs(s[beep_len - 1]) < 0.01 * 32767
    assert all(x == 0 for x in s[beep_len:])             # tail silence


def test_frequency():
    # count zero crossings of a 1 kHz tone over 0.5 s: about 1000 crossings
    s = samples(make_beep(frequency=1000, duration=0.5, fade_ms=0))
    s = s[: int(0.5 * SAMPLE_RATE)]
    crossings = sum(1 for a, b in zip(s, s[1:]) if (a < 0) != (b < 0))
    assert 990 <= crossings <= 1010
