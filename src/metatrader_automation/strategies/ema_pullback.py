"""
Trend pullback to the fast EMA.

Trend: EMA ``mid`` above EMA ``slow`` and close above EMA ``slow`` (BUY side).
Trigger: the bar's low touches EMA ``fast`` and the bar closes back above it
as a bullish bar, with the previous close still above EMA ``mid``. The stop
goes below the lowest low of the last ``swing_bars`` bars plus an ATR buffer;
the target is a multiple of the risk. SELL mirrors it. Only bars that open
inside ``session_start_hour``-``session_end_hour`` (UTC) qualify.
"""

from typing import Optional

import numpy as np
import pandas as pd

from ..indicators import atr, ema
from .base import Candidate, Strategy


class EmaPullback(Strategy):
    strategy_id = "ema_pullback"
    version = "1"
    timeframe = "M15"
    chart_overlays = ("ema_fast", "ema_mid", "ema_slow")
    default_params = {
        "ema_fast": 20,
        "ema_mid": 50,
        "ema_slow": 200,
        "atr_period": 14,
        "swing_bars": 3,
        "stop_buffer_atr": 0.5,
        "max_stop_atr": 3.0,
        "reward_risk": 2.0,
        "session_start_hour": 7,
        "session_end_hour": 20,
    }

    @property
    def warmup(self) -> int:
        return int(self.params["ema_slow"]) * 3

    def prepare(self, bars: pd.DataFrame) -> pd.DataFrame:
        p = self.params
        df = bars.copy()
        df["ema_fast"] = ema(df["close"], int(p["ema_fast"]))
        df["ema_mid"] = ema(df["close"], int(p["ema_mid"]))
        df["ema_slow"] = ema(df["close"], int(p["ema_slow"]))
        df["atr"] = atr(df, int(p["atr_period"]))
        n = int(p["swing_bars"])
        df["swing_low"] = df["low"].rolling(n, min_periods=n).min()
        df["swing_high"] = df["high"].rolling(n, min_periods=n).max()
        hours = df.index.hour
        df["in_session"] = (hours >= p["session_start_hour"]) & (hours < p["session_end_hour"])
        return df

    def evaluate_at(self, prepared: pd.DataFrame, i: int) -> Optional[Candidate]:
        if i < 1:
            return None
        p = self.params
        row, prev = prepared.iloc[i], prepared.iloc[i - 1]
        if not row["in_session"]:
            return None
        cols = ["ema_fast", "ema_mid", "ema_slow", "atr", "swing_low", "swing_high"]
        if any(np.isnan(row[c]) for c in cols) or np.isnan(prev["ema_mid"]):
            return None
        close, a = row["close"], row["atr"]
        up = row["ema_mid"] > row["ema_slow"] and close > row["ema_slow"]
        down = row["ema_mid"] < row["ema_slow"] and close < row["ema_slow"]
        if up and row["low"] <= row["ema_fast"] < close and close > row["open"] and prev["close"] > prev["ema_mid"]:
            stop = row["swing_low"] - p["stop_buffer_atr"] * a
            risk = close - stop
            if risk > p["max_stop_atr"] * a:
                return None
            return self._candidate(prepared, i, "BUY", stop, close + p["reward_risk"] * risk,
                                   "pullback to fast EMA in uptrend", atr=a)
        if down and row["high"] >= row["ema_fast"] > close and close < row["open"] and prev["close"] < prev["ema_mid"]:
            stop = row["swing_high"] + p["stop_buffer_atr"] * a
            risk = stop - close
            if risk > p["max_stop_atr"] * a:
                return None
            return self._candidate(prepared, i, "SELL", stop, close - p["reward_risk"] * risk,
                                   "pullback to fast EMA in downtrend", atr=a)
        return None
