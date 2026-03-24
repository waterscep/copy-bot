"""
Trade Tape: tracks cumulative traded volume at each price level.
Used by the FillSimulator to determine realistic queue-based fills.

When we place a simulated order, we snapshot the current cumulative volume.
A fill only occurs when new volume at our price exceeds our queue_ahead position.
"""
from collections import defaultdict
from copy import deepcopy
from typing import Dict


class TradeTape:
    """Per-market traded volume tracker."""

    def __init__(self):
        # price_cents → cumulative contracts traded at that price
        self._volume: Dict[int, int] = defaultdict(int)
        # order_id → snapshot of _volume at time of order placement
        self._order_snapshots: Dict[str, Dict[int, int]] = {}

    def record_trade(self, price_cents: int, count: int):
        """Record a trade from the Kalshi trade WS channel."""
        self._volume[price_cents] += count

    def snapshot_for_order(self, order_id: str):
        """
        Take a snapshot of current volumes when placing an order.
        This captures the baseline so we can compute volume_since.
        """
        self._order_snapshots[order_id] = dict(self._volume)

    def volume_since(self, order_id: str, price_cents: int) -> int:
        """
        How many contracts have traded at this price since the order was placed?
        Returns 0 if no snapshot exists for this order.
        """
        snapshot = self._order_snapshots.get(order_id)
        if snapshot is None:
            return 0
        baseline = snapshot.get(price_cents, 0)
        current = self._volume.get(price_cents, 0)
        return max(0, current - baseline)

    def remove_order(self, order_id: str):
        """Clean up snapshot when order is filled or cancelled."""
        self._order_snapshots.pop(order_id, None)

    def total_volume(self) -> int:
        """Total contracts traded across all price levels."""
        return sum(self._volume.values())

    def reset(self):
        """Reset for a new market window."""
        self._volume.clear()
        self._order_snapshots.clear()
