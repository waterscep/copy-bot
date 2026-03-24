"""
Risk Manager: dynamic position limits, drawdown stops, capital locking.
Position limits ramp down as the trading window progresses:
  Min 0-5:  25 contracts per side (full quoting)
  Min 5-10: 10 contracts per side (winding down)
  Min 11+:  0 (close-only, no new opening positions)
"""
import logging
from models.types import Order
from models.state import BotState
from models.types import MarketInfo
from core.clock import ExchangeClock
import config

log = logging.getLogger('mm-bot.risk')


def dynamic_limit(minute: int) -> int:
    """Max contracts per side based on current window minute."""
    for (start, end), limit in config.POSITION_LIMITS.items():
        if start <= minute < end:
            return limit
    return 0


def check_order(order: Order, state: BotState, clock: ExchangeClock, market: MarketInfo) -> tuple[bool, str]:
    """
    Check if an order passes all risk checks.
    Returns (allowed, reason).
    """
    minute = clock.window_minute(market)
    max_side = dynamic_limit(minute)

    # 1. Close-only check
    if max_side == 0 and order.action == 'buy':
        return False, f"Close-only at minute {minute}"

    # 2. Per-side position limit
    inv = state.inventories.get(order.ticker)
    if inv:
        current_side = inv.yes_count if order.side == 'yes' else inv.no_count
        if order.action == 'buy' and current_side + order.count > max_side:
            return False, f"Side limit: {current_side}+{order.count} > {max_side} at minute {minute}"

    # 3. Per-market capital limit
    market_exposure = 0
    if inv:
        market_exposure = inv.yes_cost_cents + inv.no_cost_cents
    order_cost = order.price_cents * order.count
    if market_exposure + order_cost > config.MAX_PER_MARKET * 100:
        return False, f"Market cap: ${(market_exposure + order_cost)/100:.2f} > ${config.MAX_PER_MARKET}"

    # 4. Per-side capital limit
    side_exposure = 0
    if inv:
        side_exposure = inv.yes_cost_cents if order.side == 'yes' else inv.no_cost_cents
    if side_exposure + order_cost > config.MAX_PER_SIDE * 100:
        return False, f"Side cap: ${(side_exposure + order_cost)/100:.2f} > ${config.MAX_PER_SIDE}"

    # 5. Available capital
    if state.available_capital_cents() < order_cost:
        return False, f"Insufficient capital: need {order_cost}c, have {state.available_capital_cents()}c"

    # 6. Session drawdown stop
    if state.session_pnl_cents <= -config.MAX_SESSION_LOSS * 100:
        return False, f"Session drawdown stop: P&L={state.session_pnl_cents/100:.2f} <= -${config.MAX_SESSION_LOSS}"

    return True, "OK"


def should_pause(state: BotState) -> bool:
    """Should we stop trading entirely?"""
    return state.session_pnl_cents <= -config.MAX_SESSION_LOSS * 100


def should_widen_spread(inv) -> bool:
    """Should we widen spread due to inventory skew?"""
    if inv is None:
        return False
    total = inv.yes_count + inv.no_count
    if total == 0:
        return False
    return inv.unhedged > 0.6 * total
