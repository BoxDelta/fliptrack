#!/usr/bin/env bash
# Exercise install.sh and uninstall.sh in a throwaway HOME. Never calls systemctl.
set -euo pipefail

DESKTOP=$(cd "$(dirname "$0")" && pwd)

# Tools keep their real caches even though HOME moves.
export CARGO_HOME=${CARGO_HOME:-$HOME/.cargo}
export RUSTUP_HOME=${RUSTUP_HOME:-$HOME/.rustup}
export UV_CACHE_DIR=${UV_CACHE_DIR:-$(uv cache dir)}
export UV_PYTHON_INSTALL_DIR=${UV_PYTHON_INSTALL_DIR:-$(uv python dir)}

T=$(mktemp -d /tmp/fliptrack-install-test.XXXXXX)
SERVER=
stop_server() {
  if [ -n "$SERVER" ]; then
    kill "$SERVER" 2>/dev/null || true
    wait "$SERVER" 2>/dev/null || true
    SERVER=
  fi
}
trap 'stop_server; rm -rf "${T:?}"' EXIT
trap 'exit 130' INT TERM HUP

export HOME=$T/home XDG_DATA_HOME=$T/home/.local/share XDG_CONFIG_HOME=$T/home/.config
export XDG_CACHE_HOME=$T/home/.cache XDG_STATE_HOME=$T/home/.local/state
export FLIPTRACK_NO_SYSTEMD=1 FLIPTRACK_SOURCE=$T/source
unset FLIPTRACK_HOST FLIPTRACK_PORT FLIPTRACK_HTTPS_PORT FLIPTRACK_LAN_IP

pass() { echo "ok   $*"; }
bad() { echo "FAIL $*" >&2; exit 1; }
check() { local what=$1; shift; "$@" || bad "$what"; pass "$what"; }
absent() { [ ! -e "$1" ]; }
marker() { python3 -c 'import sqlite3,sys; print(sqlite3.connect(sys.argv[1]).execute("select v from marker").fetchone()[0])' "$1"; }
set_marker() {
  python3 - "$1" "$2" <<'PY'
import sqlite3, sys
c = sqlite3.connect(sys.argv[1])
c.execute("create table if not exists marker(v text)")
c.execute("delete from marker")
c.execute("insert into marker values(?)", (sys.argv[2],))
c.commit()
PY
}

# Stand-ins that record any call: systemctl must never run, notify-send must not pop up.
mkdir -p "$T/stubs" "$T/source/data/uploads" "$T/source/config"
printf '#!/bin/sh\necho "$@" >>"%s/systemctl.calls"\nexit 1\n' "$T" >"$T/stubs/systemctl"
printf '#!/bin/sh\necho "$@" >>"%s/notify.calls"\n' "$T" >"$T/stubs/notify-send"
chmod +x "$T/stubs/"*
export PATH=$T/stubs:$PATH
set_marker "$T/source/data/flipdesk.db" original
echo test-secret-test-secret-test-secret >"$T/source/config/secret.key"
echo photo >"$T/source/data/uploads/a.txt"

# The older Docker launcher, which must be left alone.
mkdir -p "$HOME/.local/bin" "$XDG_DATA_HOME/applications"
echo old >"$HOME/.local/bin/fliptrack"
echo old >"$XDG_DATA_HOME/applications/fliptrack.desktop"

SHARE=$XDG_DATA_HOME/fliptrack
ENV_FILE=$XDG_CONFIG_HOME/fliptrack/env
UNIT=$XDG_CONFIG_HOME/systemd/user/fliptrack.service
ENTRY=$XDG_DATA_HOME/applications/fliptrack-desktop.desktop
LAUNCHER=$HOME/.local/bin/fliptrack-desktop

echo "--- first install"
"$DESKTOP/install.sh"

for f in "$SHARE/app/app/main.py" "$SHARE/app/requirements.txt" "$SHARE/venv/bin/uvicorn" \
  "$SHARE/bin/fliptrack-desktop" "$SHARE/data/flipdesk.db" "$SHARE/data/uploads/a.txt" \
  "$SHARE/config/secret.key" "$ENV_FILE" "$UNIT" "$ENTRY" "$LAUNCHER" \
  "$XDG_DATA_HOME/icons/hicolor/192x192/apps/fliptrack-desktop.png"; do
  check "installed ${f#"$T"/}" test -e "$f"
done
check "no __pycache__ in the installed server" test -z "$(find "$SHARE/app" -name __pycache__)"
check "data was copied" test "$(marker "$SHARE/data/flipdesk.db")" = original
ZONE=$(timedatectl show -p Timezone --value)
check "env file contents" test "$(cat "$ENV_FILE")" = "$(printf 'FLIPTRACK_HOST=127.0.0.1\nFLIPTRACK_PORT=8093\nTZ=%s' "$ZONE")"
for line in "WorkingDirectory=$SHARE/app" "Environment=\"DATA_DIR=$SHARE/data\"" \
  "Environment=\"CONFIG_DIR=$SHARE/config\"" "EnvironmentFile=$ENV_FILE" \
  "ExecStart=\"$SHARE/venv/bin/python\" -m app.fliptrack.serve" \
  "Environment=FLIPTRACK_UI=orbit" "Restart=on-failure" "WantedBy=default.target"; do
  check "unit has: ${line%%=*}" grep -qxF -- "$line" "$UNIT"
done
check "launcher parses" bash -n "$LAUNCHER"
check "menu entry name" grep -qx 'Name=FlipTrack' "$ENTRY"
check "menu entry class" grep -qx 'StartupWMClass=fliptrack-desktop' "$ENTRY"
if command -v desktop-file-validate >/dev/null; then
  check "menu entry validates" desktop-file-validate "$ENTRY"
fi
if command -v systemd-analyze >/dev/null; then
  check "systemd-analyze verify" systemd-analyze --user verify "$UNIT"
else
  echo "skip systemd-analyze (not installed)"
fi

echo "--- server, started the way the unit does it"
PORT=$(python3 -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1",0)); print(s.getsockname()[1])')
sed -i "s/^FLIPTRACK_PORT=.*/FLIPTRACK_PORT=$PORT/" "$ENV_FILE"
(
  # Environment= lines, then the env file, then ExecStart with its variables filled in.
  mapfile -t unit_env < <(sed -n 's/^Environment=//p' "$UNIT" | xargs -n 1)
  mapfile -t file_env <"$ENV_FILE"
  cd "$(sed -n 's/^WorkingDirectory=//p' "$UNIT")"
  exec env -i HOME="$HOME" PATH="$PATH" "${unit_env[@]}" "${file_env[@]}" bash -c \
    "exec $(sed -n 's/^ExecStart=//p' "$UNIT")"
) >"$T/server.log" 2>&1 &
SERVER=$!
for _ in $(seq 100); do
  kill -0 "$SERVER" 2>/dev/null || { cat "$T/server.log" >&2; bad "server exited"; }
  curl -fsS -o /dev/null "http://127.0.0.1:$PORT/health" 2>/dev/null && break
  sleep 0.2
done
HEALTH=$(curl -fsS "http://127.0.0.1:$PORT/health") || { cat "$T/server.log" >&2; bad "/health"; }
pass "/health $HEALTH"
check "static files served" curl -fsS -o /dev/null "http://127.0.0.1:$PORT/ft-static/icons/icon-192.png"

echo "--- https, on a second port of the same server"
stop_server
HTTPS_PORT=$(python3 -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1",0)); print(s.getsockname()[1])')
(
  cd "$SHARE/app"
  exec env DATA_DIR="$SHARE/data" CONFIG_DIR="$SHARE/config" PYTHONDONTWRITEBYTECODE=1 FLIPTRACK_LAN_IP=127.0.0.1 \
    FLIPTRACK_PORT="$PORT" FLIPTRACK_HTTPS_PORT="$HTTPS_PORT" "$SHARE/venv/bin/python" -m app.fliptrack.serve
) >"$T/https.log" 2>&1 &
SERVER=$!
CA=$SHARE/config/https/data/caddy/pki/authorities/local/root.crt
for _ in $(seq 100); do
  [ -f "$CA" ] && curl -fsS --cacert "$CA" -o /dev/null "https://127.0.0.1:$HTTPS_PORT/health" 2>/dev/null && break
  sleep 0.2
done
check "https answers with a certificate the CA signed" curl -fsS --cacert "$CA" -o /dev/null "https://127.0.0.1:$HTTPS_PORT/health"
check "http still answers" curl -fsS -o /dev/null "http://127.0.0.1:$PORT/health"
check "phone gets the CA over http" test "$(curl -fsS "http://127.0.0.1:$PORT/ft-https/fliptrack-ca.crt")" = "$(cat "$CA")"
check "private keys are private" test "$(stat -c %a "$SHARE/config/https/ca.key" "$SHARE/config/https/server.key" | tr '\n' ' ')" = "600 600 "
check "the app started once" test "$(grep -c 'Application startup complete' "$T/https.log")" = 1
stop_server
(
  cd "$SHARE/app"
  exec env DATA_DIR="$SHARE/data" CONFIG_DIR="$SHARE/config" PYTHONDONTWRITEBYTECODE=1 \
    FLIPTRACK_PORT="$PORT" "$SHARE/venv/bin/python" -m app.fliptrack.serve
) >"$T/server.log" 2>&1 &
SERVER=$!
for _ in $(seq 100); do curl -fsS -o /dev/null "http://127.0.0.1:$PORT/health" 2>/dev/null && break; sleep 0.2; done

echo "--- launcher (app window replaced by a stand-in)"
cp "$SHARE/bin/fliptrack-desktop" "$T/window.real"
printf '#!/bin/sh\necho "$FLIPTRACK_URL $FLIPTRACK_WEBVIEW_DIR $FLIPTRACK_SINGLE_INSTANCE $*"\n' >"$SHARE/bin/fliptrack-desktop"
OUT=$(XDG_ACTIVATION_TOKEN=tok "$LAUNCHER")
check "launcher hands over URL, webview dir and token" test "$OUT" = "http://127.0.0.1:$PORT/ $SHARE/webview 1 --activation-token=tok"

if "$DESKTOP/install.sh" >"$T/busy.log" 2>&1; then bad "install ran although the port was taken"; fi
check "install refuses a taken port" grep -q "port $PORT is in use" "$T/busy.log"

stop_server
if FLIPTRACK_WAIT_SECONDS=1 "$LAUNCHER" 2>/dev/null; then bad "launcher succeeded with no server"; fi
check "launcher notifies on failure" grep -q "journalctl --user -u fliptrack" "$T/notify.calls"

echo "--- second install"
set_marker "$SHARE/data/flipdesk.db" edited-after-install
set_marker "$T/source/data/flipdesk.db" newer-source
echo "EXTRA=kept" >>"$ENV_FILE"
cp "$ENV_FILE" "$T/env.before"
touch "$SHARE/app/stale.py"
"$DESKTOP/install.sh" >"$T/second.log" 2>&1 || { cat "$T/second.log" >&2; bad "second install"; }
check "data not overwritten" test "$(marker "$SHARE/data/flipdesk.db")" = edited-after-install
check "env file not overwritten" cmp -s "$T/env.before" "$ENV_FILE"
check "server copy replaced cleanly" absent "$SHARE/app/stale.py"
check "window program restored" cmp -s "$T/window.real" "$SHARE/bin/fliptrack-desktop"

echo "--- uninstall"
"$DESKTOP/uninstall.sh"
for f in "$UNIT" "$ENTRY" "$LAUNCHER" "$SHARE/app" "$SHARE/venv" "$SHARE/bin" \
  "$XDG_DATA_HOME/icons/hicolor/192x192/apps/fliptrack-desktop.png"; do
  check "removed ${f#"$T"/}" absent "$f"
done
check "data kept" test "$(marker "$SHARE/data/flipdesk.db")" = edited-after-install
check "config kept" test -f "$SHARE/config/secret.key"
check "env file kept" cmp -s "$T/env.before" "$ENV_FILE"
check "old launcher untouched" test "$(cat "$HOME/.local/bin/fliptrack" "$XDG_DATA_HOME/applications/fliptrack.desktop")" = "$(printf 'old\nold')"
check "systemctl never called" absent "$T/systemctl.calls"
echo "ALL PASSED"
