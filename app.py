"""AF5353 Simulation Trading — Streamlit web app."""

import io
import json
import sys
from datetime import date, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import numpy as np
import pandas as pd
import streamlit as st

import config
import db
import init_db
import trading
import analytics
import market_extras
import report_pdf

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
        """SELECT account_id, display_name, role, account_type, initial_cash, cash,
                  can_trade, strategy_type, class_id, group_id, active
           FROM accounts WHERE active=1 ORDER BY account_id""",
        conn,
    )


def get_assets(conn):
    return pd.read_sql_query(
        """SELECT ticker, name, asset_type, category, country_or_sector, allow_long,
                  allow_short, asset_class, sector, style, spread_bps, liquidity_tier,
                  adv_usd, benchmark_included, benchmark_class
           FROM assets WHERE active=1 ORDER BY ticker""",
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
    """Return (summary dict, holdings DataFrame) for snapshot date (latest if None)."""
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
        row = db._rowdict(row)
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
    """Build an Excel workbook (bytes) with Daily_Balance, Daily_Holdings, Class_Weights."""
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
    cw = analytics.daily_class_weights(conn, account_id)
    if len(cw):
        cw = cw.rename(columns={
            "date": "Date", "asset_class": "Asset_Class", "signed_value": "Net_Value",
            "weight": "Net_Weight", "long_mv": "Long_MV", "short_mv": "Short_MV",
            "daily_pnl": "Daily_PnL",
        })
    bio = io.BytesIO()
    with pd.ExcelWriter(bio, engine="openpyxl") as writer:
        bal.to_excel(writer, sheet_name="Daily_Balance", index=False)
        hold.to_excel(writer, sheet_name="Daily_Holdings", index=False)
        if len(cw):
            cw.to_excel(writer, sheet_name="Class_Weights", index=False)
    return bio.getvalue()


def get_trades(conn, account_id=None):
    q = """SELECT t.trade_id, t.account_id, t.date, t.ticker, a.name, t.side,
                  t.quantity, t.price, t.reference_price, t.spread_cost, t.impact_cost,
                  t.slippage_bps, t.amount, t.fee, t.realized_pnl, t.trade_pnl,
                  t.forced, t.trading_log, t.note
           FROM trades t LEFT JOIN assets a ON t.ticker = a.ticker"""
    if account_id:
        return pd.read_sql_query(q + " WHERE t.account_id=? ORDER BY t.trade_id DESC", conn, params=(account_id,))
    return pd.read_sql_query(q + " ORDER BY t.trade_id DESC", conn)


def get_leaderboard(conn):
    accounts = get_accounts(conn)
    rows = []
    for _, a in accounts.iterrows():
        acc_id = a["account_id"]
        m = analytics.account_metrics(conn, acc_id)
        rows.append({
            "account_id": acc_id, "display_name": a["display_name"], "role": a["role"],
            "account_type": a["account_type"], "class_id": a.get("class_id"),
            "group_id": a.get("group_id"), "strategy_type": a.get("strategy_type"),
            "as_of": get_latest_snapshot_date(conn, acc_id) or "initial",
            "equity": m["end_equity"], "total_return": m["total_return"],
            "benchmark_return": m["benchmark_return"], "excess_return": m["excess_return"],
            "sharpe": m["sharpe"], "max_drawdown": m["max_drawdown"],
            "alpha": m["alpha"], "composite_score": m["composite_score"],
            "trading_log_quality": m["trading_log_quality"], "n_trades": m["n_trades"],
            "can_trade": a["can_trade"],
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


def _pct(x, d=2):
    try:
        if x is None or pd.isna(x):
            return "n/a"
        return f"{float(x) * 100:,.{d}f}%"
    except Exception:
        return "n/a"


def _money(x):
    try:
        if x is None or pd.isna(x):
            return "n/a"
        return f"${float(x):,.2f}"
    except Exception:
        return "n/a"


def get_composite_for(conn, account_id, role="student"):
    if role == "student":
        allm = analytics.all_student_metrics(conn)
    else:
        ids = [r["account_id"] for r in conn.execute(
            "SELECT account_id FROM accounts WHERE active=1 AND role IN ('virtual_expert','virtual_ai','benchmark')"
        ).fetchall()]
        allm = [analytics.account_metrics(conn, i) for i in ids]
        allm = [m for m in allm if m]
    m = analytics.account_metrics(conn, account_id)
    if m is None:
        return None, []
    for x in allm:
        x["composite_score"] = analytics.composite_score(x, allm)
    mm = next((x for x in allm if x["account_id"] == account_id), m)
    return mm, allm


def show_metrics_cards(conn, m, role):
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Total Return", _pct(m.get("total_return")))
    c2.metric("Benchmark Return", _pct(m.get("benchmark_return")),
              delta=_pct(m.get("excess_return")))
    c3.metric("Excess Return", _pct(m.get("excess_return")))
    c4.metric("Ending Equity", _money(m.get("end_equity")))
    c5, c6, c7, c8 = st.columns(4)
    c5.metric("Sharpe Ratio", f"{float(m.get('sharpe') or 0):.3f}")
    c6.metric("Max Drawdown", _pct(m.get("max_drawdown")))
    c7.metric("Alpha (ann.)", _pct(m.get("alpha")))
    c8.metric("Beta", f"{float(m.get('beta') or 0):.3f}")
    c9, c10, c11, c12 = st.columns(4)
    c9.metric("Annualized Volatility", _pct(m.get("annualized_vol")))
    c10.metric("Tracking Error", _pct(m.get("tracking_error")))
    c11.metric("Information Ratio", f"{float(m.get('information_ratio') or 0):.3f}")
    c12.metric("Alpha p-value", "n/a" if m.get("alpha_pvalue") is None else f"{float(m['alpha_pvalue']):.4f}")
    c13, c14, c15, c16 = st.columns(4)
    c13.metric("Trades", f"{int(m.get('n_trades') or 0)}")
    c14.metric("Win Rate (closed)", _pct(m.get("win_rate"), 1))
    c15.metric("Trading Log Quality", f"{float(m.get('trading_log_quality') or 0):.2f} / 1.00")
    c16.metric("Composite Score", f"{float(m.get('composite_score') or 0):.1f}" if role == "student" else "n/a")


def show_equity_chart(conn, account_id, height=320):
    rows = conn.execute(
        "SELECT date, equity FROM portfolio_daily WHERE account_id=? ORDER BY date",
        (account_id,)).fetchall()
    if not rows:
        st.info("No daily performance data yet.")
        return
    dates = [str(r["date"]) for r in rows]
    eq = [float(r["equity"]) for r in rows]
    bdf = analytics.benchmark_equity_for_dates(conn, dates)
    df = pd.DataFrame({"Date": pd.to_datetime(dates), "My Equity": eq})
    if len(bdf) == len(dates):
        df["Equal-Weight 7-Class Benchmark"] = bdf["bench_equity"].astype(float).values
    df = df.set_index("Date")
    st.line_chart(df, height=height)


def show_attribution(conn, account_id):
    att, totals = analytics.attribution(conn, account_id)
    st.write("**Brinson Performance Attribution vs Equal-Weight 7-Class Benchmark**")
    st.caption("Net weights (long − short); Cash/T-bill is a separate asset class. "
               "Allocation = (w_p − w_b)(r_b − r_B); Selection = w_b(r_p − r_b); Interaction = (w_p − w_b)(r_p − r_b).")
    tdf = pd.DataFrame([
        {"Effect": "Asset Allocation", "Cumulative Contribution": _pct(totals.get("allocation"))},
        {"Effect": "Asset Selection (stock/ETF)", "Cumulative Contribution": _pct(totals.get("selection"))},
        {"Effect": "Interaction", "Cumulative Contribution": _pct(totals.get("interaction"))},
        {"Effect": "Total Attribution", "Cumulative Contribution": _pct(totals.get("total"))},
    ])
    c1, c2 = st.columns([1, 2])
    with c1:
        st.dataframe(tdf, hide_index=True, use_container_width=True)
    with c2:
        if len(att):
            last = att.tail(20).copy()
            last["date"] = pd.to_datetime(last["date"])
            plot = last.set_index("date")[["allocation", "selection", "interaction"]]
            st.caption("Recent daily attribution effects (cumulative contribution shown at left)")
            st.line_chart(plot, height=200)
    bc = totals.get("by_class") or {}
    if bc:
        with st.expander("Attribution by asset class"):
            rows = []
            for cls in list(config.BENCHMARK_CLASSES) + sorted(set(bc) - set(config.BENCHMARK_CLASSES)):
                if cls not in bc:
                    continue
                d = bc[cls]
                rows.append({
                    "Asset class": cls,
                    "Allocation": _pct(d["allocation"]),
                    "Selection": _pct(d["selection"]),
                    "Interaction": _pct(d["interaction"]),
                    "Total": _pct(d["allocation"] + d["selection"] + d["interaction"]),
                })
            st.dataframe(pd.DataFrame(rows), hide_index=True, use_container_width=True)
    return att, totals


def show_class_weights_table(conn, account_id, max_rows=None):
    cw = analytics.daily_class_weights(conn, account_id)
    if not len(cw):
        st.info("No daily asset-class weights yet.")
        return
    cw = cw.copy()
    cw["cls"] = cw["asset_class"].apply(analytics._class_norm)
    piv = cw.pivot_table(index="date", columns="cls", values="weight", aggfunc="sum").fillna(0.0)
    cols = list(config.BENCHMARK_CLASSES) + sorted(set(piv.columns) - set(config.BENCHMARK_CLASSES))
    for c in cols:
        if c not in piv.columns:
            piv[c] = 0.0
    piv = piv[cols].sort_index(ascending=False)
    disp = (piv * 100).round(2)
    disp.columns = [f"{c} (%)" for c in disp.columns]
    disp = disp.reset_index().rename(columns={"date": "Date"})
    if max_rows:
        disp = disp.head(max_rows)
    st.dataframe(disp, use_container_width=True, hide_index=True)


def show_daily_pnl_table(conn, account_id, max_rows=None):
    rows = conn.execute(
        "SELECT date, equity, daily_pnl, total_return FROM portfolio_daily WHERE account_id=? ORDER BY date",
        (account_id,)).fetchall()
    if not rows:
        st.info("No daily gain/loss yet.")
        return
    dates = [str(r["date"]) for r in rows]
    bdf = analytics.benchmark_equity_for_dates(conn, dates)
    bmap = {str(r["date"]): float(r["bench_ret"]) for _, r in bdf.iterrows()}
    out = []
    prev_eq = None
    for r in rows:
        d = str(r["date"]); eq = float(r["equity"])
        ret = (eq / prev_eq - 1.0) if prev_eq else None
        br = bmap.get(d, 0.0)
        out.append({
            "Date": d, "Equity": round(eq, 2),
            "Daily P&L ($)": round(float(r["daily_pnl"] or 0), 2),
            "Daily Return (%)": round(ret * 100, 3) if ret is not None else None,
            "Benchmark Return (%)": round(br * 100, 3),
            "Active Return (%)": round((ret - br) * 100, 3) if ret is not None else None,
        })
        prev_eq = eq
    out = out[::-1]
    if max_rows:
        out = out[:max_rows]
    st.dataframe(pd.DataFrame(out), use_container_width=True, hide_index=True)


def render_news(items, empty_msg="No news available right now."):
    if not items:
        st.info(empty_msg)
        return
    for it in items:
        title = str(it.get("title") or "").strip()
        link = str(it.get("link") or "").strip()
        src = str(it.get("source") or "").strip()
        pub = str(it.get("published") or "").strip()
        if link:
            st.markdown(f"- [{title}]({link})")
        else:
            st.markdown(f"- {title}")
        st.caption(f"{src} · {pub}")


def get_pdf_cached(conn, account_id, force=False):
    latest = get_latest_snapshot_date(conn, account_id) or "none"
    cnt = conn.execute("SELECT COUNT(*) AS n FROM trades WHERE account_id=?", (account_id,)).fetchone()["n"]
    key = f"{account_id}:{latest}:{cnt}"
    cache = st.session_state.get("_pdf_cache", {})
    if not force and key in cache:
        return cache[key]
    data = report_pdf.generate_report_pdf(conn, account_id)
    cache[key] = data
    st.session_state["_pdf_cache"] = cache
    return data


def fmt_fund_value(key, v):
    if v is None or (isinstance(v, float) and (np.isnan(v) or np.isinf(v))):
        return "n/a"
    if isinstance(v, (int, float)):
        if key in ("trailingPE", "forwardPE", "priceToBook", "priceToSalesTrailing12Months",
                   "enterpriseToEbitda", "enterpriseToRevenue", "beta", "currentRatio",
                   "quickRatio", "recommendationMean", "targetMeanPrice", "targetHighPrice",
                   "targetLowPrice", "targetMedianPrice", "trailingEps", "forwardEps",
                   "debtToEquity", "fiftyTwoWeekHigh", "fiftyTwoWeekLow", "currentPrice",
                   "regularMarketPrice", "previousClose", "navPrice", "fiftyDayAverage",
                   "twoHundredDayAverage", "totalDebt"):
            return f"{float(v):,.2f}"
        # Yahoo Finance reports these as percentage points already (e.g. 0.03 = 0.03%)
        if key in ("dividendYield", "ytdReturn", "netExpenseRatio",
                   "annualReportExpenseRatio", "expenseRatio"):
            return f"{float(v):,.2f}%"
        # These are fractions (e.g. 0.276 = 27.6%)
        if key in ("returnOnEquity", "returnOnAssets", "profitMargins", "grossMargins",
                   "operatingMargins", "ebitdaMargins", "revenueGrowth",
                   "earningsGrowth", "yield", "payoutRatio"):
            return f"{float(v) * 100:,.2f}%"
        if key in ("marketCap", "enterpriseValue", "totalRevenue", "freeCashflow",
                   "operatingCashflow", "totalCash", "totalDebt", "totalAssets",
                   "averageVolume", "averageDailyVolume10Day"):
            return f"${float(v):,.0f}" if key not in ("averageVolume", "averageDailyVolume10Day") else f"{float(v):,.0f}"
        return f"{float(v):,.4f}"
    return str(v)


FUND_GROUPS = [
    ("Valuation", ["trailingPE", "forwardPE", "priceToBook", "priceToSalesTrailing12Months",
                   "enterpriseToEbitda", "enterpriseToRevenue", "enterpriseValue"]),
    ("Profitability", ["returnOnEquity", "returnOnAssets", "profitMargins", "grossMargins",
                       "operatingMargins", "ebitdaMargins"]),
    ("Financial Health & Growth", ["debtToEquity", "currentRatio", "quickRatio", "totalCash",
                                   "totalDebt", "freeCashflow", "operatingCashflow",
                                   "totalRevenue", "revenueGrowth", "earningsGrowth"]),
    ("Market & Dividends", ["marketCap", "beta", "dividendYield", "dividendRate",
                            "trailingEps", "forwardEps", "fiftyTwoWeekHigh",
                            "fiftyTwoWeekLow", "currentPrice", "previousClose"]),
    ("Analyst Estimates", ["recommendationMean", "recommendationKey",
                           "numberOfAnalystOpinions", "targetMeanPrice", "targetHighPrice",
                           "targetLowPrice", "targetMedianPrice"]),
    ("ETF / Fund Metadata", ["totalAssets", "netExpenseRatio", "expenseRatio", "yield",
                             "fundFamily", "category", "navPrice", "ytdReturn",
                             "inceptionDate", "averageVolume"]),
]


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
if acc.get("class_id"):
    st.sidebar.write(f"Class: `{acc.get('class_id')}`")
if st.sidebar.button("Logout"):
    st.session_state.clear()
    conn.close()
    st.rerun()

pages = ["Dashboard", "Asset Detail", "History", "Performance Report", "Class & Group", "Leaderboard"]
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

    st.subheader("My Performance Summary")
    m, _ = get_composite_for(conn, account_id, acc["role"])
    if m:
        show_metrics_cards(conn, m, acc["role"])
    show_equity_chart(conn, account_id, height=280)
    st.caption("Go to **Performance Report** for Brinson attribution, daily asset-class weights, "
               "daily gain/loss, per-trade P&L and the downloadable PDF report.")

    st.subheader("Download my daily account balance")
    st.caption("Excel file contains Daily_Balance, Daily_Holdings and Class_Weights.")
    excel_bytes = build_daily_balance_excel(conn, account_id)
    st.download_button(
        "Download daily balance Excel",
        data=excel_bytes,
        file_name=f"daily_balance_{account_id}.xlsx",
        mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        key="download_daily_balance",
    )

    st.subheader("Latest Market News")
    st.caption("Market headlines in English (RSS feeds, cached for 30 minutes). "
               "For company/ETF news, open the **Asset Detail** page and select an asset.")
    if st.button("Refresh market news", key="refresh_market_news"):
        st.session_state["_force_market_news"] = True
    force_market = st.session_state.pop("_force_market_news", False)
    with st.spinner("Loading market news…"):
        try:
            items = market_extras.get_market_news(conn, limit=12, force=force_market)
        except Exception:
            items = []
    render_news(items)

# ---------------------------------------------------------------------------
# Asset Detail
# ---------------------------------------------------------------------------
elif page == "Asset Detail":
    st.subheader("Asset Detail")
    assets = get_assets(conn)
    search = st.text_input("Search by ticker or name (e.g. IVV, AAPL, bond, gold)", value="")
    pool = assets
    if search.strip():
        q = search.strip().lower()
        mask = (assets["ticker"].str.lower().str.contains(q, na=False) |
                assets["name"].str.lower().str.contains(q, na=False) |
                assets["asset_class"].fillna("").str.lower().str.contains(q, na=False) |
                assets["sector"].fillna("").str.lower().str.contains(q, na=False) |
                assets["style"].fillna("").str.lower().str.contains(q, na=False))
        pool = assets[mask]
    if len(pool) == 0:
        st.warning("No matching assets.")
        pool = assets
    labels = [f"{r['ticker']} — {r['name']} | {r['asset_class'] or 'n/a'} | spread {float(r['spread_bps'] or 0):.1f} bps"
              for _, r in pool.iterrows()]
    choice = st.selectbox("Asset", labels, key="asset_detail_choice")
    ticker = choice.split(" — ")[0]
    asset = assets[assets["ticker"] == ticker].iloc[0]
    st.caption(f"**{asset['name']}** — Type: {asset['asset_type']} | Asset class: {asset['asset_class']} | "
               f"Sector: {asset['sector']} | Style: {asset['style']} | Benchmark class: {asset['benchmark_class']} | "
               f"Liquidity: {asset['liquidity_tier']} ({float(asset['spread_bps'] or 0):.1f} bps)")

    ind = market_extras.asset_indicators(conn, ticker)
    if not ind:
        st.warning("No price history available for this asset yet.")
    else:
        st.caption(f"Latest price date: {ind['date']} | Simulated bid/ask = latest close ± half of the asset's "
                   f"bid-ask spread ({ind['spread_bps']:.1f} bps).")
        row1 = st.columns(5)
        row1[0].metric("Latest Close", f"${ind['latest_close']:,.2f}")
        row1[1].metric("Simulated Bid", f"${ind['bid']:,.2f}")
        row1[2].metric("Simulated Ask", f"${ind['ask']:,.2f}")
        row1[3].metric(f"SMA ({ind['sma_window']})", f"${ind['sma']:,.2f}" if ind['sma'] else "n/a",
                       delta=ind.get("sma_signal"))
        row1[4].metric(f"LMA ({ind['lma_window']})", f"${ind['lma']:,.2f}" if ind['lma'] else "n/a",
                       delta=ind.get("lma_signal"))
        row2 = st.columns(5)
        row2[0].metric("3-Month Return", _pct(ind.get("return_3m")))
        row2[1].metric("6-Month Return", _pct(ind.get("return_6m")))
        row2[2].metric("52-Week High", f"${ind['high_52w']:,.2f}" if ind.get("high_52w") else "n/a")
        row2[3].metric("52-Week Low", f"${ind['low_52w']:,.2f}" if ind.get("low_52w") else "n/a")
        row2[4].metric("From 52W High", _pct(ind.get("pct_from_52w_high")))

        hist = market_extras.price_history(conn, ticker, days=760)
        if len(hist):
            hist["SMA 50"] = hist["close"].rolling(50).mean()
            hist["LMA 200"] = hist["close"].rolling(200).mean()
            tail = hist.tail(400).copy()
            tail["Date"] = pd.to_datetime(tail["date"])
            st.write("**Price chart (last ~400 trading days) with SMA 50 and LMA 200**")
            st.line_chart(tail.set_index("Date")[["close", "SMA 50", "LMA 200"]], height=300)

    st.write("**Fundamentals & Reference Data**")
    st.caption("Source: Yahoo Finance via yfinance (cached for 24h; snapshot — values may be delayed or incomplete). "
               "Stocks fall back to SEC EDGAR XBRL when needed; ETF metadata can be manually overridden by the instructor.")
    if st.button("Load / refresh fundamentals", key="load_fund"):
        with st.spinner("Loading fundamentals…"):
            try:
                f = market_extras.get_fundamentals(conn, ticker, asset_row=asset.to_dict(), force=True)
            except Exception as e:
                f = {"error": str(e)}
        st.session_state[f"_fund_{ticker}"] = f
    if f"_fund_{ticker}" not in st.session_state:
        cached = market_extras.cache_get(conn, f"fund:{ticker}", int(config.CACHE_FUNDAMENTALS_HOURS * 60))
        if cached is not None:
            st.session_state[f"_fund_{ticker}"] = market_extras._merge_override(conn, ticker, cached)
    f = st.session_state.get(f"_fund_{ticker}")
    if not f:
        st.info("Click **Load / refresh fundamentals** to fetch PE, PB, margins, analyst recommendation, "
                "ETF metadata and more (one-time fetch, cached).")
    else:
        st.caption(f"Fetched: {f.get('fetched_at', 'n/a')} | Source: {f.get('source') or 'n/a'}"
                   + (" | SEC EDGAR fallback used" if f.get("sec_fallback") else "")
                   + (" | Manual override applied" if f.get("has_manual_override") else ""))
        if f.get("error"):
            st.warning(f"Data fetch warning: {f['error']}")
        for gname, keys in FUND_GROUPS:
            avail = [k for k in keys if k in f and f.get(k) is not None]
            if not avail:
                continue
            st.markdown(f"**{gname}**")
            tbl = pd.DataFrame([{"Metric": k, "Value": fmt_fund_value(k, f.get(k))} for k in avail])
            st.dataframe(tbl, hide_index=True, use_container_width=True)
        for key, label in (("recommendations_summary", "Analyst Recommendation Summary"),
                           ("upgrades_downgrades", "Recent Upgrades / Downgrades"),
                           ("rating_history", "Recent Ratings")):
            if f.get(key):
                st.markdown(f"**{label}**")
                try:
                    st.dataframe(pd.DataFrame(f[key]), hide_index=True, use_container_width=True)
                except Exception:
                    st.write(f[key])

    st.subheader(f"{ticker} News")
    if st.button("Refresh news for this asset", key="asset_news_refresh"):
        with st.spinner("Loading news…"):
            items = market_extras.get_asset_news(conn, ticker, limit=12, force=True)
        st.session_state[f"_news_{ticker}"] = items
    items = st.session_state.get(f"_news_{ticker}")
    if items is None:
        cached = market_extras.cache_get(conn, f"news:asset:{ticker}", config.CACHE_NEWS_MINUTES)
        if cached is not None:
            items = cached[:12]
            st.session_state[f"_news_{ticker}"] = items
    if items is None:
        with st.spinner("Loading asset news…"):
            try:
                items = market_extras.get_asset_news(conn, ticker, limit=12)
            except Exception:
                items = []
        st.session_state[f"_news_{ticker}"] = items
    render_news(items, f"No recent news found for {ticker}.")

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
            st.caption(f"Daily closing-price trading | latest price date: {latest_date} | "
                       "Execution price = latest close adjusted for simulated bid-ask spread + temporary market impact.")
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
        asset_dict = asset_row.to_dict()
        price = trading.get_exact_close(conn, ticker, trade_date) if trade_date else None
        if price is None:
            price = trading.get_latest_close(conn, ticker, trade_date) if trade_date else None
            if price is not None and is_test_account:
                st.warning(f"No exact closing price on {trade_date}; showing latest close before date: ${price:,.2f}")
        st.write(f"Close price ({trade_date}): **${price:,.2f}**" if price is not None else "No price available")
        st.caption(f"Asset class: {asset_row['asset_class']} | Liquidity: {asset_row['liquidity_tier']} | "
                   f"Spread: {float(asset_row['spread_bps'] or 0):.1f} bps | ADV: ${float(asset_row['adv_usd'] or 0):,.0f}")

        c1, c2 = st.columns(2)
        with c1:
            side = st.selectbox("Side", ["BUY", "SELL", "SHORT", "COVER"])
        with c2:
            qty = st.number_input("Quantity (shares)", min_value=1, step=1, value=1)

        if price is not None:
            det = trading.execution_details(asset_dict, price, side, int(qty))
            st.write("**Execution preview (spread + temporary impact)**")
            p1, p2, p3, p4 = st.columns(4)
            p1.metric("Reference Close", f"${det['reference_price']:,.2f}")
            p2.metric("Est. Execution Price", f"${det['price']:,.4f}")
            p3.metric("Slippage", f"{det['slippage_bps']:.1f} bps")
            p4.metric("Est. Total Amount", f"${det['price'] * int(qty):,.2f}")
            st.caption(f"Spread cost ≈ ${det['spread_cost']:,.2f} | Temporary market impact cost ≈ "
                       f"${det['impact_cost']:,.2f} (impact = min({config.IMPACT_COEF} × sqrt(order value / ADV), "
                       f"{config.MAX_IMPACT_PCT:.0%})). Impact is temporary and applies only to your execution price.")

        trading_log = st.text_area(
            "Trading log — why are you making this trade? (required)",
            placeholder="e.g. Underweight equities because CPI came in above expectations; rotating into short-duration bonds.",
            max_chars=500,
            key="trade_log_input",
        )
        st.caption(f"Every trade requires a short trading log (minimum {config.TRADING_LOG_MIN_CHARS} characters). "
                   "Log quality (completeness/length) counts toward your composite score.")

        if st.button("Submit trade"):
            if trade_date is None:
                st.error("No price data available.")
            elif len((trading_log or "").strip()) < config.TRADING_LOG_MIN_CHARS:
                st.error(f"Trading log required: please write at least {config.TRADING_LOG_MIN_CHARS} "
                         "characters explaining why you are trading.")
            else:
                res = trading.execute_order(conn, account_id, ticker, side, int(qty), trade_date,
                                            trading_log=trading_log.strip(), require_log=True)
                if res.get("success"):
                    if is_test_account:
                        trading.snapshot_account(conn, account_id, trade_date)
                    else:
                        has_snap = conn.execute(
                            "SELECT COUNT(*) FROM portfolio_daily WHERE account_id=? AND date=?",
                            (account_id, trade_date),
                        ).fetchone()[0]
                        if has_snap:
                            trading.snapshot_account(conn, account_id, trade_date)
                    st.success(
                        f"{side} {qty} {ticker} executed at ${res['price']:,.2f} on {trade_date} "
                        f"(reference close ${res['reference_price']:,.2f}; slippage {res['slippage_bps']:.1f} bps)."
                    )
                    if res.get("realized_pnl") is not None:
                        st.info(f"FIFO realized P&L on this trade: ${res['realized_pnl']:,.2f}")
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
    tabs = st.tabs(["Trades", "Daily Gain/Loss", "Daily Asset-Class Weights"])
    with tabs[0]:
        trades = get_trades(conn, account_id)
        st.write("**My trades**")
        if len(trades) == 0:
            st.info("No trades yet.")
        else:
            dispt = trades.copy()
            if "trading_log" in dispt.columns:
                dispt["trading_log"] = dispt["trading_log"].fillna(dispt.get("note"))
            st.dataframe(dispt, use_container_width=True, hide_index=True)
            st.caption("trade_pnl = FIFO realized P&L for closing trades (SELL / COVER). "
                       "reference_price = unadjusted close; price includes spread + impact.")
    with tabs[1]:
        st.write("**Daily gain/loss vs equal-weight 7-class benchmark**")
        show_daily_pnl_table(conn, account_id)
    with tabs[2]:
        st.write("**Daily asset-class investment weights (net weights; Cash/T-bill separate)**")
        show_class_weights_table(conn, account_id)

# ---------------------------------------------------------------------------
# Performance Report
# ---------------------------------------------------------------------------
elif page == "Performance Report":
    st.subheader("Performance Report")
    m, _ = get_composite_for(conn, account_id, acc["role"])
    if not m:
        st.info("No performance data.")
    else:
        show_metrics_cards(conn, m, acc["role"])
        st.write("**Equity curve vs equal-weight 7-class benchmark**")
        st.caption("Benchmark: 1/7 each in US Equity, International Equity, Fixed Income, Commodities, "
                   "Gold, Real Estate, and Cash/T-bill; rebalanced daily to equal weights.")
        show_equity_chart(conn, account_id, height=320)

        st.markdown("---")
        show_attribution(conn, account_id)

        st.markdown("---")
        tabs = st.tabs(["Daily Asset-Class Weights", "Daily Gain/Loss", "Trades & Logs"])
        with tabs[0]:
            show_class_weights_table(conn, account_id)
        with tabs[1]:
            show_daily_pnl_table(conn, account_id)
        with tabs[2]:
            trades = get_trades(conn, account_id)
            if len(trades) == 0:
                st.info("No trades yet.")
            else:
                dispt = trades.copy()
                if "trading_log" in dispt.columns:
                    dispt["trading_log"] = dispt["trading_log"].fillna(dispt.get("note"))
                st.dataframe(dispt, use_container_width=True, hide_index=True)

    st.markdown("---")
    st.subheader("PDF Report")
    st.caption("The PDF includes your performance metrics vs benchmark, equity curve, Brinson attribution, "
               "daily asset-class weights, daily gain/loss, and every trade with its per-trade P&L and trading log.")
    if st.button("Generate PDF report", key="gen_pdf"):
        with st.spinner("Generating PDF report…"):
            try:
                pdf_bytes = get_pdf_cached(conn, account_id, force=True)
                st.session_state[f"_pdf_{account_id}"] = pdf_bytes
                st.success("PDF report generated.")
            except Exception as e:
                st.error(f"Could not generate PDF: {type(e).__name__}: {e}")
    pdf_bytes = st.session_state.get(f"_pdf_{account_id}")
    if pdf_bytes:
        st.download_button(
            "Download PDF performance report",
            data=pdf_bytes,
            file_name=f"performance_report_{account_id}.pdf",
            mime="application/pdf",
            key=f"download_pdf_{account_id}",
        )
        try:
            import drive_upload
            if drive_upload.is_configured(conn):
                if st.button("Upload PDF to Google Drive", key="upload_drive_pdf"):
                    with st.spinner("Uploading to Google Drive…"):
                        res = drive_upload.upload_report(conn, account_id,
                                                         f"performance_report_{account_id}.pdf", pdf_bytes)
                    if res.get("success"):
                        st.success(f"Uploaded to Google Drive (file_id: {res.get('file_id') or 'n/a'})")
                        if res.get("file_url"):
                            st.markdown(f"[Open report in Google Drive]({res['file_url']})")
                    else:
                        st.error(res.get("error") or "Upload failed.")
        except Exception as e:
            st.warning(f"Google Drive upload unavailable: {e}")
    try:
        import drive_upload
        configured = drive_upload.is_configured(conn)
    except Exception:
        configured = False
    if not configured:
        st.info("Google Drive upload (save large PDFs to Drive and return a link/file_id) will be enabled "
                "after the Google Cloud / Apps Script setup. Direct download above works now.")

# ---------------------------------------------------------------------------
# Class & Group
# ---------------------------------------------------------------------------
elif page == "Class & Group":
    st.subheader("Class & Group Performance")
    summary = analytics.class_group_summary(conn)
    p2 = summary["phase2"]
    if p2:
        st.success("Project groups are active: students are split into project groups. "
                   "Group performance and whole-class performance are shown separately below.")
    else:
        st.info("Before the group phase, each student's group is their own class. "
                "The Class view and Group view show identical tables until the group phase starts.")
    if acc["role"] == "student":
        my_class = acc.get("class_id") or "Unassigned"
        my_group = (acc.get("group_id") or my_class) if p2 else my_class
        st.caption(f"Your class: **{my_class}** | Your group: **{my_group}**")

    def agg_df(rows, label="Class"):
        if not rows:
            return pd.DataFrame()
        df = pd.DataFrame(rows)
        df = df.rename(columns={
            "name": label, "students": "Students",
            "avg_composite": "Avg Composite", "avg_return": "Avg Return",
            "avg_sharpe": "Avg Sharpe", "avg_max_drawdown": "Avg Max Drawdown",
            "best_student_id": "Best Composite Student ID",
        })
        df["Avg Return"] = (pd.to_numeric(df["Avg Return"], errors="coerce") * 100).round(2).astype(str) + "%"
        df["Avg Max Drawdown"] = (pd.to_numeric(df["Avg Max Drawdown"], errors="coerce") * 100).round(2).astype(str) + "%"
        return df

    mm_all = summary["metrics"]
    if mm_all:
        avg_comp = float(np.mean([x["composite_score"] for x in mm_all]))
        avg_ret = float(np.mean([x["total_return"] for x in mm_all]))
        avg_sharpe = float(np.mean([x["sharpe"] for x in mm_all]))
        w1, w2, w3 = st.columns(3)
        w1.metric("Whole Class — Avg Composite", f"{avg_comp:.2f}")
        w2.metric("Whole Class — Avg Return", _pct(avg_ret))
        w3.metric("Whole Class — Avg Sharpe", f"{avg_sharpe:.3f}")

    tab1, tab2, tab3 = st.tabs(["Class Performance", "Group Performance", "Individual Composite Ranking"])
    with tab1:
        st.write("**Class aggregate performance** (composite = weighted average of return 40%, Sharpe 25%, "
                 "max drawdown 15%, alpha 10%, trading-log quality 10%, min-max normalized)")
        cdf = agg_df(summary["classes"], "Class")
        if len(cdf):
            st.dataframe(cdf, use_container_width=True, hide_index=True)
        else:
            st.info("No student performance data yet.")
    with tab2:
        if not p2:
            st.caption("Group = Class during phase 1, so this table is identical to Class Performance.")
        gdf = agg_df(summary["groups"], "Group")
        if len(gdf):
            st.dataframe(gdf, use_container_width=True, hide_index=True)
        else:
            st.info("No group performance data yet.")
    with tab3:
        mm = summary["metrics"]
        if mm:
            idf = pd.DataFrame([{
                "Student ID": x["account_id"], "Name": x["display_name"],
                "Class": x["class_id"], "Group": x["group_id"],
                "Composite Score": x["composite_score"],
                "Total Return (%)": round(x["total_return"] * 100, 2),
                "Sharpe": round(x["sharpe"], 3),
                "Max Drawdown (%)": round(x["max_drawdown"] * 100, 2),
                "Alpha (%)": round(x["alpha"] * 100, 2),
                "Trading Log Quality": round(x["trading_log_quality"], 2),
            } for x in mm]).sort_values("Composite Score", ascending=False)
            st.dataframe(idf, use_container_width=True, hide_index=True)
        else:
            st.info("No students yet.")
    st.caption("Group phase start date is configured by the instructor in Admin → Settings "
               "(currently: " + (db.get_setting(conn, "group_phase_start_date", "") or
                                  str(config.DEFAULT_GROUP_PHASE_START_DATE) or "not set") + ").")

# ---------------------------------------------------------------------------
# Leaderboard
# ---------------------------------------------------------------------------
elif page == "Leaderboard":
    lb = get_leaderboard(conn)
    st.subheader("Student Leaderboard")
    students = lb[lb["role"] == "student"].copy()
    if len(students):
        allm = analytics.all_student_metrics(conn)
        for x in allm:
            x["composite_score"] = analytics.composite_score(x, allm)
        cmap = {x["account_id"]: x["composite_score"] for x in allm}
        students["composite_score"] = students["account_id"].map(cmap).fillna(0.0)
        students = students.sort_values("composite_score", ascending=False)
        for c in ("total_return", "benchmark_return", "excess_return", "max_drawdown", "alpha"):
            students[c] = (pd.to_numeric(students[c], errors="coerce") * 100).round(2)
        students["sharpe"] = pd.to_numeric(students["sharpe"], errors="coerce").round(3)
        students["equity"] = pd.to_numeric(students["equity"], errors="coerce").round(2)
        students = students.rename(columns={
            "account_id": "Student ID", "display_name": "Name", "class_id": "Class",
            "equity": "Equity", "total_return": "Return (%)",
            "benchmark_return": "Benchmark (%)", "excess_return": "Excess (%)",
            "sharpe": "Sharpe", "max_drawdown": "Max DD (%)", "alpha": "Alpha (%)",
            "composite_score": "Composite", "trading_log_quality": "Log Quality",
            "n_trades": "Trades",
        })
        st.dataframe(students[["Student ID", "Name", "Class", "Equity", "Return (%)",
                               "Benchmark (%)", "Excess (%)", "Sharpe", "Max DD (%)",
                               "Alpha (%)", "Composite", "Log Quality", "Trades"]],
                     use_container_width=True, hide_index=True)
    else:
        st.info("No students.")

    st.subheader("Strategy Experts")
    st.caption("Each trading strategy from the course runs as a virtual expert account using the same asset pool "
               "and daily close engine. Metrics are computed the same way as for students.")
    experts = lb[lb["role"].isin(["virtual_expert", "virtual_ai"])].copy()
    if len(experts):
        exp_ids = experts["account_id"].tolist()
        stype_map = dict(zip(experts["account_id"], experts["strategy_type"]))
        em = [analytics.account_metrics(conn, aid) for aid in exp_ids]
        em = [m for m in em if m]
        for m in em:
            m["strategy_type"] = stype_map.get(m["account_id"])
            m["composite_score"] = analytics.composite_score(m, em)
        edf = pd.DataFrame([{
            "Account": x["account_id"], "Expert": x["display_name"], "Strategy": x["strategy_type"],
            "Equity": round(x["end_equity"], 2), "Return (%)": round(x["total_return"] * 100, 2),
            "Benchmark (%)": round(x["benchmark_return"] * 100, 2),
            "Excess (%)": round(x["excess_return"] * 100, 2),
            "Sharpe": round(x["sharpe"], 3), "Max DD (%)": round(x["max_drawdown"] * 100, 2),
            "Alpha (%)": round(x["alpha"] * 100, 2), "Trades": x["n_trades"],
        } for x in em]).sort_values("Return (%)", ascending=False)
        st.dataframe(edf, use_container_width=True, hide_index=True)
    else:
        st.info("No expert accounts.")

    st.subheader("Benchmark Accounts")
    bench = lb[lb["role"] == "benchmark"].copy()
    if len(bench):
        bmeters = []
        for aid in bench["account_id"].tolist():
            m = analytics.account_metrics(conn, aid)
            if not m:
                continue
            bmeters.append({"Account": aid, "Name": m["display_name"],
                            "Equity": round(m["end_equity"], 2),
                            "Return (%)": round(m["total_return"] * 100, 2),
                            "Max DD (%)": round(m["max_drawdown"] * 100, 2),
                            "Sharpe": round(m["sharpe"], 3), "Trades": m["n_trades"]})
        st.dataframe(pd.DataFrame(bmeters), use_container_width=True, hide_index=True)
        st.caption("Benchmark portfolio: equal weight 1/7 in US Equity, International Equity, Fixed Income, "
                   "Commodities, Gold, Real Estate, and Cash/T-bill; rebalanced daily.")
    else:
        st.info("No benchmark accounts.")

    st.subheader("Other Reference Accounts")
    refs = lb[~lb["role"].isin(["student", "virtual_expert", "virtual_ai", "benchmark"])].copy()
    if len(refs):
        refs["return_pct"] = (pd.to_numeric(refs["total_return"], errors="coerce") * 100).round(2)
        refs["equity"] = pd.to_numeric(refs["equity"], errors="coerce").round(2)
        st.dataframe(refs[["account_id", "display_name", "role", "account_type", "as_of",
                           "equity", "return_pct"]], use_container_width=True, hide_index=True)
    else:
        st.info("No reference accounts.")

# ---------------------------------------------------------------------------
# Admin
# ---------------------------------------------------------------------------
elif page == "Admin":
    st.subheader("Admin / Teacher Panel")
    tabs = st.tabs(["Accounts", "Student Portfolio", "By Asset", "Margin Events",
                    "Daily Close", "Export", "Settings"])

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
        if st.button("Generate PDF report for this account", key="admin_pdf_btn"):
            with st.spinner("Generating PDF report…"):
                try:
                    st.session_state["_admin_pdf"] = (acc_choice, get_pdf_cached(conn, acc_choice, force=True))
                except Exception as e:
                    st.error(f"Could not generate PDF: {type(e).__name__}: {e}")
        if st.session_state.get("_admin_pdf") and st.session_state["_admin_pdf"][0] == acc_choice:
            ac, data = st.session_state["_admin_pdf"]
            st.download_button("Download PDF performance report", data=data,
                               file_name=f"performance_report_{ac}.pdf", mime="application/pdf",
                               key="admin_pdf_dl")

    with tabs[2]:
        dates = [r["date"] for r in conn.execute(
            "SELECT DISTINCT date FROM portfolio_daily_holdings ORDER BY date DESC"
        ).fetchall()]
        if not dates:
            st.info("No daily holdings snapshots yet.")
        else:
            d = st.selectbox("Snapshot date", dates)
            by_asset = pd.read_sql_query(
                """SELECT h.ticker, a.asset_class, a.sector, h.side, COUNT(DISTINCT h.account_id) AS n_accounts,
                          SUM(h.quantity) AS total_quantity,
                          SUM(h.market_value) AS total_market_value
                   FROM portfolio_daily_holdings h LEFT JOIN assets a ON h.ticker=a.ticker
                   WHERE h.date=? GROUP BY h.ticker, a.asset_class, a.sector, h.side
                   ORDER BY total_market_value DESC""",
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
        st.caption("Runs corporate actions, benchmark init, T-bill accrual, margin checks, virtual/strategy expert "
                   "rebalancing, and portfolio snapshots (including daily asset-class weights).")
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
                        "virtual_strategies": list((res.get("virtual_strategies") or {}).keys()),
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

    with tabs[6]:
        st.write("**Group phase start date**")
        cur_phase = db.get_setting(conn, "group_phase_start_date", "") or ""
        st.caption("Before this date, each student's group is their own class. On/after this date, "
                   "group performance uses the Group ID assigned to each student.")
        new_phase = st.text_input("Group phase start date (YYYY-MM-DD, blank = not started)", value=cur_phase,
                                  key="phase_date_input")
        c1, c2 = st.columns(2)
        if c1.button("Save phase date", key="save_phase"):
            v = new_phase.strip()
            if v:
                try:
                    datetime.strptime(v, "%Y-%m-%d")
                except ValueError:
                    st.error("Invalid date format; use YYYY-MM-DD.")
                    v = None
            if v is not None:
                db.set_setting(conn, "group_phase_start_date", v)
                st.success("Saved group phase start date." if v else "Cleared group phase start date.")
                st.rerun()
        if c2.button("Clear phase date", key="clear_phase"):
            db.set_setting(conn, "group_phase_start_date", "")
            st.success("Cleared.")
            st.rerun()

        st.markdown("---")
        st.write("**Class / Group assignment**")
        accounts = get_accounts(conn)
        stu = accounts[accounts["role"] == "student"]["account_id"].tolist()
        if stu:
            sel_acc = st.selectbox("Student account", stu, key="assign_acc")
            cur = accounts.loc[accounts.account_id == sel_acc].iloc[0]
            classes_opts = ["Unassigned"] + list(config.CLASS_NAMES)
            cur_cls = cur.get("class_id") if cur.get("class_id") in classes_opts else "Unassigned"
            new_cls = st.selectbox("Class", classes_opts, index=classes_opts.index(cur_cls), key="assign_cls")
            new_grp = st.text_input("Group ID (e.g. Group 1; blank before group phase = class)",
                                    value=str(cur.get("group_id") or ""), key="assign_grp")
            if st.button("Save class/group", key="save_group"):
                conn.execute("UPDATE accounts SET class_id=?, group_id=? WHERE account_id=?",
                             (None if new_cls == "Unassigned" else new_cls,
                              new_grp.strip() or None, sel_acc))
                conn.commit()
                st.success(f"Updated {sel_acc}: class={new_cls}, group={new_grp.strip() or '-'}")
                st.rerun()
        else:
            st.info("No student accounts.")

        st.markdown("---")
        st.write("**Asset master & ETF metadata overrides**")
        if st.button("Sync assets from data/assets.csv", key="sync_assets"):
            try:
                n = db.sync_assets_from_csv(conn)
                st.success(f"Synced {n} assets from assets.csv.")
            except Exception as e:
                st.error(f"Sync failed: {type(e).__name__}: {e}")
        all_tickers = [r["ticker"] for r in conn.execute("SELECT ticker FROM assets WHERE active=1 ORDER BY ticker")]
        ov_ticker = st.selectbox("Asset for manual override (ETF metadata / fundamentals)", all_tickers, key="ov_ticker")
        cur_ov = market_extras.get_asset_override(conn, ov_ticker)
        ov_text = st.text_area("Override JSON (e.g. {\"expenseRatio\": 0.03, \"totalAssets\": 50000000000})",
                               value=json.dumps(cur_ov, indent=2) if cur_ov else "", key="ov_json")
        if st.button("Save asset override", key="save_ov"):
            try:
                data = json.loads(ov_text) if ov_text.strip() else {}
                market_extras.set_asset_override(conn, ov_ticker, data)
                # clear fundamentals cache for this ticker so override shows immediately
                try:
                    conn.execute("DELETE FROM asset_cache WHERE cache_key=?", (f"fund:{ov_ticker}",))
                    conn.commit()
                except Exception:
                    conn.rollback()
                st.success(f"Saved override for {ov_ticker}.")
                st.rerun()
            except Exception as e:
                st.error(f"Invalid JSON: {e}")

conn.close()
