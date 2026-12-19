"""Runs the collector against canned responses shaped like the community API docs' examples."""

from pathlib import Path

from kickbase_bot.collect import Collector, normalize_season
from kickbase_bot.db import connect
from kickbase_bot.report import build_report

LEAGUE = "L1"


class FakeClient:
    request_count = 0

    def league_me(self, lid):
        return {"b": 5_000_000, "cpi": "1"}

    def budget(self, lid):
        return {"b": 4_800_000, "pbas": 4_800_000, "bs": 1}

    def market(self, lid):
        return {
            "it": [
                {"i": "100", "n": "Striker", "tid": "2", "pos": 4, "mv": 10_000_000, "prc": 10_000_000, "exs": 7200},
                {"i": "200", "n": "Keeper", "tid": "3", "pos": 1, "mv": 2_000_000, "prc": 2_500_000,
                 "exs": 3600, "u": {"i": "m2", "n": "Rival"}},
            ]
        }

    def ranking(self, lid, day=None):
        return {
            "sn": "25/26",
            "us": [
                {"i": "m1", "n": "Me", "sp": 900, "mdp": 80, "tv": 150_000_000, "spl": 1},
                {"i": "m2", "n": "Rival", "sp": 800, "mdp": 60, "tv": 140_000_000, "spl": 2},
            ],
        }

    def my_squad(self, lid):
        return {"it": [{"i": "300"}]}

    def manager_squad(self, lid, mid):
        pid = "300" if mid == "m1" else "200"
        # The real API sends no purchase price, only the gain since purchase (mvgl).
        return {"it": [{"pi": pid, "pn": f"P{pid}", "tid": "2", "pos": 3, "mv": 1_200_000, "mvgl": 200_000}]}

    def manager_transfers(self, lid, mid, start=0):
        if start > 0:
            return {"it": []}
        return {"it": [{"pi": "300", "pn": "P300", "tid": "2", "tty": 1, "trp": 1_100_000, "dt": "2026-12-01T08:00:00Z"}]}

    def competition_table(self, cid):
        return {"it": [{"tid": "2", "tn": "Bayern"}, {"tid": "3", "tn": "Dortmund"}]}

    def team_profile(self, lid, tid):
        if tid == "2":
            return {"it": [
                {"i": "100", "n": "Striker", "pos": 4, "mv": 10_000_000, "mvt": 1, "tfhmvt": 50_000, "ap": 150, "st": 0, "lst": 0, "prob": 1},
                {"i": "300", "n": "P300", "pos": 3, "mv": 1_200_000, "mvt": 0, "tfhmvt": -10_000, "ap": 60, "st": 0, "lst": 1},
            ]}
        return {"it": [{"i": "200", "n": "Keeper", "pos": 1, "mv": 2_000_000, "mvt": 2, "tfhmvt": 0, "ap": 90, "st": 1, "lst": 1}]}

    def matchdays(self, cid):
        return {"it": [
            {"day": 1, "it": [{"mi": "9001", "day": 1, "dt": "2026-08-22T18:30:00Z", "t1": "2", "t2": "3", "t1g": 2, "t2g": 1, "st": 2}]},
            {"day": 2, "it": [{"mi": "9002", "day": 2, "dt": "2026-08-29T13:30:00Z", "t1": "3", "t2": "2", "st": 0}]},
        ]}

    def event_types(self):
        return {"it": [{"i": 3366, "ti": "Goal"}, {"i": 3426, "ti": "Pass"}]}

    def player_center(self, cid, pid, day, lid):
        return {"tid": "2", "p": 120, "mt": 94, "st": 5, "mi": 9001, "t1": 2, "t2": 3, "t1g": 2, "t2g": 1,
                "events": [{"ei": f"e{pid}1", "eti": 3366, "p": 100, "mt": 12}, {"ei": f"e{pid}2", "eti": 3426, "p": 20, "mt": 40}]}

    def player_market_value(self, lid, pid, timeframe=365):
        # 20788 days after 1970-01-01 is 2026-12-01, the day of the transfer above.
        return {"it": [{"dt": 20788, "mv": 1_000_000}, {"dt": 20789, "mv": 1_050_000}]}

    def player_performance(self, lid, pid):
        return {"it": [
            {"ti": "2025/2026", "n": "Bundesliga", "ph": [{"day": 1, "p": 120, "mp": "90'", "st": 5, "pt": "2", "mdst": 2}]},
            # Same season and matchday number in another competition must not overwrite the row above.
            {"ti": "2025/2026", "n": "2. Bundesliga", "ph": [{"day": 1, "p": 50, "mp": "30'", "st": 3, "pt": "9", "mdst": 2}]},
        ]}


def test_daily_matchday_backfill_and_report(tmp_path: Path):
    conn = connect(tmp_path / "test.db")
    c = Collector(FakeClient(), conn, LEAGUE)

    summary = c.run_daily()
    assert summary["market_listings"] == 2
    assert summary["managers"] == 2
    assert summary["matchday_collected"] == 1  # matchday 1 is finished, 2 is not
    assert summary["matchday_players"] == 3  # every known player of the two teams that played

    assert conn.execute("SELECT manager_id FROM managers WHERE is_me = 1").fetchone()[0] == "m1"
    assert conn.execute("SELECT seller_id FROM market_listings WHERE player_id = '200'").fetchone()[0] == "m2"
    assert conn.execute("SELECT COUNT(*) FROM player_events").fetchone()[0] == 2 * summary["matchday_players"]
    assert c.next_uncollected_matchday() is None  # already done
    assert conn.execute("SELECT purchase_price FROM squad_snapshots WHERE player_id = '300'").fetchone()[0] == 1_000_000
    assert conn.execute("SELECT start_probability FROM player_snapshots WHERE player_id = '100'").fetchone()[0] == 1
    row = conn.execute(
        "SELECT minutes, match_minutes FROM player_matchdays WHERE player_id = '100' AND competition = 'Bundesliga'"
    ).fetchone()
    assert tuple(row) == (None, 94)  # the match centre gives the match length, not minutes played

    result = c.run_backfill()
    assert result["players"] == 3
    overpay = conn.execute("SELECT overpay FROM v_transfer_overpay WHERE player_id = '300'").fetchone()[0]
    assert abs(overpay - 0.10) < 1e-9

    # The performance history fills in the real minutes played.
    row = conn.execute(
        "SELECT minutes, match_minutes, points FROM player_matchdays"
        " WHERE player_id = '100' AND matchday = 1 AND competition = 'Bundesliga'"
    ).fetchone()
    assert tuple(row) == (90, 94, 120)
    row = conn.execute(
        "SELECT minutes, points FROM player_matchdays WHERE player_id = '100' AND competition = '2. Bundesliga'"
    ).fetchone()
    assert tuple(row) == (30, 50)

    # Second backfill skips players already done.
    assert c.run_backfill()["players"] == 0

    report = build_report(conn)
    assert "Budget: 4.80M" in report
    assert "Me (you)" in report
    assert "Rival" in report and "Kickbase" in report
    assert "+10.0%" in report


def test_normalize_season():
    assert normalize_season("25/26") == "2025/2026"
    assert normalize_season("2025/2026") == "2025/2026"
    assert normalize_season(None) is None
