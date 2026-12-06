#!/usr/bin/env bash
# Safe SQLite online snapshot + mandatory age encryption + verified rclone off-site copy for Vaultwarden.
set -euo pipefail

VW_DATA_DIR="${VW_DATA_DIR:-/mnt/nvme/vaultwarden/data}"
BACKUP_DIR="${VW_BACKUP_DIR:-/mnt/nvme/vaultwarden/backups}"
RCLONE_REMOTE="${VW_RCLONE_REMOTE:-}"
AGE_RECIPIENT="${VW_AGE_RECIPIENT:-}"

if [ -z "$AGE_RECIPIENT" ]; then
  echo "Refusing unencrypted backup: VW_AGE_RECIPIENT is not configured." >&2
  exit 1
fi

if ! command -v age >/dev/null 2>&1; then
  echo "Refusing unencrypted backup: 'age' binary is not installed." >&2
  exit 1
fi

if ! command -v sqlite3 >/dev/null 2>&1; then
  echo "Backup failed: 'sqlite3' binary is not installed." >&2
  exit 1
fi

if [ ! -f "$VW_DATA_DIR/db.sqlite3" ]; then
  echo "Vaultwarden db.sqlite3 not found at $VW_DATA_DIR (deploy Vaultwarden first)." >&2
  exit 1
fi

if [ -n "$RCLONE_REMOTE" ] && ! command -v rclone >/dev/null 2>&1; then
  echo "Backup aborted: VW_RCLONE_REMOTE is set but 'rclone' binary is not installed." >&2
  exit 1
fi

mkdir -p "$BACKUP_DIR"
TS="$(date -u +%Y%m%d_%H%M%S)"
SNAP="$BACKUP_DIR/.vw_${TS}.sqlite3.tmp"
ARCHIVE="$BACKUP_DIR/.vw_${TS}.tar.gz.tmp"
ENCRYPTED="$BACKUP_DIR/vw_${TS}.tar.gz.age"
BACKUP_VERIFIED=0

cleanup() {
  rm -f "$SNAP" "$ARCHIVE"
  if [ "$BACKUP_VERIFIED" -ne 1 ]; then
    rm -f "$ENCRYPTED"
  fi
}
trap cleanup EXIT

sqlite3 "$VW_DATA_DIR/db.sqlite3" ".backup '$SNAP'"
tar -czf "$ARCHIVE" -C "$BACKUP_DIR" "$(basename "$SNAP")"
rm -f "$SNAP"

age -r "$AGE_RECIPIENT" -o "$ENCRYPTED" "$ARCHIVE"
rm -f "$ARCHIVE"

# Verify ciphertext exists, is non-empty, and carries the age v1 header
if [ ! -s "$ENCRYPTED" ] || ! head -n 1 "$ENCRYPTED" | grep -q "^age-encryption.org/v1"; then
  echo "Backup failed: encrypted archive verification failed." >&2
  exit 1
fi

if [ -n "$RCLONE_REMOTE" ]; then
  rclone copy "$ENCRYPTED" "$RCLONE_REMOTE"
fi

BACKUP_VERIFIED=1
echo "Encrypted backup completed: $(basename "$ENCRYPTED")"
