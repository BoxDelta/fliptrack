#!/usr/bin/env bash
# Install or update the FlipTrack lead feed (AgentMail -> FlipTrack, every 5 minutes, no n8n). No sudo; safe to
# re-run, and needed again only after alerts.js or poll.js change. Keys live in one file, leads.env (chmod 600).
# It is filled once from the keys already saved in n8n, and never overwritten afterwards.
#   FLIPTRACK_NO_SYSTEMD=1   write the units but never call systemctl (for tests)
set -euo pipefail

DESKTOP=$(cd "$(dirname "$0")" && pwd)
FEEDS=$(dirname "$DESKTOP")/app/fliptrack/feeds
DATA_HOME=${XDG_DATA_HOME:-$HOME/.local/share}
CONFIG_HOME=${XDG_CONFIG_HOME:-$HOME/.config}
SHARE=$DATA_HOME/fliptrack-leads
ENV_FILE=$CONFIG_HOME/fliptrack/leads.env
UNITS=$CONFIG_HOME/systemd/user
NAME=fliptrack-leads
NODE=$(command -v node) || { echo "install: node is not installed" >&2; exit 1; }

mkdir -p "$SHARE" "$UNITS" "$(dirname "$ENV_FILE")"
cp "$FEEDS/alerts.js" "$FEEDS/poll.js" "$SHARE/"

if [ ! -f "$ENV_FILE" ]; then
  echo "==> copying the keys from n8n into $ENV_FILE"
  (umask 077 && "$NODE" "$DESKTOP/leads-env-from-n8n.js" > "$ENV_FILE.new")
  mv "$ENV_FILE.new" "$ENV_FILE"
fi
chmod 600 "$ENV_FILE"

cat > "$UNITS/$NAME.service" <<UNIT
[Unit]
Description=FlipTrack lead feed (alert emails to the deal inbox)

[Service]
Type=oneshot
EnvironmentFile=$ENV_FILE
StateDirectory=$NAME
ExecStart=$NODE $SHARE/poll.js
TimeoutStartSec=240
UNIT
cat > "$UNITS/$NAME.timer" <<UNIT
[Unit]
Description=Check for FlipTrack alert emails every 5 minutes

[Timer]
OnStartupSec=1min
OnUnitActiveSec=5min

[Install]
WantedBy=timers.target
UNIT

if [ "${FLIPTRACK_NO_SYSTEMD:-0}" != 1 ]; then
  systemctl --user daemon-reload
  systemctl --user enable --now "$NAME.timer"
  systemctl --user restart "$NAME.timer"
fi
echo "Installed. Log: journalctl --user -u $NAME -n 20"
