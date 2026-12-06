#!/usr/bin/env bash
# Install generated systemd-socket-proxyd units on Raspberry Pi 5, rebind changed sockets, and verify listening ports.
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
  expected_listen="$(grep -E '^ListenStream=' "$sock" | head -n 1 | cut -d= -f2- | tr -d '[:space:]')"
  expected_port="${expected_listen##*:}"

  sudo systemctl disable "$svc" 2>/dev/null || true

  current_listen="$(systemctl show -p Listen --value "$base" 2>/dev/null || true)"
  if sudo systemctl is-active --quiet "$base"; then
    if [ -n "$expected_listen" ] && ! printf '%s\n' "$current_listen" | grep -Fq "$expected_listen"; then
      echo "Listen address changed for $base ($current_listen -> $expected_listen); restarting socket..."
      sudo systemctl stop "$proxy_svc" 2>/dev/null || true
      sudo systemctl restart "$base"
    elif sudo systemctl is-active --quiet "$proxy_svc"; then
      echo "Restarting active proxy $proxy_svc to apply updated idle timeout..."
      sudo systemctl restart "$proxy_svc"
    fi
  else
    sudo systemctl enable --now "$base"
  fi

  sudo systemctl enable "$base" >/dev/null 2>&1 || true

  if [ -n "$expected_port" ] && command -v ss >/dev/null 2>&1; then
    if ! ss -lntH | awk '{print $4}' | grep -Eq ":${expected_port}$"; then
      echo "ERROR: Expected socket $base to listen on $expected_listen, but port :${expected_port} is not listening." >&2
      exit 1
    fi
  fi
  echo "Verified on-demand socket: $base listening on ${expected_listen} (main unit $svc stays asleep until woken)"
done
