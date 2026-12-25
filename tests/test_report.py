"""`mumble-beacon --history`: reading the history file and the markdown table."""

import sqlite3
from datetime import timezone

import pytest

from beacon.__main__ import main
from beacon.exit_codes import EXIT_CONFIG_ERROR, EXIT_FAILURE, EXIT_OK
from beacon.history import (SCHEMA_VERSION, HistoryError, HistoryRow, HistoryStore, Talk,
                            read_history)
from beacon.report import history_summary, history_table
from beacon.schedule import load_time_zone

WALL = 1_800_000_000.0   # 2027-01-15 08:00:00 UTC
BANGKOK = load_time_zone("Asia/Bangkok")


def add(store, started, speaker="Alice", user_id=42, channel="Beacon",
        duration=2.0, sound=1.5, level=-30.0):
    store.add(Talk(speaker, user_id, 7, started, duration, sound, level), channel)


@pytest.fixture
def history_file(tmp_path):
    path = tmp_path / "history.sqlite"
    store = HistoryStore(path, timezone.utc)
    add(store, WALL + 10, "Alice", 42, "Beacon", 25.0, 20.0, -20.0)
    add(store, WALL + 30, "Bob", None, "Ops", 3.14, 2.0, -35.0)
    add(store, WALL - 86400, "Carol", 7, "Beacon", 12.4, 9.8, -28.5)   # one day earlier
    store.close()
    return path


def write_config(tmp_path, history_file="history.sqlite", zone="Asia/Bangkok"):
    config = tmp_path / "test.toml"
    config.write_text(f'[server]\nhost = "localhost"\n[beacon]\ntime_zone = "{zone}"\n'
                      f'[history]\nfile = "{history_file}"\n', encoding="utf-8")
    return str(config)


# ---------------------------------------------------------------- read_history

def test_read_history_newest_first_with_all_columns(history_file):
    rows, total = read_history(history_file)
    assert total == 3
    assert [r.speaker for r in rows] == ["Bob", "Alice", "Carol"]
    assert rows[0] == HistoryRow(WALL + 30, "Bob", None, "Ops", 3.14, 2.0, -35.0)


def test_read_history_limit(history_file):
    rows, total = read_history(history_file, limit=2)
    assert ([r.speaker for r in rows], total) == (["Bob", "Alice"], 3)


def test_read_history_does_not_change_the_file(history_file):
    before = history_file.read_bytes()
    read_history(history_file)
    assert history_file.read_bytes() == before


def test_read_history_missing_file_is_not_created(tmp_path):
    path = tmp_path / "missing.sqlite"
    with pytest.raises(HistoryError, match="does not exist"):
        read_history(path)
    assert not path.exists()


def test_read_history_refuses_other_files(tmp_path):
    other = tmp_path / "other.sqlite"
    sqlite3.connect(other).close()
    with pytest.raises(HistoryError, match="not a mumble-beacon history file"):
        read_history(other)
    newer = tmp_path / "newer.sqlite"
    HistoryStore(newer, timezone.utc).close()
    with sqlite3.connect(newer) as db:
        db.execute(f"PRAGMA user_version = {SCHEMA_VERSION + 1}")
    with pytest.raises(HistoryError, match="newer version"):
        read_history(newer)


def test_read_history_while_the_bot_writes(history_file):
    store = HistoryStore(history_file, timezone.utc)   # the bot keeps its connection open
    add(store, WALL + 60, "Dave")
    rows, total = read_history(history_file)
    store.close()
    assert (rows[0].speaker, total) == ("Dave", 4)


# ---------------------------------------------------------------- table

def test_table_format(history_file):
    rows, _ = read_history(history_file)
    assert history_table(rows, BANGKOK).splitlines() == [
        "| Time                | Speaker | User ID | Channel | Duration |  Sound |  dBFS |",
        "|---------------------|---------|--------:|---------|---------:|-------:|------:|",
        "| 2027-01-15 15:00:30 | Bob     |         | Ops     |    3.1 s |  2.0 s | -35.0 |",
        "| 2027-01-15 15:00:10 | Alice   |      42 | Beacon  |   25.0 s | 20.0 s | -20.0 |",
        "| 2027-01-14 15:00:00 | Carol   |       7 | Beacon  |   12.4 s |  9.8 s | -28.5 |",
    ]


def test_table_escapes_names():
    row = HistoryRow(WALL, "a|b\\c\nd", None, "x | y", 1.0, 1.0, -30.0)
    line = history_table([row], timezone.utc).splitlines()[2]
    assert "a\\|b\\\\c d" in line and "x \\| y" in line
    assert line.count("|") - line.count("\\|") == 8          # still 7 cells


def test_summary(history_file):
    rows, total = read_history(history_file)
    assert history_summary(rows, total) == "3 transmissions, 40.5 s in total, 31.8 s of sound"
    assert history_summary(rows[:1], total) == "1 of 3 transmissions shown, 3.1 s in total, 2.0 s of sound"
    assert history_summary(rows[:1], 1).startswith("1 transmission, ")


# ---------------------------------------------------------------- command line

def test_cli_history_prints_table(tmp_path, history_file, capsys):
    assert main(["--config", write_config(tmp_path), "--history"]) == EXIT_OK
    out, err = capsys.readouterr()
    lines = out.splitlines()
    assert lines[0].startswith("| Time ") and len(lines) == 5
    assert "| Bob " in lines[2]
    assert err.strip() == "3 transmissions, 40.5 s in total, 31.8 s of sound"


def test_cli_history_limit(tmp_path, history_file, capsys):
    assert main(["--config", write_config(tmp_path), "--history", "1"]) == EXIT_OK
    out, err = capsys.readouterr()
    assert len(out.splitlines()) == 3 and "| Bob " in out
    assert err.startswith("1 of 3 transmissions shown")


@pytest.mark.parametrize("value", ["0", "-1", "abc", "1.5"])
def test_cli_history_bad_limit(tmp_path, history_file, capsys, value):
    with pytest.raises(SystemExit) as e:
        main(["--config", write_config(tmp_path), "--history", value])
    assert e.value.code == EXIT_CONFIG_ERROR
    assert "--history" in capsys.readouterr().err


def test_cli_history_not_with_other_modes(tmp_path, history_file):
    with pytest.raises(SystemExit) as e:
        main(["--config", write_config(tmp_path), "--history", "--once"])
    assert e.value.code == EXIT_CONFIG_ERROR


def test_cli_history_missing_file(tmp_path, capsys):
    assert main(["--config", write_config(tmp_path, "nothing.sqlite"), "--history"]) == EXIT_FAILURE
    assert "voice history:" in capsys.readouterr().err
    assert not (tmp_path / "nothing.sqlite").exists()


def test_cli_history_empty_file(tmp_path, capsys):
    HistoryStore(tmp_path / "history.sqlite", timezone.utc).close()
    assert main(["--config", write_config(tmp_path), "--history"]) == EXIT_OK
    out, err = capsys.readouterr()
    assert out == "" and "no transmissions recorded" in err
