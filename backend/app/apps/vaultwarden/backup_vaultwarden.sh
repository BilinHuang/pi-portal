#!/usr/bin/env bash
# Safe SQLite online snapshot + age/gpg encryption + optional rclone off-site copy for Vaultwarden.
set -euo pipefail

VW_DATA_DIR="${VW_DATA_DIR:-/mnt/nvme/vaultwarden/data}"
BACKUP_DIR="${VW_BACKUP_DIR:-/mnt/nvme/vaultwarden/backups}"
RCLONE_REMOTE="${VW_RCLONE_REMOTE:-}"
AGE_RECIPIENT="${VW_AGE_RECIPIENT:-}"

if [ ! -f "$VW_DATA_DIR/db.sqlite3" ]; then
  echo "Vaultwarden db.sqlite3 not found at $VW_DATA_DIR (deploy Vaultwarden first)." >&2
  exit 1
fi

mkdir -p "$BACKUP_DIR"
TS="$(date -u +%Y%m%d_%H%M%S)"
SNAP="$BACKUP_DIR/vw_${TS}.sqlite3"

sqlite3 "$VW_DATA_DIR/db.sqlite3" ".backup '$SNAP'"
ARCHIVE="$BACKUP_DIR/vw_${TS}.tar.gz"
tar -czf "$ARCHIVE" -C "$BACKUP_DIR" "$(basename "$SNAP")"
rm -f "$SNAP"

FINAL="$ARCHIVE"
if [ -n "$AGE_RECIPIENT" ] && command -v age >/dev/null 2>&1; then
  age -r "$AGE_RECIPIENT" -o "${ARCHIVE}.age" "$ARCHIVE"
  rm -f "$ARCHIVE"
  FINAL="${ARCHIVE}.age"
fi

if [ -n "$RCLONE_REMOTE" ] && command -v rclone >/dev/null 2>&1; then
  rclone copy "$FINAL" "$RCLONE_REMOTE"
fi

echo "Backup completed: $(basename "$FINAL")"
