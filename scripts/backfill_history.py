"""Historical backfill for AF5353 Simulation Trading.

Assumptions (2027-01-01):
  - All students (and teacher/admin accounts) start 2025-01-02 with $100,000
    fully invested in Cash / T-bill (daily_rf accrual), then continue with real trades.
  - TEST001 starts 2020-01-02 all Cash / T-bill, then its historical test trades.
  - Benchmark (TA001/TA002) and virtual/strategy experts are simulated daily from
    2025-01-02 to 2026-12-31 using existing strategies and engine.

Architecture:
  - User account histories are replayed on Neon via replay_engine (preserves any
    existing student/test trades, e.g. TEST001 and T001 trades).
  - Virtual/benchmark accounts are simulated on local SQLite (fast), then copied
    into Neon; user account rows are copied from Neon back to local SQLite.

Usage:
    python scripts/backfill_history.py
    python scripts/backfill_history.py --stage replay
    python scripts/backfill_history.py --stage virtual
    python scripts/backfill_history.py --stage copy
"""

import argparse
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import config
import db
import trading
import virtual_strategies
import replay_engine

USER_ROLES = ("student", "test_student", "admin")
VIRTUAL_ROLES = ("benchmark", "virtual_expert", "virtual_ai")
TRADE_ID_OFFSET = 100000


def _accounts_by_roles(conn, roles):
    ph = ",".join(["?"] * len(roles))
    return [r["account_id"] for r in conn.execute(
        f"SELECT account_id FROM accounts WHERE active=1 AND role IN ({ph}) ORDER BY account_id",
        list(roles)).fetchall()]


def _tables_cols(conn, table):
    if getattr(conn, "dialect", "sqlite") == "postgres":
        rows = conn.execute(
            "SELECT column_name FROM information_schema.columns WHERE table_name=? ORDER BY ordinal_position",
            (table,)).fetchall()
        return [r[0] for r in rows]
    return [r[1] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()]


def _bulk(conn, table, columns, rows):
    if not rows:
        return
    if getattr(conn, "dialect", "sqlite") == "postgres":
        from psycopg2.extras import execute_values
        cur = conn._conn.cursor()
        sql = f"INSERT INTO {table} ({', '.join(columns)}) VALUES %s"
        for i in range(0, len(rows), 500):
            execute_values(cur, sql, rows[i:i + 500], page_size=500)
        conn.commit()
    else:
        ph = ",".join(["?"] * len(columns))
        conn.executemany(f"INSERT INTO {table} ({', '.join(columns)}) VALUES ({ph})", rows)
        conn.commit()


def replay_user_accounts(neon):
    print("=== Step 1: replaying user accounts on Neon ===", flush=True)
    ids = _accounts_by_roles(neon, USER_ROLES)
    for aid in ids:
        t0 = time.time()
        res = replay_engine.replay_account_history(neon, aid)
        print(f"  {aid}: {res} ({time.time()-t0:.2f}s)", flush=True)
    return ids


def backfill_virtual_local(local):
    print("=== Step 2: simulating virtual/benchmark accounts on local SQLite ===", flush=True)
    vids = _accounts_by_roles(local, VIRTUAL_ROLES)
    print("  virtual accounts:", vids, flush=True)
    # reset virtual accounts
    for aid in vids:
        for tbl in ("trades", "positions_long", "positions_short", "position_lots",
                    "portfolio_daily", "portfolio_daily_holdings", "portfolio_daily_class",
                    "daily_costs", "margin_events", "order_log"):
            local.execute(f"DELETE FROM {tbl} WHERE account_id=?", (aid,))
        local.execute("UPDATE accounts SET cash=initial_cash WHERE account_id=?", (aid,))
    local.commit()

    end_row = local.execute("SELECT MAX(date) FROM prices WHERE ticker='IVV'").fetchone()
    end_date = end_row[0]
    dates = [r["date"] for r in local.execute(
        "SELECT date FROM prices WHERE ticker='IVV' AND date>=? AND date<=? ORDER BY date",
        (config.BACKFILL_HISTORY_START, end_date)).fetchall()]
    print(f"  dates: {dates[0]} .. {dates[-1]} ({len(dates)} trading days)", flush=True)
    # ensure corporate actions in the backfill window will be processed
    local.execute(
        "UPDATE corporate_actions SET processed=0 WHERE date>=? AND date<=?",
        (config.BACKFILL_HISTORY_START, end_date))
    local.commit()

    t0 = time.time()
    for i, d in enumerate(dates, 1):
        trading.process_corporate_actions(local, d)
        virtual_strategies.run_all_virtual_strategies(local, d)
        trading.accrue_tbill(local, d)
        trading.accrue_financing_costs(local, d)
        trading.check_margin_and_force_cover(local, d)
        for aid in vids:
            trading.snapshot_account(local, aid, d)
        if i % 25 == 0 or i == len(dates):
            print(f"  day {i}/{len(dates)} {d} elapsed {time.time()-t0:.1f}s", flush=True)
    local.execute("UPDATE corporate_actions SET processed=1 WHERE date<=?", (end_date,))
    local.commit()
    return vids, end_date


def copy_virtual_to_neon(local, neon, vids):
    print("=== Step 3: copying virtual accounts local -> Neon ===", flush=True)
    maxid_row = neon.execute("SELECT COALESCE(MAX(trade_id),0) FROM trades").fetchone()
    max_neon_trade = int(maxid_row[0] or 0)
    # delete existing virtual rows in Neon
    for aid in vids:
        for tbl in ("position_lots", "trades", "positions_long", "positions_short",
                    "portfolio_daily_holdings", "portfolio_daily_class", "portfolio_daily",
                    "daily_costs", "margin_events"):
            neon.execute(f"DELETE FROM {tbl} WHERE account_id=?", (aid,))
    neon.commit()

    # trades with shifted trade_id mapping
    tcols = _tables_cols(local, "trades")
    rows_trades = []
    id_map = {}
    next_offset = TRADE_ID_OFFSET
    for aid in vids:
        for r in local.execute(
                f"SELECT {', '.join(tcols)} FROM trades WHERE account_id=? ORDER BY trade_id", (aid,)).fetchall():
            rd = db._rowdict(r)
            old_id = int(rd["trade_id"])
            new_id = old_id + next_offset
            if new_id <= max_neon_trade:
                new_id = max_neon_trade + 1000 + old_id
            id_map[(aid, old_id)] = new_id
            rd["trade_id"] = new_id
            rows_trades.append(tuple(rd[c] for c in tcols))
    _bulk(neon, "trades", tcols, rows_trades)
    print(f"  copied {len(rows_trades)} trades", flush=True)

    # position_lots (omit lot_id, map trade_id)
    lcols = [c for c in _tables_cols(local, "position_lots") if c != "lot_id"]
    rows_lots = []
    for aid in vids:
        for r in local.execute(
                f"SELECT {', '.join(lcols)} FROM position_lots WHERE account_id=?", (aid,)).fetchall():
            rd = db._rowdict(r)
            if rd.get("trade_id") is not None:
                rd["trade_id"] = id_map.get((aid, int(rd["trade_id"])), rd["trade_id"])
            rows_lots.append(tuple(rd[c] for c in lcols))
    _bulk(neon, "position_lots", lcols, rows_lots)
    print(f"  copied {len(rows_lots)} lots", flush=True)

    for tbl in ("positions_long", "positions_short", "portfolio_daily_holdings",
                "portfolio_daily_class", "portfolio_daily", "daily_costs"):
        cols = _tables_cols(local, tbl)
        rows = []
        for aid in vids:
            for r in local.execute(
                    f"SELECT {', '.join(cols)} FROM {tbl} WHERE account_id=?", (aid,)).fetchall():
                rd = db._rowdict(r)
                rows.append(tuple(rd[c] for c in cols))
        _bulk(neon, tbl, cols, rows)
        print(f"  copied {len(rows)} {tbl}", flush=True)

    # margin_events (omit event_id)
    if _tables_cols(local, "margin_events"):
        mcols = [c for c in _tables_cols(local, "margin_events") if c != "event_id"]
        rows_m = []
        for aid in vids:
            for r in local.execute(
                    f"SELECT {', '.join(mcols)} FROM margin_events WHERE account_id=?", (aid,)).fetchall():
                rd = db._rowdict(r)
                rows_m.append(tuple(rd[c] for c in mcols))
        _bulk(neon, "margin_events", mcols, rows_m)
        print(f"  copied {len(rows_m)} margin_events", flush=True)

    # update cash for virtual accounts
    for aid in vids:
        cash = local.execute("SELECT cash FROM accounts WHERE account_id=?", (aid,)).fetchone()[0]
        neon.execute("UPDATE accounts SET cash=? WHERE account_id=?", (float(cash), aid))
    neon.commit()
    # reset Postgres serial sequence for trades
    try:
        neon.execute("SELECT setval(pg_get_serial_sequence('trades','trade_id'), "
                     "(SELECT COALESCE(MAX(trade_id),1) FROM trades))")
        neon.commit()
    except Exception as e:
        print("  sequence reset warning:", e, flush=True)


def copy_users_to_local(neon, local, user_ids):
    print("=== Step 4: copying user accounts Neon -> local SQLite ===", flush=True)
    for aid in user_ids:
        for tbl in ("position_lots", "trades", "positions_long", "positions_short",
                    "portfolio_daily_holdings", "portfolio_daily_class", "portfolio_daily",
                    "daily_costs", "margin_events"):
            local.execute(f"DELETE FROM {tbl} WHERE account_id=?", (aid,))
    local.commit()

    tcols = _tables_cols(neon, "trades")
    id_map = {}
    for aid in user_ids:
        for r in neon.execute(
                f"SELECT {', '.join(tcols)} FROM trades WHERE account_id=? ORDER BY trade_id", (aid,)).fetchall():
            rd = db._rowdict(r)
            old_id = int(rd["trade_id"])
            rd_no = {c: rd[c] for c in tcols if c != "trade_id"}
            cols_no = list(rd_no.keys())
            ph = ",".join(["?"] * len(cols_no))
            cur = local.execute(
                f"INSERT INTO trades ({', '.join(cols_no)}) VALUES ({ph})",
                tuple(rd_no[c] for c in cols_no))
            id_map[(aid, old_id)] = cur.lastrowid
    local.commit()
    print(f"  mapped {len(id_map)} user trades", flush=True)

    lcols = [c for c in _tables_cols(local, "position_lots") if c != "lot_id"]
    for aid in user_ids:
        for r in neon.execute(
                f"SELECT {', '.join(lcols)} FROM position_lots WHERE account_id=?", (aid,)).fetchall():
            rd = db._rowdict(r)
            if rd.get("trade_id") is not None:
                rd["trade_id"] = id_map.get((aid, int(rd["trade_id"])), rd["trade_id"])
            local.execute(
                f"INSERT INTO position_lots ({', '.join(lcols)}) VALUES ({','.join(['?']*len(lcols))})",
                tuple(rd[c] for c in lcols))
    local.commit()

    for tbl in ("positions_long", "positions_short", "portfolio_daily",
                "portfolio_daily_holdings", "portfolio_daily_class", "daily_costs"):
        cols = _tables_cols(local, tbl)
        rows = []
        for aid in user_ids:
            for r in neon.execute(
                    f"SELECT {', '.join(cols)} FROM {tbl} WHERE account_id=?", (aid,)).fetchall():
                rd = db._rowdict(r)
                rows.append(tuple(rd[c] for c in cols))
        _bulk(local, tbl, cols, rows)
    for aid in user_ids:
        cash = neon.execute("SELECT cash FROM accounts WHERE account_id=?", (aid,)).fetchone()[0]
        local.execute("UPDATE accounts SET cash=? WHERE account_id=?", (float(cash), aid))
    local.commit()
    print("  local user accounts synced", flush=True)


def sync_corporate_actions(neon, local, end_date):
    print("=== Syncing corporate actions Neon -> local ===", flush=True)
    rows = []
    for r in neon.execute(
            "SELECT ticker, date, action_type, value, note, processed FROM corporate_actions ORDER BY id").fetchall():
        rd = db._rowdict(r)
        rows.append((rd["ticker"], rd["date"], rd["action_type"], float(rd["value"]),
                     rd["note"], 1 if str(rd["date"]) <= str(end_date) else int(rd["processed"] or 0)))
    local.execute("DELETE FROM corporate_actions")
    local.executemany(
        "INSERT INTO corporate_actions (ticker, date, action_type, value, note, processed) VALUES (?,?,?,?,?,?)",
        rows)
    local.commit()
    print(f"  {len(rows)} actions synced", flush=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--stage", default="all", choices=["all", "replay", "virtual", "copy"])
    args = ap.parse_args()
    neon = db.get_connection()
    local = db.get_connection(config.DB_PATH)
    try:
        db.create_schema(neon)
        db.create_schema(local)
        end_date = neon.execute("SELECT MAX(date) FROM prices WHERE ticker='IVV'").fetchone()[0]
        user_ids = _accounts_by_roles(neon, USER_ROLES)
        vids = _accounts_by_roles(local, VIRTUAL_ROLES)
        if args.stage in ("all", "replay"):
            replay_user_accounts(neon)
        if args.stage in ("all", "virtual"):
            sync_corporate_actions(neon, local, end_date)
            vids, end_date = backfill_virtual_local(local)
        if args.stage in ("all", "copy"):
            vids = _accounts_by_roles(local, VIRTUAL_ROLES)
            copy_virtual_to_neon(local, neon, vids)
            copy_users_to_local(neon, local, user_ids)
            # mark all corporate actions through end date processed on both DBs
            neon.execute("UPDATE corporate_actions SET processed=1 WHERE date<=?", (end_date,))
            neon.commit()
            local.execute("UPDATE corporate_actions SET processed=1 WHERE date<=?", (end_date,))
            local.commit()
        # verification summary
        print("=== Verification ===", flush=True)
        for label, conn in (("neon", neon), ("local", local)):
            print(f"[{label}]", flush=True)
            for r in conn.execute(
                    "SELECT account_id, COUNT(*), MIN(date), MAX(date) FROM portfolio_daily GROUP BY account_id ORDER BY account_id").fetchall():
                print("  ", tuple(r), flush=True)
            print("   trades:", [tuple(r) for r in conn.execute(
                "SELECT account_id, COUNT(*), MIN(date), MAX(date) FROM trades GROUP BY account_id ORDER BY account_id").fetchall()], flush=True)
    finally:
        neon.close()
        local.close()


if __name__ == "__main__":
    main()
