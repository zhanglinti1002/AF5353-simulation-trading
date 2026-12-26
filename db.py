"""SQLite/PostgreSQL database helpers and schema for AF5353 Simulation Trading.

- Local/testing: SQLite file `data/simulation.db`
- Cloud (Streamlit Cloud + Neon): set DATABASE_URL (from .env.local locally or
  Streamlit Cloud Secrets). A small sqlite-compatible wrapper translates the
  existing `?` placeholders and `INSERT OR REPLACE` statements for PostgreSQL.
"""

import os
import re
import sqlite3
from pathlib import Path

import config

SCHEMA_SQL = """
CREATE TABLE accounts (
    account_id          TEXT PRIMARY KEY,
    display_name        TEXT NOT NULL,
    email               TEXT UNIQUE,
    password_hash       TEXT,
    role                TEXT NOT NULL,
    account_type        TEXT NOT NULL,
    initial_cash        REAL NOT NULL,
    cash                REAL NOT NULL,
    can_trade           INTEGER NOT NULL DEFAULT 1,
    benchmark_ticker    TEXT,
    strategy_type       TEXT,
    strategy_description TEXT,
    active              INTEGER NOT NULL DEFAULT 1,
    created_at          TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE assets (
    ticker           TEXT PRIMARY KEY,
    name             TEXT NOT NULL,
    asset_type       TEXT NOT NULL,
    category         TEXT,
    country_or_sector TEXT,
    allow_long       INTEGER NOT NULL DEFAULT 1,
    allow_short      INTEGER NOT NULL DEFAULT 0,
    active           INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE prices (
    ticker      TEXT NOT NULL,
    date        TEXT NOT NULL,
    close       REAL,
    adj_close   REAL,
    PRIMARY KEY (ticker, date)
);

CREATE TABLE corporate_actions (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    ticker       TEXT NOT NULL,
    date         TEXT NOT NULL,
    action_type  TEXT NOT NULL,
    value        REAL NOT NULL,
    note         TEXT,
    processed    INTEGER NOT NULL DEFAULT 0,
    UNIQUE (ticker, date, action_type)
);

CREATE TABLE tbill_rates (
    date       TEXT PRIMARY KEY,
    yield_pct  REAL NOT NULL,
    daily_rf   REAL NOT NULL
);

CREATE TABLE trades (
    trade_id    INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id  TEXT NOT NULL,
    date        TEXT NOT NULL,
    ticker      TEXT NOT NULL,
    side        TEXT NOT NULL CHECK (side IN ('BUY','SELL','SHORT','COVER')),
    quantity    INTEGER NOT NULL,
    price       REAL NOT NULL,
    amount      REAL NOT NULL,
    fee         REAL NOT NULL DEFAULT 0,
    realized_pnl REAL,
    forced      INTEGER NOT NULL DEFAULT 0,
    note        TEXT,
    created_at  TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE positions_long (
    account_id  TEXT NOT NULL,
    ticker      TEXT NOT NULL,
    quantity    INTEGER NOT NULL,
    avg_cost    REAL NOT NULL,
    PRIMARY KEY (account_id, ticker)
);

CREATE TABLE positions_short (
    account_id  TEXT NOT NULL,
    ticker      TEXT NOT NULL,
    quantity    INTEGER NOT NULL,
    entry_price REAL NOT NULL,
    collateral  REAL NOT NULL DEFAULT 0,
    PRIMARY KEY (account_id, ticker)
);

CREATE TABLE margin_events (
    event_id       INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id     TEXT NOT NULL,
    date           TEXT NOT NULL,
    short_mv       REAL NOT NULL,
    cash_available REAL NOT NULL,
    required_margin REAL NOT NULL,
    deficit        REAL,
    action         TEXT NOT NULL,
    note           TEXT,
    created_at     TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE portfolio_daily (
    account_id          TEXT NOT NULL,
    date                TEXT NOT NULL,
    cash                REAL NOT NULL,
    risk_free_balance   REAL NOT NULL,
    long_mv             REAL NOT NULL,
    short_mv            REAL NOT NULL,
    short_collateral    REAL NOT NULL,
    equity              REAL NOT NULL,
    daily_pnl           REAL,
    total_return        REAL,
    num_assets          INTEGER NOT NULL DEFAULT 0,
    num_long_positions  INTEGER NOT NULL DEFAULT 0,
    num_short_positions INTEGER NOT NULL DEFAULT 0,
    margin_call         INTEGER NOT NULL DEFAULT 0,
    forced_cover        INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (account_id, date)
);

CREATE TABLE portfolio_daily_holdings (
    account_id          TEXT NOT NULL,
    date                TEXT NOT NULL,
    ticker              TEXT NOT NULL,
    side                TEXT NOT NULL CHECK (side IN ('LONG','SHORT')),
    quantity            REAL NOT NULL,
    close_price         REAL NOT NULL,
    market_value        REAL NOT NULL,
    weight              REAL,
    avg_cost            REAL,
    unrealized_pnl      REAL,
    unrealized_pnl_pct  REAL,
    daily_pnl           REAL,
    PRIMARY KEY (account_id, date, ticker, side)
);

CREATE TABLE order_log (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id    TEXT NOT NULL,
    date          TEXT NOT NULL,
    ticker        TEXT,
    side          TEXT,
    quantity      REAL,
    status        TEXT NOT NULL,
    reject_reason TEXT,
    created_at    TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
"""

SCHEMA_SQL_POSTGRES = re.sub(
    r"INTEGER\s+PRIMARY KEY\s+AUTOINCREMENT", "SERIAL PRIMARY KEY", SCHEMA_SQL
)

# primary keys for tables that may be written with INSERT OR REPLACE
PG_PK_MAP = {
    "prices": ["ticker", "date"],
    "tbill_rates": ["date"],
    "corporate_actions": ["ticker", "date", "action_type"],
    "portfolio_daily": ["account_id", "date"],
    "portfolio_daily_holdings": ["account_id", "date", "ticker", "side"],
    "positions_long": ["account_id", "ticker"],
    "positions_short": ["account_id", "ticker"],
    "accounts": ["account_id"],
    "assets": ["ticker"],
}


def _get_database_url():
    url = os.environ.get("DATABASE_URL")
    if url:
        return url
    try:
        import streamlit as st
        return st.secrets.get("DATABASE_URL")
    except Exception:
        return None


class _PgCursorWrapper:
    """DBAPI cursor wrapper translating `?` placeholders for pandas."""

    def __init__(self, conn):
        self._conn = conn
        self._cur = conn._conn.cursor()

    def execute(self, sql, params=None):
        self._cur.execute(self._conn._translate(sql), params)
        return self

    def executemany(self, sql, seq_of_params):
        self._cur.executemany(self._conn._translate(sql), seq_of_params)
        return self

    def fetchone(self):
        return self._cur.fetchone()

    def fetchall(self):
        return self._cur.fetchall()

    def fetchmany(self, size=None):
        return self._cur.fetchmany(size) if size is not None else self._cur.fetchmany()

    def __iter__(self):
        return iter(self._cur)

    def close(self):
        return self._cur.close()

    def __getattr__(self, name):
        return getattr(self._cur, name)


class PostgresConnection:
    """Thin sqlite3-like wrapper around psycopg2 for our SQL statements."""

    dialect = "postgres"

    def __init__(self, url):
        import psycopg2
        import psycopg2.extras
        self._psycopg2 = psycopg2
        self._conn = psycopg2.connect(url, cursor_factory=psycopg2.extras.DictCursor)

    # ----- SQL translation -----
    def _translate(self, sql):
        s = str(sql)
        # INSERT OR IGNORE -> ON CONFLICT DO NOTHING
        if re.search(r"INSERT\s+OR\s+IGNORE\s+INTO", s, flags=re.I):
            s = re.sub(r"INSERT\s+OR\s+IGNORE\s+INTO", "INSERT INTO", s, flags=re.I)
            s = s.rstrip().rstrip(";") + " ON CONFLICT DO NOTHING"
        # INSERT OR REPLACE -> INSERT ... ON CONFLICT (pk) DO UPDATE
        m = re.search(r"INSERT\s+OR\s+REPLACE\s+INTO\s+(\w+)\s*\(([^)]*)\)", s, flags=re.I | re.S)
        if m:
            table = m.group(1).lower()
            cols = [c.strip() for c in m.group(2).split(",")]
            pk = PG_PK_MAP.get(table)
            s = re.sub(r"INSERT\s+OR\s+REPLACE\s+INTO", "INSERT INTO", s, flags=re.I)
            if pk:
                upd_cols = [c for c in cols if c not in pk]
                s = s.rstrip().rstrip(";")
                if upd_cols:
                    sets = ", ".join(f"{c} = EXCLUDED.{c}" for c in upd_cols)
                    s += f" ON CONFLICT ({', '.join(pk)}) DO UPDATE SET {sets}"
                else:
                    s += f" ON CONFLICT ({', '.join(pk)}) DO NOTHING"
        # placeholders
        s = s.replace("?", "%s")
        return s

    def execute(self, sql, params=None):
        cur = self._conn.cursor()
        cur.execute(self._translate(sql), params)
        return cur

    def executemany(self, sql, seq_of_params):
        cur = self._conn.cursor()
        cur.executemany(self._translate(sql), seq_of_params)
        return cur

    def cursor(self):
        return _PgCursorWrapper(self)

    def commit(self):
        self._conn.commit()

    def rollback(self):
        self._conn.rollback()

    def close(self):
        self._conn.close()


def get_connection(db_path=None):
    """Return a SQLite connection if db_path is given / no DATABASE_URL,
    otherwise a PostgreSQL (Neon) wrapper."""
    if db_path is None:
        url = _get_database_url()
        if url:
            return PostgresConnection(url)
        path = config.DB_PATH
    else:
        path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    return conn


def create_schema(conn, drop=False):
    if getattr(conn, "dialect", "sqlite") == "postgres":
        tables = list_tables(conn) if not drop else []
        if drop:
            for t in ["portfolio_daily_holdings", "portfolio_daily", "margin_events",
                      "positions_long", "positions_short", "trades", "order_log",
                      "corporate_actions", "tbill_rates", "prices", "assets", "accounts"]:
                try:
                    conn.execute(f"DROP TABLE IF EXISTS {t} CASCADE")
                except Exception:
                    pass
            conn.commit()
        existing = set(list_tables(conn))
        for stmt in SCHEMA_SQL_POSTGRES.split(";"):
            stmt = stmt.strip()
            if not stmt:
                continue
            m = re.search(r"CREATE TABLE\s+(\w+)", stmt, flags=re.I)
            if m and m.group(1).lower() in existing and not drop:
                continue
            conn.execute(stmt)
        conn.commit()
    else:
        conn.executescript(SCHEMA_SQL)
        conn.commit()


def get_account(conn, account_id):
    row = conn.execute("SELECT * FROM accounts WHERE account_id = ?", (account_id,)).fetchone()
    return dict(row) if row else None


def get_asset(conn, ticker):
    row = conn.execute("SELECT * FROM assets WHERE ticker = ?", (ticker,)).fetchone()
    return dict(row) if row else None


def list_tables(conn):
    if getattr(conn, "dialect", "sqlite") == "postgres":
        rows = conn.execute(
            "SELECT table_name FROM information_schema.tables WHERE table_schema='public' ORDER BY table_name"
        ).fetchall()
        return [r[0] for r in rows]
    rows = conn.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name").fetchall()
    return [r["name"] for r in rows]
