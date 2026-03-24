"""
Central Bot State: single source of truth for all runtime state.
All modules read from and write to this object.
"""
from typing import Dict, Optional

from models.types import MarketInfo, Order, InventoryState, OraclePrice
from models.orderbook import LocalOrderbook
from models.trade_tape import TradeTape
import config


class BotState:
    """Global mutable state for the bot."""

    def __init__(self, balance_cents: int = 0):
        # Account
        self.balance_cents: int = balance_cents  # Simulated balance in cents
        self.session_pnl_cents: int = 0          # Running P&L for the session

        # Markets
        self.active_markets: Dict[str, MarketInfo] = {}   # ticker → MarketInfo

        # Orderbooks (one per market)
        self.orderbooks: Dict[str, LocalOrderbook] = {}   # ticker → LocalOrderbook

        # Trade tapes (one per market, for queue simulation)
        self.trade_tapes: Dict[str, TradeTape] = {}       # ticker → TradeTape

        # Inventory (one per market)
        self.inventories: Dict[str, InventoryState] = {}   # ticker → InventoryState

        # Open orders (global, keyed by client_order_id)
        self.open_orders: Dict[str, Order] = {}            # order_id → Order

        # Oracle prices
        self.oracle_prices: Dict[str, OraclePrice] = {}    # 'BTC'/'ETH' → OraclePrice

        # Settlement results for P&L tracking
        self.settled_markets: list = []  # List of (MarketInfo, InventoryState, pnl_cents)

    def locked_capital_cents(self) -> int:
        """Capital committed to open orders + positions."""
        # Open buy orders: locked at their price × count
        order_lock = sum(
            o.price_cents * o.count
            for o in self.open_orders.values()
            if o.action == 'buy' and o.status == 'open'
        )
        # No additional lock for positions — they were already paid for via fills
        return order_lock

    def available_capital_cents(self) -> int:
        """Capital available for new orders."""
        return self.balance_cents - self.locked_capital_cents()

    def open_orders_for(self, ticker: str) -> list:
        """All open orders for a specific market."""
        return [
            o for o in self.open_orders.values()
            if o.ticker == ticker and o.status == 'open'
        ]

    def add_market(self, market: MarketInfo):
        """Register a new active market."""
        self.active_markets[market.ticker] = market
        self.orderbooks[market.ticker] = LocalOrderbook(market.ticker)
        self.trade_tapes[market.ticker] = TradeTape()
        self.inventories[market.ticker] = InventoryState()

    def remove_market(self, ticker: str):
        """Clean up after a market settles."""
        self.active_markets.pop(ticker, None)
        self.orderbooks.pop(ticker, None)
        self.trade_tapes.pop(ticker, None)
        # Keep inventory for settlement P&L

    def register_order(self, order: Order):
        """Add a new order to state."""
        order.status = 'open'
        self.open_orders[order.client_order_id] = order

    def cancel_order(self, order_id: str):
        """Mark an order as cancelled."""
        order = self.open_orders.get(order_id)
        if order:
            order.status = 'cancelled'
            # Clean up trade tape snapshot
            ticker = order.ticker
            if ticker in self.trade_tapes:
                self.trade_tapes[ticker].remove_order(order_id)

    def cancel_all_for(self, ticker: str) -> list:
        """Cancel all open orders for a market. Returns cancelled order IDs."""
        cancelled = []
        for oid, order in list(self.open_orders.items()):
            if order.ticker == ticker and order.status == 'open':
                order.status = 'cancelled'
                if ticker in self.trade_tapes:
                    self.trade_tapes[ticker].remove_order(oid)
                cancelled.append(oid)
        return cancelled
