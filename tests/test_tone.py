import hashlib
import math
from array import array

import pytest

from beacon.tone import SAMPLE_RATE, TAIL_SILENCE, make_beep, pcm_duration, per_beep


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


# ---------------------------------------------------------------- one value per beep

@pytest.mark.parametrize("values, repeat, expected", [
    (1000, 3, [1000, 1000, 1000]),          # a single value: every beep
    ([1000], 2, [1000, 1000]),
    ([800, 1200], 2, [800, 1200]),
    ([800, 1200], 1, [800]),                # extra values are ignored
    ([800, 1200, 1600], 2, [800, 1200]),
])
def test_per_beep(values, repeat, expected):
    assert per_beep(values, repeat) == expected


@pytest.mark.parametrize("values", [[], [800, 1200]])
def test_per_beep_errors(values):
    with pytest.raises(ValueError):
        per_beep(values, 3)


def test_two_tone_beep_is_beep_gap_beep():
    pcm = make_beep(frequency=[800, 1200], duration=[0.08, 0.1], volume=0.5,
                    fade_ms=5, repeat=2, gap=0.04)
    first = make_beep(frequency=800, duration=0.08, volume=0.5, fade_ms=5, repeat=1)
    second = make_beep(frequency=1200, duration=0.1, volume=0.5, fade_ms=5, repeat=1)
    tail = round(TAIL_SILENCE * SAMPLE_RATE) * 2
    gap = bytes(round(0.04 * SAMPLE_RATE) * 2)
    assert pcm == first[:-tail] + gap + second


def test_repeat_one_uses_first_values():
    assert (make_beep(frequency=[800, 1200], duration=[0.08, 0.1], repeat=1)
            == make_beep(frequency=800, duration=0.08, repeat=1))


# sha256 of make_beep() output recorded BEFORE frequency/duration lists were added:
# single values must still give exactly the same sound.
@pytest.mark.parametrize("kwargs, digest", [
    ({}, "00fff6d45a523601ebef8b93dc9d3ca0ac63077c6c3daed0dd87532c1245ddb3"),
    (dict(frequency=1000, duration=0.22, volume=0.4, fade_ms=10, repeat=1, gap=0.15),
     "9443465f24e40bbcb293c94f018756dca49feaec23fee9ef4d02efe2ef593e75"),
    (dict(frequency=1200, duration=0.12, volume=0.6, fade_ms=5, repeat=2, gap=0.08),
     "f14f0079386703c6a4f006841f1a5191a60d8a10bec19f1a623250960b2b41ee"),
    (dict(frequency=[1200], duration=[0.12], volume=0.6, fade_ms=5, repeat=2, gap=0.08),
     "f14f0079386703c6a4f006841f1a5191a60d8a10bec19f1a623250960b2b41ee"),
    (dict(frequency=440.5, duration=0.05, volume=1.0, fade_ms=0, repeat=3, gap=0),
     "ed8c665a5c5ea6a1617863dc55fd5634e18ca83155ba0bbf1a35c250069d352d"),
])
def test_single_values_sound_unchanged(kwargs, digest):
    assert hashlib.sha256(make_beep(**kwargs)).hexdigest() == digest
