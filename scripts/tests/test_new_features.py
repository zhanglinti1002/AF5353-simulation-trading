"""Tests for new features: frictions, FIFO, trading log, 7-class benchmark,
experts, analytics, attribution, class/group, asset indicators, news parser, PDF."""

import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import numpy as np
import pandas as pd

import config
import db
import init_db
import trading
import virtual_strategies
import analytics
import market_extras
import report_pdf


def make_db():
    tmp = Path(tempfile.mkdtemp()) / "test_new.db"
    conn = db.get_connection(tmp)
    db.create_schema(conn)
    db.sync_assets_from_csv(conn)
    return conn


def add_prices(conn, tickers, dates, start_prices=None):
    rows = []
    for i, t in enumerate(tickers):
        base = 50.0 + (sum(ord(c) for c in t) % 80)
        if start_prices and t in start_prices:
            base = start_prices[t]
        for j, d in enumerate(dates):
            px = base * (1.0 + 0.0008 * j + 0.01 * np.sin(j / 7.0 + i))
            rows.append((t, d, float(px), float(px)))
    conn.executemany("INSERT OR REPLACE INTO prices (ticker, date, close, adj_close) VALUES (?,?,?,?)", rows)
    conn.commit()


def insert_account(conn, aid, role="student", cash=100000, strategy_type=None, class_id=None, group_id=None, can_trade=1):
    conn.execute(
        """INSERT INTO accounts (account_id, display_name, email, password_hash, role, account_type,
           initial_cash, cash, can_trade, benchmark_ticker, strategy_type, active, class_id, group_id)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (aid, aid, f"{aid}@test.local", init_db.hash_password(config.DEFAULT_PASSWORD), role, role,
         cash, cash, can_trade, None, strategy_type, 1, class_id, group_id))
    conn.commit()


def test_friction_and_log():
    conn = make_db()
    try:
        add_prices(conn, ["IVV"], ["2026-01-02", "2026-01-05"], {"IVV": 100.0})
        # customize asset spread/adv
        conn.execute("UPDATE assets SET spread_bps=10, adv_usd=1000000 WHERE ticker='IVV'"); conn.commit()
        insert_account(conn, "S1")
        price = trading.get_exact_close(conn, "IVV", "2026-01-02")
        assert abs(price - 100.0) < 1e-9
        # log required
        r = trading.execute_order(conn, "S1", "IVV", "BUY", 10, "2026-01-02", require_log=True)
        assert not r["success"] and "trading log" in r["reject_reason"]
        r = trading.execute_order(conn, "S1", "IVV", "BUY", 10, "2026-01-02",
                                  trading_log="too short", require_log=True)
        assert not r["success"]
        r = trading.execute_order(conn, "S1", "IVV", "BUY", 100, "2026-01-02",
                                  trading_log="Buying IVV for broad US equity exposure", require_log=True)
        assert r["success"], r
        # order value 100*100=10,000; adv=1e6 -> impact=3%*sqrt(0.01)=0.003; half spread=0.0005
        expected = 100.0 * (1 + 0.0005 + 0.003)
        assert abs(r["price"] - expected) < 1e-6, (r["price"], expected)
        assert abs(r["slippage_bps"] - 35.0) < 1e-6
        assert abs(r["spread_cost"] - 5.0) < 1e-6
        assert abs(r["impact_cost"] - 30.0) < 1e-6
        trade = conn.execute("SELECT * FROM trades WHERE trade_id=?", (r["trade_id"],)).fetchone()
        assert trade["trading_log"] == "Buying IVV for broad US equity exposure"
        assert trade["reference_price"] == 100.0
    finally:
        conn.close()


def test_fifo_pnl():
    conn = make_db()
    try:
        dates = ["2026-01-02", "2026-01-05", "2026-01-06"]
        # prices: 100, 120, 130
        conn.executemany("INSERT OR REPLACE INTO prices (ticker,date,close,adj_close) VALUES (?,?,?,?)",
                         [("IVV", dates[0], 100.0, 100.0), ("IVV", dates[1], 120.0, 120.0),
                          ("IVV", dates[2], 130.0, 130.0)])
        conn.execute("UPDATE assets SET spread_bps=0, adv_usd=NULL WHERE ticker='IVV'"); conn.commit()
        insert_account(conn, "S1")
        r1 = trading.execute_order(conn, "S1", "IVV", "BUY", 10, dates[0], note="first lot buy reason")
        r2 = trading.execute_order(conn, "S1", "IVV", "BUY", 10, dates[1], note="second lot buy reason")
        assert r1["success"] and r2["success"]
        r3 = trading.execute_order(conn, "S1", "IVV", "SELL", 15, dates[2], note="sell 15 shares for rebalance")
        assert r3["success"], r3
        # FIFO: 10 @100 + 5 @120 sold @130 -> 300 + 50 = 350
        assert abs(r3["realized_pnl"] - 350.0) < 1e-6, r3["realized_pnl"]
        trade = conn.execute("SELECT trade_pnl, realized_pnl FROM trades WHERE trade_id=?", (r3["trade_id"],)).fetchone()
        assert abs(trade["trade_pnl"] - 350.0) < 1e-6
        lots = conn.execute("SELECT remaining, cost_price FROM position_lots WHERE account_id='S1' AND ticker='IVV'").fetchall()
        assert len(lots) == 1 and abs(lots[0]["remaining"] - 5.0) < 1e-9 and abs(lots[0]["cost_price"] - 120.0) < 1e-9
        # short FIFO
        conn.execute("INSERT OR REPLACE INTO prices (ticker,date,close,adj_close) VALUES ('AGG','2026-01-02',50,50),('AGG','2026-01-05',45,45)")
        conn.execute("UPDATE assets SET spread_bps=0, adv_usd=NULL, allow_short=1 WHERE ticker='AGG'"); conn.commit()
        insert_account(conn, "S2")
        rs = trading.execute_order(conn, "S2", "AGG", "SHORT", 10, "2026-01-02", note="short bonds hedge reason")
        assert rs["success"], rs
        rc = trading.execute_order(conn, "S2", "AGG", "COVER", 4, "2026-01-05", note="cover part of short position")
        assert rc["success"], rc
        assert abs(rc["realized_pnl"] - (50 - 45) * 4) < 1e-6, rc["realized_pnl"]
    finally:
        conn.close()


def test_benchmark_and_experts_daily_close():
    conn = make_db()
    try:
        assets = [r["ticker"] for r in conn.execute("SELECT ticker FROM assets WHERE active=1").fetchall()]
        dates = [d.strftime("%Y-%m-%d") for d in pd.bdate_range(end="2026-12-24", periods=300)]
        add_prices(conn, assets, dates, {"IVV": 500.0, "IEFA": 80.0, "AGG": 100.0,
                                         "DBC": 25.0, "GLD": 250.0, "IYR": 90.0})
        conn.executemany("INSERT OR REPLACE INTO tbill_rates (date, yield_pct, daily_rf) VALUES (?,?,?)",
                         [(d, 4.0, 0.0001) for d in dates])
        conn.commit()
        insert_account(conn, "TA001", role="benchmark", strategy_type="equal_weight_7_classes")
        insert_account(conn, "S1", class_id="Class A", group_id=None)
        insert_account(conn, "S2", class_id="Class B", group_id=None)
        for aid in ["EXP_FACTOR", "EXP_STYLE", "EXP_ML", "EXP_MACRO", "EXP_EVENT", "EXP_TS"]:
            insert_account(conn, aid, role="virtual_expert", strategy_type=aid.replace("EXP_", "").lower() + "_expert", can_trade=0)
        # expert strategy types exact mapping
        conn.execute("UPDATE accounts SET strategy_type='time_series_expert' WHERE account_id='EXP_TS'")
        conn.execute("UPDATE accounts SET strategy_type='factor_expert' WHERE account_id='EXP_FACTOR'")
        conn.execute("UPDATE accounts SET strategy_type='style_expert' WHERE account_id='EXP_STYLE'")
        conn.execute("UPDATE accounts SET strategy_type='ml_expert' WHERE account_id='EXP_ML'")
        conn.execute("UPDATE accounts SET strategy_type='macro_expert' WHERE account_id='EXP_MACRO'")
        conn.execute("UPDATE accounts SET strategy_type='event_expert' WHERE account_id='EXP_EVENT'")
        conn.commit()

        w = virtual_strategies.benchmark_equal_weight_7(conn, dates[-1])
        assert set(w.keys()) == {"IVV", "IEFA", "AGG", "DBC", "GLD", "IYR"}, w
        assert abs(sum(w.values()) - 6.0 / 7.0) < 1e-9

        d1, d2 = dates[-2], dates[-1]
        # student trades with logs
        r = trading.execute_order(conn, "S1", "IVV", "BUY", 50, d1,
                                  trading_log="Initial US equity allocation based on positive momentum signal")
        assert r["success"], r
        r = trading.execute_order(conn, "S1", "IVV", "SELL", 20, d2,
                                  trading_log="Trim US equity exposure after strong run-up to lock in gains")
        assert r["success"], r

        res = trading.run_daily_close(conn, d1, orders=None)
        assert not res.get("skipped"), res
        assert "EXP_TS" in res["virtual_strategies"] or "error" not in res["virtual_strategies"]
        res2 = trading.run_daily_close(conn, d2)
        assert not res2.get("skipped"), res2
        # benchmark holds 6 representative ETFs + cash
        pos = {r["ticker"]: r["quantity"] for r in conn.execute(
            "SELECT ticker, quantity FROM positions_long WHERE account_id='TA001'").fetchall()}
        assert set(pos.keys()) == {"IVV", "IEFA", "AGG", "DBC", "GLD", "IYR"}, pos
        cw = analytics.daily_class_weights(conn, "TA001")
        assert len(cw) > 0
        classes = set(cw[cw["date"] == cw["date"].max()]["asset_class"])
        assert {"Cash / T-bill", "US Equity", "International Equity", "Fixed Income",
                "Commodities", "Gold", "Real Estate"}.issubset(classes), classes
        # experts produced snapshots; strategies that selected assets have trades
        n_exp_snap = conn.execute(
            "SELECT COUNT(*) FROM portfolio_daily WHERE account_id LIKE 'EXP_%'").fetchone()[0]
        assert n_exp_snap >= 6
        # metrics on TA001
        m = analytics.account_metrics(conn, "TA001")
        assert m["n_days"] == 2 and abs(m["total_return"] - (m["end_equity"] / 100000 - 1)) < 1e-9
        assert 0 <= m["trading_log_quality"] <= 1
        # student metrics and attribution
        ms = analytics.account_metrics(conn, "S1")
        assert ms["n_trades"] == 2
        assert ms["trading_log_quality"] > 0.5
        att, tot = analytics.attribution(conn, "S1")
        assert len(att) == 2
        assert "allocation" in tot and "selection" in tot and "interaction" in tot
        assert np.isfinite(tot["total"])
        # class/group phase 1: groups == classes
        summ = analytics.class_group_summary(conn, today="2026-12-24")
        assert not summ["phase2"]
        assert {c["name"] for c in summ["classes"]} == {"Class A", "Class B"}
        assert {g["name"] for g in summ["groups"]} == {"Class A", "Class B"}
        # phase 2 with explicit groups
        conn.execute("UPDATE accounts SET group_id='Group 1' WHERE account_id='S1'")
        conn.execute("UPDATE accounts SET group_id='Group 2' WHERE account_id='S2'")
        conn.commit()
        db.set_setting(conn, "group_phase_start_date", "2026-12-01")
        summ2 = analytics.class_group_summary(conn, today="2026-12-24")
        assert summ2["phase2"]
        assert {g["name"] for g in summ2["groups"]} == {"Group 1", "Group 2"}
        assert {c["name"] for c in summ2["classes"]} == {"Class A", "Class B"}
        # PDF report
        pdf = report_pdf.generate_report_pdf(conn, "S1")
        assert pdf[:5] == b"%PDF-" and len(pdf) > 5000
        pdf2 = report_pdf.generate_report_pdf(conn, "TA001")
        assert pdf2[:5] == b"%PDF-"
    finally:
        conn.close()


def test_indicators_and_news_parser():
    conn = make_db()
    try:
        dates = [d.strftime("%Y-%m-%d") for d in pd.bdate_range(end="2026-12-24", periods=300)]
        rows = []
        for j, d in enumerate(dates):
            px = 100.0 + j * 0.5
            rows.append(("IVV", d, px, px))
        conn.executemany("INSERT OR REPLACE INTO prices (ticker,date,close,adj_close) VALUES (?,?,?,?)", rows)
        conn.commit()
        ind = market_extras.asset_indicators(conn, "IVV")
        assert ind["latest_close"] == 100.0 + 299 * 0.5
        assert abs(ind["sma"] - (sum(100.0 + j * 0.5 for j in range(250, 300)) / 50)) < 1e-6
        assert abs(ind["lma"] - (sum(100.0 + j * 0.5 for j in range(100, 300)) / 200)) < 1e-6
        assert ind["return_3m"] > 0 and ind["return_6m"] > 0
        assert abs(ind["high_52w"] - ind["latest_close"]) < 1e-9
        assert ind["bid"] < ind["latest_close"] < ind["ask"]
        assert abs((ind["ask"] - ind["bid"]) / ind["latest_close"] * 10000 - ind["spread_bps"]) < 1e-6
        xml = """<?xml version="1.0"?><rss><channel>
            <item><title>Markets rise on inflation data</title><link>https://example.com/a</link>
            <pubDate>Mon, 21 Dec 2026 10:00:00 GMT</pubDate><source>TestWire</source></item>
            <item><title>第二名中文标题</title><link>https://example.com/b</link></item>
            </channel></rss>"""
        items = market_extras._parse_rss(xml, "Default")
        assert len(items) == 2 and items[0]["source"] == "TestWire"
        cleaned = market_extras._clean_news(items)
        assert len(cleaned) == 1 and cleaned[0]["title"] == "Markets rise on inflation data"
    finally:
        conn.close()


if __name__ == "__main__":
    test_friction_and_log(); print("PASS test_friction_and_log")
    test_fifo_pnl(); print("PASS test_fifo_pnl")
    test_benchmark_and_experts_daily_close(); print("PASS test_benchmark_and_experts_daily_close")
    test_indicators_and_news_parser(); print("PASS test_indicators_and_news_parser")
    print("ALL NEW FEATURE TESTS PASSED")
