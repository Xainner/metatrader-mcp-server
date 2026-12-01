#!/usr/bin/env python3
"""
Aurum Sentinel watchdog: alerts on Telegram when the strategy runner stops
sending its heartbeat.

The runner writes ``heartbeat.json`` here through SSH (see
``metatrader_automation.notify.SshHeartbeat``). This process only reads that
file and sends Telegram messages: it opens no port and has no access to the
trading account. Standard library only (Python 3.8+).

Config (``~/.config/aurum-sentinel/config.json``, mode 600)::

    {"bot_token": "...", "chat_id": 123, "heartbeat_file": "/home/<user>/apps/aurum-sentinel/state/heartbeat.json",
     "stale_seconds": 300, "check_seconds": 30}
"""

import json
import logging
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

logger = logging.getLogger("aurum-sentinel")
DEFAULT_CONFIG = os.path.expanduser("~/.config/aurum-sentinel/config.json")


def read_heartbeat(path):
    """(heartbeat dict, file mtime) or (None, None) when missing or unreadable."""
    try:
        mtime = os.path.getmtime(path)
        with open(path, encoding="utf-8") as fh:
            return json.load(fh), mtime
    except (OSError, ValueError):
        return None, None


def fmt_age(seconds):
    minutes = int(seconds // 60)
    return f"{minutes // 60} h {minutes % 60} min" if minutes >= 60 else f"{minutes} min"


def evaluate(hb, mtime, now, state, stale_seconds):
    """Pure decision step: returns (messages to send, new state)."""
    state = dict(state)
    messages = []
    if hb is None:
        return messages, state
    status = hb.get("status", "running")
    age = now - mtime
    if status == "stopped":
        # The runner announced the stop itself; stay quiet until it runs again.
        state.update(alerting=False, last_status="stopped")
        return messages, state
    state["seen_running"] = True
    if age > stale_seconds and not state.get("alerting"):
        details = (f"Modo {hb.get('mode')} · cuenta {hb.get('account_mode')} · saldo {hb.get('balance')}\n"
                   f"Fallos seguidos antes de callar: {hb.get('consecutive_failures', 0)}")
        messages.append(f"🚨 <b>Aurum Sentinel: el runner no da señales de vida</b>\n"
                        f"Último latido hace {fmt_age(age)}.\n{details}\n"
                        f"Revisa la PC, MT5 y <code>Start-Runner.ps1</code>.")
        state["alerting"] = True
    elif age <= stale_seconds and state.get("alerting"):
        messages.append("✅ <b>Aurum Sentinel</b>: el latido del runner volvió.")
        state["alerting"] = False
    state["last_status"] = status
    return messages, state


def send(config, text):
    body = urllib.parse.urlencode({"chat_id": config["chat_id"], "text": text, "parse_mode": "HTML",
                                   "disable_web_page_preview": "true"}).encode()
    url = f"https://api.telegram.org/bot{config['bot_token']}/sendMessage"
    for attempt in range(4):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, data=body), timeout=15) as resp:
                if json.loads(resp.read().decode()).get("ok"):
                    return True
        except (urllib.error.URLError, OSError, ValueError) as exc:
            logger.warning("telegram send failed (%s), attempt %d", type(exc).__name__, attempt + 1)
        time.sleep(2 ** attempt * 2)
    logger.error("telegram message dropped")
    return False


def main(argv=None):
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    path = (argv or sys.argv[1:] or [DEFAULT_CONFIG])[0]
    with open(path, encoding="utf-8") as fh:
        config = json.load(fh)
    stale = float(config.get("stale_seconds", 300))
    check = float(config.get("check_seconds", 30))
    hb_file = config["heartbeat_file"]
    logger.info("watching %s (stale after %ss)", hb_file, stale)
    send(config, f"🛰️ <b>Aurum Sentinel</b> vigilando el runner (alerta si pasa {fmt_age(stale)} sin latido).")
    state = {}
    while True:
        hb, mtime = read_heartbeat(hb_file)
        messages, state = evaluate(hb, mtime, time.time(), state, stale)
        for text in messages:
            send(config, text)
        time.sleep(check)


if __name__ == "__main__":
    main()
