from datetime import datetime, timezone

import pytest

from metatrader_automation.config import RunnerConfig
from metatrader_automation.filters import EntryFilters
from metatrader_automation.journal import Journal
from metatrader_automation.notify import Notifier
from metatrader_automation.runner import Runner
from metatrader_client.strategy import strategy_magic

from .helpers import FakeBroker
from .test_runner import AlwaysBuy, _bars, _now

NO_FILTERS = EntryFilters(blocked_hours=[], friday_cutoff_hour=None, monday_start_hour=None)


class FakeTelegram:
    def __init__(self):
        self.texts = []

    def send(self, text):
        self.texts.append(text)


@pytest.fixture
def journal(tmp_path):
    j = Journal(str(tmp_path / "journal.sqlite3"))
    yield j
    j.close()


def _runner(journal, broker, **cfg):
    config = RunnerConfig.from_dict({"strategies": [], **cfg})
    config.filters = NO_FILTERS
    n = Notifier(FakeTelegram(), start_thread=False)
    return Runner(config, broker, journal, strategies=[AlwaysBuy()], notifier=n), n


def test_round_tracks_balance_trades_and_ends_on_refill(journal):
    bars = _bars()
    broker = FakeBroker(bars, balance=100.0)
    runner, n = _runner(journal, broker, mode="demo")
    now = datetime.now(timezone.utc)
    broker.deal_list = [{"ticket": 1, "type": 2, "profit": 100.0, "magic": 0, "entry": 0, "time": 0}]  # initial deposit
    runner._rounds(now, broker.account())                       # first run: cursor + round 1
    assert journal.current_round()["start_balance"] == 100.0
    for bal in (120.0, 60.0, 80.0):
        runner._rounds(now, dict(broker.account(), balance=bal))
    magic = strategy_magic("always_buy")
    broker.deal_list += [{"ticket": 2, "magic": magic, "entry": 1, "type": 1, "position_id": 5, "price": 1990.0,
                          "volume": 0.01, "profit": -20.0, "commission": 0, "swap": 0, "reason": 4, "time": 0}]
    runner._report_closed(now, {"balance": 80.0})               # first run of the deal cursor: nothing counted
    broker.deal_list += [{"ticket": 3, "magic": magic, "entry": 1, "type": 1, "position_id": 6, "price": 2010.0,
                          "volume": 0.01, "profit": 15.0, "commission": 0, "swap": 0, "reason": 5, "time": 0}]
    runner._report_closed(now, {"balance": 95.0})
    runner._rounds(now, dict(broker.account(), balance=95.0))
    broker.deal_list.append({"ticket": 4, "type": 2, "profit": 5.0, "magic": 0, "entry": 0, "time": 0})  # refill to 100
    runner._rounds(now, dict(broker.account(), balance=100.0))
    first, second = journal.rounds()
    assert (first["start_balance"], first["end_balance"], first["end_reason"]) == (100.0, 95.0, "recarga")
    assert (first["peak_balance"], first["low_balance"], first["trades"], first["wins"]) == (120.0, 60.0, 1, 1)
    assert first["max_drawdown_pct"] == pytest.approx(50.0)
    assert second["ended_at"] is None and second["start_balance"] == 100.0
    n.flush()
    assert any("Ronda 1 terminada" in t and "100.00 → 95.00" in t for t in n.client.texts)
    assert sum("iniciada" in t for t in n.client.texts) == 2


def test_manual_end_round_starts_a_new_one_next_pass(journal):
    broker = FakeBroker(_bars(), balance=130.0)
    runner, _ = _runner(journal, broker, mode="demo")
    now = datetime.now(timezone.utc)
    runner._rounds(now, broker.account())
    done = runner.end_round("meta alcanzada")
    assert done["end_reason"] == "meta alcanzada" and journal.current_round() is None
    runner._rounds(now, broker.account())
    assert len(journal.rounds()) == 2


def test_shadow_paper_account_opens_and_closes_virtual_trades(journal):
    bars = _bars()
    broker = FakeBroker(bars, balance=10_000.0, bid=2000.0, ask=2000.2)
    runner, n = _runner(journal, broker, mode="shadow", paper={"start_balance": 100.0})
    runner.run_once(_now(bars))                                  # AlwaysBuy: SL 1995, TP 2010
    (pos,) = journal.paper_positions()
    assert pos["entry_price"] == 2000.2 and pos["volume"] == 0.05
    assert broker.orders == []
    broker.bid, broker.ask = 2010.1, 2010.3                       # target reached
    account = runner._paper_pass(broker.account())
    assert journal.paper_positions() == []
    assert account["balance"] == pytest.approx(100.0 + (2010.0 - 2000.2) * 100 * 0.05)
    assert broker.previews[0]["risk_amount"] == pytest.approx(round(100.0 * 0.5 / 100, 2))   # sized on the virtual balance
    n.flush()
    assert any("(virtual)" in t and "por TP" in t for t in n.client.texts)


def test_paper_requires_shadow_mode():
    with pytest.raises(ValueError):
        RunnerConfig.from_dict({"mode": "demo", "strategies": [], "paper": {"start_balance": 100}})


def test_quiet_notifier_skips_signal_messages_but_not_closes():
    n = Notifier(FakeTelegram(), start_thread=False, signal_messages=False)
    n.decision({"strategy_id": "s", "direction": "BUY", "action": "shadow", "result": {}},
               {"reference_price": 1.0, "stop_loss": 0.5, "take_profit": 2.0}, mode="shadow")
    n.filtered({"strategy_id": "s", "direction": "BUY", "reference_price": 1.0, "stop_loss": 0.5, "take_profit": 2.0},
               "stop 9.00 > max_stop 8.00 (account size)")
    n.closed({"profit": 3.0, "commission": 0, "swap": 0, "volume": 0.01, "price": 2.0, "time": 0}, "s (virtual)", 103.0)
    n.flush()
    assert len(n.client.texts) == 1 and "Posición cerrada" in n.client.texts[0]


def test_workbook_has_rounds_sheet(tmp_path, journal):
    from openpyxl import load_workbook

    from metatrader_automation.records import build_workbook

    journal.start_round(100.0)
    journal.round_balance(1, 70.0)
    journal.end_round(1, "recarga")
    journal.start_round(100.0)
    path = build_workbook(str(tmp_path / "w.xlsx"), trades=[], decisions=[], period="p", start_balance=100.0,
                          rounds=journal.rounds())
    ws = load_workbook(path)["Rondas"]
    assert ws.max_row == 3 and ws["N2"].value == "recarga" and ws["C3"].value == "en curso"
