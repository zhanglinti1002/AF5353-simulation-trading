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
CREATE TABLE IF NOT EXISTS accounts (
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
    class_id            TEXT,
    group_id            TEXT,
    created_at          TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS assets (
    ticker           TEXT PRIMARY KEY,
    name             TEXT NOT NULL,
    asset_type       TEXT NOT NULL,
    category         TEXT,
    country_or_sector TEXT,
    allow_long       INTEGER NOT NULL DEFAULT 1,
    allow_short      INTEGER NOT NULL DEFAULT 0,
    active           INTEGER NOT NULL DEFAULT 1,
    asset_class      TEXT,
    sector           TEXT,
    style            TEXT,
    spread_bps       REAL,
    liquidity_tier   TEXT,
    adv_usd          REAL,
    benchmark_included INTEGER NOT NULL DEFAULT 1,
    benchmark_class  TEXT,
    benchmark_index  TEXT,
    market_focus     TEXT
);

CREATE TABLE IF NOT EXISTS prices (
    ticker      TEXT NOT NULL,
    date        TEXT NOT NULL,
    open        REAL,
    high        REAL,
    low         REAL,
    close       REAL,
    adj_close   REAL,
    volume      REAL,
    PRIMARY KEY (ticker, date)
);

CREATE TABLE IF NOT EXISTS corporate_actions (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    ticker       TEXT NOT NULL,
    date         TEXT NOT NULL,
    action_type  TEXT NOT NULL,
    value        REAL NOT NULL,
    note         TEXT,
    processed    INTEGER NOT NULL DEFAULT 0,
    UNIQUE (ticker, date, action_type)
);

CREATE TABLE IF NOT EXISTS tbill_rates (
    date       TEXT PRIMARY KEY,
    yield_pct  REAL NOT NULL,
    daily_rf   REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS trades (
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
    reference_price REAL,
    spread_cost REAL,
    impact_cost REAL,
    slippage_bps REAL,
    trading_log TEXT,
    trade_pnl   REAL,
    realized_attributed REAL,
    voided      INTEGER NOT NULL DEFAULT 0,
    voided_at   TEXT,
    voided_by   TEXT,
    void_note   TEXT,
    created_at  TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS positions_long (
    account_id  TEXT NOT NULL,
    ticker      TEXT NOT NULL,
    quantity    INTEGER NOT NULL,
    avg_cost    REAL NOT NULL,
    PRIMARY KEY (account_id, ticker)
);

CREATE TABLE IF NOT EXISTS positions_short (
    account_id  TEXT NOT NULL,
    ticker      TEXT NOT NULL,
    quantity    INTEGER NOT NULL,
    entry_price REAL NOT NULL,
    collateral  REAL NOT NULL DEFAULT 0,
    PRIMARY KEY (account_id, ticker)
);

CREATE TABLE IF NOT EXISTS margin_events (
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

CREATE TABLE IF NOT EXISTS portfolio_daily (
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
    borrow_cost         REAL DEFAULT 0,
    margin_interest     REAL DEFAULT 0,
    financing_cost      REAL DEFAULT 0,
    PRIMARY KEY (account_id, date)
);

CREATE TABLE IF NOT EXISTS portfolio_daily_holdings (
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

CREATE TABLE IF NOT EXISTS order_log (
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

CREATE TABLE IF NOT EXISTS position_lots (
    lot_id      INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id  TEXT NOT NULL,
    ticker      TEXT NOT NULL,
    side        TEXT NOT NULL CHECK (side IN ('LONG','SHORT')),
    open_date   TEXT NOT NULL,
    quantity    REAL NOT NULL,
    remaining   REAL NOT NULL,
    cost_price  REAL NOT NULL,
    trade_id    INTEGER
);

CREATE TABLE IF NOT EXISTS portfolio_daily_class (
    account_id   TEXT NOT NULL,
    date         TEXT NOT NULL,
    asset_class  TEXT NOT NULL,
    signed_value REAL,
    weight       REAL,
    long_mv      REAL,
    short_mv     REAL,
    daily_pnl    REAL,
    daily_return REAL,
    PRIMARY KEY (account_id, date, asset_class)
);

CREATE TABLE IF NOT EXISTS daily_costs (
    account_id   TEXT NOT NULL,
    date         TEXT NOT NULL,
    short_mv     REAL,
    borrow_cost  REAL,
    margin_used  REAL,
    margin_interest REAL,
    financing_cost REAL,
    PRIMARY KEY (account_id, date)
);

CREATE TABLE IF NOT EXISTS student_requests (
    request_id    INTEGER PRIMARY KEY AUTOINCREMENT,
    student_id    TEXT NOT NULL,
    request_type  TEXT NOT NULL DEFAULT 'message',
    trade_id      INTEGER,
    subject       TEXT,
    student_note  TEXT,
    status        TEXT NOT NULL DEFAULT 'sent_to_ta',
    ta_id         TEXT,
    ta_note       TEXT,
    teacher_id    TEXT,
    teacher_note  TEXT,
    ta_action_note TEXT,
    created_at    TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at    TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS request_messages (
    msg_id       INTEGER PRIMARY KEY AUTOINCREMENT,
    request_id   INTEGER NOT NULL,
    sender_id    TEXT,
    sender_role  TEXT,
    note         TEXT,
    created_at   TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS audit_log (
    audit_id     INTEGER PRIMARY KEY AUTOINCREMENT,
    actor_id     TEXT,
    actor_role   TEXT,
    action       TEXT,
    target_id    TEXT,
    details      TEXT,
    note         TEXT,
    created_at   TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS pending_orders (
    pending_order_id   INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id         TEXT NOT NULL,
    group_id           TEXT,
    order_date         TEXT NOT NULL,
    ticker             TEXT NOT NULL,
    side               TEXT NOT NULL,
    quantity           INTEGER NOT NULL,
    price              REAL NOT NULL,
    reference_price    REAL,
    spread_cost        REAL,
    impact_cost        REAL,
    slippage_bps       REAL,
    fee                REAL NOT NULL DEFAULT 0,
    trading_log        TEXT,
    note               TEXT,
    status             TEXT NOT NULL DEFAULT 'pending',
    eligible_voters    INTEGER NOT NULL DEFAULT 0,
    required_approvals INTEGER NOT NULL DEFAULT 1,
    approvals_count    INTEGER NOT NULL DEFAULT 0,
    rejections_count   INTEGER NOT NULL DEFAULT 0,
    exec_trade_id      INTEGER,
    exec_date          TEXT,
    failure_reason     TEXT,
    cancelled_by       TEXT,
    cancel_reason      TEXT,
    created_at         TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at         TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS pending_order_votes (
    order_vote_id    INTEGER PRIMARY KEY AUTOINCREMENT,
    pending_order_id INTEGER NOT NULL,
    voter_id         TEXT NOT NULL,
    group_id         TEXT,
    vote             TEXT NOT NULL CHECK (vote IN ('approve','reject')),
    note             TEXT,
    voted_at         TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (pending_order_id, voter_id)
);

CREATE TABLE IF NOT EXISTS login_sessions (
    session_id       INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id       TEXT NOT NULL,
    login_at         TEXT NOT NULL,
    last_seen_at     TEXT NOT NULL,
    logout_at        TEXT,
    duration_seconds REAL NOT NULL DEFAULT 0,
    user_agent       TEXT
);

CREATE TABLE IF NOT EXISTS teacher_suggestions (
    suggestion_id    INTEGER PRIMARY KEY AUTOINCREMENT,
    suggestion_date  TEXT NOT NULL,
    account_id       TEXT NOT NULL DEFAULT 'T001',
    status           TEXT NOT NULL DEFAULT 'pending',
    model            TEXT,
    market_summary   TEXT,
    sentiment_summary TEXT,
    rationale        TEXT,
    risks            TEXT,
    items_json       TEXT,
    news_json        TEXT,
    exec_summary_json TEXT,
    created_at       TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    reviewed_at      TEXT,
    reviewed_by      TEXT,
    review_note      TEXT
);

CREATE TABLE IF NOT EXISTS app_settings (
    key   TEXT PRIMARY KEY,
    value TEXT
);

CREATE TABLE IF NOT EXISTS asset_cache (
    cache_key   TEXT PRIMARY KEY,
    payload_json TEXT,
    updated_at  TEXT
);

CREATE TABLE IF NOT EXISTS report_files (
    report_id    INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id   TEXT,
    report_type  TEXT,
    generated_at TEXT,
    file_id      TEXT,
    file_url     TEXT,
    note         TEXT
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
    "portfolio_daily_class": ["account_id", "date", "asset_class"],
    "app_settings": ["key"],
    "asset_cache": ["cache_key"],
    "report_files": ["report_id"],
    "daily_costs": ["account_id", "date"],
    "student_requests": ["request_id"],
    "audit_log": ["audit_id"],
    "pending_orders": ["pending_order_id"],
    "pending_order_votes": ["order_vote_id"],
    "login_sessions": ["session_id"],
    "teacher_suggestions": ["suggestion_id"],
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


MIGRATION_COLUMNS = {
    "accounts": [("class_id", "TEXT"), ("group_id", "TEXT")],
    "assets": [("asset_class", "TEXT"), ("sector", "TEXT"), ("style", "TEXT"),
               ("spread_bps", "REAL"), ("liquidity_tier", "TEXT"), ("adv_usd", "REAL"),
               ("benchmark_included", "INTEGER NOT NULL DEFAULT 1"),
               ("benchmark_class", "TEXT"),
               ("benchmark_index", "TEXT"), ("market_focus", "TEXT")],
    "trades": [("reference_price", "REAL"), ("spread_cost", "REAL"),
               ("impact_cost", "REAL"), ("slippage_bps", "REAL"),
               ("trading_log", "TEXT"), ("trade_pnl", "REAL"),
               ("realized_attributed", "REAL"),
               ("voided", "INTEGER NOT NULL DEFAULT 0"), ("voided_at", "TEXT"),
               ("voided_by", "TEXT"), ("void_note", "TEXT")],
    "prices": [("open", "REAL"), ("high", "REAL"), ("low", "REAL"), ("volume", "REAL")],
    "position_lots": [("trade_id", "INTEGER")],
    "portfolio_daily": [("borrow_cost", "REAL DEFAULT 0"),
                        ("margin_interest", "REAL DEFAULT 0"),
                        ("financing_cost", "REAL DEFAULT 0")],
    "portfolio_daily_class": [("daily_return", "REAL")],
}


def _table_columns(conn, table):
    if getattr(conn, "dialect", "sqlite") == "postgres":
        rows = conn.execute(
            "SELECT column_name FROM information_schema.columns WHERE table_name = ?",
            (table,)).fetchall()
        return {r[0] for r in rows}
    rows = conn.execute(f"PRAGMA table_info({table})").fetchall()
    return {r[1] for r in rows}


def _ensure_columns(conn):
    is_pg = getattr(conn, "dialect", "sqlite") == "postgres"
    for table, cols in MIGRATION_COLUMNS.items():
        try:
            existing = _table_columns(conn, table)
        except Exception:
            existing = set()
        if not existing:
            continue
        for col, defn in cols:
            if col not in existing:
                if is_pg:
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS {col} {defn}")
                else:
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {defn}")
    conn.commit()


def create_schema(conn, drop=False):
    if getattr(conn, "dialect", "sqlite") == "postgres":
        tables = list_tables(conn) if not drop else []
        if drop:
            for t in ["teacher_suggestions", "login_sessions", "pending_order_votes", "pending_orders",
                      "audit_log", "request_messages",
                      "student_requests", "daily_costs",
                      "report_files", "asset_cache", "app_settings", "position_lots",
                      "portfolio_daily_class", "portfolio_daily_holdings", "portfolio_daily",
                      "margin_events", "positions_long", "positions_short", "trades",
                      "order_log", "corporate_actions", "tbill_rates", "prices",
                      "assets", "accounts"]:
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
    _ensure_columns(conn)


def get_setting(conn, key, default=None):
    try:
        row = conn.execute("SELECT value FROM app_settings WHERE key=?", (str(key),)).fetchone()
        return row["value"] if row is not None else default
    except Exception:
        return default


def set_setting(conn, key, value):
    conn.execute("INSERT OR REPLACE INTO app_settings (key, value) VALUES (?, ?)",
                 (str(key), None if value is None else str(value)))
    conn.commit()
    return True


def sync_assets_from_csv(conn, csv_path=None):
    """Upsert/refresh asset master table from assets.csv (new columns included)."""
    import pandas as pd
    path = Path(csv_path or config.ASSETS_CSV)
    df = pd.read_csv(path)
    n = 0
    for _, r in df.iterrows():
        def _val(col, default=None):
            if col not in r or pd.isna(r[col]):
                return default
            return r[col]
        ticker = str(r["ticker"]).strip().upper()
        conn.execute(
            """INSERT OR REPLACE INTO assets
               (ticker, name, asset_type, category, country_or_sector, allow_long, allow_short,
                active, asset_class, sector, style, spread_bps, liquidity_tier, adv_usd,
                benchmark_included, benchmark_class, benchmark_index, market_focus)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (ticker, r.get("name", ticker), r.get("asset_type", "ETF"),
             _val("category", ""), _val("country_or_sector", ""),
             int(_val("allow_long", 1)), int(_val("allow_short", 0)), 1,
             _val("asset_class"), _val("sector"), _val("style"),
             _val("spread_bps"), _val("liquidity_tier"), _val("adv_usd"),
             int(_val("benchmark_included", 1)), _val("benchmark_class"),
             _val("benchmark_index"), _val("market_focus")))
        n += 1
    conn.commit()
    return n


def _rowdict(row):
    """Convert a sqlite3.Row / psycopg2 DictRow / mapping to a plain dict."""
    if row is None:
        return None
    if isinstance(row, dict):
        return row
    try:
        return dict(row)
    except Exception:
        keys = row.keys()
        return {k: row[k] for k in keys}


def bulk_upsert_prices(conn, rows, chunk_size=500):
    """Fast bulk upsert of price rows [(ticker, date, open, high, low, close, adj_close, volume), ...].

    Also accepts legacy 4-tuples (ticker, date, close, adj_close).
    SQLite uses executemany; PostgreSQL uses execute_values (single multi-row INSERT
    per chunk) because psycopg2 executemany does one round-trip per row and is very
    slow over remote Neon connections.
    """
    if not rows:
        return 0
    norm = []
    for r in rows:
        if len(r) == 4:
            t, d, c, a = r
            norm.append((t, d, None, None, None, c, a, None))
        else:
            norm.append(tuple(r[:8]))
    if getattr(conn, "dialect", "sqlite") == "postgres":
        from psycopg2.extras import execute_values
        cur = conn._conn.cursor()
        sql = ("INSERT INTO prices (ticker, date, open, high, low, close, adj_close, volume) VALUES %s "
               "ON CONFLICT (ticker, date) DO UPDATE SET open = EXCLUDED.open, "
               "high = EXCLUDED.high, low = EXCLUDED.low, close = EXCLUDED.close, "
               "adj_close = EXCLUDED.adj_close, volume = EXCLUDED.volume")
        for i in range(0, len(norm), chunk_size):
            execute_values(cur, sql, norm[i:i + chunk_size], page_size=chunk_size)
        conn.commit()
        return len(norm)
    conn.executemany(
        "INSERT OR REPLACE INTO prices (ticker, date, open, high, low, close, adj_close, volume) "
        "VALUES (?,?,?,?,?,?,?,?)",
        norm)
    conn.commit()
    return len(norm)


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
