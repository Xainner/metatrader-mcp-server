"""
Trade and equity charts rendered from MetaTrader 5 bars (PNG, matplotlib Agg).

The Python API of MetaTrader 5 cannot capture terminal charts, so the
runner draws its own from the same closed bars it evaluates: candles,
entry / stop / target lines, the indicator columns the strategy used, the
signal bar and, for a closed trade, the exit.
"""

from pathlib import Path
from typing import Iterable, List, Optional, Sequence, Tuple

import pandas as pd

BG, FG, GRID = "#0f1218", "#d7dbe3", "#252b36"
UP, DOWN = "#26a69a", "#ef5350"
ENTRY, STOP, TARGET, EXIT = "#4c8dff", "#ef5350", "#26a69a", "#ffca28"
OVERLAY_COLORS = ["#ab7df8", "#ffb74d", "#4dd0e1", "#f06292"]


def _figure(size):
    """A figure without pyplot: safe to render from the notifier's background thread."""
    from matplotlib.figure import Figure

    fig = Figure(figsize=size, dpi=110)
    return fig, fig.subplots()


def render_trade_chart(prepared: pd.DataFrame, *, path: str, title: str, direction: str, entry: float,
                       stop_loss: float, take_profit: float, signal_time: Optional[pd.Timestamp] = None,
                       exit_price: Optional[float] = None, exit_time: Optional[pd.Timestamp] = None,
                       overlays: Sequence[str] = (), bars: int = 80, subtitle: str = "") -> str:
    """Candles with the trade levels; returns ``path``."""
    from matplotlib.patches import Rectangle

    df = prepared.tail(bars)
    if df.empty:
        raise ValueError("no bars to draw")
    x = list(range(len(df)))
    fig, ax = _figure((11, 5.6))
    fig.patch.set_facecolor(BG)
    ax.set_facecolor(BG)
    width = 0.6
    for i, (_, row) in zip(x, df.iterrows()):
        color = UP if row["close"] >= row["open"] else DOWN
        ax.vlines(i, row["low"], row["high"], color=color, linewidth=0.9)
        low, high = sorted((row["open"], row["close"]))
        ax.add_patch(Rectangle((i - width / 2, low), width, max(high - low, 1e-9), color=color))
    for n, col in enumerate(c for c in overlays if c in df):
        ax.plot(x, df[col].to_numpy(), color=OVERLAY_COLORS[n % len(OVERLAY_COLORS)], linewidth=1.1, label=col, alpha=0.9)

    def pos(when: Optional[pd.Timestamp]) -> Optional[int]:
        if when is None:
            return None
        return min(int(df.index.searchsorted(pd.Timestamp(when))), len(df) - 1)

    start = pos(signal_time) if signal_time is not None else len(df) - 1
    end = len(df) - 1 + 3
    reward_color, risk_color = (TARGET, STOP)
    ax.fill_between([start, end], entry, take_profit, color=reward_color, alpha=0.12)
    ax.fill_between([start, end], entry, stop_loss, color=risk_color, alpha=0.12)
    for level, color, label in ((entry, ENTRY, "Entrada"), (stop_loss, STOP, "SL"), (take_profit, TARGET, "TP")):
        ax.axhline(level, color=color, linewidth=1.2, linestyle="--" if label != "Entrada" else "-")
        ax.text(end + 0.3, level, f"{label} {level:.2f}", color=color, va="center", fontsize=8.5, zorder=6,
                bbox={"facecolor": BG, "edgecolor": "none", "pad": 1.5})
    if signal_time is not None:
        ax.annotate("▲" if direction == "BUY" else "▼", (start, df["low"].iloc[start] if direction == "BUY" else df["high"].iloc[start]),
                    color=ENTRY, ha="center", va="top" if direction == "BUY" else "bottom", fontsize=13)
    if exit_price is not None:
        xe = pos(exit_time) if exit_time is not None else len(df) - 1
        ax.scatter([xe], [exit_price], color=EXIT, s=60, zorder=5, label=f"Salida {exit_price:.2f}")
    ax.set_xlim(-1, end + max(10, len(df) // 7))
    lows = [df["low"].min(), stop_loss, take_profit, entry]
    highs = [df["high"].max(), stop_loss, take_profit, entry]
    pad = (max(highs) - min(lows)) * 0.06 or 1.0
    ax.set_ylim(min(lows) - pad, max(highs) + pad)
    ticks = x[:: max(1, len(x) // 8)]
    ax.set_xticks(ticks)
    ax.set_xticklabels([df.index[i].strftime("%d %H:%M") for i in ticks], color=FG, fontsize=8)
    ax.tick_params(colors=FG, labelsize=8)
    ax.grid(color=GRID, linewidth=0.6)
    for spine in ax.spines.values():
        spine.set_color(GRID)
    ax.set_title(title, color=FG, fontsize=11, loc="left", pad=20 if subtitle else 6)
    if subtitle:
        ax.text(0, 1.012, subtitle, transform=ax.transAxes, color="#8a93a6", fontsize=8.5, va="bottom")
    if overlays or exit_price is not None:
        leg = ax.legend(loc="upper left", fontsize=7.5, facecolor=BG, edgecolor=GRID)
        for text in leg.get_texts():
            text.set_color(FG)
    ax.text(0.995, 0.01, "UTC · datos MT5", transform=ax.transAxes, color="#5c6577", fontsize=7, ha="right")
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    fig.tight_layout()
    fig.savefig(path, facecolor=BG)
    return path


def render_equity_chart(points: Iterable[Tuple[pd.Timestamp, float]], *, path: str, title: str) -> str:
    """Step line of the balance after each closed trade."""
    pts: List[Tuple[pd.Timestamp, float]] = sorted(points)
    if not pts:
        raise ValueError("no balance points")
    times, values = zip(*pts)
    fig, ax = _figure((10, 4.2))
    fig.patch.set_facecolor(BG)
    ax.set_facecolor(BG)
    ax.step(times, values, where="post", color=ENTRY, linewidth=1.6)
    ax.fill_between(times, values, min(values), step="post", color=ENTRY, alpha=0.12)
    ax.axhline(values[0], color="#5c6577", linewidth=0.8, linestyle=":")
    ax.tick_params(colors=FG, labelsize=8)
    ax.grid(color=GRID, linewidth=0.6)
    for spine in ax.spines.values():
        spine.set_color(GRID)
    ax.set_title(title, color=FG, fontsize=11, loc="left")
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    fig.autofmt_xdate()
    fig.tight_layout()
    fig.savefig(path, facecolor=BG)
    return path
