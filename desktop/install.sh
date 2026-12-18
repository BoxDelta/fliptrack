#!/usr/bin/env bash
# Install or update FlipTrack (preview) for the current user. No sudo; safe to re-run.
# Data, config and the env file are only created when missing, never overwritten.
#   FLIPTRACK_SOURCE=DIR     where the first copy of data/ and config/ comes from
#   FLIPTRACK_NO_SYSTEMD=1   write the unit but never call systemctl (for tests)
set -euo pipefail

DESKTOP=$(cd "$(dirname "$0")" && pwd)
ROOT=$(dirname "$DESKTOP")
SOURCE=${FLIPTRACK_SOURCE:-/home/box/Projects/fliptrack}
NO_SYSTEMD=${FLIPTRACK_NO_SYSTEMD:-0}
NAME=fliptrack-desktop

DATA_HOME=${XDG_DATA_HOME:-$HOME/.local/share}
CONFIG_HOME=${XDG_CONFIG_HOME:-$HOME/.config}
SHARE=$DATA_HOME/fliptrack
ENV_FILE=$CONFIG_HOME/fliptrack/env
UNIT=$CONFIG_HOME/systemd/user/fliptrack.service
LAUNCHER=$HOME/.local/bin/$NAME
ENTRY=$DATA_HOME/applications/$NAME.desktop
ICONS=$DATA_HOME/icons/hicolor

die() { echo "install: $*" >&2; exit 1; }
step() { echo "==> $*"; }

for tool in uv cargo curl ss; do
  command -v "$tool" >/dev/null || die "$tool is not installed"
done

env_value() { [ -f "$ENV_FILE" ] && sed -n "s/^$1=//p" "$ENV_FILE" | tail -n 1 || true; }

# Refuse before changing anything if someone else has the port.
PORT=$(env_value FLIPTRACK_PORT)
PORT=${PORT:-8093}
LISTENERS=$(ss -Hltnp "sport = :$PORT")
if [ -n "$LISTENERS" ]; then
  MAIN=0
  [ "$NO_SYSTEMD" = 1 ] || MAIN=$(systemctl --user show -p MainPID --value fliptrack.service 2>/dev/null || echo 0)
  if [ "${MAIN:-0}" = 0 ] || [[ $LISTENERS != *"pid=$MAIN,"* ]]; then
    die "port $PORT is in use by something other than the fliptrack service.
Stop it, or change FLIPTRACK_PORT in $ENV_FILE, then run this again."
  fi
fi

step "building the app window"
cargo build --release --manifest-path "$DESKTOP/src-tauri/Cargo.toml" --target-dir "$DESKTOP/src-tauri/target"

mkdir -p "$SHARE/bin"
chmod 700 "$SHARE"

step "copying the server to $SHARE/app"
rm -rf "${SHARE:?}/app.new"
mkdir -p "$SHARE/app.new"
cp -r "$ROOT/app" "$ROOT/requirements.txt" "$SHARE/app.new/"
find "${SHARE:?}/app.new" -name __pycache__ -prune -exec rm -rf {} +
rm -rf "${SHARE:?}/app"
mv "$SHARE/app.new" "$SHARE/app"

step "setting up Python"
[ -x "$SHARE/venv/bin/python" ] || { rm -rf "${SHARE:?}/venv"; uv venv --python 3.12 "$SHARE/venv"; }
uv pip install --python "$SHARE/venv/bin/python" -r "$SHARE/app/requirements.txt"

if [ -f "$SHARE/data/flipdesk.db" ]; then
  step "keeping the existing data in $SHARE/data"
else
  if [ -e "$SHARE/data" ] || [ -e "$SHARE/config" ]; then
    die "$SHARE has data/ or config/ but no database; move them aside and run this again"
  fi
  step "copying data and config from $SOURCE"
  rm -rf "${SHARE:?}/.import"
  "$SHARE/venv/bin/python" -B "$DESKTOP/spike/copy-data.py" --source "$SOURCE" --dest "$SHARE/.import"
  # data/ last: the database marks the import as complete.
  mv "$SHARE/.import/config" "$SHARE/config"
  mv "$SHARE/.import/data" "$SHARE/data"
  rmdir "$SHARE/.import"
fi

if [ ! -f "$ENV_FILE" ]; then
  step "writing $ENV_FILE"
  ZONE=$(timedatectl show -p Timezone --value 2>/dev/null || true)
  mkdir -p "$(dirname "$ENV_FILE")"
  (umask 077; printf 'FLIPTRACK_HOST=127.0.0.1\nFLIPTRACK_PORT=%s\nTZ=%s\n' "$PORT" "${ZONE:-UTC}" >"$ENV_FILE")
fi

step "installing the app window, launcher and menu entry"
install -m 755 "$DESKTOP/src-tauri/target/release/$NAME" "$SHARE/bin/$NAME.new"
mv -f "$SHARE/bin/$NAME.new" "$SHARE/bin/$NAME"

mkdir -p "$(dirname "$LAUNCHER")" "$(dirname "$ENTRY")"
{
  echo '#!/usr/bin/env bash'
  echo '# Written by desktop/install.sh; changes are lost on the next install.'
  printf 'SHARE=%q\nENV_FILE=%q\n' "$SHARE" "$ENV_FILE"
  cat <<'LAUNCH'
set -uo pipefail

fail() {
  echo "$1" >&2
  notify-send -a "FlipTrack (preview)" -i fliptrack-desktop -u critical "FlipTrack didn't start" \
    "$1
For details run: journalctl --user -u fliptrack" 2>/dev/null || true
  exit 1
}
env_value() { sed -n "s/^$1=//p" "$ENV_FILE" 2>/dev/null | tail -n 1; }

HOST=$(env_value FLIPTRACK_HOST)
PORT=$(env_value FLIPTRACK_PORT)
case "$HOST" in ""|0.0.0.0|::) HOST=127.0.0.1 ;; esac
URL=http://$HOST:${PORT:-8093}

USE_SYSTEMD=1
[ "${FLIPTRACK_NO_SYSTEMD:-0}" = 1 ] && USE_SYSTEMD=0
if [ "$USE_SYSTEMD" = 1 ] && ! systemctl --user is-active --quiet fliptrack.service; then
  systemctl --user start fliptrack.service || fail "The FlipTrack service could not be started."
fi

up() { curl -fsS -o /dev/null -m 2 "$URL/health" 2>/dev/null; }
DEADLINE=$((SECONDS + ${FLIPTRACK_WAIT_SECONDS:-30}))
until up; do
  [ "$SECONDS" -lt "$DEADLINE" ] || fail "The FlipTrack server is not answering at $URL."
  if [ "$USE_SYSTEMD" = 1 ] && systemctl --user is-failed --quiet fliptrack.service; then
    fail "The FlipTrack service stopped with an error."
  fi
  sleep 0.2
done

export FLIPTRACK_URL=$URL/ FLIPTRACK_WEBVIEW_DIR=$SHARE/webview FLIPTRACK_SINGLE_INSTANCE=1
unset FLIPTRACK_PROBE FLIPTRACK_NO_OPEN
TOKEN=${XDG_ACTIVATION_TOKEN:-${DESKTOP_STARTUP_ID:-}}
exec "$SHARE/bin/fliptrack-desktop" ${TOKEN:+"--activation-token=$TOKEN"}
LAUNCH
} >"$LAUNCHER"
chmod 755 "$LAUNCHER"

# A new icon name, so the older FlipTrack menu entry keeps its own icon.
for size in 32 96 192 512; do
  install -D -m 644 "$ROOT/app/fliptrack/static/icons/icon-$size.png" "$ICONS/${size}x$size/apps/$NAME.png"
done
touch "$ICONS"
if [ -f "$ICONS/icon-theme.cache" ] && command -v gtk-update-icon-cache >/dev/null; then
  gtk-update-icon-cache -q -t "$ICONS" || true
fi

# The file name and StartupWMClass match the window's app_id (the program name).
cat >"$ENTRY" <<ENTRY_END
[Desktop Entry]
Type=Application
Name=FlipTrack (preview)
GenericName=Resale tracker
Comment=Track inventory, deals and sales
Exec="$LAUNCHER"
Icon=$NAME
StartupWMClass=$NAME
StartupNotify=true
Terminal=false
Categories=Office;Finance;
Keywords=resale;flip;inventory;deals;sales;kijiji;craigslist;
ENTRY_END

step "installing the background service"
mkdir -p "$(dirname "$UNIT")"
cat >"$UNIT" <<UNIT_END
# Written by desktop/install.sh; put settings in the env file instead.
[Unit]
Description=FlipTrack server
After=network.target

[Service]
WorkingDirectory=$SHARE/app
Environment="DATA_DIR=$SHARE/data"
Environment="CONFIG_DIR=$SHARE/config"
Environment=PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
Environment=FLIPTRACK_UI=orbit
EnvironmentFile=$ENV_FILE
ExecStart="$SHARE/venv/bin/uvicorn" app.main:app --host \${FLIPTRACK_HOST} --port \${FLIPTRACK_PORT} --workers 1
Restart=on-failure
RestartSec=3
UMask=0077

[Install]
WantedBy=default.target
UNIT_END

if [ "$NO_SYSTEMD" = 1 ]; then
  echo "systemctl skipped (FLIPTRACK_NO_SYSTEMD=1)"
else
  systemctl --user daemon-reload
  systemctl --user enable fliptrack.service
  systemctl --user restart fliptrack.service
  HOST=$(env_value FLIPTRACK_HOST)
  case "$HOST" in ""|0.0.0.0|::) HOST=127.0.0.1 ;; esac
  for _ in $(seq 150); do
    curl -fsS -o /dev/null -m 2 "http://$HOST:$PORT/health" 2>/dev/null && break
    sleep 0.2
  done
  curl -fsS -o /dev/null -m 2 "http://$HOST:$PORT/health" ||
    die "the service is not answering; see: journalctl --user -u fliptrack"
  systemctl --user is-active --quiet fliptrack.service ||
    die "the service is not running; see: journalctl --user -u fliptrack"
fi
echo "Installed. Open \"FlipTrack (preview)\" from the app menu."
