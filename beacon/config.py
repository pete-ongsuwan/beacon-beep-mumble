"""Load and validate the TOML config file."""

from __future__ import annotations

import sys
from dataclasses import MISSING, asdict, dataclass, field
from pathlib import Path
from typing import Any

if sys.version_info >= (3, 11):
    import tomllib
else:  # Python 3.9 / 3.10
    import tomli as tomllib

# Version 1 sends to one channel only. When WhisperTarget is added
# (see targets.py), raise this limit.
MAX_CHANNELS = 1

VALID_PACKET_MS = (10, 20, 40, 60)
VALID_CODEC_PROFILES = ("audio", "voip", "restricted_lowdelay")
VALID_LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR")


class ConfigError(Exception):
    """The config file is missing, cannot be parsed, or has a bad value."""


@dataclass
class ServerConfig:
    host: str
    port: int = 64738
    username: str = "BeaconBot"
    password: str = ""
    certfile: str = ""
    keyfile: str = ""
    tokens: list[str] = field(default_factory=list)
    reconnect_delay: float = 10.0


@dataclass
class BeaconConfig:
    channels: list[str]
    interval: float = 60.0
    start_delay: float = 2.0


@dataclass
class ToneConfig:
    frequency: float = 1000.0
    duration: float = 0.3
    volume: float = 0.4
    fade_ms: float = 10.0
    repeat: int = 1
    gap: float = 0.15

    def total_length(self) -> float:
        """Length of the whole beep sequence in seconds."""
        return self.repeat * self.duration + (self.repeat - 1) * self.gap


@dataclass
class AudioConfig:
    bitrate: int = 40000
    frames_per_packet_ms: int = 20
    codec_profile: str = "audio"


@dataclass
class LoggingConfig:
    level: str = "INFO"
    pymumble_debug: bool = False


@dataclass
class Config:
    server: ServerConfig
    beacon: BeaconConfig
    tone: ToneConfig = field(default_factory=ToneConfig)
    audio: AudioConfig = field(default_factory=AudioConfig)
    logging: LoggingConfig = field(default_factory=LoggingConfig)

    def to_dict(self, hide_secrets: bool = True) -> dict[str, Any]:
        data = asdict(self)
        if hide_secrets:
            if data["server"]["password"]:
                data["server"]["password"] = "***"
            data["server"]["tokens"] = ["***"] * len(data["server"]["tokens"])
        return data


# --------------------------------------------------------------------------- loading

def load_config(path: str | Path) -> Config:
    path = Path(path)
    try:
        with path.open("rb") as f:
            raw = tomllib.load(f)
    except FileNotFoundError:
        raise ConfigError(f"config file not found: {path}") from None
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"cannot parse {path}: {e}") from None
    return parse_config(raw)


def parse_config(raw: dict[str, Any]) -> Config:
    """Build a Config from a dict (as read from TOML) and validate it."""
    known_sections = {"server", "beacon", "tone", "audio", "logging"}
    unknown = set(raw) - known_sections
    if unknown:
        raise ConfigError(f"unknown section(s): {', '.join(sorted(unknown))}")

    for name in ("server", "beacon"):
        if name not in raw:
            raise ConfigError(f"missing section [{name}]")

    cfg = Config(
        server=_build(ServerConfig, raw["server"], "server"),
        beacon=_build(BeaconConfig, raw["beacon"], "beacon"),
        tone=_build(ToneConfig, raw.get("tone", {}), "tone"),
        audio=_build(AudioConfig, raw.get("audio", {}), "audio"),
        logging=_build(LoggingConfig, raw.get("logging", {}), "logging"),
    )
    _validate(cfg)
    return cfg


def _build(cls, values: Any, section: str):
    if not isinstance(values, dict):
        raise ConfigError(f"[{section}] must be a table")
    fields = cls.__dataclass_fields__
    unknown = set(values) - set(fields)
    if unknown:
        raise ConfigError(f"[{section}] unknown key(s): {', '.join(sorted(unknown))}")
    try:
        obj = cls(**values)
    except TypeError:
        missing = [n for n, f in fields.items()
                   if n not in values and f.default is MISSING and f.default_factory is MISSING]
        raise ConfigError(f"[{section}] missing key(s): {', '.join(missing)}") from None
    _check_types(obj, section)
    return obj


_TYPES = {"str": str, "int": int, "float": (int, float), "bool": bool, "list[str]": list}


def _check_types(obj, section: str) -> None:
    for name, f in obj.__dataclass_fields__.items():
        value = getattr(obj, name)
        expected = _TYPES[f.type]
        # bool is a subclass of int: do not accept true/false for numbers
        if isinstance(value, bool) and f.type != "bool":
            ok = False
        else:
            ok = isinstance(value, expected)
        if ok and f.type == "list[str]":
            ok = all(isinstance(v, str) for v in value)
        if not ok:
            raise ConfigError(f"[{section}] {name} must be of type {f.type}, got {value!r}")
        if f.type == "float":
            setattr(obj, name, float(value))


def _validate(cfg: Config) -> None:
    s, b, t, a, lg = cfg.server, cfg.beacon, cfg.tone, cfg.audio, cfg.logging

    def check(cond: bool, msg: str) -> None:
        if not cond:
            raise ConfigError(msg)

    check(s.host.strip() != "", "[server] host must not be empty")
    check(1 <= s.port <= 65535, "[server] port must be 1-65535")
    check(s.username.strip() != "", "[server] username must not be empty")
    check(s.reconnect_delay >= 1, "[server] reconnect_delay must be >= 1 second")
    check(bool(s.keyfile) <= bool(s.certfile), "[server] keyfile is set but certfile is empty")
    for name in ("certfile", "keyfile"):
        p = getattr(s, name)
        check(not p or Path(p).is_file(), f"[server] {name} not found: {p}")

    check(len(b.channels) >= 1, "[beacon] channels must have at least one channel")
    check(len(b.channels) <= MAX_CHANNELS,
          f"[beacon] only {MAX_CHANNELS} channel(s) supported in this version, "
          f"got {len(b.channels)}")
    check(b.interval >= 1, "[beacon] interval must be >= 1 second")
    check(b.start_delay >= 0, "[beacon] start_delay must be >= 0")

    check(20 <= t.frequency <= 20000, "[tone] frequency must be 20-20000 Hz")
    check(0.01 <= t.duration <= 10, "[tone] duration must be 0.01-10 seconds")
    check(0 < t.volume <= 1, "[tone] volume must be > 0 and <= 1")
    check(0 <= t.fade_ms * 2 <= t.duration * 1000, "[tone] fade_ms must be 0 to half of duration")
    check(1 <= t.repeat <= 10, "[tone] repeat must be 1-10")
    check(0 <= t.gap <= 10, "[tone] gap must be 0-10 seconds")
    check(t.total_length() < b.interval,
          f"[tone] the beep ({t.total_length():.2f} s) must be shorter than [beacon] interval")

    check(6000 <= a.bitrate <= 510000, "[audio] bitrate must be 6000-510000 bits/s")
    check(a.frames_per_packet_ms in VALID_PACKET_MS,
          f"[audio] frames_per_packet_ms must be one of {VALID_PACKET_MS}")
    check(a.codec_profile in VALID_CODEC_PROFILES,
          f"[audio] codec_profile must be one of {VALID_CODEC_PROFILES}")

    lg.level = lg.level.upper()
    check(lg.level in VALID_LOG_LEVELS, f"[logging] level must be one of {VALID_LOG_LEVELS}")
