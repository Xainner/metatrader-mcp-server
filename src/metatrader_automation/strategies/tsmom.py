"""
Time-series momentum (trend following) with a volatility stop.

Evidence: time-series momentum across futures, including gold (Moskowitz,
Ooi and Pedersen 2012; Hurst, Ooi and Pedersen 2017), and volatility-scaled
trend signals in gold futures 2015-2025 (Singha et al., arXiv:2511.08571).
Gold was trend following's strongest market in 2025 (Man Group, Jan 2026).

Signal: the average sign of the return over several lookbacks. A BUY when
that score rises to ``threshold`` (all lookbacks agree on up by default), a
SELL when it falls to ``-threshold``. Only the crossing bar signals, so one
trend gives one entry. Stop and target are ATR multiples; the target is wide
because trend following earns from a few long moves.
"""

from typing import Optional

import numpy as np
import pandas as pd

from ..indicators import atr, ema
from .base import Candidate, Strategy


class TimeSeriesMomentum(Strategy):
    strategy_id = "tsmom"
    version = "1"
    timeframe = "H4"
    chart_overlays = ("ema_trend",)
    default_params = {
        "lookbacks": [60, 180, 360],   # H4 bars: about 2, 6 and 12 weeks
        "threshold": 1.0,              # 1.0: every lookback must agree
        "atr_period": 20,
        "stop_atr": 3.0,
        "target_atr": 6.0,
        "ema_trend": 100,              # drawn on charts only
    }

    @property
    def warmup(self) -> int:
        return max(int(x) for x in self.params["lookbacks"]) + int(self.params["atr_period"]) * 3

    def prepare(self, bars: pd.DataFrame) -> pd.DataFrame:
        p = self.params
        df = bars.copy()
        signs = [np.sign(df["close"] / df["close"].shift(int(lb)) - 1.0) for lb in p["lookbacks"]]
        df["mom_score"] = pd.concat(signs, axis=1).mean(axis=1, skipna=False)
        df["atr"] = atr(df, int(p["atr_period"]))
        df["ema_trend"] = ema(df["close"], int(p["ema_trend"]))
        return df

    def evaluate_at(self, prepared: pd.DataFrame, i: int) -> Optional[Candidate]:
        if i < 1:
            return None
        p = self.params
        score, prev, a = prepared["mom_score"].iloc[i], prepared["mom_score"].iloc[i - 1], prepared["atr"].iloc[i]
        if any(np.isnan(v) for v in (score, prev, a)):
            return None
        close, thr = float(prepared["close"].iloc[i]), float(p["threshold"])
        if score >= thr > prev:
            return self._candidate(prepared, i, "BUY", close - p["stop_atr"] * a, close + p["target_atr"] * a,
                                   f"momentum score turned {score:+.2f}", atr=a, score=score)
        if score <= -thr < prev:
            return self._candidate(prepared, i, "SELL", close + p["stop_atr"] * a, close - p["target_atr"] * a,
                                   f"momentum score turned {score:+.2f}", atr=a, score=score)
        return None
