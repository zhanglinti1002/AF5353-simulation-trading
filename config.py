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
