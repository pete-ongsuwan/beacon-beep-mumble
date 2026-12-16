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
    assert cfg.tone.frequency == 1000.0
    assert cfg.audio.frames_per_packet_ms == 20
    assert cfg.logging.level == "INFO"


def test_int_is_accepted_for_float_and_converted():
    cfg = parse_config(with_values("beacon", interval=30))
    assert isinstance(cfg.beacon.interval, float)


def test_log_level_is_case_insensitive():
    assert parse_config(with_values("logging", level="debug")).logging.level == "DEBUG"


@pytest.mark.parametrize("raw, message", [
    ({"beacon": {"channels": ["A"]}}, "missing section [server]"),
    ({"server": {"host": "h"}}, "missing section [beacon]"),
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
    (with_values("beacon", interval=0.5), "interval must be >= 1"),
    (with_values("beacon", interval=True), "interval must be of type float"),
    (with_values("tone", volume=1.5), "volume"),
    (with_values("tone", fade_ms=200, duration=0.3), "fade_ms"),
    ({**with_values("tone", duration=2.0, repeat=3, gap=0.5),
      "beacon": {"channels": ["A"], "interval": 5}}, "shorter than"),
    (with_values("audio", bitrate=1000), "bitrate must be"),
    (with_values("audio", frames_per_packet_ms=30), "frames_per_packet_ms"),
    (with_values("audio", codec_profile="music"), "codec_profile"),
    (with_values("logging", level="LOUD"), "level must be"),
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
    # F3: a bad certificate is reported when the config is checked, not at connect time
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
