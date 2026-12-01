from datetime import datetime, timedelta, timezone

import pytest

from metatrader_automation.config import RunnerConfig
from metatrader_automation.filters import EntryFilters
from metatrader_automation.journal import Journal
from metatrader_automation.notify import Notifier, SshHeartbeat, TelegramClient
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


def _notifier(**kw):
    return Notifier(FakeTelegram(), start_thread=False, **kw)


@pytest.fixture
def journal(tmp_path):
    j = Journal(str(tmp_path / "journal.sqlite3"))
    yield j
    j.close()


def _runner(journal, broker, notifier, mode="shadow"):
    cfg = RunnerConfig.from_dict({"mode": mode, "strategies": []})
    cfg.filters = NO_FILTERS
    return Runner(cfg, broker, journal, strategies=[AlwaysBuy()], notifier=notifier)


def test_shadow_signal_is_announced(journal):
    bars = _bars()
    n = _notifier()
    _runner(journal, FakeBroker(bars), n).run_once(_now(bars))
    n.flush()
    assert len(n.client.texts) == 1
    text = n.client.texts[0]
    assert "Señal (sombra)" in text and "always_buy BUY" in text and "No se envió" in text


def test_sent_order_is_announced(journal):
    bars = _bars()
    n = _notifier()
    _runner(journal, FakeBroker(bars), n, mode="demo").run_once(_now(bars))
    n.flush()
    order = next(t for t in n.client.texts if "Orden done" in t)
    assert "always_buy:XAUUSDm" in order


def test_skips_are_grouped_without_numbers(journal):
    n = _notifier(skip_summary_seconds=0)
    for spread in (450, 520):
        n.decision({"strategy_id": "s", "direction": "BUY", "action": "skipped",
                    "reason": f"spread {spread} > max 400 points"}, None, mode="shadow")
    n.tick()
    n.flush()
    assert len(n.client.texts) == 1
    assert "spread # &gt; max # points ×2" in n.client.texts[0]


def test_errors_are_throttled():
    n = _notifier(error_repeat_seconds=900)
    n.error("MT5 disconnected")
    n.error("MT5 disconnected")
    n.flush()
    assert len(n.client.texts) == 1


def test_closed_deals_notified_once(journal):
    bars = _bars()
    broker = FakeBroker(bars)
    n = _notifier()
    runner = _runner(journal, broker, n)
    magic = strategy_magic("always_buy")
    broker.deal_list = [{"ticket": 10, "magic": magic, "entry": 1, "profit": -3.0, "commission": 0, "swap": 0,
                         "volume": 0.01, "price": 2000.0, "time": 1_700_000_000}]
    runner._report_closed(datetime.now(timezone.utc), {"balance": 97.0})   # first run: cursor only
    broker.deal_list.append({"ticket": 11, "magic": magic, "entry": 1, "profit": 6.5, "commission": -0.1, "swap": 0,
                             "volume": 0.01, "price": 2006.0, "time": 1_700_000_100})
    broker.deal_list.append({"ticket": 12, "magic": 0, "entry": 1, "profit": 99, "commission": 0, "swap": 0,
                             "volume": 1, "price": 1, "time": 1_700_000_100})          # manual: ignored
    runner._report_closed(datetime.now(timezone.utc), {"balance": 103.4})
    runner._report_closed(datetime.now(timezone.utc), {"balance": 103.4})
    n.flush()
    assert len(n.client.texts) == 1
    assert "Posición cerrada" in n.client.texts[0] and "+6.40" in n.client.texts[0]


def test_daily_summary_once(journal):
    bars = _bars()
    n = _notifier()
    runner = _runner(journal, FakeBroker(bars), n)
    today = datetime(2026, 1, 7, 0, 5, tzinfo=timezone.utc)
    journal.start_day("2026-01-06", 100.0)
    runner._daily_summary(today, {"balance": 101.0})
    runner._daily_summary(today, {"balance": 101.0})
    n.flush()
    assert len(n.client.texts) == 1
    assert "Resumen 2026-01-06" in n.client.texts[0] and "100.00" in n.client.texts[0]


def test_heartbeat_uses_ssh_with_stdin(monkeypatch):
    calls = []

    def fake_run(cmd, **kw):
        calls.append((cmd, kw["input"]))

    monkeypatch.setattr("metatrader_automation.notify.subprocess.run", fake_run)
    hb = SshHeartbeat("casa3090", "/home/u/aurum/state/heartbeat.json", interval_seconds=60)
    assert hb.send({"status": "running"})
    cmd, data = calls[0]
    assert cmd[0] == "ssh" and "BatchMode=yes" in cmd and cmd[-2] == "casa3090"
    assert "mv /home/u/aurum/state/heartbeat.json.tmp /home/u/aurum/state/heartbeat.json" in cmd[-1]
    assert b'"running"' in data
    assert not hb.due(hb._last + 10) and hb.due(hb._last + 61)


def test_client_rejects_bad_token():
    with pytest.raises(ValueError):
        TelegramClient("not-a-token")


def test_flush_waits_for_message_in_flight():
    """A message already taken by the worker must be delivered before flush returns."""
    import time as _time

    class SlowTelegram(FakeTelegram):
        def send(self, text):
            _time.sleep(0.5)
            super().send(text)

    n = Notifier(SlowTelegram(), start_thread=True)
    n.stopped("test")
    _time.sleep(0.05)          # the worker has dequeued it and is sending
    n.flush(timeout=5)
    assert len(n.client.texts) == 1


def test_skip_summary_shows_when_each_skip_happened_in_local_time(monkeypatch):
    import metatrader_automation.notify as N

    n = Notifier(FakeTelegram(), start_thread=False, skip_summary_seconds=0, utc_offset_hours=-6)
    skip_at = datetime(2026, 12, 1, 0, 39, 45, tzinfo=timezone.utc).timestamp()
    monkeypatch.setattr(N.time, "time", lambda: skip_at)
    n.decision({"strategy_id": "k", "direction": "SELL", "action": "skipped",
                "reason": "strategy already has 1 open position(s)"}, None, mode="demo")
    n.tick()
    n.flush()
    text = n.client.texts[0]
    assert "horas UTC-6" in text and "×1 · a las 18:39" in text
    assert n.clock(skip_at) == "18:39 (00:39 UTC)"
    assert Notifier(None, start_thread=False).clock(skip_at) == "00:39 UTC"
