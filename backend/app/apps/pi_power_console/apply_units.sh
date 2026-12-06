#!/usr/bin/env bash
# Install generated systemd-socket-proxyd units on Raspberry Pi 5 and enable only .socket listeners.
set -euo pipefail

UNITS_DIR="${1:-$(cd "$(dirname "$0")/../../../.." && pwd)/data/pi_power_console/units}"
if [ ! -d "$UNITS_DIR" ]; then
  echo "Units directory not found: $UNITS_DIR (click '导出全部 systemd 单元' in Pi Console first)" >&2
  exit 1
fi

sudo cp "$UNITS_DIR"/*.service "$UNITS_DIR"/*.socket /etc/systemd/system/
sudo systemctl daemon-reload

for sock in "$UNITS_DIR"/*-proxy.socket; do
  [ -f "$sock" ] || continue
  base="$(basename "$sock")"
  proxy_svc="${base%.socket}.service"
  svc="${base%-proxy.socket}.service"
  sudo systemctl disable "$svc" 2>/dev/null || true
  # Restart proxy only if it is currently active so updated --exit-idle-time takes effect
  if sudo systemctl is-active --quiet "$proxy_svc"; then
    sudo systemctl restart "$proxy_svc"
  fi
  sudo systemctl enable --now "$base"
  echo "Enabled on-demand socket: $base (main unit $svc remains asleep until woken)"
done
