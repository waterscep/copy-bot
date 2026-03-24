"""
Main orchestrator for the Kalshi MM paper trading bot.
Connects to live market data, runs the full quoting engine,
logs all would-be orders to paper_trades.jsonl.
"""
import asyncio
import logging
import sys
import time
from pathlib import Path

# Add project root to path
sys.path.insert(0, str(Path(__file__).parent))

from dotenv import load_dotenv
load_dotenv()

import config
from core.logger import setup_logging, PaperTradeWriter
from core.clock import ExchangeClock
from core.client import KalshiClient
from core.websocket import KalshiWebSocket
from core.oracle import PriceOracle
from models.state import BotState
from models.types import Order
from strategy.quoter import Quoter
from strategy.closer import Closer
from paper.simulator import FillSimulator
import risk

log = logging.getLogger('mm-bot')


class MMBot:
    """Main market-making bot."""

    def __init__(self):
        assert config.PAPER_MODE, "This phase is paper-only. Set PAPER_MODE=True in config.py"

        self.clock = ExchangeClock()
        self.paper_writer = PaperTradeWriter(config.PAPER_TRADES_FILE)
        self.state = BotState(balance_cents=config.CAPITAL * 100)
        self.client = KalshiClient(paper_mode=True, paper_writer=self.paper_writer)
        self.ws = KalshiWebSocket(
            clock=self.clock,
            on_orderbook_delta=self._on_orderbook_delta,
            on_trade=self._on_trade,
            on_market_lifecycle=self._on_market_lifecycle,
            rest_client=self.client,
        )
        self.oracle = PriceOracle(self.clock)
        self.quoter = Quoter(self.state, self.clock, self.oracle)
        self.closer = Closer(self.state, self.clock)
        self.simulator = FillSimulator(self.state, self.paper_writer, self.clock)
        self._running = False

    async def run(self):
        """Main entry point."""
        self._running = True
        log.info(f"Starting MM Bot (paper mode) with ${config.CAPITAL} simulated capital")
        log.info(f"Trading: {', '.join(config.SERIES)}")
        log.info(f"Weights: {config.ASSET_WEIGHTS}")

        # Connect to data feeds
        await self.ws.connect()
        await self.oracle.connect()

        log.info("Waiting for data feeds to initialize...")
        await asyncio.sleep(3)

        # Main trading loop
        try:
            while self._running and not risk.should_pause(self.state):
                await self._trading_cycle()
                await asyncio.sleep(1)
        except KeyboardInterrupt:
            log.info("Shutting down...")
        finally:
            await self._shutdown()

    async def _trading_cycle(self):
        """One iteration of the main loop."""
        # Discover active 15-min markets
        for series in config.SERIES:
            try:
                markets = await self.client.get_markets(series, status='open')
                for market in markets:
                    if market.ticker not in self.state.active_markets:
                        self.state.add_market(market)
                        await self.ws.subscribe_orderbook(market.ticker)
                        # Fetch initial orderbook snapshot
                        snapshot = await self.client.get_orderbook(market.ticker)
                        self.state.orderbooks[market.ticker].rebuild_from_snapshot(snapshot)
                        log.info(f"Tracking market: {market.ticker} (strike={market.strike})")
            except Exception as e:
                log.error(f"Failed to fetch markets for {series}: {e}")

        # Process each active market
        for ticker, market in list(self.state.active_markets.items()):
            minute = self.clock.window_minute(market)

            # Check adverse selections
            self.simulator.check_adverse_selections(self.clock.now())

            if minute >= config.TRADING_LOCK_MIN:
                # Past the lock — check for settlement
                continue

            if minute >= config.CANCEL_ALL_MIN:
                # Cancel all orders
                cancelled = self.state.cancel_all_for(ticker)
                if cancelled:
                    orders = [self.state.open_orders[oid] for oid in cancelled if oid in self.state.open_orders]
                    if orders:
                        await self.client.batch_cancel(orders, self.clock.now())
                    log.info(f"[MIN {minute}] Cancelled {len(cancelled)} orders on {ticker}")
                continue

            if self.closer.should_close(market):
                # Close phase: try to unwind unhedged
                close_order = self.closer.get_close_order(market)
                if close_order:
                    allowed, reason = risk.check_order(close_order, self.state, self.clock, market)
                    if allowed or close_order.action == 'sell':  # Always allow sells
                        book = self.state.orderbooks.get(ticker)
                        tape = self.state.trade_tapes.get(ticker)
                        close_order.timestamp = self.clock.now()
                        close_order.queue_ahead = book.depth_at(close_order.side, close_order.price_cents) if book else 0
                        self.state.register_order(close_order)
                        if tape:
                            tape.snapshot_for_order(close_order.client_order_id)
                        await self.client.place_order(
                            close_order,
                            book_snapshot=book.snapshot() if book else None,
                            inventory=self.state.inventories.get(ticker),
                            exchange_ts=self.clock.now(),
                        )
                continue

            # Normal quoting phase
            yes_order, no_order = self.quoter.compute_quotes(market)

            if yes_order == 'CANCEL_ALL':
                cancelled = self.state.cancel_all_for(ticker)
                continue

            if yes_order and no_order:
                for order in [yes_order, no_order]:
                    allowed, reason = risk.check_order(order, self.state, self.clock, market)
                    if not allowed:
                        log.debug(f"Order blocked: {reason}")
                        continue

                    book = self.state.orderbooks.get(ticker)
                    tape = self.state.trade_tapes.get(ticker)

                    order.timestamp = self.clock.now()
                    order.queue_ahead = book.depth_at_or_better(order.side, order.price_cents) if book else 0

                    self.state.register_order(order)
                    if tape:
                        tape.snapshot_for_order(order.client_order_id)

                    await self.client.place_order(
                        order,
                        book_snapshot=book.snapshot() if book else None,
                        inventory=self.state.inventories.get(ticker),
                        exchange_ts=self.clock.now(),
                    )

    def _on_orderbook_delta(self, ticker: str, msg: dict, exchange_ts: float):
        """Handle orderbook delta from WS."""
        book = self.state.orderbooks.get(ticker)
        if not book:
            return

        if 'snapshot' in msg:
            book.rebuild_from_snapshot(msg['snapshot'])
        else:
            delta = msg.get('msg', msg)
            seq = msg.get('seq', 0)
            book.apply_delta(delta, seq, exchange_ts)

        # Trigger fill simulation
        self.simulator.on_book_update(ticker, book, exchange_ts)

    def _on_trade(self, msg: dict):
        """Handle trade messages — feed into TradeTape."""
        ticker = msg.get('market_ticker', '')
        tape = self.state.trade_tapes.get(ticker)
        if tape:
            # Extract price and count from trade message
            price = msg.get('yes_price', msg.get('price', 0))
            count = msg.get('count', msg.get('size', 0))
            if price and count:
                tape.record_trade(int(price * 100) if isinstance(price, float) else int(price), int(count))

    def _on_market_lifecycle(self, msg: dict):
        """Handle market lifecycle events (open, close, settle)."""
        ticker = msg.get('market_ticker', '')
        status = msg.get('status', '')

        if status == 'settled':
            result = msg.get('result', '')
            inv = self.state.inventories.get(ticker)
            if inv:
                from strategy.inventory import InventoryManager
                mgr = InventoryManager(ticker)
                mgr.state = inv
                pnl = mgr.settle(result)
                self.state.session_pnl_cents += pnl
                self.state.settled_markets.append((ticker, inv, pnl))

                self.paper_writer.log_action(
                    action='SETTLE',
                    ticker=ticker,
                    exchange_ts=self.clock.now(),
                    inventory=inv,
                    pnl_cents=pnl,
                    notes=f"Result={result}, paired={inv.paired}, unhedged={inv.unhedged}",
                )

                log.info(
                    f"[SETTLE] {ticker}: result={result} P&L={pnl:+d}¢ "
                    f"Session: {self.state.session_pnl_cents:+d}¢ (${self.state.session_pnl_cents/100:+.2f})"
                )

            self.closer.clear(ticker)
            self.state.remove_market(ticker)

    async def _shutdown(self):
        """Clean shutdown."""
        self._running = False
        await self.ws.stop()
        await self.oracle.stop()
        await self.client.close()
        self.paper_writer.close()

        log.info(f"\n{'='*60}")
        log.info(f"SESSION COMPLETE")
        log.info(f"Markets traded: {len(self.state.settled_markets)}")
        log.info(f"Session P&L: {self.state.session_pnl_cents:+d}¢ (${self.state.session_pnl_cents/100:+.2f})")
        log.info(f"Paper trades log: {config.PAPER_TRADES_FILE}")
        log.info(f"{'='*60}")


async def main():
    setup_logging()
    bot = MMBot()
    await bot.run()


if __name__ == '__main__':
    asyncio.run(main())
