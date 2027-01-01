"""Tests for group trading approval workflow and teacher class/group report."""

import sys
import tempfile
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import config
import db
import init_db
import trading
import replay_engine
import group_trading
import report_pdf
import activity_tracking
import market_extras


def make_db():
    conn = db.get_connection(Path(tempfile.mkdtemp()) / "g.db")
    db.create_schema(conn)
    db.sync_assets_from_csv(conn)
    return conn


def add_price(conn, ticker, d, px):
    conn.execute(
        "INSERT OR REPLACE INTO prices (ticker,date,open,high,low,close,adj_close,volume) VALUES (?,?,?,?,?,?,?,?)",
        (ticker, d, px, px, px, px, px, 1000))
    conn.commit()


def add_acc(conn, aid, group_id="Group 1", class_id="Class A", role="student"):
    conn.execute(
        """INSERT INTO accounts (account_id, display_name, email, password_hash, role, account_type,
           initial_cash, cash, can_trade, strategy_type, active, class_id, group_id)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (aid, aid, f"{aid}@test.local", init_db.hash_password(config.DEFAULT_PASSWORD), role, role,
         100000, 100000, 1, "manual", 1, class_id, group_id))
    conn.commit()


def test_group_trading_workflow():
    conn = make_db()
    try:
        add_price(conn, "IVV", "2025-01-02", 100.0)
        add_price(conn, "IVV", "2025-01-03", 101.0)
        conn.execute("UPDATE assets SET spread_bps=10, adv_usd=1000000 WHERE ticker='IVV'"); conn.commit()
        conn.execute("INSERT OR REPLACE INTO tbill_rates (date,yield_pct,daily_rf) VALUES ('2025-01-02',0,0),('2025-01-03',0,0)")
        conn.commit()
        # group of 3 students
        for aid, g in [("S1", "Group 1"), ("S2", "Group 1"), ("S3", "Group 1"), ("S4", "Group 2")]:
            add_acc(conn, aid, group_id=g)
        # inactive initially
        assert not group_trading.is_active(conn)
        r = group_trading.submit_pending_order(conn, "S1", "IVV", "BUY", 10, "Initial IVV exposure via group order")
        assert not r.get("success") and "not active" in (r.get("error") or "")

        res = group_trading.start_group_trading(conn, "T001")
        assert res["success"] and group_trading.is_active(conn)
        assert db.get_setting(conn, "group_phase_start_date") == date.today().isoformat()

        n, eligible, required = group_trading.required_approvals_for_group(conn, "Group 1")
        assert (n, eligible, required) == (3, 2, 2), (n, eligible, required)
        # group of 2 -> 1 approval
        add_acc(conn, "S5", group_id="Group 2")
        assert group_trading.required_approvals_for_group(conn, "Group 2")[2] == 1

        # insufficient trading log rejected
        bad = group_trading.submit_pending_order(conn, "S1", "IVV", "BUY", 10, "too short")
        assert not bad.get("success")

        # submit O1: S1 buys 10 IVV at latest (2025-01-03) close 101 + spread/impact frozen
        sub = group_trading.submit_pending_order(
            conn, "S1", "IVV", "BUY", 10, "Initial IVV exposure via group order")
        assert sub["success"], sub
        pid = sub["pending_order_id"]
        frozen_price = sub["price"]
        assert sub["order_date"] == "2025-01-03"
        assert sub["required_approvals"] == 2 and sub["eligible_voters"] == 2
        # not executed yet
        assert trading._get_long(conn, "S1", "IVV") is None
        assert abs(float(db.get_account(conn, "S1")["cash"]) - 100000.0) < 1e-6

        # price moves after submit (new latest price date)
        add_price(conn, "IVV", "2025-01-06", 150.0)
        # own vote forbidden
        assert not group_trading.cast_vote(conn, pid, "S1", "approve")["success"]
        # outsider forbidden
        assert not group_trading.cast_vote(conn, pid, "S4", "approve")["success"]
        # reject requires reason
        rn = group_trading.cast_vote(conn, pid, "S2", "reject", "")
        assert not rn.get("success") and "reason" in (rn.get("error") or "").lower()
        # S2 approves (1/2) -> still pending, no position
        r2 = group_trading.cast_vote(conn, pid, "S2", "approve", "Looks reasonable")
        assert r2["success"] and r2["status"] == "pending", r2
        assert trading._get_long(conn, "S1", "IVV") is None
        # duplicate vote forbidden
        assert not group_trading.cast_vote(conn, pid, "S2", "approve")["success"]
        # S3 approves (2/2) -> executed at frozen price (NOT current 150)
        r3 = group_trading.cast_vote(conn, pid, "S3", "approve", "OK")
        assert r3["success"] and r3["status"] == "executed", r3
        pos = trading._get_long(conn, "S1", "IVV")
        assert pos is not None and float(pos["quantity"]) == 10.0
        tr = conn.execute("SELECT * FROM trades WHERE trade_id=?", (r3["trade"]["trade_id"],)).fetchone()
        assert abs(float(tr["price"]) - frozen_price) < 1e-9, (tr["price"], frozen_price)
        assert str(tr["date"]) == "2025-01-06"
        assert tr["trading_log"] == "Initial IVV exposure via group order"
        assert abs(float(db.get_account(conn, "S1")["cash"]) - (100000.0 - frozen_price * 10)) < 1e-6
        row = conn.execute("SELECT status, exec_trade_id, exec_date FROM pending_orders WHERE pending_order_id=?", (pid,)).fetchone()
        assert row["status"] == "executed" and row["exec_trade_id"] == r3["trade"]["trade_id"]

        # O2: S2 buys, S1 rejects with reason -> impossible to reach 2 approvals -> rejected
        sub2 = group_trading.submit_pending_order(conn, "S2", "IVV", "BUY", 5, "Adding IVV to group portfolio")
        assert sub2["success"], sub2
        pid2 = sub2["pending_order_id"]
        rej = group_trading.cast_vote(conn, pid2, "S1", "reject", "Too much equity exposure already")
        assert rej["success"] and rej["status"] == "rejected", rej
        assert trading._get_long(conn, "S2", "IVV") is None
        st2 = conn.execute("SELECT status, rejections_count FROM pending_orders WHERE pending_order_id=?", (pid2,)).fetchone()
        assert st2["status"] == "rejected" and st2["rejections_count"] == 1

        # O3: S1 submits then cancels
        sub3 = group_trading.submit_pending_order(conn, "S1", "IVV", "BUY", 2, "Temporary order to be cancelled")
        assert sub3["success"]
        c = group_trading.cancel_pending_order(conn, sub3["pending_order_id"], "S1", "Changed my mind")
        assert c["success"]
        assert conn.execute("SELECT status FROM pending_orders WHERE pending_order_id=?", (sub3["pending_order_id"],)).fetchone()["status"] == "cancelled"
        # other student cannot cancel S1's order; irrelevant now; check vote on cancelled fails
        assert not group_trading.cast_vote(conn, sub3["pending_order_id"], "S2", "approve")["success"]

        # group of two: single other approval suffices
        sub4 = group_trading.submit_pending_order(conn, "S4", "IVV", "BUY", 1, "Small test order in group two")
        assert sub4["success"], sub4
        v = group_trading.cast_vote(conn, sub4["pending_order_id"], "S5", "approve", "OK")
        assert v["success"] and v["status"] == "executed", v
        assert trading._get_long(conn, "S4", "IVV") is not None

        # teacher report generation works after creating snapshots/history
        for aid in ["S1", "S2", "S3", "S4", "S5"]:
            replay_engine.replay_account_history(conn, aid)
        pdf = report_pdf.generate_class_group_report_pdf(conn)
        assert pdf[:5] == b"%PDF-" and len(pdf) > 5000

        # stop group trading -> direct mode restored
        group_trading.stop_group_trading(conn, "T001")
        assert not group_trading.is_active(conn)
        assert not group_trading.submit_pending_order(conn, "S1", "IVV", "BUY", 1, "Order after stop mode")["success"]
    finally:
        conn.close()


def test_activity_tracking_and_google_ai_url():
    conn = make_db()
    try:
        add_acc(conn, "S1", group_id="G1")
        add_acc(conn, "S2", group_id="G1")
        s1 = activity_tracking.start_session(conn, "S1")
        assert s1
        activity_tracking.touch_session(conn, s1)
        df = activity_tracking.student_activity_summary(conn)
        row = df[df["Student ID"] == "S1"].iloc[0]
        assert row["Last Login"] != "Never"
        assert row["Sessions"] == 1
        assert row["Online Now"] == "Yes"
        row2 = df[df["Student ID"] == "S2"].iloc[0]
        assert row2["Last Login"] == "Never" and row2["Online Now"] == "No"
        activity_tracking.end_session(conn, s1)
        df2 = activity_tracking.student_activity_summary(conn)
        row = df2[df2["Student ID"] == "S1"].iloc[0]
        assert row["Online Now"] == "No"
        assert row["Total Online (seconds)"] >= 0
        rec = activity_tracking.recent_sessions(conn)
        assert len(rec) == 1 and rec[0]["logout_at"]
        # Google AI search URL (AI Mode udm=50, no Gemini app)
        url = market_extras.google_ai_search_url("Fed cuts rates", "Inflation cooled in December.")
        assert "google.com/search?" in url and "udm=50" in url and "Fed+cuts+rates" in url
        assert "gemini.google.com" not in url
    finally:
        conn.close()


if __name__ == "__main__":
    test_group_trading_workflow()
    print("PASS test_group_trading_workflow")
    test_activity_tracking_and_google_ai_url()
    print("PASS test_activity_tracking_and_google_ai_url")
    print("ALL GROUP TRADING TESTS PASSED")
