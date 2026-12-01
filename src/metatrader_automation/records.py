"""
Plain records of the runner for the owner: CSV files appended as events
happen and a weekly Excel workbook.

CSV: comma separated, dot decimals, UTF-8 with BOM (Excel opens it with
accents intact). The journal and the account deals remain the source of
truth; these files are copies for reading and spreadsheets.
"""

import csv
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

TRADE_FIELDS = ["close_time_utc", "strategy_id", "direction", "volume", "entry_price", "stop_loss", "take_profit",
                "exit_price", "exit_reason", "profit", "commission", "swap", "net", "r_multiple", "balance_after",
                "position_id", "request_id", "mode"]
DECISION_FIELDS = ["time_utc", "mode", "strategy_id", "bar_time", "direction", "action", "reason", "request_id",
                   "reference_price", "stop_loss", "take_profit", "volume"]

DEAL_REASONS = {0: "manual", 1: "móvil", 2: "web", 3: "bot", 4: "SL", 5: "TP", 6: "stop out", 7: "rollover"}


def _append(path: Path, fields: List[str], row: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    new = not path.exists()
    with open(path, "a", newline="", encoding="utf-8-sig" if new else "utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=fields, extrasaction="ignore")
        if new:
            writer.writeheader()
        writer.writerow({k: row.get(k, "") for k in fields})


class Records:
    def __init__(self, directory: str):
        self.dir = Path(directory)

    @property
    def trades_csv(self) -> Path:
        return self.dir / "trades.csv"

    @property
    def decisions_csv(self) -> Path:
        return self.dir / "decisiones.csv"

    def trade(self, row: Dict[str, Any]) -> None:
        _append(self.trades_csv, TRADE_FIELDS, row)

    def decision(self, row: Dict[str, Any]) -> None:
        _append(self.decisions_csv, DECISION_FIELDS, row)

    def read_trades(self) -> List[Dict[str, str]]:
        if not self.trades_csv.exists():
            return []
        with open(self.trades_csv, encoding="utf-8-sig", newline="") as fh:
            return list(csv.DictReader(fh))


def _num(value: Any) -> Any:
    try:
        return float(value)
    except (TypeError, ValueError):
        return value


ROUND_FIELDS = ["ronda", "inicio_utc", "fin_utc", "dias", "saldo_inicial", "saldo_final", "cambio_pct", "saldo_max",
                "saldo_min", "drawdown_max_pct", "operaciones", "ganadas", "neto", "motivo_fin"]


def round_rows(rounds: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    rows = []
    for r in rounds:
        end_balance = r["end_balance"] if r.get("ended_at") else r["last_balance"]
        end_time = r.get("ended_at")
        days = ((end_time or datetime.now(timezone.utc).timestamp()) - r["started_at"]) / 86400
        rows.append({"ronda": r["id"], "inicio_utc": utc_iso(r["started_at"]), "fin_utc": utc_iso(end_time) if end_time else "en curso",
                     "dias": round(days, 1), "saldo_inicial": r["start_balance"], "saldo_final": end_balance,
                     "cambio_pct": round((end_balance / r["start_balance"] - 1) * 100, 1) if r["start_balance"] else None,
                     "saldo_max": r["peak_balance"], "saldo_min": r["low_balance"],
                     "drawdown_max_pct": round(r["max_drawdown_pct"], 1), "operaciones": r["trades"], "ganadas": r["wins"],
                     "neto": round(r["net"], 2), "motivo_fin": r.get("end_reason") or ""})
    return rows


def build_workbook(path: str, *, trades: Iterable[Dict[str, Any]], decisions: Iterable[Dict[str, Any]],
                   period: str, start_balance: Optional[float], rounds: Optional[Iterable[Dict[str, Any]]] = None) -> str:
    """Excel with Resumen, Operaciones, Decisiones, Saldo (with a line chart) and, when given, Rondas."""
    from openpyxl import Workbook
    from openpyxl.chart import LineChart, Reference
    from openpyxl.styles import Font, PatternFill
    from openpyxl.utils import get_column_letter

    trades = [dict(t) for t in trades]
    decisions = [dict(d) for d in decisions]
    wb = Workbook()
    head = Font(bold=True, color="FFFFFF")
    fill = PatternFill("solid", fgColor="1F2937")

    def sheet(ws, fields, rows):
        ws.append(fields)
        for cell in ws[1]:
            cell.font, cell.fill = head, fill
        for row in rows:
            ws.append([_num(row.get(f, "")) for f in fields])
        for i, field in enumerate(fields, 1):
            ws.column_dimensions[get_column_letter(i)].width = max(12, min(40, len(field) + 4))
        ws.freeze_panes = "A2"

    summary = wb.active
    summary.title = "Resumen"
    per: Dict[str, Dict[str, float]] = {}
    for t in trades:
        s = per.setdefault(t["strategy_id"], {"operaciones": 0, "ganadas": 0, "neto": 0.0, "r_total": 0.0})
        s["operaciones"] += 1
        net = float(t.get("net") or 0)
        s["neto"] += net
        s["ganadas"] += 1 if net > 0 else 0
        s["r_total"] += float(t.get("r_multiple") or 0)
    summary.append([f"Periodo {period}"])
    summary.append([f"Saldo inicial {start_balance:.2f}" if start_balance is not None else "Saldo inicial desconocido"])
    summary.append([])
    rows = [{"estrategia": k, "operaciones": v["operaciones"], "ganadas": v["ganadas"],
             "% acierto": round(v["ganadas"] / v["operaciones"] * 100, 1) if v["operaciones"] else 0,
             "neto": round(v["neto"], 2), "R total": round(v["r_total"], 2)} for k, v in sorted(per.items())]
    fields = ["estrategia", "operaciones", "ganadas", "% acierto", "neto", "R total"]
    summary.append(fields)
    for cell in summary[4]:
        cell.font, cell.fill = head, fill
    for r in rows:
        summary.append([r[f] for f in fields])
    counts: Dict[str, int] = {}
    for d in decisions:
        counts[d.get("action", "")] = counts.get(d.get("action", ""), 0) + 1
    summary.append([])
    summary.append(["Decisiones del runner"] + [f"{k}: {v}" for k, v in sorted(counts.items())])
    summary.column_dimensions["A"].width = 28

    sheet(wb.create_sheet("Operaciones"), TRADE_FIELDS, trades)
    sheet(wb.create_sheet("Decisiones"), DECISION_FIELDS, decisions)

    equity = wb.create_sheet("Saldo")
    equity.append(["cierre_utc", "saldo"])
    balance_rows = [(t["close_time_utc"], _num(t.get("balance_after"))) for t in trades if t.get("balance_after") not in ("", None)]
    for when, bal in balance_rows:
        equity.append([when, bal])
    equity.column_dimensions["A"].width = 26
    if len(balance_rows) >= 2:
        chart = LineChart()
        chart.title, chart.y_axis.title, chart.height, chart.width = "Saldo tras cada cierre", "USD", 8, 18
        chart.add_data(Reference(equity, min_col=2, min_row=1, max_row=len(balance_rows) + 1), titles_from_data=True)
        equity.add_chart(chart, "D2")

    if rounds is not None:
        sheet(wb.create_sheet("Rondas"), ROUND_FIELDS, round_rows(rounds))

    Path(path).parent.mkdir(parents=True, exist_ok=True)
    wb.save(path)
    return path


def utc_iso(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
