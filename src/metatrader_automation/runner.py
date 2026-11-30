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
"""

import logging
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

import pandas as pd

from metatrader_client.strategy import strategy_magic

from . import journal as J
from .broker import Broker
from .config import RunnerConfig
from .journal import Journal
from .notify import NullNotifier, Notifier, esc
from .strategies import Candidate, Strategy

DEAL_EXIT_ENTRIES = (1, 2, 3)   # DEAL_ENTRY_OUT, INOUT, OUT_BY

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

    # ------------------------------------------------------------------
    def run_once(self, now: Optional[datetime] = None) -> List[Dict[str, Any]]:
        """One pass over every strategy. Returns the decisions taken in this pass."""
        now = now or datetime.now(timezone.utc)
        account = self.broker.account()
        self.last_account = account
        if self.cfg.mode == "demo" and account.get("mode") != "demo":
            raise RuntimeError(f"account mode is {account.get('mode')!r}: the runner only sends orders on demo accounts")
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

        decisions = []
        for strategy in self.strategies:
            try:
                decision = self._evaluate(strategy, now, account, state)
            except Exception as exc:  # one strategy failing must not stop the others
                logger.exception("strategy %s failed", strategy.strategy_id)
                decision = {"strategy_id": strategy.strategy_id, "action": J.ERROR, "reason": str(exc)}
            if decision:
                decisions.append(decision)
        for step in (self._report_closed, self._daily_summary):
            try:
                step(now, account)
            except Exception:  # reporting must never stop trading
                logger.exception("%s failed", step.__name__)
        self.last_pass_at = time.time()
        return decisions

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
                self.notifier.closed(d, sid, account.get("balance"))
            last_ticket = ticket
        self.journal.put("last_closed_deal_ticket", str(last_ticket))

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
        self.notifier.daily_summary("\n".join(lines))
        self.journal.put("daily_summary_day", yesterday)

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
        candidate = strategy.evaluate_at(prepared, len(prepared) - 1)
        decision = None
        if candidate is not None:
            decision = self._handle(strategy, candidate, now, account, state)
        self.journal.set_last_bar(strategy.strategy_id, symbol, last_iso)
        return decision

    def _record(self, candidate: Candidate, action: str, reason: Optional[str] = None,
                request_id: Optional[str] = None, result: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        decision = self._journal_decision(candidate, action, reason, request_id, result)
        try:
            self.notifier.decision(decision, candidate.as_dict(), mode=self.cfg.mode)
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

        positions = self.broker.own_positions(symbol, c.strategy_id)
        if positions is None:
            return self._record(c, J.SKIPPED, "open positions could not be read")
        if positions:
            return self._record(c, J.SKIPPED, f"strategy already has {len(positions)} open position(s)")
        if account.get("margin_mode") != "hedging":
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
