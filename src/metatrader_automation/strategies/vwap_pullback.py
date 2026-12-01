"""
Session VWAP pullback for M1/M5, sized for a small account.

VWAP anchored at ``session_start`` (UTC, tick volume as weight) is the
session's average traded price. In a session trending above a rising VWAP,
a bar that dips to VWAP and closes back above it is a BUY; the stop goes
below the lowest low of the last ``swing_bars`` minus ``buffer_atr`` ATR, the
target is ``reward_risk`` times the stop. SELL symmetrically. Stops wider
than ``max_stop`` or tighter than ``min_stop`` are skipped.

Practitioner setup (VWAP is the intraday execution benchmark); no academic
evidence of an edge in gold, so it is only a lab candidate.
"""

from datetime import timedelta
from typing import Optional

import numpy as np
import pandas as pd

from ..indicators import atr
from .base import Candidate, Strategy


class VwapPullback(Strategy):
    strategy_id = "vwap_pullback"
    version = "1"
    timeframe = "M5"
    chart_overlays = ("vwap",)
    default_params = {
        "session_start": 7,       # UTC hour the VWAP is anchored to
        "session_end": 17,        # no entries after this UTC hour
        "slope_bars": 12,
        "swing_bars": 6,
        "atr_period": 14,
        "buffer_atr": 0.2,
        "reward_risk": 1.5,
        "max_stop": 8.0,
        "min_stop": 1.0,
    }

    @property
    def warmup(self) -> int:
        return int(86400 // self.period_seconds) + 5

    def prepare(self, bars: pd.DataFrame) -> pd.DataFrame:
        p = self.params
        df = bars.copy()
        start = df.index.normalize() + timedelta(hours=int(p["session_start"]))
        in_session = df.index >= start
        session = pd.Series(np.where(in_session, df.index.normalize().astype("int64"), np.nan), index=df.index)
        typical = (df["high"] + df["low"] + df["close"]) / 3
        vol = df["tick_volume"].clip(lower=1) if "tick_volume" in df else pd.Series(1.0, index=df.index)
        pv = (typical * vol).where(in_session)
        v = vol.where(in_session)
        df["vwap"] = pv.groupby(session).cumsum() / v.groupby(session).cumsum()
        df["vwap_slope"] = df["vwap"] - df["vwap"].groupby(session).shift(int(p["slope_bars"]))
        df["atr"] = atr(df, int(p["atr_period"]))
        df["swing_low"] = df["low"].rolling(int(p["swing_bars"])).min()
        df["swing_high"] = df["high"].rolling(int(p["swing_bars"])).max()
        close_time = df.index + timedelta(seconds=self.period_seconds)
        df["can_enter"] = in_session & (close_time.hour < int(p["session_end"]))
        return df

    def evaluate_at(self, prepared: pd.DataFrame, i: int) -> Optional[Candidate]:
        if i < 1:
            return None
        p = self.params
        row, prev = prepared.iloc[i], prepared.iloc[i - 1]
        needed = (row["vwap"], row["vwap_slope"], row["atr"], prev["vwap"])
        if not row["can_enter"] or any(np.isnan(v) for v in needed):
            return None
        close, vwap, a = row["close"], row["vwap"], row["atr"]
        rr, buf = p["reward_risk"], p["buffer_atr"] * a
        if row["vwap_slope"] > 0 and prev["close"] > prev["vwap"] and row["low"] <= vwap < close:
            stop = row["swing_low"] - buf
            return self._candidate(prepared, i, "BUY", stop, close + rr * (close - stop),
                                   "pullback to a rising session VWAP", vwap=vwap)
        if row["vwap_slope"] < 0 and prev["close"] < prev["vwap"] and row["high"] >= vwap > close:
            stop = row["swing_high"] + buf
            return self._candidate(prepared, i, "SELL", stop, close - rr * (stop - close),
                                   "pullback to a falling session VWAP", vwap=vwap)
        return None
