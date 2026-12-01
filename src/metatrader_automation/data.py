"""
Historical bars: export from the MetaTrader 5 terminal and load from CSV.

MetaTrader 5 timestamps bars in trade-server time. ``server_utc_offset_seconds``
converts them to UTC (Exness servers run on UTC, offset 0). Strategies and
filters work in UTC, so a wrong offset shifts every session window.
"""

import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterable, Mapping, Optional

import pandas as pd

logger = logging.getLogger(__name__)

COLUMNS = ["open", "high", "low", "close", "tick_volume", "spread"]


def bars_from_rows(rows: Iterable[Mapping], *, server_utc_offset_seconds: int = 0) -> pd.DataFrame:
    """Build the strategy DataFrame from ``copy_rates_*`` rows or ``candles/v1`` bars (server-time epoch)."""
    df = pd.DataFrame(list(rows))
    if df.empty:
        return pd.DataFrame(columns=COLUMNS, index=pd.DatetimeIndex([], tz="UTC", name="time"))
    df["time"] = pd.to_datetime(df["time"].astype("int64") - int(server_utc_offset_seconds), unit="s", utc=True)
    df = df.drop_duplicates("time", keep="last").set_index("time").sort_index()
    for col in COLUMNS:
        if col not in df:
            df[col] = float("nan")
    return df[COLUMNS].astype(float)


def load_csv(path: str) -> pd.DataFrame:
    """Load bars saved by :func:`save_csv` (UTC ISO times)."""
    df = pd.read_csv(path)
    df["time"] = pd.to_datetime(df["time"], utc=True)
    df = df.drop_duplicates("time", keep="last").set_index("time").sort_index()
    for col in COLUMNS:
        if col not in df:
            df[col] = float("nan")
    return df[COLUMNS].astype(float)


def save_csv(bars: pd.DataFrame, path: str) -> None:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    out = bars.copy()
    out.index = out.index.map(lambda t: t.isoformat())
    out.index.name = "time"
    out.to_csv(path)


def export_from_terminal(*, symbol: str, timeframe: str, start: datetime, end: Optional[datetime] = None,
                         terminal_path: Optional[str] = None, server_utc_offset_seconds: int = 0,
                         chunk_days: int = 30) -> pd.DataFrame:
    """
    Read bars with ``copy_rates_range`` in chunks. Read-only: no orders.

    The terminal returns at most the history it has downloaded and the
    "Max bars in chart" setting allows; the result states what was obtained.
    """
    import MetaTrader5 as mt5

    tf = getattr(mt5, f"TIMEFRAME_{timeframe.upper()}")
    kwargs = {"path": terminal_path} if terminal_path else {}
    if not mt5.initialize(**kwargs):
        raise RuntimeError(f"MetaTrader 5 initialize failed: {mt5.last_error()}")
    try:
        if not mt5.symbol_select(symbol, True):
            raise RuntimeError(f"Symbol {symbol!r} not available: {mt5.last_error()}")
        end = end or datetime.now(timezone.utc)
        offset = timedelta(seconds=server_utc_offset_seconds)
        frames = []
        cursor = start
        while cursor < end:
            stop = min(cursor + timedelta(days=chunk_days), end)
            rates = mt5.copy_rates_range(symbol, tf, cursor + offset, stop + offset)
            if rates is not None and len(rates):
                names = rates.dtype.names
                frames.append(bars_from_rows(({n: r[n].item() for n in names} for r in rates),
                                             server_utc_offset_seconds=server_utc_offset_seconds))
            else:
                logger.info("no bars for %s %s %s-%s (%s)", symbol, timeframe, cursor, stop, mt5.last_error())
            cursor = stop
    finally:
        mt5.shutdown()
    if not frames:
        return bars_from_rows([])
    bars = pd.concat(frames)
    return bars[~bars.index.duplicated(keep="last")].sort_index()
