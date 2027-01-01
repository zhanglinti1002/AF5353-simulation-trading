"""Simple validation tests for the AF5353 Simulation Trading database (Step 2)."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import config
import db
import init_db

REQUIRED_TABLES = {
    "accounts", "assets", "prices", "corporate_actions", "tbill_rates", "trades",
    "positions_long", "positions_short", "margin_events", "portfolio_daily",
    "portfolio_daily_holdings", "order_log", "position_lots",
    "portfolio_daily_class", "app_settings", "asset_cache", "report_files",
    "daily_costs", "student_requests", "request_messages", "audit_log",
}


def run():
    assert Path(config.DB_PATH).exists(), "simulation.db does not exist; run init_db.py first"
    conn = db.get_connection(config.DB_PATH)  # explicit path -> local SQLite
    try:
        tables = set(db.list_tables(conn))
        missing = REQUIRED_TABLES - tables
        assert not missing, f"Missing tables: {missing}"

        n_acc = conn.execute("SELECT COUNT(*) FROM accounts").fetchone()[0]
        assert n_acc == 16, f"Expected 16 accounts, got {n_acc}"

        rows = conn.execute("SELECT account_id, role, initial_cash, cash FROM accounts").fetchall()
        for r in rows:
            assert abs(r["initial_cash"] - 100000.0) < 1e-6, f"{r['account_id']} initial_cash != 100000"

        expected_roles = {
            "T001": "admin", "TA001": "benchmark", "TA002": "benchmark",
            "EXP001": "virtual_expert", "EXP002": "virtual_expert",
            "AI001": "virtual_ai", "S001": "student", "TEST001": "test_student",
            "EXP_FACTOR": "virtual_expert", "EXP_STYLE": "virtual_expert",
            "EXP_ML": "virtual_expert", "EXP_MACRO": "virtual_expert",
            "EXP_EVENT": "virtual_expert", "EXP_TS": "virtual_expert",
            "TA101": "ta", "TA102": "ta",
        }
        for acc, role in expected_roles.items():
            r = conn.execute("SELECT role FROM accounts WHERE account_id=?", (acc,)).fetchone()
            assert r is not None and r["role"] == role, f"{acc} role mismatch"

        n_assets = conn.execute("SELECT COUNT(*) FROM assets").fetchone()[0]
        assert n_assets == 102, f"Expected 102 assets, got {n_assets}"
        n_short = conn.execute("SELECT COUNT(*) FROM assets WHERE allow_short=1").fetchone()[0]
        assert n_short == 89, f"Expected 89 shortable assets, got {n_short}"
        n_stock = conn.execute("SELECT COUNT(*) FROM assets WHERE asset_type='stock'").fetchone()[0]
        assert n_stock == 4, f"Expected 4 individual stocks, got {n_stock}"

        # password hash / verification
        h = conn.execute("SELECT password_hash FROM accounts WHERE account_id='S001'").fetchone()[0]
        assert init_db.verify_password(config.DEFAULT_PASSWORD, h), "password hash check failed"

        # portfolio_daily_holdings fields requirement
        cols = {r["name"] for r in conn.execute("PRAGMA table_info(portfolio_daily_holdings)").fetchall()}
        for c in ["account_id", "date", "ticker", "side", "quantity", "close_price",
                  "market_value", "weight", "avg_cost", "unrealized_pnl",
                  "unrealized_pnl_pct", "daily_pnl"]:
            assert c in cols, f"portfolio_daily_holdings missing {c}"

        print("ALL STEP 2 DB TESTS PASSED")
        print(f"Tables ({len(tables)}): {sorted(tables)}")
        print(f"Accounts: {n_acc} | Assets: {n_assets} | shortable: {n_short} | stocks: {n_stock}")
    finally:
        conn.close()


if __name__ == "__main__":
    run()
