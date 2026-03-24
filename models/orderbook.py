"""
Local Orderbook: maintained from Kalshi WebSocket orderbook_delta messages.
Binary-aware: YES bid at X¢ = NO ask at (100-X)¢.

Orderbook structure from Kalshi:
- yes_bids: list of [price_cents, quantity] - people wanting to buy YES
- no_bids: list of [price_cents, quantity] - people wanting to buy NO

Implied asks:
- Implied YES ask = 100 - best NO bid (someone's NO buy = our YES sell)
- Implied NO ask = 100 - best YES bid (someone's YES buy = our NO sell)
"""
from typing import Dict, List, Optional, Tuple
from models.types import BookSnapshot


class LocalOrderbook:
    """Orderbook for a single Kalshi market."""

    def __init__(self, ticker: str):
        self.ticker = ticker
        # price_cents → quantity (sorted by price descending for bids)
        self._yes_bids: Dict[int, int] = {}
        self._no_bids: Dict[int, int] = {}
        self._sequence: int = 0
        self._last_update: float = 0.0

    @property
    def sequence(self) -> int:
        return self._sequence

    def rebuild_from_snapshot(self, snapshot: dict):
        """
        Rebuild entire book from REST GET /markets/{ticker}/orderbook response.
        Called on startup and after WS sequence gaps.
        """
        self._yes_bids.clear()
        self._no_bids.clear()

        for price, qty in snapshot.get('yes', []):
            if qty > 0:
                self._yes_bids[int(price)] = int(qty)

        for price, qty in snapshot.get('no', []):
            if qty > 0:
                self._no_bids[int(price)] = int(qty)

    def apply_delta(self, delta: dict, sequence: int, exchange_ts: float):
        """
        Apply an orderbook_delta WS message.
        delta format: {'yes': [[price, new_qty], ...], 'no': [[price, new_qty], ...]}
        A qty of 0 means remove that level.
        """
        self._sequence = sequence
        self._last_update = exchange_ts

        for price, qty in delta.get('yes', []):
            price = int(price)
            qty = int(qty)
            if qty <= 0:
                self._yes_bids.pop(price, None)
            else:
                self._yes_bids[price] = qty

        for price, qty in delta.get('no', []):
            price = int(price)
            qty = int(qty)
            if qty <= 0:
                self._no_bids.pop(price, None)
            else:
                self._no_bids[price] = qty

    @property
    def best_yes_bid(self) -> Optional[int]:
        """Highest YES bid price in cents."""
        return max(self._yes_bids.keys()) if self._yes_bids else None

    @property
    def best_no_bid(self) -> Optional[int]:
        """Highest NO bid price in cents."""
        return max(self._no_bids.keys()) if self._no_bids else None

    @property
    def implied_yes_ask(self) -> Optional[int]:
        """Implied YES ask = 100 - best NO bid."""
        nb = self.best_no_bid
        return (100 - nb) if nb is not None else None

    @property
    def implied_no_ask(self) -> Optional[int]:
        """Implied NO ask = 100 - best YES bid."""
        yb = self.best_yes_bid
        return (100 - yb) if yb is not None else None

    @property
    def mid_price_cents(self) -> Optional[int]:
        """
        Mid price = average of best YES bid and implied YES ask.
        Returns None if book is empty on either side.
        """
        yb = self.best_yes_bid
        ya = self.implied_yes_ask
        if yb is None or ya is None:
            return None
        return (yb + ya) // 2

    @property
    def spread_cents(self) -> Optional[int]:
        """Spread = implied YES ask - best YES bid."""
        yb = self.best_yes_bid
        ya = self.implied_yes_ask
        if yb is None or ya is None:
            return None
        return ya - yb

    def depth_at(self, side: str, price_cents: int) -> int:
        """Total quantity at a specific price level."""
        if side == 'yes':
            return self._yes_bids.get(price_cents, 0)
        else:
            return self._no_bids.get(price_cents, 0)

    def depth_at_or_better(self, side: str, price_cents: int) -> int:
        """Total quantity at price_cents or better (higher for bids)."""
        bids = self._yes_bids if side == 'yes' else self._no_bids
        return sum(qty for p, qty in bids.items() if p >= price_cents)

    def best_bid_for(self, side: str) -> Optional[int]:
        """Best bid price for the given side."""
        if side == 'yes':
            return self.best_yes_bid
        return self.best_no_bid

    def snapshot(self) -> BookSnapshot:
        """Take a snapshot of current book state."""
        return BookSnapshot(
            best_yes_bid=self.best_yes_bid,
            best_no_bid=self.best_no_bid,
            mid_cents=self.mid_price_cents,
            spread_cents=self.spread_cents,
            yes_depth_at_best=self._yes_bids.get(self.best_yes_bid, 0) if self.best_yes_bid else 0,
            no_depth_at_best=self._no_bids.get(self.best_no_bid, 0) if self.best_no_bid else 0,
        )

    @property
    def is_valid(self) -> bool:
        """Book has both sides populated."""
        return self.best_yes_bid is not None and self.best_no_bid is not None
