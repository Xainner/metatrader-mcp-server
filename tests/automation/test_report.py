from datetime import datetime, timedelta, timezone

from metatrader_automation.journal import Journal
from metatrader_automation.report import journal_report, summarize_deals
from metatrader_client.strategy import strategy_magic


def test_summarize_deals_by_magic():
    magic = strategy_magic("ema_pullback")
    deals = [
        {"magic": magic, "entry": 0, "profit": 0.0, "commission": -0.5, "swap": 0.0},
        {"magic": magic, "entry": 1, "profit": 30.0, "commission": -0.5, "swap": -1.0},
        {"magic": magic, "entry": 0, "profit": 0.0, "commission": 0.0, "swap": 0.0},
        {"magic": magic, "entry": 1, "profit": -15.0, "commission": 0.0, "swap": 0.0},
        {"magic": 0, "entry": 1, "profit": 999.0, "commission": 0.0, "swap": 0.0},  # manual trade, ignored
    ]
    out = summarize_deals(deals, ["ema_pullback"])["ema_pullback"]
    assert out["entries"] == 2 and out["closed"] == 2
    assert out["wins"] == 1 and out["losses"] == 1
    assert out["net_profit"] == 13.0
    assert summarize_deals(None, ["x"]) == {"error": "deal history could not be read"}


def test_journal_report(tmp_path):
    path = str(tmp_path / "j.sqlite3")
    j = Journal(path)
    j.record(mode="shadow", strategy_id="asian_breakout", symbol="XAUUSDm", bar_time="t", action="signal", direction="BUY")
    j.record(mode="shadow", strategy_id="asian_breakout", symbol="XAUUSDm", bar_time="t", action="skipped",
             direction="BUY", reason="spread 500 > max 400 points")
    j.set_last_bar("asian_breakout", "XAUUSDm", "2026-01-06T08:45:00+00:00")
    j.close()
    report = journal_report(path, [], datetime.now(timezone.utc) - timedelta(days=1))
    data = report["data"]
    assert data["strategies"] == ["asian_breakout"]
    assert data["decisions"]["asian_breakout"]["actions"] == {"signal": 1, "skipped": 1}
    assert data["decisions"]["asian_breakout"]["skip_reasons"] == {"spread 500 > max 400 points": 1}
    assert data["last_bars"]["asian_breakout"] == "2026-01-06T08:45:00+00:00"
