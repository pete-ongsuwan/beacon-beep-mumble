"""A small stand-in for pymumble_py3.Mumble, enough for BeaconBot."""

from __future__ import annotations

import threading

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
        return 0.0  # audio is "sent" at once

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

    def set_bandwidth(self, bandwidth):
        if self.server_max_bandwidth is not None and bandwidth > self.server_max_bandwidth:
            bandwidth = self.server_max_bandwidth
        self.sound_output.set_bandwidth(bandwidth)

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


def run_in_thread(bot, **kwargs):
    result = {}
    t = threading.Thread(target=lambda: result.setdefault("rc", bot.run(**kwargs)), daemon=True)
    t.start()
    return t, result
