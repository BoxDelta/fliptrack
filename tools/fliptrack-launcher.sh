#!/usr/bin/env bash
# FlipTrack app launcher (installed as ~/.local/bin/fliptrack by tools/install-linux.sh).
# Starts FlipTrack with docker compose if it isn't answering yet, waits for it, then opens it
# in its own app window (a Chromium-based browser with --app), or in the default browser.
# Messages go to desktop notifications and to ~/.local/state/fliptrack/launcher.log.
set -uo pipefail

ROOT="${FLIPTRACK_DIR:-@ROOT@}"          # the installer fills in the repo path
URL="${FLIPTRACK_URL:-http://127.0.0.1:8080/}"   # override only for testing
HEALTH="${URL%/}/health"
WAIT_SECONDS=120
STATE="${XDG_STATE_HOME:-$HOME/.local/state}/fliptrack"
LOG="$STATE/launcher.log"
mkdir -p "$STATE"

log()    { echo "$(date '+%F %T') $*" >>"$LOG"; }
notify() { notify-send -a FlipTrack -i fliptrack "FlipTrack" "$1" 2>/dev/null || true; }
fail()   { log "ERROR: $1"; notify-send -a FlipTrack -i fliptrack -u critical "FlipTrack didn't start" "$1" 2>/dev/null || true; echo "$1" >&2; exit 1; }
up()     { curl -fsS -o /dev/null -m 2 "$HEALTH" 2>/dev/null; }

# Ignore extra clicks while a start is already in progress.
exec 9>"$STATE/launcher.lock"
if ! flock -n 9; then log "already starting; ignoring this click"; exit 0; fi

if ! up; then
  command -v docker >/dev/null || fail "Docker isn't installed."
  docker info >/dev/null 2>&1 || fail "Docker isn't running. Start it with: sudo systemctl start docker"
  [ -f "$ROOT/docker-compose.yml" ] || fail "No docker-compose.yml in $ROOT"
  notify "Starting FlipTrack…"
  log "starting: docker compose up -d in $ROOT"
  (cd "$ROOT" && docker compose up -d) >>"$LOG" 2>&1 || fail "docker compose up failed; see $LOG"
  for _ in $(seq "$WAIT_SECONDS"); do up && break; sleep 1; done
  up || fail "FlipTrack didn't answer within ${WAIT_SECONDS}s at $URL; see $LOG and 'docker logs flipdesk'."
  log "FlipTrack is up"
fi
flock -u 9

open_detached() { log "opening with: $*"; setsid -f "$@" >/dev/null 2>&1 </dev/null; }

# First Chromium-based browser found wins (checked at every launch, so one installed later is picked up).
for b in chromium google-chrome-stable google-chrome brave brave-browser microsoft-edge-stable \
         vivaldi-stable vivaldi ungoogled-chromium thorium-browser helium-browser; do
  if command -v "$b" >/dev/null; then open_detached "$b" --app="$URL" --class=FlipTrack; exit 0; fi
done
if command -v flatpak >/dev/null; then
  for id in org.chromium.Chromium com.google.Chrome com.brave.Browser com.microsoft.Edge \
            com.vivaldi.Vivaldi io.github.ungoogled_software.ungoogled_chromium; do
    if flatpak info "$id" >/dev/null 2>&1; then open_detached flatpak run "$id" --app="$URL" --class=FlipTrack; exit 0; fi
  done
fi
open_detached xdg-open "$URL"
