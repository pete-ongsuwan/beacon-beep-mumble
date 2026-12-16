"""Where the beep is sent.

A Target decides how the bot's audio reaches the configured channel(s).
The bot calls `reset()` after every (re)connection and `prepare()` before every beep.

Extension point for several channels on the same server
-------------------------------------------------------
A Mumble user can only be in one channel, and normal speech goes to that channel.
To reach several channels at once, add a `WhisperTarget` that:
  - in prepare(): resolves all channel ids with `resolve_channel()` and, when the
    ids changed or after reset(), calls
    `mumble.sound_output.set_whisper(ids, channel=True)`
    (pymumble creates a new sound_output after each reconnect, so the whisper
    setting must be sent again after reset()),
  - optionally moves the bot to a "home" channel first.
Then return it from `create_target()` when len(channels) > 1 and raise
`config.MAX_CHANNELS`. Nothing else has to change.
"""

from __future__ import annotations

import logging
import threading
import time
from abc import ABC, abstractmethod
from typing import Any

log = logging.getLogger(__name__)


class ChannelNotFound(Exception):
    pass


def resolve_channel(mumble: Any, spec: str) -> dict:
    """Find a channel by config spec.

    - ""  or "/"            -> root channel
    - "Beacon"              -> first channel with this name, anywhere in the tree
    - "Ops/Radio/Beacon"    -> exact path from the root channel
    """
    spec = spec.strip()
    if spec in ("", "/"):
        return mumble.channels[0]
    try:
        if "/" in spec:
            parts = [p for p in spec.strip("/").split("/") if p]
            return mumble.channels.find_by_tree(parts)
        return mumble.channels.find_by_name(spec)
    except Exception as e:  # pymumble raises UnknownChannelError
        raise ChannelNotFound(f"channel {spec!r} not found on the server") from e


def current_channel_id(mumble: Any) -> int | None:
    me = mumble.users.myself
    if me is None:
        return None
    return me.get("channel_id", 0)  # field is left out by the server for the root channel


class Target(ABC):
    def __init__(self, channels: list[str]):
        self.channels = list(channels)

    def reset(self, mumble: Any) -> None:
        """Called after each (re)connection, before the first prepare()."""

    @abstractmethod
    def prepare(self, mumble: Any) -> bool:
        """Make sure the next audio reaches the target. Return False to skip this beep."""

    @abstractmethod
    def describe(self) -> str:
        ...


class ChannelTarget(Target):
    """Join one channel and speak in it normally."""

    def __init__(self, channel: str, move_timeout: float = 5.0,
                 stop_event: threading.Event | None = None):
        super().__init__([channel])
        self.channel = channel
        self.move_timeout = move_timeout
        self.stop_event = stop_event or threading.Event()

    def describe(self) -> str:
        return f"channel {self.channel!r}"

    def reset(self, mumble: Any) -> None:
        self.prepare(mumble)

    def prepare(self, mumble: Any) -> bool:
        try:
            channel = resolve_channel(mumble, self.channel)
        except ChannelNotFound as e:
            log.warning("%s; beep skipped", e)
            return False

        target_id = channel["channel_id"]
        if current_channel_id(mumble) == target_id:
            return True

        log.info("joining %s (id %s)", self.describe(), target_id)
        channel.move_in()

        # Wait until the server confirms the move, so the beep goes to the right channel.
        deadline = time.monotonic() + self.move_timeout
        while time.monotonic() < deadline:
            if current_channel_id(mumble) == target_id:
                return True
            if self.stop_event.wait(0.1):
                return False
        log.warning("could not join %s within %.0f s (check the Enter permission); "
                    "beep skipped", self.describe(), self.move_timeout)
        return False


def create_target(channels: list[str], stop_event: threading.Event | None = None) -> Target:
    if len(channels) == 1:
        return ChannelTarget(channels[0], stop_event=stop_event)
    # Several channels: add WhisperTarget here (see module docstring).
    raise NotImplementedError("sending to several channels is not supported yet")
