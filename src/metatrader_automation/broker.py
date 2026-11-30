"""
Broker adapter used by the runner.

:class:`MT5Broker` wraps :class:`metatrader_client.MT5Client`, so every order
goes through the fork's preview, request registry and risk guard. The runner
only depends on the small interface below, which tests replace with a fake.
"""

import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

import pandas as pd

from metatrader_client.strategy import strategy_magic

from .data import bars_from_rows

logger = logging.getLogger(__name__)

# ACCOUNT_MARGIN_MODE_RETAIL_NETTING = 0, EXCHANGE = 1, RETAIL_HEDGING = 2
MARGIN_MODES = {0: "netting", 1: "exchange", 2: "hedging"}


class Broker:
    """Interface the runner needs. All prices are the broker's; times are UTC."""

    def account(self) -> Dict[str, Any]:
        """``{"mode": "demo"|"real"|..., "login", "server", "balance", "equity", "currency"}``"""
        raise NotImplementedError

    def closed_bars(self, symbol: str, timeframe: str, count: int) -> pd.DataFrame:
        raise NotImplementedError

    def quote(self, symbol: str) -> Dict[str, Any]:
        """``{"bid", "ask", "spread_points", "time"}``"""
        raise NotImplementedError

    def own_positions(self, symbol: str, strategy_id: str) -> Optional[List[Dict[str, Any]]]:
        """Open positions with the strategy magic, or None if they cannot be read."""
        raise NotImplementedError

    def symbol_positions(self, symbol: str) -> Optional[List[Dict[str, Any]]]:
        """Every open position of the symbol (any magic), or None if they cannot be read."""
        raise NotImplementedError

    def min_volume(self, symbol: str) -> float:
        raise NotImplementedError

    def tick_size(self, symbol: str) -> Optional[float]:
        """Smallest price step of ``symbol`` (stop and target must be multiples of it), or None if unknown."""
        return None

    def deals(self, since: datetime, until: Optional[datetime] = None) -> Optional[List[Dict[str, Any]]]:
        """Account deals (all magics) since ``since``, or None if they cannot be read."""
        raise NotImplementedError

    def preview(self, **kwargs) -> Dict[str, Any]:
        raise NotImplementedError

    def place_market_order(self, **kwargs) -> Dict[str, Any]:
        raise NotImplementedError


class MT5Broker(Broker):
    def __init__(self, client, *, server_utc_offset_seconds: int = 0):
        self.client = client
        self.offset = int(server_utc_offset_seconds)
        self._point: Dict[str, float] = {}

    def account(self) -> Dict[str, Any]:
        import MetaTrader5 as mt5

        info = self.client.account.get_account_info()
        terminal = mt5.terminal_info()
        return {
            # The terminal's "Algo Trading" button and the API switch; without them order_send fails (10027).
            "algo_trading": None if terminal is None else bool(terminal.trade_allowed and not terminal.tradeapi_disabled),
            "mode": self.client.account.get_account_type(),
            "margin_mode": MARGIN_MODES.get(info.get("margin_mode"), f"unknown ({info.get('margin_mode')})"),
            "login": info.get("login"), "server": info.get("server"),
            "balance": float(info.get("balance", 0.0)), "equity": float(info.get("equity", 0.0)),
            "currency": info.get("currency"),
        }

    def closed_bars(self, symbol: str, timeframe: str, count: int) -> pd.DataFrame:
        res = self.client.market.get_candles(symbol=symbol, timeframe=timeframe, count=count, closed_only=True)
        if res.get("error"):
            raise RuntimeError(f"candles {symbol} {timeframe}: {res.get('message')}")
        return bars_from_rows(res["data"]["bars"], server_utc_offset_seconds=self.offset)

    def _point_of(self, symbol: str) -> float:
        if symbol not in self._point:
            info = self.client.market.get_symbol_info(symbol)
            self._point[symbol] = float(info.get("point") or 0.0)
        return self._point[symbol]

    def tick_size(self, symbol: str) -> Optional[float]:
        info = self.client.market.get_symbol_info(symbol)
        tick = float(info.get("trade_tick_size") or 0.0) or float(info.get("point") or 0.0)
        return tick or None

    def quote(self, symbol: str) -> Dict[str, Any]:
        price = self.client.market.get_symbol_price(symbol)
        point = self._point_of(symbol)
        bid, ask = float(price["bid"]), float(price["ask"])
        spread = round((ask - bid) / point) if point else None
        return {"bid": bid, "ask": ask, "spread_points": spread, "time": price.get("time")}

    def own_positions(self, symbol: str, strategy_id: str) -> Optional[List[Dict[str, Any]]]:
        positions = self.symbol_positions(symbol)
        if positions is None:
            return None
        magic = strategy_magic(strategy_id)
        return [p for p in positions if int(p.get("magic", 0) or 0) == magic]

    def symbol_positions(self, symbol: str) -> Optional[List[Dict[str, Any]]]:
        # Read the terminal directly: the DataFrame helpers turn an unreadable
        # listing (None) into an empty one, which must not look like "no positions".
        import MetaTrader5 as mt5

        positions = mt5.positions_get(symbol=symbol)
        if positions is None:
            logger.warning("positions of %s could not be read: %s", symbol, mt5.last_error())
            return None
        return [p._asdict() for p in positions]

    def min_volume(self, symbol: str) -> float:
        info = self.client.market.get_symbol_info(symbol)
        return float(info.get("volume_min") or 0.01)

    def deals(self, since: datetime, until: Optional[datetime] = None) -> Optional[List[Dict[str, Any]]]:
        """Deals in the account history (all magics), or None if they cannot be read."""
        import MetaTrader5 as mt5

        offset = timedelta(seconds=self.offset)
        until = until or datetime.now(timezone.utc) + timedelta(days=1)
        deals = mt5.history_deals_get(since + offset, until + offset)
        if deals is None:
            logger.warning("deal history could not be read: %s", mt5.last_error())
            return None
        return [d._asdict() for d in deals]

    def preview(self, **kwargs) -> Dict[str, Any]:
        return self.client.order.preview_order(**kwargs)

    def place_market_order(self, **kwargs) -> Dict[str, Any]:
        return self.client.order.place_market_order(**kwargs)
