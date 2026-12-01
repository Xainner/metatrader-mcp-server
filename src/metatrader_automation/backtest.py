"""
Bar-by-bar backtester for :mod:`metatrader_automation.strategies`.

Execution model (stated so results can be judged):

- The strategy is evaluated on the close of each bar; the entry fills at the
  open of the next bar. Bars are bid prices: a BUY fills at the ask
  (open + spread of that bar), a SELL at the bid.
- A BUY closes at the bid: stop when ``low <= stop``, target when
  ``high >= target``. A SELL closes at the ask (bid + bar spread).
- If stop and target are both inside one bar the stop is assumed first.
  A bar that opens beyond the stop fills at its open (gap).
- Stop and target keep the absolute prices of the signal. The trade is
  skipped if the fill is already beyond either level.
- One open position per strategy; ``max_trades_per_day`` per UTC day.
- Results are in R (multiples of the distance from fill to stop) after
  spread and the optional commission. Money figures compound
  ``risk_pct`` of equity per trade; lot rounding, swaps and slippage beyond
  the bar spread are not modelled.
- With an :class:`AccountModel`, the run also trades a simulated account in
  money: real lot sizes (minimum and step), the optional minimum-lot
  fallback with its risk cap, and a stop when the balance falls to the ruin
  level. Trades the account cannot size are skipped, which can change the
  following entries. Margin and swaps are not modelled.
"""

import math
import random
from datetime import timedelta
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd

from .filters import EntryFilters
from .strategies.base import Candidate, Strategy


@dataclass
class CostModel:
    point: float = 0.001                  # price of one point (XAUUSDm: 0.001)
    contract_size: float = 100.0          # ounces per lot
    commission_per_lot: float = 0.0       # round trip, account currency
    default_spread_points: float = 200.0  # used when a bar has no spread
    extra_slippage_points: float = 0.0    # added to every fill, against the trade


@dataclass
class AccountModel:
    initial_balance: float = 100.0
    risk_pct: float = 2.0                         # target loss at the stop, % of balance
    min_lot: float = 0.01
    lot_step: float = 0.01
    max_lot: Optional[float] = None
    min_lot_max_risk_pct: Optional[float] = None  # trade the minimum lot when its loss at the stop fits this cap
    ruin_balance_pct: float = 20.0                # stop trading below this % of the initial balance

    def size(self, balance: float, loss_per_lot: float) -> Tuple[float, Optional[str]]:
        """Volume for a trade whose loss at the stop is ``loss_per_lot`` per lot, or (0, reason)."""
        if loss_per_lot <= 0:
            return 0.0, "invalid stop distance"
        steps = math.floor(balance * self.risk_pct / 100.0 / loss_per_lot / self.lot_step + 1e-9)
        volume = round(steps * self.lot_step, 8)
        if volume < self.min_lot - 1e-12:
            min_loss = loss_per_lot * self.min_lot
            if self.min_lot_max_risk_pct is not None and min_loss <= balance * self.min_lot_max_risk_pct / 100.0:
                volume = self.min_lot
            else:
                return 0.0, "minimum lot too risky"
        if self.max_lot is not None:
            volume = min(volume, self.max_lot)
        return volume, None


@dataclass
class Trade:
    strategy_id: str
    direction: str
    signal_time: str
    entry_time: str
    entry_price: float
    stop_loss: float
    take_profit: float
    exit_time: str = ""
    exit_price: float = 0.0
    exit_reason: str = ""
    r_multiple: float = 0.0
    bars_held: int = 0
    volume: float = 0.0
    pnl: float = 0.0
    risk_pct_of_balance: float = 0.0
    balance_after: float = 0.0


@dataclass
class BacktestResult:
    strategy: Dict[str, Any]
    period: Dict[str, Any]
    costs: Dict[str, Any]
    filters: Dict[str, Any]
    trades: List[Trade] = field(default_factory=list)
    skipped: Dict[str, int] = field(default_factory=dict)
    metrics: Dict[str, Any] = field(default_factory=dict)

    def as_dict(self, include_trades: bool = False) -> Dict[str, Any]:
        out = {k: v for k, v in asdict(self).items() if k != "trades"}
        if include_trades:
            out["trades"] = [asdict(t) for t in self.trades]
        return out


def run_backtest(strategy: Strategy, bars: pd.DataFrame, *, costs: Optional[CostModel] = None,
                 filters: Optional[EntryFilters] = None, max_trades_per_day: int = 1,
                 max_bars_in_trade: Optional[int] = None, risk_pct: float = 0.5,
                 signals: Optional[List[Optional[Candidate]]] = None,
                 account: Optional[AccountModel] = None) -> BacktestResult:
    """Simulate ``strategy`` on ``bars`` (closed bars, UTC index, ascending)."""
    costs = costs or CostModel()
    filters = filters or EntryFilters()
    prepared = strategy.prepare(bars)
    period = timedelta(seconds=strategy.period_seconds)
    n = len(prepared)
    opens, highs, lows, closes = (prepared[c].to_numpy() for c in ("open", "high", "low", "close"))
    if "spread" in prepared:
        raw_spread = pd.to_numeric(prepared["spread"], errors="coerce")
        spreads = raw_spread.where(raw_spread > 0, costs.default_spread_points).fillna(costs.default_spread_points).tolist()
    else:
        spreads = [costs.default_spread_points] * n
    index = prepared.index

    result = BacktestResult(
        strategy=strategy.describe(),
        period={"start": index[0].isoformat() if n else None, "end": index[-1].isoformat() if n else None, "bars": n},
        costs=asdict(costs), filters=filters.as_dict(),
    )
    skipped: Dict[str, int] = {}
    trades_per_day: Dict[Any, int] = {}
    position: Optional[Dict[str, Any]] = None
    slip = costs.extra_slippage_points * costs.point
    balance = account.initial_balance if account else 0.0
    ruined_at: Optional[str] = None

    def close_position(k: int, price: float, reason: str) -> None:
        nonlocal position, balance, ruined_at
        pos = position
        direction = 1 if pos["direction"] == "BUY" else -1
        risk = abs(pos["entry"] - pos["stop"])
        gross_r = (price - pos["entry"]) * direction / risk
        volume_per_r = 1.0 / (risk * costs.contract_size)  # lots for 1 unit of money at risk
        commission_r = costs.commission_per_lot * volume_per_r
        trade = pos["trade"]
        trade.exit_time = index[k].isoformat()
        trade.exit_price = float(price)
        trade.exit_reason = reason
        trade.r_multiple = float(gross_r - commission_r)
        trade.bars_held = k - pos["entry_index"] + 1
        if account:
            volume = pos["volume"]
            trade.pnl = round((price - pos["entry"]) * direction * costs.contract_size * volume
                              - costs.commission_per_lot * volume, 2)
            balance = round(balance + trade.pnl, 2)
            trade.balance_after = balance
            if ruined_at is None and balance <= account.initial_balance * account.ruin_balance_pct / 100.0:
                ruined_at = index[k].isoformat()
        result.trades.append(trade)
        position = None

    start = max(1, strategy.warmup)
    for i in range(start, n):
        # 1) Manage the open position on bar i.
        if position is not None:
            spread_px = spreads[i] * costs.point
            if position["direction"] == "BUY":
                if opens[i] <= position["stop"]:
                    close_position(i, opens[i] - slip, "stop_gap")
                elif lows[i] <= position["stop"]:
                    close_position(i, position["stop"] - slip, "stop")
                elif highs[i] >= position["target"]:
                    close_position(i, position["target"], "target")
            else:
                ask_open, ask_high, ask_low = opens[i] + spread_px, highs[i] + spread_px, lows[i] + spread_px
                if ask_open >= position["stop"]:
                    close_position(i, ask_open + slip, "stop_gap")
                elif ask_high >= position["stop"]:
                    close_position(i, position["stop"] + slip, "stop")
                elif ask_low <= position["target"]:
                    close_position(i, position["target"], "target")
            if position is not None and max_bars_in_trade and i - position["entry_index"] + 1 >= max_bars_in_trade:
                exit_price = closes[i] if position["direction"] == "BUY" else closes[i] + spread_px
                close_position(i, exit_price, "time")

        # 2) Evaluate a new signal on the close of bar i; fill at the open of bar i + 1.
        if position is not None or i + 1 >= n or ruined_at is not None:
            continue
        candidate = signals[i] if signals is not None else strategy.evaluate_at(prepared, i)
        if candidate is None:
            continue
        close_time = index[i] + period
        reason = filters.check(close_time, spreads[i])
        day = close_time.normalize()
        if reason is None and trades_per_day.get(day, 0) >= max_trades_per_day:
            reason = "max trades per day"
        if reason is None:
            spread_px = spreads[i + 1] * costs.point
            fill = opens[i + 1] + spread_px + slip if candidate.direction == "BUY" else opens[i + 1] - slip
            ok = candidate.stop_loss < fill < candidate.take_profit if candidate.direction == "BUY" \
                else candidate.take_profit < fill < candidate.stop_loss
            if not ok:
                reason = "fill beyond stop or target"
        volume = 0.0
        if reason is None and account:
            loss_per_lot = abs(fill - candidate.stop_loss) * costs.contract_size + costs.commission_per_lot
            volume, reason = account.size(balance, loss_per_lot)
        if reason is not None:
            key = reason.split(" ")[0] if reason.startswith("spread") else reason
            skipped[key] = skipped.get(key, 0) + 1
            continue
        trades_per_day[day] = trades_per_day.get(day, 0) + 1
        position = {
            "direction": candidate.direction, "entry": fill, "stop": candidate.stop_loss,
            "target": candidate.take_profit, "entry_index": i + 1, "volume": volume,
            "trade": Trade(strategy_id=candidate.strategy_id, direction=candidate.direction,
                           signal_time=index[i].isoformat(), entry_time=index[i + 1].isoformat(),
                           entry_price=float(fill), stop_loss=candidate.stop_loss, take_profit=candidate.take_profit,
                           volume=volume),
        }
        if account:
            loss = abs(fill - candidate.stop_loss) * costs.contract_size * volume
            position["trade"].risk_pct_of_balance = round(loss / balance * 100.0, 2) if balance > 0 else 0.0
        # The fill bar itself can hit stop or target: re-run management for bar i + 1 on the next loop.

    if position is not None:
        last = n - 1
        price = closes[last] if position["direction"] == "BUY" else closes[last] + spreads[last] * costs.point
        close_position(last, price, "end_of_data")

    result.skipped = skipped
    result.metrics = compute_metrics(result.trades, risk_pct=risk_pct)
    if account:
        result.metrics["account"] = account_metrics(result.trades, account, ruined_at)
    return result


def account_metrics(trades: List[Trade], account: AccountModel, ruined_at: Optional[str]) -> Dict[str, Any]:
    """Money results of the simulated account (closed-trade balance)."""
    balance = peak = low = account.initial_balance
    max_dd = 0.0
    by_year: Dict[str, float] = {}
    for t in trades:
        balance = t.balance_after
        peak = max(peak, balance)
        low = min(low, balance)
        max_dd = max(max_dd, (peak - balance) / peak if peak > 0 else 0.0)
        by_year[t.entry_time[:4]] = round(by_year.get(t.entry_time[:4], 0.0) + t.pnl, 2)
    risks = sorted(t.risk_pct_of_balance for t in trades)
    return {
        "model": asdict(account),
        "initial_balance": account.initial_balance,
        "final_balance": round(balance, 2),
        "return_pct": round((balance / account.initial_balance - 1.0) * 100.0, 1),
        "lowest_balance": round(low, 2),
        "max_drawdown_pct": round(max_dd * 100.0, 1),
        "ruined": ruined_at is not None,
        "ruined_at": ruined_at,
        "trades": len(trades),
        "median_risk_pct_per_trade": risks[len(risks) // 2] if risks else None,
        "max_risk_pct_per_trade": risks[-1] if risks else None,
        "pnl_by_year": by_year,
        "note": "Closed-trade balance; margin, swaps and broker stop-out are not modelled.",
    }


def compute_metrics(trades: List[Trade], *, risk_pct: float = 0.5) -> Dict[str, Any]:
    rs = [t.r_multiple for t in trades]
    if not rs:
        return {"trades": 0, "note": "no trades"}
    wins = [r for r in rs if r > 0]
    losses = [r for r in rs if r <= 0]
    equity_r, peak, max_dd = 0.0, 0.0, 0.0
    streak = longest_losing = 0
    money, money_peak, money_dd = 1.0, 1.0, 0.0
    for r in rs:
        equity_r += r
        peak = max(peak, equity_r)
        max_dd = max(max_dd, peak - equity_r)
        streak = streak + 1 if r <= 0 else 0
        longest_losing = max(longest_losing, streak)
        money *= 1.0 + r * risk_pct / 100.0
        money_peak = max(money_peak, money)
        money_dd = max(money_dd, (money_peak - money) / money_peak)
    by_year: Dict[str, Dict[str, Any]] = {}
    for t in trades:
        year = t.entry_time[:4]
        bucket = by_year.setdefault(year, {"trades": 0, "total_r": 0.0})
        bucket["trades"] += 1
        bucket["total_r"] = round(bucket["total_r"] + t.r_multiple, 3)
    exits: Dict[str, int] = {}
    for t in trades:
        exits[t.exit_reason] = exits.get(t.exit_reason, 0) + 1
    gross_win, gross_loss = sum(wins), -sum(losses)
    return {
        "trades": len(rs),
        "win_rate": round(len(wins) / len(rs), 4),
        "expectancy_r": round(sum(rs) / len(rs), 4),
        "total_r": round(sum(rs), 3),
        "profit_factor": round(gross_win / gross_loss, 3) if gross_loss > 0 else None,
        "avg_win_r": round(sum(wins) / len(wins), 3) if wins else None,
        "avg_loss_r": round(sum(losses) / len(losses), 3) if losses else None,
        "max_drawdown_r": round(max_dd, 3),
        "longest_losing_streak": longest_losing,
        "risk_pct_per_trade": risk_pct,
        "return_pct_compounded": round((money - 1.0) * 100, 2),
        "max_drawdown_pct_compounded": round(money_dd * 100, 2),
        "exits": exits,
        "by_year": by_year,
    }


def random_baseline(strategy: Strategy, bars: pd.DataFrame, *, seeds: int = 20, **kwargs) -> Dict[str, Any]:
    """
    Same signal times and stop/target distances as the strategy, random direction.

    A strategy whose expectancy is not clearly above this baseline has no
    measured edge from its direction logic.
    """
    prepared = strategy.prepare(bars)
    base_signals = [strategy.evaluate_at(prepared, i) if i >= max(1, strategy.warmup) else None for i in range(len(prepared))]
    expectancies, totals = [], []
    for seed in range(seeds):
        rng = random.Random(seed)
        flipped: List[Optional[Candidate]] = []
        for c in base_signals:
            if c is None or rng.random() < 0.5:
                flipped.append(c)
                continue
            direction = "SELL" if c.direction == "BUY" else "BUY"
            stop = 2 * c.reference_price - c.stop_loss
            target = 2 * c.reference_price - c.take_profit
            flipped.append(Candidate(c.strategy_id, c.strategy_version, direction, c.bar_time, c.reference_price,
                                     stop, target, "random direction"))
        res = run_backtest(strategy, bars, signals=flipped, **kwargs)
        if res.metrics.get("trades"):
            expectancies.append(res.metrics["expectancy_r"])
            totals.append(res.metrics["total_r"])
    if not expectancies:
        return {"seeds": seeds, "note": "no trades"}
    expectancies.sort()
    return {
        "seeds": seeds,
        "expectancy_r_median": round(expectancies[len(expectancies) // 2], 4),
        "expectancy_r_min": round(expectancies[0], 4),
        "expectancy_r_max": round(expectancies[-1], 4),
        "total_r_median": round(sorted(totals)[len(totals) // 2], 3),
    }


def walk_forward(strategy: Strategy, bars: pd.DataFrame, *, folds: int = 4, **kwargs) -> List[Dict[str, Any]]:
    """
    Metrics on consecutive time slices (no parameter fitting).

    Each slice keeps ``strategy.warmup`` earlier bars for indicator warm-up;
    trades are only counted from the slice start. Stable results across
    slices matter more than one good total.
    """
    n = len(bars)
    if n == 0 or folds < 1:
        return []
    size = n // folds
    out = []
    for f in range(folds):
        start = f * size
        end = n if f == folds - 1 else (f + 1) * size
        lead = max(0, start - strategy.warmup)
        res = run_backtest(strategy, bars.iloc[lead:end], **kwargs)
        slice_start = bars.index[start]
        kept = [t for t in res.trades if pd.Timestamp(t.entry_time) >= slice_start]
        out.append({
            "fold": f + 1, "start": slice_start.isoformat(), "end": bars.index[end - 1].isoformat(),
            "metrics": compute_metrics(kept, risk_pct=kwargs.get("risk_pct", 0.5)),
        })
    return out
