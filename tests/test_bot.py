import copy
import logging
import ssl
import socket
import time

import pytest

from beacon import bot as bot_module, compat
from beacon.bot import BeaconBot, bitrate_limit_warning
from beacon.exit_codes import EXIT_FAILURE, EXIT_OK
from beacon.targets import ChannelNotFound, resolve_channel
from beacon.config import parse_config
from beacon.tone import make_beep

from fake_mumble import FakeMumble, run_in_thread

RAW = {
    "server": {"host": "localhost"},
    "beacon": {"channels": ["Beacon"], "interval": 1, "start_delay": 0},
    "audio": {"bitrate": 32000},
}


def make_bot(raw=None, **fake_kwargs):
    cfg = parse_config(copy.deepcopy(raw or RAW))
    fake = FakeMumble(**fake_kwargs)
    bot = BeaconBot(cfg, mumble_factory=lambda _cfg: fake)
    return bot, fake


def wait_for(cond, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if cond():
            return True
        time.sleep(0.02)
    return False


def test_once_joins_channel_sets_bitrate_and_beeps():
    bot, fake = make_bot()
    assert bot.run(once=True) == 0
    assert fake.users.myself["channel_id"] == 7
    assert fake.sound_output.sent == [bot.beep]
    assert fake.sound_output.encoder.bitrate == 32000
    assert fake.sound_output.audio_per_packet == 0.02
    assert fake.codec_profile == "audio"
    assert fake.receive_sound is False
    assert fake.stopped


def test_channel_by_path():
    raw = copy.deepcopy(RAW)
    raw["beacon"]["channels"] = ["Ops/Beacon"]
    bot, fake = make_bot(raw)
    assert bot.run(once=True) == 0
    assert fake.users.myself["channel_id"] == 7


def test_bitrate_limited_by_server(caplog):
    bot, fake = make_bot(server_max_bandwidth=40000)
    assert bot.run(once=True) == 0
    assert fake.sound_output.encoder.bitrate == 40000 - compat.opus_overhead_bps(20)
    assert "limited by the server" in caplog.text


def test_bitrate_warning_text():
    # real case: server bandwidth 56000, 20 ms packets -> 19600 overhead
    msg = bitrate_limit_warning(40000, 56000, 20)
    assert "limited by the server to 36400 bit/s" in msg
    assert "bitrate = 36400 or lower" in msg
    assert "frames_per_packet_ms = 40 (allows up to 46200 bit/s)" in msg
    assert "at least 59600" in msg


def test_bitrate_warning_no_packet_fix_when_it_does_not_help():
    msg = bitrate_limit_warning(60000, 56000, 20)
    assert "frames_per_packet_ms" not in msg
    assert "at least 79600" in msg


@pytest.mark.parametrize("bitrate, server_max, packet_ms", [
    (32000, 56000, 20),     # fits
    (36400, 56000, 20),     # exactly at the limit
    (40000, None, 20),      # server sent no limit
    (40000, 0, 20),
])
def test_no_bitrate_warning(bitrate, server_max, packet_ms):
    assert bitrate_limit_warning(bitrate, server_max, packet_ms) is None


def test_unknown_channel_fails_once():
    raw = copy.deepcopy(RAW)
    raw["beacon"]["channels"] = ["Nope"]
    bot, fake = make_bot(raw)
    assert bot.run(once=True) == 1
    assert fake.sound_output.sent == []


def test_move_not_allowed_skips_beep():
    bot, fake = make_bot()
    fake.allow_move = False
    bot.target.move_timeout = 0.3
    assert bot.run(once=True) == 1
    assert fake.sound_output.sent == []


def test_periodic_beeps_move_back_and_reconnect():
    bot, fake = make_bot()
    t, result = run_in_thread(bot)
    try:
        assert wait_for(lambda: len(fake.sound_output.sent) >= 1)

        # someone moves the bot away: it must come back before the next beep
        fake.users.myself["channel_id"] = 0
        assert wait_for(lambda: len(fake.sound_output.sent) >= 2)
        assert fake.users.myself["channel_id"] == 7

        # reconnect: pymumble makes a new sound_output; settings must be applied again
        fake.reconnect()
        assert wait_for(lambda: len(fake.sound_output.sent) >= 1)
        new_out = fake.sound_outputs[-1]
        assert new_out.calls == ["set_audio_per_packet"]
        assert new_out.encoder.bitrate == 32000
        assert fake.users.myself["channel_id"] == 7
    finally:
        bot.stop()
        t.join(5)
    assert result["rc"] == 0


def test_interval_is_respected():
    bot, fake = make_bot()
    t, _ = run_in_thread(bot)
    try:
        assert wait_for(lambda: len(fake.sound_output.sent) >= 1)
        time.sleep(1.5)
        assert len(fake.sound_output.sent) == 2  # beeps at 0 s and 1 s, not more
    finally:
        bot.stop()
        t.join(5)


def test_exit_when_connection_thread_dies():
    bot, fake = make_bot()
    t, result = run_in_thread(bot)
    assert wait_for(lambda: len(fake.sound_output.sent) >= 1)
    fake.alive = False
    t.join(5)
    assert result["rc"] == 1


def test_beep_matches_tone_config():
    bot, _ = make_bot()
    # RAW uses the [tone] defaults; only duration differs from make_beep()'s own
    assert bot.beep == make_beep(duration=0.22)


# ---------------------------------------------------------------- compat

def test_ssl_shim_wraps_socket():
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        wrapped = compat._ssl_shim.wrap_socket(sock, certfile=None, keyfile=None,
                                               ssl_version=compat._ssl_shim.PROTOCOL_TLS)
        assert isinstance(wrapped, ssl.SSLSocket)
        assert wrapped.context.verify_mode == ssl.CERT_NONE
        assert wrapped.context.check_hostname is False
        wrapped.close()
    finally:
        sock.close()


def test_constants_match_pymumble():
    try:
        from pymumble_py3 import constants as c
    except Exception:  # not installed, or libopus missing
        pytest.skip("pymumble (with libopus) not available")
    assert compat.CONN_STATE_NOT_CONNECTED == c.PYMUMBLE_CONN_STATE_NOT_CONNECTED
    assert compat.CONN_STATE_CONNECTED == c.PYMUMBLE_CONN_STATE_CONNECTED
    assert compat.CLBK_CONNECTED == c.PYMUMBLE_CLBK_CONNECTED
    assert compat.CLBK_DISCONNECTED == c.PYMUMBLE_CLBK_DISCONNECTED
    assert compat.CLBK_SOUND_RECEIVED == c.PYMUMBLE_CLBK_SOUNDRECEIVED


@pytest.mark.parametrize("packet_ms, overhead", [(10, 39200), (20, 19600), (40, 9800), (60, 6533)])
def test_overhead_matches_pymumble_formula(packet_ms, overhead):
    # pymumble: int(49 bytes * 8 / packet length in seconds)
    assert compat.opus_overhead_bps(packet_ms) == overhead


def test_max_opus_bitrate_never_negative():
    assert compat.max_opus_bitrate(56000, 20) == 36400
    assert compat.max_opus_bitrate(10000, 20) == 0


# ---------------------------------------------------------------- fixed flaws

def warnings_matching(caplog, text):
    return [r.getMessage() for r in caplog.records if text in r.getMessage()]


def test_not_connected_warning_counts_from_disconnection(caplog, monkeypatch):
    # F1: the timer must start when the connection is lost, not at the last connection
    monkeypatch.setattr(bot_module, "NOT_CONNECTED_WARN_EVERY", 0.3)
    bot, fake = make_bot()
    t, _ = run_in_thread(bot)
    try:
        assert wait_for(lambda: len(fake.sound_output.sent) >= 1)
        time.sleep(2.0)                      # connected for a while
        fake.lose_connection()
        assert wait_for(lambda: warnings_matching(caplog, "still not connected"))
        seconds = float(warnings_matching(caplog, "still not connected")[0]
                        .rsplit("after ", 1)[1].split(" s")[0])
        # The log rounds to whole seconds. Counted from the disconnection it is
        # about 0.5 s ("0" or "1"); the old bug counted from the connection (>= 2 s).
        assert seconds <= 1
    finally:
        bot.stop()
        t.join(5)


def test_once_gives_up_when_server_never_answers(monkeypatch, caplog):
    # F2: --once must not wait forever
    monkeypatch.setattr(bot_module, "CONNECT_TIMEOUT", 0.5)
    bot, fake = make_bot(connect_on_start=False)
    start = time.monotonic()
    assert bot.run(once=True) == EXIT_FAILURE
    assert time.monotonic() - start < 3
    assert warnings_matching(caplog, "could not connect")


def test_missing_channel_logs_beep_skipped_only_for_a_beep(caplog):
    # F4: joining fails right after connecting -> no "beep skipped" for that
    raw = copy.deepcopy(RAW)
    raw["beacon"]["channels"] = ["Nope"]
    bot, _ = make_bot(raw)
    assert bot.run(once=True) == EXIT_FAILURE
    assert len(warnings_matching(caplog, "not found on the server")) == 2  # connect + beep
    assert len(warnings_matching(caplog, "beep skipped")) == 1             # the beep only


def test_resolve_root_without_root_channel():
    # F5: a missing root channel is reported, not a crash
    fake = FakeMumble()
    del fake.channels[0]
    with pytest.raises(ChannelNotFound):
        resolve_channel(fake, "/")


@pytest.mark.parametrize("spec", ["", "/"])
def test_root_channel_target(spec):
    raw = copy.deepcopy(RAW)
    raw["beacon"]["channels"] = [spec]
    bot, fake = make_bot(raw)
    fake.users.myself["channel_id"] = 7   # start somewhere else
    assert bot.run(once=True) == EXIT_OK
    assert fake.users.myself["channel_id"] == 0
    assert fake.sound_output.sent == [bot.beep]


def test_normal_exit_logs_no_disconnect_warning(caplog):
    # found in the real-server test: closing our own connection is not a server disconnect
    bot, fake = make_bot()
    assert bot.run(once=True) == EXIT_OK
    assert fake.stopped
    assert not warnings_matching(caplog, "disconnected from the server")


def test_server_disconnect_is_still_logged(caplog):
    bot, fake = make_bot()
    t, _ = run_in_thread(bot)
    try:
        assert wait_for(lambda: len(fake.sound_output.sent) >= 1)
        fake.lose_connection()
        assert wait_for(lambda: warnings_matching(caplog, "disconnected from the server"))
    finally:
        bot.stop()
        t.join(5)


def test_no_beep_skipped_warning_when_stopping_during_join(caplog):
    bot, fake = make_bot()
    fake.allow_move = False
    bot.target.move_timeout = 5
    t, result = run_in_thread(bot, once=True)
    time.sleep(0.3)        # bot is now waiting for the move
    bot.stop()
    t.join(5)
    assert not t.is_alive()
    assert not warnings_matching(caplog, "beep skipped")
    assert not warnings_matching(caplog, "could not join")


# ---------------------------------------------------------------- roger beep

ALICE, BOB = 10, 11


def roger_raw(beacon=None, **roger):
    """Roger-only config (interval 0) unless `beacon` values are given."""
    raw = copy.deepcopy(RAW)
    raw["beacon"].update(beacon or {"interval": 0})
    raw["roger"] = {"enabled": True, "hang_time": 0.2, "min_transmission": 0.3, **roger}
    return raw


def start_roger_bot(raw, **fake_kwargs):
    bot, fake = make_bot(raw, **fake_kwargs)
    fake.add_user(ALICE, "Alice", 7)       # in the bot's channel ("Beacon")
    fake.add_user(BOB, "Bob", 5)           # in another channel ("Ops")
    t, result = run_in_thread(bot)
    assert wait_for(lambda: fake.users.myself["channel_id"] == 7)
    return bot, fake, t, result


def stop_bot(bot, t):
    bot.stop()
    t.join(5)
    assert not t.is_alive()


def test_roger_disabled_does_not_listen():
    bot, fake = make_bot()
    assert bot.run(once=True) == EXIT_OK
    assert fake.receive_sound is False
    assert compat.CLBK_SOUND_RECEIVED not in fake.callbacks


def test_once_does_not_listen_even_with_roger():
    bot, fake = make_bot(roger_raw())
    assert bot.run(once=True) == EXIT_OK      # interval 0: --once still sends one beacon
    assert fake.receive_sound is False
    assert fake.sound_output.sent == [bot.beep]


def test_roger_beep_after_transmission():
    bot, fake, t, result = start_roger_bot(roger_raw())
    try:
        assert fake.receive_sound is True
        assert fake.sound_callback_set_first is True
        fake.talk(ALICE, 0.5)
        assert wait_for(lambda: fake.sound_output.sent == [bot.roger_beep], timeout=2)
        time.sleep(0.5)
        assert fake.sound_output.sent == [bot.roger_beep]   # once, and no beacon
    finally:
        stop_bot(bot, t)
    assert result["rc"] == EXIT_OK


@pytest.mark.parametrize("session, seconds, target, roger, why", [
    (ALICE, 0.1, 0, {}, "too short"),
    (ALICE, 0.5, 2, {}, "whisper"),
    (ALICE, 0.5, 0, {"ignore_users": ["ALICE"]}, "ignored, case-insensitive"),
    (BOB, 0.5, 0, {"link_channel": False}, "other channel"),
])
def test_no_roger_beep(session, seconds, target, roger, why):
    bot, fake, t, _ = start_roger_bot(roger_raw(**roger))
    try:
        fake.talk(session, seconds, target=target)
        time.sleep(0.6)
        assert fake.sound_output.sent == [], why
    finally:
        stop_bot(bot, t)


def test_no_roger_beep_for_silent_press():
    # real-server trace: after a click the client keeps sending silent packets
    bot, fake, t, _ = start_roger_bot(roger_raw())
    try:
        fake.talk(ALICE, 0.6, level_db=-65)
        time.sleep(0.6)
        assert fake.sound_output.sent == []
    finally:
        stop_bot(bot, t)


def test_linked_channel_user_gets_roger_beep():
    # with link_channel = true (default), speech from a linked channel counts
    bot, fake, t, _ = start_roger_bot(roger_raw())
    try:
        fake.talk(BOB, 0.5)
        assert wait_for(lambda: fake.sound_output.sent == [bot.roger_beep], timeout=2)
    finally:
        stop_bot(bot, t)


def test_no_roger_beep_when_bot_is_not_in_its_channel():
    bot, fake, t, _ = start_roger_bot(roger_raw())
    try:
        fake.users.myself["channel_id"] = 0   # moved away; roger-only mode does not move back
        fake.talk(ALICE, 0.5)
        time.sleep(0.6)
        assert fake.sound_output.sent == []
    finally:
        stop_bot(bot, t)


def test_busy_channel_skips_beacon(caplog):
    caplog.set_level(logging.INFO)          # the skip is logged at INFO
    raw = roger_raw(beacon={"interval": 2, "start_delay": 0.3})
    bot, fake, t, _ = start_roger_bot(raw)
    try:
        fake.talk(ALICE, 1.0)                 # busy when the first beacon is due
        assert wait_for(lambda: bot.beep in fake.sound_output.sent, timeout=4)
        assert fake.sound_output.sent == [bot.roger_beep, bot.beep]
        assert warnings_matching(caplog, "channel is busy; beacon skipped")
    finally:
        stop_bot(bot, t)


def test_busy_channel_plays_beacon_when_skip_is_off(caplog):
    caplog.set_level(logging.INFO)
    raw = roger_raw(beacon={"interval": 5, "start_delay": 0.3}, skip_beacon=False)
    bot, fake, t, _ = start_roger_bot(raw)
    try:
        fake.talk(ALICE, 1.0)
        assert wait_for(lambda: len(fake.sound_output.sent) == 2, timeout=2)
        assert fake.sound_output.sent == [bot.beep, bot.roger_beep]
        assert not warnings_matching(caplog, "beacon skipped")
    finally:
        stop_bot(bot, t)


def test_reconnect_forgets_running_transmission():
    bot, fake, t, _ = start_roger_bot(roger_raw())
    try:
        fake.talk(ALICE, 0.5)
        fake.reconnect()                      # within the hang time
        assert wait_for(lambda: fake.users.myself["channel_id"] == 7)
        time.sleep(0.6)
        assert all(out.sent == [] for out in fake.sound_outputs)
    finally:
        stop_bot(bot, t)


def test_beacon_waits_for_playing_roger_beep(caplog, monkeypatch):
    monkeypatch.setattr(bot_module, "BEACON_WAIT_FOR_ROGER", 0.6)
    raw = roger_raw(beacon={"interval": 5, "start_delay": 0})
    bot, fake = make_bot(raw)
    fake.sound_output.buffer = 1.0            # output busy (as if a roger beep is playing)
    t, _ = run_in_thread(bot)
    try:
        time.sleep(0.3)
        assert not warnings_matching(caplog, "still being sent")   # still waiting
        assert wait_for(lambda: warnings_matching(caplog, "still being sent"), timeout=2)
    finally:
        stop_bot(bot, t)


def test_error_in_sound_callback_is_logged_once(caplog):
    bot, fake = make_bot(roger_raw())
    bot.mumble = fake
    bot._on_sound_received({"name": "Alice"}, object())   # chunk without .target
    bot._on_sound_received({"name": "Alice"}, object())
    assert len(warnings_matching(caplog, "error while handling received audio")) == 1


def test_roger_only_mode_moves_back(monkeypatch):
    monkeypatch.setattr(bot_module, "CHANNEL_CHECK_EVERY", 0.3)
    bot, fake, t, _ = start_roger_bot(roger_raw())
    try:
        fake.users.myself["channel_id"] = 0   # someone moves the bot away
        assert wait_for(lambda: fake.users.myself["channel_id"] == 7, timeout=2)
        assert fake.sound_output.sent == []   # no beacon in roger-only mode
    finally:
        stop_bot(bot, t)


def test_describe_tone():
    from beacon.bot import describe_tone
    from beacon.config import RogerToneConfig, ToneConfig
    assert describe_tone(RogerToneConfig()) == "800/1200 Hz, 80/100 ms"
    assert describe_tone(ToneConfig(repeat=2)) == "1000/1000 Hz, 220/220 ms"
