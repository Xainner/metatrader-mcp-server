"""
Asian range breakout.

The range is the high and low of the bars that open inside the Asian window
(UTC). During the entry window, the first close beyond the range opens in
that direction. The stop goes to the middle of the range; the target is a
multiple of that distance. Ranges that are too narrow or too wide relative
to ATR are skipped, as are stops wider than ``max_stop_atr`` ATR.
"""

from typing import Optional

import numpy as np
import pandas as pd

from ..indicators import atr
from .base import Candidate, Strategy


class AsianBreakout(Strategy):
    strategy_id = "asian_breakout"
    version = "1"
    timeframe = "M15"
    chart_overlays = ("asia_high", "asia_low")
    default_params = {
        "asia_start_hour": 0,
        "asia_end_hour": 7,
        "entry_end_hour": 12,
        "atr_period": 14,
        "min_range_atr": 1.0,
        "max_range_atr": 6.0,
        "max_stop_atr": 4.0,
        "reward_risk": 2.0,
    }

    @property
    def warmup(self) -> int:
        return int(self.params["atr_period"]) * 3 + 86400 // self.period_seconds

    def prepare(self, bars: pd.DataFrame) -> pd.DataFrame:
        p = self.params
        df = bars.copy()
        df["atr"] = atr(df, int(p["atr_period"]))
        hours = df.index.hour
        day = df.index.normalize()
        in_asia = (hours >= p["asia_start_hour"]) & (hours < p["asia_end_hour"])
        asia = df[in_asia]
        highs = asia.groupby(asia.index.normalize())["high"].max()
        lows = asia.groupby(asia.index.normalize())["low"].min()
        counts = asia.groupby(asia.index.normalize())["high"].count()
        expected = (p["asia_end_hour"] - p["asia_start_hour"]) * 3600 // self.period_seconds
        complete = counts[counts >= expected * 0.8].index
        df["asia_high"] = pd.Series(day, index=df.index).map(highs.where(highs.index.isin(complete)))
        df["asia_low"] = pd.Series(day, index=df.index).map(lows.where(lows.index.isin(complete)))
        # The range only exists once the Asian window has finished.
        not_ready = hours < p["asia_end_hour"]
        df.loc[not_ready, ["asia_high", "asia_low"]] = np.nan
        df["in_entry_window"] = (hours >= p["asia_end_hour"]) & (hours < p["entry_end_hour"])
        return df

    def evaluate_at(self, prepared: pd.DataFrame, i: int) -> Optional[Candidate]:
        if i < 1:
            return None
        p = self.params
        row, prev = prepared.iloc[i], prepared.iloc[i - 1]
        if not row["in_entry_window"] or np.isnan(row["asia_high"]) or np.isnan(row["atr"]):
            return None
        high, low, a = row["asia_high"], row["asia_low"], row["atr"]
        width = high - low
        if not (p["min_range_atr"] * a <= width <= p["max_range_atr"] * a):
            return None
        mid = (high + low) / 2.0
        close = row["close"]
        prev_close = prev["close"]
        same_day = prepared.index[i - 1].normalize() == prepared.index[i].normalize()
        if close > high and (not same_day or prev_close <= high):
            risk = close - mid
            if risk > p["max_stop_atr"] * a:
                return None
            return self._candidate(prepared, i, "BUY", mid, close + p["reward_risk"] * risk,
                                   "close above Asian range high", asia_high=high, asia_low=low, atr=a)
        if close < low and (not same_day or prev_close >= low):
            risk = mid - close
            if risk > p["max_stop_atr"] * a:
                return None
            return self._candidate(prepared, i, "SELL", mid, close - p["reward_risk"] * risk,
                                   "close below Asian range low", asia_high=high, asia_low=low, atr=a)
        return None
