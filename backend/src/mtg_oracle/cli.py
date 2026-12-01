import argparse
import logging
import sys
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from uuid import uuid4

from mtg_oracle import db, retention, runs
from mtg_oracle.collectors import mtgjson, ptax, scryfall
from mtg_oracle.config import Settings, load_settings
from mtg_oracle.http import make_client

log = logging.getLogger("mtg_oracle")

DAILY_STEPS = ("sets", "cards", "ids", "prices", "fx", "prune", "predict")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="mtg-oracle")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("migrate", help="create or update the database schema")

    collect = sub.add_parser("collect", help="collect today's data")
    collect.add_argument("target", choices=("daily", *DAILY_STEPS),
                         help="daily runs every step, in order: " + ", ".join(DAILY_STEPS))

    backfill = sub.add_parser("backfill", help="load history")
    backfill.add_argument("target", choices=("prices", "fx"),
                          help="prices: MTGJSON's ~90 days (large download); fx: PTAX since --since")
    backfill.add_argument("--since", type=date.fromisoformat, default=date(2020, 1, 1),
                          help="first day for fx (YYYY-MM-DD, default 2020-01-01)")

    sub.add_parser("status", help="show the latest run of each collection step")

    predict = sub.add_parser("predict", help="train the spike model, backtest it and score today's cards")
    predict.add_argument("--top", type=int, default=25, help="how many candidates to print (default 25)")

    picks = sub.add_parser("picks", help="replay your purchases (my-picks.toml) against the model")
    picks.add_argument("--file", type=Path, help="picks file (default: my-picks.toml here or in the parent folder)")

    rel = sub.add_parser("releases", help="release calendar, new commanders and precons, cards that fit them, reprints")
    rel.add_argument("--all", action="store_true", help="list every recently released commander")

    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    settings = load_settings()

    with db.connect(settings.database_url) as conn:
        if args.command == "migrate":
            applied = db.migrate(conn)
            log.info("migrations applied: %s", ", ".join(applied) or "none, schema is up to date")
            return
        if args.command == "status":
            print_status(runs.latest_runs(conn))
            return
        if args.command == "predict":
            ok = runs.run_step(conn, uuid4(), "predict", lambda: run_predict(conn, args.top))
            sys.exit(0 if ok else 1)
        if args.command == "picks":
            run_picks(conn, args.file)
            return
        if args.command == "releases":
            from mtg_oracle.analysis import data, releases, report
            report.releases_report(conn, data.load_cards(conn), releases.load_announcements(),
                                   analysis_settings().min_price, today=datetime.now(UTC).date(),
                                   show_all=args.all)
            return

        today = datetime.now(UTC).date()
        with make_client(settings.user_agent) as client:
            steps = build_steps(conn, client, settings, today, args.since if args.command == "backfill" else None)
            if args.command == "backfill":
                names = [f"backfill-{args.target}"]
            else:
                names = list(DAILY_STEPS) if args.target == "daily" else [args.target]
            run_id = uuid4()
            failed = [name for name in names if not runs.run_step(conn, run_id, name, steps[name])]

    if failed:
        log.error("failed steps: %s (see `mtg-oracle status`)", ", ".join(failed))
        sys.exit(1)


def build_steps(conn, client, settings: Settings, today: date, since: date | None) -> dict[str, Callable[[], int]]:
    raw = settings.raw_data_dir
    return {
        "sets": lambda: scryfall.collect_sets(conn, client, raw, today),
        "cards": lambda: sum(scryfall.collect_cards(conn, client, raw, today)),
        "ids": lambda: mtgjson.collect_identifiers(conn, client, raw, today),
        "prices": lambda: mtgjson.collect_prices(conn, client, raw, today),
        # A 30-day window fills any days a missed run left behind.
        "fx": lambda: collect_fx(conn, client, today - timedelta(days=30), today),
        "prune": lambda: len(retention.prune_raw(raw, settings.raw_keep_days, today)),
        "predict": lambda: run_predict(conn, top_n=25),
        "backfill-prices": lambda: mtgjson.collect_prices(conn, client, raw, today, history=True),
        "backfill-fx": lambda: collect_fx(conn, client, since or today, today),
    }


def analysis_settings():
    from mtg_oracle.analysis.model import Settings
    return Settings()


def run_predict(conn, top_n: int) -> int:
    """Train with a backtest, score the latest day, save and print. Returns cards scored."""
    # Imported here so collection commands don't load pandas and scikit-learn.
    from mtg_oracle.analysis import data, model, releases, report

    settings = analysis_settings()
    cards = data.load_cards(conn)
    prices = data.load_prices(conn, settings.min_price)
    dataset = model.build_dataset(cards, prices, releases.load_announcements(), settings)
    metrics = model.backtest(dataset.rows, settings)
    labelled = dataset.rows[dataset.rows["spike"].notna()]
    pipeline = model.make_pipeline(settings).fit(labelled[list(model.FEATURES)], labelled["spike"])
    predictions = model.predict_latest(dataset, pipeline)
    metrics["weights"] = dict(model.learned_weights(pipeline))
    metrics["synergy_sources"] = len(dataset.sources)
    model.save(conn, settings, metrics, predictions)

    report.print_backtest(metrics, settings.top_k)
    report.print_weights(model.learned_weights(pipeline))
    report.print_predictions(predictions, top_n)
    return len(predictions)


def run_picks(conn, path: Path | None) -> None:
    from mtg_oracle.analysis import data, model, picks, releases

    path = path or picks.find_picks_file()
    if path is None or not path.exists():
        sys.exit("No picks file found. Copy picks.example.toml to my-picks.toml and list your purchases.")
    entries = picks.load_picks(path)
    settings = analysis_settings()
    cards = data.load_cards(conn)
    dataset = model.build_dataset(cards, data.load_prices(conn, settings.min_price),
                                  releases.load_announcements(), settings)
    print(f"Replaying {len(entries)} picks from {path}")
    for pick in entries:
        picks.print_pick(conn, pick, cards, dataset, settings)


def collect_fx(conn, client, start: date, end: date) -> int:
    """PTAX limits how much one request returns, so fetch a year at a time."""
    total = 0
    while start <= end:
        chunk_end = min(start + timedelta(days=365), end)
        total += ptax.collect_rates(conn, client, start, chunk_end)
        start = chunk_end + timedelta(days=1)
    return total


def print_status(rows: list[tuple]) -> None:
    if not rows:
        print("No runs recorded yet. Run `mtg-oracle collect daily`.")
        return
    print(f"{'step':<16} {'status':<8} {'rows':>9}  {'started (UTC)':<16}  {'last ok (UTC)':<16}")
    fmt = "%Y-%m-%d %H:%M"
    for step, status, row_count, started, _finished, error, last_ok in rows:
        rows_text = "" if row_count is None else str(row_count)
        last_ok_text = last_ok.astimezone(UTC).strftime(fmt) if last_ok else "never"
        print(f"{step:<16} {status:<8} {rows_text:>9}  {started.astimezone(UTC).strftime(fmt):<16}  {last_ok_text:<16}")
        if error:
            print(f"  error: {error}")


if __name__ == "__main__":
    main()
