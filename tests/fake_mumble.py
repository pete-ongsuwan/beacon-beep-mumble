"""A small stand-in for pymumble_py3.Mumble, enough for BeaconBot."""

from __future__ import annotations

import threading
import time
from array import array

from beacon import compat


class FakeEncoder:
    def __init__(self):
        self.bitrate = 0


class FakeSoundOutput:
    def __init__(self, mumble):
        self.mumble = mumble
        self.encoder = FakeEncoder()
        self.audio_per_packet = 0.02
        self.bandwidth = 0
        self.buffer = 0.0  # seconds of audio "waiting"; tests set it to simulate a busy output
        self.sent: list[bytes] = []
        self.calls: list[str] = []

    def set_audio_per_packet(self, value):
        self.calls.append("set_audio_per_packet")
        self.audio_per_packet = value

    def set_bandwidth(self, bandwidth):
        self.bandwidth = bandwidth
        packet_ms = round(self.audio_per_packet * 1000)
        self.encoder.bitrate = bandwidth - compat.opus_overhead_bps(packet_ms)

    def get_buffer_size(self):
        return self.buffer  # 0 by default: audio is "sent" at once

    def add_sound(self, pcm):
        self.sent.append(pcm)


class FakeChannel(dict):
    def __init__(self, mumble, channel_id, name, parent=None):
        super().__init__(channel_id=channel_id, name=name)
        if parent is not None:
            self["parent"] = parent
        self.mumble = mumble

    def move_in(self):
        self.mumble.moves.append(self["channel_id"])
        if self.mumble.allow_move:
            self.mumble.users.myself["channel_id"] = self["channel_id"]

    def send_text_message(self, message):
        if self.mumble.text_error is not None:
            raise self.mumble.text_error
        self.mumble.texts.append((self["channel_id"], message))


class FakeChannels(dict):
    def find_by_name(self, name):
        for c in self.values():
            if c["name"] == name:
                return c
        raise KeyError(name)

    def find_by_tree(self, parts):
        current = self[0]
        for name in parts:
            for c in self.values():
                if c.get("parent") == current["channel_id"] and c["name"] == name:
                    current = c
                    break
            else:
                raise KeyError(parts)
        return current


class FakeCallbacks(dict):
    def set_callback(self, name, func):
        self[name] = func


class FakeUsers(dict):
    def __init__(self):
        super().__init__()
        self.myself = {"session": 1, "channel_id": 0}
        self.myself_session = 1
        self[1] = self.myself


def pcm_at_level(level_db, duration):
    """16-bit native PCM of `duration` seconds with RMS `level_db` dBFS (None = silence)."""
    n = round(duration * 48000)
    amplitude = 0 if level_db is None else round(32768 * 10 ** (level_db / 20))
    return array("h", [amplitude, -amplitude] * (n // 2)).tobytes()


class FakeSoundChunk:
    def __init__(self, duration, target, level_db):
        self.duration = duration  # seconds, like pymumble's SoundChunk
        self.target = target
        self.pcm = pcm_at_level(level_db, duration)


class FakePermissionDenied:
    """Like pymumble_pb2.PermissionDenied (optional fields, HasField())."""

    def __init__(self, type, permission=0, channel_id=None, reason=""):
        self.type = type
        self.permission = permission
        self.channel_id = 0 if channel_id is None else channel_id
        self.reason = reason
        self._has_channel = channel_id is not None

    def HasField(self, name):
        if name != "channel_id":
            raise ValueError(name)
        return self._has_channel


DENY_TYPES = ["Text", "Permission", "SuperUser", "ChannelName", "TextTooLong"]


class FakeTextMessage:
    """The fields of a Mumble TextMessage (protobuf) that the bot uses."""

    def __init__(self, message, actor, channel_id=(), tree_id=(), session=()):
        self.message = message
        self.actor = actor
        self.channel_id, self.tree_id, self.session = channel_id, tree_id, session


class FakeMumble:
    def __init__(self, server_max_bandwidth=558000, connect_on_start=True):
        self.connect_on_start = connect_on_start  # False: server never answers
        self.callbacks = FakeCallbacks()
        self.max_bw = server_max_bandwidth
        self.allow_move = True
        self.moves: list[int] = []
        self.alive = True
        self.stopped = False
        self.sound_outputs: list[FakeSoundOutput] = []
        self.application = self.codec_profile = None
        self.receive_sound = None
        self.sound_callback_set_first = None  # was the sound callback set before receive on?
        self.texts: list[tuple[int, str]] = []  # (channel id, message) of sent chat messages
        self.text_error: Exception | None = None  # raised by send_text_message when set
        self.max_message_length = 5000  # pymumble's defaults until the server sends its own
        self.max_image_length = 131072
        self._new_connection_state()

    def _new_connection_state(self):
        # like pymumble.init_connection(): new objects for each connection
        self.connected = compat.CONN_STATE_NOT_CONNECTED
        self.users = FakeUsers()
        self.channels = FakeChannels()
        self.channels[0] = FakeChannel(self, 0, "Root")
        self.channels[5] = FakeChannel(self, 5, "Ops", parent=0)
        self.channels[7] = FakeChannel(self, 7, "Beacon", parent=5)
        self.sound_output = FakeSoundOutput(self)
        self.sound_outputs.append(self.sound_output)
        self.server_max_bandwidth = self.max_bw

    # --- pymumble API used by the bot
    def set_application_string(self, s):
        self.application = s

    def set_codec_profile(self, p):
        self.codec_profile = p

    def set_receive_sound(self, v):
        self.receive_sound = v
        if v:
            self.sound_callback_set_first = compat.CLBK_SOUND_RECEIVED in self.callbacks

    def set_bandwidth(self, bandwidth):
        if self.server_max_bandwidth is not None and bandwidth > self.server_max_bandwidth:
            bandwidth = self.server_max_bandwidth
        self.sound_output.set_bandwidth(bandwidth)

    def get_max_message_length(self):
        return self.max_message_length

    def get_max_image_length(self):
        return self.max_image_length

    def denial_type(self, n):
        return DENY_TYPES[n]

    def start(self):
        if self.connect_on_start:
            self.connect()

    def is_alive(self):
        return self.alive

    def stop(self):
        # like pymumble: closing the socket ends the loop and fires DISCONNECTED
        self.stopped = True
        if self.connected == compat.CONN_STATE_CONNECTED:
            self.disconnect()

    # --- test helpers
    def connect(self):
        self.connected = compat.CONN_STATE_CONNECTED
        self.callbacks[compat.CLBK_CONNECTED]()

    def disconnect(self):
        self.connected = compat.CONN_STATE_NOT_CONNECTED
        self.callbacks[compat.CLBK_DISCONNECTED]()

    def reconnect(self):
        self.disconnect()
        self._new_connection_state()
        self.connect()

    def lose_connection(self):
        """Disconnect without reconnecting (like a server that is down)."""
        self.disconnect()
        self._new_connection_state()

    def deny(self, denial):
        """The server refuses an action (sends PermissionDenied)."""
        self.callbacks[compat.CLBK_PERMISSION_DENIED](denial)

    def add_user(self, session, name, channel_id, user_id=None):
        self.users[session] = {"session": session, "name": name, "channel_id": channel_id}
        if user_id is not None:
            self.users[session]["user_id"] = user_id  # registered user

    def user_joins(self, session, name, channel_id):
        """A user connects to the server (pymumble: USER_CREATED callback)."""
        self.add_user(session, name, channel_id)
        if compat.CLBK_USER_CREATED in self.callbacks:
            self.callbacks[compat.CLBK_USER_CREATED](self.users[session])

    def user_moves(self, session, channel_id):
        """A user moves to another channel (pymumble: USER_UPDATED with the changes)."""
        self.users[session]["channel_id"] = channel_id
        if compat.CLBK_USER_UPDATED in self.callbacks:
            self.callbacks[compat.CLBK_USER_UPDATED](self.users[session],
                                                     {"channel_id": channel_id})

    def chat(self, actor, message, **to):
        """Receive a chat message; `to`: channel_id=[..], tree_id=[..] or session=[..]."""
        self.callbacks[compat.CLBK_TEXT_RECEIVED](FakeTextMessage(message, actor, **to))

    def talk(self, session, seconds, target=compat.AUDIO_TARGET_NORMAL, packet=0.02,
             level_db=-25):
        """Send voice packets from a user for `seconds`, in real time (blocks).

        level_db: RMS level of the audio (-25 = speech, None = digital silence).
        Like pymumble: nothing is delivered while receive_sound is off.
        """
        user = self.users[session]
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if self.receive_sound:
                chunk = FakeSoundChunk(packet, target, level_db)
                self.callbacks[compat.CLBK_SOUND_RECEIVED](user, chunk)
            time.sleep(packet)


def run_in_thread(bot, **kwargs):
    result = {}
    t = threading.Thread(target=lambda: result.setdefault("rc", bot.run(**kwargs)), daemon=True)
    t.start()
    return t, result
