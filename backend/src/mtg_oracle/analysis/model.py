"""Spike model: builds the dataset, backtests, trains and explains predictions.

Logistic regression on standardized features. It is simple on purpose: each prediction
splits into per-feature contributions (coefficient × standardized value), which become
the reasons shown to users.
"""

import logging
import math
from dataclasses import asdict, dataclass, field
from datetime import timedelta

import numpy as np
import pandas as pd
import psycopg
from psycopg.types.json import Jsonb
from sklearn.impute import SimpleImputer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import average_precision_score, roc_auc_score
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import StandardScaler

from mtg_oracle.analysis import releases
from mtg_oracle.analysis.features import (
    SpikeDefinition, price_features, smooth, spike_labels, store_disagreement, to_long, wide_prices,
)
from mtg_oracle.db import upsert

log = logging.getLogger(__name__)

MODEL_NAME = "logistic-regression-v1"

# Feature -> short description (also the order of model inputs).
FEATURES: dict[str, str] = {
    "log_price": "price level",
    "ret_1": "1-day change",
    "ret_7": "7-day change",
    "ret_30": "30-day change",
    "vol_30": "30-day volatility",
    "z_30": "distance from 30-day average",
    "buylist_ratio": "Card Kingdom buylist / retail",
    "buylist_ratio_chg_7": "7-day change in buylist / retail",
    "ck_tcg_ratio": "Card Kingdom / TCGplayer price",
    "ck_missing": "not listed at Card Kingdom",
    "log_edhrec_rank": "EDHREC rank",
    "reserved": "Reserved List",
    "legal_commander": "legal in Commander",
    "legal_modern": "legal in Modern",
    "legal_pauper": "legal in Pauper",
    "legal_legacy": "legal in Legacy",
    "legal_standard": "legal in Standard",
    "rarity_rank": "rarity",
    "log_days_since_release": "printing age",
    "n_printings": "number of printings",
    "reprint_upcoming": "reprint announced",
    "reprint_in_precon": "reprint announced in a precon",
    "reprint_recent": "reprinted in the last 30 days",
    "synergy_tribal": "new commanders/precons by creature type",
    "synergy_keyword": "new commanders/precons by keyword",
    "synergy_theme": "new commanders/precons by theme",
}
RARITY_RANK = {"common": 0, "uncommon": 1, "rare": 2, "mythic": 3, "special": 3, "bonus": 3}
# Yes/no features: wording when the value is 0 (a 0 can raise the odds too).
NEGATED = {
    "ck_missing": "listed at Card Kingdom",
    "reserved": "not on the Reserved List",
    "reprint_upcoming": "no reprint announced",
    "reprint_in_precon": "no precon reprint announced",
    "reprint_recent": "not reprinted in the last 30 days",
    **{f"legal_{fmt}": f"not legal in {fmt.capitalize()}"
       for fmt in ("commander", "modern", "pauper", "legacy", "standard")},
}


@dataclass(frozen=True)
class Settings:
    spike: SpikeDefinition = field(default_factory=SpikeDefinition)
    min_price: float = 2.0  # under this, prices move with a few listings and fees eat any gain
    max_jumps_30: int = 3  # more >20% daily jumps than this in 30 days: too erratic to trust
    max_store_disagreement: float = 4.0  # typical CK/TCG ratio beyond 4x (or 1/4): mismatched product
    test_days: int = 21  # last labelled days held out for the backtest
    top_k: int = 50  # precision is measured on the top k cards of each day
    regularization: float = 0.5  # LogisticRegression C


@dataclass
class Dataset:
    rows: pd.DataFrame  # one row per (day, card_id): features, price, future_return, spike
    cards: pd.DataFrame  # card metadata indexed by printing id
    sources: list[releases.SynergySource]
    synergy_details: dict[str, list[tuple[str, str, list[str]]]]  # card_id -> last-day matches


def build_dataset(cards: pd.DataFrame, prices: pd.DataFrame,
                  announcements: list[releases.AnnouncedRelease], settings: Settings) -> Dataset:
    days = pd.date_range(prices["day"].min(), prices["day"].max(), freq="D")
    # Not scored: tokens, Un-cards and similar products, and basic lands (collector pricing, not demand).
    scorable = set(cards.loc[~cards["set_type"].isin(releases.NO_COMMANDER_SET_TYPES)
                             & ~cards["type_line"].fillna("").str.contains("Basic"), "id"])
    card_ids = pd.Index(sorted(c for c in prices["card_id"].unique() if c in scorable), name="card_id")

    def series(name, ids):
        return wide_prices(prices[prices["series"] == name], days, ids)

    tcg, ck = series("tcg", card_ids), series("ck", card_ids)
    ratio = store_disagreement(tcg, ck)
    mismatched = (ratio > settings.max_store_disagreement) | (ratio < 1 / settings.max_store_disagreement)
    if mismatched.any():
        log.info("dropped %d printings whose stores disagree more than %.0fx (mismatched products)",
                 int(mismatched.sum()), settings.max_store_disagreement)
        card_ids = card_ids[~mismatched.to_numpy()]
        tcg, ck = tcg[card_ids], ck[card_ids]
    meta = cards.set_index("id").loc[card_ids]

    tcg = smooth(tcg)
    frames: dict = price_features(tcg, smooth(ck), smooth(series("ck_buylist", card_ids)))
    future_return, label = spike_labels(tcg, settings.spike)

    universe = pd.DataFrame({
        "id": card_ids,
        "oracle_id": meta["oracle_id"].to_numpy(),
        "released_at": meta["released_at"].to_numpy(),
        "colors": [releases.color_bits(c) for c in meta["color_identity"]],
        "commander_legal": (meta["commander"] == "legal").to_numpy(),
        "profile": [releases.card_profile(n, t, o, k) for n, t, o, k in
                    zip(meta["name"], meta["type_line"], meta["oracle_text"], meta["keywords"])],
    })
    sources = releases.synergy_sources(cards, announcements, days[0].date(), days[-1].date())
    synergy, details = releases.synergy_frames(days, universe, sources)
    reprints = releases.reprint_frames(days, universe, cards)

    frames.update({f"synergy_{k}": v for k, v in synergy.items()})
    frames.update({k: v for k, v in reprints.items() if k != "days_since_release"})
    frames["log_days_since_release"] = np.log1p(reprints["days_since_release"])
    frames.update({"price": tcg, "future_return": future_return, "spike": label})
    rows = to_long(frames, days, card_ids)

    static = pd.DataFrame({
        "log_edhrec_rank": np.log(meta["edhrec_rank"].astype("float64")),
        "reserved": meta["reserved"].astype("float32"),
        **{f"legal_{fmt}": meta[fmt].isin(["legal", "restricted"]).astype("float32")
           for fmt in ("commander", "modern", "pauper", "legacy", "standard")},
        "rarity_rank": meta["rarity"].map(RARITY_RANK).astype("float32"),
    }, index=card_ids)
    rows = rows.join(static, on="card_id")
    rows = rows[(rows["price"] >= settings.min_price) & (rows["jumps_30"] <= settings.max_jumps_30)]

    detail_by_id = {card_ids[pos]: d for pos, d in details.items()}
    log.info("dataset: %d rows, %d printings, %d days, %d synergy sources",
             len(rows), len(card_ids), len(days), len(sources))
    return Dataset(rows, meta, sources, detail_by_id)


def make_pipeline(settings: Settings) -> Pipeline:
    return Pipeline([
        # keep_empty_features: early in the history some features (ret_30) have no values yet.
        ("impute", SimpleImputer(strategy="median", keep_empty_features=True)),
        ("scale", StandardScaler()),
        ("model", LogisticRegression(C=settings.regularization, max_iter=2000)),
    ])


def precision_at_k(frame: pd.DataFrame, score: str, k: int) -> float:
    """Mean over days of the share of real spikes among each day's top k scores."""
    per_day = frame.groupby(level="day", group_keys=False).apply(
        lambda d: d.nlargest(k, score)["spike"].mean())
    return float(per_day.mean())


def backtest(rows: pd.DataFrame, settings: Settings) -> dict:
    """Train on early days, test on the last `test_days` labelled days.

    Training stops `horizon` days before the test starts, so no training label looks at
    prices from the test period.
    """
    labelled = rows[rows["spike"].notna()]
    label_days = labelled.index.get_level_values("day").unique().sort_values()
    if len(label_days) <= settings.test_days + settings.spike.horizon + 7:
        raise ValueError(f"not enough labelled days for a backtest ({len(label_days)})")
    test_start = label_days[-settings.test_days]
    train_end = test_start - timedelta(days=settings.spike.horizon)
    day = labelled.index.get_level_values("day")
    train, test = labelled[day < train_end], labelled[day >= test_start].copy()

    pipeline = make_pipeline(settings).fit(train[list(FEATURES)], train["spike"])
    test["score"] = pipeline.predict_proba(test[list(FEATURES)])[:, 1]
    test["momentum"] = test["ret_7"].fillna(0)
    return {
        "train_days": [str(day[day < train_end].min().date()), str(train_end.date() - timedelta(days=1))],
        "test_days": [str(test_start.date()), str(label_days[-1].date())],
        "train_rows": int(len(train)),
        "test_rows": int(len(test)),
        "test_spike_rate": float(test["spike"].mean()),
        "roc_auc": float(roc_auc_score(test["spike"], test["score"])),
        "average_precision": float(average_precision_score(test["spike"], test["score"])),
        f"precision_at_{settings.top_k}": precision_at_k(test, "score", settings.top_k),
        f"momentum_precision_at_{settings.top_k}": precision_at_k(test, "momentum", settings.top_k),
    }


def contributions(pipeline: Pipeline, X: pd.DataFrame) -> np.ndarray:
    scaled = pipeline["scale"].transform(pipeline["impute"].transform(X))
    return scaled * pipeline["model"].coef_[0]


def describe(feature: str, value: float, synergy: list | None) -> str:
    """Human-readable reason for one feature of one card."""
    pct = lambda v: f"{math.expm1(v):+.0%}"  # log change -> percent
    if feature in ("ret_1", "ret_7", "ret_30"):
        return f"{FEATURES[feature]} {pct(value)}"
    if feature.startswith("synergy_") and synergy:
        kind = feature.removeprefix("synergy_")
        fits = [f"{label} [{', '.join(shared)}]" for k, label, shared in synergy if k == kind]
        return f"fits {', '.join(fits[:3])}" + (f" +{len(fits) - 3} more" if len(fits) > 3 else "")
    if feature == "buylist_ratio":
        return f"Card Kingdom buylist at {value:.0%} of retail"
    if feature == "buylist_ratio_chg_7":
        return f"buylist/retail {value * 100:+.0f} points in 7 days"
    if feature == "ck_tcg_ratio":
        return f"Card Kingdom price {value:.2f}× TCGplayer"
    if feature == "z_30":
        return f"{value:+.1f} standard deviations from 30-day average"
    if feature == "vol_30":
        return f"30-day volatility {value:.1%} a day"
    if feature == "log_edhrec_rank":
        return f"EDHREC rank #{math.exp(value):,.0f}"
    if feature == "log_days_since_release":
        return f"printing released {math.expm1(value):.0f} days ago"
    if feature == "log_price":
        return f"price ${math.exp(value):,.2f}"
    if feature == "n_printings":
        return f"{value:.0f} printings"
    if feature in NEGATED and value < 0.5:
        return NEGATED[feature]
    return FEATURES[feature]


def top_reasons(contrib: np.ndarray, values: np.ndarray, n: int = 3) -> list[int]:
    """Indexes of the strongest positive contributions, skipping missing values: a value
    filled in with the typical one is not a reason."""
    order = [j for j in np.argsort(-contrib) if contrib[j] > 0 and not np.isnan(values[j])]
    return order[:n]


def predict_latest(dataset: Dataset, pipeline: Pipeline, n_reasons: int = 3) -> pd.DataFrame:
    """Score every card on the latest day, with its top reasons."""
    rows = dataset.rows
    last_day = rows.index.get_level_values("day").max()
    today = rows.xs(last_day, level="day")
    X = today[list(FEATURES)]
    contrib = contributions(pipeline, X)
    names = list(FEATURES)
    values = X.to_numpy()
    reasons = []
    for i, card_id in enumerate(today.index):
        reasons.append([
            {"feature": names[j], "contribution": round(float(contrib[i, j]), 3),
             "text": describe(names[j], float(values[i, j]), dataset.synergy_details.get(card_id))}
            for j in top_reasons(contrib[i], values[i], n_reasons)
        ])
    result = pd.DataFrame({
        "probability": pipeline.predict_proba(X)[:, 1],
        "price": today["price"].to_numpy(),
        "reasons": reasons,
    }, index=today.index)
    result["day"] = last_day.date()
    return result.join(dataset.cards[["name", "set_code", "oracle_id"]])


def learned_weights(pipeline: Pipeline) -> list[tuple[str, float]]:
    coefs = pipeline["model"].coef_[0]
    return sorted(zip(FEATURES, map(float, coefs)), key=lambda kv: -abs(kv[1]))


def save(conn: psycopg.Connection, settings: Settings, metrics: dict, predictions: pd.DataFrame) -> int:
    day = predictions["day"].iloc[0]
    run_id = conn.execute(
        "INSERT INTO model_runs (model, params, metrics, latest_day) VALUES (%s, %s, %s, %s) RETURNING id",
        (MODEL_NAME, Jsonb(asdict(settings)), Jsonb(metrics), day),
    ).fetchone()[0]
    conn.execute("DELETE FROM spike_predictions WHERE day = %s", (day,))
    rows = (
        (day, card_id, run_id, float(r.probability), round(float(r.price), 2), Jsonb(r.reasons))
        for card_id, r in predictions.iterrows()
    )
    upsert(conn, "spike_predictions",
           ("day", "card_id", "model_run_id", "probability", "price", "reasons"), ("day", "card_id"), rows)
    return run_id
