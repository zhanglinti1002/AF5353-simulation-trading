"""AF5353 Simulation Trading — Streamlit web app (Step 5)."""

import io
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import pandas as pd
import streamlit as st

import config
import db
import init_db
import trading

st.set_page_config(page_title="AF5353 Simulation Trading", layout="wide")

# ---------------------------------------------------------------------------
# DB helpers
# ---------------------------------------------------------------------------
def get_conn():
    return db.get_connection()


def latest_price_date(conn):
    row = conn.execute("SELECT MAX(date) AS d FROM prices").fetchone()
    return row["d"] if row else None


def get_accounts(conn):
    return pd.read_sql_query(
        "SELECT account_id, display_name, role, account_type, initial_cash, cash, can_trade FROM accounts WHERE active=1 ORDER BY account_id",
        conn,
    )


def get_assets(conn):
    return pd.read_sql_query(
        "SELECT ticker, name, asset_type, category, country_or_sector, allow_long, allow_short FROM assets WHERE active=1 ORDER BY ticker",
        conn,
    )


def get_latest_snapshot_date(conn, account_id=None):
    if account_id:
        row = conn.execute(
            "SELECT MAX(date) AS d FROM portfolio_daily WHERE account_id=?", (account_id,)
        ).fetchone()
    else:
        row = conn.execute("SELECT MAX(date) AS d FROM portfolio_daily").fetchone()
    return row["d"] if row else None


def get_portfolio(conn, account_id, date=None):
    """Return (summary dict, holdings DataFrame) for snapshot date (latest if None).

    If no portfolio_daily snapshot exists, compute a live view from positions & latest prices.
    """
    if date is None:
        row = conn.execute(
            "SELECT * FROM portfolio_daily WHERE account_id=? ORDER BY date DESC LIMIT 1",
            (account_id,),
        ).fetchone()
    else:
        row = conn.execute(
            "SELECT * FROM portfolio_daily WHERE account_id=? AND date=?",
            (account_id, str(date)),
        ).fetchone()

    if row is not None:
        row = dict(row)
        holdings = pd.read_sql_query(
            """SELECT h.ticker, a.name, a.asset_type, h.side, h.quantity, h.close_price,
                      h.market_value, h.weight, h.avg_cost, h.unrealized_pnl,
                      h.unrealized_pnl_pct, h.daily_pnl
               FROM portfolio_daily_holdings h
               LEFT JOIN assets a ON h.ticker = a.ticker
               WHERE h.account_id=? AND h.date=?
               ORDER BY h.side, h.market_value DESC""",
            conn,
            params=(account_id, row["date"]),
        )
        return row, holdings

    # ---- live fallback (no snapshot yet) ----
    acc = db.get_account(conn, account_id)
    if acc is None:
        return {}, pd.DataFrame()
    latest = latest_price_date(conn)
    longs = conn.execute(
        "SELECT ticker, quantity, avg_cost FROM positions_long WHERE account_id=?", (account_id,)
    ).fetchall()
    shorts = conn.execute(
        "SELECT ticker, quantity, entry_price, collateral FROM positions_short WHERE account_id=?",
        (account_id,),
    ).fetchall()
    assets_df = get_assets(conn).set_index("ticker")
    rows = []
    long_mv = short_mv = 0.0
    tickers = set()
    for p in longs:
        t = p["ticker"]
        px = trading.get_latest_close(conn, t, latest) if latest else None
        px = px if px is not None else float(p["avg_cost"])
        qty = float(p["quantity"])
        mv = qty * px
        long_mv += mv
        tickers.add(t)
        upnl = (px - p["avg_cost"]) * qty
        rows.append({
            "ticker": t, "name": assets_df.loc[t, "name"] if t in assets_df.index else "",
            "asset_type": assets_df.loc[t, "asset_type"] if t in assets_df.index else "",
            "side": "LONG", "quantity": qty, "close_price": px, "market_value": mv,
            "signed_value": mv, "avg_cost": float(p["avg_cost"]),
            "unrealized_pnl": upnl,
            "unrealized_pnl_pct": upnl / (p["avg_cost"] * qty) if p["avg_cost"] * qty else None,
            "daily_pnl": None,
        })
    for p in shorts:
        t = p["ticker"]
        px = trading.get_latest_close(conn, t, latest) if latest else None
        px = px if px is not None else float(p["entry_price"])
        qty = float(p["quantity"])
        mv = qty * px
        short_mv += mv
        tickers.add(t)
        upnl = (p["entry_price"] - px) * qty
        rows.append({
            "ticker": t, "name": assets_df.loc[t, "name"] if t in assets_df.index else "",
            "asset_type": assets_df.loc[t, "asset_type"] if t in assets_df.index else "",
            "side": "SHORT", "quantity": qty, "close_price": px, "market_value": mv,
            "signed_value": -mv, "avg_cost": float(p["entry_price"]),
            "unrealized_pnl": upnl,
            "unrealized_pnl_pct": upnl / (p["entry_price"] * qty) if p["entry_price"] * qty else None,
            "daily_pnl": None,
        })
    cash = float(acc["cash"])
    equity = cash + long_mv - short_mv
    holdings = pd.DataFrame(rows)
    if len(holdings):
        holdings["weight"] = holdings["signed_value"] / equity if equity else 0.0
        holdings = holdings.drop(columns=["signed_value"])
        holdings = holdings[["ticker", "name", "asset_type", "side", "quantity", "close_price",
                             "market_value", "weight", "avg_cost", "unrealized_pnl",
                             "unrealized_pnl_pct", "daily_pnl"]]
    summary = {
        "account_id": account_id, "date": f"live ({latest})" if latest else "live",
        "cash": cash, "risk_free_balance": cash, "long_mv": long_mv, "short_mv": short_mv,
        "short_collateral": sum(float(s["collateral"] or 0) for s in shorts),
        "equity": equity, "daily_pnl": equity - float(acc["initial_cash"]),
        "total_return": equity / float(acc["initial_cash"]) - 1.0 if acc["initial_cash"] else None,
        "num_assets": len(tickers), "num_long_positions": len(longs),
        "num_short_positions": len(shorts), "margin_call": 0, "forced_cover": 0,
    }
    return summary, holdings


def build_daily_balance_excel(conn, account_id):
    """Build an Excel workbook (bytes) with Daily_Balance and Daily_Holdings sheets."""
    bal = pd.read_sql_query(
        """SELECT date, cash, risk_free_balance, long_mv, short_mv, short_collateral,
                  equity, daily_pnl, total_return, num_assets, num_long_positions,
                  num_short_positions, margin_call, forced_cover
           FROM portfolio_daily WHERE account_id=? ORDER BY date""",
        conn, params=(account_id,),
    )
    bal.columns = [
        "Date", "Cash_Tbill", "Risk_Free_Balance", "Long_Market_Value",
        "Short_Market_Value", "Short_Collateral", "Total_Equity", "Daily_PnL",
        "Total_Return", "Num_Assets", "Num_Long_Positions", "Num_Short_Positions",
        "Margin_Call", "Forced_Cover",
    ]
    hold = pd.read_sql_query(
        """SELECT h.date, h.ticker, a.name, a.asset_type, h.side, h.quantity,
                  h.close_price, h.market_value, h.weight, h.avg_cost,
                  h.unrealized_pnl, h.unrealized_pnl_pct, h.daily_pnl
           FROM portfolio_daily_holdings h
           LEFT JOIN assets a ON h.ticker = a.ticker
           WHERE h.account_id=? ORDER BY h.date, h.side, h.ticker""",
        conn, params=(account_id,),
    )
    hold.columns = [
        "Date", "Ticker", "Name", "Asset_Type", "Side", "Quantity", "Close_Price",
        "Market_Value", "Weight", "Avg_Cost", "Unrealized_PnL",
        "Unrealized_PnL_Pct", "Daily_PnL",
    ]
    bio = io.BytesIO()
    with pd.ExcelWriter(bio, engine="openpyxl") as writer:
        bal.to_excel(writer, sheet_name="Daily_Balance", index=False)
        hold.to_excel(writer, sheet_name="Daily_Holdings", index=False)
    return bio.getvalue()


def get_trades(conn, account_id=None):
    q = """SELECT t.trade_id, t.account_id, t.date, t.ticker, a.name, t.side,
                  t.quantity, t.price, t.amount, t.fee, t.realized_pnl, t.forced, t.note
           FROM trades t LEFT JOIN assets a ON t.ticker = a.ticker"""
    if account_id:
        return pd.read_sql_query(q + " WHERE t.account_id=? ORDER BY t.trade_id DESC", conn, params=(account_id,))
    return pd.read_sql_query(q + " ORDER BY t.trade_id DESC", conn)


def get_leaderboard(conn):
    accounts = get_accounts(conn)
    rows = []
    for _, a in accounts.iterrows():
        acc_id = a["account_id"]
        snap = conn.execute(
            "SELECT * FROM portfolio_daily WHERE account_id=? ORDER BY date DESC LIMIT 1", (acc_id,)
        ).fetchone()
        if snap:
            equity = float(snap["equity"])
            ret = float(snap["total_return"]) if snap["total_return"] is not None else None
            date = snap["date"]
        else:
            equity = float(a["cash"])
            ret = 0.0
            date = "initial"
        rows.append({
            "account_id": acc_id, "display_name": a["display_name"], "role": a["role"],
            "account_type": a["account_type"], "as_of": date, "equity": equity,
            "total_return": ret, "can_trade": a["can_trade"],
        })
    return pd.DataFrame(rows)


def show_portfolio(summary, holdings, title="Portfolio"):
    st.subheader(title)
    if not summary:
        st.info("No portfolio data.")
        return
    st.caption(f"As of: {summary.get('date')}")
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Total Equity", f"${summary.get('equity', 0):,.2f}")
    c2.metric("Cash / T-bill", f"${summary.get('cash', 0):,.2f}")
    c3.metric("Long MV", f"${summary.get('long_mv', 0):,.2f}")
    c4.metric("Short MV", f"${summary.get('short_mv', 0):,.2f}")
    c5, c6, c7, c8 = st.columns(4)
    ret = summary.get("total_return")
    c5.metric("Total Return", f"{(ret * 100):.2f}%" if ret is not None else "n/a")
    c6.metric("Daily P&L", f"${summary.get('daily_pnl') or 0:,.2f}")
    c7.metric("Number of Assets", f"{int(summary.get('num_assets') or 0)}")
    c8.metric("Positions (L / S)", f"{int(summary.get('num_long_positions') or 0)} / {int(summary.get('num_short_positions') or 0)}")
    st.write("**Holdings by asset**")
    if holdings is None or len(holdings) == 0:
        st.info("No positions yet.")
    else:
        disp = holdings.copy()
        for c in ["close_price", "market_value", "weight", "avg_cost", "unrealized_pnl", "unrealized_pnl_pct", "daily_pnl"]:
            if c in disp.columns:
                disp[c] = pd.to_numeric(disp[c], errors="coerce").round(4)
        if "weight" in disp.columns:
            disp["weight_pct"] = (disp["weight"] * 100).round(2)
        st.dataframe(disp, use_container_width=True, hide_index=True)


# ---------------------------------------------------------------------------
# Login
# ---------------------------------------------------------------------------
if "account_id" not in st.session_state:
    st.title("AF5353 Simulation Trading")
    st.caption("Student virtual trading platform — login with your account ID and password")
    with st.form("login_form"):
        acc_input = st.text_input("Account ID (e.g. S001 / T001)")
        pw_input = st.text_input("Password", type="password")
        submitted = st.form_submit_button("Login")
    if submitted:
        conn = get_conn()
        row = conn.execute("SELECT * FROM accounts WHERE account_id=?", (acc_input.strip(),)).fetchone()
        conn.close()
        if row is None or not row["password_hash"] or not init_db.verify_password(pw_input, row["password_hash"]):
            st.error("Invalid account ID or password.")
        elif not row["active"]:
            st.error("Account is inactive.")
        else:
            st.session_state["account_id"] = row["account_id"]
            st.session_state["display_name"] = row["display_name"]
            st.session_state["role"] = row["role"]
            st.rerun()
    st.stop()

account_id = st.session_state["account_id"]
conn = get_conn()
acc = db.get_account(conn, account_id)

# ---------------------------------------------------------------------------
# Sidebar navigation
# ---------------------------------------------------------------------------
st.sidebar.title("AF5353 Trading")
st.sidebar.write(f"**{acc['display_name']}**")
st.sidebar.write(f"ID: `{acc['account_id']}` | Role: `{acc['role']}`")
if st.sidebar.button("Logout"):
    st.session_state.clear()
    conn.close()
    st.rerun()

pages = ["Dashboard", "History", "Leaderboard"]
if acc["can_trade"] == 1:
    pages.insert(1, "Trade")
if acc["role"] == "admin":
    pages.append("Admin")

page = st.sidebar.radio("Navigation", pages)

st.title(f"{acc['display_name']} — {page}")

# ---------------------------------------------------------------------------
# Dashboard
# ---------------------------------------------------------------------------
if page == "Dashboard":
    summary, holdings = get_portfolio(conn, account_id)
    show_portfolio(summary, holdings, title="Current Portfolio")
    if summary.get("margin_call"):
        st.warning("Margin call / forced cover occurred on this date.")
    st.subheader("Download my daily account balance")
    st.caption("Excel file contains Daily_Balance (each day's cash, long/short value, total equity, P&L) and Daily_Holdings (per-asset positions/weights/P&L).")
    excel_bytes = build_daily_balance_excel(conn, account_id)
    st.download_button(
        "Download daily balance Excel",
        data=excel_bytes,
        file_name=f"daily_balance_{account_id}.xlsx",
        mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        key="download_daily_balance",
    )

# ---------------------------------------------------------------------------
# Trade
# ---------------------------------------------------------------------------
elif page == "Trade":
    if acc["can_trade"] != 1:
        st.error("This account can only view the portfolio (trading disabled).")
    else:
        assets = get_assets(conn)
        latest_date = latest_price_date(conn)
        is_test_account = acc["role"] == "test_student"
        if is_test_account:
            min_date = conn.execute("SELECT MIN(date) AS d FROM prices").fetchone()["d"]
            st.caption("TEST STUDENT ACCOUNT: historical trading enabled (backdated orders at historical closing prices).")
            selected_date = st.date_input(
                "Historical trade date",
                value=pd.to_datetime(latest_date).date(),
                min_value=pd.to_datetime(min_date).date(),
                max_value=pd.to_datetime(latest_date).date(),
            )
            trade_date = selected_date.strftime("%Y-%m-%d")
            st.caption(f"Trade date selected: {trade_date}")
        else:
            trade_date = latest_date
            st.caption(f"Daily closing-price trading | latest price date: {latest_date}")
        cash_now = float(db.get_account(conn, account_id)["cash"])
        st.info(f"Available cash / T-bill balance: ${cash_now:,.2f}")

        option_labels = []
        for _, a in assets.iterrows():
            flags = []
            if a["allow_long"]:
                flags.append("LONG")
            if a["allow_short"]:
                flags.append("SHORT")
            option_labels.append(f"{a['ticker']} — {a['name']} ({'/'.join(flags)})")
        choice = st.selectbox("Asset", option_labels)
        ticker = choice.split(" — ")[0]
        asset_row = assets[assets["ticker"] == ticker].iloc[0]
        price = trading.get_exact_close(conn, ticker, trade_date) if trade_date else None
        if price is None:
            price = trading.get_latest_close(conn, ticker, trade_date) if trade_date else None
            if price is not None and is_test_account:
                st.warning(f"No exact closing price on {trade_date}; showing latest close before date: ${price:,.2f}")
        st.write(f"Close price ({trade_date}): **${price:,.2f}**" if price is not None else "No price available")

        side = st.selectbox("Side", ["BUY", "SELL", "SHORT", "COVER"])
        qty = st.number_input("Quantity (shares)", min_value=1, step=1, value=1)
        est = (price * qty) if price is not None else None
        if est is not None:
            st.write(f"Estimated amount at close: **${est:,.2f}**")
        if st.button("Submit trade (at closing price)"):
            if trade_date is None:
                st.error("No price data available.")
            else:
                res = trading.execute_order(conn, account_id, ticker, side, int(qty), trade_date)
                if res.get("success"):
                    if is_test_account:
                        # generate/refresh portfolio snapshot for that historical date
                        trading.snapshot_account(conn, account_id, trade_date)
                    else:
                        has_snap = conn.execute(
                            "SELECT COUNT(*) FROM portfolio_daily WHERE account_id=? AND date=?",
                            (account_id, trade_date),
                        ).fetchone()[0]
                        if has_snap:
                            trading.snapshot_account(conn, account_id, trade_date)
                    st.success(f"{side} {qty} {ticker} executed at ${res['price']:,.2f} on {trade_date}.")
                    st.rerun()
                else:
                    st.error(f"Rejected: {res.get('reject_reason')}")

        st.write("**Current positions (live)**")
        _, holdings = get_portfolio(conn, account_id)
        st.dataframe(holdings, use_container_width=True, hide_index=True)

# ---------------------------------------------------------------------------
# History
# ---------------------------------------------------------------------------
elif page == "History":
    trades = get_trades(conn, account_id)
    st.write("**My trades**")
    if len(trades) == 0:
        st.info("No trades yet.")
    else:
        st.dataframe(trades, use_container_width=True, hide_index=True)

# ---------------------------------------------------------------------------
# Leaderboard
# ---------------------------------------------------------------------------
elif page == "Leaderboard":
    lb = get_leaderboard(conn)
    students = lb[lb["role"] == "student"].sort_values("equity", ascending=False).copy()
    refs = lb[~lb["role"].isin(["student", "test_student"])].sort_values("equity", ascending=False).copy()
    for df in (students, refs):
        if len(df):
            df["return_pct"] = (pd.to_numeric(df["total_return"], errors="coerce") * 100).round(2)
            df["equity"] = pd.to_numeric(df["equity"], errors="coerce").round(2)
    st.subheader("Student Leaderboard")
    if len(students) == 0:
        st.info("No students.")
    else:
        st.dataframe(students[["account_id", "display_name", "as_of", "equity", "return_pct"]], use_container_width=True, hide_index=True)
    st.subheader("Reference Accounts (Teacher / TA / Virtual Experts / AI)")
    if len(refs) == 0:
        st.info("No reference accounts.")
    else:
        st.dataframe(refs[["account_id", "display_name", "role", "account_type", "as_of", "equity", "return_pct"]], use_container_width=True, hide_index=True)

# ---------------------------------------------------------------------------
# Admin
# ---------------------------------------------------------------------------
elif page == "Admin":
    st.subheader("Admin / Teacher Panel")
    tabs = st.tabs(["Accounts", "Student Portfolio", "By Asset", "Margin Events", "Daily Close", "Export"])

    with tabs[0]:
        accounts = get_accounts(conn)
        latest_snaps = get_leaderboard(conn)
        st.dataframe(latest_snaps, use_container_width=True, hide_index=True)

    with tabs[1]:
        accounts = get_accounts(conn)
        acc_choice = st.selectbox("Select account", accounts["account_id"].tolist(),
                                  format_func=lambda x: f"{x} — {accounts.loc[accounts.account_id==x,'display_name'].iloc[0]}")
        dates = [r["date"] for r in conn.execute(
            "SELECT DISTINCT date FROM portfolio_daily WHERE account_id=? ORDER BY date DESC", (acc_choice,)
        ).fetchall()]
        date_choice = st.selectbox("Date", dates) if dates else None
        summary, holdings = get_portfolio(conn, acc_choice, date_choice)
        show_portfolio(summary, holdings, title=f"{acc_choice} Portfolio ({date_choice or 'latest/live'})")
        st.download_button(
            "Download this account's daily balance Excel",
            data=build_daily_balance_excel(conn, acc_choice),
            file_name=f"daily_balance_{acc_choice}.xlsx",
            mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            key="admin_download_daily_balance",
        )

    with tabs[2]:
        dates = [r["date"] for r in conn.execute(
            "SELECT DISTINCT date FROM portfolio_daily_holdings ORDER BY date DESC"
        ).fetchall()]
        if not dates:
            st.info("No daily holdings snapshots yet.")
        else:
            d = st.selectbox("Snapshot date", dates)
            by_asset = pd.read_sql_query(
                """SELECT ticker, side, COUNT(DISTINCT account_id) AS n_accounts,
                          SUM(quantity) AS total_quantity,
                          SUM(market_value) AS total_market_value
                   FROM portfolio_daily_holdings WHERE date=?
                   GROUP BY ticker, side ORDER BY total_market_value DESC""",
                conn, params=(d,),
            )
            st.dataframe(by_asset, use_container_width=True, hide_index=True)

    with tabs[3]:
        me = pd.read_sql_query("SELECT * FROM margin_events ORDER BY event_id DESC", conn)
        if len(me) == 0:
            st.info("No margin events.")
        else:
            st.dataframe(me, use_container_width=True, hide_index=True)

    with tabs[4]:
        default_date = latest_price_date(conn)
        date_str = st.text_input("Date to process (YYYY-MM-DD)", value=default_date or "")
        st.caption("Runs corporate actions, benchmark init, T-bill accrual, margin checks, and portfolio snapshots.")
        if st.button("Run daily close"):
            try:
                res = trading.run_daily_close(conn, date_str)
                if res.get("skipped"):
                    st.info(f"Skipped: {res['reason']}")
                else:
                    st.success(f"Daily close complete for {date_str}")
                    st.json({
                        "corporate_actions": res["corporate_actions"],
                        "benchmark_init": len(res["benchmark_init"]),
                        "daily_rf": res["daily_rf"],
                        "margin_events": len(res["margin_events"]),
                        "snapshots": len(res["snapshots"]),
                    })
            except Exception as e:
                st.error(f"Error: {type(e).__name__}: {e}")

    with tabs[5]:
        trades_all = get_trades(conn)
        st.write("**All trades**")
        st.dataframe(trades_all, use_container_width=True, hide_index=True)
        st.download_button("Download trades CSV", trades_all.to_csv(index=False).encode("utf-8"),
                           file_name="trades.csv", mime="text/csv")
        snaps = pd.read_sql_query("SELECT * FROM portfolio_daily ORDER BY date DESC, account_id", conn)
        st.download_button("Download portfolio_daily CSV", snaps.to_csv(index=False).encode("utf-8"),
                           file_name="portfolio_daily.csv", mime="text/csv")

conn.close()
