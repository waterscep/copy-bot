"""
Kalshi WebSocket Client.
Subscribes to: orderbook_delta, trade, market_lifecycle_v2
Features: exponential backoff reconnect, sequence gap detection -> REST reconciliation.
"""
import asyncio
import json
import logging
import time
from typing import Callable, Optional

import websockets

import config
from core.clock import ExchangeClock

log = logging.getLogger('mm-bot.ws')


class KalshiWebSocket:
    """Kalshi WebSocket with auto-reconnect and sequence gap handling."""

    def __init__(
        self,
        clock: ExchangeClock,
        on_orderbook_delta: Optional[Callable] = None,
        on_trade: Optional[Callable] = None,
        on_market_lifecycle: Optional[Callable] = None,
        rest_client=None,
    ):
        self._clock = clock
        self._on_orderbook_delta = on_orderbook_delta
        self._on_trade = on_trade
        self._on_market_lifecycle = on_market_lifecycle
        self._rest_client = rest_client
        self._ws = None
        self._subscriptions: set = set()
        self._last_seq: dict = {}  # ticker -> last sequence number
        self._running = False
        self._reconnect_count = 0

    async def connect(self):
        """Start the WebSocket connection loop."""
        self._running = True
        asyncio.create_task(self._reconnect_loop())

    async def stop(self):
        """Stop the WebSocket."""
        self._running = False
        if self._ws:
            await self._ws.close()

    async def subscribe_orderbook(self, ticker: str):
        """Subscribe to orderbook and trade channels for a market."""
        self._subscriptions.add(ticker)
        if self._ws:
            # Subscribe to channels
            for channel in ['orderbook_delta', 'trade']:
                msg = {
                    'id': int(time.time() * 1000),
                    'cmd': 'subscribe',
                    'params': {
                        'channels': [channel],
                        'market_tickers': [ticker],
                    }
                }
                await self._ws.send(json.dumps(msg))
                log.info(f"Subscribed to {channel} for {ticker}")

    async def unsubscribe(self, ticker: str):
        """Unsubscribe from a market."""
        self._subscriptions.discard(ticker)
        if self._ws:
            for channel in ['orderbook_delta', 'trade']:
                msg = {
                    'id': int(time.time() * 1000),
                    'cmd': 'unsubscribe',
                    'params': {
                        'channels': [channel],
                        'market_tickers': [ticker],
                    }
                }
                await self._ws.send(json.dumps(msg))

    async def _reconnect_loop(self):
        """Main connection loop with exponential backoff."""
        backoff = 1.0

        while self._running:
            try:
                log.info(f"Connecting to Kalshi WS: {config.KALSHI_WS_BASE}")
                async with websockets.connect(
                    config.KALSHI_WS_BASE,
                    ping_interval=30,
                    ping_timeout=10,
                    close_timeout=5,
                ) as ws:
                    self._ws = ws
                    self._reconnect_count += 1
                    backoff = 1.0  # Reset on success
                    log.info(f"Connected (attempt #{self._reconnect_count})")

                    # Re-subscribe to all active markets
                    for ticker in self._subscriptions:
                        await self.subscribe_orderbook(ticker)

                    # If reconnecting, reconcile state
                    if self._reconnect_count > 1:
                        await self._reconcile_state()

                    # Listen for messages
                    await self._listen(ws)

            except (websockets.ConnectionClosed, ConnectionError, OSError) as e:
                if not self._running:
                    break
                log.warning(f"WS disconnected: {e}. Reconnecting in {backoff:.1f}s")
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 30.0)
            except Exception as e:
                log.error(f"WS unexpected error: {e}", exc_info=True)
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 30.0)

    async def _listen(self, ws):
        """Process incoming WS messages."""
        async for raw in ws:
            try:
                msg = json.loads(raw)
                self._handle_message(msg)
            except json.JSONDecodeError:
                log.warning(f"Invalid JSON from WS: {raw[:100]}")
            except Exception as e:
                log.error(f"Error handling WS message: {e}", exc_info=True)

    def _handle_message(self, msg: dict):
        """Route a WS message to the appropriate handler."""
        msg_type = msg.get('type', '')

        # Calibrate clock from exchange timestamps
        ts = msg.get('ts') or msg.get('timestamp')
        if ts:
            self._clock.on_kalshi_message(int(ts))

        if msg_type == 'orderbook_delta':
            self._handle_orderbook_delta(msg)
        elif msg_type == 'trade':
            self._handle_trade(msg)
        elif msg_type == 'market_lifecycle':
            if self._on_market_lifecycle:
                self._on_market_lifecycle(msg)
        # Ignore heartbeats, subscribed confirmations, etc.

    def _handle_orderbook_delta(self, msg: dict):
        """Handle orderbook delta with sequence gap detection."""
        ticker = msg.get('market_ticker', '')
        seq = msg.get('seq', 0)

        # Sequence gap detection
        expected = self._last_seq.get(ticker, seq - 1) + 1
        if seq != expected and expected > 1:
            log.warning(f"Sequence gap on {ticker}: expected {expected}, got {seq}")
            # Schedule reconciliation (async, non-blocking)
            asyncio.create_task(self._reconcile_ticker(ticker))

        self._last_seq[ticker] = seq

        if self._on_orderbook_delta:
            exchange_ts = msg.get('ts', 0) / 1000.0 if msg.get('ts') else self._clock.now()
            self._on_orderbook_delta(ticker, msg, exchange_ts)

    def _handle_trade(self, msg: dict):
        """Handle trade messages -- feed into TradeTape."""
        if self._on_trade:
            self._on_trade(msg)

    async def _reconcile_state(self):
        """Full state reconciliation after reconnect."""
        if not self._rest_client:
            log.warning("No REST client -- cannot reconcile state")
            return

        log.info("Reconciling state from REST snapshots...")
        for ticker in self._subscriptions:
            await self._reconcile_ticker(ticker)
        log.info("State reconciliation complete")

    async def _reconcile_ticker(self, ticker: str):
        """Reconcile a single market's orderbook from REST."""
        if not self._rest_client:
            return
        try:
            snapshot = await self._rest_client.get_orderbook(ticker)
            log.info(f"Rebuilt orderbook for {ticker} from REST snapshot")
            # The callback will handle applying the snapshot
            if self._on_orderbook_delta:
                self._on_orderbook_delta(ticker, {'snapshot': snapshot}, self._clock.now())
        except Exception as e:
            log.error(f"Failed to reconcile {ticker}: {e}")
