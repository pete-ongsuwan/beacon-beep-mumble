from datetime import datetime, timezone

import pytest

from beacon import schedule
from beacon.schedule import load_time_zone, next_clock_time, shortest_gap

UTC = timezone.utc


def utc(*args):
    return datetime(*args, tzinfo=UTC).timestamp()


@pytest.mark.parametrize("after, minutes, expected", [
    ((2026, 12, 19, 9, 59, 59), [0], (2026, 12, 19, 10, 0)),
    ((2026, 12, 19, 10, 0, 0), [0], (2026, 12, 19, 11, 0)),       # strictly later
    ((2026, 12, 19, 10, 0, 1), [0, 10, 20], (2026, 12, 19, 10, 10)),
    ((2026, 12, 19, 10, 20, 0), [0, 10, 20], (2026, 12, 19, 11, 0)),
    ((2026, 12, 31, 23, 30, 0), [5], (2027, 1, 1, 0, 5)),
])
def test_next_clock_time(after, minutes, expected):
    assert next_clock_time(utc(*after), minutes, UTC) == utc(*expected)


def test_minute_is_local_in_zone():
    after = utc(2026, 12, 19, 10, 0, 1)
    # Bangkok is UTC+7: same minutes as UTC. Kolkata is UTC+5:30:
    # a full hour there is minute 30 in UTC.
    assert next_clock_time(after, [0], load_time_zone("Asia/Bangkok")) == utc(2026, 12, 19, 11, 0)
    assert next_clock_time(after, [0], load_time_zone("Asia/Kolkata")) == utc(2026, 12, 19, 10, 30)


def test_daylight_saving_change():
    # Lord Howe Island moves its clock by 30 minutes: on 2026-10-04 (UTC 10-03 15:30)
    # 02:00 becomes 02:30, so local minute 0 moves from UTC minute 30 to minute 0.
    zone = load_time_zone("Australia/Lord_Howe")
    first = next_clock_time(utc(2026, 10, 3, 14, 0), [0], zone)
    second = next_clock_time(first, [0], zone)
    assert (first, second) == (utc(2026, 10, 3, 14, 30), utc(2026, 10, 3, 16, 0))


@pytest.mark.parametrize("minutes, seconds", [
    ([0], 3600), ([0, 10, 20, 30, 40, 50], 600), ([0, 59], 60), ([5, 50], 900),
])
def test_shortest_gap(minutes, seconds):
    assert shortest_gap(minutes) == seconds


@pytest.mark.parametrize("name", ["Asia", "", "../x", "Mars/Base", "/etc/localtime"])
def test_unknown_time_zone(name):
    with pytest.raises(ValueError, match="unknown time zone"):
        load_time_zone(name)


def test_utc_needs_no_time_zone_data(monkeypatch):
    def no_data(name):
        raise KeyError(name)

    monkeypatch.setattr(schedule, "ZoneInfo", no_data)
    assert load_time_zone("UTC") is UTC
