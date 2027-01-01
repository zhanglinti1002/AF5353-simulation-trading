"""Step 6 tests: virtual strategies, daily automation, student import."""

import os
import sys
import tempfile
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import config
import db
import trading
import virtual_strategies
import import_students


def make_db():
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    conn = db.get_connection(path)
    db.create_schema(conn)
    # accounts
    accounts = [
        ("TA1", "TA Benchmark", "benchmark", "ta_benchmark", "sp500_100pct", "IVV"),
        ("EXP001", "AI/Tech Expert", "virtual_expert", "virtual_expert", "ai_tech_sector", None),
        ("EXP002", "Energy Expert", "virtual_expert", "virtual_expert", "energy_sector", None),
        ("AI1", "AI Expert", "virtual_ai", "virtual_ai", "ai_strategy", None),
    ]
    for acc_id, name, role, atype, stype, bench in accounts:
        conn.execute(
            """INSERT INTO accounts
               (account_id, display_name, email, password_hash, role, account_type,
                initial_cash, cash, can_trade, benchmark_ticker, strategy_type)
               VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
            (acc_id, name, f"{acc_id}@test.local", "x", role, atype, 100000.0, 100000.0, 1, bench, stype)
        )
    assets = ["IVV", "IYW", "AAPL", "TSLA", "IYE", "USO"]
    for t in assets:
        conn.execute("INSERT INTO assets (ticker,name,asset_type,allow_long,allow_short) VALUES (?,?,?,1,?)",
                     (t, t, "ETF", 1 if t in ("IVV", "IYW", "IYE") else 0))
    # 65 business days of prices ending 2024-03-29
    dates = pd.bdate_range("2024-01-02", periods=65)
    trends = {"IVV": 0.0, "IYW": 0.002, "AAPL": 0.003, "TSLA": 0.005, "IYE": -0.001, "USO": 0.004}
    bases = {"IVV": 100.0, "IYW": 100.0, "AAPL": 100.0, "TSLA": 100.0, "IYE": 100.0, "USO": 100.0}
    for t in assets:
        for i, d in enumerate(dates):
            price = bases[t] * ((1 + trends[t]) ** i)
            conn.execute("INSERT INTO prices (ticker,date,close,adj_close) VALUES (?,?,?,?)",
                         (t, d.strftime("%Y-%m-%d"), round(price, 4), round(price, 4)))
    conn.execute("INSERT INTO tbill_rates (date, yield_pct, daily_rf) VALUES (?, 0.0, 0.0)",
                 (dates[-1].strftime("%Y-%m-%d"),))
    conn.commit()
    return conn, path, dates[-1].strftime("%Y-%m-%d")


def test_virtual_strategies_daily_close():
    conn, path, last_date = make_db()
    try:
        res = trading.run_daily_close(conn, last_date, run_virtual=True)
        assert not res.get("skipped"), res

        # TA benchmark: 100% IVV (~1000 shares at 100)
        ta = conn.execute("SELECT ticker, quantity FROM positions_long WHERE account_id='TA1'").fetchall()
        assert len(ta) == 1 and ta[0]["ticker"] == "IVV" and ta[0]["quantity"] == 1000

        # AI/Tech expert equal-weight IYW/AAPL/TSLA
        e1 = {r["ticker"]: r["quantity"] for r in conn.execute(
            "SELECT ticker, quantity FROM positions_long WHERE account_id='EXP001'").fetchall()}
        assert set(e1.keys()) == {"IYW", "AAPL", "TSLA"}, e1
        vals = []
        for ticker, q in e1.items():
            px = trading.get_exact_close(conn, ticker, last_date)
            vals.append(q * px)
        assert max(vals) / min(vals) < 1.05, vals  # roughly equal weights

        # Energy expert equal-weight IYE/USO
        e2 = {r["ticker"]: r["quantity"] for r in conn.execute(
            "SELECT ticker, quantity FROM positions_long WHERE account_id='EXP002'").fetchall()}
        assert set(e2.keys()) == {"IYE", "USO"}, e2

        # AI expert momentum: positive momentum assets among long-allowed top 5
        ai = {r["ticker"]: r["quantity"] for r in conn.execute(
            "SELECT ticker, quantity FROM positions_long WHERE account_id='AI1'").fetchall()}
        assert "IYE" not in ai, ai  # negative momentum excluded
        assert len(ai) > 0
        # all four positive-momentum assets: IYW, AAPL, TSLA, USO (IVV flat = 0 momentum)
        assert set(ai.keys()) == {"IYW", "AAPL", "TSLA", "USO"}, ai

        # snapshots exist
        for acc in ("TA1", "EXP001", "EXP002", "AI1"):
            n = conn.execute("SELECT COUNT(*) FROM portfolio_daily WHERE account_id=? AND date=?", (acc, last_date)).fetchone()[0]
            assert n == 1, (acc, n)
            h = conn.execute("SELECT COUNT(*) FROM portfolio_daily_holdings WHERE account_id=? AND date=?", (acc, last_date)).fetchone()[0]
            assert h >= 1, (acc, h)
        print("PASS test_virtual_strategies_daily_close")
    finally:
        conn.close()
        os.remove(path)


def test_import_students():
    conn, path, _ = make_db()
    try:
        fd, csv_path = tempfile.mkstemp(suffix=".csv")
        os.close(fd)
        with open(csv_path, "w", encoding="utf-8") as f:
            f.write("account_id,display_name,email,initial_cash,password\n")
            f.write("S101,Chan Tai Man,chan@test.local,100000,\n")
            f.write("S102,Lee Siu Ming,lee@test.local,100000,CustomPw!\n")
        res = import_students.import_students(conn, csv_path)
        assert res["added"] == ["S101", "S102"], res
        # existing / duplicate skipped
        res2 = import_students.import_students(conn, csv_path)
        assert res2["skipped"] == ["S101", "S102"], res2
        row = conn.execute("SELECT * FROM accounts WHERE account_id='S101'").fetchone()
        assert row["role"] == "student" and abs(row["cash"] - 100000.0) < 1e-6
        print("PASS test_import_students")
        os.remove(csv_path)
    finally:
        conn.close()
        os.remove(path)


if __name__ == "__main__":
    test_virtual_strategies_daily_close()
    test_import_students()
    print("ALL STEP 6 TESTS PASSED")
