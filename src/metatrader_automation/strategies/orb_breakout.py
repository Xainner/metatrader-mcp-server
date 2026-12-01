"""
Opening range breakout for M1/M5, sized for a small account.

The range is the high/low of the first ``range_minutes`` after
``session_open`` (UTC). The first close beyond the range inside the entry
window signals in that direction; the stop goes to the far side of the range
(or its middle with ``stop_mode="mid"``) and the target is ``reward_risk``
times the stop distance. Ranges wider than ``max_stop`` are skipped, so the
minimum lot always fits the account.

Evidence is mixed: opening-range rules worked on U.S. stocks in play
(Zarattini, Barbon and Aziz) but replications on index CFDs and micro
Nasdaq futures found the edge gone after costs. The lab decides with the
bar spread included.
"""

from datetime import timedelta
from typing import Optional

import numpy as np
import pandas as pd

from .base import Candidate, Strategy


class OpeningRangeBreakout(Strategy):
    strategy_id = "orb_breakout"
    version = "1"
    timeframe = "M5"
    chart_overlays = ("or_high", "or_low")
    default_params = {
        "session_open": "07:00",     # London; "13:30" for the New York open in UTC winter time
        "range_minutes": 30,
        "entry_minutes": 180,        # after the range closes
        "stop_mode": "range",        # "range" (far side) or "mid"
        "reward_risk": 1.5,
        "max_stop": 8.0,             # USD per oz: 8 USD for 0.01 lot = 8% of a 100 USD account
        "min_stop": 1.0,             # tighter stops are mostly spread
    }

    @property
    def warmup(self) -> int:
        return int(86400 // self.period_seconds) + 5

    def prepare(self, bars: pd.DataFrame) -> pd.DataFrame:
        p = self.params
        df = bars.copy()
        hh, mm = (int(x) for x in str(p["session_open"]).split(":"))
        start = df.index.normalize() + timedelta(hours=hh, minutes=mm)
        range_end = start + timedelta(minutes=int(p["range_minutes"]))
        entry_end = range_end + timedelta(minutes=int(p["entry_minutes"]))
        close_time = df.index + timedelta(seconds=self.period_seconds)
        in_range = (df.index >= start) & (close_time <= range_end)
        day = df.index.normalize()
        hi = pd.Series(np.where(in_range, df["high"], np.nan), index=df.index).groupby(day).cummax()
        lo = pd.Series(np.where(in_range, df["low"], np.nan), index=df.index).groupby(day).cummin()
        df["or_high"] = hi.groupby(day).ffill()
        df["or_low"] = lo.groupby(day).ffill()
        df["in_entry"] = (close_time > range_end) & (close_time <= entry_end)
        above = df["in_entry"] & (df["close"] > df["or_high"])
        below = df["in_entry"] & (df["close"] < df["or_low"])
        # Only the first close beyond each side per day signals.
        df["first_up"] = above & (above.astype(int).groupby(day).cumsum() == 1)
        df["first_down"] = below & (below.astype(int).groupby(day).cumsum() == 1)
        return df

    def evaluate_at(self, prepared: pd.DataFrame, i: int) -> Optional[Candidate]:
        p = self.params
        row = prepared.iloc[i]
        if np.isnan(row["or_high"]) or np.isnan(row["or_low"]):
            return None
        close, hi, lo = row["close"], row["or_high"], row["or_low"]
        mid = (hi + lo) / 2
        if row["first_up"]:
            stop = lo if p["stop_mode"] == "range" else mid
            return self._candidate(prepared, i, "BUY", stop, close + p["reward_risk"] * (close - stop),
                                   f"close above the {p['session_open']} opening range", range_high=hi, range_low=lo)
        if row["first_down"]:
            stop = hi if p["stop_mode"] == "range" else mid
            return self._candidate(prepared, i, "SELL", stop, close - p["reward_risk"] * (stop - close),
                                   f"close below the {p['session_open']} opening range", range_high=hi, range_low=lo)
        return None
