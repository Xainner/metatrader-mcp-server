"""
Donchian channel breakout in the direction of the EMA trend.

BUY when the close crosses above the highest high of the previous ``channel``
bars while the fast EMA is above the slow EMA; SELL symmetrically. Stop and
target are ATR multiples from the signal close.
"""

from typing import Optional

import numpy as np
import pandas as pd

from ..indicators import atr, donchian_high, donchian_low, ema
from .base import Candidate, Strategy


class DonchianTrend(Strategy):
    strategy_id = "donchian_trend"
    version = "1"
    timeframe = "H1"
    chart_overlays = ("ema_fast", "ema_slow", "dc_high", "dc_low")
    default_params = {
        "channel": 20,
        "ema_fast": 50,
        "ema_slow": 200,
        "atr_period": 14,
        "stop_atr": 2.0,
        "target_atr": 3.0,
    }

    @property
    def warmup(self) -> int:
        return int(self.params["ema_slow"]) * 3

    def prepare(self, bars: pd.DataFrame) -> pd.DataFrame:
        p = self.params
        df = bars.copy()
        df["ema_fast"] = ema(df["close"], int(p["ema_fast"]))
        df["ema_slow"] = ema(df["close"], int(p["ema_slow"]))
        df["atr"] = atr(df, int(p["atr_period"]))
        df["dc_high"] = donchian_high(df, int(p["channel"]))
        df["dc_low"] = donchian_low(df, int(p["channel"]))
        return df

    def evaluate_at(self, prepared: pd.DataFrame, i: int) -> Optional[Candidate]:
        if i < 1:
            return None
        p = self.params
        row, prev = prepared.iloc[i], prepared.iloc[i - 1]
        needed = [row["ema_fast"], row["ema_slow"], row["atr"], row["dc_high"], row["dc_low"], prev["dc_high"], prev["dc_low"]]
        if any(np.isnan(v) for v in needed):
            return None
        close, a = row["close"], row["atr"]
        if row["ema_fast"] > row["ema_slow"] and close > row["dc_high"] and prev["close"] <= prev["dc_high"]:
            return self._candidate(prepared, i, "BUY", close - p["stop_atr"] * a, close + p["target_atr"] * a,
                                   "close above Donchian high in uptrend", atr=a, channel_high=row["dc_high"])
        if row["ema_fast"] < row["ema_slow"] and close < row["dc_low"] and prev["close"] >= prev["dc_low"]:
            return self._candidate(prepared, i, "SELL", close + p["stop_atr"] * a, close - p["target_atr"] * a,
                                   "close below Donchian low in downtrend", atr=a, channel_low=row["dc_low"])
        return None
