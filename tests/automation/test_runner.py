from datetime import datetime, timedelta, timezone
from typing import Optional

import pandas as pd
import pytest

from metatrader_automation.config import RunnerConfig
from metatrader_automation.filters import EntryFilters
from metatrader_automation.journal import Journal
from metatrader_automation.runner import Runner
from metatrader_automation.strategies.base import Candidate, Strategy

from .helpers import FakeBroker, bars_from_ohlc

NO_FILTERS = EntryFilters(blocked_hours=[], friday_cutoff_hour=None, monday_start_hour=None)


class AlwaysBuy(Strategy):
    strategy_id = "always_buy"
    timeframe = "M15"
    default_params = {}

    @property
    def warmup(self) -> int:
        return 2

    def prepare(self, bars):
        return bars

    def evaluate_at(self, prepared, i) -> Optional[Candidate]:
        close = prepared["close"].iloc[i]
        return self._candidate(prepared, i, "BUY", close - 5, close + 10, "test signal")


def _bars(n=5):
    return bars_from_ohlc([(2000, 2001, 1999, 2000)] * n, start="2026-01-06 08:00")


def _now(bars):
    return (bars.index[-1].to_pydatetime() + timedelta(minutes=15, seconds=5))


@pytest.fixture
def journal(tmp_path):
    j = Journal(str(tmp_path / "journal.sqlite3"))
    yield j
    j.close()


def _runner(journal, broker, mode="shadow", **risk):
    cfg = RunnerConfig.from_dict({"mode": mode, "strategies": [], "risk": risk})
    cfg.filters = NO_FILTERS
    return Runner(cfg, broker, journal, strategies=[AlwaysBuy()])


def test_shadow_previews_but_never_sends(journal):
    bars = _bars()
    broker = FakeBroker(bars)
    out = _runner(journal, broker).run_once(_now(bars))
    assert out[0]["action"] == "shadow"
    assert broker.previews and broker.previews[0]["risk_amount"] == 50.0   # 0.5% of 10k
    assert broker.orders == []


def test_demo_sends_with_stable_request_id(journal):
    bars = _bars()
    broker = FakeBroker(bars)
    out = _runner(journal, broker, mode="demo").run_once(_now(bars))
    assert out[0]["action"] == "sent"
    order = broker.orders[0]
    assert order["request_id"] == "always_buy:XAUUSDm:20260106T0900:BUY"
    assert order["preview_id"] == "pv-1" and order["strategy_id"] == "always_buy"


def test_same_bar_is_evaluated_once(journal):
    bars = _bars()
    broker = FakeBroker(bars)
    runner = _runner(journal, broker, mode="demo")
    runner.run_once(_now(bars))
    assert runner.run_once(_now(bars)) == []
    assert len(broker.orders) == 1


def test_demo_refuses_real_account(journal):
    bars = _bars()
    broker = FakeBroker(bars, mode="real")
    with pytest.raises(RuntimeError, match="only sends orders on demo"):
        _runner(journal, broker, mode="demo").run_once(_now(bars))
    assert broker.orders == []


def test_existing_position_skips(journal):
    bars = _bars()
    broker = FakeBroker(bars)
    broker.positions["always_buy"] = [{"ticket": 1}]
    out = _runner(journal, broker, mode="demo").run_once(_now(bars))
    assert out[0]["action"] == "skipped" and "open position" in out[0]["reason"]
    assert broker.orders == []


def test_stale_signal_skipped(journal):
    bars = _bars()
    broker = FakeBroker(bars)
    late = (bars.index[-1].to_pydatetime() + timedelta(hours=1))
    out = _runner(journal, broker, mode="demo").run_once(late)
    assert out[0]["action"] == "skipped" and "stale" in out[0]["reason"]


def test_daily_loss_stop_halts_entries(journal):
    bars = _bars()
    broker = FakeBroker(bars, balance=10_000, equity=10_000)
    runner = _runner(journal, broker, mode="demo", daily_loss_stop_pct=2.0)
    now = _now(bars)
    journal.start_day(now.date().isoformat(), 10_000)
    broker.acct["equity"] = 9_750   # -2.5%
    out = runner.run_once(now)
    assert out[0]["action"] == "skipped" and "day halted" in out[0]["reason"]
    assert broker.orders == []


def test_max_trades_per_day(journal):
    bars = _bars(6)
    broker = FakeBroker(bars.iloc[:-1])
    runner = _runner(journal, broker, mode="demo", max_trades_per_day=1)
    runner.run_once(_now(bars.iloc[:-1]))  # previous bar
    broker.bars = bars
    out = runner.run_once(_now(bars))
    assert out[0]["action"] == "skipped" and "max trades" in out[0]["reason"]
    assert len(broker.orders) == 1


def test_price_ran_away_skipped(journal):
    bars = _bars()
    broker = FakeBroker(bars, bid=2004.0, ask=2004.2)  # stop at 1995: distance 9.2 > 1.5 x 5
    out = _runner(journal, broker, mode="demo").run_once(_now(bars))
    assert out[0]["action"] == "skipped" and "price moved" in out[0]["reason"]


def test_preview_rejection_is_journaled(journal):
    bars = _bars()
    broker = FakeBroker(bars)
    broker.preview_ready = False
    out = _runner(journal, broker, mode="demo").run_once(_now(bars))
    assert out[0]["action"] == "rejected"
    assert broker.orders == []
    actions = [d["action"] for d in journal.decisions()]
    assert actions == ["rejected", "signal"]


def test_netting_blocks_entry_when_symbol_has_any_position(journal):
    bars = _bars()
    broker = FakeBroker(bars, margin_mode="netting")
    broker.positions["other_strategy"] = [{"ticket": 9, "magic": 123}]
    out = _runner(journal, broker, mode="demo").run_once(_now(bars))
    assert out[0]["action"] == "skipped" and "netting account" in out[0]["reason"]
    assert broker.orders == []


def test_netting_without_positions_sends(journal):
    bars = _bars()
    broker = FakeBroker(bars, margin_mode="netting")
    out = _runner(journal, broker, mode="demo").run_once(_now(bars))
    assert out[0]["action"] == "sent"


def test_small_account_trades_min_lot_within_cap(journal):
    bars = _bars()
    broker = FakeBroker(bars, balance=100.0)
    broker.min_lot_loss = 5.0          # 5% of 100
    out = _runner(journal, broker, mode="demo", min_lot_max_risk_pct=6.0).run_once(_now(bars))
    assert out[0]["action"] == "sent"
    assert broker.orders[0]["volume"] == 0.01
    assert broker.previews[-1]["volume"] == 0.01 and "risk_amount" not in broker.previews[-1]


def test_small_account_skips_min_lot_above_cap(journal):
    bars = _bars()
    broker = FakeBroker(bars, balance=100.0)
    broker.min_lot_loss = 15.0         # 15% of 100
    out = _runner(journal, broker, mode="demo", min_lot_max_risk_pct=6.0).run_once(_now(bars))
    assert out[0]["action"] == "skipped" and "minimum lot 0.01 would lose 15.00" in out[0]["reason"]
    assert broker.orders == []


def test_small_account_without_cap_rejects(journal):
    bars = _bars()
    broker = FakeBroker(bars, balance=100.0)
    broker.min_lot_loss = 5.0
    out = _runner(journal, broker, mode="demo").run_once(_now(bars))
    assert out[0]["action"] == "rejected" and "minimum volume" in out[0]["reason"]


def test_demo_skips_when_algo_trading_is_off(journal):
    bars = _bars()
    broker = FakeBroker(bars)
    broker.acct["algo_trading"] = False
    out = _runner(journal, broker, mode="demo").run_once(_now(bars))
    assert out[0]["action"] == "skipped" and "Algo Trading" in out[0]["reason"]
    assert broker.orders == []


def test_stop_and_target_are_rounded_to_the_symbol_tick(journal):
    from metatrader_automation.runner import round_to_tick

    assert round_to_tick(3646.0087493072283, 0.001) == 3646.009
    assert round_to_tick(3657.36737214397, 0.001) == 3657.367
    assert round_to_tick(2000.26, 0.25) == 2000.25
    bars = bars_from_ohlc([(2000, 2001, 1999, 2000.1234)] * 5, start="2026-01-06 08:00")
    broker = FakeBroker(bars, bid=2000.1, ask=2000.3)
    broker.tick = 0.001
    _runner(journal, broker, mode="demo").run_once(_now(bars))
    sent = broker.orders[0]
    assert sent["stop_loss"] == 1995.123 and sent["take_profit"] == 2010.123
