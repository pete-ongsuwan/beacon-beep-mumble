import copy
from pathlib import Path

import pytest

from beacon.config import ConfigError, load_config, parse_config

ROOT = Path(__file__).resolve().parent.parent

MINIMAL = {
    "server": {"host": "mumble.example.com"},
    "beacon": {"channels": ["Beacon"]},
}


def with_values(section, **values):
    raw = copy.deepcopy(MINIMAL)
    raw.setdefault(section, {}).update(values)
    return raw


def test_example_config_is_valid():
    # only check that it loads; its values may be edited freely
    cfg = load_config(ROOT / "config.example.toml")
    assert len(cfg.beacon.channels) == 1


def test_defaults():
    cfg = parse_config(copy.deepcopy(MINIMAL))
    assert cfg.server.username == "BeaconBot"
    assert cfg.beacon.interval == 60.0
    assert cfg.beacon.start_delay == 5.0
    assert cfg.beacon.clock_mode is False
    assert cfg.beacon.time_zone == "UTC"
    assert cfg.tone.frequency == [1000.0]
    assert cfg.tone.duration == [0.22]
    assert cfg.audio.frames_per_packet_ms == 20
    assert cfg.logging.level == "INFO"
    assert cfg.roger.enabled is False
    assert cfg.chat.command_enabled is False
    assert cfg.roger.skip_beacon is True
    assert cfg.roger.link_channel is True
    assert cfg.roger.voice_level_db == -40.0
    assert cfg.chat.announcement == ""
    assert cfg.chat.announce_when_login is False
    assert cfg.history.enabled is False
    assert cfg.history.keep_days == 90
    assert cfg.history.file == str(Path.cwd() / "history.sqlite")
    tone = cfg.roger_tone                       # two-tone default
    assert (tone.frequency, tone.duration) == ([800.0, 1200.0], [0.08, 0.1])
    assert (tone.volume, tone.fade_ms, tone.repeat, tone.gap) == (0.5, 5.0, 2, 0.04)
    assert cfg.beacon_enabled()


@pytest.mark.parametrize("section", ["tone", "roger_tone"])
@pytest.mark.parametrize("value, expected", [
    (1000, [1000.0]),            # a number becomes a list
    (1000.5, [1000.5]),
    ([800], [800.0]),
    ([800, 1200], [800.0, 1200.0]),
])
def test_frequency_number_or_list(section, value, expected):
    cfg = parse_config(with_values(section, frequency=value, repeat=1))
    assert getattr(cfg, section).frequency == expected


def test_per_beep_values():
    cfg = parse_config(with_values("tone", frequency=[800, 1200], duration=[0.08, 0.1],
                                   repeat=2, gap=0.04))
    assert cfg.tone.frequencies() == [800.0, 1200.0]
    assert cfg.tone.durations() == [0.08, 0.1]
    assert cfg.tone.total_length() == pytest.approx(0.08 + 0.04 + 0.1)


def test_one_value_is_used_for_every_beep():
    cfg = parse_config(with_values("tone", frequency=1200, duration=[0.1], repeat=3))
    assert cfg.tone.frequencies() == [1200.0] * 3
    assert cfg.tone.total_length() == pytest.approx(3 * 0.1 + 2 * 0.15)


def test_extra_values_are_ignored():
    cfg = parse_config(with_values("tone", frequency=[800, 1200], duration=[0.08, 0.1],
                                   repeat=1))
    assert cfg.tone.frequencies() == [800.0]
    assert cfg.tone.total_length() == pytest.approx(0.08)


def test_only_server_section_is_required():
    cfg = parse_config({"server": {"host": "mumble.example.com"}})
    assert cfg.beacon.channels == ["/"]          # root channel
    assert cfg.beacon.start_delay == 5.0
    assert cfg.beacon_enabled() and not cfg.roger.enabled


def test_beacon_section_without_channels_uses_root():
    cfg = parse_config({"server": {"host": "h"}, "beacon": {"interval": 30}})
    assert cfg.beacon.channels == ["/"]


def test_roger_only_mode():
    raw = with_values("beacon", interval=0)
    raw["roger"] = {"enabled": True}
    raw["tone"] = {"duration": 5.0}            # no "shorter than interval" check
    cfg = parse_config(raw)
    assert not cfg.beacon_enabled()


@pytest.mark.parametrize("value, expected", [
    (False, False),
    ([0], [0]),
    ([50, 0, 10, 0], [0, 10, 50]),          # sorted, duplicates removed
    ([75, 60, 15, 0], [0, 15]),             # minutes modulo 60 first
    ([-5], [55]),
])
def test_clock_mode_values(value, expected):
    cfg = parse_config(with_values("beacon", clock_mode=value, time_zone="Asia/Bangkok"))
    assert cfg.beacon.clock_mode == expected
    assert cfg.beacon.time_zone == "Asia/Bangkok"


def test_clock_mode_replaces_interval():
    # the beacon is on with interval 0, and the beep may be longer than `interval`
    assert parse_config(with_values("beacon", clock_mode=[0], interval=0)).beacon_enabled()
    raw = with_values("beacon", clock_mode=[0, 30], interval=2)
    raw["tone"] = {"duration": 5.0}
    parse_config(raw)


def test_int_is_accepted_for_float_and_converted():
    cfg = parse_config(with_values("beacon", interval=30))
    assert isinstance(cfg.beacon.interval, float)


def test_chat_announcement_is_stripped_and_kept_as_html():
    cfg = parse_config(with_values("chat", announcement="  <b>Net</b> &amp; more\n"))
    assert cfg.chat.announcement == "<b>Net</b> &amp; more"


@pytest.mark.parametrize("value, expected, warned", [
    (True, True, False), (False, False, False),
    ("yes", False, True), (1, False, True), ([], False, True),
])
def test_announce_when_login_falls_back_to_false(caplog, value, expected, warned):
    cfg = parse_config(with_values("chat", announce_when_login=value))
    assert cfg.chat.announce_when_login is expected
    assert ("announce_when_login must be true or false" in caplog.text) is warned


def test_history_file_is_relative_to_the_config_folder(tmp_path):
    (tmp_path / "bot.toml").write_text('[server]\nhost = "x"\n[history]\nenabled = true\n')
    assert load_config(tmp_path / "bot.toml").history.file == str(tmp_path / "history.sqlite")
    elsewhere = tmp_path / "data" / "h.sqlite"
    cfg = parse_config(with_values("history", file=str(elsewhere)), base_dir="/other")
    assert cfg.history.file == str(elsewhere)               # absolute paths stay
    cfg = parse_config(with_values("history", file=" data/h.sqlite "), base_dir=tmp_path)
    assert cfg.history.file == str(elsewhere)


def test_log_level_is_case_insensitive():
    assert parse_config(with_values("logging", level="debug")).logging.level == "DEBUG"


@pytest.mark.parametrize("raw, message", [
    ({"beacon": {"channels": ["A"]}}, "missing section [server]"),
    ({**MINIMAL, "extra": {}}, "unknown section"),
    (with_values("server", hostname="x"), "unknown key"),
    ({"server": {}, "beacon": {"channels": ["A"]}}, "missing key(s): host"),
    (with_values("server", port="64738"), "port must be of type int"),
    (with_values("server", port=70000), "port must be 1-65535"),
    (with_values("server", host=" "), "host must not be empty"),
    (with_values("server", keyfile="k.pem"), "keyfile is set but certfile is empty"),
    (with_values("server", certfile="/no/such/file.pem"), "certfile not found"),
    (with_values("beacon", channels=[]), "at least one channel"),
    (with_values("beacon", channels=["A", "B"]), "only 1 channel"),
    (with_values("beacon", channels="Beacon"), "channels must be of type list[str]"),
    (with_values("beacon", interval=0.5), "interval must be 0 (no periodic beacon) or >= 1"),
    (with_values("beacon", interval=0), "[roger] enabled must be true"),
    (with_values("beacon", clock_mode=True), "clock_mode must be false or a list of whole"),
    (with_values("beacon", clock_mode=0), "clock_mode must be false or a list of whole"),
    (with_values("beacon", clock_mode=["0"]), "clock_mode must be false or a list of whole"),
    (with_values("beacon", clock_mode=[0.5]), "clock_mode must be false or a list of whole"),
    (with_values("beacon", clock_mode=[True]), "clock_mode must be false or a list of whole"),
    (with_values("beacon", clock_mode=[]), "clock_mode must have at least one minute"),
    (with_values("beacon", time_zone="Asia/Bangkog"), "unknown time zone 'Asia/Bangkog'"),
    (with_values("beacon", time_zone=7), "time_zone must be of type str"),
    ({**with_values("tone", duration=10.0, repeat=7),
      "beacon": {"clock_mode": [0, 1]}}, "clock_mode minutes (60 s)"),
    (with_values("chat", command_enabled="yes"), "command_enabled must be of type bool"),
    (with_values("chat", enabled=True), "[chat] unknown key"),
    (with_values("roger", enabled="yes"), "enabled must be of type bool"),
    (with_values("roger", hangtime=1), "[roger] unknown key"),
    (with_values("roger", hang_time=0.05), "hang_time must be 0.1-5"),
    (with_values("roger", min_transmission=-1), "min_transmission must be 0-60"),
    (with_values("roger", voice_level_db=3), "voice_level_db must be -90 to 0"),
    (with_values("roger", ignore_users=[" "]), "ignore_users must not contain empty names"),
    (with_values("roger_tone", volume=2), "[roger_tone] volume"),
    (with_values("roger_tone", duration=1.5, repeat=2), "must not be longer than 2 s"),
    (with_values("beacon", interval=True), "interval must be of type float"),
    (with_values("tone", volume=1.5), "volume"),
    (with_values("tone", fade_ms=200, duration=0.3), "fade_ms"),
    (with_values("tone", fade_ms=50, duration=[0.3, 0.08], repeat=2),
     "fade_ms must be 0 to half of the shortest duration"),
    (with_values("tone", frequency=[], repeat=1), "frequency must have at least one value"),
    (with_values("tone", frequency=[800, 1200], repeat=3),
     "frequency has 2 values, but repeat = 3 needs at least 3"),
    (with_values("roger_tone", frequency=1000, duration=[0.1, 0.1], repeat=3),
     "[roger_tone] duration has 2 values"),
    (with_values("tone", frequency=[800, 30000], repeat=1), "frequency must be 20-20000"),
    (with_values("tone", duration=[0.1, 20], repeat=2), "duration must be 0.01-10"),
    (with_values("tone", frequency="1000"), "frequency must be a number or a list of numbers"),
    (with_values("tone", frequency=[800, True]), "frequency must be a number or a list"),
    (with_values("tone", frequency=True), "frequency must be a number or a list"),
    ({**with_values("tone", duration=[2.0, 3.0], repeat=2, gap=0.5),
      "beacon": {"channels": ["A"], "interval": 5}}, "shorter than"),
    ({**with_values("tone", duration=2.0, repeat=3, gap=0.5),
      "beacon": {"channels": ["A"], "interval": 5}}, "shorter than"),
    (with_values("audio", bitrate=1000), "bitrate must be"),
    (with_values("audio", frames_per_packet_ms=30), "frames_per_packet_ms"),
    (with_values("audio", codec_profile="music"), "codec_profile"),
    (with_values("logging", level="LOUD"), "level must be"),
    (with_values("chat", announcement=1), "announcement must be of type str"),
    (with_values("history", enabled="yes"), "[history] enabled must be of type bool"),
    (with_values("history", file=" "), "[history] file must not be empty"),
    (with_values("history", keep_days=-1), "keep_days must be 0-36500"),
    (with_values("history", keep_days=1.5), "keep_days must be of type int"),
    (with_values("history", path="x"), "[history] unknown key"),
    (with_values("chat", announce="x"), "[chat] unknown key"),
])
def test_invalid(raw, message):
    with pytest.raises(ConfigError) as e:
        parse_config(raw)
    assert message in str(e.value)


def test_missing_file(tmp_path):
    with pytest.raises(ConfigError, match="not found"):
        load_config(tmp_path / "nope.toml")


def test_bad_toml(tmp_path):
    p = tmp_path / "bad.toml"
    p.write_text("[server\nhost=", encoding="utf-8")
    with pytest.raises(ConfigError, match="cannot parse"):
        load_config(p)


def test_unreadable_config_is_a_config_error(tmp_path):
    # a directory cannot be read as a file: OSError other than FileNotFoundError
    with pytest.raises(ConfigError, match="cannot read"):
        load_config(tmp_path)


def test_invalid_certificate_is_a_config_error(tmp_path):
    # a bad certificate is reported when the config is checked, not at connect time
    cert = tmp_path / "bot.pem"
    cert.write_text("not a certificate", encoding="utf-8")
    with pytest.raises(ConfigError, match="cannot load the client certificate"):
        parse_config(with_values("server", certfile=str(cert)))


def test_missing_keyfile_is_reported(tmp_path):
    cert = tmp_path / "bot.pem"
    cert.write_text("x", encoding="utf-8")
    with pytest.raises(ConfigError, match="keyfile not found"):
        parse_config(with_values("server", certfile=str(cert), keyfile=str(tmp_path / "no.key")))


def test_secrets_hidden():
    cfg = parse_config(with_values("server", password="secret", tokens=["t1"]))
    shown = cfg.to_dict()
    assert shown["server"]["password"] == "***"
    assert shown["server"]["tokens"] == ["***"]
    assert cfg.server.password == "secret"
