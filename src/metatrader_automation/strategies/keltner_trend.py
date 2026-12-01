"""
Volatility breakout in the direction of a rising or falling trend.

A Keltner-style band (EMA +/- ``band_atr`` ATR) measures an unusually strong
move; the slope of a slower EMA keeps entries with the trend. This is the
volatility-scaled breakout family used by trend followers (see tsmom for the
evidence); it enters earlier in a move than the momentum score.

BUY when the close crosses above the upper band while the trend EMA rose over
the last ``slope_bars``; SELL symmetrically.
"""

from typing import Optional

import numpy as np
import pandas as pd

from ..indicators import atr, ema
from .base import Candidate, Strategy


class KeltnerTrend(Strategy):
    strategy_id = "keltner_trend"
    version = "1"
    timeframe = "H4"
    chart_overlays = ("band_mid", "band_up", "band_low", "ema_trend")
    default_params = {
        "band_ema": 20,
        "band_atr": 2.0,
        "ema_trend": 100,
        "slope_bars": 10,
        "atr_period": 20,
        "stop_atr": 2.0,
        "target_atr": 4.0,
        "max_stop": None,            # optional: skip stops wider than this (USD per oz)
        "min_stop": None,
    }

    @property
    def warmup(self) -> int:
        return int(self.params["ema_trend"]) * 3

    def prepare(self, bars: pd.DataFrame) -> pd.DataFrame:
        p = self.params
        df = bars.copy()
        df["atr"] = atr(df, int(p["atr_period"]))
        df["band_mid"] = ema(df["close"], int(p["band_ema"]))
        df["band_up"] = df["band_mid"] + p["band_atr"] * df["atr"]
        df["band_low"] = df["band_mid"] - p["band_atr"] * df["atr"]
        df["ema_trend"] = ema(df["close"], int(p["ema_trend"]))
        df["trend_slope"] = df["ema_trend"] - df["ema_trend"].shift(int(p["slope_bars"]))
        return df

    def evaluate_at(self, prepared: pd.DataFrame, i: int) -> Optional[Candidate]:
        if i < 1:
            return None
        p = self.params
        row, prev = prepared.iloc[i], prepared.iloc[i - 1]
        needed = [row["atr"], row["band_up"], row["band_low"], row["trend_slope"], prev["band_up"], prev["band_low"]]
        if any(np.isnan(v) for v in needed):
            return None
        close, a = row["close"], row["atr"]
        if row["trend_slope"] > 0 and close > row["band_up"] and prev["close"] <= prev["band_up"]:
            return self._candidate(prepared, i, "BUY", close - p["stop_atr"] * a, close + p["target_atr"] * a,
                                   "close above the volatility band in an uptrend", atr=a)
        if row["trend_slope"] < 0 and close < row["band_low"] and prev["close"] >= prev["band_low"]:
            return self._candidate(prepared, i, "SELL", close + p["stop_atr"] * a, close - p["target_atr"] * a,
                                   "close below the volatility band in a downtrend", atr=a)
        return None
