# kickbase-bot

A bot that learns to play a [Kickbase](https://www.kickbase.com/) season in one league: which players
score points and why, where market values are heading, how much the other managers overpay on the
transfer market, and later, what to bid, sell and line up.

**Status: phase 1 of 4: data collection. The bot only reads; it does not bid, sell or change the lineup yet.**
The vision, the detailed status and what we know about the API are in [docs/PROJECT.md](docs/PROJECT.md).

> This is an unofficial hobby project, not affiliated with Kickbase. It uses the undocumented
> Kickbase API as mapped by the community in
> [kevinskyba/kickbase-api-doc](https://github.com/kevinskyba/kickbase-api-doc). The API can change
> at any time, and automated use may be against Kickbase's terms, so use it at your own risk.
> Requests are throttled (1 per second by default) to keep the load low.

## Roadmap

1. **Data collection** (this phase): a daily snapshot of the league, the market and every player,
   plus the points and scoring events of every matchday.
2. **Predictions**: expected points per player and matchday, and the direction of market values.
3. **Market model**: how much overpay wins an auction in this league, and how each manager bids.
4. **Decisions**: an optimiser for bids, sales and lineup within the budget, with a confirmation
   step, and a weekly review of what went wrong that feeds back into the models.

## Setup

Needs [uv](https://docs.astral.sh/uv/) and Python 3.12 or newer.

```bash
git clone https://github.com/Rea9eR0/kickbase-bot && cd kickbase-bot
cp .env.example .env          # then put your Kickbase login in .env
uv run kickbase-bot leagues   # shows your leagues; copy the id into KICKBASE_LEAGUE_ID in .env
uv run kickbase-bot collect   # first collection
uv run kickbase-bot report    # what the bot knows now
```

Then once, to load the history (about 2 requests per player, so roughly 15–20 minutes):

```bash
uv run kickbase-bot backfill --limit 10   # try it on a few players first
uv run kickbase-bot backfill              # then all of them; safe to interrupt and re-run
```

## Commands

| Command | What it does | Requests |
|---|---|---|
| `leagues` | Lists your leagues and their ids | 1 |
| `collect` | Daily snapshot: budget, market, table, all squads and transfers, every player's market value, fixtures. When a matchday has finished, it also runs `matchday` | ~40 |
| `matchday [--day N]` | Points and scoring events (passes, shots, duels, goals ...) of every player for one matchday | ~500 |
| `backfill` | One year of market values and past points for every player, all transfers of every manager | ~1000 |
| `backup` | Consistent copy of the database into `data/backups/` (safe while the bot runs) | 0 |
| `report` | Prints your squad, the market, the table and data counts from the local database | 0 |

## Running it every day

Market values update once a day at about 22:00 German time. The timer in `deploy/` runs at 22:30
(plus up to 20 minutes of random delay): first the collection, then a backup of the database
(`data/backups/`, the newest 14 are kept). The backup also runs when the collection fails.

The bot is meant to run on an always-on machine. Run it on **one** machine only, so two copies of
the database don't drift apart.

### On a Raspberry Pi (recommended)

1. Flash **Raspberry Pi OS Lite (64-bit)** with Raspberry Pi Imager. In its settings, set a
   hostname (e.g. `kickbase-pi`), a user, your Wi-Fi if not on Ethernet, and enable SSH with your
   public key (`~/.ssh/id_ed25519.pub`; create one with `ssh-keygen -t ed25519` if you have none).
2. Boot the Pi, then from the PC, in this folder:

   ```bash
   deploy/move-to-pi.sh youruser@kickbase-pi.local
   ```

   This installs everything on the Pi (`deploy/setup-pi.sh`), copies your `.env` and database
   over, starts the timer there and stops it on the PC.
3. To work on the code with fresh data, pull the Pi's latest backup to the PC:

   ```bash
   deploy/pull-from-pi.sh youruser@kickbase-pi.local
   ```

   This mirrors the Pi's backups to `data/pi-backups/` and replaces the PC's `data/kickbase.db`.
   To do this every day, put `KICKBASE_PI=youruser@yourpi.local` in `.env.deploy` (git-ignored) and
   install the PC timer, which runs at 23:30, or at the next boot if the PC was off:

   ```bash
   cp deploy/pc/kickbase-pull.* ~/.config/systemd/user/
   systemctl --user daemon-reload && systemctl --user enable --now kickbase-pull.timer
   ```

Logs on the Pi: Raspberry Pi OS keeps the journal in memory only, and user units log to the system
journal: `journalctl _SYSTEMD_USER_UNIT=kickbase-collect.service`. The outcome of every run is also
in the `runs` table.

To update the Pi after pushing new code: `ssh youruser@kickbase-pi.local 'bash -s' < deploy/setup-pi.sh`.

### On any Linux machine

```bash
mkdir -p ~/.config/systemd/user
cp deploy/kickbase-collect.* ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now kickbase-collect.timer
journalctl --user -u kickbase-collect -f       # see what it does
```

The service expects the project in `~/Work/kickbase-bot`. On a machine nobody stays logged in to,
also run `sudo loginctl enable-linger $USER`.

## Data

Everything is stored in `data/kickbase.db` (SQLite). Every API response is also kept as JSON in
`raw_responses`, so fields the parser does not know yet are not lost.

| Table | Contents |
|---|---|
| `players`, `teams` | Every Bundesliga player and club |
| `player_snapshots` | Daily market value, trend, average points and fitness status per player |
| `market_value_history` | Market value per player per day |
| `market_listings` | What was on your league's market at each run, with price and seller |
| `managers`, `manager_snapshots` | The managers in your league and their points, rank and team value per day |
| `squad_snapshots` | Every manager's squad per day, with purchase prices |
| `transfers` | Every transfer of every manager, with price |
| `player_matchdays` | Points and minutes per player per matchday, for every competition and season in the history (back to 2013/14 for some players), including future fixtures |
| `player_events` | The scoring events behind those points, typed by `event_types` |
| `v_transfer_overpay` (view) | Price paid vs. market value on the day of each transfer |

Some codes in the API are not documented (for example, the transfer type is assumed to be
1 = bought and 2 = sold). These are stored as they come and marked in `src/kickbase_bot/db.py`.

## Privacy

Your login lives only in `.env`, and the login token and the database live only in `data/`. Both are
git-ignored. Never commit them: the database holds the names and squads of the other managers in
your league.

## Development

```bash
uv run pytest
```

The tests run against canned responses and need no Kickbase account.
