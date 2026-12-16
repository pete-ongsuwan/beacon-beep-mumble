"""Small fixes for pymumble 1.6.1, the latest release on PyPI.

1. pymumble calls `ssl.wrap_socket()`, which Python 3.12 removed. We give its
   module an `ssl` object whose `wrap_socket()` uses an SSLContext instead.
   Behaviour is the same as before: TLS client, server certificate NOT verified
   (Mumble servers mostly use self-signed certificates), optional client certificate.
2. The reconnect delay is a module constant in pymumble; we make it configurable.
"""

from __future__ import annotations

import ssl
import types

# Same values as pymumble_py3.constants. They are copied here because importing
# pymumble also imports opuslib, which fails when libopus is not installed
# (this keeps --check-config and the tests usable without libopus).
CONN_STATE_NOT_CONNECTED = 0
CONN_STATE_AUTHENTICATING = 1
CONN_STATE_CONNECTED = 2
CONN_STATE_FAILED = 3
CLBK_CONNECTED = "connected"
CLBK_DISCONNECTED = "disconnected"


def _wrap_socket(sock, keyfile=None, certfile=None, server_side=False, ssl_version=None,
                 **_ignored):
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
    import pymumble_py3.mumble as pm

    pm.ssl = _ssl_shim
    pm.PYMUMBLE_CONNECTION_RETRY_INTERVAL = reconnect_delay


def opus_overhead_bps(packet_seconds: float) -> int:
    """Protocol overhead that pymumble subtracts from the bandwidth to get the Opus bitrate.

    Same formula as pymumble SoundOutput._set_bandwidth() for audio sent over TCP
    (pymumble has no UDP audio): IP 20 + TCP 20 + tunnel 6 + 3 per frame, with
    one Opus frame per packet.
    """
    per_packet = 20 + 3 + 20 + 6
    return int(per_packet * 8 / packet_seconds)
