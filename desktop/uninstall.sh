#!/usr/bin/env bash
# Remove the installed FlipTrack (preview). Data, config and the env file are kept.
#   FLIPTRACK_NO_SYSTEMD=1   never call systemctl (for tests)
set -euo pipefail

NO_SYSTEMD=${FLIPTRACK_NO_SYSTEMD:-0}
NAME=fliptrack-desktop
DATA_HOME=${XDG_DATA_HOME:-$HOME/.local/share}
CONFIG_HOME=${XDG_CONFIG_HOME:-$HOME/.config}
SHARE=$DATA_HOME/fliptrack
UNIT=$CONFIG_HOME/systemd/user/fliptrack.service
ICONS=$DATA_HOME/icons/hicolor

if [ "$NO_SYSTEMD" != 1 ] && [ -f "$UNIT" ]; then
  systemctl --user disable --now fliptrack.service
fi
rm -f "${UNIT:?}"
[ "$NO_SYSTEMD" = 1 ] || systemctl --user daemon-reload

rm -f "${HOME:?}/.local/bin/${NAME:?}" "${DATA_HOME:?}/applications/${NAME:?}.desktop"
for size in 32 96 192 512; do
  rm -f "${ICONS:?}/${size:?}x${size:?}/apps/${NAME:?}.png"
done
if [ -f "$ICONS/icon-theme.cache" ] && command -v gtk-update-icon-cache >/dev/null; then
  gtk-update-icon-cache -q -t "$ICONS" || true
fi
rm -rf "${SHARE:?}/app" "${SHARE:?}/app.new" "${SHARE:?}/venv" "${SHARE:?}/bin"

cat <<DONE
Removed the program. Kept:
  data:            $SHARE/data
  config:          $SHARE/config
  window sign-in:  $SHARE/webview
  settings:        $CONFIG_HOME/fliptrack/env
DONE
