"""
Causal indicators on OHLC DataFrames.

Every value at row ``i`` depends only on rows ``0..i``, so a strategy that
reads row ``i`` never sees later bars. The backtester relies on this to run
the live strategy code without look-ahead.
"""

import pandas as pd


def ema(series: pd.Series, period: int) -> pd.Series:
    """Exponential moving average; NaN until ``period`` values are available."""
    out = series.ewm(span=period, adjust=False).mean()
    out.iloc[: period - 1] = float("nan")
    return out


def true_range(df: pd.DataFrame) -> pd.Series:
    prev_close = df["close"].shift(1)
    ranges = pd.concat([
        df["high"] - df["low"],
        (df["high"] - prev_close).abs(),
        (df["low"] - prev_close).abs(),
    ], axis=1)
    return ranges.max(axis=1)


def atr(df: pd.DataFrame, period: int = 14) -> pd.Series:
    """Average true range with Wilder smoothing."""
    out = true_range(df).ewm(alpha=1.0 / period, adjust=False).mean()
    out.iloc[:period] = float("nan")
    return out


def donchian_high(df: pd.DataFrame, period: int) -> pd.Series:
    """Highest high of the ``period`` bars *before* each row (the row itself excluded)."""
    return df["high"].shift(1).rolling(period, min_periods=period).max()


def donchian_low(df: pd.DataFrame, period: int) -> pd.Series:
    """Lowest low of the ``period`` bars *before* each row (the row itself excluded)."""
    return df["low"].shift(1).rolling(period, min_periods=period).min()
