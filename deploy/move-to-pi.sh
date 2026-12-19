#!/usr/bin/env bash
# Moves the bot from this PC to the Pi: sets the Pi up, copies .env and the database, starts the
# daily timer there and stops it here. Run from the PC:  deploy/move-to-pi.sh user@kickbase-pi.local
set -euo pipefail

PI="${1:?usage: deploy/move-to-pi.sh user@host}"
APP="Work/kickbase-bot"
cd "$(dirname "$0")/.."

[ -f .env ] || { echo "No .env on this PC"; exit 1; }
ssh -o BatchMode=yes "$PI" true || { echo "Cannot ssh to $PI without a password; check the key"; exit 1; }
if ssh "$PI" "test -f $APP/data/kickbase.db" && [ "${FORCE:-0}" != 1 ]; then
  echo "The Pi already has a database; set FORCE=1 to overwrite it with this PC's copy"; exit 1
fi

echo "==> Setting up the Pi"
ssh "$PI" 'bash -s' < deploy/setup-pi.sh

echo "==> Stopping the collector on this PC (if it was installed)"
systemctl --user disable --now kickbase-collect.timer 2>/dev/null || true

echo "==> Copying the database and .env"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
db="$(uv run kickbase-bot backup --dir "$tmp" --keep 1 2>&1 | sed -n 's/.*Backup written to //p')"
ssh "$PI" "mkdir -p $APP/data && chmod 700 $APP/data"
scp -q "$db" "$PI:$APP/data/kickbase.db"
scp -q .env "$PI:$APP/.env"
ssh "$PI" "chmod 600 $APP/.env"

echo "==> Starting the daily timer on the Pi"
ssh "$PI" "cd $APP && PATH=\$HOME/.local/bin:\$PATH uv run --frozen kickbase-bot report | tail -3 \
  && systemctl --user enable --now kickbase-collect.timer \
  && systemctl --user list-timers kickbase-collect.timer --no-pager"
echo "Done. The Pi is now the bot; this PC keeps a development copy (refresh it with deploy/pull-from-pi.sh)."
