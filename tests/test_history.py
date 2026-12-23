import logging
import sqlite3
from datetime import timezone

import pytest

from beacon.exit_codes import EXIT_OK
from beacon.history import (SCHEMA_VERSION, HistoryEntry, HistoryError, HistoryStore,
                            SpeakerTracker, Talk)
from beacon.schedule import load_time_zone

from fake_mumble import run_in_thread
from test_bot import ALICE, BOB, RAW, make_bot, set_wall_clock, stop_bot, wait_for

PACKET = 0.02
SPEECH, SILENCE = -25.0, -65.0
WALL = 1_800_000_000.0   # Unix time at monotonic 0 in these tests (2027-01-15 08:00:00 UTC)


def tracker(min_transmission=0.5):
    return SpeakerTracker(hang_time=0.3, min_transmission=min_transmission, voice_level_db=-40)


def talk(t, session, start, seconds, level=SPEECH, name=None, user_id=None, channel=7):
    """Feed packets from `start` for `seconds` (times in monotonic seconds)."""
    n = round(seconds / PACKET)
    for i in range(1, n + 1):
        now = start + i * PACKET
        t.on_audio(session, name or f"user{session}", user_id, channel, now, WALL + now,
                   PACKET, level)


# ---------------------------------------------------------------- tracker

def test_one_transmission_after_hang_time():
    t = tracker()
    talk(t, 10, 0.0, 2.0, name="Alice", user_id=42)
    assert t.poll(2.1) == []                       # less than hang_time after the last packet
    [result] = t.poll(2.31)
    assert (result.speaker, result.user_id, result.channel_id) == ("Alice", 42, 7)
    assert result.started == pytest.approx(WALL)
    assert result.duration == pytest.approx(2.0)
    assert result.sound == pytest.approx(2.0)
    assert result.level_db == pytest.approx(SPEECH)
    assert t.poll(5.0) == []                       # reported once


def test_silent_tail_and_lead_are_not_in_the_duration():
    # the Mumble client sends silent packets before and after the speech
    t = tracker()
    talk(t, 10, 0.0, 0.4, SILENCE)
    talk(t, 10, 0.4, 1.0)
    talk(t, 10, 1.4, 1.5, SILENCE)
    [result] = t.poll(3.3)
    assert result.started == pytest.approx(WALL + 0.4)
    assert result.duration == pytest.approx(1.0)
    assert result.sound == pytest.approx(1.0)


def test_duration_is_audio_time_not_arrival_time():
    # real-server case: 0.6 s of audio arrived within 0.04 s (buffered packets)
    t = tracker()
    for i in range(30):
        t.on_audio(10, "Pete", None, 7, 1.0 + i * 0.04 / 30, WALL + 1.0, PACKET, SPEECH)
    [result] = t.poll(2.0)
    assert result.duration == pytest.approx(0.6)
    assert result.sound == pytest.approx(0.6)


def test_click_and_short_talk_are_not_recorded():
    t = tracker()
    talk(t, 10, 0.0, 1.5, SILENCE)                 # push-to-talk click: silent packets only
    talk(t, 11, 0.0, 0.3)                          # shorter than min_transmission
    assert t.poll(5.0) == []
    t = tracker(min_transmission=0)
    talk(t, 10, 0.0, 1.5, SILENCE)
    assert t.poll(5.0) == []                       # min 0 still needs some sound


def test_overlapping_speakers_are_separate():
    t = tracker()
    talk(t, 10, 0.0, 3.0, name="Alice")
    talk(t, 11, 1.0, 1.0, name="Bob")              # (fed after Alice, times overlap)
    results = sorted(t.poll(3.5), key=lambda r: r.speaker)
    assert [(r.speaker, round(r.duration, 2)) for r in results] == [("Alice", 3.0), ("Bob", 1.0)]


def test_pause_longer_than_hang_time_splits():
    t = tracker()
    talk(t, 10, 0.0, 1.0)
    talk(t, 10, 1.5, 1.0)                          # 0.5 s pause > hang_time
    results = t.poll(3.0)
    assert [round(r.duration, 2) for r in results] == [1.0, 1.0]


def test_average_level_is_a_power_average():
    t = tracker()
    talk(t, 10, 0.0, 1.0, -20.0)
    talk(t, 10, 1.0, 1.0, -30.0)
    [result] = t.poll(3.0)
    assert result.level_db == pytest.approx(-22.6, abs=0.05)


def test_flush_ends_open_transmissions():
    t = tracker()
    talk(t, 10, 0.0, 1.0)
    talk(t, 11, 0.0, 0.2)                          # too short: dropped
    [result] = t.flush()
    assert result.duration == pytest.approx(1.0)
    assert t.flush() == [] and t.poll(10.0) == []


# ---------------------------------------------------------------- store

def make_talk(started=WALL, speaker="Alice", duration=12.345, user_id=42):
    return Talk(speaker, user_id, 7, started, duration, duration - 1, -31.27)


def test_new_file_and_row(tmp_path):
    path = tmp_path / "history.sqlite"
    store = HistoryStore(path, load_time_zone("Asia/Bangkok"))
    assert store.created and path.exists()
    store.add(make_talk(WALL + 0.1234), "Beacon")
    store.close()

    db = sqlite3.connect(path)
    assert db.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
    row = db.execute("SELECT started_at, started_unix, speaker, user_id, channel, duration,"
                     " sound, level_db FROM transmissions").fetchone()
    db.close()
    assert row == ("2027-01-15 15:00:00.123+07:00", WALL + 0.123, "Alice", 42, "Beacon",
                   12.35, 11.35, -31.3)


def test_existing_file_is_kept(tmp_path):
    path = tmp_path / "history.sqlite"
    store = HistoryStore(path, timezone.utc)
    store.add(make_talk(user_id=None), "Root")
    store.close()
    store = HistoryStore(path, timezone.utc)
    assert not store.created
    assert store.count() == 1
    store.close()


def test_query_window_and_delete(tmp_path):
    store = HistoryStore(tmp_path / "h.sqlite", timezone.utc)
    for offset, name in [(-1, "before"), (0, "first"), (300, "second"), (600, "last"),
                         (601, "after")]:
        store.add(make_talk(WALL + offset, name, 2.0), "C")
    assert store.query(WALL, WALL + 600) == [
        HistoryEntry(WALL, "first", 2.0, 1.0, -31.3),
        HistoryEntry(WALL + 300, "second", 2.0, 1.0, -31.3),
        HistoryEntry(WALL + 600, "last", 2.0, 1.0, -31.3)]
    assert store.delete_before(WALL + 300) == 2
    assert [e.speaker for e in store.query(0, WALL * 2)] == ["second", "last", "after"]
    store.close()


def test_missing_folder_is_an_error(tmp_path):
    with pytest.raises(HistoryError, match="cannot open"):
        HistoryStore(tmp_path / "no" / "such" / "h.sqlite", timezone.utc)


def test_not_a_database_is_an_error(tmp_path):
    path = tmp_path / "h.sqlite"
    path.write_text("this is not SQLite " * 100)
    with pytest.raises(HistoryError, match="cannot use"):
        HistoryStore(path, timezone.utc)


def test_newer_schema_is_refused(tmp_path):
    path = tmp_path / "h.sqlite"
    db = sqlite3.connect(path)
    db.execute(f"PRAGMA user_version = {SCHEMA_VERSION + 1}")
    db.close()
    with pytest.raises(HistoryError, match="newer version"):
        HistoryStore(path, timezone.utc)


def test_write_error_is_a_history_error(tmp_path):
    store = HistoryStore(tmp_path / "h.sqlite", timezone.utc)
    store.close()
    with pytest.raises(HistoryError, match="cannot write"):
        store.add(make_talk(), "C")


# ---------------------------------------------------------------- in the bot


def history_raw(path, **history):
    return {**RAW, "beacon": {"channels": ["Beacon"], "interval": 3600, "start_delay": 3600},
            "history": {"enabled": True, "file": str(path), **history}}


def rows(path, columns="speaker, user_id, channel"):
    db = sqlite3.connect(path)
    try:
        return db.execute(f"SELECT {columns} FROM transmissions ORDER BY id").fetchall()
    except sqlite3.OperationalError:  # table not created yet
        return []
    finally:
        db.close()


def start_history_bot(raw):
    bot, fake = make_bot(raw)
    fake.add_user(ALICE, "Alice", 7, user_id=42)
    fake.add_user(BOB, "Bob", 5)
    t, _ = run_in_thread(bot)
    assert wait_for(lambda: bot._next_beep is not None)  # joined the channel, loop runs
    return bot, fake, t


def test_bot_records_transmissions_without_roger(tmp_path):
    path = tmp_path / "history.sqlite"
    bot, fake, t = start_history_bot(history_raw(path))
    try:
        assert fake.receive_sound is True and bot.roger is None
        fake.talk(ALICE, 0.8)
        fake.talk(BOB, 0.8)       # linked channel (link_channel = true by default)
        fake.talk(BOB, 0.8, level_db=-65)   # a silent click: not recorded
        assert wait_for(lambda: len(rows(path)) == 2, timeout=3)
        assert rows(path) == [("Alice", 42, "Beacon"), ("Bob", None, "Ops")]
    finally:
        stop_bot(bot, t)


def test_open_transmission_is_written_on_stop(tmp_path):
    path = tmp_path / "history.sqlite"
    bot, fake, t = start_history_bot(history_raw(path, keep_days=0))
    fake.talk(ALICE, 0.6)
    stop_bot(bot, t)              # less than hang_time after the last packet
    assert rows(path) == [("Alice", 42, "Beacon")]


def test_history_is_off_by_default_and_with_once(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    bot, fake = make_bot()
    assert bot.run(once=True) == EXIT_OK
    assert fake.receive_sound is False
    raw = history_raw(tmp_path / "h.sqlite")
    raw["beacon"]["start_delay"] = 0   # --once beeps after start_delay
    bot, fake = make_bot(raw)
    assert bot.run(once=True) == EXIT_OK
    assert fake.receive_sound is False
    assert list(tmp_path.iterdir()) == []


def test_unusable_file_keeps_the_bot_running(tmp_path, caplog):
    raw = history_raw(tmp_path / "missing" / "h.sqlite")
    raw["beacon"]["interval"] = 1
    raw["beacon"]["start_delay"] = 0
    bot, fake, t = start_history_bot(raw)
    try:
        assert "voice history off: cannot open" in caplog.text
        fake.talk(ALICE, 0.6)
        assert wait_for(lambda: len(fake.sound_output.sent) >= 2)   # still beeping
    finally:
        stop_bot(bot, t)


def test_old_rows_are_deleted_at_start(tmp_path, monkeypatch, caplog):
    caplog.set_level(logging.INFO)
    set_wall_clock(monkeypatch, WALL)
    path = tmp_path / "history.sqlite"
    store = HistoryStore(path, timezone.utc)
    store.add(make_talk(WALL - 3 * 86400, "old"), "C")
    store.add(make_talk(WALL - 86400 + 60, "recent"), "C")
    store.close()
    bot, _fake, t = start_history_bot(history_raw(path, keep_days=1))
    stop_bot(bot, t)
    assert rows(path, "speaker") == [("recent",)]
    assert "1 rows older than 1 days deleted" in caplog.text


def test_reconnect_ends_open_transmissions(tmp_path):
    path = tmp_path / "history.sqlite"
    bot, fake, t = start_history_bot(history_raw(path))
    try:
        fake.talk(ALICE, 0.6)
        fake.reconnect()           # new connection: session ids may be given to others
        assert wait_for(lambda: rows(path) == [("Alice", 42, "Beacon")], timeout=3)
    finally:
        stop_bot(bot, t)
