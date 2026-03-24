from dataclasses import dataclass, field
from typing import Optional
from uuid import uuid4


@dataclass
class MarketInfo:
    """A Kalshi 15-min binary contract."""
    ticker: str                  # e.g. KXBTC-26MAR24-T87500
    series: str                  # e.g. KXBTC
    strike: float                # e.g. 87500.0
    open_ts: float               # Exchange timestamp when window opened
    close_ts: float              # Exchange timestamp when trading locks (minute 14)
    expiry_ts: float             # Exchange timestamp of settlement (minute 15)
    status: str = 'open'         # open, closed, settled
    settlement_result: Optional[str] = None  # 'yes' or 'no' after settlement


@dataclass
class Order:
    """A simulated or real order."""
    ticker: str
    side: str                    # 'yes' or 'no'
    action: str                  # 'buy' or 'sell'
    count: int                   # Number of contracts
    price_cents: int             # Price in cents (1-99)
    client_order_id: str = field(default_factory=lambda: str(uuid4()))
    timestamp: float = 0.0      # Kalshi exchange time when placed
    status: str = 'pending'      # pending, open, filled, cancelled
    queue_ahead: int = 0         # Estimated contracts ahead in queue at time of placement


@dataclass
class Fill:
    """A simulated or real fill."""
    order: Order
    fill_price_cents: int
    fill_count: int
    timestamp: float             # Kalshi exchange time of fill
    mid_at_fill: int             # Book mid-price at fill time (cents)
    mid_after_1s: Optional[int] = None   # Mid-price 1s after fill (adverse selection)
    adverse: Optional[bool] = None       # True if mid moved against us
    simulated: bool = True


@dataclass
class InventoryState:
    """Snapshot of current inventory for a market."""
    yes_count: int = 0
    no_count: int = 0
    yes_cost_cents: int = 0      # Total cents spent on YES
    no_cost_cents: int = 0       # Total cents spent on NO

    @property
    def paired(self) -> int:
        return min(self.yes_count, self.no_count)

    @property
    def unhedged(self) -> int:
        return abs(self.yes_count - self.no_count)

    @property
    def unhedged_side(self) -> str:
        if self.yes_count >= self.no_count:
            return 'yes'
        return 'no'

    @property
    def locked_profit_cents(self) -> int:
        """Paired contracts guarantee $1.00 = 100¢ payout per pair."""
        if self.paired == 0:
            return 0
        avg_yes = self.yes_cost_cents / self.yes_count if self.yes_count else 0
        avg_no = self.no_cost_cents / self.no_count if self.no_count else 0
        return int(self.paired * (100 - avg_yes - avg_no))


@dataclass
class BookSnapshot:
    """Snapshot of orderbook state at a point in time."""
    best_yes_bid: Optional[int] = None
    best_no_bid: Optional[int] = None
    mid_cents: Optional[int] = None
    spread_cents: Optional[int] = None
    yes_depth_at_best: int = 0
    no_depth_at_best: int = 0


@dataclass
class PaperTradeLog:
    """Single entry in paper_trades.jsonl."""
    exchange_timestamp: float
    local_timestamp: float
    action: str                  # PLACE, CANCEL, FILL, SETTLE, REQUOTE, CANCEL_ALL
    ticker: str
    order: Optional[dict] = None
    fill: Optional[dict] = None
    book_snapshot: Optional[dict] = None
    inventory: Optional[dict] = None
    oracle_price: Optional[float] = None
    gamma_multiplier: Optional[float] = None
    pnl_cents: Optional[int] = None
    notes: Optional[str] = None


@dataclass
class OraclePrice:
    """Price data from Binance for an asset."""
    asset: str                   # 'BTC' or 'ETH'
    price: float                 # Current spot price
    one_min_return: float = 0.0  # Absolute 1-min return
    five_min_vol: float = 0.0    # 5-min realized vol (raw %, NOT annualized)
    timestamp: float = 0.0       # Kalshi-mapped timestamp
