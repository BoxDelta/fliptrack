#!/usr/bin/env bash
# Install a FlipTrack app launcher for this user (no sudo):
#   ~/.local/bin/fliptrack (from tools/fliptrack-launcher.sh), icons in ~/.local/share/icons/hicolor,
#   ~/.local/share/applications/fliptrack.desktop (shows in GNOME's app grid).
# The launcher starts FlipTrack with `docker compose up -d` in this repo if http://127.0.0.1:8080
# isn't answering, waits for it, then opens it in an app window (Chromium-based browser with --app)
# or in the default browser. Re-run after moving the repo or changing the launcher.
# Run from anywhere: bash ~/Projects/fliptrack/tools/install-linux.sh
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
ICONS="$HOME/.local/share/icons/hicolor"
SRC="$ROOT/app/fliptrack/static"
APPS="$HOME/.local/share/applications"

mkdir -p "$HOME/.local/bin" "$APPS"
# Escape for sed: the repo path may contain & or |.
root_sed=$(printf '%s' "$ROOT" | sed 's/[&|\\]/\\&/g')
sed "s|@ROOT@|$root_sed|" "$ROOT/tools/fliptrack-launcher.sh" > "$HOME/.local/bin/fliptrack.new"
chmod 755 "$HOME/.local/bin/fliptrack.new"
mv -f "$HOME/.local/bin/fliptrack.new" "$HOME/.local/bin/fliptrack"

for s in 32 96 192 512; do
  mkdir -p "$ICONS/${s}x${s}/apps"
  install -m 644 "$SRC/icons/icon-$s.png" "$ICONS/${s}x${s}/apps/fliptrack.png"
done
mkdir -p "$ICONS/scalable/apps"
install -m 644 "$SRC/logo.svg" "$ICONS/scalable/apps/fliptrack.svg"

cat > "$APPS/fliptrack.desktop" <<DESKTOP
[Desktop Entry]
Type=Application
Name=FlipTrack
GenericName=Resale tracker
Comment=Track inventory, deals and sales (starts the FlipTrack container if needed)
Exec=$HOME/.local/bin/fliptrack
Icon=fliptrack
Terminal=false
Categories=Office;Finance;
Keywords=resale;flip;inventory;deals;sales;kijiji;craigslist;
StartupNotify=false
DESKTOP
update-desktop-database "$APPS" 2>/dev/null || true
gtk-update-icon-cache -q -t "$ICONS" 2>/dev/null || true

echo "Installed. Open FlipTrack from the app grid (Super key, type FlipTrack), or run: fliptrack"
found=""
for b in chromium google-chrome-stable google-chrome brave brave-browser microsoft-edge-stable \
         vivaldi-stable vivaldi ungoogled-chromium thorium-browser helium-browser; do
  command -v "$b" >/dev/null && { found="$b"; break; }
done
if [ -z "$found" ] && command -v flatpak >/dev/null; then
  for id in org.chromium.Chromium com.google.Chrome com.brave.Browser com.microsoft.Edge \
            com.vivaldi.Vivaldi io.github.ungoogled_software.ungoogled_chromium; do
    flatpak info "$id" >/dev/null 2>&1 && { found="flatpak $id"; break; }
  done
fi
if [ -n "$found" ]; then echo "App window: $found --app"
else echo "Note: no Chromium-based browser found, so FlipTrack opens in a tab of your default browser. Install one (e.g. sudo pacman -S chromium) and the launcher uses it next time."; fi
docker info >/dev/null 2>&1 || echo "Note: Docker isn't reachable right now; the launcher needs it (sudo systemctl enable --now docker)."
