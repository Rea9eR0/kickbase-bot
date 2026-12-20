#!/usr/bin/env bash
# Mirrors the Pi's nightly database backups to this PC (data/pi-backups/) and makes the newest one
# the local development database. The Pi stays the source of truth; local changes to
# data/kickbase.db are overwritten.  Usage: deploy/pull-from-pi.sh user@host  (or set KICKBASE_PI)
set -euo pipefail

cd "$(dirname "$0")/.."
if [ -z "${1:-}" ] && [ -z "${KICKBASE_PI:-}" ] && [ -f .env.deploy ]; then
  KICKBASE_PI="$(sed -n 's/^KICKBASE_PI=//p' .env.deploy)"
fi
PI="${1:-${KICKBASE_PI:?usage: deploy/pull-from-pi.sh user@host (or put KICKBASE_PI=user@host in .env.deploy)}}"

mkdir -p data/pi-backups
rsync -a --delete -e "ssh -o BatchMode=yes" "$PI:Work/kickbase-bot/data/backups/" data/pi-backups/
latest="$(ls -1 data/pi-backups/kickbase-*.db | tail -n 1)"

# Remove the old database's WAL files first: applied to the new copy they would corrupt it.
rm -f data/kickbase.db-wal data/kickbase.db-shm
cp "$latest" data/kickbase.db.tmp
mv data/kickbase.db.tmp data/kickbase.db
echo "Local database is now $(basename "$latest")"
