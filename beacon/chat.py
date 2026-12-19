"""Chat commands: the bot answers messages such as /version or /date ([chat]).

Only parsing and reply texts; bot.py receives the messages and sends the replies.
To add a command, write a function that takes a BotStatus and add it to COMMANDS.
Replies are shown as HTML by the Mumble client: use LINE_BREAK for a new line, and no
other < > &.
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass
from datetime import datetime, tzinfo
from typing import Callable

# Much longer than any command with its HTML. Everybody can send chat messages, and
# the regular expressions below would take very long for a huge one.
MAX_MESSAGE_LENGTH = 1000

LINE_BREAK = "<br/>"  # the client ignores "\n" in HTML

_COMMAND = re.compile(r"/[a-zA-Z]+")
_HTML_TAG = re.compile(r"<[^>]*>")


@dataclass(frozen=True)
class BotStatus:
    """What the replies need to know about the bot. Times are Unix timestamps."""

    version: str                # e.g. "mumble-beacon 0.3.0"
    now: float
    zone: tzinfo
    next_beacon: float | None   # None: no periodic beacon
    running: float              # seconds since the bot started
    connected: float            # seconds since the last (re)connection


def parse_command(message: str) -> str | None:
    """The command in a chat message in lower case without "/", or None.

    The whole message must be one command; HTML tags and spaces around it are ignored.
    """
    if len(message) > MAX_MESSAGE_LENGTH:
        return None
    text = html.unescape(_HTML_TAG.sub("", message)).strip()
    return text[1:].lower() if _COMMAND.fullmatch(text) else None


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


def _date(status: BotStatus) -> str:
    return format_time(status.now, status.zone)


def _help(_status: BotStatus) -> str:
    lines = [f"/{name} - {about}" for name, (about, _reply) in COMMANDS.items()]
    return LINE_BREAK.join(["Commands:", *lines])


def _status(status: BotStatus) -> str:
    if status.next_beacon is None:
        beacon = "off"
    else:  # rounded: the planned time can be some milliseconds before the full second
        beacon = format_time(round(status.next_beacon), status.zone)
    return (f"Next beacon: {beacon} | running for {format_duration(status.running)} | "
            f"connected for {format_duration(status.connected)}")


def _version(status: BotStatus) -> str:
    return status.version


# Command name (lower case) -> text for /help, function that makes the reply
COMMANDS: dict[str, tuple[str, Callable[[BotStatus], str]]] = {
    "date": ("date and time", _date),
    "help": ("this list", _help),
    "status": ("next beacon and uptime", _status),
    "version": ("version of the bot", _version),
}


def reply_text(command: str, status: BotStatus) -> str:
    """The reply to a command. `command` must be a key of COMMANDS."""
    _about, reply = COMMANDS[command]
    return reply(status)
