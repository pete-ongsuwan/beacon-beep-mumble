"""The beacon bot: keeps a Mumble connection and sends the beep on a fixed schedule.

The schedule is an interval, or fixed minutes of every hour (clock mode, schedule.py).

Optionally it also listens to the channel and sends a roger beep when a
transmission ends (see roger.py), records who talked in an SQLite file (see
history.py), and answers chat commands (see chat.py).

Threads: pymumble runs its own (daemon) thread for the socket, the audio sending
and the callbacks. The main thread runs BeaconBot._loop(), which only polls the
connection state; it never blocks in pymumble while disconnected, so a stop
request (SIGTERM) is handled within a second. Only the main thread sends audio
(beacon and roger beep), the chat messages and chat replies, and only the main
thread uses the history file. The sound callback of the pymumble thread only records
the time and level of each received packet, the chat callback only queues the
command, and the user callbacks only note when a user entered the channel.
"""

from __future__ import annotations

import html
import logging
import threading
import time
from collections import deque
from dataclasses import asdict, dataclass
from datetime import datetime
from typing import Any, Callable

from . import __version__, compat
from .chat import COMMANDS, HISTORY_COMMAND, BotStatus, accepts, parse_command, reply_text
from .compat import MumbleClient
from .config import VALID_PACKET_MS, Config, ToneConfig
from .exit_codes import EXIT_FAILURE, EXIT_OK
from .history import HistoryEntry, HistoryError, HistoryStore, SpeakerTracker, Talk
from .roger import RogerMonitor, pcm_level_db
from .schedule import load_time_zone, next_clock_time
from .targets import ROOT_CHANNEL_ID, Target, create_target, current_channel_id
from .tone import make_beep, pcm_duration
from .waiting import wait_until

log = logging.getLogger(__name__)

NOT_CONNECTED_WARN_EVERY = 60.0  # seconds between "still not connected" warnings
CONNECT_TIMEOUT = 30.0           # --once and --register give up after this long
MAX_SLEEP = 1.0                  # longest sleep of the main loop between checks
ROGER_POLL = 0.05                # longest sleep while listening for the roger beep
DISCONNECTED_POLL = 0.5          # main loop sleep while not connected
REGISTER_CONFIRM_TIMEOUT = 5.0   # wait for the server to confirm a registration
BEACON_WAIT_FOR_ROGER = 2.0      # a due beacon waits this long for a playing roger beep
CHANNEL_CHECK_EVERY = 30.0       # how often to check the bot's channel for the roger beep
ANNOUNCE_RETRY = 1.0             # startup message: check again while the bot is not in its channel
CHAT_POLL = 0.2                  # longest sleep while listening for chat commands
CHAT_REPLY_DELAY = 1.0           # before each chat reply, also between two replies
MAX_WAITING_COMMANDS = 5         # more chat commands are dropped while these wait
CALLBACK_POLL = 0.1              # connected, waiting for the CONNECTED callback to run
READY_POLL = 0.2                 # --register: polling for login and registration
SEND_POLL = 0.05                 # --once: polling the sound buffer
SEND_TIMEOUT_MARGIN = 5.0        # --once: extra time to send the beep, on top of its length
SOCKET_FLUSH_DELAY = 0.5         # --once: let the last packet leave the socket before closing
CLOCK_TOLERANCE = 0.1            # clock mode: follow the system clock when it is off by more
HISTORY_CLEANUP_EVERY = 86400.0  # delete history rows older than [history] keep_days this often

wall_clock = time.time           # its own name, so that tests can set the time of day

VERSION_TEXT = f"mumble-beacon {__version__}"


@dataclass(frozen=True)
class _ReceivedCommand:
    """A chat command that waits for its reply."""

    command: str
    argument: str | None
    sender: str
    received: float        # time.monotonic()
    received_wall: float   # the same moment as Unix time (window of /history)
    channel_id: int | None  # reply to this channel, or ...
    session: int | None     # ... privately to this user


class BeaconBot:
    """Keep one Mumble connection and send the beacon (and roger) beep to the target.

    `cfg` must be a validated Config (from config.load_config/parse_config).
    `mumble_factory` creates the pymumble client; the default builds a real
    `pymumble_py3.Mumble`, tests pass a fake. Creating the bot generates the beep
    audio and the target but does not connect: run() and register() do.
    """

    def __init__(self, cfg: Config,
                 mumble_factory: Callable[[Config], MumbleClient] | None = None):
        self.cfg = cfg
        self.stop_event = threading.Event()
        self.beep = make_beep(**asdict(cfg.tone))
        self.roger_beep = make_beep(**asdict(cfg.roger_tone))
        self.target: Target = create_target(cfg.beacon.channels, stop_event=self.stop_event)
        self.mumble: MumbleClient = None
        self._factory = mumble_factory or _create_pymumble

        # Set by run(): the roger monitor only exists while listening (not in --once).
        self.roger: RogerMonitor | None = None
        self._beacon_on = cfg.beacon_enabled()
        self._clock_minutes: list[int] = cfg.beacon.clock_mode or []  # empty: interval mode
        self._zone = load_time_zone(cfg.beacon.time_zone)
        # Set by run(): the voice history only exists while listening (not in --once).
        self.tracker: SpeakerTracker | None = None
        self.history: HistoryStore | None = None   # None also if the file cannot be used
        self._history_error_logged = False
        self._next_history_cleanup = 0.0
        # Set by run(): chat commands are not answered in --once and --register.
        self._chat_on = False
        self._available_commands = tuple(name for name in COMMANDS
                                         if name != HISTORY_COMMAND or cfg.history.enabled)
        self._commands: deque[_ReceivedCommand] = deque()  # filled by the chat callback
        self._last_reply = float("-inf")
        self._started = self._connected_since = time.monotonic()
        self._ignored_users = {name.strip().casefold() for name in cfg.roger.ignore_users}
        self._sound_error_logged = False

        # Number of CONNECTED callbacks (written by the pymumble thread). The main
        # loop compares it with _seen_connections to notice every (re)connection.
        self._connections = 0
        self._seen_connections = 0
        # Main loop state
        self._connection_ready = False               # set up for the current connection
        self._next_beep: float | None = None         # None: no beacon scheduled
        # Clock mode: the time of day (wall_clock) of the next and the last beacon.
        # _next_beep is the same moment as _next_clock_beep in time.monotonic().
        self._next_clock_beep = 0.0
        self._last_clock_beep = 0.0
        self._next_channel_check = 0.0
        self._announce_pending = False               # startup chat message not sent yet
        self._announce_at: float | None = None       # when to send it (None: not scheduled)
        # [chat] announce_when_login: time.monotonic() when a user last entered the
        # channel (written by the pymumble thread) and the last entry already announced.
        self._announce_logins = False
        self._user_entered: float | None = None
        self._entry_handled: float | None = None
        self._disconnected_since: float | None = None
        self._last_not_connected_warning = 0.0

    # ------------------------------------------------------------------ public

    def stop(self) -> None:
        """Ask run() or register() to end. Thread-safe; safe to call from a signal handler."""
        self.stop_event.set()

    def run(self, once: bool = False) -> int:
        """Connect and run until stop() is called; always disconnects before returning.

        once=True: send one beep after connecting, wait until it is sent, then return.
        The roger beep, clock mode, the startup chat message and chat commands are not
        active with once=True.

        Returns EXIT_OK after stop() or a successful --once beep, and EXIT_FAILURE
        when the pymumble thread dies (e.g. login rejected), or with once=True when
        no connection is made within CONNECT_TIMEOUT or the beep cannot be sent.
        """
        self._beacon_on = once or self.cfg.beacon_enabled()
        self._announce_pending = not once  # once per run, not after each reconnect
        if once:
            self._clock_minutes = []  # beep now, not at the next listed minute
        if self.cfg.roger.enabled and not once:
            self.roger = RogerMonitor(self.cfg.roger.hang_time,
                                      self.cfg.roger.min_transmission,
                                      self.cfg.roger.voice_level_db)
        if self.cfg.history.enabled and not once:
            self.tracker = SpeakerTracker(self.cfg.roger.hang_time,
                                          self.cfg.roger.min_transmission,
                                          self.cfg.roger.voice_level_db)
            self._open_history()
        self._chat_on = self.cfg.chat.command_enabled and not once
        self._announce_logins = (self.cfg.chat.announce_when_login and not once
                                 and bool(self.cfg.chat.announcement))
        self._started = time.monotonic()
        self._connect()
        self._log_start()
        try:
            return self._loop(once)
        finally:
            self._disconnect()
            self._close_history()

    def register(self, timeout: float = CONNECT_TIMEOUT) -> int:
        """Connect, register the bot's user name and certificate on the server, disconnect.

        Returns EXIT_OK if the bot is registered (also if it already was), and
        EXIT_FAILURE if it is not connected within `timeout` seconds or the server
        does not confirm the registration (missing 'Register self' permission).
        """
        self._connect()
        try:
            return self._register(timeout)
        finally:
            self._disconnect()

    # ------------------------------------------------------------------ connection

    def _connect(self) -> None:
        log.info("%s", VERSION_TEXT)
        log.info("connecting to %s as %r", self._server_address(), self.cfg.server.username)
        m = self._factory(self.cfg)
        m.set_application_string(VERSION_TEXT)
        m.set_codec_profile(self.cfg.audio.codec_profile)
        if self.roger is not None or self.tracker is not None:
            # Callback first: without one, pymumble keeps every decoded packet in a
            # queue that nobody reads.
            m.callbacks.set_callback(compat.CLBK_SOUND_RECEIVED, self._on_sound_received)
            m.set_receive_sound(True)
        else:
            m.set_receive_sound(False)  # no Opus decoding of other users' audio
        if self._chat_on:
            m.callbacks.set_callback(compat.CLBK_TEXT_RECEIVED, self._on_text_received)
        if self._announce_logins:
            m.callbacks.set_callback(compat.CLBK_USER_CREATED, self._on_user_created)
            m.callbacks.set_callback(compat.CLBK_USER_UPDATED, self._on_user_updated)
        m.callbacks.set_callback(compat.CLBK_CONNECTED, self._on_connected)
        m.callbacks.set_callback(compat.CLBK_DISCONNECTED, self._on_disconnected)
        m.callbacks.set_callback(compat.CLBK_PERMISSION_DENIED, self._on_permission_denied)
        m.daemon = True  # do not keep the process alive after the main thread ends
        m.start()
        self.mumble = m

    def _disconnect(self) -> None:
        if self.mumble is None:
            return
        # Mark the end first: closing the socket makes pymumble call the DISCONNECTED
        # callback, which must not log a "disconnected from the server" warning.
        self.stop_event.set()
        try:
            self.mumble.stop()
        except Exception:  # no socket yet, already closed, ...
            pass

    def _on_connected(self) -> None:  # pymumble thread
        self._connections += 1

    def _on_disconnected(self) -> None:  # pymumble thread
        if not self.stop_event.is_set():
            log.warning("disconnected from the server; reconnecting every %.0f s",
                        self.cfg.server.reconnect_delay)

    # `denial` is a pymumble_pb2.PermissionDenied message.
    def _on_permission_denied(self, denial: Any) -> None:  # pymumble thread
        """pymumble only logs a refused action at debug level; make it a warning."""
        try:
            log.warning("the server refused an action: %s", describe_denial(self.mumble, denial))
        except Exception:  # an error here must not end the pymumble thread
            log.warning("the server refused an action (details unreadable)")

    # `chunk` is a pymumble SoundChunk (.pcm, .duration, .target); Any because
    # pymumble cannot be imported for type hints (see compat.MumbleClient).
    def _on_sound_received(self, user: dict, chunk: Any) -> None:  # pymumble thread
        """Called for every received voice packet while listening."""
        try:
            if not self._counts_as_speech(user, chunk):
                return
            now, level = time.monotonic(), pcm_level_db(chunk.pcm)
            name = user.get("name", "?")
            if self.roger is not None:
                self.roger.on_audio(name, now, chunk.duration, level)
            if self.tracker is not None:
                self.tracker.on_audio(user.get("session", 0), name, user.get("user_id"),
                                      user.get("channel_id", ROOT_CHANNEL_ID), now,
                                      wall_clock(), chunk.duration, level)
        except Exception:  # an error here must not end the pymumble thread
            if not self._sound_error_logged:
                self._sound_error_logged = True
                log.exception("error while handling received audio (logged only once)")

    def _counts_as_speech(self, user: dict, chunk: Any) -> bool:
        """True if this packet is normal speech for the roger beep and the history."""
        if chunk.target != compat.AUDIO_TARGET_NORMAL:
            return False  # whisper or shout, not speech in the channel
        if user.get("name", "").casefold() in self._ignored_users:
            return False
        if self.cfg.roger.link_channel:
            # The server only sends normal speech from our channel and linked channels.
            return True
        return user.get("channel_id", ROOT_CHANNEL_ID) == current_channel_id(self.mumble)

    # `message` is a Mumble TextMessage (protobuf). pymumble starts a new thread for each
    # message, so an error here ends only that thread (and is logged by __main__).
    def _on_text_received(self, message: Any) -> None:
        """Queue a chat command for the main loop; ignore every other message."""
        command = parse_command(message.message)
        if command is None or not accepts(command, self._available_commands):
            return  # normal chat, or a command for another bot
        sender = self.mumble.users.get(message.actor)
        if sender is None or message.actor == self.mumble.users.myself_session:
            return
        channel_id = session = None
        if message.channel_id or message.tree_id:
            channel_id = current_channel_id(self.mumble)
            if channel_id not in (*message.channel_id, *message.tree_id):
                return  # sent to another channel
        else:
            session = message.actor  # private message: reply privately
        if len(self._commands) >= MAX_WAITING_COMMANDS:
            log.debug("too many chat commands; /%s dropped", command.name)
            return
        self._commands.append(_ReceivedCommand(command.name, command.argument,
                                               sender.get("name", "?"), time.monotonic(),
                                               wall_clock(), channel_id, session))

    # `user` is a pymumble User (a dict), `actions` the changed fields.
    def _on_user_created(self, user: dict) -> None:  # pymumble thread
        """A user connected to the server (also called for each user while logging in)."""
        try:
            self._note_user_entry(user, user.get("channel_id", ROOT_CHANNEL_ID))
        except Exception:  # an error here must not end the pymumble thread
            log.exception("error while handling a new user")

    def _on_user_updated(self, user: dict, actions: dict) -> None:  # pymumble thread
        """A user changed; only a move to another channel matters here."""
        try:
            if "channel_id" in actions:
                self._note_user_entry(user, actions["channel_id"])
        except Exception:  # an error here must not end the pymumble thread
            log.exception("error while handling a user update")

    def _note_user_entry(self, user: dict, channel_id: int) -> None:
        """[chat] announce_when_login: remember when a user entered the bot's channel."""
        # While logging in, pymumble creates all users that are already on the server
        # before the connection counts as connected: they did not just enter.
        if not self._is_connected():
            return
        if user.get("session") == self.mumble.users.myself_session:
            return
        if user.get("name", "").casefold() in self._ignored_users:
            return
        if channel_id == current_channel_id(self.mumble):
            self._user_entered = time.monotonic()

    def _server_address(self) -> str:
        return f"{self.cfg.server.host}:{self.cfg.server.port}"

    def _is_connected(self) -> bool:
        # `connected` is created by the pymumble thread, so it may not exist yet
        state = getattr(self.mumble, "connected", compat.CONN_STATE_NOT_CONNECTED)
        return state == compat.CONN_STATE_CONNECTED

    def _is_ready(self) -> bool:
        """Connected, and the server has sent the bot's own user."""
        return self._is_connected() and self.mumble.users.myself is not None

    def _wait_ready(self, timeout: float) -> bool:
        wait_until(lambda: self._is_ready() or not self.mumble.is_alive(),
                   timeout, self.stop_event, interval=READY_POLL)
        return self._is_ready()

    def _log_start(self) -> None:
        target = self.target.describe()
        if self._clock_minutes:
            log.info("beacon: %s, every hour at minute %s (%s), %s",
                     target, ", ".join(map(str, self._clock_minutes)),
                     self.cfg.beacon.time_zone, describe_tone(self.cfg.tone))
        elif self._beacon_on:
            log.info("beacon: %s, every %.0f s, %s",
                     target, self.cfg.beacon.interval, describe_tone(self.cfg.tone))
        else:
            log.info("beacon: %s, periodic beacon off ([beacon] interval = 0)", target)
        if self.roger is not None:
            roger = self.cfg.roger
            log.info("roger beep: on, %s, after %.2f s without packets, for "
                     "transmissions with %.2f s or more of sound above %.0f dBFS; "
                     "linked channels: %s; beacon while busy: %s; ignored users: %d",
                     describe_tone(self.cfg.roger_tone),
                     roger.hang_time, roger.min_transmission, roger.voice_level_db,
                     "yes" if roger.link_channel else "no",
                     "skip" if roger.skip_beacon else "play", len(self._ignored_users))
        if self.tracker is not None:
            log.info("voice history: %s, rows kept %s", self.cfg.history.file,
                     f"{self.cfg.history.keep_days} days" if self.cfg.history.keep_days
                     else "forever")
        if self._announce_logins:
            log.info("announcement: also %.0f s after users enter the channel",
                     self.cfg.beacon.start_delay)
        if self._chat_on:
            log.info("chat commands: %s",
                     ", ".join(f"/{name}" for name in self._available_commands))

    # ------------------------------------------------------------------ per-connection setup

    def _setup_connection(self) -> None:
        """Apply settings that pymumble resets on every (re)connection."""
        self._apply_audio_settings()
        self._log_audio_settings()
        self.target.reset(self.mumble)
        if self.roger is not None:
            self.roger.reset()  # pymumble has new user objects; old timings are void
        if self.tracker is not None:
            # Session ids change with the connection: end the open transmissions now.
            self._write_history(self.tracker.flush())
        self._commands.clear()  # their session ids belong to the old connection
        self._entry_handled = self._user_entered  # entries before the reconnect are void

    def _apply_audio_settings(self) -> None:
        m, audio = self.mumble, self.cfg.audio
        m.sound_output.set_audio_per_packet(audio.frames_per_packet_ms / 1000)
        if not m.server_max_bandwidth:
            m.server_max_bandwidth = None  # server sent no limit (0): do not cap at 0
        # pymumble's "bandwidth" includes protocol overhead; add it so that the Opus
        # encoder gets the configured bitrate. pymumble caps it at the server maximum.
        m.set_bandwidth(audio.bitrate + compat.opus_overhead_bps(audio.frames_per_packet_ms))

    def _log_audio_settings(self) -> None:
        m, audio = self.mumble, self.cfg.audio
        actual = self._opus_bitrate()
        log.info("connected; Opus bitrate %s bit/s, %d ms packets, profile %r "
                 "(server max bandwidth: %s bit/s)",
                 actual if actual is not None else "?", audio.frames_per_packet_ms,
                 audio.codec_profile, m.server_max_bandwidth or "not set")
        warning = bitrate_limit_warning(audio.bitrate, m.server_max_bandwidth,
                                        audio.frames_per_packet_ms)
        if warning:
            log.warning("%s", warning)

    def _opus_bitrate(self) -> int | None:
        """Bitrate of the Opus encoder, or None if pymumble has not created it yet."""
        encoder = getattr(self.mumble.sound_output, "encoder", None)
        if encoder is None:
            return None
        try:
            return int(encoder.bitrate)
        except Exception:  # opuslib errors; only used for the log line
            return None

    # ------------------------------------------------------------------ main loop

    def _loop(self, once: bool) -> int:
        now = time.monotonic()
        self._disconnected_since = now  # not connected yet: count from the start
        self._last_not_connected_warning = now

        while not self.stop_event.is_set():
            if not self.mumble.is_alive():
                log.error("the Mumble connection thread stopped "
                          "(login rejected or fatal error, see above)")
                return EXIT_FAILURE

            if not self._is_connected():
                if once and self._connect_timed_out():
                    return EXIT_FAILURE
                self._handle_not_connected()
                continue

            if not self._handle_connection_change():
                self.stop_event.wait(CALLBACK_POLL)
                continue

            self._roger_if_due()
            self._record_history()
            self._return_to_channel_if_due()
            self._follow_clock_change()
            self._announce_if_due()
            self._announce_to_new_users_if_due()
            self._reply_to_chat_if_due()
            self._clean_up_history_if_due()
            exit_code = self._beep_if_due(once)
            if exit_code is not None:
                return exit_code
            self._sleep_until_next_check()

        log.info("stopping")
        return EXIT_OK

    def _handle_not_connected(self) -> None:
        """Forget the schedule and warn regularly while there is no connection."""
        now = time.monotonic()
        self._connection_ready = False
        self._next_beep = None
        if self._disconnected_since is None:  # connection just lost
            self._disconnected_since = self._last_not_connected_warning = now
        if now - self._last_not_connected_warning >= NOT_CONNECTED_WARN_EVERY:
            log.warning("still not connected to %s after %.0f s",
                        self._server_address(), now - self._disconnected_since)
            self._last_not_connected_warning = now
        self.stop_event.wait(DISCONNECTED_POLL)

    def _connect_timed_out(self) -> bool:
        """--once: True (and log it) when the bot has been unconnected for CONNECT_TIMEOUT."""
        if self._disconnected_since is None:
            return False
        if time.monotonic() - self._disconnected_since < CONNECT_TIMEOUT:
            return False
        log.error("could not connect to %s within %.0f s",
                  self._server_address(), CONNECT_TIMEOUT)
        return True

    def _handle_connection_change(self) -> bool:
        """Set up a new connection once. Return False while waiting for its callback."""
        # A counter, not a flag: a reconnect between two checks is still noticed
        # (the pymumble thread only ever increments it).
        if self._connections != self._seen_connections:
            self._seen_connections = self._connections
            self._disconnected_since = None
            self._connected_since = time.monotonic()
            self._setup_connection()
            self._connection_ready = True
            self._schedule_first_beep()
            now = time.monotonic()
            self._next_channel_check = now + CHANNEL_CHECK_EVERY
            if self._announce_pending:  # a reconnect before it was sent: start again
                self._announce_at = now + self.cfg.beacon.start_delay
        return self._connection_ready

    def _return_to_channel_if_due(self) -> None:
        """Move back if someone moved the bot, so that the roger beep keeps working.

        Only needed in roger-only mode and clock mode (the next beacon can be an hour
        away). In interval mode the target moves the bot back before every beacon.
        """
        if self.roger is None or (self._beacon_on and not self._clock_minutes):
            return
        now = time.monotonic()
        if now < self._next_channel_check:
            return
        self._next_channel_check = now + CHANNEL_CHECK_EVERY
        if not self.target.is_ready(self.mumble):
            self.target.prepare(self.mumble)  # logs why if it cannot

    def _announce_if_due(self) -> None:
        """Send the startup chat message once, when the bot is in its channel."""
        if self._announce_at is None:
            return
        now = time.monotonic()
        if now < self._announce_at:
            return
        if not self.target.is_ready(self.mumble):  # e.g. the channel does not exist yet
            self._announce_at = now + ANNOUNCE_RETRY
            return
        self._announce_pending = False
        self._announce_at = None
        self._entry_handled = self._user_entered  # they see the announcement now
        first_line = html.escape(startup_line(self.cfg, self.roger is not None))
        message = first_line
        if self.cfg.chat.announcement:
            message = f"{first_line}<br>{self.cfg.chat.announcement}"
            limit = text_limit(self.mumble, message)
            if limit and len(message) > limit:
                log.warning("the startup message (%d characters) is longer than the "
                            "server allows (%d); [chat] announcement not sent",
                            len(message), limit)
                message = first_line
        try:
            if self.target.send_text(self.mumble, message):
                log.info("startup message sent to %s", self.target.describe())
        except Exception as e:  # pymumble error; the bot keeps running
            log.warning("could not send the startup message: %s", e)

    def _announce_to_new_users_if_due(self) -> None:
        """[chat] announce_when_login: post the announcement start_delay after the last
        user entered the channel (every entry restarts the delay)."""
        entered = self._user_entered
        if not self._announce_logins or entered is None or entered == self._entry_handled:
            return
        if self._announce_pending:  # the startup message comes and has the announcement
            self._entry_handled = entered
            return
        if time.monotonic() < entered + self.cfg.beacon.start_delay:
            return
        self._entry_handled = entered
        message = self.cfg.chat.announcement
        if not self.target.is_ready(self.mumble):
            log.debug("users entered, but the bot is not in %s; announcement skipped",
                      self.target.describe())
            return
        limit = text_limit(self.mumble, message)
        if limit and len(message) > limit:
            log.warning("[chat] announcement (%d characters) is longer than the server "
                        "allows (%d); not sent", len(message), limit)
            return
        try:
            if self.target.send_text(self.mumble, message):
                log.info("announcement sent to %s for users who entered",
                         self.target.describe())
        except Exception as e:  # pymumble error; the bot keeps running
            log.warning("could not send the announcement: %s", e)

    def _roger_if_due(self) -> None:
        """Send the roger beep when a long enough transmission has ended."""
        if self.roger is None:
            return
        transmission = self.roger.poll(time.monotonic())
        if transmission is None:
            return
        if not self.target.is_ready(self.mumble):  # e.g. someone moved the bot
            log.debug("transmission ended, but the bot is not in %s; roger beep skipped",
                      self.target.describe())
            return
        self.mumble.sound_output.add_sound(self.roger_beep)
        log.debug("roger beep after %.1f s (%.1f s of sound) from %s",
                  transmission.length, transmission.sound, ", ".join(transmission.talkers))

    def _reply_to_chat_if_due(self) -> None:
        """Answer the oldest waiting chat command, CHAT_REPLY_DELAY after it was received."""
        if not self._commands:
            return
        now = time.monotonic()
        if now < max(self._commands[0].received, self._last_reply) + CHAT_REPLY_DELAY:
            return
        self._last_reply = now
        waiting = self._commands.popleft()
        if waiting.command == HISTORY_COMMAND:
            self._record_history()  # transmissions that just ended belong in the reply
        status = self._status(now, received=waiting.received_wall)
        compat.send_text(self.mumble, reply_text(waiting.command, status, waiting.argument),
                         channel_id=waiting.channel_id, session=waiting.session)
        log.info("chat command /%s from %s answered", waiting.command, waiting.sender)

    def _status(self, now: float, received: float | None = None) -> BotStatus:
        wall = wall_clock()
        return BotStatus(
            version=VERSION_TEXT, now=wall, zone=self._zone,
            next_beacon=None if self._next_beep is None else wall + self._next_beep - now,
            running=now - self._started, connected=now - self._connected_since,
            commands=self._available_commands, received=received,
            history=self._query_history if self.history is not None else None)

    # ------------------------------------------------------------------ voice history

    def _open_history(self) -> None:
        """Open (or create) the history file. On failure the bot runs without history."""
        try:
            self.history = HistoryStore(self.cfg.history.file, self._zone)
        except HistoryError as e:
            log.warning("voice history off: %s (check the folder and its permissions)", e)
            return
        log.info("voice history: %s %s", "created" if self.history.created else "opened",
                 self.cfg.history.file)
        self._clean_up_history_if_due()

    def _record_history(self) -> None:
        """Write the transmissions that ended."""
        if self.tracker is not None:
            self._write_history(self.tracker.poll(time.monotonic()))

    def _write_history(self, talks: list[Talk]) -> None:
        if self.history is None:
            return  # the file could not be opened; the talks are dropped
        for talk in talks:
            channel = self.mumble.channels.get(talk.channel_id) if self.mumble else None
            try:
                self.history.add(talk, channel["name"] if channel else str(talk.channel_id))
                self._history_error_logged = False
            except HistoryError as e:
                if not self._history_error_logged:  # not once per transmission
                    self._history_error_logged = True
                    log.warning("%s", e)
                continue
            log.debug("history: %s talked %.1f s (%.1f s of sound)",
                      talk.speaker, talk.duration, talk.sound)

    def _query_history(self, since: float, until: float) -> list[HistoryEntry]:
        try:
            return self.history.query(since, until)
        except HistoryError as e:
            log.warning("%s", e)
            return []

    def _clean_up_history_if_due(self) -> None:
        """Delete rows older than [history] keep_days, at the start and once a day."""
        keep_days = self.cfg.history.keep_days
        now = time.monotonic()
        if self.history is None or not keep_days or now < self._next_history_cleanup:
            return
        self._next_history_cleanup = now + HISTORY_CLEANUP_EVERY
        try:
            deleted = self.history.delete_before(wall_clock() - keep_days * 86400)
        except HistoryError as e:
            log.warning("%s", e)
            return
        if deleted:
            log.info("voice history: %d rows older than %d days deleted", deleted, keep_days)

    def _close_history(self) -> None:
        """At the end of run(): write the open transmissions and close the file."""
        if self.tracker is not None:
            self._write_history(self.tracker.flush())
        if self.history is not None:
            self.history.close()
            self.history = None

    def _beep_if_due(self, once: bool) -> int | None:
        """Send the beep when it is due. Returns an exit code when the run should end."""
        if self._next_beep is None:  # periodic beacon off
            return None
        now = time.monotonic()
        if now < self._next_beep:
            return None
        if self._roger_beep_playing(now):
            return None  # the beacon follows the roger beep a moment later
        if self._skip_beacon_because_busy(now):
            log.info("channel is busy; beacon skipped")
            self._schedule_next_beep(now)
            return None
        sent = self._send_beep()
        if once:
            if not sent:
                return EXIT_FAILURE
            self._wait_until_sent()
            return EXIT_OK
        self._schedule_next_beep(now)
        return None

    def _schedule_first_beep(self) -> None:
        """Plan the first beacon after a (re)connection."""
        if not self._beacon_on:
            self._next_beep = None
        elif self._clock_minutes:
            self._schedule_clock_beep()
            log.info("next beacon at %s",
                     datetime.fromtimestamp(self._next_clock_beep, self._zone)
                     .strftime("%H:%M %Z"))
        else:
            self._next_beep = time.monotonic() + self.cfg.beacon.start_delay

    def _schedule_clock_beep(self) -> None:
        """Clock mode: plan the beacon for the next listed minute."""
        wall = after = wall_clock()
        # The clock can be slightly behind the last beacon (small clock corrections);
        # do not beep for the same minute twice.
        if 0 < self._last_clock_beep - wall < 60:
            after = self._last_clock_beep
        self._next_clock_beep = next_clock_time(after, self._clock_minutes, self._zone)
        self._next_beep = time.monotonic() + self._next_clock_beep - wall

    def _follow_clock_change(self) -> None:
        """Clock mode: correct the plan when the system clock was changed (e.g. by NTP).

        The main loop waits in time.monotonic(), which does not follow such changes.
        """
        if not self._clock_minutes or self._next_beep is None:
            return
        now = time.monotonic()
        remaining = self._next_clock_beep - wall_clock()
        if abs(remaining - (self._next_beep - now)) <= CLOCK_TOLERANCE:
            return
        if -60 < remaining <= 0:  # the clock jumped into the planned minute: beep now
            self._next_beep = now + remaining
        else:
            self._schedule_clock_beep()

    def _schedule_next_beep(self, now: float) -> None:
        if self._clock_minutes:
            self._last_clock_beep = self._next_clock_beep
            self._schedule_clock_beep()
            return
        # Fixed schedule (no drift): add the interval to the planned time, not to `now`.
        self._next_beep += self.cfg.beacon.interval
        if self._next_beep <= now:  # we were late (e.g. slow channel join): do not catch up
            self._next_beep = now + self.cfg.beacon.interval

    def _roger_beep_playing(self, now: float) -> bool:
        """A roger beep is still being sent (wait for it, but not longer than a limit)."""
        return (self.roger is not None
                and now - self._next_beep < BEACON_WAIT_FOR_ROGER
                and self.mumble.sound_output.get_buffer_size() > 0)

    def _skip_beacon_because_busy(self, now: float) -> bool:
        """[roger] skip_beacon: do not beep over someone who is talking."""
        return (self.roger is not None and self.cfg.roger.skip_beacon
                and self.roger.is_busy(now))

    def _sleep_until_next_check(self) -> None:
        # While listening, check often: the roger beep must follow the end of a
        # transmission quickly, and no callback wakes the main loop.
        # The same goes for chat commands, but they are less urgent.
        if self.roger is not None:
            longest = ROGER_POLL
        else:
            longest = CHAT_POLL if self._chat_on else MAX_SLEEP
        login = self._user_entered
        if login is not None and login != self._entry_handled:
            login += self.cfg.beacon.start_delay
        else:
            login = None
        due = [t for t in (self._next_beep, self._announce_at, login) if t is not None]
        if not due:
            self.stop_event.wait(longest)
            return
        remaining = min(due) - time.monotonic()
        if remaining <= 0:  # due, but waiting for a roger beep to finish
            remaining = ROGER_POLL
        self.stop_event.wait(min(remaining, longest))

    # ------------------------------------------------------------------ beep

    def _send_beep(self) -> bool:
        """Queue the beacon beep in the target. Return False (and log why) if skipped."""
        out = self.mumble.sound_output
        if out.get_buffer_size() > 0:
            log.warning("previous beep is still being sent; beep skipped")
            return False
        if not self.target.prepare(self.mumble):
            if not self.stop_event.is_set():  # no warning when stopping during a join
                log.warning("%s is not ready (see above); beep skipped",
                            self.target.describe())
            return False
        out.add_sound(self.beep)
        log.debug("beep sent to %s (channel id %s)",
                  self.target.describe(), current_channel_id(self.mumble))
        return True

    def _wait_until_sent(self) -> None:
        """--once: wait until pymumble has sent the whole beep, so exiting does not cut it."""
        wait_until(lambda: self.mumble.sound_output.get_buffer_size() == 0,
                   pcm_duration(self.beep) + SEND_TIMEOUT_MARGIN, self.stop_event,
                   interval=SEND_POLL)
        # An empty buffer means the last packet was handed to the socket, not sent.
        self.stop_event.wait(SOCKET_FLUSH_DELAY)

    # ------------------------------------------------------------------ registration

    def _register(self, timeout: float) -> int:
        """The body of register(), run while connected. Returns an exit code."""
        if not self._wait_ready(timeout):
            log.error("not connected after %.0f s", timeout)
            return EXIT_FAILURE

        user_id = self._registered_user_id()
        if user_id is not None:
            log.info("already registered (user id %s)", user_id)
            return EXIT_OK

        self.mumble.users.myself.register()
        if wait_until(lambda: self._registered_user_id() is not None,
                      REGISTER_CONFIRM_TIMEOUT, self.stop_event, interval=READY_POLL):
            log.info("registered (user id %s)", self._registered_user_id())
            return EXIT_OK
        log.error("registration not confirmed by the server "
                  "(needs the 'Register self' permission)")
        return EXIT_FAILURE

    def _registered_user_id(self) -> int | None:
        """The server's user id of the bot, or None if the bot is not registered."""
        return self.mumble.users.myself.get("user_id")


def startup_line(cfg: Config, roger_on: bool) -> str:
    """First line of the startup chat message (plain text), e.g.
    "mumble-beacon 0.4.1 started: Beacon every 60 s, Roger beep ON"."""
    if cfg.beacon.clock_mode:
        beacon = f"Beacon every hour at minute {', '.join(map(str, cfg.beacon.clock_mode))}"
    elif cfg.beacon_enabled():
        beacon = f"Beacon every {cfg.beacon.interval:g} s"
    else:
        beacon = "Beacon OFF"
    return f"{VERSION_TEXT} started: {beacon}, Roger beep {'ON' if roger_on else 'OFF'}"


def text_limit(mumble: MumbleClient, message: str) -> int:
    """The server's length limit for this chat message (0 = no limit).

    Same rule as pymumble's send_text_message(): a message with an image has
    the (larger) image limit instead of the text limit.
    """
    if "<img" in message and "src" in message:
        return mumble.get_max_image_length()
    return mumble.get_max_message_length()


def describe_denial(mumble: MumbleClient, denial: Any) -> str:
    """Readable text for a PermissionDenied message, e.g.
    "no 'Text message' permission in channel 'Beacon'"."""
    kind = mumble.denial_type(denial.type)
    if kind == compat.DENY_TYPE_PERMISSION:
        name = compat.PERMISSION_NAMES.get(denial.permission, f"0x{denial.permission:x}")
        text = f"no {name!r} permission"
    else:
        text = kind
    if denial.HasField("channel_id"):
        channel = mumble.channels.get(denial.channel_id)
        text += f" in channel {channel['name'] if channel is not None else denial.channel_id!r}"
    if denial.reason:
        text += f" ({denial.reason})"
    return text


def describe_tone(tone: ToneConfig) -> str:
    """Short text for the log, e.g. "800/1200 Hz, 80/100 ms" (one value per beep)."""
    frequencies = "/".join(f"{f:g}" for f in tone.frequencies())
    durations = "/".join(f"{d * 1000:g}" for d in tone.durations())
    return f"{frequencies} Hz, {durations} ms"


def bitrate_limit_warning(bitrate: int, server_max_bandwidth: int | None,
                          packet_ms: int) -> str | None:
    """Return a warning when the server limit lowers the configured bitrate, else None.

    The message gives the highest bitrate allowed and the config changes that
    remove the warning (lower bitrate, or larger packets = less overhead).
    """
    if not server_max_bandwidth:
        return None
    allowed = compat.max_opus_bitrate(server_max_bandwidth, packet_ms)
    if bitrate <= allowed:
        return None

    fixes = [f"set [audio] bitrate = {allowed} or lower"]
    larger_packet = _smallest_packet_allowing(bitrate, server_max_bandwidth, packet_ms)
    if larger_packet is not None:
        ms, limit = larger_packet
        fixes.append(f"set [audio] frames_per_packet_ms = {ms} (allows up to {limit} bit/s)")
    overhead = compat.opus_overhead_bps(packet_ms)
    fixes.append(f"raise 'bandwidth' in the Mumble server config to at least "
                 f"{bitrate + overhead}")

    return (f"bitrate {bitrate} bit/s is limited by the server to {allowed} bit/s: "
            f"server max bandwidth {server_max_bandwidth} bit/s includes about "
            f"{overhead} bit/s protocol overhead at {packet_ms} ms packets. "
            f"To remove this warning: " + "; or ".join(fixes))


def _smallest_packet_allowing(bitrate: int, server_max_bandwidth: int,
                              packet_ms: int) -> tuple[int, int] | None:
    """Smallest packet length above `packet_ms` whose overhead leaves room for `bitrate`.

    Returns (packet_ms, max_bitrate) or None if no valid packet length is enough.
    """
    for ms in VALID_PACKET_MS:
        if ms <= packet_ms:
            continue
        limit = compat.max_opus_bitrate(server_max_bandwidth, ms)
        if limit >= bitrate:
            return ms, limit
    return None


def _create_pymumble(cfg: Config) -> MumbleClient:
    """Default mumble_factory: a patched, not yet started pymumble client for `cfg`."""
    compat.patch_pymumble(cfg.server.reconnect_delay)
    import pymumble_py3 as pymumble  # lazy: importing it needs libopus (see compat.py)

    server = cfg.server
    m = pymumble.Mumble(
        server.host, server.username, port=server.port, password=server.password,
        certfile=server.certfile or None, keyfile=server.keyfile or None,
        reconnect=True, tokens=server.tokens, debug=cfg.logging.pymumble_debug,
    )
    # pymumble adds its own stderr handler; send its messages through our logging instead.
    m.Log.handlers.clear()
    return m
