"""Tests for the queue-aware fill simulator (paper/simulator.py)."""
import sys
import os
from unittest.mock import MagicMock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))

from paper.simulator import FillSimulator
from models.types import MarketInfo, Order, InventoryState
from models.orderbook import LocalOrderbook
from models.trade_tape import TradeTape
from models.state import BotState
from core.clock import ExchangeClock


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_market(ticker: str = 'KXBTC-26MAR24-T87500') -> MarketInfo:
    return MarketInfo(
        ticker=ticker,
        series='KXBTC',
        strike=87500.0,
        open_ts=0.0,
        close_ts=840.0,
        expiry_ts=900.0,
    )


def _make_state_with_market(market: MarketInfo) -> BotState:
    state = BotState(balance_cents=50000)
    state.add_market(market)
    return state


def _make_clock(now_ts: float = 0.0) -> ExchangeClock:
    clock = ExchangeClock()
    clock._calibrated = True
    clock.now = lambda: now_ts
    return clock


def _make_simulator(state: BotState, clock: ExchangeClock = None) -> FillSimulator:
    if clock is None:
        clock = _make_clock()
    writer = MagicMock()
    return FillSimulator(state, writer, clock)


def _place_order(state: BotState, ticker: str, side: str, action: str, price: int, count: int = 5, queue_ahead: int = 10) -> Order:
    order = Order(
        ticker=ticker,
        side=side,
        action=action,
        count=count,
        price_cents=price,
        queue_ahead=queue_ahead,
    )
    state.register_order(order)
    # Snapshot tape for queue tracking
    state.trade_tapes[ticker].snapshot_for_order(order.client_order_id)
    return order


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------

def test_no_fill_when_price_not_executable():
    """Order doesn't fill if the implied ask hasn't crossed our bid price."""
    market = _make_market()
    state = _make_state_with_market(market)
    sim = _make_simulator(state)

    # YES buy at 40c. Implied YES ask = 100 - best_no_bid.
    # Set best_no_bid = 55 -> implied YES ask = 45 > 40 -> NOT executable.
    order = _place_order(state, market.ticker, 'yes', 'buy', price=40, queue_ahead=0)

    book = state.orderbooks[market.ticker]
    book._yes_bids = {38: 100}
    book._no_bids = {55: 100}  # implied YES ask = 45 > 40

    # Record enough volume to clear any queue
    state.trade_tapes[market.ticker].record_trade(40, 1000)

    sim.on_book_update(market.ticker, book, exchange_ts=1.0)

    assert order.status == 'open'  # Still open, no fill


def test_no_fill_when_queue_not_chewed():
    """Order doesn't fill even at the right price if volume < queue_ahead."""
    market = _make_market()
    state = _make_state_with_market(market)
    sim = _make_simulator(state)

    # YES buy at 45c. Set implied YES ask = 45 -> executable.
    # But queue_ahead = 10, and we only trade 5 at that price.
    order = _place_order(state, market.ticker, 'yes', 'buy', price=45, queue_ahead=10)

    book = state.orderbooks[market.ticker]
    book._yes_bids = {43: 100}
    book._no_bids = {55: 100}  # implied YES ask = 45 <= 45 -> executable

    # Only 5 contracts traded at 45 -> not enough to chew through queue of 10
    state.trade_tapes[market.ticker].record_trade(45, 5)

    sim.on_book_update(market.ticker, book, exchange_ts=1.0)

    assert order.status == 'open'


def test_fill_when_queue_exceeded():
    """Fills when volume at price > queue_ahead."""
    market = _make_market()
    state = _make_state_with_market(market)
    sim = _make_simulator(state)

    order = _place_order(state, market.ticker, 'yes', 'buy', price=45, queue_ahead=10)

    book = state.orderbooks[market.ticker]
    book._yes_bids = {43: 100}
    book._no_bids = {55: 100}  # implied YES ask = 45

    # 15 contracts traded at 45 > queue of 10
    state.trade_tapes[market.ticker].record_trade(45, 15)

    sim.on_book_update(market.ticker, book, exchange_ts=1.0)

    assert order.status == 'filled'


def test_inventory_updates_on_fill():
    """yes_count and no_count increment correctly on fill."""
    market = _make_market()
    state = _make_state_with_market(market)
    sim = _make_simulator(state)

    inv = state.inventories[market.ticker]
    assert inv.yes_count == 0
    assert inv.no_count == 0

    # Place a YES buy
    order = _place_order(state, market.ticker, 'yes', 'buy', price=45, count=5, queue_ahead=0)

    book = state.orderbooks[market.ticker]
    book._yes_bids = {43: 100}
    book._no_bids = {55: 100}  # implied YES ask = 45

    state.trade_tapes[market.ticker].record_trade(45, 10)
    sim.on_book_update(market.ticker, book, exchange_ts=1.0)

    assert order.status == 'filled'
    assert inv.yes_count == 5
    assert inv.yes_cost_cents == 45 * 5
    assert inv.no_count == 0


def test_adverse_selection_check():
    """Mid moving against us marks fill as adverse."""
    market = _make_market()
    state = _make_state_with_market(market)
    sim = _make_simulator(state)

    order = _place_order(state, market.ticker, 'yes', 'buy', price=45, count=5, queue_ahead=0)

    book = state.orderbooks[market.ticker]
    book._yes_bids = {43: 100}
    book._no_bids = {55: 100}  # mid = (43+45)//2 = 44

    state.trade_tapes[market.ticker].record_trade(45, 10)
    sim.on_book_update(market.ticker, book, exchange_ts=1.0)

    assert order.status == 'filled'
    assert len(sim._pending_adverse_checks) == 1

    _, fill, ticker = sim._pending_adverse_checks[0]
    assert fill.mid_at_fill == 44  # (43+45)//2

    # Now update book so mid drops (bad for YES buyer)
    book._yes_bids = {40: 100}
    book._no_bids = {58: 100}  # implied YES ask = 42, mid = (40+42)//2 = 41

    sim.check_adverse_selections(exchange_ts=2.5)

    assert fill.mid_after_1s == 41
    assert fill.adverse is True  # Mid dropped from 44 to 41 -> adverse for YES buy
