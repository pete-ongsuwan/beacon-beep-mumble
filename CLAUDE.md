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

**libopus is not installed on Windows**, so the bot itself cannot connect from here (it exits with code 3). `test_constants_match_pymumble` is skipped for the same reason. For a real-server test from Windows, put an `opus.dll` folder first on `PATH` for that one command only (it was done with the DLL from the PyOgg wheel, extracted to the scratchpad, after the user approved it); in Git Bash write the folder as `/c/...`, because `C:/...` breaks at the `:` separator. The user's local test config is `config.toml` (git-ignored, own bot user name, contains the password; never print or commit it). Unit tests cannot replace this: the real-server test found a flaw (false "disconnected" warning on normal exit) that the fake did not show. Real tests run on Linux. The bot is confirmed working on a production Rocky Linux server (Python 3.11 venv, manual install without `install.sh`, SELinux enforcing; see the SELinux section of README.md). On RHEL-family systems the default `python3` may be 3.9, which is too old: install `python3.11` and create the venv with it.

## Architecture

### Threads and the connection lifecycle ([beacon/bot.py](beacon/bot.py))

- `pymumble.Mumble` is a `threading.Thread`. It owns the socket, sends queued audio and runs callbacks. The bot runs it as a **daemon** thread, and the main thread runs `BeaconBot._loop()`.
- The main loop polls the connection state; it does not block in pymumble's `is_ready()`/`execute_command()` while the bot is disconnected, so SIGTERM stays responsive.
- The `CONNECTED` callback (pymumble thread) only increments `self._connections`. The main loop sees the counter change (`_handle_connection_change()`) and calls `_setup_connection()`. This is the single place where per-connection settings are applied.
- `_loop()` only orders small steps: `_handle_not_connected()` (forgets the schedule, warns every 60 s counted from the disconnection), `_handle_connection_change()`, `_roger_if_due()`, `_return_to_channel_if_due()` (roger-only mode), `_announce_if_due()`, `_beep_if_due()`, `_sleep_until_next_check()`. Loop state lives in `_connection_ready`, `_next_beep` (None = no beacon scheduled: not connected, or `[beacon] interval = 0`) and `_disconnected_since`. `--once` gives up after `CONNECT_TIMEOUT`.
- All "poll until a condition, a timeout or stop" waits use `waiting.wait_until()` with the bot's `stop_event`, so SIGTERM ends any wait at once. Do not add `time.sleep()` loops.
- **pymumble's `init_connection()` creates new `users`, `channels` and `sound_output` objects and resets the bandwidth on every reconnect.** So audio settings and channel join must be applied again after each reconnect. Do not cache these objects.
- If the pymumble thread dies (e.g. `ConnectionRejectedError` on a wrong password), `run()` returns 1 so that systemd restarts the bot. With `reconnect=True`, plain network failures retry forever and do not kill the thread.

### Roger beep ([beacon/roger.py](beacon/roger.py))

Optional (`[roger] enabled`, off by default, never with `--once`/`--register`). The bot calls `set_receive_sound(True)` and gets a `sound_received` callback per voice packet in the pymumble thread. `_on_sound_received()` only filters (target 0 = normal speech, `ignore_users` case-insensitive, own channel unless `link_channel`) and records the time in `RogerMonitor`; it catches all errors, because an exception there would end the pymumble thread. The main thread polls `RogerMonitor.poll()` and sends the roger beep, so only the main thread ever sends audio.
- **The end of a transmission is a timer** (`hang_time` without packets across all talkers = one busy period). **`min_transmission` counts seconds of sound** (packets with RMS `>= voice_level_db`, computed by `roger.pcm_level_db()` in the pymumble thread), not packets: the real-server trace showed that the Mumble client sends 1-2 s of silent packets (-60 to -70 dBFS) after a short push-to-talk click, so counting packets gave clicks a roger beep. Speech was -29 to -37 dBFS. This also stops roger bots answering each other. Do not switch to the protocol's terminator flag: pymumble 1.6.1 reads it inverted for Opus, does not pass it to callbacks and drops the empty last packet.
- **Set the `sound_received` callback before `set_receive_sound(True)`.** Without a callback, pymumble queues every decoded packet per user and nobody reads it (memory leak).
- While listening, the main loop sleeps at most `ROGER_POLL` (50 ms), because no callback wakes it. `RogerMonitor` takes times as arguments, so `tests/test_roger.py` needs no sleeps.
- Beacon interaction: `skip_beacon` skips a beacon that is due while `is_busy()`; a due beacon waits up to `BEACON_WAIT_FOR_ROGER` for a playing roger beep. Roger-only mode (`interval = 0`) has no beacon to move the bot back, so `_return_to_channel_if_due()` checks every `CHANNEL_CHECK_EVERY` (30 s). The roger beep is sent only if `Target.is_ready()` (bot in its channel; this check never moves the bot).

### Startup chat message and refused actions

`start_delay` after the first connection, `_announce_if_due()` posts one chat message in the bot's channel: `startup_line()` (`mumble-beacon <version> started: Beacon every 60 s, Roger beep ON`; no tone details, user decision) plus `<br>` and `[chat] announcement`. User decisions: the version line is always sent (no on/off key); it is sent **once per run**, not after a reconnect (`_announce_pending`; a reconnect before it was sent restarts the delay); not with `--once`/`--register`. The announcement is raw HTML (not escaped, so users can format it); only the version line is escaped. It waits (retry every `ANNOUNCE_RETRY`) until `Target.is_ready()`, and is sent with `Target.send_text()`. If the message is longer than the server limit (`text_limit()`, same rule as pymumble: image messages use the image limit), the bot warns and sends the version line alone. pymumble only logs a refused action (`PermissionDenied`) at debug level, so `_on_permission_denied()` logs a warning via `describe_denial()` (ACL bit names in `compat.PERMISSION_NAMES`); like all pymumble-thread callbacks it must never raise.

### Bitrate vs. bandwidth

pymumble has no bitrate setting: `Mumble.set_bandwidth()` sets a total that includes protocol overhead, is capped by the server's `max_bandwidth`, and the Opus bitrate is `bandwidth - overhead`. The config `[audio] bitrate` means the real Opus bitrate, so the bot calls `set_bandwidth(bitrate + compat.opus_overhead_bps(packet_ms))`. All bitrate math is in `compat.py` (`opus_overhead_bps`, `max_opus_bitrate`; packet lengths in **ms**) and must stay identical to pymumble's formula. Do not set `encoder.bitrate` directly: pymumble recreates the encoder when the server sends `CodecVersion` (e.g. when other clients join) and would lose it.

### pymumble compatibility ([beacon/compat.py](beacon/compat.py))

- pymumble 1.6.1 (latest on PyPI, pins `protobuf==3.12.2`) calls `ssl.wrap_socket`, removed in Python 3.12. `patch_pymumble()` replaces the `ssl` name inside `pymumble_py3.mumble` with a shim (TLS client, no certificate verification, as before). It also makes the reconnect delay configurable by overwriting a module constant.
- Importing `pymumble_py3` imports `opuslib`, which **raises at import time if libopus is missing**. Therefore pymumble is only imported lazily (in `bot._create_pymumble` and `__main__`), and the pymumble constants the bot needs are copied into `compat.py`. Keep `config.py`, `tone.py`, `targets.py` and the tests free of pymumble imports; use the `compat.MumbleClient` alias (= `Any`) for type hints.

### Targets: extension point for several channels ([beacon/targets.py](beacon/targets.py))

`BeaconBot` never moves the bot itself; it calls `Target.reset()` after each connection, `Target.prepare()` before each beep, `Target.is_ready()` (no side effects) before a roger beep and the startup message, and `Target.send_text()` for the startup message (a WhisperTarget would send it to every channel). A target logs *why* it is not ready; only the bot logs "beep skipped" (and not while stopping). A missing channel is not fatal: the bot keeps running, beeps nowhere ("not found" + "beep skipped" at every interval) and joins once the channel exists. There is deliberately **no fallback** to root or another channel (user decision: a fallback would hide typos and beep in busy channels); do not add one unless asked. Version 1 has only `ChannelTarget` (moves the bot into the channel and waits for the server to confirm). Multi-channel support is planned: add a `WhisperTarget` using `sound_output.set_whisper(ids, channel=True)`, return it from `create_target()`, and raise `MAX_CHANNELS` in `config.py`. The config already uses a list (`[beacon] channels`). The module docstring has the details. User decision: the current version sends the beacon to **one channel only**, and the roger beep works in that channel (plus linked channels with `link_channel`); WhisperTarget stays possible later. A whisper setting applies to all audio the bot sends, so a WhisperTarget must whisper only the beacon and remove the whisper for the roger beep (switch only when the sound buffer is empty). For several channels with roger beeps today: one bot instance per channel, or linked channels.

### Config ([beacon/config.py](beacon/config.py))

TOML → one dataclass per section (`_build`) → `_normalize` → `_validate` (one `_validate_<section>` per section). Unknown sections/keys are errors. A client certificate is loaded once during validation, so a bad cert is a config error (exit 2) and not a failure inside the pymumble thread. Types are checked from the dataclass annotation **strings** (`from __future__ import annotations`), using the `_TYPE_CHECKS` map (one check function per annotation string), so a new field type must be added there. Adding a config key means changing: the dataclass field, `_validate()`, [config.example.toml](config.example.toml), the table in README.md, and `tests/test_config.py`. `ToneConfig` field names must match the `make_beep()` parameters (`BeaconBot` calls `make_beep(**asdict(cfg.tone))`). `frequency` and `duration` are `list[float]` (one value per beep): `_check_types()` turns a TOML number into a 1-item list, so code always sees lists. The rule for picking each beep's value (1 value = every beep, extra values ignored, 2+ values but fewer than `repeat` = config error) lives only in `tone.per_beep()`; use `ToneConfig.frequencies()`/`durations()`, never index the lists directly. `test_single_values_sound_unchanged` holds sha256 fingerprints of `make_beep()` output from before lists existed: single values must keep producing the identical sound. `[roger_tone]` is `RogerToneConfig`, a subclass of `ToneConfig` that only changes defaults (two-tone 800/1200 Hz); both share `_validate_tone_values()`, and only `[tone]` has the "shorter than interval" check (skipped when `interval = 0`).

### Tests

[tests/fake_mumble.py](tests/fake_mumble.py) imitates the parts of pymumble the bot uses, including the per-connection object reset (`reconnect()`), a lost connection (`lose_connection()`) and a server that never answers (`connect_on_start=False`). When the bot starts using another pymumble API, add it to the fake. Tests that need shorter timeouts monkeypatch the module constants in `beacon.bot` (e.g. `NOT_CONNECTED_WARN_EVERY`, `CONNECT_TIMEOUT`).

## Conventions and constraints

- Python 3.11 is the minimum (`requires-python` in pyproject.toml, checked by `install.sh`, which also re-creates a venv from an older Python). `tomllib` is used directly; there is no `tomli` fallback.
- Dependencies are listed twice: [requirements.txt](requirements.txt) (used by `install.sh`) pins every package exactly, [pyproject.toml](pyproject.toml) lists only the direct dependency `pymumble==1.6.1`. Keep the `pymumble` version the same in both, and add any new direct dependency to both.
- `.sh`, `.service`, `.toml` and `.py` files must keep LF line endings ([.gitattributes](.gitattributes)); the files are written on Windows but run on Linux.
- Exit codes are part of the interface (used by systemd and documented in README): 0 OK, 1 connection/beep failure, 2 config error, 3 libopus missing. Use the constants in [beacon/exit_codes.py](beacon/exit_codes.py), not bare numbers.
- Deployed layout (from `install.sh`): code and venv in `/opt/mumble-beacon`, configs in `/etc/mumble-beacon` (owned by `root:mumblebot`, mode 640 because they can hold passwords), service user `mumblebot`.
