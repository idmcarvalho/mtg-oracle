"""Price features and spike labels, computed on wide frames (rows = days, columns = printings).

The reference price is TCGplayer retail (normal finish): the most liquid USD market and
the one MTGJSON keeps daily. Card Kingdom retail and buylist add the store's view of demand.
"""

from dataclasses import dataclass

import numpy as np
import pandas as pd

FILL_LIMIT_DAYS = 3  # carry a price forward over at most 3 missing days


@dataclass(frozen=True)
class SpikeDefinition:
    """A spike: the median price `window` days ending `horizon` days ahead is at least
    `rise` above today's price. With the defaults: days 8 to 14 ahead, up 30% or more."""
    horizon: int = 14
    window: int = 7
    rise: float = 0.30


def wide_prices(long: pd.DataFrame, days: pd.DatetimeIndex, cards: pd.Index) -> pd.DataFrame:
    """long: columns day, card_id, price -> days × cards, short gaps filled forward."""
    frame = long.pivot_table(index="day", columns="card_id", values="price", aggfunc="last")
    return frame.reindex(index=days, columns=cards).ffill(limit=FILL_LIMIT_DAYS).astype("float32")


JUMP_SIZE = 0.20  # a daily move above 20% counts as a jump
SMOOTHING_DAYS = 3


def smooth(prices: pd.DataFrame) -> pd.DataFrame:
    """Trailing 3-day median: a one-day glitch can't fake a spike, a lasting move still shows.
    Trailing (not centered), so it never uses future prices."""
    return prices.rolling(SMOOTHING_DAYS, min_periods=1).median()


def store_disagreement(tcg: pd.DataFrame, ck: pd.DataFrame) -> pd.Series:
    """Typical Card Kingdom / TCGplayer price ratio per printing (NaN without Card Kingdom data).
    Far from 1 means one store has the wrong product mapped."""
    return (ck / tcg).median()


def price_features(tcg: pd.DataFrame, ck: pd.DataFrame, ck_buylist: pd.DataFrame) -> dict[str, pd.DataFrame]:
    log_price = np.log(tcg)
    daily = log_price.diff()
    mean_30 = tcg.rolling(30, min_periods=10).mean()
    std_30 = tcg.rolling(30, min_periods=10).std()
    buylist_ratio = ck_buylist / ck
    buylist_ratio = buylist_ratio.where(buylist_ratio <= 1)  # a buylist above retail is a data error
    return {
        # Not a model input: used to drop erratic, illiquid price series (see Settings.max_jumps_30).
        "jumps_30": (daily.abs() > np.log1p(JUMP_SIZE)).astype("float32").rolling(30, min_periods=1).sum(),
        "log_price": log_price,
        "ret_1": log_price - log_price.shift(1),
        "ret_7": log_price - log_price.shift(7),
        "ret_30": log_price - log_price.shift(30),
        "vol_30": daily.rolling(30, min_periods=10).std(),
        "z_30": (tcg - mean_30) / std_30.where(std_30 > 0),
        "buylist_ratio": buylist_ratio,
        "buylist_ratio_chg_7": buylist_ratio - buylist_ratio.shift(7),
        "ck_tcg_ratio": ck / tcg,
        "ck_missing": ck.isna().astype("float32"),
    }


def spike_labels(tcg: pd.DataFrame, spike: SpikeDefinition) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Future return and spike label (1/0) per day and card; NaN where the future isn't known yet."""
    future = tcg.rolling(spike.window, min_periods=spike.window - 2).median().shift(-spike.horizon)
    future_return = future / tcg - 1
    label = (future_return >= spike.rise).astype("float32").where(future_return.notna())
    return future_return, label


def to_long(frames: dict[str, pd.DataFrame | np.ndarray], days: pd.DatetimeIndex, cards: pd.Index) -> pd.DataFrame:
    """Stack days × cards frames into one row per (day, card_id)."""
    index = pd.MultiIndex.from_product([days, cards], names=["day", "card_id"])
    columns = {
        name: (f.to_numpy() if isinstance(f, pd.DataFrame) else f).reshape(-1)
        for name, f in frames.items()
    }
    return pd.DataFrame(columns, index=index)
