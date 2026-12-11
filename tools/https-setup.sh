#!/usr/bin/env bash
# Turn on HTTPS for FlipTrack on your home network (for the phone camera), or turn it off.
#   bash tools/https-setup.sh              # use this PC's current LAN address
#   bash tools/https-setup.sh 192.168.1.72 # or give the address yourself
#   bash tools/https-setup.sh --off        # stop the HTTPS container and go back to plain http
# No sudo needed. Re-run it if the PC's LAN address changes (a DHCP reservation in your router
# keeps it fixed); the phone keeps trusting the same certificate authority.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
ENVF="$ROOT/.env"
LINE="COMPOSE_FILE=docker-compose.yml:docker-compose.https.yml"

drop_line() { [ -f "$ENVF" ] && sed -i '/^COMPOSE_FILE=/d' "$ENVF" || true; }

if [ "${1:-}" = "--off" ]; then
  docker compose -f docker-compose.yml -f docker-compose.https.yml rm -sf https >/dev/null 2>&1 || true
  drop_line
  docker compose up -d   # recreates FlipTrack without the HTTPS settings
  echo "HTTPS is off. FlipTrack is on http://127.0.0.1:8080 (certificates are kept in config/https)."
  exit 0
fi

IP="${1:-$(ip -4 route get 1.1.1.1 2>/dev/null | sed -n 's/.* src \([0-9.]*\).*/\1/p')}"
if ! [[ "$IP" =~ ^([0-9]{1,3}\.){3}[0-9]{1,3}$ ]]; then
  echo "Couldn't find this PC's LAN address; give it: bash tools/https-setup.sh 192.168.1.50" >&2; exit 1
fi
case "$IP" in 127.*) echo "$IP is this PC only; give the LAN address (ip -4 addr)." >&2; exit 1;; esac

mkdir -p config/https/data config/https/caddy-config
cat > config/https/lan.env <<ENV
# Written by tools/https-setup.sh
FLIPTRACK_LAN_IP=$IP
FLIPTRACK_HTTPS_URL=https://$IP:8443
FLIPTRACK_LAN_HTTP_URL=http://$IP:8080
ENV
drop_line
echo "$LINE" >> "$ENVF"

docker compose up -d --build   # rebuilds FlipTrack from this checkout (needed for the Phone & HTTPS page)
CA="config/https/data/caddy/pki/authorities/local/root.crt"
for _ in $(seq 60); do
  [ -f "$CA" ] && curl -fsS --cacert "$CA" -o /dev/null -m 3 "https://$IP:8443/health" 2>/dev/null && break
  sleep 1
done
if ! curl -fsS --cacert "$CA" -o /dev/null -m 3 "https://$IP:8443/health" 2>/dev/null; then
  echo "HTTPS didn't come up; see: docker logs fliptrack-https" >&2; exit 1
fi
echo
echo "HTTPS is on: https://$IP:8443 (certificate checked)."
echo "Next, on this PC open http://127.0.0.1:8080/settings/fliptrack/phone and follow the steps"
echo "to trust FlipTrack's certificate on your phone (one time)."
if command -v ufw >/dev/null && systemctl is-active -q ufw 2>/dev/null; then
  echo "ufw is on: if the phone can't connect, allow the port: sudo ufw allow 8443/tcp"
fi
