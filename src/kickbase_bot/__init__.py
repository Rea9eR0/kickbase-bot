"""Kickbase bot, phase 1: a read-only data collector for one league."""

import argparse
import logging
import sys
from pathlib import Path

from .client import KickbaseClient, KickbaseError
from .collect import Collector
from .config import ConfigError, Settings, load_settings
from .db import backup_database, connect, finish_run, start_run, store_raw
from .report import build_report, money

log = logging.getLogger("kickbase_bot")


def _client(settings: Settings, conn=None, run_id: int | None = None) -> KickbaseClient:
    hook = None
    if conn is not None:
        hook = lambda path, params, body: store_raw(conn, run_id, path, params, body)  # noqa: E731
    return KickbaseClient(
        settings.email, settings.password, settings.token_path,
        request_delay=settings.request_delay, on_response=hook,
    )


def cmd_leagues(settings: Settings, _args) -> int:
    data = _client(settings).leagues()
    print("Your leagues (put the id of the one the bot should play in KICKBASE_LEAGUE_ID in .env):\n")
    for lg in data.get("it", []):
        print(f"  {lg.get('i'):>10}  {lg.get('n')}   (budget {money(lg.get('b'))}, {lg.get('lpc', '?')} managers)")
    return 0


def _run(settings: Settings, kind: str, job) -> int:
    league_id = settings.require_league()
    conn = connect(settings.db_path)
    run_id = start_run(conn, kind)
    client = _client(settings, conn, run_id)
    try:
        result = job(Collector(client, conn, league_id))
    except (KickbaseError, KeyboardInterrupt) as exc:
        conn.commit()
        finish_run(conn, run_id, client.request_count, error=str(exc) or type(exc).__name__)
        log.error("%s run failed after %d requests: %s", kind, client.request_count, exc)
        return 1
    finish_run(conn, run_id, client.request_count)
    log.info("%s run finished: %d requests, %s", kind, client.request_count, result)
    return 0


def cmd_collect(settings: Settings, args) -> int:
    return _run(settings, "daily", lambda c: c.run_daily(with_matchday=not args.skip_matchday))


def cmd_matchday(settings: Settings, args) -> int:
    def job(c: Collector):
        day = args.day if args.day is not None else c.next_uncollected_matchday()
        if day is None:
            return "nothing to do: the latest finished matchday is already collected"
        return {"matchday": day, "players": c.run_matchday(day)}

    return _run(settings, "matchday", job)


def cmd_backfill(settings: Settings, args) -> int:
    return _run(settings, "backfill", lambda c: c.run_backfill(args.timeframe, args.limit, args.force))


def cmd_backup(settings: Settings, args) -> int:
    dest = backup_database(connect(settings.db_path), args.dir or settings.data_dir / "backups", args.keep)
    log.info("Backup written to %s", dest)
    return 0


def cmd_report(settings: Settings, _args) -> int:
    print(build_report(connect(settings.db_path)))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="kickbase-bot", description=__doc__)
    parser.add_argument("--env-file", type=Path, help="Path to the .env file (default: project root)")
    parser.add_argument("-v", "--verbose", action="store_true")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("leagues", help="List your leagues and their ids").set_defaults(func=cmd_leagues)

    p = sub.add_parser("collect", help="Daily collection (run once a day after market values update)")
    p.add_argument("--skip-matchday", action="store_true", help="Don't collect a newly finished matchday")
    p.set_defaults(func=cmd_collect)

    p = sub.add_parser("matchday", help="Collect points and scoring events for a finished matchday")
    p.add_argument("--day", type=int, help="Matchday number (default: latest finished, if not collected yet)")
    p.set_defaults(func=cmd_matchday)

    p = sub.add_parser("backfill", help="One-time: market value and points history for all players")
    p.add_argument("--timeframe", type=int, default=365, choices=[92, 365], help="Days of market value history")
    p.add_argument("--limit", type=int, help="Only this many players (to try it out)")
    p.add_argument("--force", action="store_true", help="Also redo players that are already done")
    p.set_defaults(func=cmd_backfill)

    p = sub.add_parser("backup", help="Consistent copy of the database (safe while the bot runs)")
    p.add_argument("--dir", type=Path, help="Where to put it (default: data/backups)")
    p.add_argument("--keep", type=int, default=14, help="How many backups to keep (default: 14)")
    p.set_defaults(func=cmd_backup)

    sub.add_parser("report", help="Print an overview from the local database").set_defaults(func=cmd_report)

    args = parser.parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)  # its request log would print URLs at INFO
    try:
        settings = load_settings(args.env_file)
        return args.func(settings, args)
    except ConfigError as exc:
        print(f"Configuration problem: {exc}", file=sys.stderr)
        return 2
    except KickbaseError as exc:
        print(f"Kickbase API error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
