"""Tests for the Step 4 trading engine (uses temporary SQLite databases)."""

import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import config
import db
import trading


def make_db():
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    conn = db.get_connection(path)
    db.create_schema(conn)
    # test accounts
    for acc_id in ("S1", "S2", "TA1"):
        conn.execute(
            """INSERT INTO accounts
               (account_id, display_name, email, password_hash, role, account_type,
                initial_cash, cash, can_trade, benchmark_ticker)
               VALUES (?,?,?,?,?,?,?,?,?,?)""",
            (acc_id, acc_id, f"{acc_id}@test.local", "x",
             "benchmark" if acc_id == "TA1" else "student",
             "ta_benchmark" if acc_id == "TA1" else "student",
             100000.0, 100000.0, 1, "IVV" if acc_id == "TA1" else None)
        )
    # test assets
    conn.execute("INSERT INTO assets (ticker,name,asset_type,allow_long,allow_short) VALUES ('AAPL','Apple Inc','stock',1,0)")
    conn.execute("INSERT INTO assets (ticker,name,asset_type,allow_long,allow_short) VALUES ('IVV','iShares Core S&P 500 ETF','ETF',1,1)")
    conn.commit()
    return conn, path


def add_price(conn, ticker, date, close):
    conn.execute("INSERT OR REPLACE INTO prices (ticker, date, close, adj_close) VALUES (?,?,?,?)",
                 (ticker, date, float(close), float(close)))
    conn.commit()


def test_buy_sell_snapshot():
    conn, path = make_db()
    try:
        add_price(conn, "AAPL", "2024-01-02", 100)
        add_price(conn, "AAPL", "2024-01-03", 110)

        res = trading.execute_order(conn, "S1", "AAPL", "BUY", 10, "2024-01-02")
        assert res["success"], res
        acc = trading._account(conn, "S1")
        assert abs(acc["cash"] - 99000) < 1e-6, acc["cash"]
        pos = trading._get_long(conn, "S1", "AAPL")
        assert pos["quantity"] == 10 and abs(pos["avg_cost"] - 100) < 1e-9

        snap = trading.snapshot_account(conn, "S1", "2024-01-02")
        assert abs(snap["long_mv"] - 1000) < 1e-6
        assert abs(snap["equity"] - 100000) < 1e-6
        assert snap["num_assets"] == 1 and snap["num_long_positions"] == 1
        h = conn.execute("SELECT * FROM portfolio_daily_holdings WHERE account_id='S1' AND date='2024-01-02'").fetchone()
        assert h is not None
        assert abs(h["market_value"] - 1000) < 1e-6
        assert abs(h["weight"] - 0.01) < 1e-6
        assert abs(h["unrealized_pnl"]) < 1e-6

        # sell 5 at 110: realized pnl = (110-100)*5 = 50
        res = trading.execute_order(conn, "S1", "AAPL", "SELL", 5, "2024-01-03")
        assert res["success"], res
        assert abs(res["realized_pnl"] - 50) < 1e-6
        acc = trading._account(conn, "S1")
        assert abs(acc["cash"] - (99000 + 550)) < 1e-6
        pos = trading._get_long(conn, "S1", "AAPL")
        assert pos["quantity"] == 5 and abs(pos["avg_cost"] - 100) < 1e-9

        snap2 = trading.snapshot_account(conn, "S1", "2024-01-03")
        assert abs(snap2["long_mv"] - 550) < 1e-6
        assert abs(snap2["equity"] - 100100) < 1e-6

        # rejections: sell too much / buy over cash / not whitelisted
        r = trading.execute_order(conn, "S1", "AAPL", "SELL", 100, "2024-01-03")
        assert not r["success"]
        r = trading.execute_order(conn, "S1", "AAPL", "BUY", 100000, "2024-01-03")
        assert not r["success"]
        r = trading.execute_order(conn, "S1", "NOPE", "BUY", 1, "2024-01-03")
        assert not r["success"]
        print("PASS test_buy_sell_snapshot")
    finally:
        conn.close()
        os.remove(path)


def test_split_dividend_tbill():
    conn, path = make_db()
    try:
        add_price(conn, "AAPL", "2024-01-01", 100)
        add_price(conn, "AAPL", "2024-01-02", 25)
        add_price(conn, "AAPL", "2024-01-03", 25)
        add_price(conn, "AAPL", "2024-01-04", 26)

        assert trading.execute_order(conn, "S1", "AAPL", "BUY", 10, "2024-01-01")["success"]
        # split 4:1 on 2024-01-02
        conn.execute("INSERT INTO corporate_actions (ticker,date,action_type,value) VALUES ('AAPL','2024-01-02','split',4)")
        conn.execute("INSERT INTO corporate_actions (ticker,date,action_type,value) VALUES ('AAPL','2024-01-03','dividend',1.0)")
        conn.commit()

        processed = trading.process_corporate_actions(conn, "2024-01-02")
        assert len(processed) == 1
        pos = trading._get_long(conn, "S1", "AAPL")
        assert abs(pos["quantity"] - 40) < 1e-9
        assert abs(pos["avg_cost"] - 25) < 1e-9

        # repeated processing same date does nothing
        assert len(trading.process_corporate_actions(conn, "2024-01-02")) == 0

        cash_before_div = trading._account(conn, "S1")["cash"]
        trading.process_corporate_actions(conn, "2024-01-03")
        cash_after_div = trading._account(conn, "S1")["cash"]
        assert abs((cash_after_div - cash_before_div) - 40.0) < 1e-6  # 40 shares * $1

        # T-bill interest
        conn.execute("INSERT INTO tbill_rates (date, yield_pct, daily_rf) VALUES ('2024-01-04', 5.0, ?)",
                     ((1 + 0.05) ** (1 / 252) - 1,))
        conn.commit()
        c0 = trading._account(conn, "S1")["cash"]
        rf = trading.accrue_tbill(conn, "2024-01-04")
        c1 = trading._account(conn, "S1")["cash"]
        assert rf == trading.get_daily_rf(conn, "2024-01-04")
        assert abs(c1 - c0 * (1 + rf)) < 1e-6

        # short dividend debit
        conn.execute("INSERT INTO corporate_actions (ticker,date,action_type,value) VALUES ('IVV','2024-01-05','dividend',2.0)")
        add_price(conn, "IVV", "2024-01-05", 100)
        conn.commit()
        assert trading.execute_order(conn, "S2", "IVV", "SHORT", 10, "2024-01-05")["success"]
        c_before = trading._account(conn, "S2")["cash"]
        trading.process_corporate_actions(conn, "2024-01-05")
        c_after = trading._account(conn, "S2")["cash"]
        assert abs((c_before - c_after) - 20.0) < 1e-6  # 10 shares * $2 debit
        print("PASS test_split_dividend_tbill")
    finally:
        conn.close()
        os.remove(path)


def test_short_margin_forced_cover():
    conn, path = make_db()
    try:
        add_price(conn, "IVV", "2024-01-02", 100)
        add_price(conn, "AAPL", "2024-01-02", 100)
        add_price(conn, "IVV", "2024-01-03", 200)
        add_price(conn, "AAPL", "2024-01-03", 100)

        # short selling disallowed on AAPL (allow_short=0)
        r = trading.execute_order(conn, "S2", "AAPL", "SHORT", 10, "2024-01-02")
        assert not r["success"]

        # short 500 IVV @100 = 50,000; initial margin 50% of 50k = 25k; free cash 100k OK
        r = trading.execute_order(conn, "S2", "IVV", "SHORT", 500, "2024-01-02")
        assert r["success"], r
        # buy 800 AAPL @100 = 80,000 -> cash 70,000; collateral 50,000; free cash 20,000
        r = trading.execute_order(conn, "S2", "AAPL", "BUY", 800, "2024-01-02")
        assert r["success"], r
        acc = trading._account(conn, "S2")
        assert abs(acc["cash"] - (100000 + 50000 - 80000)) < 1e-6

        # Day 1 snapshot/margin: free cash 20k >= 25% * 50k=12.5k -> no margin call
        ev = trading.check_margin_and_force_cover(conn, "2024-01-02")
        assert len(ev) == 0
        trading.snapshot_account(conn, "S2", "2024-01-02")

        # Day 2: IVV price 200 -> SMV 100,000; required 25,000; free cash 20,000 -> margin call
        ev = trading.check_margin_and_force_cover(conn, "2024-01-03")
        assert len(ev) == 1, ev
        assert ev[0]["account_id"] == "S2"
        assert trading._get_short(conn, "S2", "IVV") is None
        cover = conn.execute("SELECT * FROM trades WHERE account_id='S2' AND side='COVER'").fetchone()
        assert cover is not None and cover["forced"] == 1
        me = conn.execute("SELECT * FROM margin_events WHERE account_id='S2'").fetchone()
        assert me is not None and me["action"] == "forced_cover"
        snap = trading.snapshot_account(conn, "S2", "2024-01-03", margin_call=1, forced_cover=1)
        assert abs(snap["short_mv"]) < 1e-6
        assert snap["num_short_positions"] == 0
        row = conn.execute("SELECT * FROM portfolio_daily WHERE account_id='S2' AND date='2024-01-03'").fetchone()
        assert row["margin_call"] == 1 and row["forced_cover"] == 1

        # initial margin rejection: huge short
        r = trading.execute_order(conn, "S1", "IVV", "SHORT", 5000, "2024-01-02")
        assert not r["success"]
        print("PASS test_short_margin_forced_cover")
    finally:
        conn.close()
        os.remove(path)


def test_daily_close_and_benchmark():
    conn, path = make_db()
    try:
        add_price(conn, "IVV", "2024-01-02", 100)
        conn.execute("INSERT INTO tbill_rates (date, yield_pct, daily_rf) VALUES ('2024-01-02', 0.0, 0.0)")
        conn.commit()

        orders = [{"account_id": "S1", "ticker": "IVV", "side": "BUY", "quantity": 10}]
        res = trading.run_daily_close(conn, "2024-01-02", orders=orders)
        assert not res["skipped"]
        # TA benchmark account should hold 1000 IVV (100,000 / 100)
        ta_pos = trading._get_long(conn, "TA1", "IVV")
        assert ta_pos is not None and ta_pos["quantity"] == 1000
        s1_pos = trading._get_long(conn, "S1", "IVV")
        assert s1_pos is not None and s1_pos["quantity"] == 10
        n_snap = conn.execute("SELECT COUNT(*) FROM portfolio_daily WHERE date='2024-01-02'").fetchone()[0]
        assert n_snap == 3  # S1, S2, TA1
        n_hold = conn.execute("SELECT COUNT(*) FROM portfolio_daily_holdings WHERE date='2024-01-02'").fetchone()[0]
        assert n_hold == 2  # S1 + TA1
        # idempotent
        res2 = trading.run_daily_close(conn, "2024-01-02")
        assert res2["skipped"]
        print("PASS test_daily_close_and_benchmark")
    finally:
        conn.close()
        os.remove(path)


if __name__ == "__main__":
    test_buy_sell_snapshot()
    test_split_dividend_tbill()
    test_short_margin_forced_cover()
    test_daily_close_and_benchmark()
    print("ALL STEP 4 TRADING TESTS PASSED")
