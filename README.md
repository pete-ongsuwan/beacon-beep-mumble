# mumble-beacon

A small Linux service that connects to a Mumble server as a bot user and plays a
beacon beep tone in a channel at a fixed interval or at fixed minutes of every hour.

- All settings are in a TOML config file (server, channel, interval, tone, Opus bitrate).
- Optional **roger beep**: a short beep after someone in the channel stops talking.
  The periodic beacon can be turned off for a roger-only bot.
- At startup, the bot posts its version and settings in the channel chat, with an
  optional announcement text (HTML), which can also be repeated when users enter.
- Optional **voice history**: records who talked, when and how long in an SQLite file;
  the chat command `/history` shows the last minutes.
- Optional **chat commands**: the bot answers `/version`, `/date`, `/status`, `/history`
  and `/help`.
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
- Python 3.11 or newer
- libopus (`libopus0` on Debian/Ubuntu, `opus` on RHEL/AlmaLinux/Fedora)
- tzdata (usually installed already), only for `[beacon] time_zone` names other than `"UTC"`
- On the Mumble server, the bot needs these permissions in the target channel:
  **Enter**, **Speak** and **Text message** (for the startup chat message
  and chat commands).
  The bot logs a warning when the server refuses an action, e.g.
  `the server refused an action: no 'Text message' permission in channel 'Beacon'`

## Install

```bash
sudo ./install.sh
# where the default python3 is older than 3.11, install 3.11 and choose it,
# e.g. on AlmaLinux/Rocky 9 (default python3 is 3.9):
sudo dnf install python3.11
sudo PYTHON=python3.11 ./install.sh
```

The installer:
1. installs Python, libopus and tzdata with apt or dnf,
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

Only `[server] host` is required. Every other key, and every section except
`[server]`, can be left out; the default below is then used. A config with only
`host` beeps in the root channel every 60 s.

| Section | Key | Default | Meaning |
|---|---|---|---|
| `server` | `host` | (required) | Server name or IP address |
| | `port` | `64738` | Server port |
| | `username` | `BeaconBot` | Name shown in Mumble |
| | `password` | `""` | Server password |
| | `certfile`, `keyfile` | `""` | Client certificate and key (PEM), for a registered user |
| | `tokens` | `[]` | Access tokens |
| | `reconnect_delay` | `10` | Seconds between reconnect attempts |
| `beacon` | `channels` | `["/"]` | List with one channel: `"/"` (root), a name (`"Beacon"`) or a path (`"Ops/Radio/Beacon"`) |
| | `interval` | `60` | Seconds from one beep to the next; `0` = no periodic beacon (needs `[roger] enabled`). Not used with `clock_mode` |
| | `start_delay` | `5` | Seconds after joining before the first beep and the startup chat message. With `clock_mode`, only for the message |
| | `clock_mode` | `false` | `false` = beep every `interval` seconds; a list of minutes = beep at these minutes of every hour (see below) |
| | `time_zone` | `"UTC"` | IANA time zone name for `clock_mode` and for the times in chat replies, e.g. `"Asia/Bangkok"` |
| `tone` | `frequency` | `1000` | Hz: a number, or a list with one value per beep (see below) |
| | `duration` | `0.22` | Seconds per beep: a number, or a list with one value per beep |
| | `volume` | `0.4` | 0.0 - 1.0 |
| | `fade_ms` | `10` | Fade in/out, avoids clicks |
| | `repeat`, `gap` | `1`, `0.15` | Beeps per beacon and silence between them |
| `roger` | `enabled` | `false` | Listen to the channel and send a roger beep after each transmission |
| | `hang_time` | `0.3` | Seconds without voice packets that end a transmission (0.1 - 5) |
| | `min_transmission` | `0.5` | Seconds of sound a transmission needs for a roger beep (0 - 60) |
| | `voice_level_db` | `-40` | Packets quieter than this (dBFS) count as silence (-90 - 0) |
| | `ignore_users` | `[]` | User names to ignore, not case-sensitive (e.g. other bots) |
| | `skip_beacon` | `true` | Skip a beacon that is due while someone is talking; `false` = play it anyway |
| | `link_channel` | `true` | Also react to users in linked channels; `false` = only the bot's own channel |
| `roger_tone` | (same keys as `tone`) | `[800, 1200]` Hz, `[0.08, 0.1]` s, volume `0.5`, `5` ms, repeat `2`, gap `0.04` | Sound of the roger beep, at most 2 s in total |
| `audio` | `bitrate` | `40000` | Opus bitrate in bit/s (6000 - 510000, limited by the server) |
| | `frames_per_packet_ms` | `20` | 10, 20, 40 or 60 |
| | `codec_profile` | `audio` | Opus mode: `audio`, `voip`, `restricted_lowdelay` |
| `chat` | `announcement` | `""` | Extra text (HTML allowed) after the version line of the startup chat message; `""` = none |
| | `announce_when_login` | `false` | Also post the announcement `start_delay` seconds after users enter the channel; any value other than `true` counts as `false` |
| | `command_enabled` | `false` | Answer chat commands (see [Chat commands](#chat-commands)) |
| `history` | `enabled` | `false` | Record transmissions in an SQLite file (see [Voice history](#voice-history)) |
| | `file` | `history.sqlite` | The file; a relative path is relative to the folder of the config file |
| | `keep_days` | `90` | Delete rows older than this, at start and once a day; `0` = keep all |
| `logging` | `level` | `INFO` | `DEBUG` logs every beep |
| | `pymumble_debug` | `false` | Very verbose protocol log |

A channel name without `/` finds the first channel with this name anywhere on the
server. If several channels have the same name, use the full path from the root.

### Startup chat message

`start_delay` seconds after the service starts, the bot posts one message in its
channel's chat, which every user in that channel can see:

```
mumble-beacon 0.4.1 started: Beacon every 60 s, Roger beep ON
```

- `[chat] announcement` adds your own text on a new line of the same message.
  It is sent as HTML, so `<b>`, `<a href="...">` and `<br>` (line break) work;
  write `&lt;`, `&gt;` and `&amp;` for the characters `<`, `>` and `&`.
  See the example below.
- The message is sent once per service start, not after a reconnect. If the bot is
  not in its channel at that moment, the message waits until it is.
- If the message is longer than the server allows (`textmessagelength`, 5000 by
  default; messages with an image use `imagemessagelength`), the bot logs a
  warning and sends only the version line.
- Only users in the bot's own channel see it (not subchannels or linked channels).
- `--once` sends no chat message.

**Repeat the announcement for new users:** with `[chat] announce_when_login = true`,
the bot posts the announcement (without the version line) again `start_delay` seconds
after a user enters its channel, by connecting into it or by moving in. Each new entry
restarts the delay, so several users who enter one after the other get one
announcement. Example with `start_delay = 5`: users enter at second 0, 2, 3, 10 and 20;
the announcement is posted at second 8, 15 and 25.
- Not for the bot itself, users in `[roger] ignore_users`, users who are already in the
  channel when the bot connects, or entries before the startup message (it contains
  the announcement already).
- Nothing is posted when `announcement` is empty.
- Any value other than `true` (e.g. `"yes"`) counts as `false`; the bot logs a warning.

Example of an announcement with several lines:

```toml
[chat]
announcement = """
<b>Welcome to the PUBLIC channel</b><br>
Weekly net: every Saturday at 20:00<br>
Rules &amp; info: <a href="https://example.com">example.com</a><br>
Type /help to see the bot commands
"""
```

- Only `<br>` starts a new line in the chat; the line breaks in the config file do not.
  Use `<br><br>` for an empty line.
- Inside `"""`, write `\\` for one backslash.
- The Mumble server needs `allowhtml=true` in its config (the default). With
  `allowhtml=false`, it removes HTML from chat messages, so line breaks, also those in
  the `/help` reply, can be lost.

### Beacon at fixed minutes (clock mode)

Set `[beacon] clock_mode` to a list of minutes to beep by the clock instead of every
`interval` seconds:

```toml
clock_mode = [0, 10, 20, 30, 40, 50]   # every 10 minutes, starting at the full hour
time_zone = "Asia/Bangkok"
```

- `[0]` beeps at every full hour. `interval` is not used (the beacon is also on
  with `interval = 0`), and `start_delay` only for the startup chat message.
- Minutes are whole numbers. They are taken modulo 60 (`75` is `15`), then sorted, and
  duplicates are removed. An empty list or another value is a config error.
- After a start or reconnect, the bot waits for the next minute in the list. It does not
  make up for missed beeps.
- The whole beep must be shorter than the shortest time between two minutes in the list.
- `time_zone` only changes the time of the beep in zones that are not a whole number of
  hours from UTC, e.g. `"Asia/Kolkata"` (+5:30). It is also used for the beacon
  time in the log and for the times in chat replies. An unknown name is a config error.
  Names other than `"UTC"` need the system package `tzdata`.
- The beep is as exact as the system clock, so keep it synchronized (NTP).
- With `[roger] skip_beacon = true`, a beacon skipped because someone is talking is not
  sent until the next minute in the list: with `[0]`, that is an hour later.

### Different tones per beep

In `[tone]` and `[roger_tone]`, `frequency` and `duration` take one value per beep:

```toml
repeat = 2
frequency = [800, 1200]
duration = [0.08, 0.1]
gap = 0.04             # 800 Hz for 80 ms, 40 ms silence, 1200 Hz for 100 ms
```

- A single value (`1000` or `[1000]`) is used for every beep.
- A list with 2 or more values needs at least `repeat` values; with fewer, the config
  check fails.
- Values after the first `repeat` are ignored: with `repeat = 1`, the list above
  plays only 800 Hz for 80 ms.
- `volume`, `fade_ms` and `gap` are single values. `fade_ms` must be at most half of
  the shortest duration.

## Roger beep

With `[roger] enabled = true`, the bot listens to its channel. When someone stops
talking, it sends the `[roger_tone]` beep in the same channel.

- **End of a transmission:** no voice packet from anyone for `hang_time` seconds.
  Several people talking at the same time count as one transmission, and get one
  roger beep. The roger beep follows about `hang_time` seconds after the last packet.
- **Sound, not packets:** a transmission needs at least `min_transmission` seconds
  of audio at or above `voice_level_db`. After a short push-to-talk click, the Mumble
  client keeps sending packets for a second or two, but they contain silence (about
  -60 to -70 dBFS); counting them would give clicks a roger beep. Speech is usually
  about -20 to -40 dBFS (Mumble's automatic gain control). If quiet talkers get no
  roger beep, lower `voice_level_db` (e.g. -50); if noise gives roger beeps, raise it.
- **Ignored:** transmissions with too little sound (this also stops two roger bots
  from answering each other's beeps), whispers and shouts, users in
  `ignore_users`, and, with `link_channel = false`, users in linked channels. The
  bot never hears its own audio.
- **Linked channels:** the server sends the bot speech from its own channel and
  from linked channels. The roger beep is also heard in the linked channels, as
  for any other user.
- **Beacon while someone talks:** with `skip_beacon = true` that beacon is skipped
  (log: `channel is busy; beacon skipped`) and the next one plays at its normal
  time. If a roger beep is playing when a beacon is due, the beacon follows it.
- **Roger only:** set `[beacon] interval = 0` (and leave `clock_mode = false`).
  The bot joins the channel and only sends roger beeps. A missing channel is logged
  every 30 seconds.
- **Moved to another channel:** the bot skips roger beeps there. It moves back before the
  next beacon; in roger-only mode and clock mode within 30 seconds.
- **Permissions:** the bot needs **Speak** in the channel, and it must not be
  deafened. Listening costs some CPU, because pymumble decodes every received
  voice packet.
- `--once` does not listen; it only sends one beacon beep (also with `interval = 0`, and
  without waiting for a `clock_mode` minute).

## Voice history

With `[history] enabled = true`, the bot listens to its channel and records each
transmission in an SQLite file. The roger beep can be on or off.

- **What counts as a transmission:** the same `[roger]` settings as for the roger beep
  (`hang_time`, `min_transmission`, `voice_level_db`, `ignore_users`, `link_channel`),
  but for **each speaker separately**: two people talking at the same time give two
  rows. Push-to-talk clicks and very short transmissions are not recorded.
- **The file:** `history.sqlite` in the folder of the config file, or `[history] file`
  (a relative path is relative to the folder of the config file).
  The bot creates it when it is missing. If it cannot be created or written (missing
  folder, no write permission), the bot logs a warning and keeps beeping without
  history. Rows older than `keep_days` are deleted at start and once a day.
- **Write access:** the service user needs write access to the **folder** of the file
  (SQLite creates a temporary journal file next to it), and the systemd unit must allow
  writing there, because `ProtectSystem=strict` makes the whole file system read-only
  for the service:
  - manual install: `file = "data/history.sqlite"`, a `data` folder owned by the service
    user and `ReadWritePaths=APP_DIR/data` in the unit; or
    `file = "/var/lib/mumble-beacon/history.sqlite"` and `StateDirectory=mumble-beacon`
    (step by step in [docs/manual-install.md](docs/manual-install.md#voice-history-file)).
    Avoid the file directly next to `config.toml`: the service would need write access
    to its own code folder,
  - `install.sh` layout: the configs are in `/etc`, which stays read-only; use
    `file = "/var/lib/mumble-beacon/<name>.sqlite"` (the unit creates
    `/var/lib/mumble-beacon` for the service user with `StateDirectory=`).
- **Privacy:** the file stores who talked and when. Everyone in the channel can hear
  this anyway, but it is now kept for `keep_days`.

Table `transmissions`, one row per transmission:

| Column | Example | Meaning |
|---|---|---|
| `id` | `1` | Row number |
| `started_at` | `2026-12-23 14:05:09.120+07:00` | Start, in `[beacon] time_zone`, with the UTC offset |
| `started_unix` | `1798009509.12` | The same moment as Unix time (used for queries) |
| `speaker` | `Alice` | User name |
| `user_id` | `42` | Registered user id; empty (NULL) if not registered |
| `channel` | `Beacon` | Channel of the speaker (differs with linked channels) |
| `duration` | `12.4` | Seconds from the first to the last audio with sound |
| `sound` | `9.8` | Seconds of audio at or above `voice_level_db` |
| `level_db` | `-31.5` | Average level of that audio in dBFS |

Show it as a markdown table, newest first, with the bot's own command (also while the
service is running; it does not change the file):

```bash
mumble-beacon --config config.toml --history        # all rows
mumble-beacon --config config.toml --history 20     # only the newest 20
```

```
| Time                | Speaker | User ID | Channel | Duration |  Sound |  dBFS |
|---------------------|---------|--------:|---------|---------:|-------:|------:|
| 2026-12-23 14:07:02 | Alice   |      42 | Beacon  |   25.0 s | 20.0 s | -20.0 |
| 2026-12-23 14:03:40 | Bob     |         | Ops     |    3.1 s |  2.0 s | -35.0 |
```

- It reads the `[history] file` of the config, also with `[history] enabled = false`.
  Times use `[beacon] time_zone`; **User ID** is empty for users who are not registered.
- The table goes to standard output and the total line (`2 transmissions, ...` or
  `20 of 812 transmissions shown, ...`) to standard error, so
  `--history > history.md` saves only the table.
- A missing or unreadable file gives exit code 1 and a message; the file is never created.
- Run it as a user who can read the file (e.g. `sudo -u SERVICE_USER ...`).

Or read it with the `sqlite3` command (package `sqlite`), e.g.:

```bash
sqlite3 -header -column history.sqlite \
  "SELECT started_at, speaker, duration FROM transmissions ORDER BY id DESC LIMIT 20"
```

## Chat commands

With `[chat] command_enabled = true`, the bot answers these chat messages:

| Command | Reply |
|---|---|
| `/date` | Date and time, e.g. `2026-12-19 14:05:09 +07` |
| `/help` | List of commands, one per line |
| `/history [min]` | Who talked in the last `min` minutes (1-60, default 10); only with `[history] enabled` |
| `/status` | Time of the next beacon, how long the bot has been running and connected |
| `/version` | Version of the bot, e.g. `mumble-beacon 0.4.1` |

`/history` reply, e.g. for `/history` at 14:10:09 (shown as a table in Mumble):

```
Voice history, last 10 min (14:00:09 - 14:10:09):
| Time     | Speaker | Duration | Sound  |  dBFS |
| 14:07:02 | Alice   |   25.0 s | 20.0 s | -20.0 |
| 14:03:40 | Bob     |    3.1 s |  2.0 s | -35.0 |
| 14:01:12 | Alice   |   12.4 s |  9.8 s | -28.5 |
3 transmissions, 40.5 s in total, 31.8 s of sound
```

- Newest first; user names are shown in **bold**. **Duration**: from the first to the
  last audio with voice; **Sound**: seconds of that audio at or above `voice_level_db`;
  **dBFS**: average level of that audio (0 = loudest possible; speech is usually about
  -20 to -40; see [Voice history](#voice-history)).
- It lists transmissions that **started** in the time before the command was sent, at
  most the newest 30 (fewer with very long user names, so that the reply stays below the
  server's message limit), with a note how many older ones are not shown. The total
  line counts all of them. A transmission that is
  still going on is not listed yet.
- A wrong value (`/history 0`, `/history 90`, `/history abc`) gets a short usage reply.

Notes for all commands:

- Upper and lower case are the same (`/Version`, `/VERSION`). The message must contain
  only the command (and for `/history` one number). Other messages and unknown commands
  are ignored.
- A command in the bot's channel is answered in the channel, a private message to the
  bot is answered privately. The reply comes about 1 second later.
- Everybody who can write to the bot can use the commands. The bot sends at most one
  reply per second, and drops commands while 5 are waiting.
- Times use `[beacon] time_zone`.
- `--once` does not answer commands.
- The bot needs the **Text message** permission in its channel. Without it, the server
  refuses the reply and the bot logs a warning.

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
mumble-beacon --config FILE --check-config   validate the config, print it and exit
mumble-beacon --config FILE --register       register the bot user (needs certfile)
mumble-beacon --config FILE --history [N]    print the voice history (all rows or the newest N)
mumble-beacon --version
```

Only one of `--check-config`, `--once`, `--register` and `--history` can be used at a time.
`--check-config` and `--history` do not connect and do not need libopus.

Exit codes: 0 OK, 1 connection or beep failed (or `--history` cannot read the file),
2 config error or bad command line, 3 libopus not found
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
| [requirements-dev.txt](requirements-dev.txt) | The above plus pytest and tzdata (time zone names on Windows) |
| [pyproject.toml](pyproject.toml) | Package definition: Python 3.11+, the direct dependency `pymumble` (pip installs the rest with it), and the `mumble-beacon` command |

If you change the `pymumble` version in `requirements.txt`, change it in `pyproject.toml` too.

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
