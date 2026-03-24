"""
Kalshi REST API Client.
- Live reads for market discovery and orderbook snapshots
- Paper writes: orders are logged to JSONL, not sent to exchange
"""
import base64
import time
import asyncio
import logging
from typing import Optional, List
from pathlib import Path

import aiohttp
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding

import config
from models.types import MarketInfo, Order

log = logging.getLogger('mm-bot.client')


class RateLimiter:
    """Token bucket rate limiter."""
    def __init__(self, rate: float, burst: int):
        self._rate = rate
        self._burst = burst
        self._tokens = float(burst)
        self._last = time.monotonic()

    async def acquire(self):
        while True:
            now = time.monotonic()
            elapsed = now - self._last
            self._last = now
            self._tokens = min(self._burst, self._tokens + elapsed * self._rate)
            if self._tokens >= 1.0:
                self._tokens -= 1.0
                return
            wait = (1.0 - self._tokens) / self._rate
            await asyncio.sleep(wait)


class KalshiClient:
    """Kalshi REST API client with RSA-PSS auth."""

    def __init__(self, paper_mode: bool = True, paper_writer=None):
        self.paper_mode = paper_mode
        self.paper_writer = paper_writer
        self._session: Optional[aiohttp.ClientSession] = None
        self._private_key = None
        self._api_key = config.KALSHI_API_KEY
        self._base_url = config.KALSHI_API_BASE
        self._read_limiter = RateLimiter(config.KALSHI_READS_PER_SEC, config.KALSHI_READS_PER_SEC)
        self._write_limiter = RateLimiter(config.KALSHI_WRITES_PER_SEC, config.KALSHI_WRITES_PER_SEC)

        # Load private key
        key_path = config.KALSHI_PRIVATE_KEY_PATH
        if key_path and Path(key_path).exists():
            with open(key_path, 'rb') as f:
                self._private_key = serialization.load_pem_private_key(f.read(), password=None)
            log.info(f"Loaded private key from {key_path}")
        else:
            log.warning(f"No private key found at {key_path} — auth will fail")

    async def _ensure_session(self):
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession()

    def _sign(self, timestamp_ms: int, method: str, path: str) -> str:
        """RSA-PSS signature for Kalshi API auth."""
        message = f"{timestamp_ms}{method}{path}".encode('utf-8')
        signature = self._private_key.sign(
            message,
            padding.PSS(
                mgf=padding.MGF1(hashes.SHA256()),
                salt_length=padding.PSS.MAX_LENGTH,
            ),
            hashes.SHA256(),
        )
        return base64.b64encode(signature).decode('utf-8')

    def _auth_headers(self, method: str, path: str) -> dict:
        """Generate authentication headers."""
        timestamp_ms = int(time.time() * 1000)
        sig = self._sign(timestamp_ms, method, path)
        return {
            'KALSHI-ACCESS-KEY': self._api_key,
            'KALSHI-ACCESS-SIGNATURE': sig,
            'KALSHI-ACCESS-TIMESTAMP': str(timestamp_ms),
            'Content-Type': 'application/json',
        }

    async def _get(self, path: str, params: dict = None, auth: bool = False) -> dict:
        """Authenticated or public GET request."""
        await self._ensure_session()
        await self._read_limiter.acquire()

        url = f"{self._base_url}{path}"
        headers = self._auth_headers('GET', path) if auth else {}

        async with self._session.get(url, headers=headers, params=params) as resp:
            if resp.status == 429:
                retry_after = float(resp.headers.get('Retry-After', '1'))
                log.warning(f"Rate limited, retrying in {retry_after}s")
                await asyncio.sleep(retry_after)
                return await self._get(path, params, auth)
            resp.raise_for_status()
            return await resp.json()

    # === LIVE READS ===

    async def get_markets(self, series_ticker: str, status: str = 'open') -> List[MarketInfo]:
        """Fetch active markets for a series (e.g., KXBTC)."""
        data = await self._get('/markets', params={
            'series_ticker': series_ticker,
            'status': status,
        })
        markets = []
        for m in data.get('markets', []):
            try:
                # Parse strike from ticker: KXBTC-26MAR24-T87500 -> 87500
                ticker = m['ticker']
                parts = ticker.split('-')
                strike = float(parts[-1][1:]) if parts[-1].startswith('T') else 0

                markets.append(MarketInfo(
                    ticker=ticker,
                    series=series_ticker,
                    strike=strike,
                    open_ts=m.get('open_time', 0),
                    close_ts=m.get('close_time', 0),
                    expiry_ts=m.get('expiration_time', 0),
                    status=m.get('status', 'open'),
                ))
            except (KeyError, IndexError, ValueError) as e:
                log.warning(f"Failed to parse market: {e}")
        return markets

    async def get_orderbook(self, ticker: str) -> dict:
        """Fetch full orderbook snapshot for a market."""
        data = await self._get(f'/markets/{ticker}/orderbook')
        return {
            'yes': data.get('orderbook', {}).get('yes', []),
            'no': data.get('orderbook', {}).get('no', []),
        }

    async def get_balance(self) -> int:
        """Fetch account balance in cents."""
        data = await self._get('/portfolio/balance', auth=True)
        return int(data.get('balance', 0))

    async def get_positions(self) -> list:
        """Fetch current positions."""
        data = await self._get('/portfolio/positions', auth=True)
        return data.get('market_positions', [])

    # === PAPER WRITES ===

    async def place_order(self, order: Order, book_snapshot=None, inventory=None, exchange_ts: float = 0) -> str:
        """
        Paper mode: log the order to JSONL, don't hit the API.
        Returns the client_order_id.
        """
        if self.paper_mode:
            if self.paper_writer:
                self.paper_writer.log_action(
                    action='PLACE',
                    ticker=order.ticker,
                    exchange_ts=exchange_ts,
                    order=order,
                    book=book_snapshot,
                    inventory=inventory,
                )
            return order.client_order_id
        else:
            # Future: real API call
            raise NotImplementedError("Live trading not implemented in this phase")

    async def cancel_order(self, order: Order, exchange_ts: float = 0):
        """Paper mode: log the cancel."""
        if self.paper_mode:
            if self.paper_writer:
                self.paper_writer.log_action(
                    action='CANCEL',
                    ticker=order.ticker,
                    exchange_ts=exchange_ts,
                    order=order,
                )
        else:
            raise NotImplementedError("Live trading not implemented")

    async def batch_cancel(self, orders: List[Order], exchange_ts: float = 0):
        """Paper mode: log batch cancel."""
        if self.paper_mode:
            if self.paper_writer:
                self.paper_writer.log_action(
                    action='CANCEL_ALL',
                    ticker=orders[0].ticker if orders else '',
                    exchange_ts=exchange_ts,
                    notes=f"Batch cancel {len(orders)} orders",
                )
        else:
            raise NotImplementedError("Live trading not implemented")

    async def close(self):
        if self._session:
            await self._session.close()
