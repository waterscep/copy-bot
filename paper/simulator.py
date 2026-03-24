"""
Queue-aware fill simulator for paper trading.
Fills are NOT instantaneous on price touch — they require sufficient
traded volume to chew through the queue ahead of us.
"""
import asyncio
import logging
import time
from typing import Optional

from models.types import Order, Fill, BookSnapshot
from models.orderbook import LocalOrderbook
from models.trade_tape import TradeTape
from models.state import BotState
from core.logger import PaperTradeWriter
from core.clock import ExchangeClock

log = logging.getLogger('mm-bot.simulator')


class FillSimulator:
    def __init__(self, state: BotState, paper_writer: PaperTradeWriter, clock: ExchangeClock):
        self._state = state
        self._writer = paper_writer
        self._clock = clock
        self._pending_adverse_checks: list = []  # (check_time, Fill, ticker)

    def on_book_update(self, ticker: str, book: LocalOrderbook, exchange_ts: float):
        """Called on every orderbook update. Check for simulated fills."""
        tape = self._state.trade_tapes.get(ticker)
        if not tape:
            return

        for order in list(self._state.open_orders_for(ticker)):
            if order.status != 'open':
                continue

            if not self._price_is_executable(order, book):
                continue

            # Queue check: has enough volume traded at our price?
            vol = tape.volume_since(order.client_order_id, order.price_cents)
            if vol <= order.queue_ahead:
                continue

            # FILL!
            mid = book.mid_price_cents or 50
            fill = Fill(
                order=order,
                fill_price_cents=order.price_cents,
                fill_count=order.count,
                timestamp=exchange_ts,
                mid_at_fill=mid,
                simulated=True,
            )

            order.status = 'filled'

            # Update inventory
            inv = self._state.inventories.get(ticker)
            if inv:
                if order.side == 'yes' and order.action == 'buy':
                    inv.yes_count += order.count
                    inv.yes_cost_cents += order.price_cents * order.count
                elif order.side == 'no' and order.action == 'buy':
                    inv.no_count += order.count
                    inv.no_cost_cents += order.price_cents * order.count
                elif order.side == 'yes' and order.action == 'sell':
                    inv.yes_count -= order.count
                elif order.side == 'no' and order.action == 'sell':
                    inv.no_count -= order.count

            # Clean up
            tape.remove_order(order.client_order_id)

            # Log
            self._writer.log_action(
                action='FILL',
                ticker=ticker,
                exchange_ts=exchange_ts,
                order=order,
                fill=fill,
                book=book.snapshot(),
                inventory=inv,
                notes=f"queue_ahead={order.queue_ahead}, vol_at_price={vol}",
            )

            log.info(
                f"[FILL] {order.side} {order.action} {order.count}x @ {order.price_cents}\u00a2 "
                f"on {ticker} (queue={order.queue_ahead}, vol={vol})"
            )

            # Schedule adverse selection check at +1s
            self._pending_adverse_checks.append(
                (exchange_ts + 1.0, fill, ticker)
            )

    def check_adverse_selections(self, exchange_ts: float):
        """
        Called periodically. Check any fills whose 1s window has elapsed.
        """
        remaining = []
        for check_time, fill, ticker in self._pending_adverse_checks:
            if exchange_ts >= check_time:
                book = self._state.orderbooks.get(ticker)
                if book and book.mid_price_cents is not None:
                    fill.mid_after_1s = book.mid_price_cents

                    # Adverse = mid moved against our position
                    if fill.order.side == 'yes' and fill.order.action == 'buy':
                        fill.adverse = fill.mid_after_1s < fill.mid_at_fill
                    elif fill.order.side == 'no' and fill.order.action == 'buy':
                        fill.adverse = fill.mid_after_1s > fill.mid_at_fill
                    else:
                        fill.adverse = False

                    direction = "ADVERSE" if fill.adverse else "OK"
                    movement = fill.mid_after_1s - fill.mid_at_fill
                    log.info(
                        f"[ADVERSE CHECK] {fill.order.side} fill on {ticker}: "
                        f"mid {fill.mid_at_fill}\u2192{fill.mid_after_1s} ({movement:+d}\u00a2) = {direction}"
                    )
            else:
                remaining.append((check_time, fill, ticker))

        self._pending_adverse_checks = remaining

    def _price_is_executable(self, order: Order, book: LocalOrderbook) -> bool:
        """Would this order's price be executable against the current book?"""
        if order.side == 'yes' and order.action == 'buy':
            # YES buy fills when implied YES ask <= our bid
            ask = book.implied_yes_ask
            return ask is not None and ask <= order.price_cents

        elif order.side == 'no' and order.action == 'buy':
            # NO buy fills when implied NO ask <= our bid
            ask = book.implied_no_ask
            return ask is not None and ask <= order.price_cents

        elif order.side == 'yes' and order.action == 'sell':
            # YES sell fills when best YES bid >= our ask
            bid = book.best_yes_bid
            return bid is not None and bid >= order.price_cents

        elif order.side == 'no' and order.action == 'sell':
            bid = book.best_no_bid
            return bid is not None and bid >= order.price_cents

        return False
