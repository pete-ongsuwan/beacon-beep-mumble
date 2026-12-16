import pytest

from beacon.roger import SILENCE_DB, RogerMonitor, Transmission, pcm_level_db

from fake_mumble import pcm_at_level

PACKET = 0.02
SPEECH = -30.0     # dBFS, like the real-server trace
QUIET = -65.0      # silence/background after a click in the trace


def monitor(min_transmission=0.5):
    return RogerMonitor(hang_time=0.3, min_transmission=min_transmission, voice_level_db=-45)


def talk(m, name, start, end, level=SPEECH, packet=PACKET):
    """Feed packets from `start` to `end` (times in seconds, no sleeping)."""
    t = start
    while t <= end + 1e-9:
        m.on_audio(name, t, packet, level)
        t += packet


# ---------------------------------------------------------------- level

@pytest.mark.parametrize("level", [-20.0, -45.0, -70.0])
def test_pcm_level_db(level):
    assert pcm_level_db(pcm_at_level(level, 0.02)) == pytest.approx(level, abs=0.5)


@pytest.mark.parametrize("pcm", [b"", pcm_at_level(None, 0.02)])
def test_pcm_level_db_of_silence(pcm):
    assert pcm_level_db(pcm) == SILENCE_DB


# ---------------------------------------------------------------- timing

def test_nothing_received():
    m = monitor()
    assert m.poll(10.0) is None
    assert not m.is_busy(10.0)


def test_transmission_ends_after_hang_time():
    m = monitor()
    talk(m, "Alice", 1.0, 1.6)
    assert m.is_busy(1.7)
    assert m.poll(1.89) is None            # still within hang time
    result = m.poll(1.91)
    assert result.talkers == ("Alice",)
    assert result.length == pytest.approx(0.62)  # 1.0 - 0.02 (first packet) to 1.6
    assert result.sound == pytest.approx(0.62)
    assert not m.is_busy(1.91)
    assert m.poll(5.0) is None             # reported once


def test_short_transmission_gets_no_roger():
    m = monitor()
    talk(m, "Alice", 1.0, 1.2)
    assert m.poll(2.0) is None
    assert not m.is_busy(2.0)


def test_min_transmission_zero_reacts_to_one_packet_with_sound():
    m = monitor(min_transmission=0)
    m.on_audio("Alice", 1.0, PACKET, SPEECH)
    result = m.poll(1.31)
    assert isinstance(result, Transmission)
    assert result.sound == pytest.approx(PACKET)
    assert result.talkers == ("Alice",)


def test_min_transmission_zero_still_needs_some_sound():
    m = monitor(min_transmission=0)
    talk(m, "Alice", 1.0, 2.0, level=QUIET)
    assert m.poll(3.0) is None


def test_overlapping_talkers_make_one_transmission():
    m = monitor()
    talk(m, "Bob", 1.0, 1.5)
    talk(m, "Alice", 1.4, 2.0)
    result = m.poll(2.4)
    assert result.talkers == ("Alice", "Bob")
    assert m.poll(3.0) is None


def test_pause_shorter_than_hang_time_continues_the_transmission():
    m = monitor()
    talk(m, "Alice", 1.0, 1.3)
    assert m.poll(1.5) is None             # 0.2 s pause
    talk(m, "Alice", 1.5, 1.8)
    assert m.poll(2.2).length == pytest.approx(0.82)


def test_end_is_kept_when_new_audio_arrives_before_poll():
    # the main loop may poll late: a finished transmission must not be lost
    m = monitor()
    talk(m, "Alice", 1.0, 1.6)
    talk(m, "Bob", 3.0, 3.1)               # new, short transmission
    assert m.poll(3.1).talkers == ("Alice",)
    assert m.is_busy(3.1)
    assert m.poll(4.0) is None             # Bob's was too short


def test_reset_forgets_everything():
    m = monitor()
    talk(m, "Alice", 1.0, 1.6)
    m.poll(1.7)
    m.reset()
    assert not m.is_busy(1.7)
    assert m.poll(5.0) is None


# ---------------------------------------------------------------- sound vs. silence
# Shapes from the real-server trace (push-to-talk, Mumble client).

def test_click_with_silent_tail_gets_no_roger():
    # trace: 0.94 s of packets, a click of about 0.1 s, the rest -59 dBFS
    m = monitor()
    talk(m, "Pete", 1.0, 1.1, level=-19)
    talk(m, "Pete", 1.12, 1.94, level=-59)
    assert m.is_busy(2.0)                  # still busy: a beacon would be skipped
    assert m.poll(3.0) is None


def test_silent_press_gets_no_roger():
    # trace: 2.3 s of packets, almost all at -70 dBFS
    m = monitor()
    talk(m, "Pete", 1.0, 3.3, level=-70)
    assert m.poll(4.0) is None


def test_speech_after_silence_gets_roger_with_full_length():
    # trace: 1.2 s of near silence, then 2 s of speech at about -30 dBFS
    m = monitor()
    talk(m, "Pete", 1.0, 2.2, level=-65)
    talk(m, "Pete", 2.22, 4.2, level=SPEECH)
    result = m.poll(5.0)
    assert result.length == pytest.approx(3.22, abs=0.03)
    assert result.sound == pytest.approx(2.0, abs=0.03)


def test_silent_listener_is_not_named_as_talker():
    m = monitor()
    talk(m, "Alice", 1.0, 2.0)
    talk(m, "Bob", 1.0, 2.0, level=QUIET)  # Bob holds push-to-talk without speaking
    assert m.poll(3.0).talkers == ("Alice",)
