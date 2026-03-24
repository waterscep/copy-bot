"""
Price Oracle: Binance WebSocket for real-time BTC/ETH spot prices.
Provides: current price, 1-min absolute return, 5-min rolling realized vol.
Vol is raw percentage (NOT annualized) for direct use in gamma multiplier.
"""
import asyncio
import json
import logging
import math
import time
from collections import deque
from typing import Optional

import websockets

import config
from core.clock import ExchangeClock
from models.types import OraclePrice

log = logging.getLogger('mm-bot.oracle')

# Map Kalshi series to Binance symbol
SERIES_TO_BINANCE = {
    'KXBTC': 'btcusdt',
    'KXETH': 'ethusdt',
}

BINANCE_TO_ASSET = {
    'btcusdt': 'BTC',
    'ethusdt': 'ETH',
}


class PriceOracle:
    """Binance price feed for underlying asset fair values."""

    def __init__(self, clock: ExchangeClock):
        self._clock = clock
        self._prices: dict = {}  # asset -> current price
        self._running = False

        # Rolling price history for vol calculation
        # Store (local_time, price) tuples per asset
        self._history: dict = {
            'BTC': deque(maxlen=600),  # 10 min of 1-sec samples
            'ETH': deque(maxlen=600),
        }

        # Last 1-min price for return calculation
        self._price_1min_ago: dict = {}  # asset -> price
        self._last_1min_update: float = 0

    async def connect(self):
        """Start the Binance WebSocket feed."""
        self._running = True
        asyncio.create_task(self._ws_loop())
        asyncio.create_task(self._vol_updater())

    async def stop(self):
        self._running = False

    def price(self, series_or_asset: str) -> Optional[float]:
        """Get current price for a series (KXBTC) or asset (BTC)."""
        asset = series_or_asset
        if series_or_asset.startswith('KX'):
            asset = series_or_asset[2:]  # KXBTC -> BTC
        return self._prices.get(asset)

    def one_min_abs_return(self, series_or_asset: str) -> float:
        """Absolute 1-minute return as a decimal (e.g., 0.003 = 0.3%)."""
        asset = series_or_asset[2:] if series_or_asset.startswith('KX') else series_or_asset
        current = self._prices.get(asset)
        prev = self._price_1min_ago.get(asset)
        if current and prev and prev > 0:
            return abs(current - prev) / prev
        return 0.0

    def five_min_vol(self, series_or_asset: str) -> float:
        """
        5-min rolling realized vol as raw percentage (NOT annualized).
        This is the std dev of 1-second log returns over a 300-second window.
        """
        asset = series_or_asset[2:] if series_or_asset.startswith('KX') else series_or_asset
        history = self._history.get(asset, deque())

        if len(history) < 30:  # Need at least 30 samples
            return 0.001  # Default small vol

        # Use last 300 seconds of data
        now = time.time()
        recent = [(t, p) for t, p in history if now - t <= 300]

        if len(recent) < 10:
            return 0.001

        # Compute log returns
        log_returns = []
        for i in range(1, len(recent)):
            if recent[i-1][1] > 0:
                lr = math.log(recent[i][1] / recent[i-1][1])
                log_returns.append(lr)

        if len(log_returns) < 5:
            return 0.001

        # Std dev of log returns = realized vol over this period
        mean = sum(log_returns) / len(log_returns)
        variance = sum((r - mean) ** 2 for r in log_returns) / len(log_returns)
        return math.sqrt(variance)

    def get_oracle_price(self, series: str) -> Optional[OraclePrice]:
        """Get full OraclePrice snapshot for a series."""
        asset = series[2:] if series.startswith('KX') else series
        p = self._prices.get(asset)
        if p is None:
            return None
        return OraclePrice(
            asset=asset,
            price=p,
            one_min_return=self.one_min_abs_return(asset),
            five_min_vol=self.five_min_vol(asset),
            timestamp=self._clock.now(),
        )

    async def _ws_loop(self):
        """Binance WebSocket connection loop."""
        streams = '/'.join(f"{s}@miniTicker" for s in SERIES_TO_BINANCE.values())
        url = f"{config.BINANCE_WS}/{streams}"
        backoff = 1.0

        while self._running:
            try:
                log.info(f"Connecting to Binance WS: {url}")
                async with websockets.connect(url, ping_interval=30) as ws:
                    backoff = 1.0
                    log.info("Binance WS connected")

                    async for raw in ws:
                        if not self._running:
                            break
                        try:
                            msg = json.loads(raw)
                            self._handle_ticker(msg)
                        except (json.JSONDecodeError, KeyError):
                            pass

            except (websockets.ConnectionClosed, ConnectionError, OSError) as e:
                if not self._running:
                    break
                log.warning(f"Binance WS disconnected: {e}. Reconnecting in {backoff:.1f}s")
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 30.0)

    def _handle_ticker(self, msg: dict):
        """Handle a miniTicker message from Binance."""
        symbol = msg.get('s', '').lower()
        asset = BINANCE_TO_ASSET.get(symbol)
        if not asset:
            return

        price = float(msg.get('c', 0))  # Close price
        if price <= 0:
            return

        self._prices[asset] = price
        self._history[asset].append((time.time(), price))
        self._clock.on_binance_price(asset, price)

    async def _vol_updater(self):
        """Update 1-min-ago prices every second."""
        while self._running:
            await asyncio.sleep(1.0)
            now = time.time()

            # Update 1-min ago reference every 60s
            if now - self._last_1min_update >= 60:
                self._price_1min_ago = dict(self._prices)
                self._last_1min_update = now
