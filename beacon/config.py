"""Load and validate the TOML config file.

Flow: TOML -> one dataclass per section (_build, with type checks)
      -> _normalize (e.g. log level to upper case) -> _validate (value ranges).
"""

from __future__ import annotations

import ssl
import sys
from dataclasses import MISSING, asdict, dataclass, field
from pathlib import Path
from typing import Any, TypeVar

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
    # Field names must match the parameters of tone.make_beep().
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


_Section = TypeVar("_Section")

_SECTIONS: dict[str, type] = {
    "server": ServerConfig,
    "beacon": BeaconConfig,
    "tone": ToneConfig,
    "audio": AudioConfig,
    "logging": LoggingConfig,
}
_REQUIRED_SECTIONS = ("server", "beacon")  # the others may be left out: all keys have defaults

# Python types accepted for each annotation string ("float" also accepts TOML integers).
# Annotations are strings because of `from __future__ import annotations`.
# "list[str]" is checked separately in _is_valid_type().
_TYPES: dict[str, type | tuple[type, ...]] = {
    "str": str,
    "int": int,
    "float": (int, float),
    "bool": bool,
}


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
    except OSError as e:  # e.g. no read permission for the service user
        raise ConfigError(f"cannot read {path}: {e.strerror or e}") from None
    return parse_config(raw)


def parse_config(raw: dict[str, Any]) -> Config:
    """Build a Config from a dict (as read from TOML), normalize and validate it."""
    _check_sections(raw)
    cfg = Config(**{name: _build(cls, raw.get(name, {}), name)
                    for name, cls in _SECTIONS.items()})
    _normalize(cfg)
    _validate(cfg)
    return cfg


def _check_sections(raw: dict[str, Any]) -> None:
    unknown = set(raw) - set(_SECTIONS)
    if unknown:
        raise ConfigError(f"unknown section(s): {', '.join(sorted(unknown))}")
    for name in _REQUIRED_SECTIONS:
        if name not in raw:
            raise ConfigError(f"missing section [{name}]")


def _build(cls: type[_Section], values: Any, section: str) -> _Section:
    """Create one section dataclass from its TOML table and check the value types."""
    if not isinstance(values, dict):
        raise ConfigError(f"[{section}] must be a table")
    fields = cls.__dataclass_fields__

    unknown = set(values) - set(fields)
    if unknown:
        raise ConfigError(f"[{section}] unknown key(s): {', '.join(sorted(unknown))}")
    missing = [name for name, f in fields.items()
               if name not in values and f.default is MISSING and f.default_factory is MISSING]
    if missing:
        raise ConfigError(f"[{section}] missing key(s): {', '.join(missing)}")

    obj = cls(**values)
    _check_types(obj, section)
    return obj


def _check_types(obj: Any, section: str) -> None:
    for name, f in obj.__dataclass_fields__.items():
        value = getattr(obj, name)
        if not _is_valid_type(value, f.type):
            raise ConfigError(f"[{section}] {name} must be of type {f.type}, got {value!r}")
        if f.type == "float":
            setattr(obj, name, float(value))  # TOML `30` -> 30.0


def _is_valid_type(value: Any, type_name: str) -> bool:
    if isinstance(value, bool):  # bool is a subclass of int: no true/false for numbers
        return type_name == "bool"
    if type_name == "list[str]":
        return isinstance(value, list) and all(isinstance(v, str) for v in value)
    return isinstance(value, _TYPES[type_name])


def _normalize(cfg: Config) -> None:
    cfg.logging.level = cfg.logging.level.upper()


# --------------------------------------------------------------------------- validation

def _require(condition: bool, message: str) -> None:
    if not condition:
        raise ConfigError(message)


def _validate(cfg: Config) -> None:
    _validate_server(cfg.server)
    _validate_beacon(cfg.beacon)
    _validate_tone(cfg.tone, cfg.beacon.interval)
    _validate_audio(cfg.audio)
    _validate_logging(cfg.logging)


def _validate_server(server: ServerConfig) -> None:
    _require(server.host.strip() != "", "[server] host must not be empty")
    _require(1 <= server.port <= 65535, "[server] port must be 1-65535")
    _require(server.username.strip() != "", "[server] username must not be empty")
    _require(server.reconnect_delay >= 1, "[server] reconnect_delay must be >= 1 second")
    _validate_client_certificate(server.certfile, server.keyfile)


def _validate_client_certificate(certfile: str, keyfile: str) -> None:
    """Check that the certificate and key exist and can be loaded.

    Without this check a bad file would only fail inside the pymumble thread
    when connecting, with a low-level SSL error.
    """
    _require(not keyfile or bool(certfile), "[server] keyfile is set but certfile is empty")
    if not certfile:
        return
    for name, path in (("certfile", certfile), ("keyfile", keyfile)):
        _require(not path or Path(path).is_file(), f"[server] {name} not found: {path}")
    try:
        # password callback: fail on an encrypted key instead of asking on the terminal
        ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT).load_cert_chain(
            certfile, keyfile or None, password=lambda: b"")
    except OSError as e:  # unreadable file; ssl.SSLError (bad PEM, wrong key) is an OSError
        raise ConfigError(
            f"[server] cannot load the client certificate ({certfile}"
            f"{', ' + keyfile if keyfile else ''}): {e}. The key must be PEM and "
            f"not encrypted, and the service user must be able to read both files"
        ) from None


def _validate_beacon(beacon: BeaconConfig) -> None:
    count = len(beacon.channels)
    _require(count >= 1, "[beacon] channels must have at least one channel")
    _require(count <= MAX_CHANNELS,
             f"[beacon] only {MAX_CHANNELS} channel(s) supported in this version, got {count}")
    _require(beacon.interval >= 1, "[beacon] interval must be >= 1 second")
    _require(beacon.start_delay >= 0, "[beacon] start_delay must be >= 0")


def _validate_tone(tone: ToneConfig, interval: float) -> None:
    _require(20 <= tone.frequency <= 20000, "[tone] frequency must be 20-20000 Hz")
    _require(0.01 <= tone.duration <= 10, "[tone] duration must be 0.01-10 seconds")
    _require(0 < tone.volume <= 1, "[tone] volume must be > 0 and <= 1")
    _require(0 <= tone.fade_ms * 2 <= tone.duration * 1000,
             "[tone] fade_ms must be 0 to half of duration")
    _require(1 <= tone.repeat <= 10, "[tone] repeat must be 1-10")
    _require(0 <= tone.gap <= 10, "[tone] gap must be 0-10 seconds")
    _require(tone.total_length() < interval,
             f"[tone] the beep ({tone.total_length():.2f} s) must be shorter than "
             f"[beacon] interval")


def _validate_audio(audio: AudioConfig) -> None:
    _require(6000 <= audio.bitrate <= 510000, "[audio] bitrate must be 6000-510000 bits/s")
    _require(audio.frames_per_packet_ms in VALID_PACKET_MS,
             f"[audio] frames_per_packet_ms must be one of {VALID_PACKET_MS}")
    _require(audio.codec_profile in VALID_CODEC_PROFILES,
             f"[audio] codec_profile must be one of {VALID_CODEC_PROFILES}")


def _validate_logging(logging_cfg: LoggingConfig) -> None:
    _require(logging_cfg.level in VALID_LOG_LEVELS,
             f"[logging] level must be one of {VALID_LOG_LEVELS}")
