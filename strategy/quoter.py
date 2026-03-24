"""
Quoting Engine: computes optimal bid prices for YES and NO sides.
- Penny-the-bid when spread >= 6¢ (bid 1¢ inside best bid)
- Mid-based quoting when spread < 6¢
- Gamma multiplier widens spread at ATM (spot ≈ strike)
- Pessimistic tick snapping (floor)
- Cross-mid rejection guard
- Inventory skew adjustment
- Volatility-based widening
"""
import math
import logging
from typing import Optional, Tuple

from models.types import Order, MarketInfo
from models.orderbook import LocalOrderbook
from models.state import BotState
from core.clock import ExchangeClock
from core.oracle import PriceOracle
import config
import risk

log = logging.getLogger('mm-bot.quoter')


def binary_gamma_multiplier(spot: float, strike: float, time_remaining_sec: float, vol_5min_realized: float) -> float:
    """
    ATM binary options have peak gamma. Widen spreads proportionally.

    vol_5min_realized: rolling 5-minute realized vol as raw percentage
    (e.g., 0.003 = 0.3% move over 5 minutes). NOT annualized.

    Scale to remaining time: expected_move = vol_5min * sqrt(time_remaining / 300)
    where 300 = 5 minutes in seconds (matching vol input horizon).
    """
    if strike <= 0 or spot <= 0:
        return 1.0

    moneyness = abs(spot - strike) / strike
    expected_move = vol_5min_realized * math.sqrt(time_remaining_sec / 300) if time_remaining_sec > 0 else 0

    if expected_move <= 0:
        return 1.0

    distance_in_sigmas = moneyness / expected_move

    if distance_in_sigmas < 0.5:
        return config.GAMMA_ATM_MULTIPLIER    # 3.0
    elif distance_in_sigmas < 1.0:
        return config.GAMMA_NEAR_MULTIPLIER   # 2.0
    elif distance_in_sigmas < 2.0:
        return config.GAMMA_MILD_MULTIPLIER   # 1.5
    else:
        return 1.0


class Quoter:
    """Computes quotes for a single market."""

    def __init__(self, state: BotState, clock: ExchangeClock, oracle: PriceOracle):
        self._state = state
        self._clock = clock
        self._oracle = oracle

    def compute_quotes(
        self,
        market: MarketInfo,
    ) -> Tuple[Optional[Order], Optional[Order]]:
        """
        Compute YES and NO bid quotes.
        Returns (yes_order, no_order) or (None, None) if we shouldn't quote.
        Returns ('CANCEL_ALL', None) if we should cancel all orders.
        """
        book = self._state.orderbooks.get(market.ticker)
        inv = self._state.inventories.get(market.ticker)
        minute = self._clock.window_minute(market)

        if not book or not book.is_valid:
            return None, None

        # Window phase checks
        max_per_side = risk.dynamic_limit(minute)

        if minute >= config.TRADING_LOCK_MIN:
            return None, None  # Exchange locked

        if minute >= config.CANCEL_ALL_MIN:
            return 'CANCEL_ALL', None

        if max_per_side == 0:
            return None, None  # Close-only phase

        # Get oracle data for gamma calculation
        oracle_price = self._oracle.price(market.series)
        time_remaining = self._clock.seconds_remaining(market)
        vol = self._oracle.five_min_vol(market.series)

        # Gamma multiplier
        gamma_mult = 1.0
        if oracle_price and market.strike > 0:
            gamma_mult = binary_gamma_multiplier(oracle_price, market.strike, time_remaining, vol)

        effective_spread = max(
            config.MIN_SPREAD_CENTS,
            int(config.BASE_SPREAD_CENTS * gamma_mult)
        )

        mid = book.mid_price_cents
        if mid is None:
            return None, None

        # === PENNY-THE-BID vs MID-BASED ===
        spread = book.spread_cents or 0

        if spread >= 6 and book.best_yes_bid and book.best_no_bid:
            # Wide spread: penny the best bid on each side
            yes_quote = book.best_yes_bid + 1
            no_quote = book.best_no_bid + 1
        else:
            # Tight spread: quote at mid - half_spread
            yes_quote = mid - effective_spread
            no_quote = (100 - mid) - effective_spread

        # === TICK SNAPPING (pessimistic floor) ===
        yes_quote = math.floor(yes_quote)
        no_quote = math.floor(no_quote)

        # === SPREAD SAFETY ===
        if yes_quote + no_quote > 100 - 2 * config.MIN_SPREAD_CENTS:
            yes_quote = mid - effective_spread
            no_quote = (100 - mid) - effective_spread
            yes_quote = math.floor(yes_quote)
            no_quote = math.floor(no_quote)

        # === CROSS-MID REJECTION GUARD ===
        implied_yes_ask = book.implied_yes_ask
        if implied_yes_ask is not None and yes_quote >= implied_yes_ask:
            yes_quote = implied_yes_ask - 1

        implied_no_ask = book.implied_no_ask
        if implied_no_ask is not None and no_quote >= implied_no_ask:
            no_quote = implied_no_ask - 1

        # === INVENTORY SKEW ===
        if inv:
            skew = inv.yes_count - inv.no_count
            if abs(skew) > 3:
                if skew > 0:
                    yes_quote -= 1  # Less aggressive on YES (we have too many)
                    no_quote += 1   # More aggressive on NO
                else:
                    yes_quote += 1
                    no_quote -= 1

        # === TIME DECAY ===
        if time_remaining < 300:  # Last 5 min
            yes_quote -= 1
            no_quote -= 1

        # === VOLATILITY ADJUSTMENT ===
        one_min_ret = self._oracle.one_min_abs_return(market.series)
        if one_min_ret > config.VOL_WIDEN_THRESHOLD:
            yes_quote -= 1
            no_quote -= 1

        # Clamp to valid range
        yes_quote = max(1, min(98, yes_quote))
        no_quote = max(1, min(98, no_quote))

        # Build orders
        yes_order = Order(
            ticker=market.ticker,
            side='yes',
            action='buy',
            count=config.ORDER_SIZE_CONTRACTS,
            price_cents=yes_quote,
        )
        no_order = Order(
            ticker=market.ticker,
            side='no',
            action='buy',
            count=config.ORDER_SIZE_CONTRACTS,
            price_cents=no_quote,
        )

        return yes_order, no_order
