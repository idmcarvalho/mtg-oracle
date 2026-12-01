from datetime import date
from pathlib import Path

import pandas as pd

from mtg_oracle.analysis import picks
from mtg_oracle.analysis.model import Dataset, Settings

EXAMPLE = Path(__file__).resolve().parents[2] / "picks.example.toml"


def test_example_picks_file_parses():
    [pick] = picks.load_picks(EXAMPLE)
    assert pick.card == "Nicol Bolas, Dragon-God"
    assert pick.bought_at == date(2026, 10, 1)
    assert pick.collector_number == "207"


def _dataset(days):
    index = pd.MultiIndex.from_product([pd.to_datetime(days), ["c1"]], names=["day", "card_id"])
    return Dataset(rows=pd.DataFrame({"spike": 0.0}, index=index), cards=pd.DataFrame(),
                   sources=[], synergy_details={})


def test_replay_explains_why_a_pick_is_not_scored():
    data = _dataset(["2026-09-02", "2026-09-03"])
    assert "normal finish only" in picks.replay(data, Settings(), "c1", date(2026, 9, 3), "foil").status
    assert "outside our price history" in picks.replay(data, Settings(), "c1", date(2026, 5, 18), "normal").status
    assert "days of history" in picks.replay(data, Settings(), "c1", date(2026, 9, 3), "normal").status
