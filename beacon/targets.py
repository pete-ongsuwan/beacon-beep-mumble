"""Where the beep is sent.

A Target decides how the bot's audio reaches the configured channel(s).
The bot calls `reset()` after every (re)connection, `prepare()` before every beacon
beep (and, with the roger beep, to move back in roger-only and clock mode), and
`is_ready()` before a roger beep and before the startup chat message, which it sends
with `send_text()`.
A target logs why it is not ready; the bot logs that the beep was skipped.
A WhisperTarget's send_text() would send the text to every configured channel.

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
`config.MAX_CHANNELS`.

Roger beep and WhisperTarget: the bot only hears its own channel (and linked
channels), and a whisper setting applies to ALL audio the bot sends. A
WhisperTarget must therefore send only the beacon by whisper: remove the whisper
(`sound_output.remove_whisper()`) for the roger beep, and switch only when the
sound buffer is empty. For several channels with roger beeps, one bot per channel
(one service instance each) or linked channels need no code change.
"""

from __future__ import annotations

import logging
import threading
from abc import ABC, abstractmethod

from .compat import MumbleClient
from .waiting import wait_until

log = logging.getLogger(__name__)

ROOT_CHANNEL_ID = 0
ROOT_CHANNEL_SPECS = ("", "/")


class ChannelNotFound(Exception):
    """The configured channel does not exist on the server (yet)."""


def resolve_channel(mumble: MumbleClient, spec: str) -> dict:
    """Find a channel by config spec and return pymumble's channel object.

    - ""  or "/"            -> root channel
    - "Beacon"              -> first channel with this name, anywhere in the tree
    - "Ops/Radio/Beacon"    -> exact path from the root channel

    Raises ChannelNotFound if there is no such channel.
    """
    spec = spec.strip()
    try:
        if spec in ROOT_CHANNEL_SPECS:
            return mumble.channels[ROOT_CHANNEL_ID]
        if "/" in spec:
            parts = [p for p in spec.strip("/").split("/") if p]
            return mumble.channels.find_by_tree(parts)
        return mumble.channels.find_by_name(spec)
    # pymumble raises UnknownChannelError; it is not imported here (needs libopus),
    # so catch broadly. A missing root channel raises KeyError.
    except Exception as e:
        raise ChannelNotFound(f"channel {spec!r} not found on the server") from e


def current_channel_id(mumble: MumbleClient) -> int | None:
    """Channel the bot is in, or None while the server has not sent the bot's user yet."""
    me = mumble.users.myself
    if me is None:
        return None
    return me.get("channel_id", ROOT_CHANNEL_ID)


class Target(ABC):
    """Where the bot's audio goes; see the module docstring for the contract."""

    def reset(self, mumble: MumbleClient) -> None:
        """Called after each (re)connection, before the first prepare()."""

    @abstractmethod
    def prepare(self, mumble: MumbleClient) -> bool:
        """Make sure the next audio reaches the target. Return False if it cannot.

        Log the reason before returning False.
        """

    @abstractmethod
    def is_ready(self, mumble: MumbleClient) -> bool:
        """True if audio sent now reaches the target. Changes nothing and logs nothing."""

    @abstractmethod
    def send_text(self, mumble: MumbleClient, html: str) -> bool:
        """Send a chat message (HTML) to the target channel(s). Return False if it cannot.

        Log the reason before returning False. pymumble errors (e.g. text too
        long) are raised to the caller.
        """

    @abstractmethod
    def describe(self) -> str:
        """Short text for log messages, e.g. "channel 'Beacon'"."""


class ChannelTarget(Target):
    """Join one channel and speak in it normally.

    channel: the config spec (see resolve_channel()).
    move_timeout: seconds to wait for the server to confirm a channel move.
    stop_event: ends that wait at once when set (the bot passes its own).
    """

    def __init__(self, channel: str, move_timeout: float = 5.0,
                 stop_event: threading.Event | None = None):
        self.channel = channel
        self.move_timeout = move_timeout
        self.stop_event = stop_event or threading.Event()

    def describe(self) -> str:
        return f"channel {self.channel!r}"

    def reset(self, mumble: MumbleClient) -> None:
        # Join at once after connecting, so that listeners see the bot in the channel.
        self.prepare(mumble)

    def is_ready(self, mumble: MumbleClient) -> bool:
        try:
            channel = resolve_channel(mumble, self.channel)
        except ChannelNotFound:
            return False
        return current_channel_id(mumble) == channel["channel_id"]

    def prepare(self, mumble: MumbleClient) -> bool:
        try:
            channel = resolve_channel(mumble, self.channel)
        except ChannelNotFound as e:
            log.warning("%s", e)
            return False

        target_id = channel["channel_id"]
        if current_channel_id(mumble) == target_id:
            return True

        log.info("joining %s (id %s)", self.describe(), target_id)
        channel.move_in()
        return self._wait_for_move(mumble, target_id)

    def send_text(self, mumble: MumbleClient, html: str) -> bool:
        # Only users in this channel see it (not subchannels or linked channels).
        try:
            channel = resolve_channel(mumble, self.channel)
        except ChannelNotFound as e:
            log.warning("%s", e)
            return False
        channel.send_text_message(html)
        return True

    def _wait_for_move(self, mumble: MumbleClient, target_id: int) -> bool:
        """Wait until the server confirms the move, so the beep goes to the right channel."""
        if wait_until(lambda: current_channel_id(mumble) == target_id,
                      self.move_timeout, self.stop_event):
            return True
        if not self.stop_event.is_set():
            log.warning("could not join %s within %.0f s (check the Enter permission)",
                        self.describe(), self.move_timeout)
        return False


def create_target(channels: list[str], stop_event: threading.Event | None = None) -> Target:
    """The Target for the configured `[beacon] channels`.

    Raises NotImplementedError for more than one channel (config.py rejects that first).
    """
    if len(channels) == 1:
        return ChannelTarget(channels[0], stop_event=stop_event)
    # Several channels: add WhisperTarget here (see module docstring).
    raise NotImplementedError("sending to several channels is not supported yet")
