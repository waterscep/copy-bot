"""Tests for volume tracking (models/trade_tape.py)."""
import sys
import os

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))

from models.trade_tape import TradeTape


def test_record_and_volume_since():
    """Basic volume tracking: record trades and compute volume since snapshot."""
    tape = TradeTape()

    # Record some pre-existing volume
    tape.record_trade(45, 20)

    # Snapshot for an order
    tape.snapshot_for_order('order-1')

    # Record new volume after the order was placed
    tape.record_trade(45, 15)
    tape.record_trade(45, 5)

    # volume_since should only count what happened AFTER the snapshot
    vol = tape.volume_since('order-1', 45)
    assert vol == 20  # 15 + 5

    # Volume at a different price should be 0
    vol_other = tape.volume_since('order-1', 50)
    assert vol_other == 0


def test_snapshot_isolation():
    """Different orders see different baselines."""
    tape = TradeTape()

    tape.record_trade(45, 10)
    tape.snapshot_for_order('order-A')

    tape.record_trade(45, 5)
    tape.snapshot_for_order('order-B')

    tape.record_trade(45, 8)

    # Order A: baseline was 10, current is 10+5+8=23 -> volume_since = 13
    assert tape.volume_since('order-A', 45) == 13

    # Order B: baseline was 15, current is 23 -> volume_since = 8
    assert tape.volume_since('order-B', 45) == 8


def test_remove_order_cleans_snapshot():
    """remove_order cleans up the snapshot so volume_since returns 0."""
    tape = TradeTape()

    tape.record_trade(45, 10)
    tape.snapshot_for_order('order-X')
    tape.record_trade(45, 20)

    assert tape.volume_since('order-X', 45) == 20

    tape.remove_order('order-X')

    # After removal, volume_since should return 0 (no snapshot)
    assert tape.volume_since('order-X', 45) == 0
