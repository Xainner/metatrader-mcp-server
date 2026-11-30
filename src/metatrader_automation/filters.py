"""
Entry filters shared by the backtester and the runner.

They use only the signal bar: its UTC open time and the spread MetaTrader 5
recorded for it (live, the runner also checks the current quote). No news
calendar is configured: the result says so instead of claiming a news check.
"""

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd


@dataclass
class EntryFilters:
    max_spread_points: Optional[float] = None
    # UTC hours [start, end) without new entries; end < start wraps midnight.
    blocked_hours: List[Tuple[int, int]] = field(default_factory=lambda: [(20, 23)])
    friday_cutoff_hour: Optional[int] = 19
    monday_start_hour: Optional[int] = 1

    @classmethod
    def from_dict(cls, raw: Optional[Dict[str, Any]]) -> "EntryFilters":
        raw = dict(raw or {})
        if "blocked_hours" in raw:
            raw["blocked_hours"] = [tuple(int(h) for h in pair) for pair in raw["blocked_hours"]]
        return cls(**raw)

    def as_dict(self) -> Dict[str, Any]:
        return {"max_spread_points": self.max_spread_points, "blocked_hours": [list(p) for p in self.blocked_hours],
                "friday_cutoff_hour": self.friday_cutoff_hour, "monday_start_hour": self.monday_start_hour,
                "news_filter": "not_configured"}

    def time_block(self, when: pd.Timestamp) -> Optional[str]:
        hour, weekday = when.hour, when.weekday()
        for start, end in self.blocked_hours:
            inside = start <= hour < end if start <= end else (hour >= start or hour < end)
            if inside:
                return f"blocked hours {start:02d}-{end:02d} UTC"
        if self.friday_cutoff_hour is not None and weekday == 4 and hour >= self.friday_cutoff_hour:
            return f"Friday after {self.friday_cutoff_hour:02d} UTC"
        if self.monday_start_hour is not None and weekday == 0 and hour < self.monday_start_hour:
            return f"Monday before {self.monday_start_hour:02d} UTC"
        return None

    def spread_block(self, spread_points: Optional[float]) -> Optional[str]:
        if self.max_spread_points is None or spread_points is None:
            return None
        if spread_points > self.max_spread_points:
            return f"spread {spread_points:g} > max {self.max_spread_points:g} points"
        return None

    def check(self, signal_close_time: pd.Timestamp, spread_points: Optional[float]) -> Optional[str]:
        """Reason to skip an entry made at ``signal_close_time``, or None."""
        return self.time_block(signal_close_time) or self.spread_block(spread_points)
