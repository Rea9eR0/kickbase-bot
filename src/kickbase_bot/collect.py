"""Collects league, market and player data into the database.

Three jobs:
- daily:    budget, market, ranking, every manager's squad and transfers, every player's market
            value, the fixture list. About 30-50 requests. Also runs `matchday` once a new
            matchday has finished.
- matchday: for one finished matchday, every player's points and the scoring events behind them.
            About one request per Bundesliga player (~500), so it runs once per matchday.
- backfill: one-time history: a year of market values and past points for every player, and the
            full transfer history of every manager.
"""

import json
import logging
import sqlite3
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from .client import KickbaseClient, KickbaseError
from .db import now_iso

log = logging.getLogger(__name__)

BERLIN = ZoneInfo("Europe/Berlin")
# Names as the performance history spells them, so match centre rows line up with history rows.
COMPETITION_NAMES = {"1": "Bundesliga", "2": "2. Bundesliga", "3": "La Liga"}
FINISHED = 2


def today_berlin() -> str:
    return datetime.now(BERLIN).date().isoformat()


def normalize_season(raw: str | None) -> str | None:
    """'25/26' -> '2025/2026'; '2025/2026' stays as it is."""
    if not raw:
        return None
    parts = raw.split("/")
    if len(parts) == 2 and all(len(p) == 2 and p.isdigit() for p in parts):
        return f"20{parts[0]}/20{parts[1]}"
    return raw


def _int(value: Any) -> int | None:
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return int(value)
    digits = "".join(ch for ch in str(value) if ch.isdigit() or ch == "-")
    return int(digits) if digits not in ("", "-") else None


def _str(value: Any) -> str | None:
    return None if value is None else str(value)


def _purchase_price(p: dict[str, Any]) -> int | None:
    """Squad responses carry no purchase price, but `mvgl` is the gain since purchase."""
    if p.get("prc") is not None:
        return _int(p["prc"])
    mv, gain = _int(p.get("mv")), _int(p.get("mvgl"))
    return mv - gain if mv is not None and gain is not None else None


class Collector:
    def __init__(self, client: KickbaseClient, conn: sqlite3.Connection, league_id: str):
        self.client = client
        self.conn = conn
        self.league_id = league_id
        self.competition_id: str | None = None
        self.season: str | None = None

    # ---- daily ------------------------------------------------------------

    def run_daily(self, with_matchday: bool = True) -> dict[str, Any]:
        lid = self.league_id
        today = today_berlin()
        summary: dict[str, Any] = {}

        me = self.client.league_me(lid)
        self.competition_id = _str(me.get("cpi")) or "1"
        budget = self.client.budget(lid)
        self.conn.execute(
            "INSERT OR REPLACE INTO my_budget (snapshot_at, budget) VALUES (?, ?)",
            (now_iso(), _int(budget.get("b", me.get("b")))),
        )

        summary["market_listings"] = self._collect_market()
        summary["managers"] = self._collect_ranking(today)
        summary["squad_players"], summary["new_transfers"] = self._collect_squads_and_transfers(today)
        summary["players"] = self._collect_teams(today)
        summary["matches"] = self._collect_matchdays()
        if self.conn.execute("SELECT COUNT(*) FROM event_types").fetchone()[0] == 0:
            self._collect_event_types()
        self.conn.commit()

        if with_matchday:
            day = self.next_uncollected_matchday()
            if day is not None:
                log.info("Matchday %s has finished and is not collected yet", day)
                summary["matchday_collected"] = day
                summary["matchday_players"] = self.run_matchday(day)
        return summary

    def _collect_market(self) -> int:
        data = self.client.market(self.league_id)
        snapshot_at = now_iso()
        rows = 0
        for it in data.get("it", []):
            pid = _str(it.get("i") or it.get("pi"))
            if not pid:
                continue
            self._upsert_player(pid, it.get("n"), it.get("tid"), it.get("pos"))
            seller = it.get("u")
            seller_id = _str(seller.get("i")) if isinstance(seller, dict) else _str(seller)
            self.conn.execute(
                """INSERT OR REPLACE INTO market_listings
                   (snapshot_at, player_id, seller_id, price, market_value, expires_in_s, offer_count,
                    start_probability, raw)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    snapshot_at,
                    pid,
                    seller_id,
                    _int(it.get("prc")),
                    _int(it.get("mv")),
                    _int(it.get("exs")),
                    _int(it.get("ofc")),
                    _int(it.get("prob")),
                    json.dumps(it, ensure_ascii=False),
                ),
            )
            rows += 1
        return rows

    def _collect_ranking(self, today: str) -> int:
        data = self.client.ranking(self.league_id)
        self.season = normalize_season(data.get("sn")) or self.season
        for u in data.get("us", []):
            mid = _str(u.get("i"))
            self.conn.execute(
                """INSERT INTO managers (manager_id, name, updated_at) VALUES (?, ?, ?)
                   ON CONFLICT(manager_id) DO UPDATE SET name = excluded.name, updated_at = excluded.updated_at""",
                (mid, u.get("n"), now_iso()),
            )
            self.conn.execute(
                """INSERT OR REPLACE INTO manager_snapshots
                   (snapshot_date, manager_id, season_points, matchday_points, team_value, season_rank)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (today, mid, _int(u.get("sp")), _int(u.get("mdp")), _int(u.get("tv")), _int(u.get("spl"))),
            )
        return len(data.get("us", []))

    def _manager_ids(self) -> list[str]:
        return [r[0] for r in self.conn.execute("SELECT manager_id FROM managers")]

    def _collect_squads_and_transfers(self, today: str, all_pages: bool = False) -> tuple[int, int]:
        my_ids = {_str(p.get("i") or p.get("pi")) for p in self.client.my_squad(self.league_id).get("it", [])}
        squad_rows = new_transfers = 0
        for mid in self._manager_ids():
            squad = self.client.manager_squad(self.league_id, mid)
            ids = set()
            for p in squad.get("it", []):
                pid = _str(p.get("pi") or p.get("i"))
                ids.add(pid)
                self._upsert_player(pid, p.get("pn") or p.get("n"), p.get("tid"), p.get("pos"))
                self.conn.execute(
                    """INSERT OR REPLACE INTO squad_snapshots
                       (snapshot_date, manager_id, player_id, purchase_price, market_value, mv_gain)
                       VALUES (?, ?, ?, ?, ?, ?)""",
                    (today, mid, pid, _purchase_price(p), _int(p.get("mv")), _int(p.get("mvgl"))),
                )
                squad_rows += 1
            if ids and ids == my_ids:
                self.conn.execute("UPDATE managers SET is_me = (manager_id = ?)", (mid,))
            new_transfers += self._collect_transfers(mid, all_pages)
        return squad_rows, new_transfers

    def _collect_transfers(self, manager_id: str, all_pages: bool) -> int:
        start, new = 0, 0
        while True:
            items = self.client.manager_transfers(self.league_id, manager_id, start).get("it", [])
            page_new = 0
            for t in items:
                pid = _str(t.get("pi"))
                self._upsert_player(pid, t.get("pn"), t.get("tid"), None)
                cur = self.conn.execute(
                    """INSERT OR IGNORE INTO transfers
                       (manager_id, player_id, transfer_type, price, other_party, happened_at)
                       VALUES (?, ?, ?, ?, ?, ?)""",
                    (manager_id, pid, _int(t.get("tty")), _int(t.get("trp")), t.get("othnm"), t.get("dt")),
                )
                page_new += cur.rowcount
            new += page_new
            # Daily runs stop at the first page; backfill pages until the history ends.
            if not all_pages or not items or (page_new == 0 and start > 0):
                return new
            start += len(items)

    def _collect_teams(self, today: str) -> int:
        table = self.client.competition_table(self.competition_id or "1")
        players = 0
        for team in table.get("it", []):
            tid = _str(team.get("tid"))
            self.conn.execute(
                "INSERT OR REPLACE INTO teams (team_id, name, updated_at) VALUES (?, ?, ?)",
                (tid, team.get("tn"), now_iso()),
            )
            try:
                profile = self.client.team_profile(self.league_id, tid)
            except KickbaseError as exc:
                log.warning("Could not load team %s: %s", tid, exc)
                continue
            for p in profile.get("it", []):
                pid = _str(p.get("i"))
                self._upsert_player(pid, p.get("n"), tid, p.get("pos"))
                self.conn.execute(
                    """INSERT OR REPLACE INTO player_snapshots
                       (snapshot_date, player_id, team_id, market_value, mv_trend, mv_change_1d,
                        avg_points, status, owner_status, start_probability)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        today, pid, tid, _int(p.get("mv")), _int(p.get("mvt")), _int(p.get("tfhmvt")),
                        _int(p.get("ap")), _int(p.get("st")), _int(p.get("lst")), _int(p.get("prob")),
                    ),
                )
                if p.get("mv") is not None:
                    self.conn.execute(
                        "INSERT OR REPLACE INTO market_value_history (player_id, date, market_value) VALUES (?, ?, ?)",
                        (pid, today, _int(p.get("mv"))),
                    )
                players += 1
        return players

    def _collect_matchdays(self) -> int:
        data = self.client.matchdays(self.competition_id or "1")
        count = 0
        for md in data.get("it", []):
            for m in md.get("it", []):
                self.conn.execute(
                    """INSERT OR REPLACE INTO matches
                       (match_id, matchday, kickoff, team1_id, team2_id, team1_goals, team2_goals, status, updated_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        _str(m.get("mi")), _int(m.get("day", md.get("day"))), m.get("dt"),
                        _str(m.get("t1")), _str(m.get("t2")), _int(m.get("t1g")), _int(m.get("t2g")),
                        _int(m.get("st")), now_iso(),
                    ),
                )
                count += 1
        return count

    def _collect_event_types(self) -> None:
        for e in self.client.event_types().get("it", []):
            self.conn.execute(
                "INSERT OR REPLACE INTO event_types (event_type, name) VALUES (?, ?)",
                (_int(e.get("i")), e.get("ti")),
            )

    def _upsert_player(self, pid: str | None, name: Any, team_id: Any, position: Any) -> None:
        if not pid:
            return
        self.conn.execute(
            """INSERT INTO players (player_id, name, team_id, position, updated_at) VALUES (?, ?, ?, ?, ?)
               ON CONFLICT(player_id) DO UPDATE SET
                 name = COALESCE(excluded.name, name),
                 team_id = COALESCE(excluded.team_id, team_id),
                 position = COALESCE(excluded.position, position),
                 updated_at = excluded.updated_at""",
            (pid, name, _str(team_id), _int(position), now_iso()),
        )

    # ---- matchday ---------------------------------------------------------

    def _ensure_context(self) -> None:
        if self.competition_id is None:
            self.competition_id = _str(self.client.league_me(self.league_id).get("cpi")) or "1"
        if self.season is None:
            self.season = normalize_season(self.client.ranking(self.league_id).get("sn"))
        if self.season is None:
            raise KickbaseError("Could not tell which season it is from the league ranking")

    def next_uncollected_matchday(self) -> int | None:
        """The latest matchday whose matches have all finished, if not collected yet."""
        self._ensure_context()
        row = self.conn.execute(
            """SELECT MAX(matchday) FROM (
                 SELECT matchday FROM matches GROUP BY matchday
                 HAVING SUM(status != ?) = 0)""",
            (FINISHED,),
        ).fetchone()
        day = row[0]
        if day is None:
            return None
        done = self.conn.execute(
            "SELECT 1 FROM matchdays_collected WHERE season = ? AND matchday = ?", (self.season, day)
        ).fetchone()
        return None if done else day

    def run_matchday(self, day: int) -> int:
        self._ensure_context()
        matches = self.conn.execute(
            "SELECT match_id, team1_id, team2_id FROM matches WHERE matchday = ?", (day,)
        ).fetchall()
        team_ids = {t for m in matches for t in (m["team1_id"], m["team2_id"])}
        if not team_ids:
            raise KickbaseError(f"No fixtures known for matchday {day}; run `collect` first")
        players = [
            r[0]
            for r in self.conn.execute(
                f"SELECT player_id FROM players WHERE team_id IN ({','.join('?' * len(team_ids))})",
                sorted(team_ids),
            )
        ]
        log.info("Collecting matchday %s for %d players", day, len(players))
        done = 0
        for i, pid in enumerate(players, 1):
            try:
                pc = self.client.player_center(self.competition_id, pid, day, self.league_id)
            except KickbaseError as exc:
                log.warning("Player %s on matchday %s: %s", pid, day, exc)
                continue
            self._store_player_center(pid, day, pc)
            done += 1
            if i % 50 == 0:
                self.conn.commit()
                log.info("  %d/%d players", i, len(players))
        self.conn.execute(
            "INSERT OR REPLACE INTO matchdays_collected (season, matchday, collected_at) VALUES (?, ?, ?)",
            (self.season, day, now_iso()),
        )
        self.conn.commit()
        return done

    def _store_player_center(self, pid: str, day: int, pc: dict[str, Any]) -> None:
        self.conn.execute(
            """INSERT INTO player_matchdays
               (player_id, competition, season, matchday, match_id, points, match_minutes, status,
                match_status, match_date, team1_id, team2_id, team1_goals, team2_goals, player_team_id)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(player_id, competition, season, matchday) DO UPDATE SET
                 match_id = excluded.match_id, match_status = excluded.match_status,
                 points = excluded.points, match_minutes = excluded.match_minutes, status = excluded.status,
                 match_date = excluded.match_date, team1_id = excluded.team1_id, team2_id = excluded.team2_id,
                 team1_goals = excluded.team1_goals, team2_goals = excluded.team2_goals,
                 player_team_id = excluded.player_team_id""",
            (
                pid, COMPETITION_NAMES.get(self.competition_id or "1", f"competition {self.competition_id}"),
                self.season, day, _str(pc.get("mi")), _int(pc.get("p")), _int(pc.get("mt")), _int(pc.get("st")),
                _int(pc.get("mst")), pc.get("md"), _str(pc.get("t1")), _str(pc.get("t2")), _int(pc.get("t1g")),
                _int(pc.get("t2g")), _str(pc.get("tid")),
            ),
        )
        for e in pc.get("events", []):
            self.conn.execute(
                """INSERT OR REPLACE INTO player_events
                   (player_id, event_id, match_id, matchday, event_type, points, minute)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (pid, _str(e.get("ei")), _str(pc.get("mi")), day, _int(e.get("eti")), _int(e.get("p")), _int(e.get("mt"))),
            )

    # ---- backfill ---------------------------------------------------------

    def run_backfill(self, timeframe: int = 365, limit: int | None = None, force: bool = False) -> dict[str, int]:
        """One-time history. Safe to interrupt and re-run: finished players are skipped."""
        self._ensure_context()
        if not self._manager_ids():
            self._collect_ranking(today_berlin())
        _, transfers = self._collect_squads_and_transfers(today_berlin(), all_pages=True)
        self.conn.commit()

        query = "SELECT player_id FROM players"
        if not force:
            query += " WHERE player_id NOT IN (SELECT player_id FROM player_backfill)"
        pids = [r[0] for r in self.conn.execute(query + " ORDER BY player_id")]
        if limit:
            pids = pids[:limit]
        log.info("Backfilling %d players (2 requests each)", len(pids))
        mv_rows = perf_rows = 0
        for i, pid in enumerate(pids, 1):
            try:
                mv = self.client.player_market_value(self.league_id, pid, timeframe)
                for point in mv.get("it", []):
                    d = _int(point.get("dt"))
                    if d is None or point.get("mv") is None:
                        continue
                    self.conn.execute(
                        "INSERT OR REPLACE INTO market_value_history (player_id, date, market_value) VALUES (?, ?, ?)",
                        (pid, (date(1970, 1, 1) + timedelta(days=d)).isoformat(), _int(point.get("mv"))),
                    )
                    mv_rows += 1
                perf = self.client.player_performance(self.league_id, pid)
                perf_rows += self._store_performance(pid, perf)
                self.conn.execute(
                    "INSERT OR REPLACE INTO player_backfill (player_id, done_at) VALUES (?, ?)", (pid, now_iso())
                )
            except KickbaseError as exc:
                log.warning("Backfill of player %s: %s", pid, exc)
            self.conn.commit()
            if i % 25 == 0:
                log.info("  %d/%d players", i, len(pids))
        return {"players": len(pids), "market_values": mv_rows, "matchdays": perf_rows, "transfers": transfers}

    def _store_performance(self, pid: str, perf: dict[str, Any]) -> int:
        return store_performance(self.conn, pid, perf)


def store_performance(conn: sqlite3.Connection, pid: str, perf: dict[str, Any]) -> int:
    """Stores a player's performance history: every competition and season, including future fixtures."""
    rows = 0
    for season in perf.get("it", []):
        name = normalize_season(season.get("ti"))
        competition = season.get("n") or "unknown"
        for m in season.get("ph", []):
            if m.get("day") is None or name is None:
                continue
            conn.execute(
                """INSERT INTO player_matchdays
                   (player_id, competition, season, matchday, match_id, points, minutes, status, match_status,
                    match_date, team1_id, team2_id, team1_goals, team2_goals, player_team_id)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(player_id, competition, season, matchday) DO UPDATE SET
                     match_id = excluded.match_id,
                     minutes = excluded.minutes,
                     match_status = excluded.match_status,
                     points = COALESCE(player_matchdays.points, excluded.points),
                     status = COALESCE(player_matchdays.status, excluded.status)""",
                (
                    pid, competition, name, _int(m.get("day")), _str(m.get("mi")), _int(m.get("p")),
                    _int(m.get("mp")), _int(m.get("st")), _int(m.get("mdst")), m.get("md"),
                    _str(m.get("t1")), _str(m.get("t2")), _int(m.get("t1g")), _int(m.get("t2g")),
                    _str(m.get("pt")),
                ),
            )
            rows += 1
    return rows
