#!/usr/bin/env bash
# Cron helper: update all bare --mirror backup repos under PORTAL_GIT_MIRRORS_DIR.
set -euo pipefail

MIRRORS_DIR="${PORTAL_GIT_MIRRORS_DIR:-$(cd "$(dirname "$0")/../../../.." && pwd)/data/gitea_git/mirrors}"
if [ ! -d "$MIRRORS_DIR" ]; then
  exit 0
fi

for repo in "$MIRRORS_DIR"/*.git; do
  [ -d "$repo" ] || continue
  echo "[$(date -Iseconds)] Syncing $repo"
  git -C "$repo" remote update --prune || true
done
