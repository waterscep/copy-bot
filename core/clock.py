import time
from collections import deque
from typing import Optional

from models.types import MarketInfo


class ExchangeClock:
    """
    All trading decisions use Kalshi exchange timestamps, not local time.
    Binance prices are mapped to nearest Kalshi timestamp via sliding buffer.
    """

    def __init__(self, buffer_size: int = 600):
        self._kalshi_offset: float = 0.0  # kalshi_time - local_time
        self._binance_buffer: deque = deque(maxlen=buffer_size)  # (local_time, asset, price)
        self._calibrated = False

    def on_kalshi_message(self, exchange_ts_ms: int):
        """Called on every Kalshi WS message to calibrate clock offset."""
        local = time.time()
        exchange = exchange_ts_ms / 1000.0
        self._kalshi_offset = exchange - local
        self._calibrated = True

    def on_binance_price(self, asset: str, price: float):
        """Record a Binance price with local timestamp."""
        self._binance_buffer.append((time.time(), asset, price))

    @property
    def is_calibrated(self) -> bool:
        return self._calibrated

    def now(self) -> float:
        """Current time in Kalshi exchange clock."""
        return time.time() + self._kalshi_offset

    def window_minute(self, market: MarketInfo) -> int:
        """Which minute of the 15-min window are we in? 0-14."""
        elapsed = self.now() - market.open_ts
        minute = int(elapsed // 60)
        return max(0, min(14, minute))

    def seconds_remaining(self, market: MarketInfo) -> float:
        """Seconds until settlement."""
        return max(0, market.expiry_ts - self.now())

    def seconds_until_lock(self, market: MarketInfo) -> float:
        """Seconds until minute 14 (trading lock)."""
        return max(0, market.close_ts - self.now())

    def nearest_binance_price(self, kalshi_ts: float, asset: str) -> Optional[float]:
        """
        Find the Binance price closest in time to a Kalshi exchange timestamp.
        Converts Kalshi timestamp to local time for comparison.
        """
        local_ts = kalshi_ts - self._kalshi_offset
        best_price = None
        best_delta = float('inf')

        for buf_time, buf_asset, buf_price in self._binance_buffer:
            if buf_asset != asset:
                continue
            delta = abs(buf_time - local_ts)
            if delta < best_delta:
                best_delta = delta
                best_price = buf_price

        return best_price
