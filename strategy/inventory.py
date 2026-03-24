"""
Inventory Tracker: manages paired/unhedged position accounting.
Paired contracts = min(YES, NO) -> guaranteed $1.00 payout per pair.
Unhedged = |YES - NO| -> directional binary risk.
"""
import logging
from models.types import InventoryState

log = logging.getLogger('mm-bot.inventory')


class InventoryManager:
    """Manages inventory for a single market."""

    def __init__(self, ticker: str):
        self.ticker = ticker
        self.state = InventoryState()

    def on_fill(self, side: str, action: str, count: int, price_cents: int):
        """Update inventory from a fill."""
        if side == 'yes':
            if action == 'buy':
                self.state.yes_count += count
                self.state.yes_cost_cents += price_cents * count
            elif action == 'sell':
                if self.state.yes_count >= count:
                    # Reduce cost proportionally
                    avg = self.state.yes_cost_cents / self.state.yes_count if self.state.yes_count else 0
                    self.state.yes_count -= count
                    self.state.yes_cost_cents -= int(avg * count)
        elif side == 'no':
            if action == 'buy':
                self.state.no_count += count
                self.state.no_cost_cents += price_cents * count
            elif action == 'sell':
                if self.state.no_count >= count:
                    avg = self.state.no_cost_cents / self.state.no_count if self.state.no_count else 0
                    self.state.no_count -= count
                    self.state.no_cost_cents -= int(avg * count)

        log.debug(
            f"{self.ticker}: YES={self.state.yes_count} NO={self.state.no_count} "
            f"paired={self.state.paired} unhedged={self.state.unhedged} "
            f"({self.state.unhedged_side})"
        )

    def settle(self, result: str) -> int:
        """
        Settle the market. Returns P&L in cents.
        result: 'yes' or 'no' (which side won)
        """
        pnl = 0

        # Paired contracts: guaranteed $1.00 per pair
        paired = self.state.paired
        if paired > 0:
            # Avg cost per pair
            avg_yes = self.state.yes_cost_cents / self.state.yes_count if self.state.yes_count else 0
            avg_no = self.state.no_cost_cents / self.state.no_count if self.state.no_count else 0
            pnl += int(paired * (100 - avg_yes - avg_no))

        # Unhedged contracts: winner gets 100c, loser gets 0
        unhedged = self.state.unhedged
        if unhedged > 0:
            side = self.state.unhedged_side
            if side == result:
                # We win -- payout is 100c per contract minus cost
                if side == 'yes':
                    avg_cost = self.state.yes_cost_cents / self.state.yes_count if self.state.yes_count else 0
                else:
                    avg_cost = self.state.no_cost_cents / self.state.no_count if self.state.no_count else 0
                pnl += int(unhedged * (100 - avg_cost))
            else:
                # We lose -- 0 payout, lose the cost
                if side == 'yes':
                    avg_cost = self.state.yes_cost_cents / self.state.yes_count if self.state.yes_count else 0
                else:
                    avg_cost = self.state.no_cost_cents / self.state.no_count if self.state.no_count else 0
                pnl -= int(unhedged * avg_cost)

        log.info(
            f"{self.ticker} SETTLED ({result}): paired={paired} unhedged={unhedged} "
            f"({self.state.unhedged_side}) P&L={pnl:+d}c"
        )

        return pnl

    def reset(self):
        """Reset for a new market window."""
        self.state = InventoryState()
