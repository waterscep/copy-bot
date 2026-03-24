"""
Closer: manages end-of-window position unwinding.
Minutes 10-12: Post ONE close order on unhedged side.
Do NOT modify unless price moved >3¢ (losing queue not worth it).
Minute 13: Cancel everything. Accept binary risk.
"""
import logging
from typing import Optional

from models.types import Order, MarketInfo
from models.orderbook import LocalOrderbook
from models.state import BotState
from core.clock import ExchangeClock
import config

log = logging.getLogger('mm-bot.closer')


class Closer:
    """Manages aggressive maker close in minutes 10-12."""

    def __init__(self, state: BotState, clock: ExchangeClock):
        self._state = state
        self._clock = clock
        self._close_orders: dict = {}  # ticker → Order (existing close order)

    def should_close(self, market: MarketInfo) -> bool:
        """Are we in the close phase?"""
        minute = self._clock.window_minute(market)
        return config.AGGRESSIVE_CLOSE_MIN <= minute < config.CANCEL_ALL_MIN

    def get_close_order(self, market: MarketInfo) -> Optional[Order]:
        """
        Get a close order for unhedged inventory.
        Returns None if no action needed.
        """
        inv = self._state.inventories.get(market.ticker)
        book = self._state.orderbooks.get(market.ticker)

        if not inv or not book or not book.is_valid:
            return None

        if inv.unhedged == 0:
            return None

        side = inv.unhedged_side

        # Penny the best bid on our unhedged side
        best_bid = book.best_bid_for(side)
        if best_bid is None:
            return None

        close_price = best_bid + 1  # Penny inside (still maker)

        # Check if we already have a close order
        existing = self._close_orders.get(market.ticker)
        if existing and existing.status == 'open':
            price_diff = abs(close_price - existing.price_cents)
            if price_diff <= config.CLOSE_REQUOTE_THRESHOLD_CENTS:
                # Not worth losing queue position for ≤3¢
                return None
            else:
                # Price moved significantly — cancel existing, will repost
                log.info(
                    f"[CLOSE] Requoting {market.ticker}: "
                    f"{existing.price_cents}¢ → {close_price}¢ (diff={price_diff}¢)"
                )
                self._state.cancel_order(existing.client_order_id)
                del self._close_orders[market.ticker]

        # Create new close order
        # Selling our excess side
        close_order = Order(
            ticker=market.ticker,
            side=side,
            action='sell',
            count=inv.unhedged,
            price_cents=close_price,
        )

        self._close_orders[market.ticker] = close_order

        log.info(
            f"[CLOSE] {market.ticker}: selling {inv.unhedged}x {side} @ {close_price}¢"
        )

        return close_order

    def clear(self, ticker: str):
        """Clear close order tracking for a settled market."""
        self._close_orders.pop(ticker, None)
