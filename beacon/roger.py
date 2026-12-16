"""Detect the end of a transmission in the channel, for the roger beep.

The channel is "busy" from the first received voice packet until no packet has
arrived from anyone for `hang_time` seconds. Overlapping talkers make one busy
period. When a busy period ends, poll() reports it once, and the bot sends the
roger beep, if the period contained at least `min_transmission` seconds of SOUND:
packets whose level is at or above `voice_level_db`.

Why count sound and not packets: a real-server trace showed that a Mumble client
keeps sending packets for 1-2 s after a short push-to-talk click, but they
contain silence (about -60 to -70 dBFS, speech is about -20 to -40 dBFS). Counting
packets made clicks look like transmissions.

Why a timer for the end: the Mumble protocol marks the last voice packet of a
transmission, but pymumble 1.6.1 reads that flag the wrong way round for Opus,
does not pass it to callbacks and drops the empty last packet. pymumble receives
all audio through the TCP connection, so no packets are lost and the timer is
reliable.

Threads: on_audio() is called from the pymumble thread for every voice packet;
poll(), is_busy() and reset() from the main thread. Times are passed in (from
time.monotonic()), so the logic can be tested without sleeping.
"""

from __future__ import annotations

import math
import threading
from array import array
from dataclasses import dataclass
from operator import mul

SILENCE_DB = -120.0  # level reported for digital silence or an empty packet
FULL_SCALE = 32768   # 16-bit sample magnitude that is 0 dBFS


def pcm_level_db(pcm: bytes) -> float:
    """RMS level of 16-bit PCM (native byte order, as opuslib decodes it) in dBFS.

    Returns SILENCE_DB for an empty packet or digital silence. Runs in the
    pymumble thread for every received packet.
    """
    samples = array("h", pcm[:len(pcm) - len(pcm) % 2])  # array() rejects an odd byte
    if not samples:
        return SILENCE_DB
    mean_square = sum(map(mul, samples, samples)) / len(samples)
    if mean_square <= 0:
        return SILENCE_DB
    return 10 * math.log10(mean_square / FULL_SCALE ** 2)


@dataclass(frozen=True)
class Transmission:
    """A finished busy period that earned a roger beep."""

    length: float              # seconds, from the start of the first packet to the last packet
    sound: float                # seconds of audio at or above the voice level
    talkers: tuple[str, ...]    # user names, sorted


class RogerMonitor:
    """Track busy periods of the channel from received voice packets.

    hang_time: seconds without any packet that end a busy period.
    min_transmission: seconds of sound a period needs to be reported by poll().
    voice_level_db: packets below this level (dBFS) count as silence.
    Thread-safe: on_audio() runs in the pymumble thread, the rest in the main thread.
    """

    def __init__(self, hang_time: float, min_transmission: float, voice_level_db: float):
        self.hang_time = hang_time
        self.min_transmission = min_transmission
        self.voice_level_db = voice_level_db
        self._lock = threading.Lock()
        self._start: float | None = None   # start of the current busy period
        self._last = 0.0                   # arrival time of the last packet
        self._sound = 0.0                  # seconds of sound in the current busy period
        self._talkers: set[str] = set()
        self._finished: Transmission | None = None  # ended, not yet returned by poll()

    def on_audio(self, name: str, now: float, duration: float, level_db: float) -> None:
        """A voice packet with `duration` seconds of audio at `level_db` arrived at `now`."""
        with self._lock:
            # The previous busy period may have ended before the main loop noticed.
            self._finish_if_quiet(now)
            if self._start is None:
                self._start = now - duration  # the first packet's audio began earlier
                self._sound = 0.0
                self._talkers = set()
            self._last = now
            if level_db >= self.voice_level_db:
                self._sound += duration
                self._talkers.add(name)   # only users who made a sound

    def poll(self, now: float) -> Transmission | None:
        """Return a transmission that ended and had enough sound, once; else None."""
        with self._lock:
            self._finish_if_quiet(now)
            result, self._finished = self._finished, None
            return result

    def is_busy(self, now: float) -> bool:
        """True while a busy period is running (a packet arrived less than hang_time ago)."""
        with self._lock:
            return self._start is not None and now - self._last < self.hang_time

    def reset(self) -> None:
        """Forget everything (after a reconnection)."""
        with self._lock:
            self._start = None
            self._sound = 0.0
            self._talkers = set()
            self._finished = None

    def _finish_if_quiet(self, now: float) -> None:
        """End the busy period after hang_time of quiet; keep it for poll() if long enough.

        Caller holds the lock.
        """
        if self._start is None or now - self._last < self.hang_time:
            return
        # `> 0` as well: with min_transmission = 0, a period of only silent packets
        # (a short push-to-talk click) must still not get a roger beep.
        if self._sound > 0 and self._sound >= self.min_transmission:
            self._finished = Transmission(self._last - self._start, self._sound,
                                          tuple(sorted(self._talkers)))
        self._start = None
