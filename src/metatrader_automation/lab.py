"""
Strategy lab: every candidate goes through the same tests against pass
criteria fixed before the run. Only strategies that pass belong in the runner.

Tests per candidate (fixed parameters, no fitting to the data):

- full backtest in R with the bar spread and the live entry filters;
- t statistic of the R results, and long/short split;
- walk-forward slices (stability over time);
- random-direction baseline with the same signal times and distances;
- the most recent 12 months on their own;
- the money simulation of the real account (minimum lot, lot step, the
  small-account cap, ruin level), plus the balance the strategy needs so its
  typical trade fits the risk settings.

``edge`` criteria judge the strategy; ``account`` criteria judge whether the
current account can trade it. Verdicts: ``aprobada`` (both), ``edge sin
cuenta`` (edge, account too small: see ``balance_needed``) and
``rechazada``.
"""

import csv
import json
import math
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

import pandas as pd

from .backtest import AccountModel, CostModel, compute_metrics, random_baseline, run_backtest, walk_forward
from .filters import EntryFilters
from .strategies import build_strategy


@dataclass
class Criteria:
    """Pass criteria; change them only before a run, never to rescue a candidate."""
    min_trades: int = 30
    min_expectancy_r: float = 0.10
    min_profit_factor: float = 1.20
    min_t_stat: float = 2.0
    min_positive_folds: int = 3              # of ``folds``
    folds: int = 4
    baseline_seeds: int = 20                 # expectancy must beat the best random seed
    recent_days: int = 365
    min_recent_trades: int = 5               # and recent expectancy > 0
    max_account_drawdown_pct: float = 40.0
    min_account_trade_ratio: float = 0.5     # trades the account could size / trades in R


@dataclass
class LabSettings:
    balance: float = 100.0
    risk_pct: float = 2.0
    min_lot_max_risk_pct: Optional[float] = 10.0
    ruin_pct: float = 20.0
    max_trades_per_day: int = 2
    filters: EntryFilters = field(default_factory=EntryFilters)
    costs: CostModel = field(default_factory=CostModel)
    criteria: Criteria = field(default_factory=Criteria)


def t_stat(rs: List[float]) -> Optional[float]:
    n = len(rs)
    if n < 2:
        return None
    mean = sum(rs) / n
    var = sum((r - mean) ** 2 for r in rs) / (n - 1)
    return round(mean / math.sqrt(var / n), 2) if var > 0 else None


def _percentile(values: List[float], q: float) -> Optional[float]:
    if not values:
        return None
    values = sorted(values)
    return values[min(len(values) - 1, int(round(q * (len(values) - 1))))]


def evaluate(spec: Dict[str, Any], bars: pd.DataFrame, settings: LabSettings) -> Dict[str, Any]:
    """Run every test on one candidate and return metrics, checks and the verdict."""
    strategy = build_strategy(spec)
    c = settings.criteria
    kwargs = dict(costs=settings.costs, filters=settings.filters, max_trades_per_day=settings.max_trades_per_day,
                  risk_pct=0.5)
    full = run_backtest(strategy, bars, **kwargs)
    trades = full.trades
    rs = [t.r_multiple for t in trades]
    m = full.metrics
    longs = compute_metrics([t for t in trades if t.direction == "BUY"])
    shorts = compute_metrics([t for t in trades if t.direction == "SELL"])
    folds = walk_forward(strategy, bars, folds=c.folds, **kwargs)
    positive = sum(1 for f in folds if (f["metrics"].get("expectancy_r") or 0) > 0)
    baseline = random_baseline(strategy, bars, seeds=c.baseline_seeds, **kwargs)
    recent_start = bars.index[-1] - timedelta(days=c.recent_days)
    recent = compute_metrics([t for t in trades if pd.Timestamp(t.entry_time) >= recent_start])

    account = AccountModel(initial_balance=settings.balance, risk_pct=settings.risk_pct,
                           min_lot_max_risk_pct=settings.min_lot_max_risk_pct, ruin_balance_pct=settings.ruin_pct)
    money = run_backtest(strategy, bars, account=account, **kwargs).metrics.get("account", {})

    # Balance needed so the minimum lot's loss at the stop fits the risk settings.
    lot_loss = [abs(t.entry_price - t.stop_loss) * settings.costs.contract_size * account.min_lot for t in trades]
    needed = {}
    for label, pct in (("risk_pct", settings.risk_pct), ("min_lot_cap_pct", settings.min_lot_max_risk_pct)):
        if pct:
            med, p90 = _percentile(lot_loss, 0.5), _percentile(lot_loss, 0.9)
            needed[label] = {"pct": pct, "median": round(med / pct * 100, 0) if med else None,
                             "p90": round(p90 / pct * 100, 0) if p90 else None}

    expectancy = m.get("expectancy_r")
    edge_checks = {
        "trades": (m.get("trades", 0), m.get("trades", 0) >= c.min_trades),
        "expectancy_r": (expectancy, expectancy is not None and expectancy >= c.min_expectancy_r),
        "profit_factor": (m.get("profit_factor"), (m.get("profit_factor") or 0) >= c.min_profit_factor),
        "t_stat": (t_stat(rs), (t_stat(rs) or 0) >= c.min_t_stat),
        "positive_folds": (f"{positive}/{len(folds)}", positive >= c.min_positive_folds),
        "beats_random": (baseline.get("expectancy_r_max"),
                         expectancy is not None and baseline.get("expectancy_r_max") is not None
                         and expectancy > baseline["expectancy_r_max"]),
        "recent": (f"{recent.get('trades', 0)} trades, {recent.get('expectancy_r')}R",
                   recent.get("trades", 0) >= c.min_recent_trades and (recent.get("expectancy_r") or 0) > 0),
    }
    taken = money.get("trades", 0)
    ratio = round(taken / m["trades"], 2) if m.get("trades") else 0.0
    account_checks = {
        "not_ruined": (money.get("ruined"), money.get("ruined") is False),
        "max_drawdown_pct": (money.get("max_drawdown_pct"),
                             money.get("max_drawdown_pct") is not None and money["max_drawdown_pct"] <= c.max_account_drawdown_pct),
        "trade_ratio": (ratio, ratio >= c.min_account_trade_ratio),
        "final_balance": (money.get("final_balance"), (money.get("final_balance") or 0) > settings.balance),
    }
    edge_ok = all(ok for _, ok in edge_checks.values())
    account_ok = all(ok for _, ok in account_checks.values())
    verdict = "aprobada" if edge_ok and account_ok else "edge sin cuenta" if edge_ok else "rechazada"
    return {
        "strategy_id": strategy.strategy_id, "spec": spec, "timeframe": strategy.timeframe,
        "period": full.period, "verdict": verdict,
        "edge_checks": {k: {"value": v, "ok": ok} for k, (v, ok) in edge_checks.items()},
        "account_checks": {k: {"value": v, "ok": ok} for k, (v, ok) in account_checks.items()},
        "metrics": {k: m.get(k) for k in ("trades", "win_rate", "expectancy_r", "total_r", "profit_factor",
                                         "max_drawdown_r", "longest_losing_streak", "by_year")},
        "long": {k: longs.get(k) for k in ("trades", "expectancy_r", "profit_factor")},
        "short": {k: shorts.get(k) for k in ("trades", "expectancy_r", "profit_factor")},
        "walk_forward": [{"fold": f["fold"], "start": f["start"][:10], "end": f["end"][:10],
                          "trades": f["metrics"].get("trades"), "expectancy_r": f["metrics"].get("expectancy_r")}
                         for f in folds],
        "random_baseline": baseline,
        "recent": {k: recent.get(k) for k in ("trades", "expectancy_r", "profit_factor")},
        "account": {k: money.get(k) for k in ("initial_balance", "final_balance", "return_pct", "max_drawdown_pct",
                                              "ruined", "trades", "median_risk_pct_per_trade")},
        "balance_needed": needed,
    }


def run_lab(plan: Dict[str, Any], settings: LabSettings, *, base_dir: str = ".") -> List[Dict[str, Any]]:
    """``plan``: {"data": {"H1": "path.csv", ...}, "candidates": [spec, ...]}."""
    from .data import load_csv

    cache: Dict[str, pd.DataFrame] = {}
    results = []
    for spec in plan["candidates"]:
        tf = build_strategy(spec).timeframe
        path = plan["data"].get(tf)
        if not path:
            results.append({"strategy_id": build_strategy(spec).strategy_id, "spec": spec, "timeframe": tf,
                            "verdict": "sin datos", "error": f"no {tf} data in the plan"})
            continue
        if path not in cache:
            cache[path] = load_csv(str(Path(base_dir) / path))
        results.append(evaluate(spec, cache[path], settings))
    order = {"aprobada": 0, "edge sin cuenta": 1, "rechazada": 2, "sin datos": 3}
    results.sort(key=lambda r: (order.get(r["verdict"], 9), -((r.get("metrics") or {}).get("expectancy_r") or -9)))
    return results


def write_reports(results: List[Dict[str, Any]], settings: LabSettings, out_dir: str) -> Dict[str, str]:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    meta = {"generated": stamp, "criteria": asdict(settings.criteria),
            "account": {"balance": settings.balance, "risk_pct": settings.risk_pct,
                        "min_lot_max_risk_pct": settings.min_lot_max_risk_pct, "ruin_pct": settings.ruin_pct},
            "filters": settings.filters.as_dict(), "costs": asdict(settings.costs)}
    (out / "lab-results.json").write_text(json.dumps({"meta": meta, "results": results}, indent=2, default=str),
                                          encoding="utf-8")
    fields = ["strategy_id", "timeframe", "verdict", "trades", "expectancy_r", "profit_factor", "t_stat",
              "positive_folds", "random_max", "recent", "long_exp", "short_exp", "acct_final", "acct_max_dd",
              "acct_trade_ratio", "balance_needed_risk", "balance_needed_cap", "period"]
    rows = []
    for r in results:
        if "edge_checks" not in r:
            rows.append({"strategy_id": r["strategy_id"], "timeframe": r["timeframe"], "verdict": r["verdict"]})
            continue
        e, a, need = r["edge_checks"], r["account_checks"], r["balance_needed"]
        rows.append({
            "strategy_id": r["strategy_id"], "timeframe": r["timeframe"], "verdict": r["verdict"],
            "trades": r["metrics"]["trades"], "expectancy_r": r["metrics"]["expectancy_r"],
            "profit_factor": r["metrics"]["profit_factor"], "t_stat": e["t_stat"]["value"],
            "positive_folds": e["positive_folds"]["value"], "random_max": e["beats_random"]["value"],
            "recent": e["recent"]["value"], "long_exp": r["long"]["expectancy_r"], "short_exp": r["short"]["expectancy_r"],
            "acct_final": a["final_balance"]["value"], "acct_max_dd": a["max_drawdown_pct"]["value"],
            "acct_trade_ratio": a["trade_ratio"]["value"],
            "balance_needed_risk": (need.get("risk_pct") or {}).get("median"),
            "balance_needed_cap": (need.get("min_lot_cap_pct") or {}).get("median"),
            "period": f"{r['period']['start'][:10]} a {r['period']['end'][:10]}",
        })
    with open(out / "lab-ranking.csv", "w", newline="", encoding="utf-8-sig") as fh:
        writer = csv.DictWriter(fh, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)

    def mark(ok: bool) -> str:
        return "✅" if ok else "❌"

    lines = [f"# Lab de estrategias XAUUSD · {stamp}", "",
             f"Cuenta simulada: {settings.balance:g} USD, riesgo {settings.risk_pct:g}% por operación, "
             f"tope del lote mínimo {settings.min_lot_max_risk_pct}%, ruina al {settings.ruin_pct:g}%.",
             "Criterios fijados antes de correr: " + ", ".join(f"{k}={v}" for k, v in asdict(settings.criteria).items()),
             "", "| Estrategia | TF | Veredicto | Trades | E[R] | PF | t | Folds+ | Aleatorio máx | Últimos 12m | Saldo necesario (riesgo / tope) |",
             "|---|---|---|---|---|---|---|---|---|---|---|"]
    for row in rows:
        if "trades" not in row:
            lines.append(f"| {row['strategy_id']} | {row['timeframe']} | {row['verdict']} | | | | | | | | |")
            continue
        lines.append(f"| {row['strategy_id']} | {row['timeframe']} | **{row['verdict']}** | {row['trades']} | "
                     f"{row['expectancy_r']} | {row['profit_factor']} | {row['t_stat']} | {row['positive_folds']} | "
                     f"{row['random_max']} | {row['recent']} | {row['balance_needed_risk']} / {row['balance_needed_cap']} |")
    lines += ["", "## Detalle", ""]
    for r in results:
        if "edge_checks" not in r:
            continue
        lines.append(f"### {r['strategy_id']} ({r['timeframe']}) · {r['verdict']}")
        lines.append("Edge: " + " · ".join(f"{k} {v['value']} {mark(v['ok'])}" for k, v in r["edge_checks"].items()))
        lines.append("Cuenta: " + " · ".join(f"{k} {v['value']} {mark(v['ok'])}" for k, v in r["account_checks"].items()))
        lines.append(f"Compras: {r['long']} · Ventas: {r['short']}")
        lines.append("Walk-forward: " + " · ".join(f"{f['start']}→{f['end']} {f['trades']}t {f['expectancy_r']}R" for f in r["walk_forward"]))
        lines.append("")
    lines.append("Resultados históricos con spread de cada barra; no incluyen swaps, slippage extra ni noticias. "
                 "No garantizan resultados futuros. Ninguna estrategia entra al runner sin veredicto «aprobada».")
    (out / "LAB.md").write_text("\n".join(lines), encoding="utf-8")
    return {"json": str(out / "lab-results.json"), "csv": str(out / "lab-ranking.csv"), "md": str(out / "LAB.md")}
