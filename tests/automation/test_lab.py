import json

import numpy as np
import pandas as pd
import pytest

from metatrader_automation.lab import Criteria, LabSettings, evaluate, run_lab, t_stat, write_reports
from metatrader_automation.strategies import KeltnerTrend, SessionMomentum, TimeSeriesMomentum

from .helpers import bars_from_ohlc, random_walk_bars


def _trend_bars(n, *, freq="4h", slope=1.0, start=2000.0, flat=0):
    """``flat`` sideways bars, then a steady trend."""
    closes = [start] * flat + [start + slope * (i + 1) for i in range(n - flat)]
    rows = [(c - slope / 2, max(c, c - slope / 2) + 0.5, min(c, c - slope / 2) - 0.5, c) for c in closes]
    return bars_from_ohlc(rows, start="2025-01-06 00:00", freq=freq)


def test_tsmom_buys_once_when_all_lookbacks_turn_up():
    s = TimeSeriesMomentum(lookbacks=[5, 10, 20], atr_period=5)
    bars = _trend_bars(80, flat=40)
    prepared = s.prepare(bars)
    signals = [s.evaluate_at(prepared, i) for i in range(len(prepared))]
    buys = [c for c in signals if c is not None]
    assert len(buys) == 1 and buys[0].direction == "BUY"
    c = buys[0]
    assert c.stop_loss < c.reference_price < c.take_profit
    assert (c.take_profit - c.reference_price) == pytest.approx(2 * (c.reference_price - c.stop_loss))


def test_keltner_trend_buys_breakout_in_uptrend():
    s = KeltnerTrend(band_ema=10, ema_trend=20, slope_bars=5, atr_period=5)
    rows = [(2000 + 0.2 * i, 2000.5 + 0.2 * i, 1999.5 + 0.2 * i, 2000 + 0.2 * i) for i in range(80)]
    last = rows[-1][3]
    rows.append((last, last + 12, last - 0.2, last + 11.5))          # strong expansion bar
    prepared = s.prepare(bars_from_ohlc(rows, freq="4h"))
    c = s.evaluate_at(prepared, len(prepared) - 1)
    assert c is not None and c.direction == "BUY"


def test_session_momentum_follows_strong_london_move():
    s = SessionMomentum(ema_trend=10, atr_period=5, min_move_atr=1.0)
    rows = [(2000.0, 2000.6, 1999.4, 2000.0)] * 48                   # two quiet days (00:00 start)
    price = 2000.0
    for hour in range(24):
        step = 3.0 if 7 <= hour < 13 else 0.0                          # London rallies 18 USD
        rows.append((price, price + step + 0.3, price - 0.3, price + step))
        price += step
    prepared = s.prepare(bars_from_ohlc(rows, start="2025-01-06 00:00", freq="1h"))
    hits = [(prepared.index[i], s.evaluate_at(prepared, i)) for i in range(len(prepared))]
    hits = [(t, c) for t, c in hits if c is not None]
    assert len(hits) == 1
    when, c = hits[0]
    assert when.hour == 13 and c.direction == "BUY" and c.details["move"] == pytest.approx(18.0)


def test_t_stat():
    assert t_stat([1.0, -1.0]) == 0.0
    assert t_stat([1.0]) is None
    assert t_stat([1.0, 2.0, 3.0]) == pytest.approx(3.46, abs=0.01)


def test_evaluate_reports_checks_and_balance_needed():
    bars = random_walk_bars(3000, freq="1h", seed=3, base=3000, vol=6)
    settings = LabSettings(criteria=Criteria(min_trades=5, baseline_seeds=3))
    r = evaluate({"type": "keltner_trend", "timeframe": "H1"}, bars, settings)
    assert r["verdict"] in ("aprobada", "edge sin cuenta", "rechazada")
    assert set(r["edge_checks"]) == {"trades", "expectancy_r", "profit_factor", "t_stat", "positive_folds",
                                     "beats_random", "recent"}
    assert set(r["account_checks"]) == {"not_ruined", "max_drawdown_pct", "trade_ratio", "final_balance"}
    if r["metrics"]["trades"]:
        need = r["balance_needed"]["min_lot_cap_pct"]["median"]
        assert need and need > 0


def test_verdict_requires_every_edge_check():
    bars = random_walk_bars(2000, freq="1h", seed=5, base=3000, vol=6)
    strict = LabSettings(criteria=Criteria(min_trades=10_000, baseline_seeds=2))
    assert evaluate({"type": "keltner_trend", "timeframe": "H1"}, bars, strict)["verdict"] == "rechazada"


def test_run_lab_writes_reports(tmp_path):
    bars = random_walk_bars(2500, freq="1h", seed=7, base=3000, vol=6)
    bars.to_csv(tmp_path / "h1.csv")
    plan = {"data": {"H1": "h1.csv"}, "candidates": [{"type": "keltner_trend", "timeframe": "H1"}, {"type": "tsmom"}]}
    settings = LabSettings(criteria=Criteria(baseline_seeds=2))
    results = run_lab(plan, settings, base_dir=str(tmp_path))
    assert [r["verdict"] for r in results][-1] == "sin datos"              # tsmom H4 has no data in this plan
    paths = write_reports(results, settings, str(tmp_path / "out"))
    assert "keltner_trend_h1" in open(paths["md"], encoding="utf-8").read()
    assert json.load(open(paths["json"], encoding="utf-8"))["meta"]["criteria"]["min_t_stat"] == 2.0


def test_orb_breakout_signals_first_close_beyond_range_once():
    from metatrader_automation.strategies import OpeningRangeBreakout

    s = OpeningRangeBreakout(range_minutes=15, entry_minutes=60, max_stop=8.0, min_stop=1.0)
    rows = [(2000.0, 2000.5, 1999.5, 2000.0)] * (7 * 12)             # 00:00-07:00 quiet M5 bars
    rows += [(2000.0, 2002.0, 1998.0, 2000.0)] * 3                     # 07:00-07:15 range 1998-2002
    rows += [(2000.0, 2001.0, 1999.0, 2000.5), (2000.5, 2003.5, 2000.4, 2003.0),   # first close above
             (2003.0, 2004.0, 2002.5, 2003.5)]                         # second close above: no signal
    prepared = s.prepare(bars_from_ohlc(rows, start="2025-01-06 00:00", freq="5min"))
    hits = [s.evaluate_at(prepared, i) for i in range(len(prepared))]
    hits = [c for c in hits if c is not None]
    assert len(hits) == 1 and hits[0].direction == "BUY"
    assert hits[0].stop_loss == pytest.approx(1998.0)
    assert hits[0].take_profit == pytest.approx(2003.0 + 1.5 * 5.0)


def test_max_stop_skips_signals_too_wide_for_the_account():
    from metatrader_automation.strategies import OpeningRangeBreakout

    s = OpeningRangeBreakout(range_minutes=15, entry_minutes=60, max_stop=3.0)
    rows = [(2000.0, 2000.5, 1999.5, 2000.0)] * (7 * 12)
    rows += [(2000.0, 2002.0, 1998.0, 2000.0)] * 3
    rows += [(2000.5, 2003.5, 2000.4, 2003.0)]                         # stop 5.0 > max_stop 3.0
    prepared = s.prepare(bars_from_ohlc(rows, start="2025-01-06 00:00", freq="5min"))
    assert all(s.evaluate_at(prepared, i) is None for i in range(len(prepared)))


def test_vwap_pullback_buys_dip_to_rising_vwap():
    from metatrader_automation.strategies import VwapPullback

    s = VwapPullback(slope_bars=3, swing_bars=3, atr_period=3, min_stop=None)
    rows = [(2000.0, 2000.3, 1999.7, 2000.0)] * (7 * 12)
    price = 2000.0
    for _ in range(12):                                                # session rally from 07:00
        rows.append((price, price + 1.2, price - 0.1, price + 1.0))
        price += 1.0
    prepared = s.prepare(bars_from_ohlc(rows, start="2025-01-06 00:00", freq="5min"))
    vwap = prepared["vwap"].iloc[-1]
    rows.append((price, price + 0.2, vwap - 0.3, price - 0.5))         # dips through VWAP, closes above
    prepared = s.prepare(bars_from_ohlc(rows, start="2025-01-06 00:00", freq="5min"))
    c = s.evaluate_at(prepared, len(prepared) - 1)
    assert c is not None and c.direction == "BUY" and c.stop_loss < vwap
