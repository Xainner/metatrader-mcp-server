"""
Runner configuration (JSON file).

Example: ``services/strategy-runner/runner-config.example.json``. The values
in that example are starting points for a demo account, not recommendations
for real money.
"""

import json
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from .filters import EntryFilters
from .strategies import Strategy, build_strategy

MODES = ("shadow", "demo")


@dataclass
class RunnerRisk:
    risk_pct_per_trade: float = 0.5      # of balance, sized at the stop loss by preview_order
    daily_loss_stop_pct: float = 2.0     # equity below the day's starting balance by this much halts new entries
    max_trades_per_day: int = 2          # per strategy, UTC day
    max_chase_ratio: float = 1.5         # skip if the stop is now this many times farther than at the signal
    # Small accounts: when risk_pct_per_trade cannot buy the minimum lot, trade the minimum lot
    # if its loss at the stop is at most this % of balance (None: skip such signals).
    # Up to 25%: values above 10% are for demo experiments only.
    min_lot_max_risk_pct: Optional[float] = None
    core: Dict[str, Any] = field(default_factory=dict)  # passed to metatrader_client's RiskGuard


@dataclass
class RunnerConfig:
    symbol: str = "XAUUSDm"
    mode: str = "shadow"
    terminal_path: Optional[str] = None
    state_db: Optional[str] = None
    journal_db: str = "data/runner-journal.sqlite3"
    server_utc_offset_seconds: int = 0
    poll_seconds: float = 10.0
    stale_grace_seconds: float = 180.0
    risk: RunnerRisk = field(default_factory=RunnerRisk)
    filters: EntryFilters = field(default_factory=EntryFilters)
    notify: Optional[Dict[str, Any]] = None   # {"secrets_file", "skip_summary_minutes", "heartbeat": {...}}
    # {"dir": "reports", "charts": true, "csv": true, "weekly_xlsx": true}; None disables all three
    reports: Optional[Dict[str, Any]] = None
    # {"secrets_file", "model", "base_url", "timeout_seconds", "daily": true, "weekly": true}; reports only
    llm: Optional[Dict[str, Any]] = None
    # {"enabled": true, "currencies": ["USD"], "impacts": ["High"], "before_minutes": 15, "after_minutes": 15, ...}
    news: Optional[Dict[str, Any]] = None
    # Shadow mode only: trade a virtual account against live quotes ({"start_balance": 100, "contract_size": 100})
    paper: Optional[Dict[str, Any]] = None
    strategies: List[Dict[str, Any]] = field(default_factory=lambda: [
        {"type": "asian_breakout"}, {"type": "donchian_trend"}, {"type": "ema_pullback"}])

    @classmethod
    def load(cls, path: str) -> "RunnerConfig":
        with open(path, encoding="utf-8") as fh:
            raw = json.load(fh)
        return cls.from_dict(raw)

    @classmethod
    def from_dict(cls, raw: Dict[str, Any]) -> "RunnerConfig":
        raw = {k: v for k, v in raw.items() if not k.startswith("_")}
        risk = RunnerRisk(**raw.pop("risk", {}))
        filters = EntryFilters.from_dict(raw.pop("filters", None))
        cfg = cls(risk=risk, filters=filters, **raw)
        cfg.validate()
        return cfg

    def validate(self) -> None:
        if self.mode not in MODES:
            raise ValueError(f"mode must be one of {MODES}")
        if not 0 < self.risk.risk_pct_per_trade <= 5.0:
            raise ValueError("risk_pct_per_trade must be in (0, 5]")
        # Above 10% a few losses ruin the account; allowed up to 25% only because the runner sends
        # orders on demo accounts alone (profitability experiments with a small balance).
        if self.risk.min_lot_max_risk_pct is not None and not 0 < self.risk.min_lot_max_risk_pct <= 25.0:
            raise ValueError("min_lot_max_risk_pct must be in (0, 25]")
        if not 0 < self.risk.daily_loss_stop_pct <= 30.0:
            raise ValueError("daily_loss_stop_pct must be in (0, 30]")
        if self.paper is not None:
            if self.mode != "shadow":
                raise ValueError("paper trading needs mode 'shadow'")
            unknown = set(self.paper) - {"start_balance", "contract_size"}
            if unknown:
                raise ValueError(f"unknown paper settings {sorted(unknown)}")
        if self.news is not None:
            from .news import NewsFilter

            NewsFilter.from_dict(self.news)   # raises on unknown keys or values
        if self.risk.core.get("allow_live_trading"):
            raise ValueError("the runner never enables live trading; remove risk.core.allow_live_trading")
        ids = [s.strategy_id for s in self.build_strategies()]
        if len(set(ids)) != len(ids):
            raise ValueError(f"strategy ids must be unique: {ids}")

    def build_strategies(self) -> List[Strategy]:
        return [build_strategy(spec) for spec in self.strategies]

    def core_risk(self) -> Dict[str, Any]:
        """Risk settings for the metatrader_client guard; live trading always off."""
        core = {"require_stop_loss": True, **self.risk.core}
        core["allow_live_trading"] = False
        return core
