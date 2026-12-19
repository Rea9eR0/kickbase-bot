"""A plain-text overview of what the database knows. Reads only the local database."""

import sqlite3

POSITIONS = {1: "GK", 2: "DEF", 3: "MID", 4: "FWD"}


def money(value: int | None) -> str:
    if value is None:
        return "-"
    return f"{value / 1_000_000:,.2f}M"


def signed_money(value: int | None) -> str:
    if value is None:
        return "-"
    return ("+" if value >= 0 else "") + money(value)


def _table(headers: list[str], rows: list[list[str]]) -> str:
    widths = [max(len(h), *(len(r[i]) for r in rows)) if rows else len(h) for i, h in enumerate(headers)]
    line = lambda cells: "  ".join(c.ljust(w) for c, w in zip(cells, widths)).rstrip()  # noqa: E731
    return "\n".join([line(headers), line(["-" * w for w in widths]), *(line(r) for r in rows)])


def build_report(conn: sqlite3.Connection) -> str:
    out: list[str] = []

    budget = conn.execute("SELECT snapshot_at, budget FROM my_budget ORDER BY snapshot_at DESC LIMIT 1").fetchone()
    if budget is None:
        return "No data yet. Run `kickbase-bot collect` first."
    out.append(f"Budget: {money(budget['budget'])}   (as of {budget['snapshot_at']})")

    last_day = conn.execute("SELECT MAX(snapshot_date) FROM squad_snapshots").fetchone()[0]
    me = conn.execute("SELECT manager_id, name FROM managers WHERE is_me = 1").fetchone()
    if me and last_day:
        rows = conn.execute(
            """SELECT p.name, p.position, s.market_value, s.purchase_price, s.mv_gain,
                      s.market_value - (SELECT h.market_value FROM market_value_history h
                                        WHERE h.player_id = s.player_id AND h.date < s.snapshot_date
                                        ORDER BY h.date DESC LIMIT 1) AS mv_change_1d,
                      ps.avg_points
               FROM squad_snapshots s
               JOIN players p USING (player_id)
               LEFT JOIN player_snapshots ps ON ps.player_id = s.player_id AND ps.snapshot_date = s.snapshot_date
               WHERE s.manager_id = ? AND s.snapshot_date = ?
               ORDER BY p.position, s.market_value DESC""",
            (me["manager_id"], last_day),
        ).fetchall()
        out.append(f"\nYour squad ({len(rows)} players, {last_day})")
        out.append(_table(
            ["Player", "Pos", "Value", "Paid", "Gain", "Since last day", "Avg pts"],
            [[r["name"] or "?", POSITIONS.get(r["position"], "?"), money(r["market_value"]),
              money(r["purchase_price"]), signed_money(r["mv_gain"]), signed_money(r["mv_change_1d"]),
              str(r["avg_points"] if r["avg_points"] is not None else "-")] for r in rows],
        ))

    snap = conn.execute("SELECT MAX(snapshot_at) FROM market_listings").fetchone()[0]
    if snap:
        rows = conn.execute(
            """SELECT p.name, p.position, l.market_value, l.price, l.expires_in_s, m.name AS seller
               FROM market_listings l
               LEFT JOIN players p USING (player_id)
               LEFT JOIN managers m ON m.manager_id = l.seller_id
               WHERE l.snapshot_at = ?
               ORDER BY l.market_value DESC""",
            (snap,),
        ).fetchall()
        out.append(f"\nTransfer market ({len(rows)} players, {snap})")
        out.append(_table(
            ["Player", "Pos", "Value", "Price", "Ends in", "Seller"],
            [[r["name"] or "?", POSITIONS.get(r["position"], "?"), money(r["market_value"]), money(r["price"]),
              f"{r['expires_in_s'] / 3600:.1f}h" if r["expires_in_s"] is not None else "-",
              r["seller"] or "Kickbase"] for r in rows],
        ))

    rank_day = conn.execute("SELECT MAX(snapshot_date) FROM manager_snapshots").fetchone()[0]
    if rank_day:
        rows = conn.execute(
            """SELECT m.name, m.is_me, s.season_rank, s.season_points, s.matchday_points, s.team_value
               FROM manager_snapshots s JOIN managers m USING (manager_id)
               WHERE s.snapshot_date = ? ORDER BY s.season_rank""",
            (rank_day,),
        ).fetchall()
        out.append(f"\nLeague table ({rank_day})")
        out.append(_table(
            ["#", "Manager", "Points", "Last matchday", "Team value"],
            [[str(r["season_rank"]), (r["name"] or "?") + (" (you)" if r["is_me"] else ""),
              str(r["season_points"]), str(r["matchday_points"]), money(r["team_value"])] for r in rows],
        ))

    overpay = conn.execute(
        "SELECT COUNT(*), AVG(overpay) FROM v_transfer_overpay WHERE transfer_type = 1"
    ).fetchone()
    counts = {
        name: conn.execute(f"SELECT COUNT(*) FROM {name}").fetchone()[0]
        for name in ("players", "market_value_history", "transfers", "player_matchdays", "player_events", "runs")
    }
    out.append("\nData collected so far")
    out.append("  " + ", ".join(f"{k}: {v:,}" for k, v in counts.items()))
    if overpay[0]:
        out.append(f"  Average overpay on {overpay[0]} purchases (unverified: assumes type 1 = bought): {overpay[1] * 100:+.1f}% over market value")
    return "\n".join(out)
