import csv
import json
from datetime import datetime, timedelta, timezone

import pytest

pytest.importorskip("matplotlib")
pytest.importorskip("openpyxl")

from metatrader_automation import llm as L
from metatrader_automation.charts import render_equity_chart, render_trade_chart
from metatrader_automation.config import RunnerConfig
from metatrader_automation.filters import EntryFilters
from metatrader_automation.journal import Journal
from metatrader_automation.notify import Notifier
from metatrader_automation.records import Records, build_workbook
from metatrader_automation.runner import Runner
from metatrader_client.strategy import strategy_magic

from .helpers import FakeBroker, random_walk_bars
from .test_runner import AlwaysBuy, _bars, _now

NO_FILTERS = EntryFilters(blocked_hours=[], friday_cutoff_hour=None, monday_start_hour=None)
PNG = b"\x89PNG"


class FakeTelegram:
    def __init__(self):
        self.texts, self.photos, self.documents = [], [], []

    def send(self, text):
        self.texts.append(text)

    def send_photo(self, path, caption=""):
        self.photos.append((path, caption))

    def send_document(self, path, caption=""):
        self.documents.append((path, caption))


class FakeLLM:
    def __init__(self, reply):
        self.reply = reply
        self.calls = []

    def chat(self, system, user, *, scope, max_tokens=700):
        self.calls.append((scope, user))
        return self.reply


@pytest.fixture
def journal(tmp_path):
    j = Journal(str(tmp_path / "journal.sqlite3"))
    yield j
    j.close()


def _runner(journal, broker, tmp_path, *, mode="shadow", llm=None):
    cfg = RunnerConfig.from_dict({"mode": mode, "strategies": [], "reports": {"dir": str(tmp_path / "reports")},
                                  "llm": llm})
    cfg.filters = NO_FILTERS
    n = Notifier(FakeTelegram(), start_thread=False)
    return Runner(cfg, broker, journal, strategies=[AlwaysBuy()], notifier=n), n


# ---------------------------------------------------------------- charts and records
def test_trade_and_equity_charts_are_png(tmp_path):
    bars = random_walk_bars(120)
    bars["ema"] = bars["close"].ewm(span=20).mean()
    last = bars["close"].iloc[-1]
    path = render_trade_chart(bars, path=str(tmp_path / "t.png"), title="t", direction="BUY", entry=last,
                              stop_loss=last - 5, take_profit=last + 10, signal_time=bars.index[-10],
                              exit_price=last + 10, exit_time=bars.index[-1], overlays=("ema", "missing"))
    assert open(path, "rb").read(4) == PNG
    eq = render_equity_chart([(bars.index[0], 100.0), (bars.index[5], 104.0), (bars.index[9], 99.5)],
                             path=str(tmp_path / "e.png"), title="e")
    assert open(eq, "rb").read(4) == PNG


def test_records_append_and_workbook(tmp_path):
    from openpyxl import load_workbook

    rec = Records(str(tmp_path))
    rec.trade({"close_time_utc": "2026-01-06 10:00:00", "strategy_id": "a", "net": 4.0, "r_multiple": 2.0, "balance_after": 104})
    rec.trade({"close_time_utc": "2026-01-07 10:00:00", "strategy_id": "a", "net": -2.0, "r_multiple": -1.0, "balance_after": 102})
    rec.decision({"time_utc": "2026-01-06 09:00:00", "strategy_id": "a", "action": "sent"})
    rows = rec.read_trades()
    assert [r["net"] for r in rows] == ["4.0", "-2.0"]
    with open(rec.trades_csv, encoding="utf-8-sig") as fh:
        assert sum(1 for line in fh if line.startswith("close_time_utc")) == 1
    path = build_workbook(str(tmp_path / "w.xlsx"), trades=rows, decisions=[{"action": "sent"}], period="p", start_balance=100.0)
    wb = load_workbook(path)
    assert wb.sheetnames == ["Resumen", "Operaciones", "Decisiones", "Saldo"]
    assert wb["Operaciones"].max_row == 3


# ---------------------------------------------------------------- LLM
def test_unknown_numbers_only_accepts_facts():
    facts = {"neto": 12.345, "saldo": 100, "fecha": "2026-01-06"}
    assert L.unknown_numbers("Ganó 12.35 USD con saldo 100 el 2026-01-06, 2 estrategias", facts) == []
    assert L.unknown_numbers("Ganó 15.2 USD", facts) == ["15.2"]


def test_narrate_discards_invented_figures():
    facts = {"neto": 4.5}
    text, bad = L.narrate(FakeLLM("Resultado 4.5 USD."), facts, kind="daily")
    assert text == "Resultado 4.5 USD." and bad == []
    text, bad = L.narrate(FakeLLM("Resultado 9.9 USD."), facts, kind="daily")
    assert text is None and bad == ["9.9"]


class SequenceLLM:
    def __init__(self, replies):
        self.replies = list(replies)
        self.last_finish = None
        self.calls = 0

    def chat(self, system, user, *, scope, max_tokens=700):
        self.calls += 1
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        self.last_finish = reply[1]
        return reply[0]


@pytest.mark.parametrize("first", [("", "stop"), ("Donchian descartó sus 4 señales,", "stop"),
                                   ("Texto completo.", "length"), RuntimeError("LLM HTTP 429: slow down")])
def test_narrate_retries_incomplete_or_failed_answers(first):
    client = SequenceLLM([first, ("Semana sin actividad.", "stop")])
    text, bad = L.narrate(client, {}, kind="weekly", retry_wait=0)
    assert text == "Semana sin actividad." and client.calls == 2


def test_narrate_gives_up_after_two_incomplete_answers():
    client = SequenceLLM([("", "stop"), ("cortado a la mitad", "stop")])
    assert L.narrate(client, {}, kind="weekly", retry_wait=0) == (None, [])


def test_llm_client_sends_session_header(monkeypatch):
    seen = {}

    class Resp:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return json.dumps({"choices": [{"message": {"content": " hola "}}]}).encode()

    def fake_urlopen(req, timeout):
        seen.update({k.lower(): v for k, v in req.header_items()})
        seen["url"] = req.full_url
        return Resp()

    monkeypatch.setattr(L.urllib.request, "urlopen", fake_urlopen)
    client = L.LLMClient("k", "https://example.invalid/v1/", "glm-5.3-flash")
    assert client.chat("s", "u", scope="report daily") == "hola"
    assert seen["x-opencode-session"] == "ses_aurum_sentinel_report_daily"
    assert seen["user-agent"].startswith("aurum-sentinel")
    assert seen["url"] == "https://example.invalid/v1/chat/completions"


# ---------------------------------------------------------------- notifier media
def test_media_falls_back_to_caption_when_build_fails():
    n = Notifier(FakeTelegram(), start_thread=False)

    def broken():
        raise RuntimeError("no bars")
    n.post_media("photo", "caption only", broken)
    n.flush()
    assert n.client.texts == ["caption only"] and n.client.photos == []


# ---------------------------------------------------------------- runner integration
def test_shadow_signal_writes_csv_and_sends_chart(journal, tmp_path):
    bars = _bars()
    runner, n = _runner(journal, FakeBroker(bars), tmp_path)
    runner.run_once(_now(bars))
    n.flush()
    assert len(n.client.photos) == 1
    path, caption = n.client.photos[0]
    assert open(path, "rb").read(4) == PNG and "Señal (sombra)" in caption
    with open(runner.records.decisions_csv, encoding="utf-8-sig") as fh:
        rows = list(csv.DictReader(fh))
    assert [r["action"] for r in rows] == ["shadow"] and rows[0]["volume"] == "0.05"


def test_closed_trade_row_has_r_multiple_and_chart(journal, tmp_path):
    bars = _bars()
    broker = FakeBroker(bars)
    runner, n = _runner(journal, broker, tmp_path, mode="demo")
    runner.run_once(_now(bars))                       # sends; FakeBroker answers position_id 77
    magic = strategy_magic("always_buy")
    t0 = int(bars.index[-1].timestamp())
    broker.deal_list = [{"ticket": 1, "magic": magic, "entry": 0, "type": 0, "position_id": 77, "price": 2000.2,
                         "volume": 0.05, "profit": 0, "commission": -0.2, "swap": 0, "time": t0}]
    runner._report_closed(datetime.now(timezone.utc), {"balance": 100.0})     # first run: cursor only
    broker.deal_list.append({"ticket": 2, "magic": magic, "entry": 1, "type": 1, "position_id": 77, "price": 2010.0,
                             "volume": 0.05, "profit": 49.0, "commission": -0.2, "swap": 0, "reason": 5, "time": t0 + 900})
    runner._report_closed(datetime.now(timezone.utc), {"balance": 148.6})
    n.flush()
    rows = runner.records.read_trades()
    assert len(rows) == 1
    row = rows[0]
    assert row["exit_reason"] == "TP" and row["direction"] == "BUY" and row["stop_loss"] == "1995.0"
    assert float(row["r_multiple"]) == pytest.approx(round((2010.0 - 2000.2) / 5.2, 2))
    assert float(row["net"]) == pytest.approx(48.6)
    closed = [c for _, c in n.client.photos if "Posición cerrada" in c]
    assert closed and "por TP" in closed[0] and "R)" in closed[0]


def test_daily_summary_adds_checked_llm_narrative(journal, tmp_path):
    bars = _bars()
    runner, n = _runner(journal, FakeBroker(bars), tmp_path, llm={"secrets_file": "unused"})
    runner._llm = FakeLLM("Día tranquilo: 1 señal en sombra, saldo 101.")
    runner.run_once(_now(bars))                       # one shadow decision on 2026-01-06
    today = datetime.now(timezone.utc)               # decisions are journaled at wall-clock time
    journal.start_day(today.date().isoformat(), 100.0)
    runner._daily_summary(today + timedelta(days=1), {"balance": 101.0})
    n.flush()
    assert any("Análisis diario" in t and "saldo 101" in t for t in n.client.texts)
    assert runner._llm.calls[0][0] == "report_daily"


def test_daily_llm_narrative_with_invented_number_is_dropped(journal, tmp_path):
    bars = _bars()
    runner, n = _runner(journal, FakeBroker(bars), tmp_path, llm={"secrets_file": "unused"})
    runner._llm = FakeLLM("Ganancia de 37.21 USD.")
    runner.run_once(_now(bars))
    today = datetime.now(timezone.utc)               # decisions are journaled at wall-clock time
    journal.start_day(today.date().isoformat(), 100.0)
    runner._daily_summary(today + timedelta(days=1), {"balance": 101.0})
    n.flush()
    assert runner._llm.calls and not any("Análisis" in t for t in n.client.texts)


def test_weekly_report_sends_workbook_once(journal, tmp_path):
    bars = _bars()
    runner, n = _runner(journal, FakeBroker(bars), tmp_path)
    monday = datetime(2026, 1, 12, 0, 5, tzinfo=timezone.utc)
    runner._weekly_report(datetime(2026, 1, 5, 0, 5, tzinfo=timezone.utc), {"balance": 100.0})  # first run: cursor
    for day, bal in (("06", 104.0), ("08", 101.0)):
        runner.records.trade({"close_time_utc": f"2026-01-{day} 10:00:00", "strategy_id": "always_buy",
                              "net": bal - 100, "balance_after": bal})
    runner._weekly_report(monday, {"balance": 101.0})
    runner._weekly_report(monday, {"balance": 101.0})
    n.flush()
    assert len(n.client.documents) == 1
    path, caption = n.client.documents[0]
    assert path.endswith("semana_2026-W02.xlsx") and "2 operaciones" in caption
    assert any(c.startswith("📈 Saldo") for _, c in n.client.photos)


def test_period_facts_state_zero_totals_and_prompt_hides_format(journal, tmp_path):
    bars = _bars()
    runner, _ = _runner(journal, FakeBroker(bars), tmp_path)
    now = datetime.now(timezone.utc)
    facts = runner._period_facts(now - timedelta(days=7), now)
    assert facts["totales"] == {"decisiones": 0, "senales": 0, "ordenes_enviadas": 0,
                                "operaciones_cerradas": 0, "neto_estrategias": 0.0}
    assert facts["estrategias_activas"] == ["always_buy"] and facts["por_estrategia"] == {}
    fake = FakeLLM("Sin actividad.")
    L.narrate(fake, facts, kind="weekly")
    assert "JSON" not in fake.calls[0][1] and "semanal" in fake.calls[0][1]
    assert "no que falten datos" in L.SYSTEM_PROMPT


class WideStopBuy(AlwaysBuy):
    strategy_id = "wide_stop"
    default_params = {"max_stop": 3.0, "min_stop": None}


def test_signal_dropped_by_max_stop_is_journaled_and_announced(journal, tmp_path):
    bars = _bars()
    cfg = RunnerConfig.from_dict({"mode": "demo", "strategies": [], "reports": {"dir": str(tmp_path / "reports")}})
    cfg.filters = NO_FILTERS
    n = Notifier(FakeTelegram(), start_thread=False)
    broker = FakeBroker(bars)
    runner = Runner(cfg, broker, journal, strategies=[WideStopBuy()], notifier=n)
    decisions = runner.run_once(_now(bars))                    # AlwaysBuy stop is 5 USD > max_stop 3
    assert decisions[0]["action"] == "skipped" and decisions[0]["reason"].startswith("stop 5.00 > max_stop 3.00")
    assert broker.orders == [] and broker.previews == []
    n.flush()
    path, caption = n.client.photos[0]
    assert "Señal descartada" in caption and "Stop pedido 5.00 USD" in caption and "tope 3.00" in caption
    with open(runner.records.decisions_csv, encoding="utf-8-sig") as fh:
        assert list(csv.DictReader(fh))[0]["action"] == "skipped"
    assert runner.run_once(_now(bars)) == []                   # same bar: not reported twice
