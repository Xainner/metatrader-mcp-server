"""
Telegram notifications and an SSH heartbeat for the strategy runner.

Messages are queued and sent by a background thread, so a slow or failing
Telegram API never delays the trading loop. Every event is also in the
journal; a message that cannot be delivered after a few attempts is logged
and dropped.

The heartbeat writes a small JSON file on another host through ``ssh``
(the existing key and ``~/.ssh/config`` alias), where the Aurum Sentinel
watchdog alerts when it stops changing. Nothing listens on a new port.

Secrets file (JSON, private, outside the repository)::

    {"bot_token": "<from BotFather>", "chat_id": 123456789}
"""

import html
import json
import re
import logging
import queue
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Union

logger = logging.getLogger(__name__)

API = "https://api.telegram.org/bot{token}/{method}"


def esc(value: Any) -> str:
    return html.escape(str(value), quote=False)


class TelegramClient:
    def __init__(self, token: str, chat_id: Optional[int] = None, *, timeout: float = 15.0):
        if not token or ":" not in token:
            raise ValueError("bot_token is missing or malformed")
        self._token = token
        self.chat_id = chat_id
        self.timeout = timeout

    @classmethod
    def from_secrets(cls, path: str) -> "TelegramClient":
        with open(path, encoding="utf-8-sig") as fh:
            data = json.load(fh)
        chat = data.get("chat_id")
        return cls(data.get("bot_token", ""), int(chat) if chat not in (None, "") else None)

    def call(self, method: str, params: Optional[Dict[str, Any]] = None) -> Any:
        body = urllib.parse.urlencode(params or {}).encode()
        req = urllib.request.Request(API.format(token=self._token, method=method), data=body)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                payload = json.loads(resp.read().decode())
        except urllib.error.HTTPError as exc:  # Telegram answers errors with a JSON body
            payload = json.loads(exc.read().decode() or "{}")
        if not payload.get("ok"):
            retry = (payload.get("parameters") or {}).get("retry_after")
            raise TelegramError(payload.get("description", "unknown error"), retry_after=retry)
        return payload.get("result")

    def send(self, text: str) -> None:
        if self.chat_id is None:
            raise TelegramError("chat_id is not configured")
        self.call("sendMessage", {"chat_id": self.chat_id, "text": text[:4000], "parse_mode": "HTML",
                                  "disable_web_page_preview": "true"})

    def send_file(self, method: str, field: str, path: str, caption: str = "") -> None:
        """sendPhoto / sendDocument with a multipart upload."""
        if self.chat_id is None:
            raise TelegramError("chat_id is not configured")
        boundary = uuid.uuid4().hex
        parts = []
        for name, value in (("chat_id", str(self.chat_id)), ("caption", caption[:1024]), ("parse_mode", "HTML")):
            parts.append(f"--{boundary}\r\nContent-Disposition: form-data; name=\"{name}\"\r\n\r\n{value}\r\n".encode())
        filename = Path(path).name
        parts.append(f"--{boundary}\r\nContent-Disposition: form-data; name=\"{field}\"; filename=\"{filename}\"\r\n"
                     f"Content-Type: application/octet-stream\r\n\r\n".encode())
        parts.append(Path(path).read_bytes())
        parts.append(f"\r\n--{boundary}--\r\n".encode())
        req = urllib.request.Request(API.format(token=self._token, method=method), data=b"".join(parts),
                                     headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
        try:
            with urllib.request.urlopen(req, timeout=max(self.timeout, 60)) as resp:
                payload = json.loads(resp.read().decode())
        except urllib.error.HTTPError as exc:
            payload = json.loads(exc.read().decode() or "{}")
        if not payload.get("ok"):
            raise TelegramError(payload.get("description", "unknown error"),
                                retry_after=(payload.get("parameters") or {}).get("retry_after"))

    def send_photo(self, path: str, caption: str = "") -> None:
        self.send_file("sendPhoto", "photo", path, caption)

    def send_document(self, path: str, caption: str = "") -> None:
        self.send_file("sendDocument", "document", path, caption)


class TelegramError(RuntimeError):
    def __init__(self, message: str, retry_after: Optional[int] = None):
        super().__init__(message)
        self.retry_after = retry_after


class SshHeartbeat:
    """Write the runner state as JSON to ``path`` on ``host`` (atomic rename)."""

    def __init__(self, host: str, path: str, *, interval_seconds: float = 60.0, ssh: str = "ssh"):
        self.host, self.path, self.interval = host, path, float(interval_seconds)
        self.ssh = ssh
        self._last = 0.0
        self._failures = 0

    def due(self, now: float) -> bool:
        return now - self._last >= self.interval

    def send(self, state: Dict[str, Any]) -> bool:
        self._last = time.time()
        directory = self.path.rsplit("/", 1)[0]
        remote = f"mkdir -p {directory} && cat > {self.path}.tmp && mv {self.path}.tmp {self.path}"
        try:
            subprocess.run([self.ssh, "-T", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", self.host, remote],
                           input=json.dumps(state, default=str).encode(), capture_output=True, timeout=30, check=True)
            self._failures = 0
            return True
        except (subprocess.SubprocessError, OSError) as exc:
            self._failures += 1
            if self._failures in (1, 10) or self._failures % 60 == 0:
                logger.warning("heartbeat to %s failed (%d in a row): %s", self.host, self._failures, exc)
            return False


class Notifier:
    """Formats runner events and delivers them in the background. Safe to call from the loop."""

    def __init__(self, client: Optional[TelegramClient], *, label: str = "XAUUSDm",
                 skip_summary_seconds: float = 3600.0, error_repeat_seconds: float = 900.0,
                 heartbeat: Optional[SshHeartbeat] = None, start_thread: bool = True,
                 signal_messages: bool = True, utc_offset_hours: float = 0.0):
        self.client = client
        self.label = label
        self.utc_offset_hours = float(utc_offset_hours)   # owner's clock for times in messages (UTC kept alongside)
        # False: no per-signal messages (shadow/sent/skipped/filtered); closes, summaries and errors still go out.
        self.signal_messages = signal_messages
        self.heartbeat = heartbeat
        self.skip_summary_seconds = skip_summary_seconds
        self.error_repeat_seconds = error_repeat_seconds
        self._skips: Counter = Counter()
        self._skip_times: Dict[Any, List[float]] = {}
        self._skips_since = time.time()
        self._errors: Dict[str, float] = {}
        self._queue: "queue.Queue[Optional[Union[str, Dict[str, Any]]]]" = queue.Queue(maxsize=500)
        self.sent: List[str] = []           # delivered texts (tests and diagnostics)
        self._thread = None
        if client is not None and start_thread:
            self._thread = threading.Thread(target=self._worker, name="telegram-notifier", daemon=True)
            self._thread.start()

    # ------------------------------------------------------------------ delivery
    def post(self, text: str) -> None:
        if self.client is None:
            return
        try:
            self._queue.put_nowait(text)
        except queue.Full:
            logger.warning("notification queue full; dropping a message")

    def post_media(self, kind: str, caption: str, build: Callable[[], Optional[str]]) -> None:
        """Queue a photo/document/text whose content ``build`` produces in the background thread.

        ``kind`` is "photo", "document" or "text". For files, ``build`` returns a path; for text,
        the message. If ``build`` fails or returns None, ``caption`` is sent as plain text instead.
        """
        if self.client is None:
            return
        try:
            self._queue.put_nowait({"kind": kind, "caption": caption, "build": build})
        except queue.Full:
            logger.warning("notification queue full; dropping a %s", kind)

    def _deliver_item(self, item: Union[str, Dict[str, Any]]) -> None:
        if isinstance(item, str):
            self._deliver(item)
            return
        try:
            built = item["build"]()
        except Exception:
            logger.exception("building a %s for Telegram failed", item["kind"])
            built = None
        if not built:
            if item["caption"]:
                self._deliver(item["caption"])
            return
        if item["kind"] == "text":
            self._deliver(built)
        else:
            self._deliver(item["caption"], path=built, kind=item["kind"])

    def _deliver(self, text: str, *, path: Optional[str] = None, kind: str = "text") -> None:
        for attempt in range(4):
            try:
                if path and kind == "photo":
                    self.client.send_photo(path, text)
                elif path and kind == "document":
                    self.client.send_document(path, text)
                else:
                    self.client.send(text)
                self.sent.append(text)
                return
            except TelegramError as exc:
                wait = exc.retry_after or 2 ** attempt * 2
                logger.warning("telegram send failed (%s); retry in %ss", exc, wait)
            except (urllib.error.URLError, OSError, ValueError) as exc:
                wait = 2 ** attempt * 2
                logger.warning("telegram unreachable (%s); retry in %ss", exc, wait)
            time.sleep(min(wait, 60))
        logger.error("telegram message dropped after retries: %.80s", text)

    def _worker(self) -> None:
        while True:
            text = self._queue.get()
            try:
                if text is None:
                    return
                self._deliver_item(text)
            finally:
                self._queue.task_done()

    def flush(self, timeout: float = 20.0) -> None:
        """Deliver what is queued, including a message being sent (used before the process exits)."""
        if self._thread is None:
            while not self._queue.empty():
                item = self._queue.get_nowait()
                self._queue.task_done()
                if item is not None:
                    self._deliver_item(item)
            return
        # An empty queue is not enough: the worker may hold a dequeued message that is
        # still being sent. unfinished_tasks only drops when task_done() runs after delivery.
        deadline = time.time() + timeout
        while self._queue.unfinished_tasks and time.time() < deadline:
            time.sleep(0.1)

    # ------------------------------------------------------------------ events
    def started(self, *, mode: str, account: Dict[str, Any], strategies: List[str]) -> None:
        self.post(f"🟢 <b>Runner iniciado</b> · {esc(self.label)}\n"
                  f"Modo: <b>{esc(mode)}</b> · Cuenta {esc(account.get('mode'))} {esc(account.get('server'))}\n"
                  f"Saldo: {account.get('balance', 0):.2f} {esc(account.get('currency', ''))}\n"
                  f"Estrategias: {esc(', '.join(strategies))}")

    def stopped(self, reason: str) -> None:
        self.post(f"⏹️ <b>Runner detenido</b> · {esc(self.label)}\n{esc(reason)}")

    def decision(self, decision: Dict[str, Any], candidate: Optional[Dict[str, Any]], *, mode: str,
                 risk_amount: Optional[float] = None, chart: Optional[Callable[[], Optional[str]]] = None) -> None:
        action = decision.get("action")
        sid, direction = decision.get("strategy_id"), decision.get("direction")
        if not self.signal_messages and action in ("skipped", "shadow", "sent"):
            return
        if action == "skipped":
            # Group by the reason's wording, not its numbers (spread values, losses...).
            reason = re.sub(r"\d+(?:\.\d+)?", "#", (decision.get("reason") or "").split(":")[0]).strip()
            self._skips[(sid, reason)] += 1
            self._skip_times.setdefault((sid, reason), []).append(time.time())
            return
        levels = ""
        if candidate:
            levels = (f"\nRef {candidate.get('reference_price'):.2f} · SL {candidate.get('stop_loss'):.2f}"
                      f" · TP {candidate.get('take_profit'):.2f}")
        result = decision.get("result") or {}
        data = result.get("data") or {}
        volume = data.get("volume")
        loss = data.get("loss_at_stop")
        sizing = ""
        if volume is not None:
            sizing = f"\nVolumen {volume} lotes" + (f" · pérdida al SL {abs(loss):.2f}" if loss is not None else "")
        if action == "shadow":
            self._post_maybe_chart(f"👻 <b>Señal (sombra)</b> · {esc(sid)} {esc(direction)}{levels}{sizing}\n"
                                   f"<i>No se envió: modo sombra.</i>", chart)
        elif action == "sent":
            status = result.get("status")
            icon = "✅" if status in ("done", "partial") else "⚠️"
            self._post_maybe_chart(f"{icon} <b>Orden {esc(status)}</b> · {esc(sid)} {esc(direction)}{levels}{sizing}\n"
                                   f"{esc(result.get('message', ''))[:300]}\nID {esc(decision.get('request_id'))}", chart)
        elif action == "rejected":
            self.post(f"❌ <b>Rechazada</b> · {esc(sid)} {esc(direction)}{levels}\n{esc(decision.get('reason', ''))[:300]}")
        elif action == "error":
            self.error(f"{sid}: {decision.get('reason')}")

    def filtered(self, candidate: Dict[str, Any], reason: str, *, chart: Optional[Callable[[], Optional[str]]] = None) -> None:
        """A signal the strategy dropped because its stop does not fit the account (or is mostly spread)."""
        if not self.signal_messages:
            return
        levels = (f"\nRef {candidate.get('reference_price'):.2f} · SL {candidate.get('stop_loss'):.2f}"
                  f" · TP {candidate.get('take_profit'):.2f}")
        why = esc(reason)
        m = re.match(r"stop ([\d.]+) ([<>]) (max|min)_stop ([\d.]+)", reason)
        if m:
            why = (f"Stop pedido {m.group(1)} USD por onza, tope {m.group(4)} USD (cuenta pequeña)" if m.group(3) == "max"
                   else f"Stop pedido {m.group(1)} USD, mínimo {m.group(4)} USD (sería casi solo spread)")
        self._post_maybe_chart(f"🚫 <b>Señal descartada</b> · {esc(candidate.get('strategy_id'))} "
                               f"{esc(candidate.get('direction'))}{levels}\n{why}\n<i>No se envió ninguna orden.</i>", chart)

    def zone_label(self) -> str:
        return f"UTC{self.utc_offset_hours:+g}" if self.utc_offset_hours else "UTC"

    def clock(self, epoch: float, *, utc: bool = True) -> str:
        """``18:39 (00:39 UTC)`` in the owner's clock, or ``00:39 UTC`` without an offset."""
        t = datetime.fromtimestamp(epoch, tz=timezone.utc)
        if not self.utc_offset_hours:
            return t.strftime("%H:%M UTC")
        local = (t + timedelta(hours=self.utc_offset_hours)).strftime("%H:%M")
        return f"{local} ({t:%H:%M} UTC)" if utc else local

    def _post_maybe_chart(self, text: str, chart: Optional[Callable[[], Optional[str]]]) -> None:
        if chart is None:
            self.post(text)
        else:
            self.post_media("photo", text, chart)

    def closed(self, deal: Dict[str, Any], strategy_id: str, balance: Optional[float], *,
               r_multiple: Optional[float] = None, reason: str = "",
               chart: Optional[Callable[[], Optional[str]]] = None) -> None:
        net = float(deal.get("profit", 0)) + float(deal.get("commission", 0)) + float(deal.get("swap", 0)) + float(deal.get("fee", 0) or 0)
        icon = "💰" if net > 0 else "🔻"
        when = self.clock(int(deal.get("time", 0)))
        r_text = f" ({r_multiple:+.2f}R)" if r_multiple is not None else ""
        why = f" por {esc(reason)}" if reason else ""
        text = (f"{icon} <b>Posición cerrada{why}</b> · {esc(strategy_id)}\n"
                f"{deal.get('volume')} lotes a {deal.get('price')} · {when}\n"
                f"Resultado: <b>{net:+.2f}</b>{r_text}" + (f" · Saldo {balance:.2f}" if balance is not None else ""))
        self._post_maybe_chart(text, chart)

    def halted(self, reason: str) -> None:
        self.post(f"🛑 <b>Entradas detenidas por hoy</b> · {esc(self.label)}\n{esc(reason)}")

    def error(self, message: str) -> None:
        key = message[:120]
        now = time.time()
        if now - self._errors.get(key, 0.0) < self.error_repeat_seconds:
            return
        self._errors[key] = now
        self.post(f"⚠️ <b>Error del runner</b> · {esc(self.label)}\n<code>{esc(message)[:600]}</code>")

    def recovered(self, failures: int) -> None:
        self.post(f"✅ <b>Runner recuperado</b> tras {failures} pases fallidos")

    def daily_summary(self, text: str) -> None:
        self.post(text)

    def tick(self, state: Optional[Dict[str, Any]] = None) -> None:
        """Called after every pass: hourly skip summary and heartbeat."""
        now = time.time()
        if self._skips and now - self._skips_since >= self.skip_summary_seconds:
            lines = []
            for key, n in self._skips.most_common(12):
                times = self._skip_times.get(key, [])[-3:]
                at = f" · a las {', '.join(self.clock(t, utc=False) for t in times)}" if times else ""
                lines.append(f"• {esc(key[0])}: {esc(key[1])} ×{n}{at}")
            minutes = int((now - self._skips_since) / 60)
            self.post(f"⏭️ <b>Señales descartadas</b> (últimos {minutes} min, horas {self.zone_label()})\n"
                      + "\n".join(lines))
            self._skips.clear()
            self._skip_times.clear()
            self._skips_since = now
        elif not self._skips and now - self._skips_since >= self.skip_summary_seconds:
            self._skips_since = now
        if self.heartbeat is not None and state is not None and self.heartbeat.due(now):
            self.heartbeat.send(state)


class NullNotifier(Notifier):
    def __init__(self):
        super().__init__(None, start_thread=False)


def build_notifier(settings: Optional[Dict[str, Any]], *, label: str) -> Notifier:
    """Notifier from the runner config ``notify`` section; a no-op notifier when absent."""
    if not settings:
        return NullNotifier()
    client = TelegramClient.from_secrets(settings["secrets_file"]) if settings.get("secrets_file") else None
    if client is not None and client.chat_id is None:
        logger.warning("Telegram chat_id missing in %s: run notify-setup; notifications disabled", settings["secrets_file"])
        client = None
    hb = settings.get("heartbeat")
    heartbeat = SshHeartbeat(hb["ssh_host"], hb["path"], interval_seconds=hb.get("interval_seconds", 60)) if hb else None
    return Notifier(client, label=settings.get("label") or label, heartbeat=heartbeat,
                    skip_summary_seconds=float(settings.get("skip_summary_minutes", 60)) * 60,
                    signal_messages=bool(settings.get("signal_messages", True)),
                    utc_offset_hours=float(settings.get("utc_offset_hours", 0)))
