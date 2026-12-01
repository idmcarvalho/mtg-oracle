import argparse
import logging
from datetime import UTC, date, datetime, timedelta

from mtg_oracle import db
from mtg_oracle.collectors import mtgjson, ptax, scryfall
from mtg_oracle.config import load_settings
from mtg_oracle.http import make_client

log = logging.getLogger("mtg_oracle")

COLLECT_TARGETS = ("daily", "sets", "cards", "ids", "prices", "fx")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="mtg-oracle")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("migrate", help="create or update the database schema")

    collect = sub.add_parser("collect", help="collect today's data")
    collect.add_argument("target", choices=COLLECT_TARGETS,
                         help="daily runs everything, in order: sets, cards, ids, prices, fx")

    backfill = sub.add_parser("backfill", help="load history")
    backfill.add_argument("target", choices=("prices", "fx"),
                          help="prices: MTGJSON's ~90 days (large download); fx: PTAX since --since")
    backfill.add_argument("--since", type=date.fromisoformat, default=date(2020, 1, 1),
                          help="first day for fx (YYYY-MM-DD, default 2020-01-01)")

    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    settings = load_settings()
    today = datetime.now(UTC).date()
    raw = settings.raw_data_dir

    with db.connect(settings.database_url) as conn, make_client(settings.user_agent) as client:
        if args.command == "migrate":
            applied = db.migrate(conn)
            log.info("migrations applied: %s", ", ".join(applied) or "none, schema is up to date")
            return

        if args.command == "backfill":
            if args.target == "prices":
                n = mtgjson.collect_prices(conn, client, raw, today, history=True)
                log.info("backfilled %d price rows", n)
            else:
                n = _collect_fx(conn, client, args.since, today)
                log.info("backfilled %d fx rows", n)
            return

        steps = COLLECT_TARGETS[1:] if args.target == "daily" else (args.target,)
        for step in steps:
            if step == "sets":
                log.info("sets: %d", scryfall.collect_sets(conn, client, raw, today))
            elif step == "cards":
                n_cards, n_prices = scryfall.collect_cards(conn, client, raw, today)
                log.info("cards: %d, scryfall prices: %d", n_cards, n_prices)
            elif step == "ids":
                log.info("mtgjson ids: %d", mtgjson.collect_identifiers(conn, client, raw, today))
            elif step == "prices":
                log.info("mtgjson prices: %d", mtgjson.collect_prices(conn, client, raw, today))
            elif step == "fx":
                # A 30-day window fills any days a missed run left behind.
                log.info("fx: %d", _collect_fx(conn, client, today - timedelta(days=30), today))


def _collect_fx(conn, client, start: date, end: date) -> int:
    """PTAX limits how much one request returns, so fetch a year at a time."""
    total = 0
    while start <= end:
        chunk_end = min(start + timedelta(days=365), end)
        total += ptax.collect_rates(conn, client, start, chunk_end)
        start = chunk_end + timedelta(days=1)
    return total


if __name__ == "__main__":
    main()
