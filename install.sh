#!/usr/bin/env bash
# Install or update mumble-beacon as a systemd service.
# Usage: sudo ./install.sh            (run from the project folder)
#        sudo PYTHON=python3.12 ./install.sh   (choose the Python interpreter, 3.11+)
set -euo pipefail

APP_DIR=/opt/mumble-beacon
CONF_DIR=/etc/mumble-beacon
UNIT=/etc/systemd/system/mumble-beacon@.service
BOT_USER=mumblebot
SRC_DIR="$(cd "$(dirname "$0")" && pwd)"
PYTHON="${PYTHON:-python3}"

if [[ $EUID -ne 0 ]]; then
    echo "Please run as root (sudo $0)" >&2
    exit 1
fi

echo "==> Installing system packages"
if command -v apt-get >/dev/null; then
    apt-get update -q
    apt-get install -y -q python3 python3-venv libopus0 tzdata
elif command -v dnf >/dev/null; then
    dnf install -y -q python3 opus tzdata
else
    echo "Unknown package manager: install Python 3.11+ (with venv) and libopus yourself." >&2
fi

if ! "$PYTHON" -c 'import sys; sys.exit(sys.version_info < (3, 11))'; then
    echo "$PYTHON is older than 3.11 (or not installed). Install Python 3.11+" \
         "(dnf install python3.11, or apt install python3.11 python3.11-venv)" \
         "and run: sudo PYTHON=python3.11 $0" >&2
    exit 1
fi

echo "==> Creating user $BOT_USER"
if ! id "$BOT_USER" >/dev/null 2>&1; then
    useradd --system --no-create-home --home-dir /nonexistent \
            --shell "$(command -v nologin || echo /usr/sbin/nologin)" "$BOT_USER"
fi

echo "==> Installing application to $APP_DIR"
mkdir -p "$APP_DIR"
rm -rf "$APP_DIR/src"
mkdir -p "$APP_DIR/src"
cp -r "$SRC_DIR/beacon" "$SRC_DIR/pyproject.toml" "$SRC_DIR/README.md" \
      "$SRC_DIR/LICENSE" "$SRC_DIR/requirements.txt" "$APP_DIR/src/"
# Earlier versions allowed Python 3.9/3.10; pip refuses to install this one into
# such a venv, so make it again with $PYTHON.
if [[ -x "$APP_DIR/venv/bin/python" ]] &&
   ! "$APP_DIR/venv/bin/python" -c 'import sys; sys.exit(sys.version_info < (3, 11))'; then
    echo "    existing venv uses Python older than 3.11; re-creating it with $PYTHON"
    rm -rf "$APP_DIR/venv"
fi
if [[ ! -x "$APP_DIR/venv/bin/python" ]]; then
    "$PYTHON" -m venv "$APP_DIR/venv"
fi
"$APP_DIR/venv/bin/pip" install -q --upgrade pip
# Pinned versions first, then the bot itself (its own dependencies are already met).
"$APP_DIR/venv/bin/pip" install -q -r "$APP_DIR/src/requirements.txt"
"$APP_DIR/venv/bin/pip" install -q --upgrade "$APP_DIR/src"

echo "==> Config in $CONF_DIR"
mkdir -p "$CONF_DIR"
cp "$SRC_DIR/config.example.toml" "$CONF_DIR/config.example.toml"
if [[ ! -f "$CONF_DIR/default.toml" ]]; then
    cp "$SRC_DIR/config.example.toml" "$CONF_DIR/default.toml"
    echo "    created $CONF_DIR/default.toml - edit it before starting the service"
else
    echo "    keeping existing $CONF_DIR/default.toml"
fi
# Config files can hold passwords: readable by root and the bot only.
chown -R root:"$BOT_USER" "$CONF_DIR"
chmod 750 "$CONF_DIR"
find "$CONF_DIR" -type f -exec chmod 640 {} +

echo "==> Installing systemd unit"
cp "$SRC_DIR/systemd/mumble-beacon@.service" "$UNIT"
systemctl daemon-reload

cat <<EOF

Done. Next steps:
  1. Edit $CONF_DIR/default.toml
  2. Test:   sudo -u $BOT_USER $APP_DIR/venv/bin/mumble-beacon --once --config $CONF_DIR/default.toml
  3. Start:  systemctl enable --now mumble-beacon@default
  4. Logs:   journalctl -u mumble-beacon@default -f

If the service was already running, restart it: systemctl restart 'mumble-beacon@*'
EOF
