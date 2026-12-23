"""Chat commands: the bot answers messages such as /version or /history 30 ([chat]).

Only parsing and reply texts; bot.py receives the messages and sends the replies.
To add a command, write a function that takes a BotStatus and the argument (None if
the command was sent without one), and add it to COMMANDS.
Replies are shown as HTML by the Mumble client (Qt rich text): use LINE_BREAK for a
new line. Other HTML only in /history (a table, user names in <b>); escape user names
with html.escape().
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass
from datetime import datetime, tzinfo
from typing import Callable, NamedTuple

from .history import HistoryEntry

# Much longer than any command with its HTML. Everybody can send chat messages, and
# the regular expressions below would take very long for a huge one.
MAX_MESSAGE_LENGTH = 1000

LINE_BREAK = "<br/>"  # the client ignores "\n" in HTML

# "/name" or "/name argument" (one word)
_COMMAND = re.compile(r"/([a-zA-Z]+)(?:\s+(\S+))?")
_HTML_TAG = re.compile(r"<[^>]*>")


HISTORY_DEFAULT_MINUTES = 10
HISTORY_MAX_MINUTES = 60
HISTORY_MAX_LINES = 30  # rows shown by /history (the newest); keeps the reply short
# Stop adding rows before the reply gets this long: the server refuses longer messages
# (textmessagelength, 5000 by default), and long user names make rows longer.
HISTORY_MAX_REPLY = 4500
_MINUTES = re.compile(r"[0-9]{1,2}")

# Unix times `since`, `until` -> transmissions that started in between, oldest first
HistoryLookup = Callable[[float, float], list[HistoryEntry]]


@dataclass(frozen=True)
class BotStatus:
    """What the replies need to know about the bot. Times are Unix timestamps."""

    version: str                # e.g. "mumble-beacon 0.4.0"
    now: float
    zone: tzinfo
    next_beacon: float | None   # None: no periodic beacon
    running: float              # seconds since the bot started
    connected: float            # seconds since the last (re)connection
    commands: tuple[str, ...] | None = None  # commands this bot answers; None = all
    received: float | None = None  # when the command was received; None = now
    history: HistoryLookup | None = None  # None: voice history not available


class ParsedCommand(NamedTuple):
    name: str                   # lower case, without "/"
    argument: str | None = None


def parse_command(message: str) -> ParsedCommand | None:
    """The command (and its one argument, if any) in a chat message, or None.

    The whole message must be one command; HTML tags and spaces around it are ignored.
    """
    if len(message) > MAX_MESSAGE_LENGTH:
        return None
    text = html.unescape(_HTML_TAG.sub("", message)).strip()
    match = _COMMAND.fullmatch(text)
    if match is None:
        return None
    return ParsedCommand(match[1].lower(), match[2])


def accepts(command: ParsedCommand, available: tuple[str, ...]) -> bool:
    """True if the bot answers this command: known, available, and an argument only
    for a command that takes one."""
    if command.name not in available:
        return False
    return command.argument is None or COMMANDS[command.name].argument is not None


def format_time(timestamp: float, zone: tzinfo) -> str:
    """Date and time, e.g. "2026-12-19 14:05:09 +07" (PHP format "Y-m-d H:i:s T")."""
    return datetime.fromtimestamp(timestamp, zone).strftime("%Y-%m-%d %H:%M:%S %Z")


def format_duration(seconds: float) -> str:
    """E.g. "02:03:04" or "5 d 02:03:04"."""
    minutes, secs = divmod(int(seconds), 60)
    hours, minutes = divmod(minutes, 60)
    days, hours = divmod(hours, 24)
    clock = f"{hours:02}:{minutes:02}:{secs:02}"
    return f"{days} d {clock}" if days else clock


def _clock(timestamp: float, zone: tzinfo) -> str:
    return datetime.fromtimestamp(timestamp, zone).strftime("%H:%M:%S")


def _date(status: BotStatus, _argument: str | None) -> str:
    return format_time(status.now, status.zone)


def _help(status: BotStatus, _argument: str | None) -> str:
    available = status.commands if status.commands is not None else tuple(COMMANDS)
    lines = []
    for name, command in COMMANDS.items():
        if name in available:
            usage = f"/{name} {command.argument}" if command.argument else f"/{name}"
            lines.append(f"{usage} - {command.about}")
    return LINE_BREAK.join(["Commands:", *lines])


def _history(status: BotStatus, argument: str | None) -> str:
    if argument is None:
        minutes = HISTORY_DEFAULT_MINUTES
    elif _MINUTES.fullmatch(argument) and 1 <= int(argument) <= HISTORY_MAX_MINUTES:
        minutes = int(argument)
    else:
        return (f"Usage: /history [minutes], 1-{HISTORY_MAX_MINUTES} "
                f"(default {HISTORY_DEFAULT_MINUTES})")
    if status.history is None:
        return "Voice history is not available (see the log of the bot)"
    until = status.received if status.received is not None else status.now
    since = until - minutes * 60
    entries = status.history(since, until)
    span = f"{_clock(since, status.zone)} - {_clock(until, status.zone)}"
    if not entries:
        return f"No voice in the last {minutes} min ({span})"
    count = f"{len(entries)} transmission{'' if len(entries) == 1 else 's'}"
    footer = (f"{count}, {sum(e.duration for e in entries):.1f} s in total, "
              f"{sum(e.sound for e in entries):.1f} s of sound")
    head = (f"Voice history, last {minutes} min ({span}):"
            '<table border="1" cellspacing="0" cellpadding="3">'
            "<tr><th>Time</th><th>Speaker</th><th>Duration</th><th>Sound</th><th>dBFS</th></tr>")
    # room for the end of the table and the footer, with a "(N older not shown)" line
    budget = HISTORY_MAX_REPLY - len(head) - len(footer) - 60
    rows: list[str] = []
    for entry in entries[::-1][:HISTORY_MAX_LINES]:   # newest first
        row = _history_row(entry, status.zone)
        if len(row) > budget:
            break
        budget -= len(row)
        rows.append(row)
    lines = []
    hidden = len(entries) - len(rows)
    if hidden > 0:
        lines.append(f"({hidden} older not shown)")
    lines.append(footer)
    # no line break after the table: the text after it starts a new line anyway
    return head + "".join(rows) + "</table>" + LINE_BREAK.join(lines)


def _history_row(entry: HistoryEntry, zone: tzinfo) -> str:
    return (f"<tr><td>{_clock(entry.started, zone)}</td>"
            f"<td><b>{html.escape(entry.speaker)}</b></td>"
            f'<td align="right">{entry.duration:.1f} s</td>'
            f'<td align="right">{entry.sound:.1f} s</td>'
            f'<td align="right">{entry.level_db:.1f}</td></tr>')


def _status(status: BotStatus, _argument: str | None) -> str:
    if status.next_beacon is None:
        beacon = "off"
    else:  # rounded: the planned time can be some milliseconds before the full second
        beacon = format_time(round(status.next_beacon), status.zone)
    return (f"Next beacon: {beacon} | running for {format_duration(status.running)} | "
            f"connected for {format_duration(status.connected)}")


def _version(status: BotStatus, _argument: str | None) -> str:
    return status.version


class Command(NamedTuple):
    about: str                                     # text for /help
    reply: Callable[[BotStatus, str | None], str]  # makes the reply
    argument: str | None = None                    # e.g. "[min]"; None = takes no argument


# Command name (lower case) -> Command, in /help order
COMMANDS: dict[str, Command] = {
    "date": Command("date and time", _date),
    "help": Command("this list", _help),
    "history": Command(f"who talked in the last min minutes (default "
                       f"{HISTORY_DEFAULT_MINUTES}, max {HISTORY_MAX_MINUTES})",
                       _history, "[min]"),
    "status": Command("next beacon and uptime", _status),
    "version": Command("version of the bot", _version),
}
HISTORY_COMMAND = "history"  # only available with [history] enabled


def reply_text(command: str, status: BotStatus, argument: str | None = None) -> str:
    """The reply to a command. `command` must be a key of COMMANDS."""
    return COMMANDS[command].reply(status, argument)
