# kickbase-bot: vision, status and handoff notes

This file is the shared memory of the project. Anyone (person or agent) picking the work up should
read it first, and update the **Status** and **Next steps** sections whenever something changes.

## The vision

A bot that plays a full Kickbase season in **one specific league** and wins it. It should understand
the game as deeply as a strong human manager and improve over the season by learning from its own
mistakes. Concretely, it should know:

- **What a player costs**: market value, where it is heading, and what the market price will be.
- **How many points a player usually gets, and why**: Kickbase points are the sum of match events
  (passes, shots, duels, goals, cards, ...), so the bot models *how* each player scores, not just
  his average.
- **Whether he will play**: starting probability, injuries, rotation, fixtures and opponent strength.
- **How the transfer market behaves in this league**: how much overpay wins an auction, and how
  each rival manager bids.
- **Its own mistakes**: every decision is logged with what was predicted and what happened, and the
  models are retrained and corrected from that.

### Architecture

```
1 Collector  ->  2 Database  ->  3 Models  ->  4 Decision engine  ->  5 Executor  ->  6 Review/learning
 (daily, API)     (SQLite)       (points,       (optimiser under      (API calls,      (post-mortem,
                                  market value,   budget + squad        confirmation     retraining)
                                  overpay,        rules)                step first)
                                  opponents)
```

### Phases

| Phase | Goal | Status |
|---|---|---|
| 1 | **Data collection**: read-only collector, SQLite, daily timer | **done** (first real run 2026-12-19) |
| 2 | **Predictions**: expected points per player per matchday; market value trend | next |
| 3 | **Market model**: overpay needed to win an auction; per-rival bidding behaviour | |
| 4 | **Decisions**: optimiser (bids, sales, lineup) with a confirmation step (e.g. Telegram), then a weekly review that feeds back into the models | |

Planned stack for later phases: pandas, LightGBM (prediction), PuLP or OR-Tools (integer
optimisation), optionally an LLM for reading injury/lineup news and writing the weekly review.

## Ground rules

- **Read-only until phase 4.** The client has no methods that bid, sell or change the lineup. When
  they are added, every action goes through a confirmation step first, and there is a dry-run mode.
- **Secrets and league data never go into git.** The login lives in `.env`, the token and database
  in `data/`. Both are git-ignored. The repo is public. Don't put league names, manager names or ids
  in committed files either.
- **Be gentle with the API.** It is unofficial; at most 1 request per second (`KICKBASE_REQUEST_DELAY`),
  reuse the cached token, and no needless re-fetching.
- **Keep raw responses.** Every response goes to `raw_responses`, so new fields can be parsed later
  from history without re-fetching.
- Tests run against canned responses (`tests/`) and need no account: `uv run pytest`.

## Status (updated 2026-12-20, evening)

### Done
- `src/kickbase_bot/client.py`: Kickbase API v4 client (GET only), token cache in
  `data/.token.json` (mode 600), re-login on 401, retries on 429/5xx, throttling.
- `src/kickbase_bot/db.py`: schema plus migrations in `_migrate()`. Add a migration there for
  every schema change, because real databases exist. `backup_database()` makes consistent copies.
- `src/kickbase_bot/collect.py`: `daily`, `matchday` and `backfill` jobs.
- `src/kickbase_bot/report.py`: plain-text report.
- `deploy/`: systemd service and timer (22:30 Europe/Berlin: backup, then collect), plus
  `setup-pi.sh`, `move-to-pi.sh` and `pull-from-pi.sh` for running on a Raspberry Pi.
- First real collection (2026-12-19): 505 requests, no errors. Backfill (2026-12-19): 958 requests,
  no errors: 173k daily market values (one year, all 475 players) and 67k matchday rows back to
  2013/14 across Bundesliga, 2. Bundesliga, La Liga and MLS.
- Fixed in v0.3: matchday rows now carry the competition; before, a 2. Bundesliga matchday could
  overwrite a Bundesliga one. The migration re-parsed the stored raw responses, no new requests.

### Running in production (since 2026-12-20)
- **The bot runs on the user's Raspberry Pi 5** (Raspberry Pi OS Lite 64-bit, project in
  `~/Work/kickbase-bot` there, user systemd timer with linger enabled). Daily 22:30 Berlin time:
  `collect`, then `backup` (newest 14 kept in `data/backups/`). The Pi's database is the source of truth.
- **The PC does not collect.** Its `kickbase-pull.timer` (23:30, catches up at boot) runs
  `deploy/pull-from-pi.sh`, which mirrors the Pi's backups to `data/pi-backups/` and replaces the
  PC's `data/kickbase.db`. So the PC copy is for development and is overwritten daily. The Pi's
  address is in the PC's git-ignored `.env.deploy`.
- Deploy code changes to the Pi: push to GitHub, then
  `ssh <pi> 'bash -s' < deploy/setup-pi.sh` (pulls, syncs, runs the tests, reinstalls the units).
- Pi logs: `journalctl _SYSTEMD_USER_UNIT=kickbase-collect.service` (in memory only; the `runs`
  table keeps every run's outcome).

### Not done yet
- The league is new and small, so there is little transfer history yet. The overpay model (phase 3)
  needs a few weeks of daily snapshots of the market before it has anything to learn from.

## What we learned about the API and the game

Verified against real responses (2026-12-19):

- **Points = the sum of the player's match events.** For every player, `player_matchdays.points`
  equals `SUM(player_events.points)` for that matchday. So the event breakdown fully explains
  scoring. Example event types by frequency: possession lost (-), forward zone pass (+), pass into
  the final third (+), accurate long ball (+), clearance in the box (+), team goal (+5 each),
  goal conceded (-5 each). Names are in `event_types` (621 types, from `/v4/live/eventtypes`).
- **Negative event types are match markers** worth 0 points: -9 kickoff, -10/-11 half-time,
  -12 full time, -20 stoppage time(?). -1 seems to be "subbed off" and -2 "subbed on"; -7 and -8
  appear at minute 0 for starters (exact meaning unverified).
- **The performance history** (`/players/{id}/performance`) lists every season and competition the
  player played in (`n`: "Bundesliga", "2. Bundesliga", ...), with all 34 matchdays of the current
  season including future ones (`mdst` 0, no points). `mp` is minutes played as text ("92'").
- **Match centre status `st`** (in `player_matchdays.status`): 5 = played the full match,
  3 = subbed on or off, 1 and 4 = did not play (points are NULL then).
- **Match centre `mt` is the match length** (e.g. 94 incl. stoppage time), not minutes played; it
  is stored as `match_minutes`. Real minutes played come only from the performance history (`mp`,
  filled by `backfill`).
- **Transfer type `tty` 2 = sold.** Players sold to Kickbase go for exactly their market value and
  disappear from the squad. 1 = bought is assumed.
- **Squads carry no purchase price**, only `mvgl` (value gain since purchase); the purchase price is
  derived as `mv - mvgl`.
- **Kickbase's own market listings** are priced at exactly the market value; `exs` is the seconds
  left on the listing. No listing from a manager has been seen yet, so the seller field `u` is
  still unverified.
- **`prob` (start probability)** is sent on team pages, the market and your squad: the app's
  lineup forecast. Stored as `start_probability`. The scale is unverified (looks like 1 = sure
  starter up to 5).
- **League rules from `/v4/leagues/{id}/me`**: `mppu` = max players per squad (18), `mpst` = max
  players from the same club (4), `mgc` = number of managers, `mgm` = max managers, `b` = budget,
  `tpc` = your players per club.
- Market values update once a day at ~22:00 German time (`mvud` in the market response).
- The league's team pages are at `/v4/leagues/{id}/teams/{tid}/teamprofile/` (trailing slash);
  they give every player with market value, average points, status and `prob`, and are the cheap
  way to snapshot all ~475 players (18 requests).

Still open:
- The meaning of `st` on team pages (fitness status codes), `lst`, `mvt`, `sdmvt` (perhaps the 7-day
  change), `rph` (recent points history), `mc`, `k` in the match centre.
- What a manager's listing looks like on the market (seller field), and what offers look like.
- Rule check: what happens with a negative budget at kickoff in this league (commonly no points).

## Next steps (phase 2: predictions)

1. Check after a few days that the Pi's runs are all `ok` and that matchday 14 was collected
   automatically (`SELECT * FROM runs` on the PC copy).
2. Build a feature table per (player, matchday): position, club, opponent strength (from the league
   table and team goals), home/away, recent points and minutes, start probability, status, and the
   player's event mix (share of points from passes vs. duels vs. goals).
3. Train an expected-points model (start simple: a baseline of points per 90 minutes times start
   probability; then LightGBM). Evaluate on the last matchdays it has not seen, and log the error.
4. Market value model: predict the change over the next 1/3/7 days from the value trend, recent
   points, start probability and market demand.
5. Add predictions to the report: best value-for-money players on the market and in the squad.
6. Start a `decisions`/`predictions` log table now, so phase 4's learning loop has data from day one.

## Useful queries

```sql
-- how a player gets his points (top event types)
SELECT t.name, COUNT(*) n, SUM(e.points) pts FROM player_events e
JOIN event_types t USING (event_type) WHERE e.player_id = ? GROUP BY 1 ORDER BY pts DESC;

-- overpay on past transfers
SELECT * FROM v_transfer_overpay ORDER BY happened_at DESC;

-- what the last run did
SELECT * FROM runs ORDER BY run_id DESC LIMIT 5;
```
