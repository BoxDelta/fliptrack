#!/usr/bin/env bash
# Trial the desktop shell against a COPY of the data, on 127.0.0.1:8093.
# Usage: desktop/run-trial.sh [--probe]
set -euo pipefail

PROBE=0
case "${1:-}" in
  "") ;;
  --probe) PROBE=1 ;;
  *) echo "usage: $0 [--probe]" >&2; exit 2 ;;
esac

DESKTOP=$(cd "$(dirname "$0")" && pwd)
ROOT=$(dirname "$DESKTOP")
DEV=${XDG_DATA_HOME:-$HOME/.local/share}/fliptrack-dev
VENV=$DEV/venv
PORT=8093
BIN=$DESKTOP/src-tauri/target/debug/fliptrack-desktop

port_busy() { [ -n "$(ss -Hltn "sport = :$PORT")" ]; }
if port_busy; then
  echo "port $PORT is already in use; not starting" >&2
  exit 1
fi

mkdir -p "$DEV"
if [ ! -x "$VENV/bin/uvicorn" ]; then
  uv venv --python 3.12 "$VENV"
  uv pip install --python "$VENV/bin/python" -r "$ROOT/requirements.txt"
fi
[ -f "$DEV/data/flipdesk.db" ] || "$VENV/bin/python" "$DESKTOP/spike/copy-data.py" --dest "$DEV"
cargo build --manifest-path "$DESKTOP/src-tauri/Cargo.toml" --target-dir "$DESKTOP/src-tauri/target"

# Nothing inherited may point the server at other data or switch sign-in off.
unset DATABASE_URL DB_TYPE SQLITE_PATH SECRET_KEY FLIPTRACK_PROBE
export DATA_DIR=$DEV/data CONFIG_DIR=$DEV/config AUTH_MODE=local
export TZ=${TZ:-America/New_York} PYTHONDONTWRITEBYTECODE=1 FLIPTRACK_UI=orbit
[ "$PROBE" = 1 ] && export AUTH_MODE=none

SERVER=
stop_server() {
  if [ -n "$SERVER" ]; then
    kill "$SERVER" 2>/dev/null || true
    wait "$SERVER" 2>/dev/null || true
  fi
}
trap stop_server EXIT
trap 'exit 130' INT TERM HUP

cd "$ROOT"
"$VENV/bin/uvicorn" app.main:app --host 127.0.0.1 --port "$PORT" --workers 1 >"$DEV/server.log" 2>&1 &
SERVER=$!
for _ in $(seq 100); do
  kill -0 "$SERVER" 2>/dev/null || { echo "server exited; see $DEV/server.log" >&2; exit 1; }
  curl -fsS -o /dev/null "http://127.0.0.1:$PORT/health" 2>/dev/null && break
  sleep 0.2
done
curl -fsS -o /dev/null "http://127.0.0.1:$PORT/health" || { echo "server not healthy; see $DEV/server.log" >&2; exit 1; }
kill -0 "$SERVER" 2>/dev/null || { echo "server exited; see $DEV/server.log" >&2; exit 1; }

export FLIPTRACK_URL=http://127.0.0.1:$PORT/
if [ "$PROBE" = 1 ]; then
  export FLIPTRACK_PROBE=$DESKTOP/spike/probe.js FLIPTRACK_NO_OPEN=1
  export FLIPTRACK_WEBVIEW_DIR=$DEV/webview-probe
  timeout 60 "$BIN"
else
  export FLIPTRACK_WEBVIEW_DIR=$DEV/webview
  "$BIN"
fi
