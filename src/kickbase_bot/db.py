"""SQLite storage.

Two layers:
- raw_responses keeps every API response as JSON, so fields we don't parse yet are never lost.
- The other tables hold the parsed facts the models in later phases will learn from.
"""

import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    run_id      INTEGER PRIMARY KEY,
    kind        TEXT NOT NULL,
    started_at  TEXT NOT NULL,
    finished_at TEXT,
    requests    INTEGER,
    status      TEXT,          -- running | ok | failed
    error       TEXT
);

CREATE TABLE IF NOT EXISTS raw_responses (
    id          INTEGER PRIMARY KEY,
    run_id      INTEGER,
    fetched_at  TEXT NOT NULL,
    path        TEXT NOT NULL,
    params      TEXT,
    body        TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS raw_responses_path ON raw_responses(path, fetched_at);

CREATE TABLE IF NOT EXISTS teams (
    team_id     TEXT PRIMARY KEY,
    name        TEXT,
    updated_at  TEXT
);

-- Positions: 1 goalkeeper, 2 defender, 3 midfielder, 4 forward.
CREATE TABLE IF NOT EXISTS players (
    player_id   TEXT PRIMARY KEY,
    name        TEXT,
    team_id     TEXT,
    position    INTEGER,
    updated_at  TEXT
);

-- One row per player per day, taken from the league's team pages.
CREATE TABLE IF NOT EXISTS player_snapshots (
    snapshot_date   TEXT NOT NULL,
    player_id       TEXT NOT NULL,
    team_id         TEXT,
    market_value    INTEGER,
    mv_trend        INTEGER,   -- Kickbase's trend arrow (raw code)
    mv_change_1d    INTEGER,
    avg_points      INTEGER,
    status          INTEGER,   -- fit/injured/etc. (raw code)
    owner_status    INTEGER,   -- raw `lst` code
    start_probability INTEGER, -- raw `prob`: lineup forecast shown in the app (1 = sure starter ... 5, unverified)
    PRIMARY KEY (snapshot_date, player_id)
);

-- Daily market value per player. `date` is the day Kickbase recorded the value.
CREATE TABLE IF NOT EXISTS market_value_history (
    player_id    TEXT NOT NULL,
    date         TEXT NOT NULL,
    market_value INTEGER NOT NULL,
    PRIMARY KEY (player_id, date)
);

-- What was on the league's transfer market at each collection run.
CREATE TABLE IF NOT EXISTS market_listings (
    snapshot_at   TEXT NOT NULL,
    player_id     TEXT NOT NULL,
    seller_id     TEXT,         -- NULL when Kickbase itself is selling
    price         INTEGER,
    market_value  INTEGER,
    expires_in_s  INTEGER,
    offer_count   INTEGER,
    start_probability INTEGER,
    raw           TEXT,
    PRIMARY KEY (snapshot_at, player_id)
);

CREATE TABLE IF NOT EXISTS managers (
    manager_id  TEXT PRIMARY KEY,
    name        TEXT,
    is_me       INTEGER DEFAULT 0,
    updated_at  TEXT
);

CREATE TABLE IF NOT EXISTS manager_snapshots (
    snapshot_date   TEXT NOT NULL,
    manager_id      TEXT NOT NULL,
    season_points   INTEGER,
    matchday_points INTEGER,
    team_value      INTEGER,
    season_rank     INTEGER,
    PRIMARY KEY (snapshot_date, manager_id)
);

CREATE TABLE IF NOT EXISTS squad_snapshots (
    snapshot_date   TEXT NOT NULL,
    manager_id      TEXT NOT NULL,
    player_id       TEXT NOT NULL,
    purchase_price  INTEGER,     -- not sent by the API: derived as market_value - mv_gain
    market_value    INTEGER,
    mv_gain         INTEGER,
    PRIMARY KEY (snapshot_date, manager_id, player_id)
);

-- Every transfer of every manager in the league. This is the data the overpay model learns from.
CREATE TABLE IF NOT EXISTS transfers (
    manager_id    TEXT NOT NULL,
    player_id     TEXT NOT NULL,
    transfer_type INTEGER,       -- raw `tty`: 2 = sold (checked against squads), 1 = bought (assumed)
    price         INTEGER,
    other_party   TEXT,          -- other manager's name, NULL for Kickbase
    happened_at   TEXT NOT NULL,
    PRIMARY KEY (manager_id, player_id, happened_at, transfer_type)
);

CREATE TABLE IF NOT EXISTS my_budget (
    snapshot_at TEXT PRIMARY KEY,
    budget      INTEGER
);

CREATE TABLE IF NOT EXISTS matches (
    match_id    TEXT PRIMARY KEY,
    matchday    INTEGER,
    kickoff     TEXT,
    team1_id    TEXT,
    team2_id    TEXT,
    team1_goals INTEGER,
    team2_goals INTEGER,
    status      INTEGER,          -- 2 = finished
    updated_at  TEXT
);

-- Points per player per matchday (from the performance history and the match centre).
-- The history also covers other competitions (2. Bundesliga, cups, tournaments) and future fixtures.
CREATE TABLE IF NOT EXISTS player_matchdays (
    player_id   TEXT NOT NULL,
    competition TEXT NOT NULL,       -- e.g. 'Bundesliga', '2. Bundesliga'
    season      TEXT NOT NULL,
    matchday    INTEGER NOT NULL,
    match_id    TEXT,
    points      INTEGER,         -- NULL when the player did not play or the match is in the future
    minutes     INTEGER,         -- minutes played; only the performance history (backfill) sends it
    match_minutes INTEGER,       -- length of the match incl. stoppage time (match centre `mt`)
    status      INTEGER,         -- raw `st`: 5 = full match, 3 = subbed on/off, 1 and 4 = did not play (observed)
    match_status INTEGER,        -- raw `mdst`: 2 = finished, 0 = not played yet (observed)
    match_date  TEXT,
    team1_id    TEXT,
    team2_id    TEXT,
    team1_goals INTEGER,
    team2_goals INTEGER,
    player_team_id TEXT,
    PRIMARY KEY (player_id, competition, season, matchday)
);

-- How a player earned their points: one row per scoring event (pass, shot, duel, goal ...).
CREATE TABLE IF NOT EXISTS player_events (
    player_id   TEXT NOT NULL,
    event_id    TEXT NOT NULL,
    match_id    TEXT,
    matchday    INTEGER,
    event_type  INTEGER,
    points      INTEGER,
    minute      INTEGER,
    PRIMARY KEY (player_id, event_id)
);

CREATE TABLE IF NOT EXISTS event_types (
    event_type  INTEGER PRIMARY KEY,
    name        TEXT
);

CREATE TABLE IF NOT EXISTS matchdays_collected (
    season      TEXT NOT NULL,
    matchday    INTEGER NOT NULL,
    collected_at TEXT NOT NULL,
    PRIMARY KEY (season, matchday)
);

CREATE TABLE IF NOT EXISTS player_backfill (
    player_id   TEXT PRIMARY KEY,
    done_at     TEXT NOT NULL
);

-- Price paid vs. market value on the day of the transfer: the raw material for the overpay model.
-- Market values change once a day (in the evening), so this is an approximation.
CREATE VIEW IF NOT EXISTS v_transfer_overpay AS
SELECT t.*,
       p.name AS player_name,
       h.market_value AS market_value_that_day,
       ROUND(CAST(t.price AS REAL) / h.market_value - 1, 4) AS overpay
FROM transfers t
JOIN market_value_history h
  ON h.player_id = t.player_id AND h.date = substr(t.happened_at, 1, 10)
LEFT JOIN players p ON p.player_id = t.player_id;
"""


def now_iso() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat()


def connect(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.executescript(SCHEMA)
    _migrate(conn)
    return conn


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}


def _migrate(conn: sqlite3.Connection) -> None:
    """Brings databases created by older versions up to the current schema."""
    for table, column in (("player_snapshots", "start_probability"), ("market_listings", "start_probability")):
        if column not in _columns(conn, table):
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} INTEGER")
    if "match_minutes" not in _columns(conn, "player_matchdays"):
        # v0.1 stored the match length from the match centre as `minutes`; move it where it belongs.
        conn.execute("ALTER TABLE player_matchdays ADD COLUMN match_minutes INTEGER")
        conn.execute("UPDATE player_matchdays SET match_minutes = minutes, minutes = NULL")
    if "competition" not in _columns(conn, "player_matchdays"):
        _rebuild_player_matchdays(conn)
    conn.execute(
        "UPDATE squad_snapshots SET purchase_price = market_value - mv_gain "
        "WHERE purchase_price IS NULL AND market_value IS NOT NULL AND mv_gain IS NOT NULL"
    )
    conn.commit()


def store_raw(conn: sqlite3.Connection, run_id: int | None, path: str, params: Any, body: Any) -> None:
    conn.execute(
        "INSERT INTO raw_responses (run_id, fetched_at, path, params, body) VALUES (?, ?, ?, ?, ?)",
        (
            run_id,
            now_iso(),
            path,
            json.dumps(params) if params else None,
            json.dumps(body, ensure_ascii=False, separators=(",", ":")),
        ),
    )


def start_run(conn: sqlite3.Connection, kind: str) -> int:
    cur = conn.execute(
        "INSERT INTO runs (kind, started_at, status) VALUES (?, ?, 'running')", (kind, now_iso())
    )
    conn.commit()
    return cur.lastrowid


def finish_run(conn: sqlite3.Connection, run_id: int, requests: int, error: str | None = None) -> None:
    conn.execute(
        "UPDATE runs SET finished_at = ?, requests = ?, status = ?, error = ? WHERE run_id = ?",
        (now_iso(), requests, "failed" if error else "ok", error, run_id),
    )
    conn.commit()


def _rebuild_player_matchdays(conn: sqlite3.Connection) -> None:
    """v0.2 had no competition column, so other competitions could overwrite Bundesliga rows.

    Keep the match centre rows (Bundesliga only) and parse the stored performance responses again.
    """
    from .collect import store_performance  # local import: collect imports this module

    conn.commit()
    conn.execute("ALTER TABLE player_matchdays RENAME TO player_matchdays_v02")
    conn.executescript(SCHEMA)
    conn.execute(
        """INSERT INTO player_matchdays
           (player_id, competition, season, matchday, points, match_minutes, status, match_date,
            team1_id, team2_id, team1_goals, team2_goals, player_team_id)
           SELECT player_id, 'Bundesliga', season, matchday, points, match_minutes, status, match_date,
                  team1_id, team2_id, team1_goals, team2_goals, player_team_id
           FROM player_matchdays_v02 WHERE match_minutes IS NOT NULL"""
    )
    rows = conn.execute(
        "SELECT path, body FROM raw_responses WHERE path LIKE '/v4/leagues/%/players/%/performance' ORDER BY id"
    ).fetchall()
    for row in rows:
        player_id = row["path"].split("/")[5]
        store_performance(conn, player_id, json.loads(row["body"]))
    conn.execute("DROP TABLE player_matchdays_v02")
    conn.commit()


def backup_database(conn: sqlite3.Connection, dest_dir: Path, keep: int = 14) -> Path:
    """Consistent copy of the live database (safe while other runs write), keeping the newest `keep`."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    dest = dest_dir / f"kickbase-{stamp}.db"
    target = sqlite3.connect(dest)
    try:
        conn.backup(target)
    finally:
        target.close()
    backups = sorted(dest_dir.glob("kickbase-*.db"))
    for old in backups[:-keep] if keep > 0 else []:
        old.unlink()
    return dest
