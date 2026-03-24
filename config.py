import os

# Paper trading mode (NO real orders)
PAPER_MODE = True
PAPER_TRADES_FILE = "paper_trades.jsonl"

# Capital simulation
CAPITAL = 500
MAX_PER_MARKET = 50
MAX_PER_SIDE = 25
MAX_CONCURRENT_MARKETS = 2
MAX_SESSION_LOSS = 50

# Quoting parameters
BASE_SPREAD_CENTS = 3
MIN_SPREAD_CENTS = 2
ORDER_SIZE_CONTRACTS = 5
REQUOTE_INTERVAL_SEC = 3

# Window timing (15-min markets)
AGGRESSIVE_CLOSE_MIN = 10    # Minute 10: aggressive maker close
CANCEL_ALL_MIN = 13          # Minute 13: cancel everything
TRADING_LOCK_MIN = 14        # Exchange locks at minute 14
WINDOW_DURATION_SEC = 900    # 15 minutes

# Close phase
CLOSE_REQUOTE_THRESHOLD_CENTS = 3  # Only requote close order if price moved > 3¢

# Dynamic position limits by window minute
POSITION_LIMITS = {
    (0, 5): 25,    # Minutes 0-5: full quoting
    (5, 10): 10,   # Minutes 5-10: winding down
    (11, 15): 0,   # Minutes 11+: close-only
}

# Assets
SERIES = ['KXBTC', 'KXETH']
ASSET_WEIGHTS = {'KXBTC': 0.70, 'KXETH': 0.30}

# Gamma / volatility
GAMMA_ATM_MULTIPLIER = 3.0
GAMMA_NEAR_MULTIPLIER = 2.0
GAMMA_MILD_MULTIPLIER = 1.5
VOL_WIDEN_THRESHOLD = 0.005  # 0.5% 1-min return triggers spread widen

# Adverse selection
ADVERSE_SELECTION_DELAY_SEC = 1.0
ADVERSE_SELECTION_ALERT_PCT = 0.40  # Alert if >40% of fills are adverse

# Kalshi API
KALSHI_API_BASE = os.getenv("KALSHI_API_BASE", "https://api.elections.kalshi.com/trade-api/v2")
KALSHI_WS_BASE = os.getenv("KALSHI_WS_BASE", "wss://trading-api.kalshi.com/trade-api/ws/v2")
KALSHI_API_KEY = os.getenv("KALSHI_API_KEY", "")
KALSHI_PRIVATE_KEY_PATH = os.getenv("KALSHI_PRIVATE_KEY_PATH", "")

# Binance Oracle
BINANCE_WS = "wss://stream.binance.com:9443/ws"

# Rate limiting
KALSHI_WRITES_PER_SEC = 10   # Basic tier
KALSHI_READS_PER_SEC = 20    # Basic tier
