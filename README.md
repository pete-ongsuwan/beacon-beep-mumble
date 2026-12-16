# mumble-beacon

A small Linux service that connects to a Mumble server as a bot user and plays a
beacon beep tone in a channel at a fixed interval.

- All settings are in a TOML config file (server, channel, interval, tone, Opus bitrate).
- Runs as a systemd service; one service instance per config file.
- Reconnects automatically, applies the audio settings again and joins the
  channel again. If someone moves the bot, it moves back before the next beep.

## How the audio works

The bot generates the beep as raw PCM (48 kHz, 16-bit, mono, sine wave with a short
fade in and fade out). The [pymumble](https://github.com/azlux/pymumble) library
encodes it with **Opus**, the voice codec of Mumble, and sends it to the server.

The Opus bitrate is set with `[audio] bitrate`. The server limits it: its `bandwidth=`
setting (in `mumble-server.ini` / `murmur.ini`) is the maximum for each user, and it
includes about 20 kbit/s of protocol overhead at 20 ms packets. If the server limit is
lower than the requested bitrate, the bot logs a warning and uses the highest bitrate
the server allows. The log line `connected; Opus bitrate ...` shows the bitrate in use.

## Requirements

- Linux with systemd
- Python 3.9 or newer (3.11+ needs no extra packages for TOML)
- libopus (`libopus0` on Debian/Ubuntu, `opus` on RHEL/AlmaLinux/Fedora)
- On the Mumble server, the bot needs these permissions in the target channel:
  **Enter** and **Speak**

## Install

```bash
sudo ./install.sh
# or choose the interpreter, e.g. on AlmaLinux 9 (default python3 is 3.9):
sudo PYTHON=python3.11 ./install.sh
```

The installer:
1. installs Python and libopus with apt or dnf,
2. creates the system user `mumblebot`,
3. installs the bot in a virtual environment in `/opt/mumble-beacon`,
4. creates `/etc/mumble-beacon/default.toml` from the example (an existing file is kept),
5. installs the systemd template unit `mumble-beacon@.service`.

Then:

```bash
sudo nano /etc/mumble-beacon/default.toml
sudo -u mumblebot /opt/mumble-beacon/venv/bin/mumble-beacon --check-config --config /etc/mumble-beacon/default.toml
sudo -u mumblebot /opt/mumble-beacon/venv/bin/mumble-beacon --once --config /etc/mumble-beacon/default.toml
sudo systemctl enable --now mumble-beacon@default
journalctl -u mumble-beacon@default -f
```

To update, run `sudo ./install.sh` again and restart the service.

To install into a folder and with a service user of your choice (git clone + venv,
without `install.sh`), follow [docs/manual-install.md](docs/manual-install.md).

## Configuration

See [config.example.toml](config.example.toml) for all settings with comments.

Without `install.sh`, you can keep the config in the repo folder: copy
`config.example.toml` to `config.toml` (git ignores this file) and run
`mumble-beacon --config config.toml`. Make it readable only by the service user,
because it can contain a password.

| Section | Key | Default | Meaning |
|---|---|---|---|
| `server` | `host` | (required) | Server name or IP address |
| | `port` | `64738` | Server port |
| | `username` | `BeaconBot` | Name shown in Mumble |
| | `password` | `""` | Server password |
| | `certfile`, `keyfile` | `""` | Client certificate and key (PEM), for a registered user |
| | `tokens` | `[]` | Access tokens |
| | `reconnect_delay` | `10` | Seconds between reconnect attempts |
| `beacon` | `channels` | (required) | List with one channel: `"/"` (root), a name (`"Beacon"`) or a path (`"Ops/Radio/Beacon"`) |
| | `interval` | `60` | Seconds from one beep to the next |
| | `start_delay` | `2` | Seconds after joining before the first beep |
| `tone` | `frequency` | `1000` | Hz |
| | `duration` | `0.3` | Seconds for one beep |
| | `volume` | `0.4` | 0.0 - 1.0 |
| | `fade_ms` | `10` | Fade in/out, avoids clicks |
| | `repeat`, `gap` | `1`, `0.15` | Beeps per beacon and silence between them |
| `audio` | `bitrate` | `40000` | Opus bitrate in bit/s (6000 - 510000, limited by the server) |
| | `frames_per_packet_ms` | `20` | 10, 20, 40 or 60 |
| | `codec_profile` | `audio` | Opus mode: `audio`, `voip`, `restricted_lowdelay` |
| `logging` | `level` | `INFO` | `DEBUG` logs every beep |
| | `pymumble_debug` | `false` | Very verbose protocol log |

A channel name without `/` finds the first channel with this name anywhere on the
server. If several channels have the same name, use the full path from the root.

## Several bots / several servers

Each config file is one bot. Create `/etc/mumble-beacon/NAME.toml` and start
`mumble-beacon@NAME`:

```bash
sudo cp /etc/mumble-beacon/default.toml /etc/mumble-beacon/ops.toml
sudo chown root:mumblebot /etc/mumble-beacon/ops.toml && sudo chmod 640 /etc/mumble-beacon/ops.toml
sudo systemctl enable --now mumble-beacon@ops
```

Use a different `username` for each bot on the same server.

## Registered bot user (optional)

If the server only allows registered users, or you want to protect the bot name:

```bash
cd /etc/mumble-beacon
sudo openssl req -x509 -newkey rsa:2048 -nodes -days 3650 \
     -keyout bot.key -out bot.pem -subj "/CN=BeaconBot"
sudo chown root:mumblebot bot.key bot.pem && sudo chmod 640 bot.key bot.pem
```

Set `certfile = "/etc/mumble-beacon/bot.pem"` and `keyfile = "/etc/mumble-beacon/bot.key"`,
then register:

```bash
sudo -u mumblebot /opt/mumble-beacon/venv/bin/mumble-beacon --register --config /etc/mumble-beacon/default.toml
```

This needs the "Register self" permission. Alternatively, an admin can register the
connected bot from a Mumble client (right-click the user > Register).

## SELinux (RHEL / Rocky / AlmaLinux)

If the service fails with `Failed at step EXEC spawning .../mumble-beacon: Permission denied`
while the same command works from a root shell, SELinux blocks systemd from running the
file. Check with:

```bash
ls -Z /path/to/venv/bin/mumble-beacon
sudo ausearch -m avc -ts recent | grep mumble    # look for: denied { execute }
```

This happens when the files have a label such as `user_tmp_t` or `user_home_t`, for
example because the repo or venv was created in `/tmp` or a home folder and then moved
(`mv` keeps the label). Use the **real path** (not a path through a symlink) in the rules:

```bash
sudo semanage fcontext -a -t usr_t "/real/path/beacon-beep-mumble(/.*)?"
sudo semanage fcontext -a -t bin_t "/real/path/beacon-beep-mumble/\.venv/bin(/.*)?"
sudo restorecon -RFv /real/path/beacon-beep-mumble
sudo systemctl restart mumble-beacon@default
```

The rule for the whole folder makes files added later (e.g. by `git pull`) get a normal
label too. `semanage` is in the `policycoreutils-python-utils` package. `install.sh`
installs to `/opt/mumble-beacon`, which already has correct labels. More details are in
[docs/manual-install.md](docs/manual-install.md#6-selinux-rhel--rocky--almalinux).

## Command line

```
mumble-beacon --config FILE              run (used by the service)
mumble-beacon --config FILE --once       connect, send one beep, exit (gives up after 30 s)
mumble-beacon --config FILE --check-config
mumble-beacon --config FILE --register
```

Exit codes: 0 OK, 1 connection or beep failed, 2 config error, 3 libopus not found
([beacon/exit_codes.py](beacon/exit_codes.py)).

If the configured channel does not exist, the bot stays connected, logs
`channel '...' not found on the server` and `beep skipped` at every beep, and joins the
channel as soon as it exists. It does not beep in another channel.

## Notes

- The bot does not verify the server's TLS certificate (most Mumble servers use
  self-signed certificates). This is the same as pymumble's default behaviour.
- pymumble 1.6.1 (latest on PyPI) uses `ssl.wrap_socket`, which was removed in
  Python 3.12. [beacon/compat.py](beacon/compat.py) replaces it, so the bot also
  works on Python 3.12+.
- pymumble sends audio through the TCP connection (no UDP). This is fine for a short beep.

## Python packages

| File | Contents |
|---|---|
| [requirements.txt](requirements.txt) | Exact versions needed to run the bot (install.sh uses it) |
| [requirements-dev.txt](requirements-dev.txt) | The above plus pytest |
| [pyproject.toml](pyproject.toml) | Package definition with the same dependencies (less strict), and the `mumble-beacon` command |

If you change a version in `requirements.txt`, also check the `dependencies` in `pyproject.toml`.

## Development

```bash
python -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt
pip install -e .
pytest
```

The tests use a fake Mumble object ([tests/fake_mumble.py](tests/fake_mumble.py)),
so they need no server and no libopus.

### Adding several channels later

The code is prepared for this: see the docstring in [beacon/targets.py](beacon/targets.py).
Add a `WhisperTarget` that sends to several channel ids with
`sound_output.set_whisper(ids, channel=True)`, return it from `create_target()` when
the list has more than one channel, and raise `MAX_CHANNELS` in
[beacon/config.py](beacon/config.py). The config format already uses a list.

## License

MIT License. See [LICENSE](LICENSE).
