"""Tests for inventory tracking (strategy/inventory.py)."""
import sys
import os

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))

from strategy.inventory import InventoryManager
from models.types import InventoryState


# ---------------------------------------------------------------------------
# InventoryState property tests
# ---------------------------------------------------------------------------

def test_paired_count():
    """paired = min(yes_count, no_count)."""
    inv = InventoryState(yes_count=7, no_count=3, yes_cost_cents=350, no_cost_cents=150)
    assert inv.paired == 3


def test_unhedged_side():
    """Correct side identified as unhedged."""
    # More YES than NO -> unhedged side is 'yes'
    inv_yes_heavy = InventoryState(yes_count=10, no_count=4)
    assert inv_yes_heavy.unhedged_side == 'yes'
    assert inv_yes_heavy.unhedged == 6

    # More NO than YES -> unhedged side is 'no'
    inv_no_heavy = InventoryState(yes_count=2, no_count=8)
    assert inv_no_heavy.unhedged_side == 'no'
    assert inv_no_heavy.unhedged == 6

    # Equal -> unhedged_side is 'yes' (by convention: yes_count >= no_count)
    inv_equal = InventoryState(yes_count=5, no_count=5)
    assert inv_equal.unhedged_side == 'yes'
    assert inv_equal.unhedged == 0


# ---------------------------------------------------------------------------
# InventoryManager.settle tests
# ---------------------------------------------------------------------------

def test_settle_paired_profit():
    """Paired contracts yield profit: 100 - avg_yes - avg_no per pair."""
    mgr = InventoryManager('KXBTC-TEST')
    # Buy 5 YES at 45c each and 5 NO at 48c each
    mgr.on_fill('yes', 'buy', 5, 45)
    mgr.on_fill('no', 'buy', 5, 48)

    assert mgr.state.paired == 5
    assert mgr.state.unhedged == 0

    # Settlement: each pair pays 100c.  Cost per pair = 45 + 48 = 93c.  Profit = 7c per pair.
    pnl = mgr.settle('yes')  # Result doesn't matter for fully paired
    assert pnl == 5 * (100 - 45 - 48)  # 5 * 7 = 35


def test_settle_unhedged_win():
    """Unhedged contracts win if settlement result matches the unhedged side."""
    mgr = InventoryManager('KXBTC-TEST')
    # Buy 8 YES at 40c, 3 NO at 55c
    mgr.on_fill('yes', 'buy', 8, 40)
    mgr.on_fill('no', 'buy', 3, 55)

    assert mgr.state.paired == 3
    assert mgr.state.unhedged == 5
    assert mgr.state.unhedged_side == 'yes'

    # Settle YES -> unhedged YES wins (100c payout per contract)
    pnl = mgr.settle('yes')

    # Paired profit: 3 * (100 - 40 - 55) = 3 * 5 = 15
    # Unhedged win: 5 * (100 - 40) = 5 * 60 = 300
    assert pnl == 15 + 300  # 315


def test_settle_unhedged_loss():
    """Unhedged contracts lose if settlement result doesn't match."""
    mgr = InventoryManager('KXBTC-TEST')
    # Buy 8 YES at 40c, 3 NO at 55c
    mgr.on_fill('yes', 'buy', 8, 40)
    mgr.on_fill('no', 'buy', 3, 55)

    assert mgr.state.unhedged_side == 'yes'

    # Settle NO -> unhedged YES loses (0 payout, lose cost)
    pnl = mgr.settle('no')

    # Paired profit: 3 * (100 - 40 - 55) = 15
    # Unhedged loss: -5 * 40 = -200  (lose the cost of 5 YES at 40c avg)
    assert pnl == 15 - 200  # -185
