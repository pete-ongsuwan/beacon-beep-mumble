"""Small fixes and helpers for pymumble 1.6.1, the latest release on PyPI.

1. pymumble calls `ssl.wrap_socket()`, which Python 3.12 removed. We give its
   module an `ssl` object whose `wrap_socket()` uses an SSLContext instead.
   Behaviour is the same as before: TLS client, server certificate NOT verified
   (Mumble servers mostly use self-signed certificates), optional client certificate.
2. The reconnect delay is a module constant in pymumble; we make it configurable.
3. The bitrate math that matches pymumble's bandwidth handling.
4. Sending a chat message without blocking.
"""

from __future__ import annotations

import ssl
import types
from typing import Any

# A pymumble_py3.Mumble object. pymumble is not imported for type hints, because
# importing it also imports opuslib, which fails when libopus is not installed.
MumbleClient = Any

# Same values as pymumble_py3.constants, copied for the same reason (this keeps
# --check-config and the tests usable without libopus).
CONN_STATE_NOT_CONNECTED = 0
CONN_STATE_CONNECTED = 2
CLBK_CONNECTED = "connected"
CLBK_DISCONNECTED = "disconnected"
CLBK_SOUND_RECEIVED = "sound_received"
CLBK_TEXT_RECEIVED = "text_received"
CLBK_USER_CREATED = "user_created"
CLBK_USER_UPDATED = "user_updated"
CLBK_PERMISSION_DENIED = "permission_denied"

# PermissionDenied.type "Permission": the `permission` field is one ACL bit.
# Names as shown in the Mumble ACL editor; only the ones the bot can need.
DENY_TYPE_PERMISSION = "Permission"
PERMISSION_NAMES = {
    0x4: "Enter",
    0x8: "Speak",
    0x100: "Whisper",
    0x200: "Text message",
    0x80000: "Register self",
}

# Target of received audio (header bits of a Mumble voice packet, as sent by the
# server): 0 = normal speech, 1 = whisper to a channel, 2 = whisper to a user,
# 31 = server loopback. pymumble has no constant for it.
AUDIO_TARGET_NORMAL = 0

# Bytes of overhead per audio packet, as counted by pymumble SoundOutput._set_bandwidth()
# for audio sent through the TCP connection (pymumble has no UDP audio):
# IP header 20 + TCP header 20 + TCP tunnel 6 + 3 per Opus frame (one frame per packet).
_OVERHEAD_BYTES_PER_PACKET = 20 + 20 + 6 + 3


def _wrap_socket(sock, keyfile=None, certfile=None, server_side=False, ssl_version=None,
                 **_ignored):
    """Stand-in for the removed `ssl.wrap_socket()`, with its old signature.

    `ssl_version` is ignored: PROTOCOL_TLS_CLIENT negotiates the best version.
    """
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    if certfile:
        ctx.load_cert_chain(certfile, keyfile or None)
    return ctx.wrap_socket(sock, server_side=server_side)


_ssl_shim = types.SimpleNamespace(
    wrap_socket=_wrap_socket,
    PROTOCOL_TLS=ssl.PROTOCOL_TLS_CLIENT,
    PROTOCOL_TLSv1=ssl.PROTOCOL_TLS_CLIENT,
)


def patch_pymumble(reconnect_delay: float) -> None:
    """Apply fixes 1 and 2 above to the pymumble module (process-wide).

    Call before creating a pymumble client. Imports pymumble, so it raises if
    libopus is missing.
    """
    import pymumble_py3.mumble as pm

    pm.ssl = _ssl_shim
    pm.PYMUMBLE_CONNECTION_RETRY_INTERVAL = reconnect_delay


def send_text(mumble: MumbleClient, text: str, *, channel_id: int | None = None,
              session: int | None = None) -> None:
    """Queue a chat message to a channel, or a private one to a user (by session id).

    Never blocks. pymumble's own send_text_message() waits until its thread has sent
    the message, which can be forever when the connection is lost at that moment.
    """
    from pymumble_py3 import messages  # lazy: importing it needs libopus

    if session is not None:
        cmd = messages.TextPrivateMessage(session, text)
    else:
        cmd = messages.TextMessage(mumble.users.myself_session, channel_id, text)
    # Not execute_command(): it waits for the connection, even with blocking=False.
    mumble.commands.new_cmd(cmd)


def opus_overhead_bps(packet_ms: int) -> int:
    """Protocol overhead in bit/s that pymumble subtracts from the bandwidth.

    Computed exactly like pymumble (from the packet length in seconds), so that
    the Opus bitrate the bot asks for is the one pymumble gives to the encoder.
    """
    packet_seconds = packet_ms / 1000
    return int(_OVERHEAD_BYTES_PER_PACKET * 8 / packet_seconds)


def max_opus_bitrate(server_max_bandwidth: int, packet_ms: int) -> int:
    """Highest Opus bitrate the server allows at this packet length (never negative)."""
    return max(server_max_bandwidth - opus_overhead_bps(packet_ms), 0)
