"""Synthetic bars and a fake broker for the automation tests (no terminal)."""

from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd

from metatrader_automation.broker import Broker


def random_walk_bars(n: int, *, freq: str = "15min", start: str = "2026-01-05", seed: int = 1,
                     base: float = 2000.0, vol: float = 1.5, spread: float = 200.0) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    index = pd.date_range(start, periods=n, freq=freq, tz="UTC", name="time")
    closes = base + np.cumsum(rng.normal(0, vol, n))
    opens = np.concatenate([[base], closes[:-1]])
    highs = np.maximum(opens, closes) + rng.uniform(0, vol, n)
    lows = np.minimum(opens, closes) - rng.uniform(0, vol, n)
    return pd.DataFrame({"open": opens, "high": highs, "low": lows, "close": closes,
                         "tick_volume": 100.0, "spread": spread}, index=index)


def bars_from_ohlc(rows: List[tuple], *, start: str = "2026-01-05 08:00", freq: str = "15min", spread: float = 0.0) -> pd.DataFrame:
    index = pd.date_range(start, periods=len(rows), freq=freq, tz="UTC", name="time")
    o, h, l, c = zip(*rows)
    return pd.DataFrame({"open": o, "high": h, "low": l, "close": c, "tick_volume": 1.0, "spread": spread}, index=index)


class FakeBroker(Broker):
    def __init__(self, bars: pd.DataFrame, *, mode: str = "demo", balance: float = 10_000.0,
                 equity: Optional[float] = None, bid: float = 2000.0, ask: float = 2000.2,
                 margin_mode: str = "hedging"):
        self.bars = bars
        self.acct = {"mode": mode, "margin_mode": margin_mode, "login": 1, "server": "Fake-Demo", "balance": balance,
                     "equity": balance if equity is None else equity, "currency": "USD"}
        self.bid, self.ask = bid, ask
        self.positions: Dict[str, List[Dict[str, Any]]] = {}
        self.previews: List[Dict[str, Any]] = []
        self.orders: List[Dict[str, Any]] = []
        self.preview_ready = True
        self.min_lot_loss = None   # set: risk_amount previews fail like a too-small account

    def min_volume(self, symbol):
        return 0.01

    def tick_size(self, symbol):
        return getattr(self, "tick", None)

    def deals(self, since, until=None):
        return list(getattr(self, "deal_list", []))

    def account(self):
        return dict(self.acct)

    def closed_bars(self, symbol, timeframe, count):
        return self.bars.iloc[-count:]

    def quote(self, symbol):
        return {"bid": self.bid, "ask": self.ask, "spread_points": round((self.ask - self.bid) / 0.001), "time": None}

    def own_positions(self, symbol, strategy_id):
        return list(self.positions.get(strategy_id, []))

    def symbol_positions(self, symbol):
        return [p for items in self.positions.values() for p in items]

    def preview(self, **kwargs):
        self.previews.append(kwargs)
        if self.min_lot_loss is not None and kwargs.get("risk_amount") is not None:
            return {"error": True, "data": None,
                    "message": f"risk_amount {kwargs['risk_amount']} is too small for the minimum volume of XAUUSDm "
                               f"(the minimum volume 0.01 would lose {self.min_lot_loss:.2f})"}
        if not self.preview_ready:
            return {"error": True, "message": "Preview found problems: daily loss limit", "data": {"ready": False}}
        args = {"symbol": kwargs["symbol"], "volume": 0.05, "type": kwargs["type"], "stop_loss": kwargs["stop_loss"],
                "take_profit": kwargs["take_profit"], "strategy_id": kwargs["strategy_id"], "preview_id": "pv-1"}
        volume = kwargs.get("volume") or 0.05
        args["volume"] = volume
        loss = -(self.min_lot_loss if self.min_lot_loss is not None else 50.0)
        return {"error": False, "message": "Preview ready",
                "data": {"ready": True, "volume": volume, "loss_at_stop": loss,
                         "send_with": {"tool": "place_market_order", "arguments": args}}}

    def place_market_order(self, **kwargs):
        self.orders.append(kwargs)
        return {"error": False, "status": "done", "retcode": 10009, "message": "Filled", "request_id": kwargs.get("request_id"),
                "verification": "confirmed", "position_id": 77}
