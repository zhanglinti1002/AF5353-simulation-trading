"""Global configuration for the AF5353 Simulation Trading platform."""

from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent

# load local Neon/Postgres connection string from .env.local if present
try:
    from dotenv import load_dotenv
    load_dotenv(BASE_DIR / ".env.local")
except Exception:
    pass
DATA_DIR = BASE_DIR / "data"
DB_PATH = DATA_DIR / "simulation.db"
ASSETS_CSV = DATA_DIR / "assets.csv"
ACCOUNTS_CSV = DATA_DIR / "accounts.csv"

# Account / trading defaults
INITIAL_CASH = 100_000.0
DEFAULT_PASSWORD = "PolyU2026!"       # hashed when accounts are initialised

# Short-selling & margin rules
INITIAL_MARGIN_RATE = 0.50            # 50% initial margin
MAINTENANCE_MARGIN_RATE = 0.25        # 25% maintenance margin

# Risk-free asset (T-bill)
TBILL_FRED_SERIES = "DGS3MO"
TRADING_DAYS_PER_YEAR = 252

# Trading rules
EXECUTION_PRICE_RULE = "close"        # daily closing price
MARKET_TIMEZONE = "America/New_York"  # US market

# Market data history window
DATA_START_DATE = "2020-01-01"
DATA_END_DATE = None                  # None = latest available date

# Virtual-account strategies (Step 6)
EXPERT_UNIVERSES = {
    "ai_tech_sector": ["IYW", "AAPL", "TSLA"],   # Virtual Industry Expert 1: AI/Tech
    "energy_sector":  ["IYE", "USO"],             # Virtual Industry Expert 2: Energy
}
AI_MOMENTUM_LOOKBACK = 60             # trading days for AI Expert momentum
AI_TOP_N = 5                          # hold top N positive-momentum assets, equal weight


# ---------------------------------------------------------------------------
# Trading frictions (spread + temporary price impact)
# ---------------------------------------------------------------------------
IMPACT_COEF = 0.03                 # square-root temporary impact coefficient
MAX_IMPACT_PCT = 0.10              # cap impact at 10% of price
DEFAULT_SPREAD_BPS = 10.0
DEFAULT_ADV_USD = 50_000_000.0
TRADING_LOG_MIN_CHARS = 10         # minimum short trading log length

# ---------------------------------------------------------------------------
# Benchmark portfolio: 7 asset classes equal weight (includes Cash/T-bill)
# ---------------------------------------------------------------------------
BENCHMARK_CLASSES = [
    "US Equity", "International Equity", "Fixed Income",
    "Commodities", "Gold", "Real Estate", "Cash",
]
BENCHMARK_WEIGHT_EACH = 1.0 / len(BENCHMARK_CLASSES)
# Representative ETF(s) per risk asset class for benchmark class returns.
BENCHMARK_REPRESENTATIVES = {
    "US Equity": ["IVV"],
    "International Equity": ["IEFA"],
    "Fixed Income": ["AGG"],
    "Commodities": ["DBC"],
    "Gold": ["GLD"],
    "Real Estate": ["IYR"],
}
BENCHMARK_REBALANCE_DAILY = True

# ---------------------------------------------------------------------------
# Asset detail indicators
# ---------------------------------------------------------------------------
SMA_DEFAULT = 50
LMA_DEFAULT = 200
RETURN_3M_DAYS = 63
RETURN_6M_DAYS = 126
HIGH_52W_DAYS = 252

# ---------------------------------------------------------------------------
# Class / group phase
# ---------------------------------------------------------------------------
CLASS_NAMES = ["Class A", "Class B", "Class C"]
DEFAULT_GROUP_PHASE_START_DATE = None   # None = not started; set a YYYY-MM-DD date
COMPOSITE_WEIGHTS = {
    "total_return": 0.40,
    "sharpe": 0.25,
    "max_drawdown": 0.15,
    "alpha": 0.10,
    "trading_log_quality": 0.10,
}

# Strategy expert accounts (virtual trading)
STRATEGY_EXPERTS = {
    "EXP_FACTOR": {"name": "Factor Trading Expert", "strategy_type": "factor_expert"},
    "EXP_STYLE": {"name": "Style Investing Expert", "strategy_type": "style_expert"},
    "EXP_ML": {"name": "Machine Learning Expert", "strategy_type": "ml_expert"},
    "EXP_MACRO": {"name": "Macro Rotation Expert", "strategy_type": "macro_expert"},
    "EXP_EVENT": {"name": "Event Study Expert", "strategy_type": "event_expert"},
    "EXP_TS": {"name": "Time-Series Trading Expert", "strategy_type": "time_series_expert"},
}

# Fundamentals / news cache (hours)
CACHE_FUNDAMENTALS_HOURS = 24
CACHE_NEWS_MINUTES = 30
CACHE_MACRO_HOURS = 24
CACHE_WORLD_BANK_HOURS = 168

# Industry peer groups for our individual stocks
STOCK_PEERS = {
    "AAPL": ["AAPL", "MSFT", "GOOGL", "AMZN", "META", "HPQ"],
    "KO": ["KO", "PEP", "MNST", "KDP", "COKE"],
    "TSLA": ["TSLA", "GM", "F", "RIVN", "LCID", "NIO"],
    "WMT": ["WMT", "COST", "TGT", "KR", "DG", "DLTR"],
}

# Short selling / margin financing costs (annual rates, accrued daily on trading days)
SHORT_BORROW_RATE_ANNUAL = 0.02        # 2% p.a. on short market value
MARGIN_FINANCING_RATE_ANNUAL = 0.05    # 5% p.a. on leveraged/gross exposure above equity

# Historical backfill assumptions
STUDENT_HISTORY_START = "2025-09-01"
TEST_STUDENT_HISTORY_START = "2020-01-02"
BACKFILL_HISTORY_START = "2025-01-02"


# Expert universes
STYLE_ETFS = ["VTV", "VUG", "MTUM", "QUAL", "USMV", "SPLV", "SPHB", "IWM", "IJR", "IJH",
              "SCHD", "VYM", "LRGF", "GSLC", "SPY", "VV"]
FACTOR_ETFS = ["VTV", "VUG", "MTUM", "QUAL", "USMV", "SPLV", "SPHB", "IWM", "IJR", "IJH",
               "SCHD", "VYM", "LRGF", "GSLC"]
MACRO_SECTOR_ETFS = ["XLY", "XLP", "XLE", "XLF", "XLV", "XLI", "XLB", "XLK", "XLU", "XLRE", "XLC"]
MACRO_DEFENSIVE_ETFS = ["XLP", "XLU", "XLV", "XLRE", "IEF", "TLT", "GLD", "IAU"]
