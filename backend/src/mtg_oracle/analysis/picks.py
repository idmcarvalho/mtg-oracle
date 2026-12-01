"""Your own picks: purchases replayed against the model, point in time.

For each pick, MTG Oracle shows the US price path since the buy, what you paid
compared with the US price that day, and what the model would have said on the
buy date if it had been trained only on what was known before it.
"""

import tomllib
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
import psycopg

from mtg_oracle.analysis import releases
from mtg_oracle.analysis.model import (
    FEATURES, Dataset, Settings, contributions, describe, make_pipeline, top_reasons,
)

MIN_TRAINING_DAYS = 10


@dataclass(frozen=True)
class Pick:
    card: str
    set_code: str
    collector_number: str
    finish: str
    bought_at: date
    quantity: int
    price_paid: float  # per copy
    currency: str
    language: str = "en"
    observed_price: float | None = None  # a current price you checked yourself
    observed_at: date | None = None
    observed_source: str = ""
    notes: str = ""


def load_picks(path: Path) -> list[Pick]:
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    return [Pick(**{**p, "collector_number": str(p["collector_number"])}) for p in data.get("pick", [])]


def find_picks_file(name: str = "my-picks.toml") -> Path | None:
    """Looks in the current folder, then its parent (the project folder when run from backend/)."""
    for folder in (Path.cwd(), Path.cwd().parent):
        if (folder / name).exists():
            return folder / name
    return None


def fx_rate(conn: psycopg.Connection, day: date) -> float | None:
    row = conn.execute(
        "SELECT sell FROM fx_rates WHERE base = 'USD' AND quote = 'BRL' AND day <= %s "
        "ORDER BY day DESC LIMIT 1", (day,)).fetchone()
    return float(row[0]) if row else None


def us_prices(conn: psycopg.Connection, card_id: str, finish: str) -> pd.Series:
    rows = conn.execute(
        "SELECT day, price::float FROM prices WHERE card_id = %s AND source = 'tcgplayer' "
        "AND price_type = 'retail' AND finish = %s ORDER BY day", (card_id, finish)).fetchall()
    return pd.Series({pd.Timestamp(d): p for d, p in rows}, dtype="float64")


@dataclass
class Replay:
    """What the model would have said on the buy date."""
    status: str  # "scored" or why not
    probability: float | None = None
    rank: int | None = None
    scored_cards: int | None = None
    reasons: list[str] | None = None
    actual_spike: float | None = None  # label on the buy date (1/0), if known
    future_return: float | None = None
    trained_on: tuple[date, date] | None = None


def replay(dataset: Dataset, settings: Settings, card_id: str, day: date, finish: str) -> Replay:
    if finish != "normal":
        return Replay("not scored: the model covers the normal finish only (foils are planned)")
    rows = dataset.rows
    days = rows.index.get_level_values("day")
    t = pd.Timestamp(day)
    if t < days.min() or t > days.max():
        return Replay(f"not scored: {day} is outside our price history "
                      f"({days.min().date()} to {days.max().date()})")
    if (t, card_id) not in rows.index:
        return Replay("not scored that day: under the minimum price, or filtered as erratic or mismatched")

    # Only labels fully known before the buy date: a label looks `horizon` days ahead.
    cutoff = t - timedelta(days=settings.spike.horizon)
    train = rows[(days <= cutoff) & rows["spike"].notna()]
    train_days = train.index.get_level_values("day").unique()
    if len(train_days) < MIN_TRAINING_DAYS or train["spike"].nunique() < 2:
        return Replay(f"not scored: only {len(train_days)} days of history were known before {day}")

    pipeline = make_pipeline(settings).fit(train[list(FEATURES)], train["spike"])
    that_day = rows.xs(t, level="day")
    probs = pd.Series(pipeline.predict_proba(that_day[list(FEATURES)])[:, 1], index=that_day.index)
    x = that_day.loc[[card_id], list(FEATURES)]
    contrib = contributions(pipeline, x)[0]
    synergy = _synergy_on(dataset, card_id, day)
    names = list(FEATURES)
    values = x.to_numpy()[0]
    reasons = [describe(names[j], float(values[j]), synergy) for j in top_reasons(contrib, values)]
    reasons += [describe(f"synergy_{kind}", 1, synergy) for kind in releases.SYNERGY_KINDS
                if synergy and any(k == kind for k, _, _ in synergy)
                and names.index(f"synergy_{kind}") not in top_reasons(contrib, values)]
    row = rows.loc[(t, card_id)]
    return Replay(
        "scored",
        probability=float(probs[card_id]),
        rank=int((probs > probs[card_id]).sum()) + 1,
        scored_cards=len(probs),
        reasons=reasons,
        actual_spike=None if pd.isna(row["spike"]) else float(row["spike"]),
        future_return=None if pd.isna(row["future_return"]) else float(row["future_return"]),
        trained_on=(train_days.min().date(), train_days.max().date()),
    )


def _synergy_on(dataset: Dataset, card_id: str, day: date):
    m = dataset.cards.loc[card_id]
    universe = pd.DataFrame([{
        "id": card_id, "oracle_id": m["oracle_id"], "released_at": m["released_at"],
        "colors": releases.color_bits(m["color_identity"]), "commander_legal": m["commander"] == "legal",
        "profile": releases.card_profile(m["name"], m["type_line"], m["oracle_text"], m["keywords"]),
    }])
    _, details = releases.synergy_frames(pd.DatetimeIndex([pd.Timestamp(day)]), universe, dataset.sources)
    return details.get(0)


def print_pick(conn: psycopg.Connection, pick: Pick, cards: pd.DataFrame,
               dataset: Dataset, settings: Settings) -> None:
    print(f"\n{pick.card} ({pick.set_code.upper()} #{pick.collector_number}, {pick.finish}, {pick.language}) "
          f"x{pick.quantity}, bought {pick.bought_at} for {pick.currency} {pick.price_paid:,.2f} each")
    match = cards[(cards["set_code"] == pick.set_code) & (cards["collector_number"] == pick.collector_number)
                  & (cards["name"] == pick.card)]
    if match.empty:
        print("  card not found: check name, set code and collector number")
        return
    card_id = match["id"].iloc[0]
    prices = us_prices(conn, card_id, pick.finish)
    if pick.observed_price is not None:
        gain = pick.observed_price / pick.price_paid - 1
        print(f"  Your result: {pick.currency} {pick.price_paid:,.2f} -> {pick.observed_price:,.2f} "
              f"({gain:+.0%}) per {pick.observed_source or 'your check'} on {pick.observed_at}")

    if not prices.empty:
        before = prices[prices.index <= pd.Timestamp(pick.bought_at)]
        latest = prices.iloc[-1]
        if not before.empty:
            buy_usd = before.iloc[-1]
            peak = prices[prices.index >= pd.Timestamp(pick.bought_at)]
            print(f"  TCGplayer: ${buy_usd:,.2f} on buy date, peak ${peak.max():,.2f} "
                  f"({peak.idxmax().date()}), ${latest:,.2f} on {prices.index[-1].date()}")
            rate = fx_rate(conn, pick.bought_at)
            if rate and pick.currency == "BRL":
                paid_usd = pick.price_paid / rate
                print(f"  You paid ${paid_usd:,.2f} at that day's dollar rate (R$ {rate:.4f}): "
                      f"{paid_usd / buy_usd - 1:+.0%} vs. TCGplayer that day")
        else:
            print(f"  TCGplayer: no price on the buy date (history starts {prices.index[0].date()}); "
                  f"${latest:,.2f} on {prices.index[-1].date()}")
        rate_now = fx_rate(conn, prices.index[-1].date())
        if rate_now and pick.currency == "BRL" and pick.observed_price is not None:
            us_in_brl = latest * rate_now
            print(f"  Brazilian premium today: R$ {pick.observed_price:,.2f} vs. TCGplayer x dollar rate "
                  f"R$ {us_in_brl:,.2f} ({pick.observed_price / us_in_brl - 1:+.0%})")

    r = replay(dataset, settings, card_id, pick.bought_at, pick.finish)
    if r.status != "scored":
        print(f"  Model replay: {r.status}")
        return
    pct = r.rank / r.scored_cards
    print(f"  Model replay on {pick.bought_at} (trained only on {r.trained_on[0]} to {r.trained_on[1]}):")
    print(f"    spike probability {r.probability:.0%}, rank {r.rank:,} of {r.scored_cards:,} printings "
          f"(top {pct:.1%})")
    for reason in r.reasons:
        print(f"      - {reason}")
    if r.actual_spike is not None:
        outcome = "spiked" if r.actual_spike else "did not spike"
        print(f"    What happened: {outcome} by the model's definition "
              f"({r.future_return:+.0%} on days 8 to 14 after)")
