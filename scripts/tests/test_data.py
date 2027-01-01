"""Validate Step 3 market data in the database."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pandas as pd

import config
import db


def run():
    conn = db.get_connection(config.DB_PATH)  # explicit path -> local SQLite
    try:
        # prices
        n_prices = conn.execute("SELECT COUNT(*) FROM prices").fetchone()[0]
        n_tickers = conn.execute("SELECT COUNT(DISTINCT ticker) FROM prices").fetchone()[0]
        assert n_prices > 0, "prices table is empty"
        assets = [r["ticker"] for r in conn.execute("SELECT ticker FROM assets WHERE active=1").fetchall()]
        priced = {r["ticker"] for r in conn.execute("SELECT DISTINCT ticker FROM prices").fetchall()}
        missing = sorted(set(assets) - priced)
        print(f"prices rows: {n_prices:,} | tickers with prices: {n_tickers}/{len(assets)}")
        if missing:
            print("WARNING missing price tickers:", missing)
        min_d, max_d = conn.execute("SELECT MIN(date), MAX(date) FROM prices").fetchone()
        print("price date range:", min_d, "to", max_d)

        # tbill
        n_tbill = conn.execute("SELECT COUNT(*) FROM tbill_rates").fetchone()[0]
        assert n_tbill > 0, "tbill_rates table is empty"
        row = conn.execute("SELECT date, yield_pct, daily_rf FROM tbill_rates ORDER BY date DESC LIMIT 1").fetchone()
        expected = (1 + row["yield_pct"] / 100.0) ** (1.0 / 252.0) - 1.0
        assert abs(row["daily_rf"] - expected) < 1e-12, "daily_rf formula mismatch"
        print(f"tbill rows: {n_tbill} | latest {row['date']} yield={row['yield_pct']} daily_rf={row['daily_rf']:.8f}")

        # corporate actions
        n_div = conn.execute("SELECT COUNT(*) FROM corporate_actions WHERE action_type='dividend'").fetchone()[0]
        n_split = conn.execute("SELECT COUNT(*) FROM corporate_actions WHERE action_type='split'").fetchone()[0]
        print(f"corporate actions: dividends={n_div}, splits={n_split}")

        assert not missing, f"Missing price data for active assets: {missing}"
        print("ALL STEP 3 DATA TESTS PASSED")
    finally:
        conn.close()


if __name__ == "__main__":
    run()
