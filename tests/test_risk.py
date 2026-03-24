"""Tests for the risk manager (risk.py)."""
import sys
import os

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))

import config
import risk
from models.types import MarketInfo, Order, InventoryState
from models.state import BotState
from core.clock import ExchangeClock


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_market(open_ts: float = 0.0) -> MarketInfo:
    return MarketInfo(
        ticker='KXBTC-26MAR24-T87500',
        series='KXBTC',
        strike=87500.0,
        open_ts=open_ts,
        close_ts=open_ts + 840,
        expiry_ts=open_ts + 900,
    )


def _make_clock(now_ts: float = 0.0) -> ExchangeClock:
    clock = ExchangeClock()
    clock._calibrated = True
    clock.now = lambda: now_ts
    return clock


def _make_buy_order(ticker: str, side: str = 'yes', price: int = 45, count: int = 5) -> Order:
    return Order(
        ticker=ticker,
        side=side,
        action='buy',
        count=count,
        price_cents=price,
    )


def _make_sell_order(ticker: str, side: str = 'yes', price: int = 55, count: int = 5) -> Order:
    return Order(
        ticker=ticker,
        side=side,
        action='sell',
        count=count,
        price_cents=price,
    )


# ---------------------------------------------------------------------------
# dynamic_limit tests
# ---------------------------------------------------------------------------

def test_dynamic_limit_minute_0():
    """Minute 0 -> 25 contracts per side."""
    assert risk.dynamic_limit(0) == 25


def test_dynamic_limit_minute_7():
    """Minute 7 -> 10 contracts per side (winding down phase)."""
    assert risk.dynamic_limit(7) == 10


def test_dynamic_limit_minute_12():
    """Minute 12 -> 0 contracts (close-only)."""
    assert risk.dynamic_limit(12) == 0


# ---------------------------------------------------------------------------
# check_order tests
# ---------------------------------------------------------------------------

def test_block_buy_when_close_only():
    """Buy orders are blocked when dynamic_limit returns 0 (minute 11+)."""
    open_ts = 1000.0
    now_ts = open_ts + 11 * 60 + 30  # minute 11
    market = _make_market(open_ts=open_ts)
    clock = _make_clock(now_ts)

    state = BotState(balance_cents=50000)
    state.add_market(market)

    order = _make_buy_order(market.ticker)
    allowed, reason = risk.check_order(order, state, clock, market)

    assert allowed is False
    assert 'Close-only' in reason


def test_allow_sell_always():
    """Sell orders should pass even in close-only phase."""
    open_ts = 1000.0
    now_ts = open_ts + 12 * 60 + 30  # minute 12 (close-only)
    market = _make_market(open_ts=open_ts)
    clock = _make_clock(now_ts)

    state = BotState(balance_cents=50000)
    state.add_market(market)
    # Give some inventory to sell
    state.inventories[market.ticker] = InventoryState(
        yes_count=5, no_count=0, yes_cost_cents=225, no_cost_cents=0
    )

    order = _make_sell_order(market.ticker, side='yes', price=55, count=5)
    allowed, reason = risk.check_order(order, state, clock, market)

    assert allowed is True
    assert reason == 'OK'


def test_drawdown_stop():
    """check_order blocks when session_pnl < -MAX_SESSION_LOSS."""
    open_ts = 1000.0
    now_ts = open_ts + 60  # minute 1
    market = _make_market(open_ts=open_ts)
    clock = _make_clock(now_ts)

    state = BotState(balance_cents=50000)
    state.add_market(market)
    # Set session P&L below the stop threshold
    state.session_pnl_cents = -(config.MAX_SESSION_LOSS * 100 + 1)

    order = _make_buy_order(market.ticker)
    allowed, reason = risk.check_order(order, state, clock, market)

    assert allowed is False
    assert 'drawdown' in reason.lower() or 'Session' in reason
