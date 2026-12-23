"""Load and validate the TOML config file.

Flow: TOML -> one dataclass per section (_build, with type checks)
      -> _normalize (e.g. log level to upper case, clock minutes to 0-59)
      -> _validate (value ranges).
"""

from __future__ import annotations

import logging
import ssl
import tomllib
from dataclasses import MISSING, asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable, Literal, TypeVar

from .schedule import load_time_zone, shortest_gap
from .tone import per_beep

log = logging.getLogger(__name__)

# Annotation for a true/false key where any other value means false (with a warning),
# instead of a config error. User decision for [chat] announce_when_login.
LenientBool = bool

# Version 1 sends to one channel only. When WhisperTarget is added
# (see targets.py), raise this limit.
MAX_CHANNELS = 1

MAX_ROGER_LENGTH = 2.0  # seconds; a roger beep must stay short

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
    channels: list[str] = field(default_factory=lambda: ["/"])  # root channel
    interval: float = 60.0
    start_delay: float = 5.0
    # False: beep every `interval` seconds. A list: beep at these minutes of every
    # hour instead (0-59, sorted and unique after _normalize()).
    clock_mode: Literal[False] | list[int] = False
    time_zone: str = "UTC"  # IANA name, for clock_mode

    def shortest_gap(self) -> float:
        """Shortest time in seconds between two beacons; 0 without a periodic beacon."""
        return shortest_gap(self.clock_mode) if self.clock_mode else self.interval


@dataclass
class ToneConfig:
    # Field names must match the parameters of tone.make_beep().
    # frequency/duration: one value per beep; a single value is used for every
    # beep (see tone.per_beep()). A number in the TOML file becomes a 1-item list.
    # The defaults may differ from make_beep()'s own (its duration stays 0.3 s,
    # because tests fingerprint its output).
    frequency: list[float] = field(default_factory=lambda: [1000.0])
    duration: list[float] = field(default_factory=lambda: [0.22])
    volume: float = 0.4
    fade_ms: float = 10.0
    repeat: int = 1
    gap: float = 0.15

    def frequencies(self) -> list[float]:
        """The frequency of each beep."""
        return per_beep(self.frequency, self.repeat)

    def durations(self) -> list[float]:
        """The duration of each beep."""
        return per_beep(self.duration, self.repeat)

    def total_length(self) -> float:
        """Length of the whole beep sequence in seconds."""
        return sum(self.durations()) + (self.repeat - 1) * self.gap


@dataclass
class RogerConfig:
    enabled: bool = False
    hang_time: float = 0.3         # seconds of silence that end a transmission
    min_transmission: float = 0.5   # seconds of sound needed for a roger beep
    voice_level_db: float = -40.0   # quieter packets count as silence (dBFS)
    ignore_users: list[str] = field(default_factory=list)
    skip_beacon: bool = True        # skip a beacon that is due while the channel is busy
    link_channel: bool = True       # also react to users in linked channels


@dataclass
class RogerToneConfig(ToneConfig):
    # Same keys as [tone]; only the defaults differ (a short two-tone beep).
    frequency: list[float] = field(default_factory=lambda: [800.0, 1200.0])
    duration: list[float] = field(default_factory=lambda: [0.08, 0.1])
    volume: float = 0.5
    fade_ms: float = 5.0
    repeat: int = 2
    gap: float = 0.04


@dataclass
class AudioConfig:
    bitrate: int = 40000
    frames_per_packet_ms: int = 20
    codec_profile: str = "audio"


@dataclass
class ChatConfig:
    # Extra text (HTML) after the version line of the startup chat message; "" = none.
    announcement: str = ""
    # Also post the announcement start_delay after a user enters the bot's channel
    announce_when_login: LenientBool = False
    command_enabled: bool = False  # answer chat commands, see chat.py


@dataclass
class HistoryConfig:
    enabled: bool = False          # record transmissions in an SQLite file (history.py)
    # Relative paths are relative to the folder of the config file (load_config()).
    file: str = "history.sqlite"
    keep_days: int = 90            # delete older rows; 0 = keep all


@dataclass
class LoggingConfig:
    level: str = "INFO"
    pymumble_debug: bool = False


@dataclass
class Config:
    """The whole config file: one attribute per TOML section."""

    server: ServerConfig
    beacon: BeaconConfig = field(default_factory=BeaconConfig)
    tone: ToneConfig = field(default_factory=ToneConfig)
    roger: RogerConfig = field(default_factory=RogerConfig)
    roger_tone: RogerToneConfig = field(default_factory=RogerToneConfig)
    audio: AudioConfig = field(default_factory=AudioConfig)
    chat: ChatConfig = field(default_factory=ChatConfig)
    history: HistoryConfig = field(default_factory=HistoryConfig)
    logging: LoggingConfig = field(default_factory=LoggingConfig)

    def beacon_enabled(self) -> bool:
        """False in roger-only mode ([beacon] interval = 0 and no clock_mode)."""
        return bool(self.beacon.clock_mode) or self.beacon.interval > 0

    def to_dict(self, hide_secrets: bool = True) -> dict[str, Any]:
        """Plain dict of all sections (for --check-config).

        With hide_secrets, a set password and every token are replaced by "***".
        """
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
    "roger": RogerConfig,
    "roger_tone": RogerToneConfig,
    "audio": AudioConfig,
    "chat": ChatConfig,
    "history": HistoryConfig,
    "logging": LoggingConfig,
}
_REQUIRED_SECTIONS = ("server",)  # the others may be left out: all their keys have defaults


def _is_number(value: Any) -> bool:
    # bool is a subclass of int: no true/false for numbers
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _is_int(value: Any) -> bool:
    return _is_number(value) and isinstance(value, int)


def _is_list_of(item_check: Callable[[Any], bool]) -> Callable[[Any], bool]:
    return lambda value: isinstance(value, list) and all(item_check(v) for v in value)


def _is_str(value: Any) -> bool:
    return isinstance(value, str)


# Check for each annotation string; a new field type needs an entry here.
# Annotations are strings because of `from __future__ import annotations`.
# "float" also accepts TOML integers (converted in _check_types()).
_TYPE_CHECKS: dict[str, Callable[[Any], bool]] = {
    "str": _is_str,
    "int": _is_int,
    "float": _is_number,
    "bool": lambda value: isinstance(value, bool),
    "LenientBool": lambda value: True,  # anything; _check_types() turns non-true into False
    "list[str]": _is_list_of(_is_str),
    "list[float]": _is_list_of(_is_number),
    "Literal[False] | list[int]":
        lambda value: value is False or _is_list_of(_is_int)(value),
}
# Wording of type errors where the annotation alone is not clear for a config file
_TYPE_NAMES = {
    "list[float]": "a number or a list of numbers",
    "Literal[False] | list[int]": "false or a list of whole numbers",
}


# --------------------------------------------------------------------------- loading

def load_config(path: str | Path) -> Config:
    """Read, parse and validate the TOML config file at `path`.

    Raises ConfigError if the file is missing, unreadable, not valid TOML, or
    has an unknown/missing key or a bad value. A client certificate named in
    [server] is loaded once as part of the check.
    """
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
    return parse_config(raw, base_dir=path.absolute().parent)


def parse_config(raw: dict[str, Any], base_dir: str | Path | None = None) -> Config:
    """Build a Config from a dict (as read from TOML), normalize and validate it.

    base_dir: folder for relative paths ([history] file); default: the current folder.
    Raises ConfigError on the first problem found.
    """
    _check_sections(raw)
    cfg = Config(**{name: _build(cls, raw.get(name, {}), name)
                    for name, cls in _SECTIONS.items()})
    _normalize(cfg, Path(base_dir) if base_dir is not None else Path.cwd())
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
    """Check each field against its annotation and convert numbers to float in place."""
    for name, f in obj.__dataclass_fields__.items():
        value = getattr(obj, name)
        if f.type == "list[float]" and _is_number(value):
            value = [value]  # `frequency = 1000` -> [1000]
        if not _TYPE_CHECKS[f.type](value):
            expected = _TYPE_NAMES.get(f.type, f"of type {f.type}")
            raise ConfigError(f"[{section}] {name} must be {expected}, got {value!r}")
        if f.type == "LenientBool" and not isinstance(value, bool):
            log.warning("[%s] %s must be true or false, got %r; using false",
                        section, name, value)
            setattr(obj, name, False)
        elif f.type == "float":
            setattr(obj, name, float(value))  # TOML `30` -> 30.0
        elif f.type == "list[float]":
            setattr(obj, name, [float(v) for v in value])


def _normalize(cfg: Config, base_dir: Path) -> None:
    cfg.logging.level = cfg.logging.level.upper()
    cfg.chat.announcement = cfg.chat.announcement.strip()
    cfg.history.file = cfg.history.file.strip()
    if cfg.history.file:
        cfg.history.file = str(base_dir / Path(cfg.history.file).expanduser())
    if cfg.beacon.clock_mode:
        cfg.beacon.clock_mode = sorted({minute % 60 for minute in cfg.beacon.clock_mode})


# --------------------------------------------------------------------------- validation

def _require(condition: bool, message: str) -> None:
    if not condition:
        raise ConfigError(message)


def _validate(cfg: Config) -> None:
    _validate_server(cfg.server)
    _validate_beacon(cfg.beacon)
    _validate_tone(cfg.tone, cfg.beacon)
    _validate_roger(cfg.roger, cfg.beacon_enabled())
    _validate_roger_tone(cfg.roger_tone)
    _validate_audio(cfg.audio)
    _validate_history(cfg.history)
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
    _require(beacon.interval == 0 or beacon.interval >= 1,
             "[beacon] interval must be 0 (no periodic beacon) or >= 1 second")
    _require(beacon.start_delay >= 0, "[beacon] start_delay must be >= 0")
    _require(beacon.clock_mode != [],
             "[beacon] clock_mode must have at least one minute (or be false)")
    try:
        load_time_zone(beacon.time_zone)
    except ValueError as e:
        raise ConfigError(f"[beacon] time_zone: {e}. Use an IANA name such as "
                          f"\"Asia/Bangkok\" (the system needs the tzdata package)") from None


def _validate_tone_values(tone: ToneConfig, section: str) -> None:
    """Value ranges shared by [tone] and [roger_tone]."""
    _require(1 <= tone.repeat <= 10, f"[{section}] repeat must be 1-10")
    for key in ("frequency", "duration"):
        _validate_per_beep_count(getattr(tone, key), tone.repeat, section, key)
    _require(all(20 <= f <= 20000 for f in tone.frequency),
             f"[{section}] frequency must be 20-20000 Hz")
    _require(all(0.01 <= d <= 10 for d in tone.duration),
             f"[{section}] duration must be 0.01-10 seconds")
    _require(0 < tone.volume <= 1, f"[{section}] volume must be > 0 and <= 1")
    _require(0 <= tone.fade_ms * 2 <= min(tone.durations()) * 1000,
             f"[{section}] fade_ms must be 0 to half of the shortest duration")
    _require(0 <= tone.gap <= 10, f"[{section}] gap must be 0-10 seconds")


def _validate_per_beep_count(values: list[float], repeat: int, section: str, key: str) -> None:
    """One value (used for every beep) or at least one value per beep."""
    _require(len(values) >= 1, f"[{section}] {key} must have at least one value")
    _require(len(values) == 1 or len(values) >= repeat,
             f"[{section}] {key} has {len(values)} values, but repeat = {repeat} needs at "
             f"least {repeat} (or give one value for all beeps)")


def _validate_tone(tone: ToneConfig, beacon: BeaconConfig) -> None:
    _validate_tone_values(tone, "tone")
    gap = beacon.shortest_gap()
    if gap > 0:  # 0: no periodic beacon (only --once plays this tone)
        limit = (f"the shortest time between [beacon] clock_mode minutes ({gap:.0f} s)"
                 if beacon.clock_mode else "[beacon] interval")
        _require(tone.total_length() < gap,
                 f"[tone] the beep ({tone.total_length():.2f} s) must be shorter than {limit}")


def _validate_roger(roger: RogerConfig, beacon_enabled: bool) -> None:
    _require(roger.enabled or beacon_enabled,
             "[beacon] interval = 0 turns the periodic beacon off, so [roger] enabled "
             "must be true (otherwise the bot has nothing to do)")
    _require(0.1 <= roger.hang_time <= 5, "[roger] hang_time must be 0.1-5 seconds")
    _require(0 <= roger.min_transmission <= 60,
             "[roger] min_transmission must be 0-60 seconds")
    _require(-90 <= roger.voice_level_db <= 0, "[roger] voice_level_db must be -90 to 0")
    _require(all(name.strip() for name in roger.ignore_users),
             "[roger] ignore_users must not contain empty names")


def _validate_roger_tone(tone: RogerToneConfig) -> None:
    _validate_tone_values(tone, "roger_tone")
    _require(tone.total_length() <= MAX_ROGER_LENGTH,
             f"[roger_tone] the roger beep ({tone.total_length():.2f} s) must not be "
             f"longer than {MAX_ROGER_LENGTH:.0f} s")


def _validate_audio(audio: AudioConfig) -> None:
    _require(6000 <= audio.bitrate <= 510000, "[audio] bitrate must be 6000-510000 bits/s")
    _require(audio.frames_per_packet_ms in VALID_PACKET_MS,
             f"[audio] frames_per_packet_ms must be one of {VALID_PACKET_MS}")
    _require(audio.codec_profile in VALID_CODEC_PROFILES,
             f"[audio] codec_profile must be one of {VALID_CODEC_PROFILES}")


def _validate_history(history: HistoryConfig) -> None:
    _require(history.file != "", "[history] file must not be empty")
    _require(0 <= history.keep_days <= 36500, "[history] keep_days must be 0-36500 (0 = keep all)")


def _validate_logging(logging_cfg: LoggingConfig) -> None:
    _require(logging_cfg.level in VALID_LOG_LEVELS,
             f"[logging] level must be one of {VALID_LOG_LEVELS}")
