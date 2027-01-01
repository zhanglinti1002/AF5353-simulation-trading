"""Tests for advanced features: financing costs, TA workflow/void, replay,
realized/unrealized export, news summarization."""

import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import pandas as pd

import config
import db
import init_db
import trading
import ta_workflow
import replay_engine
import export_data
import market_extras


def make_db():
    conn = db.get_connection(Path(tempfile.mkdtemp()) / "t.db")
    db.create_schema(conn)
    db.sync_assets_from_csv(conn)
    return conn


def add_dates(conn, ticker, pairs):
    for d, px in pairs:
        conn.execute(
            "INSERT OR REPLACE INTO prices (ticker,date,open,high,low,close,adj_close,volume) VALUES (?,?,?,?,?,?,?,?)",
            (ticker, d, px, px, px, px, px, 1000))
    conn.commit()


def add_acc(conn, aid, role="student", cash=100000, can_trade=1, class_id=None):
    conn.execute(
        """INSERT INTO accounts (account_id, display_name, email, password_hash, role, account_type,
           initial_cash, cash, can_trade, strategy_type, active, class_id)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
        (aid, aid, f"{aid}@t.local", init_db.hash_password(config.DEFAULT_PASSWORD), role, role,
         cash, cash, can_trade, "manual", 1, class_id))
    conn.commit()


def test_financing_costs():
    conn = make_db()
    try:
        add_dates(conn, "AGG", [("2026-01-02", 100.0)])
        conn.execute("UPDATE assets SET spread_bps=0, adv_usd=NULL, allow_short=1 WHERE ticker='AGG'")
        conn.commit()
        add_acc(conn, "S1")
        # short 2000 shares = short MV 200k; initial margin required 100k = free cash -> allowed
        r = trading.execute_order(conn, "S1", "AGG", "SHORT", 2000, "2026-01-02", note="short test trade")
        assert r["success"], r
        costs = trading.accrue_financing_costs(conn, "2026-01-02")
        c = next(x for x in costs if x["account_id"] == "S1")
        exp_borrow = 200000 * config.SHORT_BORROW_RATE_ANNUAL / 252.0
        assert abs(c["borrow_cost"] - exp_borrow) < 1e-6, c
        assert c["margin_used"] > 0 and c["margin_interest"] > 0, c
        cash_after = float(db.get_account(conn, "S1")["cash"])
        assert abs(cash_after - (100000 + 200000 - c["financing_cost"])) < 1e-6
        snap = trading.snapshot_account(conn, "S1", "2026-01-02")
        row = conn.execute("SELECT borrow_cost, margin_interest, financing_cost FROM portfolio_daily WHERE account_id='S1'").fetchone()
        assert abs(row["borrow_cost"] - c["borrow_cost"]) < 1e-9
        assert abs(row["margin_interest"] - c["margin_interest"]) < 1e-9
        assert abs(row["financing_cost"] - c["financing_cost"]) < 1e-9
    finally:
        conn.close()


def test_realized_unrealized_export_and_ta_void():
    conn = make_db()
    try:
        add_dates(conn, "IVV", [("2025-01-02", 100.0), ("2025-01-03", 110.0), ("2025-01-06", 120.0)])
        conn.execute("INSERT OR REPLACE INTO tbill_rates (date,yield_pct,daily_rf) VALUES ('2025-01-02',0,0),('2025-01-03',0,0),('2025-01-06',0,0)")
        conn.execute("UPDATE assets SET spread_bps=0, adv_usd=NULL WHERE ticker='IVV'")
        conn.commit()
        add_acc(conn, "S1")
        r1 = trading.execute_order(conn, "S1", "IVV", "BUY", 10, "2025-01-02", trading_log="Initial IVV position for equity exposure")
        r2 = trading.execute_order(conn, "S1", "IVV", "SELL", 5, "2025-01-03", trading_log="Trim half of IVV position after rally")
        assert r1["success"] and r2["success"]
        replay_engine.replay_account_history(conn, "S1")
        tlist = export_data.trade_pnl_details(conn, "S1")
        buy = next(t for t in tlist if t["Side"] == "BUY")
        sell = next(t for t in tlist if t["Side"] == "SELL")
        # BUY 10 @100, SELL 5 @110, latest close 120 -> realized 50, unrealized 5*(120-100)=100
        assert abs(buy["Realized_PnL"] - 50.0) < 1e-6, buy
        assert abs(buy["Unrealized_PnL"] - 100.0) < 1e-6, buy
        assert buy["P&L_Status"] == "Partially realized", buy
        assert abs(sell["Realized_PnL"] - 50.0) < 1e-6, sell
        assert sell["P&L_Status"] == "Realized"

        # ---- TA workflow: separate student S2 bought by mistake -> void as if never happened ----
        add_acc(conn, "S2")
        r_bad = trading.execute_order(conn, "S2", "IVV", "BUY", 10, "2025-01-02",
                                      trading_log="Bought 10 shares but this was a mistake")
        assert r_bad["success"], r_bad
        replay_engine.replay_account_history(conn, "S2")
        assert trading._get_long(conn, "S2", "IVV") is not None
        res = ta_workflow.send_request(conn, "S2", "void_trade", r_bad["trade_id"], "Wrong order",
                                       "I bought 10 shares by mistake, please void.")
        assert res["success"], res
        rid = res["request_id"]
        assert ta_workflow.ta_forward(conn, rid, "TA101", "Confirmed student error")["success"]
        assert ta_workflow.teacher_review(conn, rid, "T001", "approve", "Approved void")["success"]
        res2 = ta_workflow.ta_complete_void(conn, rid, "TA101", "Voiding erroneous BUY trade")
        assert res2["success"], res2
        tr = conn.execute("SELECT voided, voided_by FROM trades WHERE trade_id=?", (r_bad["trade_id"],)).fetchone()
        assert tr["voided"] == 1 and tr["voided_by"] == "TA101"
        assert trading._get_long(conn, "S2", "IVV") is None
        snap = conn.execute("SELECT equity, long_mv FROM portfolio_daily WHERE account_id='S2' ORDER BY date DESC LIMIT 1").fetchone()
        assert abs(float(snap["long_mv"])) < 1e-9
        assert abs(float(snap["equity"]) - float(db.get_account(conn, "S2")["cash"])) < 1e-6
        req = conn.execute("SELECT status FROM student_requests WHERE request_id=?", (rid,)).fetchone()
        assert req["status"] == "completed"
        logs = conn.execute("SELECT action FROM audit_log ORDER BY audit_id").fetchall()
        assert len(logs) >= 5
    finally:
        conn.close()


def test_news_summarizer():
    title = "Fed signals rate cut as inflation cools"
    text = ("The Federal Reserve signaled it may cut interest rates later this year as inflation continues to cool. "
            "Consumer prices rose 2.4% from a year earlier, according to the latest CPI report. "
            "Markets rallied on the news, with technology stocks leading gains. "
            "Analysts said the central bank could act at its next meeting if jobs data remains resilient.")
    summary, highlights = market_extras._summarize_text(title, text)
    assert summary and len(summary) > 40
    assert any(k in highlights for k in ("fed", "interest rate", "inflation", "cpi"))
    imp = market_extras._importance(title, summary, highlights)
    assert imp == "High", (imp, highlights)
    assert market_extras._strip_html("<p>Hello &amp; <b>world</b></p>") == "Hello & world"


def test_macro_worldbank_and_asset_metadata():
    import macro_data
    import worldbank_data
    # monthly YoY transform: 100 -> 110 after 12 months = +10%
    dates = pd.date_range("2025-01-01", periods=13, freq="MS")
    vals = [100.0] * 12 + [110.0]
    df = pd.DataFrame({"date": dates.strftime("%Y-%m-%d"), "value": vals})
    out = macro_data._transform(df, "yoy", "Monthly")
    assert len(out) == 1 and abs(float(out.iloc[0]) - 10.0) < 1e-9, out
    assert macro_data.format_macro_value({"unit": "%", "latest": 3.456}) == "3.46%"
    assert worldbank_data.format_wb_value(1_234_567_890, "usd_big") == "$1.2B"
    assets = pd.read_csv(config.ASSETS_CSV)
    etfs = assets[assets["asset_type"] != "stock"]
    assert "benchmark_index" in etfs.columns and "market_focus" in etfs.columns
    assert etfs["benchmark_index"].fillna("").str.len().min() > 0
    assert etfs["market_focus"].fillna("").str.len().min() > 0
    assert config.STOCK_PEERS["AAPL"][0] == "AAPL" and len(config.STOCK_PEERS["KO"]) >= 3


if __name__ == "__main__":
    test_financing_costs(); print("PASS test_financing_costs")
    test_realized_unrealized_export_and_ta_void(); print("PASS test_realized_unrealized_export_and_ta_void")
    test_news_summarizer(); print("PASS test_news_summarizer")
    test_macro_worldbank_and_asset_metadata(); print("PASS test_macro_worldbank_and_asset_metadata")
    print("ALL ADVANCED FEATURE TESTS PASSED")
