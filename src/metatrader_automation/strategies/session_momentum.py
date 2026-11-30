"""
New York session continuation of the London move.

Evidence: gold's intraday returns and volatility concentrate in the London
and New York sessions, and the New York day session is dominated by informed
trading (Kunitomo/Watkins-type intraday seasonality studies, RIETI DP
17-E-120; London/New York/Tokyo session effects). This strategy tests whether
a strong London move continues after the New York open. Overnight-drift
variants were found to be eaten by costs, so the test includes spread.

At the bar that closes at ``entry_hour`` UTC: if the move since the London
open (``london_hour``) is at least ``min_move_atr`` ATR and price is on the
same side of the trend EMA, trade in that direction.
"""

from datetime import timedelta
from typing import Optional

import numpy as np
import pandas as pd

from ..indicators import atr, ema
from .base import Candidate, Strategy


class SessionMomentum(Strategy):
    strategy_id = "session_momentum"
    version = "1"
    timeframe = "H1"
    chart_overlays = ("ema_trend", "london_open")
    default_params = {
        "london_hour": 7,
        "entry_hour": 14,       # closes of the 13:00 H1 bar, after the New York open
        "min_move_atr": 1.0,
        "ema_trend": 200,
        "atr_period": 24,
        "stop_atr": 1.5,
        "reward_risk": 1.5,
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
        df["ema_trend"] = ema(df["close"], int(p["ema_trend"]))
        period = timedelta(seconds=self.period_seconds)
        close_time = df.index + period
        day = df.index.normalize()
        is_open = df.index.hour == int(p["london_hour"]) if self.period_seconds <= 3600 else np.zeros(len(df), bool)
        opens = pd.Series(np.where(is_open & (df.index.minute == 0), df["open"], np.nan), index=df.index)
        df["london_open"] = opens.groupby(day).ffill()
        df["is_entry_bar"] = (close_time.hour == int(p["entry_hour"])) & (close_time.minute == 0)
        return df

    def evaluate_at(self, prepared: pd.DataFrame, i: int) -> Optional[Candidate]:
        p = self.params
        row = prepared.iloc[i]
        if not row["is_entry_bar"] or any(np.isnan(v) for v in (row["london_open"], row["atr"], row["ema_trend"])):
            return None
        close, a = row["close"], row["atr"]
        move = close - row["london_open"]
        risk = p["stop_atr"] * a
        if move >= p["min_move_atr"] * a and close > row["ema_trend"]:
            return self._candidate(prepared, i, "BUY", close - risk, close + p["reward_risk"] * risk,
                                   f"London move +{move:.2f} continues after New York open", atr=a, move=move)
        if move <= -p["min_move_atr"] * a and close < row["ema_trend"]:
            return self._candidate(prepared, i, "SELL", close + risk, close - p["reward_risk"] * risk,
                                   f"London move {move:.2f} continues after New York open", atr=a, move=move)
        return None
