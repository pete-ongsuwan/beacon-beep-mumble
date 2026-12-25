# Manual installation (without install.sh)

This guide installs mumble-beacon from a git clone into a Python virtual environment
and runs it as a systemd service. Use it when you want to choose the folder and the
service user yourself. For the automatic setup in `/opt/mumble-beacon`, see
[install.sh in the README](../README.md#install).

The steps were tested on Rocky Linux with SELinux enforcing and Python 3.11.

Placeholders used below (replace them with your own values):

| Placeholder | Meaning | Example |
|---|---|---|
| `APP_DIR` | Folder of the git clone | `/opt/apps/beacon-beep-mumble` |
| `SERVICE_USER` | User that runs the service | `beacon` |
| `SHARED_GROUP` | Group of the repo files, also a group of `SERVICE_USER` | `apps` |

## 1. Requirements

- Linux with systemd
- Python 3.11 or newer (on RHEL / Rocky / AlmaLinux 9 the default `python3` is 3.9:
  `sudo dnf install python3.11`)
- git, or a release archive (see [step 8](#8-install-or-update-from-a-targz-archive-without-git))
- The Opus library (pip cannot install it):

  ```bash
  sudo dnf install opus tzdata       # RHEL / Rocky / AlmaLinux / Fedora
  sudo apt install libopus0 tzdata   # Debian / Ubuntu
  ```

- On the Mumble server: the bot needs the **Enter**, **Speak** and **Text message**
  permissions in the target channel (Text message: for the startup chat message and chat
  commands). Ask the server admin for the server's `bandwidth` setting if you want to
  choose the bitrate (see step 4).

## 2. Clone and install

Create the clone and the venv **directly in their final folder**. Do not create them
in `/tmp` or a home folder and then move them: on SELinux systems the files keep a
label that systemd may not execute (see step 6).

```bash
sudo mkdir -p APP_DIR
sudo chown "$USER":SHARED_GROUP APP_DIR
git clone https://github.com/pete-ongsuwan/beacon-beep-mumble.git APP_DIR
cd APP_DIR

python3.11 -m venv .venv
.venv/bin/python -m pip install --upgrade pip
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m pip install -e .
```

Without git (or if the server cannot reach GitHub), install from a `.tar.gz` archive
instead: see [step 8](#8-install-or-update-from-a-targz-archive-without-git).

`pip install -e .` creates the command `.venv/bin/mumble-beacon`. Because it is an
editable install, the venv uses the code in `APP_DIR` directly: after a `git pull`,
a service restart is enough.

## 3. Config file

```bash
cd APP_DIR
cp config.example.toml config.toml
nano config.toml
```

`config.toml` is ignored by git, so `git pull` does not touch it and it cannot be
committed by mistake. Set at least `[server] host`, `port`, `username`, and
`[beacon] channels` (left out, it is the root channel). All settings are described
in the README and in the comments of `config.example.toml`.

The file can contain a password. Make it readable only by its owner and the shared
group:

```bash
chgrp SHARED_GROUP config.toml
chmod 640 config.toml
```

### Permissions when the service user is not the owner

If `SERVICE_USER` is not the user who cloned the repo, it reads the files through
`SHARED_GROUP`. Every folder on the way needs `r-x` for the group:

```bash
namei -l APP_DIR/.venv/bin/mumble-beacon    # shows owner and mode of each folder
sudo chgrp -R SHARED_GROUP APP_DIR
sudo chmod -R g+rX APP_DIR                  # X: execute only for folders and programs
```

## 4. Test as the service user

Always test as `SERVICE_USER`, not as yourself or root, so that permission problems
appear now and not later in the service:

```bash
sudo -u SERVICE_USER APP_DIR/.venv/bin/mumble-beacon --check-config --config APP_DIR/config.toml
sudo -u SERVICE_USER APP_DIR/.venv/bin/mumble-beacon --once --config APP_DIR/config.toml
```

`--once` connects, sends one beep and exits (it gives up with exit code 1 if it cannot
connect within 30 s). Listen in the channel with a Mumble client. The log should show:

```
INFO beacon.bot: connecting to <host>:<port> as '<username>'
INFO beacon.bot: beacon: channel '<channel>', every 60 s, 1000 Hz, 220 ms
INFO beacon.bot: connected; Opus bitrate 32000 bit/s, 20 ms packets, profile 'audio' (server max bandwidth: 56000 bit/s)
```

If the bot is already in the target channel after connecting (for example, it is
the server's default channel), there is no "joining channel" line.

### Bitrate warning

The server's `bandwidth` setting limits each user, and it includes the protocol
overhead (about 19,600 bit/s at 20 ms packets). If `[audio] bitrate` is too high, the
bot uses the highest bitrate allowed and logs a warning that lists the fixes, for
example:

```
WARNING beacon.bot: bitrate 40000 bit/s is limited by the server to 36400 bit/s: ...
To remove this warning: set [audio] bitrate = 36400 or lower; or set [audio]
frames_per_packet_ms = 40 (allows up to 46200 bit/s); or raise 'bandwidth' ...
```

For a beep, 32,000 bit/s or less is plenty.

## 5. systemd service

The unit file in `systemd/` is a template for the `install.sh` layout. For a manual
install, a plain unit with fixed paths is simpler:

```bash
sudo nano /etc/systemd/system/mumble-beacon.service
```

```ini
[Unit]
Description=Mumble Bot for beacon and roger beep
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=SERVICE_USER
WorkingDirectory=APP_DIR
ExecStartPre=APP_DIR/.venv/bin/mumble-beacon --check-config --config APP_DIR/config.toml
ExecStart=APP_DIR/.venv/bin/mumble-beacon --config APP_DIR/config.toml
Environment=PYTHONUNBUFFERED=1
Restart=always
RestartSec=10
TimeoutStopSec=15

# Hardening
NoNewPrivileges=yes
ProtectSystem=strict
ProtectHome=yes
PrivateTmp=yes
PrivateDevices=yes
ProtectKernelTunables=yes
ProtectKernelModules=yes
ProtectControlGroups=yes
RestrictAddressFamilies=AF_INET AF_INET6 AF_UNIX
RestrictNamespaces=yes
LockPersonality=yes
# Only with [history] enabled: remove the # of ONE line (see "Voice history file" below)
# ReadWritePaths=APP_DIR/data
# StateDirectory=mumble-beacon

[Install]
WantedBy=multi-user.target
```

- Without `Group=`, systemd uses the main group of `SERVICE_USER`. The shared group
  still applies, because systemd also sets the user's other groups.
- If `APP_DIR` is under `/home`, change `ProtectHome=yes` to `ProtectHome=read-only`.
  With `yes`, the service cannot see `/home` and fails to start.

Start it:

```bash
sudo systemd-analyze verify /etc/systemd/system/mumble-beacon.service   # no output = OK
sudo systemctl daemon-reload
sudo systemctl enable --now mumble-beacon
systemctl status mumble-beacon
```

### Voice history file

Only needed with `[history] enabled = true`. Two things must be true for the service:

- `SERVICE_USER` can write to the **folder** of the history file, not only to the file:
  SQLite creates a temporary journal file next to it.
- The unit allows writing there. `ProtectSystem=strict` makes the whole file system,
  including `APP_DIR`, `/opt` and `/var`, read-only for the service.

The tests of step 4 run outside systemd, so they do not show a missing unit setting:
the bot can write the file when you start it by hand, and still fail as a service.

Choose one place for the file:

| | A: `APP_DIR/data` folder | B: systemd state folder |
|---|---|---|
| File | `APP_DIR/data/history.sqlite` | `/var/lib/mumble-beacon/history.sqlite` |
| `[history] file` | `"data/history.sqlite"` (relative to the folder of `config.toml`) | `"/var/lib/mumble-beacon/history.sqlite"` |
| Folder | You create it and set the owner | systemd creates it, owned by `SERVICE_USER` |
| Unit line | `ReadWritePaths=APP_DIR/data` | `StateDirectory=mumble-beacon` |
| Good for | Keeping everything in `APP_DIR` | The simplest setup; the file stays outside the code folder |

Do not put the file directly next to `config.toml` (`file = "history.sqlite"`): that
needs `ReadWritePaths=APP_DIR` and write access to `APP_DIR`, so the service could
also change its own code.

#### A: `data` folder in `APP_DIR`

1. Create the folder, owned by the service user:

   ```bash
   sudo mkdir APP_DIR/data
   sudo chown SERVICE_USER:SHARED_GROUP APP_DIR/data
   sudo chmod 750 APP_DIR/data          # the shared group may read the history
   ```

2. In `config.toml`:

   ```toml
   [history]
   enabled = true
   file = "data/history.sqlite"
   ```

3. In `/etc/systemd/system/mumble-beacon.service`, remove the `#` before
   `ReadWritePaths=APP_DIR/data`. If `APP_DIR` is reached through a symlink, write the
   real path (`readlink -f APP_DIR/data`) to be safe.

#### B: systemd state folder

1. In `config.toml`:

   ```toml
   [history]
   enabled = true
   file = "/var/lib/mumble-beacon/history.sqlite"
   ```

2. In `/etc/systemd/system/mumble-beacon.service`, remove the `#` before
   `StateDirectory=mumble-beacon`. At each start, systemd creates
   `/var/lib/mumble-beacon` if it is missing, makes `SERVICE_USER` the owner and makes
   it writable for the service. You do not create the folder yourself.

#### Then, for A and B

```bash
sudo -u SERVICE_USER APP_DIR/.venv/bin/mumble-beacon --check-config --config APP_DIR/config.toml
#   the "history" part shows "enabled": true and the full path in "file"
sudo systemd-analyze verify /etc/systemd/system/mumble-beacon.service
sudo systemctl daemon-reload
sudo systemctl restart mumble-beacon
journalctl -u mumble-beacon --since "2 min ago" | grep 'voice history'
```

The log shows `voice history: created <file>` at the first start, and
`voice history: opened <file>` later. If it shows
`voice history off: ... (check the folder and its permissions)`, the bot keeps
beeping without history. Check:

- the owner of the folder (`ls -ld <folder>`; A only),
- the `ReadWritePaths=` or `StateDirectory=` line, and that you ran `daemon-reload`,
- on SELinux systems: `sudo ausearch -m avc -ts recent | grep mumble`.

To read the history, run the bot's `--history` option as the service user (A and B):

```bash
sudo -u SERVICE_USER APP_DIR/.venv/bin/mumble-beacon --config APP_DIR/config.toml --history 20
```

It prints the newest 20 transmissions as a table (without a number: all of them), also
while the service is running. More in [Voice history in the README](../README.md#voice-history).
In A, members of `SHARED_GROUP` can also read the file without `sudo`.

## 6. SELinux (RHEL / Rocky / AlmaLinux)

**Symptom:** the step 4 test works, but the service fails with

```
mumble-beacon.service: Failed at step EXEC spawning APP_DIR/.venv/bin/mumble-beacon: Permission denied
```

A root shell is not limited by SELinux, but systemd is. Check the label and the audit log:

```bash
getenforce                                          # Enforcing
ls -Z APP_DIR/.venv/bin/mumble-beacon               # e.g. ...:user_tmp_t:s0
sudo ausearch -m avc -ts recent | grep mumble       # denied { execute } ... scontext=...init_t
```

Labels such as `user_tmp_t` (created in `/tmp`) or `user_home_t` / `admin_home_t`
(created in a home folder) mean the files were moved; `mv` keeps the label. Fix it
with permanent rules and a forced relabel:

```bash
REAL=$(readlink -f APP_DIR)        # SELinux uses the real path, not a symlink
sudo semanage fcontext -a -t usr_t "$REAL(/.*)?"
sudo semanage fcontext -a -t bin_t "$REAL/\.venv/bin(/.*)?"
sudo restorecon -RFv "$REAL"
ls -Z APP_DIR/.venv/bin/mumble-beacon               # now ...:bin_t:s0
sudo systemctl restart mumble-beacon
```

- Use the **real path**. If `APP_DIR` is reached through a symlink (for example
  `/opt/apps` → `/srv/apps`), rules for the symlink path do not match the files.
- `restorecon` needs `-F`, or it may leave the existing label unchanged.
- The rule for the whole folder makes files that `git pull` adds later get a normal
  label too. The more specific `bin` rule wins for `.venv/bin`.
- If a rule already exists, run the same `semanage` command with `-m` instead of `-a`.
- `semanage` is in the `policycoreutils-python-utils` package.
- Do not switch SELinux off or to permissive mode for this; the labels are enough.

While the service fails, systemd retries every 10 s (`RestartSec=10`), so the audit
log shows one denied line about every 10 s. This stops once the service starts.

### Check the labels later

With the rules in place, files that `git pull` creates get the right label
automatically. To check without changing anything, run a dry run (`-n`):

```bash
sudo restorecon -Rnv "$(readlink -f APP_DIR)"     # no output = all labels correct
```

Do not add `-F` to this check. With `-F`, `restorecon` also compares the SELinux
*user* part of the label and lists every file created by a logged-in user, e.g.

```
Would relabel .../beacon/bot.py from unconfined_u:object_r:usr_t:s0 to system_u:object_r:usr_t:s0
```

Here the **type** (`usr_t`, the third part) does not change, so the label is fine:
access decisions use the type, not the user part.

Run `restorecon -RFv` for real only when files were moved in with `mv`, or after
deleting and re-creating `.venv` (a new `.venv/bin` would get `usr_t` instead of `bin_t`).

## 7. Daily operation

### Logs

The bot logs to standard output, which systemd stores in the journal. There is no
log file.

```bash
journalctl -u mumble-beacon -f                   # follow live
journalctl -u mumble-beacon --since "1 hour ago"
journalctl -u mumble-beacon -p warning           # warnings and errors only
```

With `[logging] level = "INFO"` the bot logs connections, channel joins, warnings and
errors, but not each beep. Use `"DEBUG"` to log every beep.

The journal is kept across reboots only if `/var/log/journal` exists:

```bash
sudo mkdir -p /var/log/journal && sudo systemctl restart systemd-journald
```

### Change the config

The config is read only at start. After editing `config.toml`:

```bash
sudo -u SERVICE_USER APP_DIR/.venv/bin/mumble-beacon --check-config --config APP_DIR/config.toml
sudo systemctl restart mumble-beacon
```

The first beep comes `start_delay` seconds after the bot joins the channel, then every
`interval` seconds. `interval` must be longer than the whole beep (the durations of
all `repeat` beeps + (`repeat` − 1) × `gap`).

With `clock_mode` set to a list of minutes, the bot beeps at these minutes of every hour
instead. The log shows `next beacon at HH:MM` after each connection.

### Update

```bash
cd APP_DIR
git pull
.venv/bin/python -m pip install -r requirements.txt   # only needed if requirements.txt changed
sudo systemctl restart mumble-beacon
```

Run `git pull` as the user who owns the clone, so new files get the right owner and group.

What to do after a pull depends on what changed (`git diff --stat HEAD@{1}` lists the files):

| What changed | What to do |
|---|---|
| Only docs (`*.md`) | Nothing |
| Code (`beacon/*.py`) | `sudo systemctl restart mumble-beacon` |
| `requirements.txt` | `pip install -r requirements.txt`, then restart |

On SELinux systems, no `restorecon` is needed after a pull; to be sure, run the
dry run from [step 6](#check-the-labels-later).

Without git, update from a `.tar.gz` archive: see
[step 8](#update-from-an-archive).

## 8. Install or update from a .tar.gz archive (without git)

Use a release archive when the server has no git, or cannot reach GitHub. For
example, **github.com has no IPv6 address**, so a server with only IPv6 cannot
`git clone`, `git pull` or download from GitHub. Download the archive on another
computer and copy it to the server. PyPI works over IPv6, so `pip install` still works.

### Download and copy

Each release has a tag (`v0.4.1`, ...); the newest code is on `main`:

```bash
# on a computer that can reach GitHub (curl and scp also exist on Windows 10/11)
curl -L -o beacon-beep-mumble-0.4.1.tar.gz \
    https://github.com/pete-ongsuwan/beacon-beep-mumble/archive/refs/tags/v0.4.1.tar.gz
# newest code instead of a release:
#   .../beacon-beep-mumble/archive/refs/heads/main.tar.gz

scp beacon-beep-mumble-0.4.1.tar.gz USER@SERVER:~/
# an IPv6 address needs brackets:  scp FILE "USER@[2001:db8::10]:~/"
```

The archive contains one top folder (`beacon-beep-mumble-0.4.1/`). It has no
`config.toml`, `.venv` or `.git`.

### First install from an archive

Unpack **directly into `APP_DIR`** (not into `/tmp` and then `mv`, see
[step 6](#6-selinux-rhel--rocky--almalinux)). `--strip-components=1` drops the top folder:

```bash
sudo mkdir -p APP_DIR
sudo chown "$USER":SHARED_GROUP APP_DIR
tar -xzf ~/beacon-beep-mumble-0.4.1.tar.gz -C APP_DIR --strip-components=1
```

Then continue with the venv commands of [step 2](#2-clone-and-install) (from
`cd APP_DIR`), and steps 3 to 6 as usual.

### Update from an archive

Unpacking over the old folder would keep files that were deleted in the new version.
Unpack into an empty staging folder instead, and copy it with `rsync --delete`, which
keeps your own files (`--exclude`) and removes the old ones. Run these commands as
the owner of `APP_DIR`, not as root:

```bash
rm -rf ~/beacon-release && mkdir ~/beacon-release
tar -xzf ~/beacon-beep-mumble-0.4.1.tar.gz -C ~/beacon-release --strip-components=1

# preview first (-n): lists what would change, changes nothing
rsync -rltn --delete --itemize-changes \
    --exclude config.toml --exclude .venv --exclude .git \
    --exclude data --exclude 'history.sqlite*' \
    --exclude __pycache__ --exclude '*.egg-info' \
    ~/beacon-release/ APP_DIR/

# the same without -n copies the files
rsync -rlt --delete \
    --exclude config.toml --exclude .venv --exclude .git \
    --exclude data --exclude 'history.sqlite*' \
    --exclude __pycache__ --exclude '*.egg-info' \
    ~/beacon-release/ APP_DIR/
```

- The trailing `/` after `~/beacon-release/` matters: it copies the folder's
  *contents* into `APP_DIR`.
- `--exclude data --exclude 'history.sqlite*'` keeps the voice history file. Add an
  `--exclude` for every other file of your own in `APP_DIR` (e.g. a second config
  file). In the preview, `*deleting` lines show what `--delete` would remove.
- `rsync -rlt` (not `-a`) does not copy owner, group or SELinux labels from the staging
  folder: new files get your user and the label of `APP_DIR`, as with `git pull`.
- If `APP_DIR` was a git clone before, `.git` stays (excluded), and `git status` will
  list the new files as local changes. Delete `APP_DIR/.git` if you no longer use git.

Then update the venv, check and restart:

```bash
cd APP_DIR
.venv/bin/python -m pip install -r requirements.txt   # quick if nothing changed
.venv/bin/python -m pip install -e .                  # updates the installed version number
sudo -u SERVICE_USER APP_DIR/.venv/bin/mumble-beacon --version
sudo -u SERVICE_USER APP_DIR/.venv/bin/mumble-beacon --check-config --config APP_DIR/config.toml
sudo systemctl restart mumble-beacon
```

- If `SERVICE_USER` reads the files through `SHARED_GROUP`, repeat the `chgrp`/`chmod`
  commands of [step 3](#permissions-when-the-service-user-is-not-the-owner).
- On SELinux systems, run the [labels dry run](#check-the-labels-later).
- To go back to the previous version, run the same steps with the older archive.

## Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| `cannot load pymumble: Could not find Opus library` (exit code 3) | libopus not installed | Step 1 |
| `config error: ...` (exit code 2) | Invalid `config.toml` | Fix the value named in the message |
| `config error: cannot read ...: Permission denied` | The service user cannot read `config.toml` | File permissions (step 3) |
| `config error: [server] cannot load the client certificate` | Certificate or key unreadable, not PEM, encrypted, or not matching | Check `certfile`/`keyfile` and their permissions |
| `Failed at step EXEC spawning ... Permission denied` | SELinux label, or no group access to a folder | Step 6; `namei -l` (step 3) |
| Service fails at start; `/home` path | `ProtectHome=yes` | Step 5 |
| `bitrate ... is limited by the server` | Server `bandwidth` too low for the bitrate | Follow the fixes in the message (step 4) |
| `could not join channel ... (check the Enter permission)` | No Enter permission, or wrong channel name | Mumble ACL; use the full path `Parent/Child` |
| `channel '...' not found on the server`, then `beep skipped` | Wrong name or path in `[beacon] channels` | Names are case-sensitive; `"/"` is the root channel. The bot joins as soon as the channel exists |
| `voice history off: cannot open ...` (bot keeps running) | Folder of `[history] file` missing or not writable, or no `ReadWritePaths=` / `StateDirectory=` line in the unit | [Voice history file](#voice-history-file) |
| `could not connect to ... within 30 s` (`--once`, exit code 1) | Server not reachable: wrong host or port, firewall | Check `[server] host` and `port` |
| `login rejected` / connection thread stopped (exit code 1) | Wrong password or server rejects the user name | Check `[server]`; systemd retries every 10 s |
