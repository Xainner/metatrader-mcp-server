"""Strategy registry: class name in configuration -> implementation."""

from typing import Any, Dict

from .asian_breakout import AsianBreakout
from .base import Candidate, Strategy
from .donchian_trend import DonchianTrend
from .ema_pullback import EmaPullback
from .keltner_trend import KeltnerTrend
from .orb_breakout import OpeningRangeBreakout
from .session_momentum import SessionMomentum
from .tsmom import TimeSeriesMomentum
from .vwap_pullback import VwapPullback

REGISTRY = {
    "asian_breakout": AsianBreakout,
    "donchian_trend": DonchianTrend,
    "ema_pullback": EmaPullback,
    "keltner_trend": KeltnerTrend,
    "orb_breakout": OpeningRangeBreakout,
    "session_momentum": SessionMomentum,
    "tsmom": TimeSeriesMomentum,
    "vwap_pullback": VwapPullback,
}


def build_strategy(spec: Dict[str, Any]) -> Strategy:
    """Build a strategy from ``{"type": ..., "id": optional, "timeframe": optional, "params": {...}}``."""
    kind = spec.get("type")
    if kind not in REGISTRY:
        raise ValueError(f"Unknown strategy type {kind!r}; available: {sorted(REGISTRY)}")
    return REGISTRY[kind](spec.get("id"), spec.get("timeframe"), **spec.get("params", {}))


__all__ = ["Candidate", "Strategy", "REGISTRY", "build_strategy", "AsianBreakout", "DonchianTrend", "EmaPullback",
           "KeltnerTrend", "OpeningRangeBreakout", "SessionMomentum",
           "TimeSeriesMomentum", "VwapPullback"]
