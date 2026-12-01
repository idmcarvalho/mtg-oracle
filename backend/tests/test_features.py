import numpy as np
import pandas as pd

from mtg_oracle.analysis import features as f
from mtg_oracle.analysis.model import describe, precision_at_k


def frame(values, cards=("a",)):
    days = pd.date_range("2026-11-01", periods=len(values))
    return pd.DataFrame(np.array(values, dtype="float32").reshape(len(values), -1), index=days, columns=list(cards))


def test_spike_label_needs_a_lasting_rise():
    spike = f.SpikeDefinition(horizon=4, window=3, rise=0.3)
    lasting = frame([10, 10, 10, 13, 13, 13, 13, 13])
    _, label = f.spike_labels(lasting, spike)
    assert label["a"].iloc[0] == 1
    assert np.isnan(label["a"].iloc[-1])  # future not known yet


def test_smoothing_hides_a_one_day_glitch():
    glitch = frame([10, 10, 40, 10, 10])
    assert f.smooth(glitch)["a"].max() == 10


def test_buylist_above_retail_is_treated_as_missing():
    tcg, ck = frame([10, 10]), frame([10, 10])
    ck_buylist = frame([6, 15])
    feats = f.price_features(tcg, ck, ck_buylist)
    assert feats["buylist_ratio"]["a"].iloc[0] == np.float32(0.6)
    assert np.isnan(feats["buylist_ratio"]["a"].iloc[1])


def test_jumps_are_counted():
    feats = f.price_features(frame([10, 13, 10, 10.5]), frame([np.nan] * 4), frame([np.nan] * 4))
    assert feats["jumps_30"]["a"].tolist() == [0, 1, 2, 2]


def test_store_disagreement_flags_mismatched_products():
    tcg = frame([[1, 10], [1, 10]], cards=("bad", "ok"))
    ck = frame([[48, 11], [48, 11]], cards=("bad", "ok"))
    ratio = f.store_disagreement(tcg, ck)
    assert ratio["bad"] == 48 and round(float(ratio["ok"]), 1) == 1.1


def test_to_long_one_row_per_day_and_card():
    days = pd.date_range("2026-11-01", periods=2)
    cards = pd.Index(["a", "b"], name="card_id")
    long = f.to_long({"x": np.array([[1, 2], [3, 4]])}, days, cards)
    assert long.loc[(days[1], "a"), "x"] == 3


def test_precision_at_k_averages_daily_hit_rates():
    idx = pd.MultiIndex.from_product([pd.date_range("2026-11-01", periods=2), ["a", "b"]], names=["day", "card_id"])
    rows = pd.DataFrame({"score": [0.9, 0.1, 0.2, 0.8], "spike": [1, 0, 1, 0]}, index=idx)
    assert precision_at_k(rows, "score", 1) == 0.5


def test_describe_reasons_are_readable():
    assert describe("ret_7", np.log(1.25), None) == "7-day change +25%"
    assert describe("buylist_ratio", 0.68, None) == "Card Kingdom buylist at 68% of retail"
    assert describe("legal_legacy", 1, None) == "legal in Legacy"
    assert describe("legal_legacy", 0, None) == "not legal in Legacy"
    assert describe("ck_missing", 0, None) == "listed at Card Kingdom"
    synergy = [("tribal", "Merfolk Regiment precon (Nauctis)", ["merfolk"])]
    assert describe("synergy_tribal", 1, synergy) == "fits Merfolk Regiment precon (Nauctis) [merfolk]"
