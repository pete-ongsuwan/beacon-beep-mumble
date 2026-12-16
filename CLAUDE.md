# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

`mumble-beacon`: a Python bot that connects to a Mumble server (via `pymumble`) and plays a generated beep tone in one channel at a fixed interval. It is deployed on Linux as a systemd template service (`mumble-beacon@NAME` → `/etc/mumble-beacon/NAME.toml`). The user-facing docs are in [README.md](README.md).

## Commands

Development happens on Windows; the target is Linux (Debian/Ubuntu or RHEL/AlmaLinux). The local venv is `.venv` (Windows paths shown; on Linux use `.venv/bin/`).

```bash
python -m venv .venv
.venv/Scripts/python -m pip install -r requirements-dev.txt
.venv/Scripts/python -m pip install -e .

.venv/Scripts/python -m pytest -q                                  # all tests
.venv/Scripts/python -m pytest tests/test_bot.py::test_once_joins_channel_sets_bitrate_and_beeps -q
.venv/Scripts/python -m pytest -k reconnect -q

.venv/Scripts/mumble-beacon --check-config --config config.example.toml   # validate + print config
.venv/Scripts/mumble-beacon --once --config test.toml                     # connect, one beep, exit
bash -n install.sh                                                        # syntax check the installer
```

There is no linter or formatter configured.

**libopus is not installed on Windows**, so the bot itself cannot connect from here (it exits with code 3). `test_constants_match_pymumble` is skipped for the same reason. For a real-server test from Windows, put an `opus.dll` folder first on `PATH` for that one command only (it was done with the DLL from the PyOgg wheel, extracted to the scratchpad, after the user approved it); in Git Bash write the folder as `/c/...`, because `C:/...` breaks at the `:` separator. The user's local test config is `config.toml` (git-ignored, own bot user name, contains the password; never print or commit it). Unit tests cannot replace this: the real-server test found a flaw (false "disconnected" warning on normal exit) that the fake did not show. Real tests run on Linux. The bot is confirmed working on a production Rocky Linux server (Python 3.11 venv, manual install without `install.sh`, SELinux enforcing; see the SELinux section of README.md). On RHEL-family systems the default `python3` may be 3.9: it works (uses `tomli`), but a 3.11+ venv is preferred.

## Architecture

### Threads and the connection lifecycle ([beacon/bot.py](beacon/bot.py))

- `pymumble.Mumble` is a `threading.Thread`. It owns the socket, sends queued audio and runs callbacks. The bot runs it as a **daemon** thread, and the main thread runs `BeaconBot._loop()`.
- The main loop polls the connection state; it does not block in pymumble's `is_ready()`/`execute_command()` while the bot is disconnected, so SIGTERM stays responsive.
- The `CONNECTED` callback (pymumble thread) only increments `self._connections`. The main loop sees the counter change (`_handle_connection_change()`) and calls `_setup_connection()`. This is the single place where per-connection settings are applied.
- `_loop()` only orders small steps: `_handle_not_connected()` (forgets the schedule, warns every 60 s counted from the disconnection), `_handle_connection_change()`, `_beep_if_due()`, `_sleep_until_next_check()`. Loop state lives in `_next_beep` (None = not set up for this connection) and `_disconnected_since`. `--once` gives up after `CONNECT_TIMEOUT`.
- All "poll until a condition, a timeout or stop" waits use `waiting.wait_until()` with the bot's `stop_event`, so SIGTERM ends any wait at once. Do not add `time.sleep()` loops.
- **pymumble's `init_connection()` creates new `users`, `channels` and `sound_output` objects and resets the bandwidth on every reconnect.** So audio settings and channel join must be applied again after each reconnect. Do not cache these objects.
- If the pymumble thread dies (e.g. `ConnectionRejectedError` on a wrong password), `run()` returns 1 so that systemd restarts the bot. With `reconnect=True`, plain network failures retry forever and do not kill the thread.

### Bitrate vs. bandwidth

pymumble has no bitrate setting: `Mumble.set_bandwidth()` sets a total that includes protocol overhead, is capped by the server's `max_bandwidth`, and the Opus bitrate is `bandwidth - overhead`. The config `[audio] bitrate` means the real Opus bitrate, so the bot calls `set_bandwidth(bitrate + compat.opus_overhead_bps(packet_ms))`. All bitrate math is in `compat.py` (`opus_overhead_bps`, `max_opus_bitrate`; packet lengths in **ms**) and must stay identical to pymumble's formula. Do not set `encoder.bitrate` directly: pymumble recreates the encoder when the server sends `CodecVersion` (e.g. when other clients join) and would lose it.

### pymumble compatibility ([beacon/compat.py](beacon/compat.py))

- pymumble 1.6.1 (latest on PyPI, pins `protobuf==3.12.2`) calls `ssl.wrap_socket`, removed in Python 3.12. `patch_pymumble()` replaces the `ssl` name inside `pymumble_py3.mumble` with a shim (TLS client, no certificate verification, as before). It also makes the reconnect delay configurable by overwriting a module constant.
- Importing `pymumble_py3` imports `opuslib`, which **raises at import time if libopus is missing**. Therefore pymumble is only imported lazily (in `bot._create_pymumble` and `__main__`), and the pymumble constants the bot needs are copied into `compat.py`. Keep `config.py`, `tone.py`, `targets.py` and the tests free of pymumble imports; use the `compat.MumbleClient` alias (= `Any`) for type hints.

### Targets: extension point for several channels ([beacon/targets.py](beacon/targets.py))

`BeaconBot` never moves the bot itself; it calls `Target.reset()` after each connection and `Target.prepare()` before each beep. A target logs *why* it is not ready; only the bot logs "beep skipped" (and not while stopping). A missing channel is not fatal: the bot keeps running, beeps nowhere ("not found" + "beep skipped" at every interval) and joins once the channel exists. There is deliberately **no fallback** to root or another channel (user decision: a fallback would hide typos and beep in busy channels); do not add one unless asked. Version 1 has only `ChannelTarget` (moves the bot into the channel and waits for the server to confirm). Multi-channel support is planned: add a `WhisperTarget` using `sound_output.set_whisper(ids, channel=True)`, return it from `create_target()`, and raise `MAX_CHANNELS` in `config.py`. The config already uses a list (`[beacon] channels`). The module docstring has the details.

### Config ([beacon/config.py](beacon/config.py))

TOML → one dataclass per section (`_build`) → `_normalize` → `_validate` (one `_validate_<section>` per section). Unknown sections/keys are errors. A client certificate is loaded once during validation, so a bad cert is a config error (exit 2) and not a failure inside the pymumble thread. Types are checked from the dataclass annotation **strings** (`from __future__ import annotations`), using the `_TYPES` map, so a new field type must be added there. Adding a config key means changing: the dataclass field, `_validate()`, [config.example.toml](config.example.toml), the table in README.md, and `tests/test_config.py`. `ToneConfig` field names must match the `make_beep()` parameters (`BeaconBot` calls `make_beep(**asdict(cfg.tone))`).

### Tests

[tests/fake_mumble.py](tests/fake_mumble.py) imitates the parts of pymumble the bot uses, including the per-connection object reset (`reconnect()`), a lost connection (`lose_connection()`) and a server that never answers (`connect_on_start=False`). When the bot starts using another pymumble API, add it to the fake. Tests that need shorter timeouts monkeypatch the module constants in `beacon.bot` (e.g. `NOT_CONNECTED_WARN_EVERY`, `CONNECT_TIMEOUT`).

## Conventions and constraints

- Python 3.9+ must keep working: no `match`, and no `X | Y` types outside annotations.
- Dependencies are listed twice: exact versions in [requirements.txt](requirements.txt) (used by `install.sh`) and ranges in [pyproject.toml](pyproject.toml). Keep them in sync.
- `.sh`, `.service`, `.toml` and `.py` files must keep LF line endings ([.gitattributes](.gitattributes)); the files are written on Windows but run on Linux.
- Exit codes are part of the interface (used by systemd and documented in README): 0 OK, 1 connection/beep failure, 2 config error, 3 libopus missing. Use the constants in [beacon/exit_codes.py](beacon/exit_codes.py), not bare numbers.
- Deployed layout (from `install.sh`): code and venv in `/opt/mumble-beacon`, configs in `/etc/mumble-beacon` (owned by `root:mumblebot`, mode 640 because they can hold passwords), service user `mumblebot`.
