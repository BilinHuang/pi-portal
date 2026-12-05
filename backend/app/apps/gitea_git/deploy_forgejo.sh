#!/usr/bin/env bash
# Deploy single-binary Forgejo (SQLite, ~80-120MB RAM) bound to loopback on Raspberry Pi 5.
set -euo pipefail

FORGEJO_VER="${FORGEJO_VER:-9.0.3}"
INSTALL_DIR="${INSTALL_DIR:-/opt/forgejo}"
DATA_DIR="${DATA_DIR:-/mnt/nvme/forgejo}"

mkdir -p "$INSTALL_DIR" "$DATA_DIR"
ARCH="$(uname -m)"
case "$ARCH" in
  aarch64|arm64) BIN_ARCH="linux-arm64" ;;
  x86_64)        BIN_ARCH="linux-amd64" ;;
  *) echo "Unsupported arch: $ARCH" >&2; exit 1 ;;
esac

URL="https://codeberg.org/forgejo/forgejo/releases/download/v${FORGEJO_VER}/forgejo-${FORGEJO_VER}-${BIN_ARCH}"
echo "Downloading Forgejo v${FORGEJO_VER} (${BIN_ARCH})..."
curl -fsSL "$URL" -o "$INSTALL_DIR/forgejo"
chmod +x "$INSTALL_DIR/forgejo"

echo "Done. Configure app.ini with HTTP_ADDR=localhost, HTTP_PORT=3000, DB_TYPE=sqlite3, DISABLE_REGISTRATION=true."
echo "Expose only via Cloudflare Tunnel."
