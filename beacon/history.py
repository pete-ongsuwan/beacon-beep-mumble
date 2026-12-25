"""Voice history: who talked in the channel, when and how long ([history]).

SpeakerTracker follows the voice packets of each speaker separately (unlike
roger.RogerMonitor, which merges all talkers into one busy period). A speaker's
transmission ends after `hang_time` without packets from that speaker; it is kept
if it had at least `min_transmission` seconds of sound (packets at or above
`voice_level_db`), so push-to-talk clicks, which send only silent packets, are not
recorded. The same [roger] settings define a transmission for both features.

Durations are measured in AUDIO time (the sum of the packets' audio lengths), not
from arrival times: a real-server test showed 0.6 s of audio arriving within 0.04 s
(network or server buffering). Arrival times only decide when a transmission ends.

HistoryStore writes the transmissions into an SQLite file and reads them for the
/history chat command. read_history() reads the whole file read-only, for the command
line option `--history` (report.py formats it).

Threads: SpeakerTracker.on_audio() runs in the pymumble thread, everything else in
the main thread. The SQLite connection is created and used only in the main thread,
so slow disk writes never delay pymumble's audio thread.
"""

from __future__ import annotations

import math
import sqlite3
import threading
from dataclasses import dataclass
from datetime import datetime, tzinfo
from pathlib import Path
from typing import NamedTuple

SCHEMA_VERSION = 1  # PRAGMA user_version of the file; raise it when the table changes

_SCHEMA = """
CREATE TABLE IF NOT EXISTS transmissions (
    id           INTEGER PRIMARY KEY,
    started_at   TEXT NOT NULL,     -- local time in [beacon] time_zone, with UTC offset
    started_unix REAL NOT NULL,     -- the same moment as Unix time, for queries
    speaker      TEXT NOT NULL,     -- user name
    user_id      INTEGER,           -- registered user id; NULL = not registered
    channel      TEXT NOT NULL,     -- channel of the speaker
    duration     REAL NOT NULL,     -- seconds from the first to the last packet with sound
    sound        REAL NOT NULL,     -- seconds of sound (packets at or above voice_level_db)
    level_db     REAL NOT NULL      -- average level of the packets with sound, in dBFS
);
CREATE INDEX IF NOT EXISTS transmissions_started ON transmissions (started_unix);
"""


class HistoryError(Exception):
    """The history file cannot be opened, created or written."""


@dataclass(frozen=True)
class Talk:
    """One finished transmission of one speaker."""

    speaker: str
    user_id: int | None
    channel_id: int
    started: float     # Unix time when the first packet with sound began
    duration: float    # audio seconds from the start of the first to the end of the last sound packet
    sound: float       # seconds of sound
    level_db: float    # average level of the sound packets (power average), dBFS


class HistoryEntry(NamedTuple):
    """One row as /history shows it."""

    started: float     # Unix time
    speaker: str
    duration: float    # seconds
    sound: float       # seconds
    level_db: float    # average level of the sound, dBFS


class HistoryRow(NamedTuple):
    """One row with all stored data, for `mumble-beacon --history`."""

    started: float     # Unix time
    speaker: str
    user_id: int | None
    channel: str
    duration: float    # seconds
    sound: float       # seconds
    level_db: float    # dBFS


def read_history(path: str | Path, limit: int | None = None) -> tuple[list[HistoryRow], int]:
    """Read the transmissions of a history file, newest first, without changing it.

    Returns the rows (at most `limit`, None = all) and the number of rows in the file.
    The file is opened read-only, so it is never created and can be read while the bot
    writes to it. Raises HistoryError if it is missing, unreadable, not a history file
    or made by a newer version.
    """
    path = Path(path)
    if not path.is_file():
        raise HistoryError(f"{path} does not exist")
    try:
        db = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
    except sqlite3.Error as e:
        raise HistoryError(f"cannot open {path}: {e}") from None
    try:
        version = db.execute("PRAGMA user_version").fetchone()[0]
        if version > SCHEMA_VERSION:
            raise HistoryError(f"{path} was made by a newer version of mumble-beacon "
                               f"(schema {version}, this version knows {SCHEMA_VERSION})")
        if version < 1:
            raise HistoryError(f"{path} is not a mumble-beacon history file")
        total = db.execute("SELECT COUNT(*) FROM transmissions").fetchone()[0]
        rows = db.execute(
            "SELECT started_unix, speaker, user_id, channel, duration, sound, level_db"
            " FROM transmissions ORDER BY started_unix DESC, id DESC LIMIT ?",
            (-1 if limit is None else limit,)).fetchall()
    except sqlite3.Error as e:
        raise HistoryError(f"cannot read {path}: {e}") from None
    finally:
        db.close()
    return [HistoryRow(*row) for row in rows], total


class _Open:
    """A speaker's transmission that has not ended yet."""

    def __init__(self, name: str, user_id: int | None, channel_id: int):
        self.name = name
        self.user_id = user_id
        self.channel_id = channel_id
        self.last_packet = 0.0          # time.monotonic() when the last packet arrived
        self.audio = 0.0                # audio seconds received so far (all packets)
        self.first_sound: float | None = None  # audio position where the first sound began
        self.first_sound_wall = 0.0     # Unix time when the first sound began
        self.last_sound = 0.0           # audio position where the last sound ended
        self.sound = 0.0
        self.energy = 0.0               # sum of power * seconds, for the average level

    def to_talk(self) -> Talk:
        return Talk(self.name, self.user_id, self.channel_id, self.first_sound_wall,
                    self.last_sound - self.first_sound, self.sound,
                    10 * math.log10(self.energy / self.sound))


class SpeakerTracker:
    """Track transmissions per speaker (by session id) from received voice packets.

    Thread-safe: on_audio() runs in the pymumble thread, poll() and flush() in the
    main thread. Times are passed in, so the logic can be tested without sleeping.
    """

    def __init__(self, hang_time: float, min_transmission: float, voice_level_db: float):
        self.hang_time = hang_time
        self.min_transmission = min_transmission
        self.voice_level_db = voice_level_db
        self._lock = threading.Lock()
        self._open: dict[int, _Open] = {}
        self._finished: list[Talk] = []  # ended when the speaker talked again; for poll()

    def on_audio(self, session: int, name: str, user_id: int | None, channel_id: int,
                 now: float, wall: float, duration: float, level_db: float) -> None:
        """A packet of `duration` seconds at `level_db` from a speaker arrived.

        now: time.monotonic(); wall: the same moment as Unix time.
        """
        with self._lock:
            talk = self._open.get(session)
            if talk is None or now - talk.last_packet >= self.hang_time:
                if talk is not None:
                    self._keep_finished(session, talk)
                talk = self._open[session] = _Open(name, user_id, channel_id)
            talk.last_packet = now
            talk.name, talk.user_id, talk.channel_id = name, user_id, channel_id
            begin = talk.audio
            talk.audio += duration
            if level_db >= self.voice_level_db:
                if talk.first_sound is None:
                    talk.first_sound = begin
                    talk.first_sound_wall = wall - duration  # the packet's audio began earlier
                talk.last_sound = talk.audio
                talk.sound += duration
                talk.energy += 10 ** (level_db / 10) * duration

    def poll(self, now: float) -> list[Talk]:
        """Transmissions that ended (hang_time without packets) and had enough sound."""
        with self._lock:
            ended = [s for s, talk in self._open.items() if now - talk.last_packet >= self.hang_time]
            return self._finish(ended)

    def flush(self) -> list[Talk]:
        """End all open transmissions now (on reconnect and stop); return those to keep."""
        with self._lock:
            return self._finish(list(self._open))

    def _finish(self, sessions: list[int]) -> list[Talk]:
        """Caller holds the lock."""
        talks = [self._open.pop(s) for s in sessions]
        finished, self._finished = self._finished, []
        return finished + [t.to_talk() for t in talks if self._long_enough(t)]

    def _keep_finished(self, session: int, talk: _Open) -> None:
        """A speaker started again after the end; keep the old transmission for poll()."""
        del self._open[session]
        if self._long_enough(talk):
            self._finished.append(talk.to_talk())

    def _long_enough(self, talk: _Open) -> bool:
        # `> 0` as well: with min_transmission = 0, only silent packets (a click) do not count
        return talk.sound > 0 and talk.sound >= self.min_transmission


class HistoryStore:
    """The SQLite history file. Use it only in the thread that created it.

    Creates the file and the table if they are missing. Raises HistoryError if the
    file cannot be opened or created, or was made by a newer version of the bot.
    """

    def __init__(self, path: str | Path, zone: tzinfo):
        self.path = Path(path)
        self.zone = zone
        self.created = not self.path.exists()
        try:
            self._db = sqlite3.connect(self.path)
        except sqlite3.Error as e:
            raise HistoryError(f"cannot open {self.path}: {e}") from None
        try:
            self._prepare()
        except sqlite3.Error as e:
            self._db.close()
            raise HistoryError(f"cannot use {self.path}: {e}") from None

    def _prepare(self) -> None:
        version = self._db.execute("PRAGMA user_version").fetchone()[0]
        if version > SCHEMA_VERSION:
            self._db.close()
            raise HistoryError(f"{self.path} was made by a newer version of mumble-beacon "
                               f"(schema {version}, this version knows {SCHEMA_VERSION})")
        with self._db:
            self._db.executescript(_SCHEMA)
            self._db.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")

    def add(self, talk: Talk, channel: str) -> None:
        """Write one transmission. Raises HistoryError (e.g. disk full, file read-only)."""
        started_at = datetime.fromtimestamp(talk.started, self.zone).isoformat(
            sep=" ", timespec="milliseconds")
        try:
            with self._db:
                self._db.execute(
                    "INSERT INTO transmissions (started_at, started_unix, speaker, user_id,"
                    " channel, duration, sound, level_db) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (started_at, round(talk.started, 3), talk.speaker, talk.user_id, channel,
                     round(talk.duration, 2), round(talk.sound, 2), round(talk.level_db, 1)))
        except sqlite3.Error as e:
            raise HistoryError(f"cannot write to {self.path}: {e}") from None

    def query(self, since: float, until: float) -> list[HistoryEntry]:
        """Transmissions that started between two Unix times, oldest first."""
        try:
            rows = self._db.execute(
                "SELECT started_unix, speaker, duration, sound, level_db FROM transmissions"
                " WHERE started_unix >= ? AND started_unix <= ? ORDER BY started_unix",
                (since, until)).fetchall()
        except sqlite3.Error as e:
            raise HistoryError(f"cannot read {self.path}: {e}") from None
        return [HistoryEntry(*row) for row in rows]

    def count(self) -> int:
        return self._db.execute("SELECT COUNT(*) FROM transmissions").fetchone()[0]

    def delete_before(self, before: float) -> int:
        """Delete transmissions that started before a Unix time; return how many."""
        try:
            with self._db:
                return self._db.execute(
                    "DELETE FROM transmissions WHERE started_unix < ?", (before,)).rowcount
        except sqlite3.Error as e:
            raise HistoryError(f"cannot delete old rows in {self.path}: {e}") from None

    def close(self) -> None:
        self._db.close()
