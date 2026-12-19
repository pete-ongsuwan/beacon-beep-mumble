"""Clock schedule of the beacon: beep at fixed minutes of every hour ([beacon] clock_mode).

Pure functions without a clock of their own; times are Unix timestamps (time.time()).
"""

from __future__ import annotations

from datetime import datetime, timezone, tzinfo
from zoneinfo import ZoneInfo

MINUTE = 60


def load_time_zone(name: str) -> tzinfo:
    """The time zone with this IANA name, e.g. "Asia/Bangkok".

    Raises ValueError if the name is unknown, or if the system has no time zone
    data (package tzdata). "UTC" always works.
    """
    if name == "UTC":
        return timezone.utc  # ZoneInfo("UTC") fails on a system without tzdata
    try:
        return ZoneInfo(name)
    # KeyError: unknown name; ValueError: not a valid key; OSError: a folder ("Asia")
    except (KeyError, ValueError, OSError):
        raise ValueError(f"unknown time zone {name!r}") from None


def next_clock_time(after: float, minutes: list[int], zone: tzinfo) -> float:
    """First full minute later than `after` whose minute in `zone` is in `minutes`.

    `minutes` must have at least one value from 0 to 59.
    """
    # Step through real time and ask for the local minute, instead of calculating
    # with local times: this stays correct when daylight saving time changes and
    # in zones with a part-hour offset.
    moment = (after // MINUTE + 1) * MINUTE
    while datetime.fromtimestamp(moment, zone).minute not in minutes:
        moment += MINUTE
    return moment


def shortest_gap(minutes: list[int]) -> int:
    """Shortest time in seconds between two beeps; `minutes` must be sorted and unique."""
    following = minutes[1:] + [minutes[0] + 60]  # the first one again, in the next hour
    return min(b - a for a, b in zip(minutes, following)) * MINUTE
