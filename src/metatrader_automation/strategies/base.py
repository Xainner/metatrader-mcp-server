"""
Strategy interface shared by the backtester and the live runner.

Bars are a DataFrame indexed by the UTC open time of each bar (tz-aware
``DatetimeIndex``, ascending, closed bars only) with the columns ``open``,
``high``, ``low``, ``close`` (bid prices, as MetaTrader 5 reports them),
``spread`` (points) and ``tick_volume``.

A strategy computes causal columns once in :meth:`Strategy.prepare` and reads
one row in :meth:`Strategy.evaluate_at`. Both the backtester and the runner
call exactly these two methods, so a backtest runs the code that trades.
"""

from dataclasses import asdict, dataclass, field
from typing import Any, Dict, Optional, Tuple

import pandas as pd

PERIOD_SECONDS = {"M1": 60, "M5": 300, "M15": 900, "M30": 1800, "H1": 3600, "H4": 14400, "D1": 86400}


@dataclass(frozen=True)
class Candidate:
    """A proposed market entry produced on the close of ``bar_time``'s bar."""

    strategy_id: str
    strategy_version: str
    direction: str            # "BUY" or "SELL"
    bar_time: pd.Timestamp    # UTC open time of the signal bar
    reference_price: float    # close of the signal bar (bid)
    stop_loss: float
    take_profit: float
    reason: str
    details: Dict[str, Any] = field(default_factory=dict)

    @property
    def risk_distance(self) -> float:
        return abs(self.reference_price - self.stop_loss)

    def as_dict(self) -> Dict[str, Any]:
        data = asdict(self)
        data["bar_time"] = self.bar_time.isoformat()
        return data


class Strategy:
    """Base class. Subclasses set the class attributes and implement the two methods."""

    strategy_id: str = ""
    version: str = "1"
    timeframe: str = "M15"
    chart_overlays: Tuple[str, ...] = ()   # prepared columns drawn on trade charts
    # (candidate, reason) of the last signal dropped by max_stop/min_stop; the runner reports it
    last_filtered: Optional[Tuple["Candidate", str]] = None
    default_params: Dict[str, Any] = {}

    def __init__(self, strategy_id: Optional[str] = None, timeframe: Optional[str] = None, **params: Any):
        unknown = set(params) - set(self.default_params)
        if unknown:
            raise ValueError(f"{type(self).__name__}: unknown parameters {sorted(unknown)}")
        self.params = {**self.default_params, **params}
        if timeframe and timeframe != self.timeframe:
            if timeframe not in PERIOD_SECONDS:
                raise ValueError(f"unsupported timeframe {timeframe!r}")
            # Another timeframe is another strategy: its own id, magic and limits.
            self.strategy_id = f"{self.strategy_id}_{timeframe.lower()}"
            self.timeframe = timeframe
        if strategy_id:
            self.strategy_id = strategy_id

    @property
    def warmup(self) -> int:
        """Closed bars needed before the first valid evaluation."""
        return 300

    @property
    def period_seconds(self) -> int:
        return PERIOD_SECONDS[self.timeframe]

    def prepare(self, bars: pd.DataFrame) -> pd.DataFrame:
        raise NotImplementedError

    def evaluate_at(self, prepared: pd.DataFrame, i: int) -> Optional[Candidate]:
        raise NotImplementedError

    def describe(self) -> Dict[str, Any]:
        return {"strategy_id": self.strategy_id, "class": type(self).__name__, "version": self.version,
                "timeframe": self.timeframe, "params": dict(self.params), "warmup_bars": self.warmup}

    def _candidate(self, prepared: pd.DataFrame, i: int, direction: str, stop_loss: float,
                   take_profit: float, reason: str, **details: Any) -> Optional[Candidate]:
        close = float(prepared["close"].iloc[i])
        valid = stop_loss < close < take_profit if direction == "BUY" else take_profit < close < stop_loss
        if not valid:
            return None
        # Account-aware strategies: a stop wider than ``max_stop`` (price distance; with 1 oz per 0.01 lot
        # this is the loss in USD of the minimum lot) cannot be traded by a small account, and one tighter
        # than ``min_stop`` is mostly spread. Both are skipped here so backtests count only tradeable signals.
        candidate = Candidate(
            strategy_id=self.strategy_id, strategy_version=self.version, direction=direction,
            bar_time=prepared.index[i], reference_price=close, stop_loss=float(stop_loss),
            take_profit=float(take_profit), reason=reason, details=details,
        )
        distance = abs(close - stop_loss)
        max_stop, min_stop = self.params.get("max_stop"), self.params.get("min_stop")
        if max_stop is not None and distance > float(max_stop):
            self.last_filtered = (candidate, f"stop {distance:.2f} > max_stop {float(max_stop):.2f} (account size)")
            return None
        if min_stop is not None and distance < float(min_stop):
            self.last_filtered = (candidate, f"stop {distance:.2f} < min_stop {float(min_stop):.2f} (mostly spread)")
            return None
        return candidate
