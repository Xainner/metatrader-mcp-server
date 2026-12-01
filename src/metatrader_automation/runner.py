"""
Strategy runner: evaluates each strategy once per closed bar and, in demo
mode, opens the resulting market orders through ``metatrader_client``.

Modes:

- ``shadow``: everything up to ``preview_order`` (sizing, order_check, risk
  guard) and the journal; nothing is sent.
- ``demo``: sends with a stable ``request_id`` per (strategy, symbol, bar,
  direction), so a restart that evaluates the same bar again is answered
  with the stored result instead of a second order. Refuses to send unless
  the connected account reports itself as demo, whatever the configuration.

The broker keeps the stop loss and take profit. The runner does not manage
open positions further (no trailing or partial exits), matching the
backtester.

Reporting (charts, CSV/xlsx records, LLM narratives) happens after the
trading decisions of a pass. Rendering and network calls run in the
notifier's background thread; a reporting failure never blocks an order.
"""

import dataclasses
import logging
import re
import time
from decimal import Decimal
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import pandas as pd

from metatrader_client.strategy import strategy_magic

from . import journal as J
from .broker import Broker
from .config import RunnerConfig
from .journal import Journal
from .news import NewsFilter
from .notify import NullNotifier, Notifier, esc
from .records import DEAL_REASONS, Records, utc_iso
from .strategies import Candidate, Strategy

DEAL_EXIT_ENTRIES = (1, 2, 3)   # DEAL_ENTRY_OUT, INOUT, OUT_BY
DEAL_TYPE_BALANCE = 2           # deposit or withdrawal (a demo refill)


def round_to_tick(price: float, tick: Optional[float]) -> float:
    """Nearest multiple of ``tick`` (the broker rejects stops with more precision than the symbol)."""
    if not tick:
        return price
    digits = max(0, -Decimal(repr(tick)).normalize().as_tuple().exponent)
    return round(round(price / tick) * tick, digits)

logger = logging.getLogger(__name__)


def _summary(result: Dict[str, Any]) -> Dict[str, Any]:
    """Keep the fields of an order/preview result worth journaling."""
    if not isinstance(result, dict):
        return {"raw": str(result)}
    keep = ("error", "message", "status", "retcode", "verification", "request_id", "request_state",
            "replayed", "position_id", "protection", "warning")
    out = {k: result.get(k) for k in keep if k in result}
    data = result.get("data")
    if isinstance(data, dict):
        out["data"] = {k: data.get(k) for k in ("ready", "problems", "volume", "entry_price", "loss_at_stop",
                                                "profit_at_target", "reward_risk", "risk_check", "currency") if k in data}
    return out


class Runner:
    def __init__(self, config: RunnerConfig, broker: Broker, journal: Journal,
                 strategies: Optional[List[Strategy]] = None, notifier: Optional[Notifier] = None):
        self.cfg = config
        self.broker = broker
        self.journal = journal
        self.strategies = strategies if strategies is not None else config.build_strategies()
        self.notifier = notifier or NullNotifier()
        self.last_account: Optional[Dict[str, Any]] = None
        self.last_pass_at: Optional[float] = None
        self.failures = 0
        rep = config.reports or {}
        self.reports_dir = Path(rep.get("dir", "reports")) if config.reports is not None else None
        self.charts = bool(self.reports_dir and rep.get("charts", True))
        self.records = Records(str(self.reports_dir)) if self.reports_dir and rep.get("csv", True) else None
        self.weekly_xlsx = bool(self.reports_dir and rep.get("weekly_xlsx", True))
        self.llm_settings = config.llm
        self._llm = None
        self._prepared: Dict[str, Any] = {}   # strategy_id -> prepared bars of the current evaluation
        self.news = NewsFilter.from_dict(config.news)
        self.paper = config.paper

    # ------------------------------------------------------------------
    def run_once(self, now: Optional[datetime] = None) -> List[Dict[str, Any]]:
        """One pass over every strategy. Returns the decisions taken in this pass."""
        now = now or datetime.now(timezone.utc)
        account = self.broker.account()
        if self.cfg.mode == "demo" and account.get("mode") != "demo":
            raise RuntimeError(f"account mode is {account.get('mode')!r}: the runner only sends orders on demo accounts")
        if self.paper is not None:
            account = self._paper_pass(account)
        self.last_account = account
        if self.cfg.mode == "demo":
            try:
                self._rounds(now, account)
            except Exception:  # bookkeeping must never stop trading
                logger.exception("round tracking failed")
        if self.cfg.mode == "demo" and account.get("algo_trading") is False:
            self.notifier.error("Algo Trading está desactivado en MT5: el runner no puede enviar órdenes. "
                                "Actívalo con el botón Algo Trading del terminal.")
        day = now.date().isoformat()
        self.journal.start_day(day, account["balance"])
        state = self.journal.day(day)
        if not state["halted"] and state["start_balance"]:
            drop_pct = (state["start_balance"] - account["equity"]) / state["start_balance"] * 100
            if drop_pct >= self.cfg.risk.daily_loss_stop_pct:
                reason = f"equity {drop_pct:.2f}% below day start (stop {self.cfg.risk.daily_loss_stop_pct}%)"
                self.journal.halt_day(day, reason)
                logger.warning("daily loss stop: %s", reason)
                self.notifier.halted(reason)
                state = self.journal.day(day)

        self._news_pass(now)
        decisions = []
        for strategy in self.strategies:
            try:
                decision = self._evaluate(strategy, now, account, state)
            except Exception as exc:  # one strategy failing must not stop the others
                logger.exception("strategy %s failed", strategy.strategy_id)
                decision = {"strategy_id": strategy.strategy_id, "action": J.ERROR, "reason": str(exc)}
            if decision:
                decisions.append(decision)
        for step in (self._report_closed, self._daily_summary, self._weekly_report):
            try:
                step(now, account)
            except Exception:  # reporting must never stop trading
                logger.exception("%s failed", step.__name__)
        self.last_pass_at = time.time()
        return decisions

    # ------------------------------------------------------------------ rounds
    def _rounds(self, now: datetime, account: Dict[str, Any]) -> None:
        """Track attempts from the same starting balance: a deposit or withdrawal ends the round."""
        balance = float(account["balance"])
        current = self.journal.current_round()
        deals = self.broker.deals(now - timedelta(days=3)) or []
        ops = [d for d in deals if int(d.get("type", -1)) == DEAL_TYPE_BALANCE]
        last = self.journal.get("last_balance_deal_ticket")
        newest = max((int(d.get("ticket", 0)) for d in ops), default=0)
        if last is None:
            self.journal.put("last_balance_deal_ticket", str(newest))
        else:
            fresh = [d for d in ops if int(d.get("ticket", 0)) > int(last)]
            if fresh:
                self.journal.put("last_balance_deal_ticket", str(newest))
                if current is not None:
                    amount = sum(float(d.get("profit", 0) or 0) for d in fresh)
                    self.end_round("recarga" if amount > 0 else "retiro", note=f"{amount:+.2f} USD")
                    current = None
        if current is None:
            current = self.journal.start_round(balance)
            self.notifier.post(f"🔄 <b>Ronda {current['id']} iniciada</b> · saldo {balance:.2f} USD\n"
                               f"Estrategias: {', '.join(esc(s.strategy_id) for s in self.strategies)}")
            return
        self.journal.round_balance(current["id"], balance)

    def end_round(self, reason: str, note: str = "") -> Optional[Dict[str, Any]]:
        """Close the open round and announce it; the next pass starts a new one with the then balance."""
        current = self.journal.current_round()
        if current is None:
            return None
        done = self.journal.end_round(current["id"], reason)
        days = (done["ended_at"] - done["started_at"]) / 86400
        change = done["end_balance"] - done["start_balance"]
        pct = change / done["start_balance"] * 100 if done["start_balance"] else 0.0
        self.notifier.post(
            f"🏁 <b>Ronda {done['id']} terminada</b> ({esc(reason)}{' ' + esc(note) if note else ''})\n"
            f"{done['start_balance']:.2f} → {done['end_balance']:.2f} USD ({change:+.2f}, {pct:+.1f}%) en {days:.1f} días\n"
            f"{done['trades']} operaciones, {done['wins']} ganadas · máx {done['peak_balance']:.2f} · "
            f"mín {done['low_balance']:.2f} · drawdown máx {done['max_drawdown_pct']:.1f}%")
        return done

    # ------------------------------------------------------------------ paper trading (shadow)
    def _paper_start(self) -> float:
        return float((self.paper or {}).get("start_balance", 100.0))

    def _paper_pass(self, account: Dict[str, Any]) -> Dict[str, Any]:
        """Close virtual positions whose stop or target the live quote reached; return the virtual account."""
        contract = float(self.paper.get("contract_size", 100.0))
        balance = float(self.journal.get("paper_balance") or self._paper_start())
        positions = self.journal.paper_positions()
        quote = self.broker.quote(self.cfg.symbol) if positions else None
        unrealized = 0.0
        for p in positions:
            buy = p["direction"] == "BUY"
            price = quote["bid"] if buy else quote["ask"]          # a BUY closes at the bid, a SELL at the ask
            hit = None
            if buy and price <= p["stop_loss"] or not buy and price >= p["stop_loss"]:
                hit = ("SL", p["stop_loss"])
            elif buy and price >= p["take_profit"] or not buy and price <= p["take_profit"]:
                hit = ("TP", p["take_profit"])
            sign = 1 if buy else -1
            if hit is None:
                unrealized += sign * (price - p["entry_price"]) * contract * p["volume"]
                continue
            reason, level = hit
            pnl = round(sign * (level - p["entry_price"]) * contract * p["volume"], 2)
            balance = round(balance + pnl, 2)
            self.journal.close_paper(p["id"], exit_price=level, reason=reason, pnl=pnl)
            self.journal.put("paper_balance", str(balance))
            r = abs(p["entry_price"] - p["stop_loss"])
            r_multiple = round(sign * (level - p["entry_price"]) / r, 2) if r else None
            deal = {"profit": pnl, "commission": 0, "swap": 0, "volume": p["volume"], "price": level, "time": time.time()}
            self.notifier.closed(deal, f"{p['strategy_id']} (virtual)", balance, r_multiple=r_multiple, reason=reason)
        return dict(account, balance=balance, equity=round(balance + unrealized, 2), real_balance=account.get("balance"))

    # ------------------------------------------------------------------ news
    def _news_pass(self, now: datetime) -> None:
        """Refresh the calendar (cached, at most hourly) and announce upcoming high-impact events once."""
        if self.news is None:
            return
        try:
            self.news.refresh()
        except Exception:
            logger.exception("news calendar refresh failed")
        if not self.news.available:
            action = "sin entradas" if self.news.on_missing == "block" else "se sigue operando sin filtro"
            self.notifier.error(f"Calendario de noticias no disponible ({self.news.last_error}); {action}.")
            return
        for event in self.news.upcoming(now, self.news.announce_minutes):
            key = f"news_notice:{event.time:%Y%m%dT%H%M}:{event.title}"
            if self.journal.get(key):
                continue
            start = event.time - timedelta(minutes=self.news.before_minutes)
            end = event.time + timedelta(minutes=self.news.after_minutes)
            self.notifier.post(f"📰 <b>Noticia de alto impacto</b> · {esc(event.title)} ({esc(event.country)}) "
                               f"a las {event.time:%H:%M} UTC\nSin entradas nuevas de {start:%H:%M} a {end:%H:%M} UTC. "
                               f"Las posiciones abiertas mantienen su SL/TP.")
            self.journal.put(key, "1")

    # ------------------------------------------------------------------ reporting
    def _magics(self) -> Dict[int, str]:
        return {strategy_magic(s.strategy_id): s.strategy_id for s in self.strategies}

    def _report_closed(self, now: datetime, account: Dict[str, Any]) -> None:
        """Notify each closing deal of a runner strategy once (persistent cursor by deal ticket)."""
        deals = self.broker.deals(now - timedelta(days=3))
        if deals is None:
            return
        magics = self._magics()
        last = self.journal.get("last_closed_deal_ticket")
        tickets = [int(d.get("ticket", 0)) for d in deals]
        if last is None:  # first run: start from the current history without notifying old deals
            self.journal.put("last_closed_deal_ticket", str(max(tickets, default=0)))
            return
        last_ticket = int(last)
        for d in sorted(deals, key=lambda x: int(x.get("ticket", 0))):
            ticket = int(d.get("ticket", 0))
            if ticket <= last_ticket:
                continue
            sid = magics.get(int(d.get("magic", 0) or 0))
            if sid and int(d.get("entry", -1)) in DEAL_EXIT_ENTRIES:
                self._closed_trade(d, sid, deals, account)
            last_ticket = ticket
        self.journal.put("last_closed_deal_ticket", str(last_ticket))

    def _deal_utc(self, deal: Dict[str, Any]) -> float:
        return float(deal.get("time", 0)) - self.cfg.server_utc_offset_seconds

    def _closed_trade(self, deal: Dict[str, Any], sid: str, deals: List[Dict[str, Any]], account: Dict[str, Any]) -> None:
        """Notify one closing deal; also write its CSV row and draw its chart when enabled."""
        position = int(deal.get("position_id", 0) or 0)
        opening = next((x for x in deals if int(x.get("position_id", 0) or 0) == position
                        and int(x.get("entry", -1)) == 0), None)
        sent = self._sent_decision(sid, position, opening)
        candidate = (sent or {}).get("candidate") or {}
        net = sum(float(deal.get(k, 0) or 0) for k in ("profit", "commission", "swap", "fee"))
        if opening is not None:
            net += sum(float(opening.get(k, 0) or 0) for k in ("commission", "fee"))
        direction = ("BUY" if int(opening.get("type", 0)) == 0 else "SELL") if opening else candidate.get("direction")
        entry = float(opening["price"]) if opening else None
        stop = candidate.get("stop_loss")
        r_multiple = None
        if entry is not None and stop is not None and abs(entry - float(stop)) > 0:
            sign = 1 if direction == "BUY" else -1
            r_multiple = round(sign * (float(deal.get("price", 0)) - entry) / abs(entry - float(stop)), 2)
        reason = DEAL_REASONS.get(int(deal.get("reason", -1)), "")
        balance = account.get("balance")
        if self.records is not None:
            try:
                self.records.trade({
                    "close_time_utc": utc_iso(self._deal_utc(deal)), "strategy_id": sid, "direction": direction,
                    "volume": deal.get("volume"), "entry_price": entry, "stop_loss": stop,
                    "take_profit": candidate.get("take_profit"), "exit_price": deal.get("price"), "exit_reason": reason,
                    "profit": deal.get("profit"), "commission": deal.get("commission"), "swap": deal.get("swap"),
                    "net": round(net, 2), "r_multiple": r_multiple, "balance_after": balance, "position_id": position,
                    "request_id": (sent or {}).get("request_id"), "mode": self.cfg.mode})
            except Exception:
                logger.exception("writing trades.csv failed")
        chart = None
        if self.charts and entry is not None and stop is not None and candidate.get("take_profit") is not None:
            chart = self._chart_builder(sid, direction=direction, entry=entry, stop_loss=float(stop),
                                        take_profit=float(candidate["take_profit"]),
                                        signal_time=pd.Timestamp(self._deal_utc(opening), unit="s", tz="UTC"),
                                        exit_price=float(deal.get("price", 0)),
                                        exit_time=pd.Timestamp(self._deal_utc(deal), unit="s", tz="UTC"),
                                        name=f"closed_{position}", fetch=True,
                                        subtitle=f"{sid} · cierre por {reason or '?'} · neto {net:+.2f}")
        current = self.journal.current_round() if self.cfg.mode == "demo" else None
        if current is not None:
            self.journal.round_trade(current["id"], net)
        self.notifier.closed(deal, sid, balance, r_multiple=r_multiple, reason=reason, chart=chart)

    def _sent_decision(self, sid: str, position: int, opening: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        """The journaled send that opened ``position``: by position id, else the last send before the opening deal."""
        sent = [d for d in self.journal.decisions(since_epoch=time.time() - 30 * 86400, strategy_id=sid, limit=500)
                if d["action"] == J.SENT]
        for d in sent:
            if position and int((d.get("result") or {}).get("position_id") or 0) == position:
                return d
        if opening is not None:
            opened_at = self._deal_utc(opening)
            before = [d for d in sent if d["created_at"] <= opened_at + 120]
            if before:
                return before[0]   # newest first
        return None

    # ------------------------------------------------------------------ charts
    def _chart_builder(self, sid: str, *, direction: str, entry: float, stop_loss: float, take_profit: float,
                       signal_time: Optional[pd.Timestamp], name: str, subtitle: str = "",
                       exit_price: Optional[float] = None, exit_time: Optional[pd.Timestamp] = None,
                       fetch: bool = False) -> Optional[Callable[[], Optional[str]]]:
        """A callable that draws the chart in the background thread (bars are read now, on this thread)."""
        strategy = next((s for s in self.strategies if s.strategy_id == sid), None)
        if strategy is None:
            return None
        try:
            if fetch:
                bars = self.broker.closed_bars(self.cfg.symbol, strategy.timeframe, strategy.warmup + 120)
                prepared = strategy.prepare(bars) if not bars.empty else None
            else:
                prepared = self._prepared.get(sid)
        except Exception:
            logger.exception("bars for the %s chart could not be read", sid)
            return None
        if prepared is None or prepared.empty:
            return None
        frame = prepared.tail(160).copy()
        path = str(self.reports_dir / "charts" / f"{re.sub(r'[^A-Za-z0-9_.-]', '_', name)}.png")
        title = f"{self.cfg.symbol} {strategy.timeframe} · {sid} · {direction}"

        def build() -> str:
            from .charts import render_trade_chart

            return render_trade_chart(frame, path=path, title=title, direction=direction, entry=entry,
                                      stop_loss=stop_loss, take_profit=take_profit, signal_time=signal_time,
                                      exit_price=exit_price, exit_time=exit_time,
                                      overlays=strategy.chart_overlays, subtitle=subtitle)
        return build

    # ------------------------------------------------------------------ LLM
    def _narrative(self, facts: Dict[str, Any], kind: str) -> Optional[Callable[[], Optional[str]]]:
        """A callable for the background thread that returns the checked narrative, or None."""
        settings = self.llm_settings
        if not settings or not settings.get(kind, True):
            return None

        def build() -> Optional[str]:
            from .llm import LLMClient, narrate

            if self._llm is None:
                self._llm = LLMClient.from_settings(settings)
            text, _bad = narrate(self._llm, facts, kind=kind)
            if not text:
                return None
            return f"🧠 <b>Análisis {'diario' if kind == 'daily' else 'semanal'}</b> <i>(LLM, solo lectura)</i>\n{esc(text)}"
        return build

    def _period_facts(self, start: datetime, end: datetime) -> Dict[str, Any]:
        """Figures of a period from the journal and the account deals (computed here, never by the LLM)."""
        decisions = self.journal.decisions(since_epoch=start.timestamp(), until_epoch=end.timestamp(), limit=100000)
        per: Dict[str, Dict[str, Any]] = {}
        for d in decisions:
            s = per.setdefault(d["strategy_id"], {"acciones": {}, "motivos_descarte": {}})
            s["acciones"][d["action"]] = s["acciones"].get(d["action"], 0) + 1
            if d["action"] in (J.SKIPPED, J.REJECTED) and d.get("reason"):
                key = re.sub(r"-?\d+(?:\.\d+)?", "#", d["reason"])[:90]
                s["motivos_descarte"][key] = s["motivos_descarte"].get(key, 0) + 1
        deals = self.broker.deals(start, end) or []
        magics = self._magics()
        for d in deals:
            sid = magics.get(int(d.get("magic", 0) or 0))
            if not sid:
                continue
            s = per.setdefault(sid, {"acciones": {}, "motivos_descarte": {}})
            net = sum(float(d.get(k, 0) or 0) for k in ("profit", "commission", "swap", "fee"))
            s["neto"] = round(s.get("neto", 0.0) + net, 2)
            if int(d.get("entry", -1)) in DEAL_EXIT_ENTRIES:
                s["cerradas"] = s.get("cerradas", 0) + 1
                s["ganadas"] = s.get("ganadas", 0) + (1 if net > 0 else 0)
        for s in per.values():
            s["motivos_descarte"] = dict(sorted(s["motivos_descarte"].items(), key=lambda kv: -kv[1])[:5])
        totals = {"decisiones": sum(sum(s["acciones"].values()) for s in per.values()),
                  "senales": sum(1 for d in decisions if d["action"] == J.SIGNAL),
                  "ordenes_enviadas": sum(1 for d in decisions if d["action"] == J.SENT),
                  "operaciones_cerradas": sum(s.get("cerradas", 0) for s in per.values()),
                  "neto_estrategias": round(sum(s.get("neto", 0.0) for s in per.values()), 2)}
        return {"simbolo": self.cfg.symbol, "modo": self.cfg.mode, "desde_utc": start.strftime("%Y-%m-%d"),
                "hasta_utc": (end - timedelta(seconds=1)).strftime("%Y-%m-%d"),
                "estrategias_activas": [s.strategy_id for s in self.strategies], "totales": totals,
                "por_estrategia": per}

    def _daily_summary(self, now: datetime, account: Dict[str, Any]) -> None:
        """Once per UTC day, summarize the previous day from the journal and the account deals."""
        yesterday = (now.date() - timedelta(days=1)).isoformat()
        if self.journal.get("daily_summary_day") == yesterday:
            return
        info = self.journal.day(yesterday)
        if info["start_balance"] is None:
            return
        start = datetime.fromisoformat(yesterday).replace(tzinfo=timezone.utc)
        end = start + timedelta(days=1)
        decisions = self.journal.decisions(since_epoch=start.timestamp(), until_epoch=end.timestamp(), limit=100000)
        per: Dict[str, Dict[str, int]] = {}
        for d in decisions:
            per.setdefault(d["strategy_id"], {}).setdefault(d["action"], 0)
            per[d["strategy_id"]][d["action"]] += 1
        deals = self.broker.deals(start, end) or []
        magics = self._magics()
        closed = [d for d in deals if magics.get(int(d.get("magic", 0) or 0)) and int(d.get("entry", -1)) in DEAL_EXIT_ENTRIES]
        net = sum(float(d.get("profit", 0)) + float(d.get("commission", 0)) + float(d.get("swap", 0)) + float(d.get("fee", 0) or 0)
                  for d in deals if magics.get(int(d.get("magic", 0) or 0)))
        lines = [f"📊 <b>Resumen {yesterday} (UTC)</b> · {self.cfg.symbol} · modo {self.cfg.mode}",
                 f"Saldo al inicio del día: {info['start_balance']:.2f} · ahora: {account.get('balance', 0):.2f}",
                 f"Posiciones cerradas: {len(closed)} · P&amp;L estrategias: {net:+.2f}"]
        if info["halted"]:
            lines.append(f"🛑 Día detenido: {esc(info['halt_reason'])}")
        labels = {"signal": "señales", "shadow": "sombra", "sent": "enviadas", "skipped": "descartadas",
                  "rejected": "rechazadas", "error": "errores"}
        for sid in sorted(per):
            parts = [f"{labels.get(k, k)} {v}" for k, v in sorted(per[sid].items())]
            lines.append(f"• {esc(sid)}: " + ", ".join(parts))
        if not per:
            lines.append("Sin señales ese día.")
        current = self.journal.current_round() if self.cfg.mode == "demo" else None
        if current is not None:
            days = (now.timestamp() - current["started_at"]) / 86400
            lines.append(f"🔄 Ronda {current['id']}: día {days:.0f}, empezó con {current['start_balance']:.2f}, "
                         f"máx {current['peak_balance']:.2f}, {current['trades']} operaciones, "
                         f"drawdown máx {current['max_drawdown_pct']:.1f}%")
        if self.paper is not None:
            closed_paper = [p for p in self.journal.paper_positions(open_only=False) if p["closed_at"]]
            wins = sum(1 for p in closed_paper if (p["pnl"] or 0) > 0)
            lines.append(f"📝 Cuenta virtual: {account.get('balance', 0):.2f} (empezó con {self._paper_start():.2f}) · "
                         f"{len(closed_paper)} cerradas, {wins} ganadas")
        self.notifier.daily_summary("\n".join(lines))
        self.journal.put("daily_summary_day", yesterday)
        if per or closed:
            facts = self._period_facts(start, end)
            facts.update({"saldo_inicio_dia": round(info["start_balance"], 2),
                          "saldo_actual": round(float(account.get("balance", 0)), 2),
                          "dia_detenido": bool(info["halted"])})
            narrative = self._narrative(facts, "daily")
            if narrative is not None:
                self.notifier.post_media("text", "", narrative)

    def _weekly_report(self, now: datetime, account: Dict[str, Any]) -> None:
        """On the first pass of each ISO week: xlsx of the previous week, balance chart and LLM narrative."""
        if self.reports_dir is None and not self.llm_settings:
            return
        monday = (now - timedelta(days=now.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)
        start = monday - timedelta(days=7)
        week = start.strftime("%G-W%V")
        done = self.journal.get("weekly_report_week")
        if done == week:
            return
        if done is None:  # first run: start with the next week instead of reporting a week the runner did not see
            self.journal.put("weekly_report_week", week)
            return
        self.journal.put("weekly_report_week", week)
        period = f"{start:%Y-%m-%d} a {(monday - timedelta(days=1)):%Y-%m-%d}"
        trades = [t for t in (self.records.read_trades() if self.records else [])
                  if start.strftime("%Y-%m-%d") <= t.get("close_time_utc", "")[:10] < monday.strftime("%Y-%m-%d")]
        if self.weekly_xlsx:
            raw = self.journal.decisions(since_epoch=start.timestamp(), until_epoch=monday.timestamp(), limit=100000)
            decisions = [{"time_utc": utc_iso(d["created_at"]), "mode": d["mode"], "strategy_id": d["strategy_id"],
                          "bar_time": d["bar_time"], "direction": d["direction"], "action": d["action"],
                          "reason": d["reason"], "request_id": d["request_id"],
                          **{k: (d.get("candidate") or {}).get(k) for k in ("reference_price", "stop_loss", "take_profit")}}
                         for d in reversed(raw) if d["action"] != J.SIGNAL]
            path = str(self.reports_dir / f"semana_{week}.xlsx")
            start_balance = self.journal.day(start.date().isoformat()).get("start_balance")
            rounds = self.journal.rounds() if self.cfg.mode == "demo" else None

            def build_xlsx() -> str:
                from .records import build_workbook

                return build_workbook(path, trades=trades, decisions=decisions, period=period, start_balance=start_balance,
                                      rounds=rounds)
            self.notifier.post_media("document", f"📒 <b>Registro semanal</b> {period}\n"
                                                 f"{len(trades)} operaciones cerradas · {len(decisions)} decisiones", build_xlsx)
        points = [(pd.Timestamp(t["close_time_utc"], tz="UTC"), float(t["balance_after"]))
                  for t in trades if t.get("balance_after") not in ("", None)]
        if self.charts and len(points) >= 2:
            equity_path = str(self.reports_dir / "charts" / f"saldo_{week}.png")

            def build_equity() -> str:
                from .charts import render_equity_chart

                return render_equity_chart(points, path=equity_path, title=f"Saldo tras cada cierre · {period}")
            self.notifier.post_media("photo", f"📈 Saldo {period}", build_equity)
        facts = self._period_facts(start, monday)
        facts["saldo_actual"] = round(float(account.get("balance", 0)), 2)
        narrative = self._narrative(facts, "weekly")
        if narrative is not None and facts["por_estrategia"]:
            self.notifier.post_media("text", "", narrative)

    def heartbeat_state(self) -> Dict[str, Any]:
        account = self.last_account or {}
        return {"status": "running", "sent_at": time.time(), "last_pass_at": self.last_pass_at,
                "consecutive_failures": self.failures, "mode": self.cfg.mode, "symbol": self.cfg.symbol,
                "account_mode": account.get("mode"), "balance": account.get("balance"), "equity": account.get("equity"),
                "strategies": [s.strategy_id for s in self.strategies]}

    # ------------------------------------------------------------------
    def _evaluate(self, strategy: Strategy, now: datetime, account: Dict[str, Any], state: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        symbol = self.cfg.symbol
        bars = self.broker.closed_bars(symbol, strategy.timeframe, strategy.warmup + 50)
        if bars.empty:
            return None
        last_time = bars.index[-1]
        last_iso = last_time.isoformat()
        if self.journal.last_bar(strategy.strategy_id, symbol) == last_iso:
            return None
        if len(bars) < strategy.warmup:
            logger.info("%s: %d bars, warm-up needs %d", strategy.strategy_id, len(bars), strategy.warmup)
            self.journal.set_last_bar(strategy.strategy_id, symbol, last_iso)
            return None
        prepared = strategy.prepare(bars)
        strategy.last_filtered = None
        candidate = strategy.evaluate_at(prepared, len(prepared) - 1)
        decision = None
        if candidate is None and strategy.last_filtered is not None:
            dropped, why = strategy.last_filtered
            self._prepared[strategy.strategy_id] = prepared
            try:
                decision = self._record(dropped, J.SKIPPED, why, filtered=True)
            finally:
                self._prepared.pop(strategy.strategy_id, None)
        if candidate is not None:
            self._prepared[strategy.strategy_id] = prepared
            try:
                decision = self._handle(strategy, candidate, now, account, state)
            finally:
                self._prepared.pop(strategy.strategy_id, None)
        self.journal.set_last_bar(strategy.strategy_id, symbol, last_iso)
        return decision

    def _record(self, candidate: Candidate, action: str, reason: Optional[str] = None,
                request_id: Optional[str] = None, result: Optional[Dict[str, Any]] = None,
                filtered: bool = False) -> Dict[str, Any]:
        decision = self._journal_decision(candidate, action, reason, request_id, result)
        volume = ((result or {}).get("data") or {}).get("volume")
        if self.records is not None:
            try:
                self.records.decision({"time_utc": utc_iso(time.time()), "mode": self.cfg.mode,
                                       "strategy_id": candidate.strategy_id, "bar_time": candidate.bar_time.isoformat(),
                                       "direction": candidate.direction, "action": action, "reason": reason,
                                       "request_id": request_id, "reference_price": candidate.reference_price,
                                       "stop_loss": candidate.stop_loss, "take_profit": candidate.take_profit,
                                       "volume": volume})
            except Exception:
                logger.exception("writing decisiones.csv failed")
        chart = None
        if self.charts and (action in (J.SHADOW, J.SENT) or filtered):
            try:
                chart = self._chart_builder(candidate.strategy_id, direction=candidate.direction,
                                            entry=candidate.reference_price, stop_loss=candidate.stop_loss,
                                            take_profit=candidate.take_profit, signal_time=candidate.bar_time,
                                            name=request_id or f"{candidate.strategy_id}_{candidate.bar_time:%Y%m%dT%H%M}",
                                            subtitle=f"{candidate.reason} · {action}"[:140])
            except Exception:
                logger.exception("chart preparation failed")
        try:
            if filtered:
                self.notifier.filtered(candidate.as_dict(), reason or "", chart=chart)
            else:
                self.notifier.decision(decision, candidate.as_dict(), mode=self.cfg.mode, chart=chart)
        except Exception:
            logger.exception("notification failed")
        return decision

    def _journal_decision(self, candidate: Candidate, action: str, reason: Optional[str],
                          request_id: Optional[str], result: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        self.journal.record(mode=self.cfg.mode, strategy_id=candidate.strategy_id, symbol=self.cfg.symbol,
                            bar_time=candidate.bar_time.isoformat(), direction=candidate.direction, action=action,
                            reason=reason, request_id=request_id, candidate=candidate.as_dict(), result=result)
        log = logger.warning if action in (J.ERROR, J.REJECTED) else logger.info
        log("%s %s %s: %s%s", candidate.strategy_id, candidate.direction, action, reason or "",
            f" ({request_id})" if request_id else "")
        return {"strategy_id": candidate.strategy_id, "direction": candidate.direction, "action": action,
                "reason": reason, "request_id": request_id, "result": result}

    def _handle(self, strategy: Strategy, c: Candidate, now: datetime, account: Dict[str, Any], state: Dict[str, Any]) -> Dict[str, Any]:
        symbol, risk = self.cfg.symbol, self.cfg.risk
        tick = self.broker.tick_size(symbol)
        if tick:
            c = dataclasses.replace(c, stop_loss=round_to_tick(c.stop_loss, tick),
                                    take_profit=round_to_tick(c.take_profit, tick))
        self.journal.record(mode=self.cfg.mode, strategy_id=c.strategy_id, symbol=symbol, bar_time=c.bar_time.isoformat(),
                            direction=c.direction, action=J.SIGNAL, reason=c.reason, candidate=c.as_dict())

        close_time = c.bar_time + timedelta(seconds=strategy.period_seconds)
        age = (pd.Timestamp(now) - close_time).total_seconds()
        if age > self.cfg.stale_grace_seconds:
            return self._record(c, J.SKIPPED, f"stale signal: bar closed {age:.0f}s ago")
        if state["halted"]:
            return self._record(c, J.SKIPPED, f"day halted: {state['halt_reason']}")

        quote = self.broker.quote(symbol)
        reason = self.cfg.filters.check(close_time, quote.get("spread_points"))
        if reason:
            return self._record(c, J.SKIPPED, reason)
        if self.news is not None:
            reason = self.news.check(pd.Timestamp(now).to_pydatetime())
            if reason:
                return self._record(c, J.SKIPPED, reason)

        if self.paper is not None:
            positions = self.journal.paper_positions(strategy_id=c.strategy_id)
        else:
            positions = self.broker.own_positions(symbol, c.strategy_id)
        if positions is None:
            return self._record(c, J.SKIPPED, "open positions could not be read")
        if positions:
            return self._record(c, J.SKIPPED, f"strategy already has {len(positions)} open position(s)")
        if self.paper is None and account.get("margin_mode") != "hedging":
            # Netting keeps one position per symbol: a new order would merge into (or
            # reverse) another strategy's or a manual position and replace its SL/TP.
            others = self.broker.symbol_positions(symbol)
            if others is None:
                return self._record(c, J.SKIPPED, "open positions could not be read")
            if others:
                return self._record(c, J.SKIPPED, f"{account.get('margin_mode')} account: {symbol} already has a position "
                                                  f"(magic {others[0].get('magic')}); an order would merge with it")

        day_start = pd.Timestamp(now).normalize().timestamp()
        entries = self.journal.entries_since(c.strategy_id, symbol, day_start, mode=self.cfg.mode)
        if entries >= risk.max_trades_per_day:
            return self._record(c, J.SKIPPED, f"max trades per day ({risk.max_trades_per_day}) reached")

        entry = quote["ask"] if c.direction == "BUY" else quote["bid"]
        inside = c.stop_loss < entry < c.take_profit if c.direction == "BUY" else c.take_profit < entry < c.stop_loss
        if not inside:
            return self._record(c, J.SKIPPED, f"price {entry} already beyond stop or target")
        if abs(entry - c.stop_loss) > risk.max_chase_ratio * c.risk_distance:
            return self._record(c, J.SKIPPED, f"price moved: stop distance {abs(entry - c.stop_loss):.3f} "
                                              f"> {risk.max_chase_ratio} x {c.risk_distance:.3f}")

        if self.cfg.mode == "demo" and account.get("algo_trading") is False:
            return self._record(c, J.SKIPPED, "Algo Trading disabled in the MT5 terminal")

        risk_amount = round(account["balance"] * risk.risk_pct_per_trade / 100.0, 2)
        preview = self.broker.preview(symbol=symbol, type=c.direction, risk_amount=risk_amount,
                                      stop_loss=c.stop_loss, take_profit=c.take_profit, strategy_id=c.strategy_id)
        data = preview.get("data") or {}
        if not data and "minimum volume" in (preview.get("message") or "") and risk.min_lot_max_risk_pct:
            preview, data, reason = self._min_lot_preview(c, account)
            if reason:
                return self._record(c, J.SKIPPED, reason, result=_summary(preview) if preview else None)
        if preview.get("error") or not data.get("ready") or not data.get("send_with"):
            return self._record(c, J.REJECTED, f"preview: {preview.get('message')}", result=_summary(preview))

        request_id = f"{c.strategy_id}:{symbol}:{c.bar_time.strftime('%Y%m%dT%H%M')}:{c.direction}"
        if self.cfg.mode == "shadow":
            if self.paper is not None:
                self.journal.open_paper(strategy_id=c.strategy_id, direction=c.direction, volume=float(data.get("volume") or 0),
                                        entry_price=entry, stop_loss=c.stop_loss, take_profit=c.take_profit,
                                        request_id=request_id)
            return self._record(c, J.SHADOW, f"would send {data.get('volume')} lots, risk {risk_amount}",
                                request_id=request_id, result=_summary(preview))

        arguments = dict(data["send_with"]["arguments"])
        arguments["request_id"] = request_id
        result = self.broker.place_market_order(**arguments)
        status = result.get("status")
        action = J.REJECTED if status == "rejected" or (result.get("error") and status not in ("done", "partial", "no_response")) else J.SENT
        return self._record(c, action, result.get("message"), request_id=request_id, result=_summary(result))

    def _min_lot_preview(self, c: Candidate, account: Dict[str, Any]):
        """Preview the minimum lot; accept it only if its loss at the stop fits the small-account cap."""
        symbol, cap = self.cfg.symbol, self.cfg.risk.min_lot_max_risk_pct
        volume = self.broker.min_volume(symbol)
        preview = self.broker.preview(symbol=symbol, type=c.direction, volume=volume,
                                      stop_loss=c.stop_loss, take_profit=c.take_profit, strategy_id=c.strategy_id)
        data = preview.get("data") or {}
        loss = data.get("loss_at_stop")
        if loss is None:
            return preview, data, f"minimum lot preview without loss estimate: {preview.get('message')}"
        limit = account["balance"] * cap / 100.0
        if abs(loss) > limit:
            return preview, data, f"minimum lot {volume} would lose {abs(loss):.2f} at the stop > cap {cap}% ({limit:.2f})"
        return preview, data, None

    # ------------------------------------------------------------------
    def loop(self, *, iterations: Optional[int] = None) -> None:
        """Poll until interrupted (or ``iterations`` passes)."""
        done = 0
        while iterations is None or done < iterations:
            try:
                self.run_once()
                if self.failures >= 3:
                    self.notifier.recovered(self.failures)
                self.failures = 0
            except RuntimeError as exc:
                if "only sends orders on demo" in str(exc):
                    logger.error("%s; stopping", exc)
                    self.notifier.error(str(exc))
                    raise
                self._failed(exc)
            except Exception as exc:
                self._failed(exc)
            try:
                self.notifier.tick(self.heartbeat_state())
            except Exception:
                logger.exception("notifier tick failed")
            done += 1
            if iterations is None or done < iterations:
                time.sleep(min(self.cfg.poll_seconds * (2 ** min(self.failures, 4)), 300))

    def _failed(self, exc: Exception) -> None:
        self.failures += 1
        logger.exception("pass failed (%d in a row)", self.failures)
        if self.failures == 3:
            self.notifier.error(f"3 pases seguidos fallaron: {exc}")
