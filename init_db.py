"""Initialise the AF5353 Simulation Trading SQLite database.

Usage:
    python init_db.py            # create DB (fails if exists)
    python init_db.py --reset    # delete existing DB and recreate
"""

import argparse
import hashlib
import os
import secrets
import sqlite3
from pathlib import Path

import pandas as pd

import config
import db


def hash_password(password: str) -> str:
    salt = secrets.token_hex(16)
    iterations = 100_000
    h = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), iterations)
    return f"pbkdf2_sha256${iterations}${salt}${h.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, iters, salt, digest = stored.split("$")
        if algo != "pbkdf2_sha256":
            return False
        h = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), int(iters))
        return h.hex() == digest
    except Exception:
        return False


def init_database(reset: bool = False):
    db_path = Path(config.DB_PATH)
    if db_path.exists():
        if reset:
            db_path.unlink()
            print(f"Removed existing database: {db_path}")
        else:
            raise SystemExit(f"Database already exists: {db_path}. Use --reset to recreate.")

    conn = db.get_connection(db_path)
    try:
        db.create_schema(conn)

        # ---- import assets ----
        assets = pd.read_csv(config.ASSETS_CSV)
        for _, r in assets.iterrows():
            conn.execute(
                """INSERT INTO assets
                   (ticker, name, asset_type, category, country_or_sector,
                    allow_long, allow_short, active)
                   VALUES (?,?,?,?,?,?,?,1)""",
                (str(r["ticker"]).strip(), r["name"], r["asset_type"],
                 r.get("category"), r.get("country_or_sector"),
                 int(r.get("allow_long", 1)), int(r.get("allow_short", 0)))
            )

        # ---- import accounts ----
        accounts = pd.read_csv(config.ACCOUNTS_CSV)
        for _, r in accounts.iterrows():
            initial_cash = float(r.get("initial_cash", config.INITIAL_CASH))
            conn.execute(
                """INSERT INTO accounts
                   (account_id, display_name, email, password_hash, role, account_type,
                    initial_cash, cash, can_trade, benchmark_ticker, strategy_type,
                    strategy_description, active)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (str(r["account_id"]).strip(), r["display_name"], r.get("email"),
                 hash_password(config.DEFAULT_PASSWORD), r["role"], r["account_type"],
                 initial_cash, initial_cash, int(r.get("can_trade", 1)),
                 r.get("benchmark_ticker") if pd.notna(r.get("benchmark_ticker")) else None,
                 r.get("strategy_type"),
                 r.get("strategy_description") if pd.notna(r.get("strategy_description")) else None,
                 int(r.get("active", 1)))
            )

        conn.commit()
    finally:
        conn.close()

    print(f"Database created: {db_path}")


def print_summary():
    conn = db.get_connection()
    try:
        tables = db.list_tables(conn)
        n_acc = conn.execute("SELECT COUNT(*) FROM accounts").fetchone()[0]
        n_assets = conn.execute("SELECT COUNT(*) FROM assets").fetchone()[0]
        n_short = conn.execute("SELECT COUNT(*) FROM assets WHERE allow_short = 1").fetchone()[0]
        n_long = conn.execute("SELECT COUNT(*) FROM assets WHERE allow_long = 1").fetchone()[0]
        roles = conn.execute(
            "SELECT role, COUNT(*) AS n FROM accounts GROUP BY role ORDER BY role"
        ).fetchall()
        print("\nTables:", ", ".join(tables))
        print(f"Accounts: {n_acc} | Assets: {n_assets} (long={n_long}, shortable={n_short})")
        print("Accounts by role:")
        for r in roles:
            print(f"  {r['role']}: {r['n']}")
        print("\nAccounts summary:")
        for row in conn.execute(
            "SELECT account_id, display_name, role, account_type, cash, can_trade FROM accounts ORDER BY account_id"
        ).fetchall():
            print(f"  {row['account_id']:6s} | {row['display_name']:<32s} | {row['role']:<14s} | cash={row['cash']:,.0f} | can_trade={row['can_trade']}")
        print(f"\nDefault password for all seeded accounts: {config.DEFAULT_PASSWORD}")
    finally:
        conn.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--reset", action="store_true", help="delete existing database and recreate")
    args = parser.parse_args()
    init_database(reset=args.reset)
    print_summary()
