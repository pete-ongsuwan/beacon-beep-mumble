"""The beacon bot: keeps a Mumble connection and sends the beep on a fixed schedule.

Threads: pymumble runs its own (daemon) thread for the socket, the audio sending
and the callbacks. The main thread runs BeaconBot._loop(), which only polls the
connection state; it never blocks in pymumble while disconnected, so a stop
request (SIGTERM) is handled within a second.
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import asdict
from typing import Callable

from . import __version__, compat
from .compat import MumbleClient
from .config import VALID_PACKET_MS, Config
from .exit_codes import EXIT_FAILURE, EXIT_OK
from .targets import Target, create_target, current_channel_id
from .tone import make_beep, pcm_duration
from .waiting import wait_until

log = logging.getLogger(__name__)

NOT_CONNECTED_WARN_EVERY = 60.0  # seconds between "still not connected" warnings
CONNECT_TIMEOUT = 30.0           # --once and --register give up after this long
MAX_SLEEP = 1.0                  # longest sleep of the main loop between checks
DISCONNECTED_POLL = 0.5          # main loop sleep while not connected
REGISTER_CONFIRM_TIMEOUT = 5.0   # wait for the server to confirm a registration


class BeaconBot:
    def __init__(self, cfg: Config,
                 mumble_factory: Callable[[Config], MumbleClient] | None = None):
        self.cfg = cfg
        self.stop_event = threading.Event()
        self.beep = make_beep(**asdict(cfg.tone))
        self.target: Target = create_target(cfg.beacon.channels, stop_event=self.stop_event)
        self.mumble: MumbleClient = None
        self._factory = mumble_factory or _create_pymumble

        # Number of CONNECTED callbacks (written by the pymumble thread). The main
        # loop compares it with _seen_connections to notice every (re)connection.
        self._connections = 0
        self._seen_connections = 0
        # Main loop state
        self._next_beep: float | None = None         # None: not set up for this connection
        self._disconnected_since: float | None = None
        self._last_not_connected_warning = 0.0

    # ------------------------------------------------------------------ public

    def stop(self) -> None:
        self.stop_event.set()

    def run(self, once: bool = False) -> int:
        """Run until stop() is called. Returns a process exit code.

        once=True: send one beep after connecting, wait until it is sent, then return.
        """
        self._connect()
        log.info("beacon: %s, every %.0f s, %.0f Hz x%d",
                 self.target.describe(), self.cfg.beacon.interval,
                 self.cfg.tone.frequency, self.cfg.tone.repeat)
        try:
            return self._loop(once)
        finally:
            self._disconnect()

    def register(self, timeout: float = CONNECT_TIMEOUT) -> int:
        """Register the bot's user name and certificate on the server."""
        self._connect()
        try:
            return self._register(timeout)
        finally:
            self._disconnect()

    # ------------------------------------------------------------------ connection

    def _connect(self) -> None:
        server = self.cfg.server
        log.info("connecting to %s:%d as %r", server.host, server.port, server.username)
        m = self._factory(self.cfg)
        m.set_application_string(f"mumble-beacon {__version__}")
        m.set_codec_profile(self.cfg.audio.codec_profile)
        m.set_receive_sound(False)
        m.callbacks.set_callback(compat.CLBK_CONNECTED, self._on_connected)
        m.callbacks.set_callback(compat.CLBK_DISCONNECTED, self._on_disconnected)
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

    def _is_connected(self) -> bool:
        # `connected` is created by the pymumble thread, so it may not exist yet
        state = getattr(self.mumble, "connected", compat.CONN_STATE_NOT_CONNECTED)
        return state == compat.CONN_STATE_CONNECTED

    def _is_ready(self) -> bool:
        """Connected, and the server has sent the bot's own user."""
        return self._is_connected() and self.mumble.users.myself is not None

    def _wait_ready(self, timeout: float) -> bool:
        wait_until(lambda: self._is_ready() or not self.mumble.is_alive(),
                   timeout, self.stop_event, interval=0.2)
        return self._is_ready()

    # ------------------------------------------------------------------ per-connection setup

    def _setup_connection(self) -> None:
        """Apply settings that pymumble resets on every (re)connection."""
        self._apply_audio_settings()
        self._log_audio_settings()
        self.target.reset(self.mumble)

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
                self.stop_event.wait(0.1)  # CONNECTED callback has not run yet
                continue

            exit_code = self._beep_if_due(once)
            if exit_code is not None:
                return exit_code
            self._sleep_until_next_check()

        log.info("stopping")
        return EXIT_OK

    def _handle_not_connected(self) -> None:
        """Forget the schedule and warn regularly while there is no connection."""
        now = time.monotonic()
        self._next_beep = None
        if self._disconnected_since is None:  # connection just lost
            self._disconnected_since = self._last_not_connected_warning = now
        if now - self._last_not_connected_warning >= NOT_CONNECTED_WARN_EVERY:
            server = self.cfg.server
            log.warning("still not connected to %s:%d after %.0f s",
                        server.host, server.port, now - self._disconnected_since)
            self._last_not_connected_warning = now
        self.stop_event.wait(DISCONNECTED_POLL)

    def _connect_timed_out(self) -> bool:
        if self._disconnected_since is None:
            return False
        if time.monotonic() - self._disconnected_since < CONNECT_TIMEOUT:
            return False
        server = self.cfg.server
        log.error("could not connect to %s:%d within %.0f s",
                  server.host, server.port, CONNECT_TIMEOUT)
        return True

    def _handle_connection_change(self) -> bool:
        """Set up a new connection once. Return False while waiting for its callback."""
        if self._connections != self._seen_connections:
            self._seen_connections = self._connections
            self._disconnected_since = None
            self._setup_connection()
            self._next_beep = time.monotonic() + self.cfg.beacon.start_delay
        return self._next_beep is not None

    def _beep_if_due(self, once: bool) -> int | None:
        """Send the beep when it is due. Returns an exit code when the run should end."""
        now = time.monotonic()
        if now < self._next_beep:
            return None
        sent = self._send_beep()
        if once:
            if not sent:
                return EXIT_FAILURE
            self._wait_until_sent()
            return EXIT_OK
        self._schedule_next_beep(now)
        return None

    def _schedule_next_beep(self, now: float) -> None:
        # Fixed schedule (no drift): add the interval to the planned time, not to `now`.
        self._next_beep += self.cfg.beacon.interval
        if self._next_beep <= now:  # we were late (e.g. slow channel join): do not catch up
            self._next_beep = now + self.cfg.beacon.interval

    def _sleep_until_next_check(self) -> None:
        remaining = self._next_beep - time.monotonic()
        self.stop_event.wait(max(0.0, min(remaining, MAX_SLEEP)))

    # ------------------------------------------------------------------ beep

    def _send_beep(self) -> bool:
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
        wait_until(lambda: self.mumble.sound_output.get_buffer_size() == 0,
                   pcm_duration(self.beep) + 5, self.stop_event, interval=0.05)
        self.stop_event.wait(0.5)  # let the last packet leave the socket

    # ------------------------------------------------------------------ registration

    def _register(self, timeout: float) -> int:
        if not self._wait_ready(timeout):
            log.error("not connected after %.0f s", timeout)
            return EXIT_FAILURE

        user_id = self._registered_user_id()
        if user_id is not None:
            log.info("already registered (user id %s)", user_id)
            return EXIT_OK

        self.mumble.users.myself.register()
        if wait_until(lambda: self._registered_user_id() is not None,
                      REGISTER_CONFIRM_TIMEOUT, self.stop_event, interval=0.2):
            log.info("registered (user id %s)", self._registered_user_id())
            return EXIT_OK
        log.error("registration not confirmed by the server "
                  "(needs the 'Register self' permission)")
        return EXIT_FAILURE

    def _registered_user_id(self) -> int | None:
        """The server's user id of the bot, or None if the bot is not registered."""
        return self.mumble.users.myself.get("user_id")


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
    compat.patch_pymumble(cfg.server.reconnect_delay)
    import pymumble_py3 as pymumble

    server = cfg.server
    m = pymumble.Mumble(
        server.host, server.username, port=server.port, password=server.password,
        certfile=server.certfile or None, keyfile=server.keyfile or None,
        reconnect=True, tokens=server.tokens, debug=cfg.logging.pymumble_debug,
    )
    # pymumble adds its own stderr handler; send its messages through our logging instead.
    m.Log.handlers.clear()
    return m
