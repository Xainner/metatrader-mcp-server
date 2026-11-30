"""
Runner journal: one SQLite file with every evaluation decision.

Kept apart from the MCP state database (request registry, reservations):
the journal explains why the runner did or did not trade; the MCP state
remains the authority on what was sent to the broker.
"""

import json
import sqlite3
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

SCHEMA = """
CREATE TABLE IF NOT EXISTS cursors (
    strategy_id TEXT NOT NULL,
    symbol TEXT NOT NULL,
    last_bar_time TEXT NOT NULL,
    updated_at REAL NOT NULL,
    PRIMARY KEY (strategy_id, symbol)
);
CREATE TABLE IF NOT EXISTS decisions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at REAL NOT NULL,
    mode TEXT NOT NULL,
    strategy_id TEXT NOT NULL,
    symbol TEXT NOT NULL,
    bar_time TEXT NOT NULL,
    direction TEXT,
    action TEXT NOT NULL,
    reason TEXT,
    request_id TEXT,
    candidate TEXT,
    result TEXT
);
CREATE INDEX IF NOT EXISTS decisions_by_strategy ON decisions (strategy_id, created_at);
CREATE TABLE IF NOT EXISTS kv (
    key TEXT PRIMARY KEY,
    value TEXT
);
CREATE TABLE IF NOT EXISTS days (
    day TEXT PRIMARY KEY,
    start_balance REAL,
    halted INTEGER NOT NULL DEFAULT 0,
    halt_reason TEXT
);
CREATE TABLE IF NOT EXISTS rounds (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at REAL NOT NULL,
    start_balance REAL NOT NULL,
    last_balance REAL NOT NULL,
    peak_balance REAL NOT NULL,
    low_balance REAL NOT NULL,
    max_drawdown_pct REAL NOT NULL DEFAULT 0,
    trades INTEGER NOT NULL DEFAULT 0,
    wins INTEGER NOT NULL DEFAULT 0,
    net REAL NOT NULL DEFAULT 0,
    ended_at REAL,
    end_balance REAL,
    end_reason TEXT
);
CREATE TABLE IF NOT EXISTS paper_positions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    strategy_id TEXT NOT NULL,
    direction TEXT NOT NULL,
    volume REAL NOT NULL,
    entry_price REAL NOT NULL,
    stop_loss REAL NOT NULL,
    take_profit REAL NOT NULL,
    opened_at REAL NOT NULL,
    request_id TEXT,
    closed_at REAL,
    exit_price REAL,
    exit_reason TEXT,
    pnl REAL
);
"""

# Actions recorded in ``decisions.action``.
SIGNAL = "signal"          # candidate produced (always followed by one of the below)
SKIPPED = "skipped"        # filters, limits, stale bar, existing position...
REJECTED = "rejected"      # preview or broker refused it
SHADOW = "shadow"          # would have been sent (shadow mode)
SENT = "sent"              # order request sent; result attached
ERROR = "error"            # unexpected failure while handling the candidate


class Journal:
    def __init__(self, path: str):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(str(self.path), isolation_level=None, check_same_thread=False)
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.executescript(SCHEMA)

    def close(self) -> None:
        self._db.close()

    # Cursors: each closed bar is evaluated once per strategy, across restarts.
    def last_bar(self, strategy_id: str, symbol: str) -> Optional[str]:
        row = self._db.execute("SELECT last_bar_time FROM cursors WHERE strategy_id=? AND symbol=?",
                               (strategy_id, symbol)).fetchone()
        return row[0] if row else None

    def set_last_bar(self, strategy_id: str, symbol: str, bar_time: str) -> None:
        self._db.execute(
            "INSERT INTO cursors (strategy_id, symbol, last_bar_time, updated_at) VALUES (?,?,?,?) "
            "ON CONFLICT(strategy_id, symbol) DO UPDATE SET last_bar_time=excluded.last_bar_time, updated_at=excluded.updated_at",
            (strategy_id, symbol, bar_time, time.time()))

    def record(self, *, mode: str, strategy_id: str, symbol: str, bar_time: str, action: str,
               direction: Optional[str] = None, reason: Optional[str] = None, request_id: Optional[str] = None,
               candidate: Optional[Dict[str, Any]] = None, result: Optional[Dict[str, Any]] = None) -> int:
        cur = self._db.execute(
            "INSERT INTO decisions (created_at, mode, strategy_id, symbol, bar_time, direction, action, reason, request_id, candidate, result) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (time.time(), mode, strategy_id, symbol, bar_time, direction, action, reason, request_id,
             json.dumps(candidate, default=str) if candidate is not None else None,
             json.dumps(result, default=str) if result is not None else None))
        return int(cur.lastrowid)

    def entries_since(self, strategy_id: str, symbol: str, since_epoch: float, *, mode: str) -> int:
        """Entries counted against the daily limit: sent orders (demo) or shadow entries (shadow)."""
        action = SENT if mode == "demo" else SHADOW
        row = self._db.execute(
            "SELECT COUNT(*) FROM decisions WHERE strategy_id=? AND symbol=? AND action=? AND created_at>=?",
            (strategy_id, symbol, action, since_epoch)).fetchone()
        return int(row[0])

    def get(self, key: str) -> Optional[str]:
        row = self._db.execute("SELECT value FROM kv WHERE key=?", (key,)).fetchone()
        return row[0] if row else None

    def put(self, key: str, value: str) -> None:
        self._db.execute("INSERT INTO kv (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                         (key, value))

    def decisions(self, *, since_epoch: float = 0.0, until_epoch: Optional[float] = None,
                  strategy_id: Optional[str] = None, limit: int = 1000) -> List[Dict[str, Any]]:
        sql = "SELECT id, created_at, mode, strategy_id, symbol, bar_time, direction, action, reason, request_id, candidate, result FROM decisions WHERE created_at>=?"
        args: List[Any] = [since_epoch]
        if until_epoch is not None:
            sql += " AND created_at<?"
            args.append(until_epoch)
        if strategy_id:
            sql += " AND strategy_id=?"
            args.append(strategy_id)
        sql += " ORDER BY id DESC LIMIT ?"
        args.append(limit)
        keys = ["id", "created_at", "mode", "strategy_id", "symbol", "bar_time", "direction", "action", "reason", "request_id", "candidate", "result"]
        out = []
        for row in self._db.execute(sql, args).fetchall():
            item = dict(zip(keys, row))
            for k in ("candidate", "result"):
                if item[k]:
                    item[k] = json.loads(item[k])
            out.append(item)
        return out

    def strategy_ids(self) -> List[str]:
        rows = self._db.execute("SELECT DISTINCT strategy_id FROM cursors UNION SELECT DISTINCT strategy_id FROM decisions").fetchall()
        return sorted(r[0] for r in rows)

    # Daily state: starting balance and halt flag for the daily loss stop.
    def day(self, day: str) -> Dict[str, Any]:
        row = self._db.execute("SELECT start_balance, halted, halt_reason FROM days WHERE day=?", (day,)).fetchone()
        if not row:
            return {"day": day, "start_balance": None, "halted": False, "halt_reason": None}
        return {"day": day, "start_balance": row[0], "halted": bool(row[1]), "halt_reason": row[2]}

    def start_day(self, day: str, balance: float) -> None:
        self._db.execute("INSERT OR IGNORE INTO days (day, start_balance) VALUES (?, ?)", (day, balance))

    def halt_day(self, day: str, reason: str) -> None:
        self._db.execute("UPDATE days SET halted=1, halt_reason=? WHERE day=?", (reason, day))

    # Rounds: one per account refill, to compare attempts that start from the same balance.
    _ROUND_KEYS = ["id", "started_at", "start_balance", "last_balance", "peak_balance", "low_balance",
                   "max_drawdown_pct", "trades", "wins", "net", "ended_at", "end_balance", "end_reason"]

    def rounds(self) -> List[Dict[str, Any]]:
        rows = self._db.execute(f"SELECT {', '.join(self._ROUND_KEYS)} FROM rounds ORDER BY id").fetchall()
        return [dict(zip(self._ROUND_KEYS, r)) for r in rows]

    def current_round(self) -> Optional[Dict[str, Any]]:
        row = self._db.execute(f"SELECT {', '.join(self._ROUND_KEYS)} FROM rounds WHERE ended_at IS NULL "
                               "ORDER BY id DESC LIMIT 1").fetchone()
        return dict(zip(self._ROUND_KEYS, row)) if row else None

    def start_round(self, balance: float, at: Optional[float] = None) -> Dict[str, Any]:
        self._db.execute("INSERT INTO rounds (started_at, start_balance, last_balance, peak_balance, low_balance) "
                         "VALUES (?,?,?,?,?)", (at or time.time(), balance, balance, balance, balance))
        return self.current_round()

    def round_balance(self, round_id: int, balance: float) -> None:
        self._db.execute(
            "UPDATE rounds SET last_balance=?, peak_balance=MAX(peak_balance, ?), low_balance=MIN(low_balance, ?), "
            "max_drawdown_pct=MAX(max_drawdown_pct, (MAX(peak_balance, ?) - ?) * 100.0 / MAX(peak_balance, ?)) WHERE id=?",
            (balance, balance, balance, balance, balance, balance, round_id))

    def round_trade(self, round_id: int, net: float) -> None:
        self._db.execute("UPDATE rounds SET trades=trades+1, wins=wins+?, net=net+? WHERE id=?",
                         (1 if net > 0 else 0, net, round_id))

    def end_round(self, round_id: int, reason: str, at: Optional[float] = None) -> Dict[str, Any]:
        self._db.execute("UPDATE rounds SET ended_at=?, end_balance=last_balance, end_reason=? WHERE id=?",
                         (at or time.time(), reason, round_id))
        return next(r for r in self.rounds() if r["id"] == round_id)

    # Paper positions: virtual trades of a shadow runner, closed against live quotes.
    _PAPER_KEYS = ["id", "strategy_id", "direction", "volume", "entry_price", "stop_loss", "take_profit", "opened_at",
                   "request_id", "closed_at", "exit_price", "exit_reason", "pnl"]

    def open_paper(self, *, strategy_id: str, direction: str, volume: float, entry_price: float, stop_loss: float,
                   take_profit: float, request_id: Optional[str]) -> int:
        cur = self._db.execute(
            "INSERT INTO paper_positions (strategy_id, direction, volume, entry_price, stop_loss, take_profit, opened_at, request_id) "
            "VALUES (?,?,?,?,?,?,?,?)", (strategy_id, direction, volume, entry_price, stop_loss, take_profit, time.time(), request_id))
        return int(cur.lastrowid)

    def paper_positions(self, *, open_only: bool = True, strategy_id: Optional[str] = None,
                        since_epoch: float = 0.0) -> List[Dict[str, Any]]:
        sql = f"SELECT {', '.join(self._PAPER_KEYS)} FROM paper_positions WHERE opened_at>=?"
        args: List[Any] = [since_epoch]
        if open_only:
            sql += " AND closed_at IS NULL"
        if strategy_id:
            sql += " AND strategy_id=?"
            args.append(strategy_id)
        return [dict(zip(self._PAPER_KEYS, r)) for r in self._db.execute(sql + " ORDER BY id", args).fetchall()]

    def close_paper(self, position_id: int, *, exit_price: float, reason: str, pnl: float) -> None:
        self._db.execute("UPDATE paper_positions SET closed_at=?, exit_price=?, exit_reason=?, pnl=? WHERE id=?",
                         (time.time(), exit_price, reason, pnl, position_id))
