import copy
import ssl
import socket
import time

import pytest

from beacon import compat
from beacon.bot import BeaconBot, bitrate_limit_warning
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
    assert fake.sound_output.encoder.bitrate == 40000 - compat.opus_overhead_bps(0.02)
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
    assert bot.beep == make_beep()  # RAW uses default tone values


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
    assert compat.CONN_STATE_AUTHENTICATING == c.PYMUMBLE_CONN_STATE_AUTHENTICATING
    assert compat.CONN_STATE_CONNECTED == c.PYMUMBLE_CONN_STATE_CONNECTED
    assert compat.CONN_STATE_FAILED == c.PYMUMBLE_CONN_STATE_FAILED
    assert compat.CLBK_CONNECTED == c.PYMUMBLE_CLBK_CONNECTED
    assert compat.CLBK_DISCONNECTED == c.PYMUMBLE_CLBK_DISCONNECTED
