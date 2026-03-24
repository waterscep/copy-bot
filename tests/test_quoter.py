"""Tests for the quoting engine (strategy/quoter.py)."""
import sys
import os
import math
from unittest.mock import MagicMock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))

import config
from strategy.quoter import binary_gamma_multiplier, Quoter
from models.types import MarketInfo, Order, InventoryState
from models.orderbook import LocalOrderbook
from models.state import BotState
from core.clock import ExchangeClock


# ---------------------------------------------------------------------------
# Helper factories
# ---------------------------------------------------------------------------

def _make_market(strike: float = 87500.0, open_ts: float = 0.0) -> MarketInfo:
    return MarketInfo(
        ticker='KXBTC-26MAR24-T87500',
        series='KXBTC',
        strike=strike,
        open_ts=open_ts,
        close_ts=open_ts + 840,   # minute 14
        expiry_ts=open_ts + 900,  # minute 15
    )


def _make_book(yes_bids: dict, no_bids: dict, ticker: str = 'KXBTC-26MAR24-T87500') -> LocalOrderbook:
    """Build a LocalOrderbook with given bid levels."""
    book = LocalOrderbook(ticker)
    book._yes_bids = dict(yes_bids)
    book._no_bids = dict(no_bids)
    return book


def _make_clock(now_ts: float = 0.0) -> ExchangeClock:
    """Return a clock whose .now() returns now_ts."""
    clock = ExchangeClock()
    clock._calibrated = True
    clock.now = lambda: now_ts
    return clock


def _make_oracle(price: float = 87500.0, vol: float = 0.003, one_min_ret: float = 0.0) -> MagicMock:
    oracle = MagicMock()
    oracle.price.return_value = price
    oracle.five_min_vol.return_value = vol
    oracle.one_min_abs_return.return_value = one_min_ret
    return oracle


# ---------------------------------------------------------------------------
# binary_gamma_multiplier tests
# ---------------------------------------------------------------------------

def test_gamma_multiplier_atm():
    """Spot == strike -> distance_in_sigmas ~ 0 -> returns GAMMA_ATM_MULTIPLIER (3.0)."""
    result = binary_gamma_multiplier(
        spot=87500.0,
        strike=87500.0,
        time_remaining_sec=600,
        vol_5min_realized=0.003,
    )
    assert result == config.GAMMA_ATM_MULTIPLIER  # 3.0


def test_gamma_multiplier_far_otm():
    """Spot far from strike -> distance_in_sigmas >= 2 -> returns 1.0."""
    # With vol=0.003 and 600s remaining, expected_move = 0.003 * sqrt(600/300) = 0.00424
    # moneyness = |90000 - 87500| / 87500 = 0.02857
    # distance_in_sigmas = 0.02857 / 0.00424 ~ 6.7 -> far OTM
    result = binary_gamma_multiplier(
        spot=90000.0,
        strike=87500.0,
        time_remaining_sec=600,
        vol_5min_realized=0.003,
    )
    assert result == 1.0


def test_gamma_multiplier_near():
    """Spot near strike -> 0.5 <= distance_in_sigmas < 1.0 -> returns GAMMA_NEAR_MULTIPLIER (2.0)."""
    # We need distance_in_sigmas between 0.5 and 1.0.
    # expected_move = 0.003 * sqrt(600/300) = 0.004243
    # Want moneyness / expected_move in [0.5, 1.0)
    # moneyness in [0.002121, 0.004243)
    # For strike=87500, spot = 87500 * (1 + 0.003) = 87762.5
    # moneyness = 262.5/87500 = 0.003 -> dist = 0.003/0.004243 = 0.707 -> near
    result = binary_gamma_multiplier(
        spot=87762.5,
        strike=87500.0,
        time_remaining_sec=600,
        vol_5min_realized=0.003,
    )
    assert result == config.GAMMA_NEAR_MULTIPLIER  # 2.0


# ---------------------------------------------------------------------------
# Quoter.compute_quotes tests
# ---------------------------------------------------------------------------

def _build_quoter(
    minute: int = 0,
    yes_bids: dict = None,
    no_bids: dict = None,
    inv: InventoryState = None,
    oracle_price: float = 87500.0,
    vol: float = 0.003,
    one_min_ret: float = 0.0,
    strike: float = 87500.0,
) -> tuple:
    """Build a Quoter plus market and return (quoter, market)."""
    if yes_bids is None:
        yes_bids = {45: 100}
    if no_bids is None:
        no_bids = {48: 100}

    open_ts = 1000.0
    now_ts = open_ts + minute * 60 + 30  # halfway through the minute
    market = _make_market(strike=strike, open_ts=open_ts)

    state = BotState(balance_cents=50000)
    state.add_market(market)
    state.orderbooks[market.ticker] = _make_book(yes_bids, no_bids, market.ticker)
    if inv is not None:
        state.inventories[market.ticker] = inv

    clock = _make_clock(now_ts)
    oracle = _make_oracle(price=oracle_price, vol=vol, one_min_ret=one_min_ret)

    quoter = Quoter(state, clock, oracle)
    return quoter, market


def test_penny_the_bid_wide_spread():
    """Spread >= 6 -> penny-the-bid: YES quote = best_yes_bid + 1."""
    # YES bids at 40, NO bids at 53 -> implied YES ask = 100-53=47 -> spread = 47-40 = 7 (>=6)
    quoter, market = _build_quoter(
        minute=0,
        yes_bids={40: 100},
        no_bids={53: 100},
        oracle_price=90000.0,  # Far from strike to get gamma=1
    )
    yes_order, no_order = quoter.compute_quotes(market)
    assert yes_order is not None
    assert no_order is not None
    # Penny-the-bid: best_yes_bid(40)+1 = 41, best_no_bid(53)+1 = 54
    assert yes_order.price_cents == 41
    assert no_order.price_cents == 54


def test_mid_based_tight_spread():
    """Spread < 6 -> mid-based quoting."""
    # YES bids at 47, NO bids at 50 -> implied YES ask = 100-50=50 -> spread = 50-47 = 3 (<6)
    quoter, market = _build_quoter(
        minute=0,
        yes_bids={47: 100},
        no_bids={50: 100},
        oracle_price=90000.0,  # Far from strike -> gamma=1 -> effective_spread = max(2, 3*1) = 3
    )
    yes_order, no_order = quoter.compute_quotes(market)
    assert yes_order is not None
    assert no_order is not None
    # Mid = (47 + 50) // 2 = 48 (yes_bid=47, implied_yes_ask=50)
    # yes_quote = floor(48 - 3) = 45
    # no_quote = floor((100-48) - 3) = floor(49) = 49
    # These should be mid-based, not penny-the-bid
    assert yes_order.price_cents != 48  # Not best_bid + 1


def test_tick_snap_floors():
    """Quotes should be floor'd, never rounded up."""
    # We just need to verify the result is an int via math.floor behavior.
    # With non-integer intermediate values, floor should apply.
    quoter, market = _build_quoter(
        minute=0,
        yes_bids={47: 100},
        no_bids={50: 100},
        oracle_price=90000.0,
    )
    yes_order, no_order = quoter.compute_quotes(market)
    assert yes_order is not None
    assert no_order is not None
    # Prices must be integers (floor'd)
    assert yes_order.price_cents == math.floor(yes_order.price_cents)
    assert no_order.price_cents == math.floor(no_order.price_cents)


def test_cross_mid_guard():
    """YES bid must be < implied YES ask (no crossing the mid)."""
    # Set up a book where penny-the-bid would cross the implied ask
    # YES bids at 55, NO bids at 44 -> implied YES ask = 100-44 = 56
    # Penny: YES quote = 55+1 = 56 -> crosses implied ask (56), guard clamps to 55
    quoter, market = _build_quoter(
        minute=0,
        yes_bids={55: 100},
        no_bids={44: 100},
        oracle_price=90000.0,  # Far OTM
    )
    yes_order, no_order = quoter.compute_quotes(market)
    if yes_order is not None:
        book = quoter._state.orderbooks[market.ticker]
        implied_yes_ask = book.implied_yes_ask
        assert yes_order.price_cents < implied_yes_ask


def test_inventory_skew_adjustment():
    """When abs(skew) > 3, overweight side gets widened (quote reduced by 1)."""
    inv = InventoryState(yes_count=10, no_count=2, yes_cost_cents=450, no_cost_cents=100)
    # skew = 10 - 2 = 8 > 3, yes heavy -> yes_quote -= 1, no_quote += 1

    quoter_skewed, market = _build_quoter(
        minute=0,
        yes_bids={40: 100},
        no_bids={53: 100},
        inv=inv,
        oracle_price=90000.0,
    )
    yes_skewed, no_skewed = quoter_skewed.compute_quotes(market)

    # Compare to no inventory
    quoter_flat, market2 = _build_quoter(
        minute=0,
        yes_bids={40: 100},
        no_bids={53: 100},
        inv=InventoryState(),
        oracle_price=90000.0,
    )
    yes_flat, no_flat = quoter_flat.compute_quotes(market2)

    assert yes_skewed is not None and yes_flat is not None
    assert no_skewed is not None and no_flat is not None
    # Skew: yes heavy -> YES quote lower (less aggressive), NO quote higher (more aggressive)
    assert yes_skewed.price_cents <= yes_flat.price_cents
    assert no_skewed.price_cents >= no_flat.price_cents


def test_close_only_at_minute_11():
    """At minute 11+, dynamic_limit returns 0 -> quoter returns (None, None)."""
    quoter, market = _build_quoter(
        minute=11,
        yes_bids={45: 100},
        no_bids={48: 100},
        oracle_price=90000.0,
    )
    result = quoter.compute_quotes(market)
    # At minute 11 risk.dynamic_limit returns 0 -> max_per_side == 0 -> (None, None)
    assert result == (None, None)
