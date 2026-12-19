#!/usr/bin/env bash
# Sets up kickbase-bot on Raspberry Pi OS (64-bit). Runs on the Pi; safe to run again to update.
# Usually started from the PC by deploy/move-to-pi.sh.
set -euo pipefail

REPO_URL="${REPO_URL:-https://github.com/Rea9eR0/kickbase-bot.git}"
APP_DIR="$HOME/Work/kickbase-bot"   # the systemd service expects this path

echo "==> System packages"
sudo apt-get update -qq
sudo apt-get install -y -qq git sqlite3 curl rsync >/dev/null
sudo timedatectl set-timezone Europe/Berlin

echo "==> uv"
export PATH="$HOME/.local/bin:$PATH"
if ! command -v uv >/dev/null; then
  curl -LsSf https://astral.sh/uv/install.sh | sh
fi

echo "==> Code"
if [ -d "$APP_DIR/.git" ]; then
  git -C "$APP_DIR" pull --ff-only
else
  mkdir -p "$(dirname "$APP_DIR")"
  git clone --quiet "$REPO_URL" "$APP_DIR"
fi
cd "$APP_DIR"
uv sync --frozen
uv run --frozen pytest -q

echo "==> systemd timer"
mkdir -p "$HOME/.config/systemd/user"
cp deploy/kickbase-collect.service deploy/kickbase-collect.timer "$HOME/.config/systemd/user/"
systemctl --user daemon-reload
# Let user timers run without anyone being logged in.
sudo loginctl enable-linger "$USER"

if [ -f .env ] && [ -f data/kickbase.db ]; then
  systemctl --user enable --now kickbase-collect.timer
  systemctl --user list-timers kickbase-collect.timer --no-pager
else
  echo "Timer installed but not started: .env and data/kickbase.db are copied over by deploy/move-to-pi.sh."
fi
