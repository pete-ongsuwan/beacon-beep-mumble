"""The beacon bot: keeps a Mumble connection and sends the beep on a fixed schedule."""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import asdict
from typing import Any, Callable

from . import __version__, compat
from .config import VALID_PACKET_MS, Config
from .targets import Target, create_target, current_channel_id
from .tone import make_beep, pcm_duration

log = logging.getLogger(__name__)

NOT_CONNECTED_WARN_EVERY = 60.0  # seconds


class BeaconBot:
    def __init__(self, cfg: Config, mumble_factory: Callable[[Config], Any] | None = None):
        self.cfg = cfg
        self.stop_event = threading.Event()
        self.beep = make_beep(**asdict(cfg.tone))
        self.target: Target = create_target(cfg.beacon.channels, stop_event=self.stop_event)
        self._factory = mumble_factory or _create_pymumble
        self._connections = 0  # increased by the CONNECTED callback (pymumble thread)
        self.mumble: Any = None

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

    def register(self, timeout: float = 30.0) -> int:
        """Register the bot's user name and certificate on the server."""
        self._connect()
        try:
            if not self._wait_connected(timeout):
                log.error("not connected after %.0f s", timeout)
                return 1
            me = self.mumble.users.myself
            if me.get("user_id") is not None:
                log.info("already registered (user id %s)", me["user_id"])
                return 0
            me.register()
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline and not self.stop_event.wait(0.2):
                if self.mumble.users.myself.get("user_id") is not None:
                    log.info("registered (user id %s)", self.mumble.users.myself["user_id"])
                    return 0
            log.error("registration not confirmed by the server "
                      "(needs the 'Register self' permission)")
            return 1
        finally:
            self._disconnect()

    # ------------------------------------------------------------------ connection

    def _connect(self) -> None:
        s = self.cfg.server
        log.info("connecting to %s:%d as %r", s.host, s.port, s.username)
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

    def _wait_connected(self, timeout: float) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self._is_connected() and self.mumble.users.myself is not None:
                return True
            if not self.mumble.is_alive() or self.stop_event.wait(0.2):
                return False
        return False

    def _setup_connection(self) -> None:
        """Apply settings that pymumble resets on every (re)connection."""
        m, a = self.mumble, self.cfg.audio
        packet = a.frames_per_packet_ms / 1000
        m.sound_output.set_audio_per_packet(packet)

        # pymumble's "bandwidth" includes protocol overhead; add it so that the
        # Opus encoder gets the configured bitrate. The server maximum still applies.
        if not m.server_max_bandwidth:
            m.server_max_bandwidth = None  # server did not send a limit
        m.set_bandwidth(a.bitrate + compat.opus_overhead_bps(packet))

        actual = self._opus_bitrate()
        log.info("connected; Opus bitrate %s bit/s, %d ms packets, profile %r "
                 "(server max bandwidth: %s bit/s)",
                 actual if actual is not None else "?", a.frames_per_packet_ms,
                 a.codec_profile, m.server_max_bandwidth or "not set")
        warning = bitrate_limit_warning(a.bitrate, m.server_max_bandwidth,
                                        a.frames_per_packet_ms)
        if warning:
            log.warning("%s", warning)

        self.target.reset(m)

    def _opus_bitrate(self) -> int | None:
        encoder = getattr(self.mumble.sound_output, "encoder", None)
        if encoder is None:
            return None
        try:
            return int(encoder.bitrate)
        except Exception:
            return None

    # ------------------------------------------------------------------ main loop

    def _loop(self, once: bool) -> int:
        b = self.cfg.beacon
        seen_connections = 0
        next_beep: float | None = None
        not_connected_since = time.monotonic()
        last_warning = not_connected_since

        while not self.stop_event.is_set():
            now = time.monotonic()

            if not self.mumble.is_alive():
                log.error("the Mumble connection thread stopped "
                          "(login rejected or fatal error, see above)")
                return 1

            if not self._is_connected():
                next_beep = None
                if now - last_warning >= NOT_CONNECTED_WARN_EVERY:
                    log.warning("still not connected to %s:%d after %.0f s",
                                self.cfg.server.host, self.cfg.server.port,
                                now - not_connected_since)
                    last_warning = now
                self.stop_event.wait(0.5)
                continue

            if self._connections != seen_connections:
                seen_connections = self._connections
                self._setup_connection()
                next_beep = time.monotonic() + b.start_delay
                not_connected_since = last_warning = time.monotonic()
            elif next_beep is None:
                # connected, but the CONNECTED callback has not run yet
                self.stop_event.wait(0.1)
                continue

            now = time.monotonic()
            if now >= next_beep:
                sent = self._send_beep()
                if once:
                    if not sent:
                        return 1
                    self._wait_until_sent()
                    return 0
                next_beep += b.interval
                if next_beep <= now:  # we were late (e.g. slow channel join): do not catch up
                    next_beep = now + b.interval

            self.stop_event.wait(max(0.0, min(next_beep - time.monotonic(), 1.0)))

        log.info("stopping")
        return 0

    def _send_beep(self) -> bool:
        out = self.mumble.sound_output
        if out.get_buffer_size() > 0:
            log.warning("previous beep is still being sent; beep skipped")
            return False
        if not self.target.prepare(self.mumble):
            return False
        out.add_sound(self.beep)
        log.debug("beep sent to %s (channel id %s)",
                  self.target.describe(), current_channel_id(self.mumble))
        return True

    def _wait_until_sent(self) -> None:
        deadline = time.monotonic() + pcm_duration(self.beep) + 5
        while time.monotonic() < deadline and self.mumble.sound_output.get_buffer_size() > 0:
            if self.stop_event.wait(0.05):
                return
        self.stop_event.wait(0.5)  # let the last packet leave the socket


def bitrate_limit_warning(bitrate: int, server_max_bandwidth: int | None,
                          packet_ms: int) -> str | None:
    """Return a warning when the server limit lowers the configured bitrate, else None.

    The message gives the highest bitrate allowed and the config changes that
    remove the warning (lower bitrate, or larger packets = less overhead).
    """
    if not server_max_bandwidth:
        return None
    overhead = compat.opus_overhead_bps(packet_ms / 1000)
    allowed = server_max_bandwidth - overhead
    if bitrate <= allowed:
        return None

    fixes = [f"set [audio] bitrate = {max(allowed, 0)} or lower"]
    for ms in VALID_PACKET_MS:
        if ms > packet_ms:
            limit = server_max_bandwidth - compat.opus_overhead_bps(ms / 1000)
            if limit >= bitrate:
                fixes.append(f"set [audio] frames_per_packet_ms = {ms} "
                             f"(allows up to {limit} bit/s)")
                break
    fixes.append(f"raise 'bandwidth' in the Mumble server config to at least "
                 f"{bitrate + overhead}")

    return (f"bitrate {bitrate} bit/s is limited by the server to {max(allowed, 0)} bit/s: "
            f"server max bandwidth {server_max_bandwidth} bit/s includes about "
            f"{overhead} bit/s protocol overhead at {packet_ms} ms packets. "
            f"To remove this warning: " + "; or ".join(fixes))


def _create_pymumble(cfg: Config) -> Any:
    compat.patch_pymumble(cfg.server.reconnect_delay)
    import pymumble_py3 as pymumble

    s = cfg.server
    m = pymumble.Mumble(
        s.host, s.username, port=s.port, password=s.password,
        certfile=s.certfile or None, keyfile=s.keyfile or None,
        reconnect=True, tokens=s.tokens, debug=cfg.logging.pymumble_debug,
    )
    # pymumble adds its own stderr handler; send its messages through our logging instead.
    m.Log.handlers.clear()
    return m
