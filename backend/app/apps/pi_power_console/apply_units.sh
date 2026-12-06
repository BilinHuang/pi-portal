#!/usr/bin/env bash
# Install generated systemd-socket-proxyd units on Raspberry Pi 5, rebind changed sockets, and verify unit binding.
set -euo pipefail

UNITS_DIR="${1:-$(cd "$(dirname "$0")/../../../.." && pwd)/data/pi_power_console/units}"
if [ ! -d "$UNITS_DIR" ]; then
  echo "Units directory not found: $UNITS_DIR (click '导出全部 systemd 单元' in Pi Console first)" >&2
  exit 1
fi

socket_has_exact_listen() {
  local unit="$1"
  local target="$2"
  local raw
  raw="$(systemctl show -p Listen --value "$unit" 2>/dev/null || true)"
  # systemd formats Listen entries like: "127.0.0.1:18222 (Stream)"
  while IFS= read -r line; do
    for tok in $line; do
      if [ "$tok" = "$target" ]; then
        return 0
      fi
    done
  done <<< "$raw"
  return 1
}

sudo cp "$UNITS_DIR"/*.service "$UNITS_DIR"/*.socket /etc/systemd/system/
sudo systemctl daemon-reload

for sock in "$UNITS_DIR"/*-proxy.socket; do
  [ -f "$sock" ] || continue
  base="$(basename "$sock")"
  proxy_svc="${base%.socket}.service"
  svc="${base%-proxy.socket}.service"
  expected_listen="$(grep -E '^ListenStream=' "$sock" | head -n 1 | cut -d= -f2- | tr -d '[:space:]')"

  if [ -z "$expected_listen" ]; then
    echo "ERROR: Missing ListenStream in $sock" >&2
    exit 1
  fi

  sudo systemctl disable "$svc" 2>/dev/null || true

  if sudo systemctl is-active --quiet "$base"; then
    if ! socket_has_exact_listen "$base" "$expected_listen"; then
      echo "Listen address changed for $base -> $expected_listen; stopping proxy and restarting socket..."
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

  # Verify THIS specific socket unit is active+listening on the exact expected address:port
  active_state="$(systemctl show -p ActiveState --value "$base" 2>/dev/null || true)"
  sub_state="$(systemctl show -p SubState --value "$base" 2>/dev/null || true)"
  if [ "$active_state" != "active" ] || [ "$sub_state" != "listening" ] || ! socket_has_exact_listen "$base" "$expected_listen"; then
    echo "ERROR: Socket $base failed verification (ActiveState=$active_state, SubState=$sub_state, expected=$expected_listen)." >&2
    exit 1
  fi

  if command -v ss >/dev/null 2>&1; then
    if ! ss -lntH | awk -v addr="$expected_listen" '$4 == addr { found = 1 } END { exit !found }'; then
      echo "ERROR: Kernel socket table does not show exact listener on $expected_listen for $base." >&2
      exit 1
    fi
  fi

  echo "Verified on-demand socket: $base active/listening on ${expected_listen} (main unit $svc stays asleep until woken)"
done
