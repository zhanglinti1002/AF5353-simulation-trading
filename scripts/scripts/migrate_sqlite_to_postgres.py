"""Migrate local SQLite simulation.db to the Neon/PostgreSQL database.

Usage:
    python scripts/migrate_sqlite_to_postgres.py [--no-reset]

Reads DATABASE_URL from environment / .env.local.
Uses psycopg2 execute_values for fast bulk inserts.
"""

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import config
import db

TABLE_ORDER = [
    "accounts", "assets", "prices", "corporate_actions", "tbill_rates",
    "trades", "positions_long", "positions_short", "margin_events",
    "portfolio_daily", "portfolio_daily_holdings", "order_log",
]


def migrate(reset=True):
    src_path = config.DB_PATH
    src = db.get_connection(src_path)  # explicit path -> SQLite
    url = db._get_database_url()
    if not url:
        raise SystemExit("DATABASE_URL not found (check .env.local / environment).")
    dst = db.PostgresConnection(url)

    try:
        db.create_schema(dst, drop=reset)
        print("Postgres schema ready" + (" (reset)" if reset else ""), flush=True)

        from psycopg2.extras import execute_values
        cur = dst._conn.cursor()

        for table in TABLE_ORDER:
            cols = [r[1] for r in src.execute(f"PRAGMA table_info({table})").fetchall()]
            if not cols:
                continue
            rows = src.execute(f"SELECT * FROM {table}").fetchall()
            if rows:
                sql = f"INSERT INTO {table} ({','.join(cols)}) VALUES %s"
                execute_values(cur, sql, [tuple(r) for r in rows], page_size=2000)
                dst._conn.commit()
            for idcol in ("id", "trade_id", "event_id"):
                if idcol in cols:
                    try:
                        cur.execute(
                            f"SELECT setval(pg_get_serial_sequence('{table}','{idcol}'), "
                            f"COALESCE(MAX({idcol}),0)+1, false) FROM {table}"
                        )
                        dst._conn.commit()
                    except Exception:
                        dst._conn.rollback()
            print(f"  {table:26s}: {len(rows):>7,} rows copied", flush=True)
        print("Migration complete.", flush=True)
    finally:
        src.close()
        dst.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--no-reset", action="store_true", help="do not drop existing Postgres tables")
    args = parser.parse_args()
    migrate(reset=not args.no_reset)
