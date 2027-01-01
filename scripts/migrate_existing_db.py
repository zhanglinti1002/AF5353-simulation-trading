"""Non-destructive migration for an existing simulation database.

- adds new tables/columns (position_lots, portfolio_daily_class, app_settings,
  asset_cache, report_files; class/group, asset metadata, trade friction/log columns)
- refreshes asset master data from data/assets.csv
- upserts accounts from data/accounts.csv (keeps existing password hashes and cash;
  new accounts get the default password hash)

Usage:
    python scripts/migrate_existing_db.py
"""

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import pandas as pd

import config
import db
import init_db


def migrate(local=False):
    conn = db.get_connection(config.DB_PATH if local else None)
    try:
        db.create_schema(conn)
        n_assets = db.sync_assets_from_csv(conn)
        print(f"Assets synced: {n_assets}")

        accounts = pd.read_csv(config.ACCOUNTS_CSV)
        added = updated = 0
        for _, r in accounts.iterrows():
            aid = str(r["account_id"]).strip()
            def val(col):
                v = r.get(col)
                return None if (v is None or (isinstance(v, float) and pd.isna(v))) else v
            existing = db.get_account(conn, aid)
            if existing:
                conn.execute(
                    """UPDATE accounts SET display_name=?, email=?, role=?, account_type=?,
                       can_trade=?, benchmark_ticker=?, strategy_type=?, strategy_description=?,
                       active=?, class_id=?, group_id=?, initial_cash=?
                       WHERE account_id=?""",
                    (val("display_name"), val("email"), val("role"), val("account_type"),
                     int(r.get("can_trade", 1)), val("benchmark_ticker"), val("strategy_type"),
                     val("strategy_description"), int(r.get("active", 1)),
                     val("class_id"), val("group_id"),
                     float(r.get("initial_cash", config.INITIAL_CASH)), aid))
                updated += 1
            else:
                init_cash = float(r.get("initial_cash", config.INITIAL_CASH))
                conn.execute(
                    """INSERT INTO accounts
                       (account_id, display_name, email, password_hash, role, account_type,
                        initial_cash, cash, can_trade, benchmark_ticker, strategy_type,
                        strategy_description, active, class_id, group_id)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (aid, r["display_name"], val("email"), init_db.hash_password(config.DEFAULT_PASSWORD),
                     r["role"], r["account_type"], init_cash, init_cash,
                     int(r.get("can_trade", 1)), val("benchmark_ticker"),
                     val("strategy_type"), val("strategy_description"),
                     int(r.get("active", 1)), val("class_id"), val("group_id")))
                added += 1
        conn.commit()
        print(f"Accounts upserted: added={added}, updated={updated}")
        print("Migration complete.")
    finally:
        conn.close()


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--local", action="store_true", help="explicitly use the local SQLite file data/simulation.db")
    args = ap.parse_args()
    migrate(local=args.local)
