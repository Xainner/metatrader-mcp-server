import pandas as pd
import pytest

from metatrader_automation.config import RunnerConfig
from metatrader_automation.filters import EntryFilters
from metatrader_automation.strategies import REGISTRY, AsianBreakout, build_strategy

from .helpers import random_walk_bars


@pytest.mark.parametrize("kind", sorted(REGISTRY))
def test_no_look_ahead(kind):
    """The signal at bar i is the same whether later bars exist or not."""
    strategy = build_strategy({"type": kind})
    freq = "1h" if strategy.timeframe == "H1" else "15min"
    bars = random_walk_bars(strategy.warmup + 600, freq=freq, seed=7, vol=3.0)
    full = strategy.prepare(bars)
    checked = 0
    for i in range(strategy.warmup, len(bars), 37):
        truncated = strategy.prepare(bars.iloc[: i + 1])
        a = strategy.evaluate_at(full, i)
        b = strategy.evaluate_at(truncated, len(truncated) - 1)
        assert (a is None) == (b is None)
        if a is not None:
            assert a.direction == b.direction
            assert a.stop_loss == pytest.approx(b.stop_loss)
            assert a.take_profit == pytest.approx(b.take_profit)
        checked += 1
    assert checked > 10


@pytest.mark.parametrize("kind", sorted(REGISTRY))
def test_signals_have_consistent_levels(kind):
    strategy = build_strategy({"type": kind})
    freq = "1h" if strategy.timeframe == "H1" else "15min"
    bars = random_walk_bars(strategy.warmup + 3000, freq=freq, seed=3, vol=3.0)
    prepared = strategy.prepare(bars)
    found = 0
    for i in range(strategy.warmup, len(prepared)):
        c = strategy.evaluate_at(prepared, i)
        if c is None:
            continue
        found += 1
        if c.direction == "BUY":
            assert c.stop_loss < c.reference_price < c.take_profit
        else:
            assert c.take_profit < c.reference_price < c.stop_loss
    assert found > 0, f"{kind} produced no signal on 3000 random bars"


def _asian_day(breakout_close: float):
    index = pd.date_range("2026-01-06 00:00", "2026-01-06 08:45", freq="15min", tz="UTC", name="time")
    rows = []
    for t in index:
        if t.hour < 7:
            rows.append((2005.0, 2010.0, 2000.0, 2005.0))
        else:
            rows.append((2005.0, 2008.0, 2003.0, 2006.0))
    rows[-1] = (2008.0, breakout_close + 0.5, 2007.0, breakout_close)
    o, h, l, c = zip(*rows)
    df = pd.DataFrame({"open": o, "high": h, "low": l, "close": c, "tick_volume": 1.0, "spread": 100.0}, index=index)
    # Warm-up history the day before with a similar ATR.
    prior = pd.date_range("2026-01-05 00:00", periods=96, freq="15min", tz="UTC", name="time")
    hist = pd.DataFrame({"open": 2005.0, "high": 2008.0, "low": 2002.0, "close": 2005.0, "tick_volume": 1.0, "spread": 100.0}, index=prior)
    return pd.concat([hist, df])


def test_asian_breakout_buy_levels():
    s = AsianBreakout()
    bars = _asian_day(2012.0)
    prepared = s.prepare(bars)
    c = s.evaluate_at(prepared, len(prepared) - 1)
    assert c is not None and c.direction == "BUY"
    assert c.stop_loss == pytest.approx(2005.0)            # middle of 2000-2010
    assert c.take_profit == pytest.approx(2012.0 + 2 * 7.0)  # reward_risk 2


def test_asian_breakout_no_signal_inside_range():
    s = AsianBreakout()
    prepared = s.prepare(_asian_day(2009.0))
    assert s.evaluate_at(prepared, len(prepared) - 1) is None


def test_unknown_parameter_rejected():
    with pytest.raises(ValueError):
        build_strategy({"type": "donchian_trend", "params": {"chanel": 10}})


def test_filters_block_rollover_and_friday():
    f = EntryFilters(max_spread_points=400)
    assert f.check(pd.Timestamp("2026-01-06 21:15", tz="UTC"), 100)
    assert f.check(pd.Timestamp("2026-01-09 19:30", tz="UTC"), 100)   # Friday
    assert f.check(pd.Timestamp("2026-01-06 10:00", tz="UTC"), 500)   # spread
    assert f.check(pd.Timestamp("2026-01-06 10:00", tz="UTC"), 300) is None


def test_config_never_enables_live_trading():
    with pytest.raises(ValueError):
        RunnerConfig.from_dict({"risk": {"core": {"allow_live_trading": True}}})
    cfg = RunnerConfig.from_dict({"risk": {"core": {"max_open_positions": 3}}})
    assert cfg.core_risk()["allow_live_trading"] is False
    assert cfg.core_risk()["require_stop_loss"] is True


def test_min_lot_cap_allows_demo_experiments_up_to_25_pct():
    RunnerConfig.from_dict({"strategies": [], "risk": {"min_lot_max_risk_pct": 22.0}})
    with pytest.raises(ValueError):
        RunnerConfig.from_dict({"strategies": [], "risk": {"min_lot_max_risk_pct": 30.0}})
