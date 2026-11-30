"""
Performance report of the runner: journal decisions plus the broker's deals.

The journal says what the runner decided and why; the deals (by strategy
magic number) say what the account actually did. Profit figures come from
MetaTrader 5 (profit + commission + swap) in the account currency.
"""

from collections import Counter, defaultdict
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional

from metatrader_client.strategy import strategy_magic

DEAL_ENTRY_IN = 0
DEAL_ENTRY_OUT = 1
DEAL_ENTRY_INOUT = 2
DEAL_ENTRY_OUT_BY = 3


def summarize_decisions(decisions: Iterable[Dict[str, Any]]) -> Dict[str, Any]:
    by_strategy: Dict[str, Dict[str, Any]] = defaultdict(lambda: {"actions": Counter(), "skip_reasons": Counter(),
                                                                    "reject_reasons": Counter()})
    for d in decisions:
        s = by_strategy[d["strategy_id"]]
        s["actions"][d["action"]] += 1
        reason = (d.get("reason") or "").split(":")[0]
        if d["action"] == "skipped":
            s["skip_reasons"][reason] += 1
        elif d["action"] == "rejected":
            s["reject_reasons"][d.get("reason") or ""] += 1
    return {k: {"actions": dict(v["actions"]), "skip_reasons": dict(v["skip_reasons"].most_common(10)),
                "reject_reasons": dict(v["reject_reasons"].most_common(10))} for k, v in by_strategy.items()}


def summarize_deals(deals: Optional[List[Dict[str, Any]]], strategy_ids: Iterable[str]) -> Dict[str, Any]:
    if deals is None:
        return {"error": "deal history could not be read"}
    magic_to_id = {strategy_magic(s): s for s in strategy_ids}
    out: Dict[str, Dict[str, Any]] = {}
    for sid in strategy_ids:
        out[sid] = {"magic": strategy_magic(sid), "entries": 0, "closed": 0, "wins": 0, "losses": 0, "net_profit": 0.0}
    for d in deals:
        sid = magic_to_id.get(int(d.get("magic", 0) or 0))
        if sid is None:
            continue
        s = out[sid]
        net = float(d.get("profit", 0.0)) + float(d.get("commission", 0.0)) + float(d.get("swap", 0.0)) + float(d.get("fee", 0.0) or 0.0)
        s["net_profit"] = round(s["net_profit"] + net, 2)
        entry = int(d.get("entry", -1))
        if entry in (DEAL_ENTRY_IN, DEAL_ENTRY_INOUT):
            s["entries"] += 1
        if entry in (DEAL_ENTRY_OUT, DEAL_ENTRY_INOUT, DEAL_ENTRY_OUT_BY):
            s["closed"] += 1
            pnl = float(d.get("profit", 0.0))
            s["wins" if pnl > 0 else "losses"] += 1
    for s in out.values():
        s["win_rate"] = round(s["wins"] / s["closed"], 3) if s["closed"] else None
    return out


def journal_report(journal_path: str, deals: Optional[List[Dict[str, Any]]], since: datetime) -> Dict[str, Any]:
    """Report from a journal file and deals already read by the caller (used by the MCP adapter)."""
    from .journal import Journal

    journal = Journal(journal_path)
    try:
        ids = journal.strategy_ids()
        decisions = journal.decisions(since_epoch=since.timestamp(), limit=100000)
        today = datetime.now(timezone.utc).date().isoformat()
        return {
            "error": False,
            "message": f"{len(decisions)} runner decisions since {since.isoformat()}",
            "data": {
                "journal": str(journal_path),
                "strategies": ids,
                "today": journal.day(today),
                "last_bars": {sid: journal.last_bar(sid, s) for sid in ids for s in ("XAUUSDm",)},
                "decisions": summarize_decisions(decisions),
                "broker_results": summarize_deals(deals, ids),
                "recent": [{k: d[k] for k in ("created_at", "mode", "strategy_id", "direction", "action", "reason", "request_id")}
                           for d in decisions[:20]],
                "note": "Journal decisions explain the runner; broker_results are the account's deals by strategy magic.",
            },
        }
    finally:
        journal.close()


def build_report(*, journal, broker, strategy_ids: List[str], since: datetime, account: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    decisions = journal.decisions(since_epoch=since.timestamp(), limit=100000)
    deals = broker.deals(since) if broker is not None else None
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "since": since.isoformat(),
        "account": account,
        "decisions": summarize_decisions(decisions),
        "broker_results": summarize_deals(deals, strategy_ids) if broker is not None else {"note": "broker not connected"},
        "recent": [{k: d[k] for k in ("created_at", "strategy_id", "direction", "action", "reason", "request_id")}
                   for d in decisions[:20]],
    }
