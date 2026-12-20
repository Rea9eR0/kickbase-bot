#!/usr/bin/env bash
# Sets up kickbase-bot on Raspberry Pi OS (64-bit). Runs on the Pi; safe to run again to update.
# Usually started from the PC by deploy/move-to-pi.sh.
set -euo pipefail

REPO_URL="${REPO_URL:-https://github.com/Rea9eR0/kickbase-bot.git}"
APP_DIR="$HOME/Work/kickbase-bot"   # the systemd service expects this path

echo "==> System packages and settings"
missing=()
for cmd in git sqlite3 curl rsync; do
  command -v "$cmd" >/dev/null || missing+=("$cmd")
done
linger="$(loginctl show-user "$USER" -p Linger --value 2>/dev/null || echo no)"
if [ ${#missing[@]} -gt 0 ] || [ "$linger" != yes ]; then
  root_cmd="sudo loginctl enable-linger $USER"
  [ ${#missing[@]} -gt 0 ] && root_cmd="sudo apt-get update && sudo apt-get install -y ${missing[*]} && $root_cmd"
  if sudo -n true 2>/dev/null; then
    bash -c "$root_cmd"
  else
    # Linger lets the user's timers run while nobody is logged in.
    echo "This needs root once, and sudo asks for a password. Run this on the Pi, then run setup again:"
    echo "  $root_cmd"
    exit 3
  fi
fi
if [ "$(timedatectl show -p Timezone --value 2>/dev/null)" != Europe/Berlin ]; then
  echo "Note: the system time zone is not Europe/Berlin (the timer uses Berlin time anyway)."
fi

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

if [ -f .env ] && [ -f data/kickbase.db ]; then
  systemctl --user enable --now kickbase-collect.timer
  systemctl --user list-timers kickbase-collect.timer --no-pager
else
  echo "Timer installed but not started: .env and data/kickbase.db are copied over by deploy/move-to-pi.sh."
fi
