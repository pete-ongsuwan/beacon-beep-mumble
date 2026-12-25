"""Text output of `mumble-beacon --history`: the voice history as a markdown table.

Pure functions (no database, no clock), so they can be tested directly. The column
names and number formats are the same as in the /history chat reply (chat.py); the
command line also shows the date, the user id and the channel.
"""

from __future__ import annotations

import re
from datetime import datetime, tzinfo
from typing import Sequence

from .history import HistoryRow

# (title, right-aligned)
COLUMNS = (("Time", False), ("Speaker", False), ("User ID", True), ("Channel", False),
           ("Duration", True), ("Sound", True), ("dBFS", True))


def history_table(rows: Sequence[HistoryRow], zone: tzinfo) -> str:
    """A markdown table with one line per row, in the given order; columns padded."""
    cells = [[title for title, _ in COLUMNS]] + [_cells(row, zone) for row in rows]
    widths = [max(len(line[i]) for line in cells) for i in range(len(COLUMNS))]
    # "| x |" is the cell width + 2; a ":" at the end of the rule aligns right
    rule = ["-" * (w + 1) + ":" if right else "-" * (w + 2)
            for w, (_, right) in zip(widths, COLUMNS)]
    lines = [_line(cells[0], widths), "|" + "|".join(rule) + "|"]
    lines += [_line(line, widths) for line in cells[1:]]
    return "\n".join(lines)


def history_summary(rows: Sequence[HistoryRow], total: int) -> str:
    """E.g. "2 transmissions, 3.0 s in total, 1.2 s of sound", or "50 of 812 ...shown"."""
    if len(rows) < total:
        count = f"{len(rows)} of {total} transmissions shown"
    else:
        count = f"{total} transmission{'' if total == 1 else 's'}"
    return (f"{count}, {sum(r.duration for r in rows):.1f} s in total, "
            f"{sum(r.sound for r in rows):.1f} s of sound")


def _cells(row: HistoryRow, zone: tzinfo) -> list[str]:
    return [datetime.fromtimestamp(row.started, zone).strftime("%Y-%m-%d %H:%M:%S"),
            _text(row.speaker),
            "" if row.user_id is None else str(row.user_id),
            _text(row.channel),
            f"{row.duration:.1f} s",
            f"{row.sound:.1f} s",
            f"{row.level_db:.1f}"]


def _text(value: str) -> str:
    """A name as one table cell: "|" would end the cell, a line break the row."""
    value = value.replace("\\", "\\\\").replace("|", "\\|")
    return re.sub(r"[\r\n]+", " ", value)


def _line(cells: list[str], widths: list[int]) -> str:
    padded = [c.rjust(w) if right else c.ljust(w)
              for c, w, (_, right) in zip(cells, widths, COLUMNS)]
    return "| " + " | ".join(padded) + " |"
