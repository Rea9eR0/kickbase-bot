import json
import sqlite3

from kickbase_bot.db import backup_database, connect

V01_MATCHDAYS = """
CREATE TABLE player_matchdays (
    player_id TEXT NOT NULL, season TEXT NOT NULL, matchday INTEGER NOT NULL, points INTEGER,
    minutes INTEGER, status INTEGER, match_date TEXT, team1_id TEXT, team2_id TEXT,
    team1_goals INTEGER, team2_goals INTEGER, player_team_id TEXT,
    PRIMARY KEY (player_id, season, matchday));
CREATE TABLE raw_responses (id INTEGER PRIMARY KEY, run_id INTEGER, fetched_at TEXT NOT NULL,
    path TEXT NOT NULL, params TEXT, body TEXT NOT NULL);
"""


def test_old_database_is_migrated_and_history_reparsed(tmp_path):
    path = tmp_path / "old.db"
    old = sqlite3.connect(path)
    old.executescript(V01_MATCHDAYS)
    # A match centre row from v0.1, where `minutes` held the match length.
    old.execute("INSERT INTO player_matchdays VALUES ('7', '2026/2027', 13, 51, 94, 3, NULL, '3', '13', 4, 2, '13')")
    perf = {"it": [
        {"ti": "2026/2027", "n": "Bundesliga", "ph": [
            {"day": 13, "p": 51, "mp": "61'", "st": 3, "mdst": 2, "mi": "500"},
            {"day": 20, "mdst": 0, "mi": "600"},
        ]},
        {"ti": "2025/2026", "n": "2. Bundesliga", "ph": [{"day": 13, "p": 80, "mp": "90'", "st": 5, "mdst": 2}]},
    ]}
    old.execute(
        "INSERT INTO raw_responses (fetched_at, path, body) VALUES ('x', '/v4/leagues/L/players/7/performance', ?)",
        (json.dumps(perf),),
    )
    old.commit()
    old.close()

    conn = connect(path)
    rows = {
        (r["competition"], r["season"], r["matchday"]): tuple(r)[4:]
        for r in conn.execute(
            "SELECT competition, season, matchday, match_id, points, minutes, match_minutes, match_status"
            " FROM player_matchdays ORDER BY 1, 2, 3"
        )
    }
    assert rows == {
        ("Bundesliga", "2026/2027", 13): (51, 61, 94, 2),
        ("Bundesliga", "2026/2027", 20): (None, None, None, 0),
        ("2. Bundesliga", "2025/2026", 13): (80, 90, None, 2),
    }
    assert "player_matchdays_v02" not in {r[0] for r in conn.execute("SELECT name FROM sqlite_master")}


def test_backup_keeps_newest(tmp_path):
    conn = connect(tmp_path / "live.db")
    conn.execute("INSERT INTO teams VALUES ('2', 'Bayern', 'x')")
    conn.commit()
    dest = tmp_path / "backups"
    for i in range(3):
        (dest / f"kickbase-2026010{i}-000000.db").parent.mkdir(exist_ok=True)
        (dest / f"kickbase-2026010{i}-000000.db").write_bytes(b"")
    made = backup_database(conn, dest, keep=2)
    assert sorted(p.name for p in dest.iterdir()) == ["kickbase-20260102-000000.db", made.name]
    assert sqlite3.connect(made).execute("SELECT name FROM teams").fetchone()[0] == "Bayern"
