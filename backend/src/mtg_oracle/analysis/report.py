"""Terminal reports for spike predictions and upcoming releases."""

from datetime import date, timedelta

import pandas as pd
import psycopg

from mtg_oracle.analysis import releases
from mtg_oracle.analysis.model import FEATURES

MAIN_SET_TYPES = ("expansion", "commander", "masters", "draft_innovation", "core")

LATEST_PRICES = """
SELECT card_id::text AS id, price::float AS price FROM prices
WHERE source = 'tcgplayer' AND price_type = 'retail' AND finish = 'normal' AND currency = 'USD'
  AND day = (SELECT max(day) FROM prices WHERE source = 'tcgplayer')
"""


def print_backtest(metrics: dict, top_k: int) -> None:
    rate = metrics["test_spike_rate"]
    p_model = metrics[f"precision_at_{top_k}"]
    p_momentum = metrics[f"momentum_precision_at_{top_k}"]
    print(f"Backtest: trained on {metrics['train_days'][0]} to {metrics['train_days'][1]}, "
          f"tested on {metrics['test_days'][0]} to {metrics['test_days'][1]}")
    print(f"  Spikes among all cards:         {rate:.1%}")
    print(f"  Spikes among model's top {top_k}:   {p_model:.1%}  ({p_model / rate:.1f}x random)")
    print(f"  Spikes among top {top_k} by 7-day momentum: {p_momentum:.1%}")
    print(f"  ROC AUC {metrics['roc_auc']:.3f}, average precision {metrics['average_precision']:.3f}")


def print_weights(weights: list[tuple[str, float]], n: int = 10) -> None:
    print("\nStrongest signals learned (+ raises spike odds, - lowers them):")
    for name, w in weights[:n]:
        print(f"  {w:+.2f}  {FEATURES[name]}")


def print_predictions(predictions: pd.DataFrame, top_n: int) -> None:
    best = predictions.sort_values("probability", ascending=False).drop_duplicates("oracle_id").head(top_n)
    day = predictions["day"].iloc[0]
    print(f"\nTop {top_n} spike candidates for {day} (one printing per card):")
    for rank, (_, r) in enumerate(best.iterrows(), 1):
        print(f"{rank:>3}. {r['name']} ({r['set_code']})  ${r['price']:,.2f}  {r['probability']:.0%}")
        for reason in r["reasons"]:
            print(f"       - {reason['text']}")


def releases_report(conn: psycopg.Connection, cards: pd.DataFrame,
                    announcements: list[releases.AnnouncedRelease], min_price: float,
                    per_source: int = 8, today: date | None = None, show_all: bool = False) -> None:
    today = today or date.today()
    _print_calendar(conn, announcements, today)

    sources = releases.synergy_sources(cards, announcements, today, today)
    prices = pd.DataFrame(conn.execute(LATEST_PRICES).fetchall(), columns=["id", "price"])
    universe = cards.merge(prices, on="id")
    universe = universe[universe["price"] >= min_price].reset_index(drop=True)
    universe["colors"] = [releases.color_bits(c) for c in universe["color_identity"]]
    universe["commander_legal"] = universe["commander"] == "legal"
    universe["profile"] = [releases.card_profile(n, t, o, k) for n, t, o, k in zip(
        universe["name"], universe["type_line"], universe["oracle_text"], universe["keywords"])]
    _, details = releases.synergy_frames(pd.DatetimeIndex([pd.Timestamp(today)]), universe, sources)

    # source label -> rows of (card position, fit strength, explanation)
    fits: dict[str, list[tuple[int, int, str]]] = {}
    for pos, matches in details.items():
        for kind, label, shared in matches:
            fits.setdefault(label, []).append((pos, FIT_STRENGTH[kind], f"{kind}: {', '.join(shared)}"))

    upcoming = [s for s in sources if s.active_until - timedelta(days=releases.EFFECT_DAYS_AFTER_RELEASE) > today]
    recent = sorted((s for s in sources if s not in upcoming), key=lambda s: -len(fits.get(s.label, [])))
    print(f"\nNot yet released: {len(upcoming)} new commanders and themed precons")
    for src in sorted(upcoming, key=lambda s: s.active_until):
        _print_source(src, fits.get(src.label, []), universe, per_source)
    shown = recent if show_all else recent[:10]
    print(f"\nReleased in the last {releases.EFFECT_DAYS_AFTER_RELEASE} days: {len(recent)} new commanders"
          + ("" if show_all else f" (showing the {len(shown)} with the most fitting cards; --all for every one)"))
    for src in shown:
        _print_source(src, fits.get(src.label, []), universe, per_source)

    _print_reprints(cards, prices, today)


FIT_STRENGTH = {"tribal": 3, "keyword": 2, "theme": 1}


def _print_source(src: releases.SynergySource, fits: list[tuple[int, int, str]],
                  universe: pd.DataFrame, per_source: int) -> None:
    p = src.profile
    cares = [*(f"type {t}" for t in sorted(p.tribes)), *(f"keyword {k}" for k in sorted(p.keywords)),
             *(f"theme {t}" for t in sorted(p.themes))]
    print(f"\n  {src.label} — cares about: {', '.join(cares) or 'nothing detected'}")
    if not fits:
        return
    matched = pd.DataFrame(fits, columns=["pos", "strength", "why"])
    matched = matched.groupby("pos").agg(strength=("strength", "sum"), why=("why", "; ".join)).reset_index()
    matched = matched.join(universe[["name", "set_code", "price", "edhrec_rank", "oracle_id"]], on="pos")
    n_cards = matched["oracle_id"].nunique()
    matched = (matched.sort_values(["strength", "edhrec_rank"], ascending=[False, True], na_position="last")
               .drop_duplicates("oracle_id").head(per_source))
    print(f"    {n_cards} cards fit. Strongest fits, then most played on EDHREC:")
    for r in matched.itertuples():
        rank = f"#{int(r.edhrec_rank):,}" if pd.notna(r.edhrec_rank) else "unranked"
        print(f"      {r.name} ({r.set_code}) ${r.price:,.2f}, EDHREC {rank} — {r.why}")


def _print_calendar(conn, announcements, today: date) -> None:
    sets = conn.execute(
        "SELECT code, name, set_type, released_at FROM sets WHERE released_at > %s AND set_type = ANY(%s) "
        "ORDER BY released_at", (today, list(MAIN_SET_TYPES))).fetchall()
    covered = {code for a in announcements for code in a.set_codes}
    entries = [(a.released_at, a) for a in announcements if a.released_at > today]
    entries += [(r[3], r) for r in sets if r[0] not in covered]
    print("Release calendar:")
    for released_at, item in sorted(entries, key=lambda e: e[0]):
        days = (released_at - today).days
        if isinstance(item, releases.AnnouncedRelease):
            tag = " (speculated)" if item.confidence != "confirmed" else ""
            print(f"  {released_at} (in {days} days)  {item.name}{tag}, {item.precon_count} precons")
            for p in item.precons:
                extra = ", ".join(filter(None, [p.colors, " / ".join(p.commanders),
                                                ", ".join(p.tribes + p.themes + p.keywords)]))
                print(f"      - {p.name}" + (f" ({extra})" if extra else ""))
        else:
            print(f"  {released_at} (in {days} days)  {item[1]} [{item[0]}, {item[2]}]")


def _print_reprints(cards: pd.DataFrame, prices: pd.DataFrame, today: date, n: int = 15) -> None:
    """Upcoming reprints in main products, valued at the cheapest existing printing:
    the price a reprint pushes down."""
    not_basic = ~cards["type_line"].fillna("").str.contains("Basic")
    upcoming = cards[(cards["released_at"] > today) & cards["set_type"].isin(releases.REPRINT_SET_TYPES) & not_basic]
    older = cards[(cards["released_at"] <= today) & not_basic].merge(prices, on="id")
    floor = older.groupby("oracle_id")["price"].min()
    reprints = upcoming[upcoming["oracle_id"].isin(floor.index)].drop_duplicates("oracle_id").copy()
    reprints["price"] = reprints["oracle_id"].map(floor)
    reprints = reprints.sort_values("price", ascending=False).head(n)
    print("\nAnnounced reprints in main products (reprint risk), by cheapest current printing:")
    if reprints.empty:
        print("  none spoiled yet")
    for r in reprints.itertuples():
        precon = " — in a precon" if r.set_type == "commander" else ""
        print(f"  {r.name}: reprinted in {r.set_code} ({r.released_at}), from ${r.price:,.2f} today{precon}")
