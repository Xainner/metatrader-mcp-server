from typing import Optional

import pandas as pd
import pytest

from metatrader_automation.backtest import CostModel, compute_metrics, random_baseline, run_backtest, walk_forward
from metatrader_automation.filters import EntryFilters
from metatrader_automation.strategies import build_strategy
from metatrader_automation.strategies.base import Candidate, Strategy

from .helpers import bars_from_ohlc, random_walk_bars

NO_FILTERS = EntryFilters(blocked_hours=[], friday_cutoff_hour=None, monday_start_hour=None)


class OneShot(Strategy):
    """Signals once, on bar ``at``, with fixed levels."""

    strategy_id = "one_shot"
    timeframe = "M15"
    default_params = {"at": 1, "direction": "BUY", "stop": 99.0, "target": 103.0}

    @property
    def warmup(self) -> int:
        return 1

    def prepare(self, bars):
        return bars

    def evaluate_at(self, prepared, i) -> Optional[Candidate]:
        p = self.params
        if i != p["at"]:
            return None
        return self._candidate(prepared, i, p["direction"], p["stop"], p["target"], "test")


def _run(rows, spread_points=0.0, **params):
    bars = bars_from_ohlc(rows, spread=spread_points)
    return run_backtest(OneShot(**params), bars, costs=CostModel(point=0.01), filters=NO_FILTERS)


def test_buy_hits_target_after_spread():
    rows = [(100, 100.5, 99.5, 100), (100, 100.5, 99.5, 100), (100, 101, 99.8, 100.8), (101, 103.5, 100.9, 103)]
    res = _run(rows, spread_points=20)  # 0.20 price units
    t = res.trades[0]
    assert t.entry_price == pytest.approx(100.2)           # next open + spread
    assert t.exit_reason == "target"
    assert t.r_multiple == pytest.approx((103 - 100.2) / (100.2 - 99))


def test_stop_assumed_first_when_both_inside_bar():
    rows = [(100, 100.5, 99.5, 100), (100, 100.5, 99.5, 100), (100, 104, 98.5, 100)]
    res = _run(rows)
    assert res.trades[0].exit_reason == "stop"
    assert res.trades[0].r_multiple == pytest.approx(-1.0)


def test_gap_through_stop_fills_at_open():
    rows = [(100, 100.5, 99.5, 100), (100, 100.5, 99.8, 100), (98.0, 98.5, 97.5, 98)]
    res = _run(rows)
    assert res.trades[0].exit_reason == "stop_gap"
    assert res.trades[0].r_multiple == pytest.approx((98 - 100) / 1.0)


def test_sell_closes_at_ask():
    rows = [(100, 100.5, 99.5, 100), (100, 100.5, 99.5, 100), (100, 100.2, 96.5, 97)]
    res = _run(rows, spread_points=10, direction="SELL", stop=101.0, target=97.0)
    t = res.trades[0]
    assert t.entry_price == pytest.approx(100.0)           # SELL fills at bid
    assert t.exit_reason == "target"                       # ask low 96.6 <= 97
    assert t.r_multiple == pytest.approx(3.0)


def test_fill_beyond_target_is_skipped():
    rows = [(100, 100.5, 99.5, 100), (100, 100.5, 99.5, 100), (104, 104.5, 103.5, 104)]
    res = _run(rows)
    assert res.trades == []
    assert res.skipped == {"fill beyond stop or target": 1}


def test_metrics_drawdown_and_streak():
    from metatrader_automation.backtest import Trade

    trades = [Trade("s", "BUY", "", f"2026-01-0{i}", 0, 0, 0, r_multiple=r) for i, r in enumerate([2, -1, -1, -1, 2], 1)]
    m = compute_metrics(trades, risk_pct=1.0)
    assert m["trades"] == 5
    assert m["total_r"] == pytest.approx(1.0)
    assert m["max_drawdown_r"] == pytest.approx(3.0)
    assert m["longest_losing_streak"] == 3
    assert m["profit_factor"] == pytest.approx(4 / 3, rel=1e-3)


def test_real_strategy_runs_with_walk_forward_and_baseline():
    s = build_strategy({"type": "ema_pullback"})
    bars = random_walk_bars(s.warmup + 4000, seed=11, vol=2.5)
    kwargs = dict(costs=CostModel(), filters=EntryFilters(), max_trades_per_day=2)
    res = run_backtest(s, bars, **kwargs)
    assert res.metrics["trades"] > 0
    for t in res.trades:  # one position at a time
        assert t.exit_time >= t.entry_time
    entries = [pd.Timestamp(t.entry_time) for t in res.trades]
    exits = [pd.Timestamp(t.exit_time) for t in res.trades]
    assert all(e >= x for e, x in zip(entries[1:], exits[:-1]))
    folds = walk_forward(s, bars, folds=3, **kwargs)
    assert len(folds) == 3
    base = random_baseline(s, bars, seeds=3, **kwargs)
    assert base["seeds"] == 3


def test_account_model_sizing():
    from metatrader_automation.backtest import AccountModel

    acct = AccountModel(initial_balance=100, risk_pct=2.0, min_lot_max_risk_pct=6.0)
    assert acct.size(10_000, 1500.0) == (0.13, None)          # 200 / 1500 per lot
    assert acct.size(100, 500.0) == (0.01, None)              # min lot loses 5 <= 6
    vol, reason = acct.size(100, 1500.0)                       # min lot loses 15 > 6
    assert vol == 0 and reason == "minimum lot too risky"


def test_money_run_tracks_balance_and_skips_unaffordable():
    from metatrader_automation.backtest import AccountModel

    rows = [(100, 100.5, 99.5, 100), (100, 100.5, 99.5, 100), (100, 101, 99.8, 100.8), (101, 103.5, 100.9, 103)]
    bars = bars_from_ohlc(rows, spread=0)
    acct = AccountModel(initial_balance=100, risk_pct=2.0, min_lot_max_risk_pct=5.0)
    res = run_backtest(OneShot(), bars, costs=CostModel(point=0.01, default_spread_points=0), filters=NO_FILTERS, account=acct)
    t = res.trades[0]
    assert t.volume == 0.02                       # 2 USD at risk / (1.0 * 100 per lot)
    assert t.pnl == pytest.approx(6.0)            # +3.0 price * 100 * 0.02
    assert res.metrics["account"]["final_balance"] == pytest.approx(106.0)
    tiny = AccountModel(initial_balance=10, risk_pct=1.0, min_lot_max_risk_pct=5.0)  # min lot loses 1.0 = 10%
    res = run_backtest(OneShot(), bars, costs=CostModel(point=0.01, default_spread_points=0), filters=NO_FILTERS, account=tiny)
    assert res.trades == [] and res.skipped == {"minimum lot too risky": 1}
