"""AF5353 Simulation Trading — Streamlit web app."""

import base64
import io
import json
import sys
from datetime import date, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT))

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
import export_data
import ta_workflow
import macro_data
import worldbank_data
import group_trading
import activity_tracking
import llm_ai
import teacher_advisor
import replay_engine

st.set_page_config(page_title="AF5353 Simulation Trading", layout="wide")

ASSETS_DIR = ROOT / "assets"


def _b64_file(path):
    try:
        return base64.b64encode(Path(path).read_bytes()).decode("ascii")
    except Exception:
        return ""


def _inject_theme():
    bg_b64 = _b64_file(ASSETS_DIR / "tradingbackground.webp") or _b64_file(ASSETS_DIR / "tradingbackground.png")
    bg_url = f"url(data:image/webp;base64,{bg_b64})" if bg_b64 else "none"
    st.markdown(f"""
    <style>
    .stApp {{
        background-image: linear-gradient(rgba(248, 250, 253, 0.90), rgba(248, 250, 253, 0.94)), {bg_url};
        background-size: cover;
        background-position: center center;
        background-attachment: fixed;
        background-repeat: no-repeat;
    }}
    [data-testid="stSidebar"] > div:first-child {{
        background-color: rgba(255, 255, 255, 0.92);
    }}
    [data-testid="stHeader"] {{
        background: rgba(255, 255, 255, 0.55);
    }}
    .polyu-logo-wrap {{
        padding: 2px 0 10px 0;
    }}
    .polyu-logo-wrap img {{
        width: 100%;
        max-width: 175px;
        height: auto;
        display: block;
    }}
    .login-logo-wrap {{
        max-width: 310px;
        margin: 10px 0 8px 0;
    }}
    .login-logo-wrap img {{
        width: 100%;
        height: auto;
    }}
    .news-badge {{
        display: inline-block;
        padding: 1px 8px;
        border-radius: 10px;
        font-size: 11px;
        font-weight: 600;
        color: white;
        margin-left: 6px;
    }}
    .news-highlight {{
        background-color: #fff3cd;
        color: #7a4f00;
        font-weight: 700;
        padding: 0 2px;
        border-radius: 3px;
    }}
    </style>
    """, unsafe_allow_html=True)


def _logo_html(css_class="polyu-logo-wrap"):
    logo_b64 = _b64_file(ASSETS_DIR / "polyu_logo.png")
    if not logo_b64:
        return ""
    return f'<div class="{css_class}"><img src="data:image/png;base64,{logo_b64}" alt="PolyU"></div>'


_inject_theme()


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
                  adv_usd, benchmark_included, benchmark_class, benchmark_index, market_focus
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


def _attach_cost_metrics(conn, account_id, date_str, summary):
    try:
        cs = trading.cost_summary(conn, account_id, date_str)
    except Exception:
        cs = {"spread_cost": 0, "impact_cost": 0, "fees": 0, "borrow_cost": 0,
              "margin_interest": 0, "financing_cost": 0, "trading_cost": 0, "total_cost": 0}
    summary["cost_breakdown"] = cs
    eq = float(summary.get("equity") or 0.0)
    summary["equity_net"] = eq
    summary["equity_gross"] = eq + float(cs.get("total_cost") or 0.0)
    summary["total_costs"] = float(cs.get("total_cost") or 0.0)
    return summary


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
        _attach_cost_metrics(conn, account_id, row.get("date"), row)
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
    _attach_cost_metrics(conn, account_id, latest, summary)
    return summary, holdings


def build_daily_balance_excel(conn, account_id):
    """Build an Excel workbook (bytes) with Daily_Portfolio, Daily_Asset_Class,
    Daily_Class_Wide, Trades and Latest_Holdings sheets."""
    frames = export_data.build_frames(conn, account_id)
    hold = pd.read_sql_query(
        """SELECT h.date, h.ticker, a.name, a.asset_class, h.side, h.quantity,
                  h.close_price, h.market_value, h.weight, h.avg_cost,
                  h.unrealized_pnl, h.unrealized_pnl_pct, h.daily_pnl
           FROM portfolio_daily_holdings h
           LEFT JOIN assets a ON h.ticker = a.ticker
           WHERE h.account_id=? ORDER BY h.date DESC, h.side, h.ticker
           LIMIT 200""",
        conn, params=(account_id,),
    )
    hold.columns = ["Date", "Ticker", "Name", "Asset_Class", "Side", "Quantity",
                    "Close_Price", "Market_Value", "Weight", "Avg_Cost",
                    "Unrealized_PnL", "Unrealized_PnL_Pct", "Daily_PnL"]
    bio = io.BytesIO()
    with pd.ExcelWriter(bio, engine="openpyxl") as writer:
        for name, df in frames.items():
            df.to_excel(writer, sheet_name=name[:31], index=False)
        hold.to_excel(writer, sheet_name="Latest_Holdings", index=False)
    return bio.getvalue()


def get_trades(conn, account_id=None):
    q = """SELECT t.trade_id, t.account_id, t.date, t.ticker, a.name, t.side,
                  t.quantity, t.price, t.reference_price, t.spread_cost, t.impact_cost,
                  t.slippage_bps, t.amount, t.fee, t.realized_pnl, t.trade_pnl,
                  t.realized_attributed, t.voided, t.forced, t.trading_log, t.note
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
    cs = summary.get("cost_breakdown") or {}
    gross_eq = summary.get("equity_gross", summary.get("equity", 0))
    net_eq = summary.get("equity_net", summary.get("equity", 0))
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Total Equity (Gross)", f"${gross_eq:,.2f}", help="Adds back all cumulative costs (spread + impact + fees + financing)")
    c2.metric("Total Equity (Net)", f"${net_eq:,.2f}", help="Actual portfolio equity after all costs")
    c3.metric("Cumulative All Costs", f"${float(cs.get('total_cost') or 0):,.2f}")
    c4.metric("Cash / T-bill", f"${summary.get('cash', 0):,.2f}")
    c5, c6, c7, c8 = st.columns(4)
    ret = summary.get("total_return")
    c5.metric("Long MV", f"${summary.get('long_mv', 0):,.2f}")
    c6.metric("Short MV", f"${summary.get('short_mv', 0):,.2f}")
    c7.metric("Total Return (Net)", f"{(ret * 100):.2f}%" if ret is not None else "n/a")
    c8.metric("Daily P&L", f"${summary.get('daily_pnl') or 0:,.2f}")
    k1, k2, k3, k4, k5, k6 = st.columns(6)
    k1.metric("Spread Cost", f"${float(cs.get('spread_cost') or 0):,.2f}")
    k2.metric("Impact Cost", f"${float(cs.get('impact_cost') or 0):,.2f}")
    k3.metric("Fees", f"${float(cs.get('fees') or 0):,.2f}")
    k4.metric("Short Borrow", f"${float(cs.get('borrow_cost') or 0):,.2f}")
    k5.metric("Margin Interest", f"${float(cs.get('margin_interest') or 0):,.2f}")
    k6.metric("Assets / Positions", f"{int(summary.get('num_assets') or 0)} / {int(summary.get('num_long_positions') or 0)}L·{int(summary.get('num_short_positions') or 0)}S")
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
    c17, c18, c19, c20 = st.columns(4)
    c17.metric("Total Financing Costs", _money(m.get("total_financing_cost")))
    c18.metric("Short Borrow Cost", _money(m.get("total_borrow_cost")))
    c19.metric("Margin Interest", _money(m.get("total_margin_interest")))
    c20.metric("Annualized Return", _pct(m.get("annualized_return")))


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


def _highlight_text(text, highlights):
    import html as _html
    import re as _re
    s = _html.escape(str(text or ""))
    for kw in sorted(set([str(k) for k in (highlights or []) if str(k).strip()]), key=len, reverse=True):
        pattern = _re.compile(r"(?<![A-Za-z])" + _re.escape(_html.escape(kw)) + r"(?![A-Za-z])", _re.I)
        s = pattern.sub(lambda m: f'<span class="news-highlight">{m.group(0)}</span>', s)
    return s


def render_news(items, empty_msg="No news available right now.", conn=None):
    import html as _html
    if not items:
        st.info(empty_msg)
        return
    if conn is not None:
        try:
            with st.spinner("Analyzing news sentiment & market impact with DeepSeek…"):
                items = llm_ai.enrich_news_items(conn, items, max_items=12)
        except Exception:
            pass

    def _card(it):
        title = str(it.get("title") or "").strip()
        src = str(it.get("source") or "").strip()
        pub = str(it.get("published") or "").strip()
        imp = str(it.get("importance") or "Low").strip()
        color = {"High": "#c00000", "Medium": "#c55a11"}.get(imp, "#7f7f7f")
        summary = str(it.get("summary") or "").strip()
        highlights = it.get("highlights") or []
        t_html = _html.escape(title)
        ai_link = market_extras.google_ai_search_url(title, summary[:300])
        title_html = (f'<a href="{_html.escape(ai_link, quote=True)}" target="_blank" rel="noopener noreferrer" '
                      f'title="Open Google AI search about this news" '
                      f'style="color:#1f3864; text-decoration:none; font-size:14.5px; font-weight:700; '
                      f'line-height:1.35;">{t_html}</a>')
        summary_html = _highlight_text(summary, highlights) if summary else ""
        chips = ""
        if highlights:
            chips = " ".join(
                f'<span style="display:inline-block; background:#eef3f9; color:#1f3864; '
                f'border-radius:9px; padding:2px 7px; margin:3px 4px 0 0; font-size:10.5px;">{_html.escape(k)}</span>'
                for k in highlights)
            chips = f'<div style="margin-top:7px;">{chips}</div>'
        sent = str(it.get("sentiment") or "").strip()
        sent_block = ""
        if sent:
            s_low = sent.lower()
            s_col = "#1b7f3a" if s_low.startswith("bull") else ("#c00000" if s_low.startswith("bear") else "#6b7280")
            try:
                conf = float(it.get("confidence") or 0)
            except Exception:
                conf = 0.0
            markets = [str(x) for x in (it.get("affected_markets") or []) if str(x).strip()][:3]
            tickers = [str(x) for x in (it.get("affected_tickers") or []) if str(x).strip()][:5]
            impact = str(it.get("impact") or "").strip()
            mkt_chips = " ".join(
                f'<span style="display:inline-block; background:#f1f5f9; color:#334155; border-radius:8px; '
                f'padding:1px 6px; margin:2px 3px 0 0; font-size:10px;">{_html.escape(m)}</span>' for m in markets)
            tk_chips = " ".join(
                f'<span style="display:inline-block; background:#fff7ed; color:#9a3412; border-radius:8px; '
                f'padding:1px 6px; margin:2px 3px 0 0; font-size:10px;">{_html.escape(t)}</span>' for t in tickers)
            sent_block = (
                f'<div style="margin-top:7px; display:flex; flex-wrap:wrap; align-items:center; gap:4px;">'
                f'<span style="background:{s_col}; color:#fff; border-radius:8px; padding:2px 7px; '
                f'font-size:10.5px; font-weight:700;">{_html.escape(sent)}</span>'
                + (f'<span style="color:#555; font-size:10px;">conf {conf:.2f}</span>' if conf else "")
                + (f'<span style="color:#555; font-size:10px; margin-left:3px;">Affected:</span>{mkt_chips}' if markets else "")
                + (tk_chips if tickers else "")
                + '</div>'
                + (f'<div style="margin-top:5px; font-size:11px; color:#333;"><b>Market impact:</b> '
                   f'{_html.escape(impact)}</div>' if impact else "")
            )
        return f"""
        <div style="border:1px solid #d6e0ea; border-left:5px solid {color}; border-radius:11px;
                    padding:11px 12px; margin-bottom:12px; background:rgba(255,255,255,0.96);
                    box-shadow:0 2px 5px rgba(31,56,100,0.08); min-height:300px; box-sizing:border-box;">
          <div style="display:flex; justify-content:space-between; align-items:flex-start; gap:6px;">
            <div style="flex:1;">{title_html}</div>
            <span class="news-badge" style="background:{color}; white-space:nowrap; font-size:10px;">{imp}</span>
          </div>
          <div style="color:#666; font-size:11px; margin-top:4px;">{_html.escape(src)} · {_html.escape(pub)}</div>
          {sent_block}
          <div style="margin-top:8px; line-height:1.5; color:#222; font-size:12.3px;">{summary_html}</div>
          {chips}
        </div>
        """

    for i in range(0, len(items), 3):
        row = items[i:i + 3]
        cols = st.columns(3, gap="small")
        for col, it in zip(cols, row):
            with col:
                st.markdown(_card(it), unsafe_allow_html=True)


def _fmt_ratio(label, kind, v):
    try:
        if v is None or (isinstance(v, float) and (np.isnan(v) or np.isinf(v))):
            return "n/a"
        v = float(v)
    except Exception:
        return "n/a"
    if kind == "pct":
        return f"{v * 100:,.2f}%"
    if kind == "pct_direct":
        return f"{v:,.2f}%"
    if kind == "usd_big":
        if abs(v) >= 1e12:
            return f"${v / 1e12:,.2f}T"
        if abs(v) >= 1e9:
            return f"${v / 1e9:,.2f}B"
        if abs(v) >= 1e6:
            return f"${v / 1e6:,.2f}M"
        return f"${v:,.0f}"
    return f"{v:,.2f}"


def show_company_background(conn, ticker, asset):
    st.markdown("### Company Background")
    try:
        prof = market_extras.get_company_profile(conn, ticker, asset_row=asset.to_dict())
    except Exception as e:
        prof = {"error": str(e)}
    if prof.get("error"):
        st.warning(f"Company profile unavailable: {prof.get('error')}")
    ov = market_extras.get_asset_override(conn, ticker)
    desc = ov.get("description") or prof.get("longBusinessSummary") or prof.get("description") or ""
    if desc:
        st.markdown(
            f'<div style="border:1px solid #d6e0ea; border-radius:10px; padding:14px 16px; '
            f'background:rgba(255,255,255,0.93); line-height:1.6;">{desc}</div>',
            unsafe_allow_html=True)
    else:
        st.info("No company description available yet. The instructor can add one via Admin → Settings → asset override JSON "
                "(e.g. {\"description\": \"...\"}).")
    facts = []
    def add(label, val):
        if val not in (None, ""):
            facts.append({"Field": label, "Value": str(val)})
    add("Company", prof.get("longName") or asset.get("name"))
    add("Sector", ov.get("sector") or prof.get("sector") or asset.get("sector"))
    add("Industry", ov.get("industry") or prof.get("industry") or asset.get("sector"))
    add("Country", prof.get("country"))
    city_state = ", ".join([str(x) for x in [prof.get("city"), prof.get("state")] if x])
    add("Headquarters", ov.get("headquarters") or city_state)
    add("Exchange", ov.get("exchange") or prof.get("exchange"))
    emp = prof.get("fullTimeEmployees")
    if emp:
        add("Employees", f"{int(float(emp)):,}")
    add("Website", ov.get("website") or prof.get("website"))
    add("Founded", ov.get("founded"))
    if facts:
        st.dataframe(pd.DataFrame(facts), hide_index=True, use_container_width=True)
    if prof.get("source"):
        st.caption(f"Profile source: {prof.get('source')} | fetched {prof.get('fetched_at', 'n/a')} | snapshot data may be delayed.")


def show_etf_intro(conn, ticker, asset):
    st.markdown("### ETF Introduction")
    try:
        f = market_extras.get_company_profile(conn, ticker, asset_row=asset.to_dict())
    except Exception as e:
        f = {"error": str(e)}
    ov = market_extras.get_asset_override(conn, ticker)
    style = ov.get("style") or asset.get("style") or f.get("category") or "n/a"
    focus = ov.get("market_focus") or asset.get("market_focus") or asset.get("country_or_sector") or "n/a"
    bench = ov.get("benchmark_index") or asset.get("benchmark_index") or "n/a"
    c1, c2, c3 = st.columns(3)
    c1.markdown(f"**Style**  \n{style}")
    c2.markdown(f"**Market focus**  \n{focus}")
    c3.markdown(f"**Benchmark index**  \n{bench}")
    facts = []
    def add(label, val):
        if val not in (None, ""):
            facts.append({"Field": label, "Value": str(val)})
    add("Fund name", f.get("longName") or asset.get("name"))
    add("Asset class", ov.get("asset_class") or asset.get("asset_class"))
    add("Sector / theme", ov.get("sector") or asset.get("sector"))
    add("Fund family", ov.get("fundFamily") or f.get("fundFamily"))
    add("Category", ov.get("category") or f.get("category"))
    er = ov.get("expenseRatio") or f.get("netExpenseRatio") or f.get("expenseRatio")
    if er not in (None, ""):
        try:
            er_v = float(er)
            facts.append({"Field": "Expense ratio", "Value": f"{er_v:,.2f}% p.a." if er_v < 5 else f"{er_v*100:,.2f}% p.a."})
        except Exception:
            pass
    aum = ov.get("totalAssets") or f.get("totalAssets")
    if aum not in (None, ""):
        try:
            av = float(aum)
            facts.append({"Field": "AUM / net assets", "Value": f"${av/1e9:,.2f}B" if av >= 1e9 else f"${av/1e6:,.1f}M"})
        except Exception:
            pass
    add("Inception date", ov.get("inceptionDate") or f.get("inceptionDate") or f.get("fundInceptionDate"))
    add("Legal type", f.get("legalType"))
    add("Website", ov.get("website") or f.get("website"))
    if facts:
        st.dataframe(pd.DataFrame(facts), hide_index=True, use_container_width=True)
    desc = ov.get("description") or f.get("longBusinessSummary") or ""
    if desc:
        st.markdown(
            f'<div style="border:1px solid #d6e0ea; border-radius:10px; padding:12px 15px; '
            f'background:rgba(255,255,255,0.93); line-height:1.6;">{desc}</div>',
            unsafe_allow_html=True)
    st.caption("ETF metadata is curated / cached; the instructor can override Style, Market focus, Benchmark index or Description "
               "via Admin → Settings → asset override JSON.")


def show_peer_comparison(conn, ticker, asset):
    st.markdown("### Industry Peer Financial Ratios")
    try:
        with st.spinner("Loading industry peer ratios…"):
            rows = market_extras.get_peer_ratios(conn, ticker)
    except Exception as e:
        st.info(f"Peer comparison unavailable: {e}")
        return
    label = market_extras.peer_label(rows, ticker)
    st.caption(f"Peer group: {label or asset.get('sector') or 'same industry'} | Source: Yahoo Finance via yfinance (cached 24h, snapshot data).")
    if len(rows) <= 1:
        st.info("No peer companies configured for this stock yet.")
        return
    metrics = market_extras.PEER_METRICS
    table_rows = []
    for r in rows:
        tr = {"Ticker": r["Ticker"], "Company": r["Company"]}
        for key, lbl, kind in metrics:
            tr[lbl] = _fmt_ratio(lbl, kind, r.get(lbl))
        table_rows.append(tr)
    tdf = pd.DataFrame(table_rows)
    # highlight selected stock row
    try:
        st.dataframe(tdf.style.apply(
            lambda row: ["background-color: #fff3cd; font-weight: 700" if row["Ticker"] == ticker.upper() else "" for _ in row],
            axis=1), use_container_width=True, hide_index=True)
    except Exception:
        st.dataframe(tdf, use_container_width=True, hide_index=True)

    try:
        import plotly.graph_objects as go
    except Exception:
        return

    def bar_chart(metric_label, kind, height=300, title_suffix=""):
        vals, labels = [], []
        for r in rows:
            v = r.get(metric_label)
            if v is None or (isinstance(v, float) and (np.isnan(v) or np.isinf(v))):
                continue
            vv = float(v)
            vals.append(vv)
            labels.append(f"{r['Ticker']}")
        if not vals:
            st.info(f"No data available for {metric_label}.")
            return
        colors = ["#ed7d31" if lab == ticker.upper() else "#2e75b6" for lab in labels]
        fig = go.Figure(data=[go.Bar(
            x=labels, y=vals, marker_color=colors,
            text=[_fmt_ratio(metric_label, kind, v) for v in vals], textposition="outside",
            hovertemplate="%{x}<br>" + metric_label + ": %{text}<extra></extra>")])
        fig.update_layout(title=f"{metric_label}{title_suffix}", height=height,
                          margin=dict(t=50, b=35, l=40, r=20), showlegend=False)
        st.plotly_chart(fig, use_container_width=True)

    st.write("**Chart explorer**")
    metric_options = {lbl: kind for key, lbl, kind in metrics}
    sel_metric = st.selectbox("Select a financial ratio to compare", list(metric_options.keys()), key=f"peer_metric_{ticker}")
    bar_chart(sel_metric, metric_options[sel_metric], height=340, title_suffix=" — peer comparison")

    st.write("**Key ratio charts**")
    chart_metrics = ["P/E (TTM)", "P/B", "ROE", "Net Margin"]
    available_chart = [m for m in chart_metrics if any(r.get(m) is not None for r in rows)]
    for i in range(0, len(available_chart), 2):
        cols = st.columns(2)
        for j, m in enumerate(available_chart[i:i + 2]):
            with cols[j]:
                bar_chart(m, metric_options[m], height=270)


def render_macro_page(conn):
    st.subheader("Macroeconomic Indicators (FRED)")
    st.caption("Key US macroeconomic indicators from FRED (Federal Reserve Bank of St. Louis). "
               "Data is cached for 24 hours; latest observations may lag releases.")
    with st.spinner("Loading FRED macro indicators…"):
        data = macro_data.get_all_macro(conn)
    def card_metric(sid, col):
        p = data.get(sid) or {}
        latest = p.get("latest")
        chg = p.get("change")
        unit = p.get("unit")
        if latest is None:
            col.metric(p.get("label", sid), "n/a")
            return
        delta = None
        if chg is not None:
            try:
                if unit == "%":
                    delta = f"{chg:+.2f} pp"
                elif unit == "pp":
                    delta = f"{chg:+.2f} pp"
                elif unit == "k jobs":
                    delta = f"{chg:+,.1f}k"
                elif unit == "$/bbl":
                    delta = f"{chg:+,.2f}"
                else:
                    delta = f"{chg:+,.2f}"
            except Exception:
                delta = None
        col.metric(p.get("label", sid), macro_data.format_macro_value(p, latest), delta=delta,
                   help=(p.get("desc") or "") + (f" (as of {p.get('latest_date')})" if p.get("latest_date") else ""))
    st.write("**Key indicators**")
    key = macro_data.KEY_MACRO
    for i in range(0, len(key), 4):
        cols = st.columns(4)
        for j, sid in enumerate(key[i:i + 4]):
            card_metric(sid, cols[j])
    # all indicators table
    st.write("**All indicators**")
    rows = []
    for m in macro_data.MACRO_SERIES:
        p = data.get(m["id"]) or {}
        if p.get("error") or p.get("latest") is None:
            rows.append({"Category": m["category"], "Indicator": m["label"], "Latest": "n/a",
                         "Previous": "n/a", "Change": "n/a", "Unit": m["unit"],
                         "Data date": "-", "Frequency": m["freq"], "Description": m["desc"]})
            continue
        chg = p.get("change")
        chg_s = ""
        if chg is not None:
            try:
                if m["unit"] in ("%", "pp"):
                    chg_s = f"{chg:+.2f} pp"
                elif m["unit"] == "k jobs":
                    chg_s = f"{chg:+,.1f}k"
                elif m["unit"] == "$/bbl":
                    chg_s = f"${chg:+,.2f}"
                else:
                    chg_s = f"{chg:+,.2f}"
            except Exception:
                chg_s = ""
        rows.append({"Category": m["category"], "Indicator": m["label"],
                     "Latest": macro_data.format_macro_value(p),
                     "Previous": macro_data.format_macro_value(p, p.get("previous")),
                     "Change": chg_s, "Unit": m["unit"], "Data date": p.get("latest_date"),
                     "Frequency": m["freq"], "Description": m["desc"]})
    st.dataframe(pd.DataFrame(rows), use_container_width=True, hide_index=True)
    st.write("**Indicator chart explorer**")
    labels = {f"{m['label']} ({m['id']}) — {m['category']}": m["id"] for m in macro_data.MACRO_SERIES}
    sel = st.selectbox("Select indicator", list(labels.keys()), key="macro_indicator_sel")
    sid = labels[sel]
    p = data.get(sid) or {}
    if p.get("latest") is None:
        st.info(f"Data unavailable for {sid}: {p.get('error', 'unknown error')}")
    else:
        st.caption(p.get("desc") or "")
        period = st.radio("Period", ["1Y", "3Y", "5Y", "10Y"], index=2, horizontal=True, key="macro_period")
        years = {"1Y": 1, "3Y": 3, "5Y": 5, "10Y": 10}[period]
        try:
            import plotly.graph_objects as go
            df = pd.DataFrame({"Date": pd.to_datetime(p["dates"]), "Value": p["values"]})
            cutoff = df["Date"].max() - pd.DateOffset(years=years)
            df = df[df["Date"] >= cutoff]
            fig = go.Figure(data=[go.Scatter(x=df["Date"], y=df["Value"], mode="lines",
                                             line=dict(color="#1f3864", width=2), name=p["label"])])
            fig.update_layout(title=f"{p['label']} — last {period}", height=420,
                              xaxis_title="Date", yaxis_title=p.get("unit", ""),
                              margin=dict(t=55, b=40, l=45, r=20))
            if p.get("unit") == "pp":
                fig.add_hline(y=0, line_color="#c00000", line_dash="dash", line_width=1)
            st.plotly_chart(fig, use_container_width=True)
        except Exception as e:
            st.info(f"Chart unavailable: {e}")
        st.caption(f"Latest: {macro_data.format_macro_value(p)} ({p.get('latest_date')}) | "
                   f"Fetched: {p.get('fetched_at', 'n/a')} | Source: FRED {sid}")


def render_worldbank_page(conn):
    st.subheader("Global Macroeconomic Rankings (World Bank)")
    st.caption("World Bank World Development Indicators — country rankings, world map and trends. "
               "Data is annual and cached; some countries/years may be missing. "
               "Note: cultural indices such as individualism are not part of World Bank data.")
    codes = {meta["label"]: code for code, meta in worldbank_data.WORLD_BANK_INDICATORS.items()}
    sel_label = st.selectbox("Select World Bank indicator", list(codes.keys()), key="wb_indicator_sel")
    code = codes[sel_label]
    with st.spinner("Loading World Bank data…"):
        payload, meta = worldbank_data.get_wb_indicator(conn, code)
    if not payload or payload.get("error") or not payload.get("rows"):
        st.info(f"World Bank data unavailable for {sel_label}: {(payload or {}).get('error', 'no rows')}")
        return
    years = payload.get("years") or []
    if not years:
        st.info("No years available.")
        return
    year = st.selectbox("Year", years, index=0, key="wb_year_sel")
    rows = [r for r in payload["rows"] if int(r[2]) == int(year)]
    df = pd.DataFrame(rows, columns=["ISO3", "Country", "Year", "Value"]).sort_values("Value", ascending=False).reset_index(drop=True)
    df["Rank"] = df.index + 1
    fmt = meta["format"]
    df_disp = df[["Rank", "Country", "ISO3", "Value"]].copy()
    df_disp["Value"] = df_disp["Value"].apply(lambda v: worldbank_data.format_wb_value(v, fmt))
    # headline metrics
    if len(df):
        top = df.iloc[0]; bottom = df.iloc[-1]
        c1, c2, c3, c4 = st.columns(4)
        c1.metric("Countries / economies", f"{len(df)}")
        c2.metric("Highest", f"{top['Country']}: {worldbank_data.format_wb_value(top['Value'], fmt)}")
        c3.metric("Lowest", f"{bottom['Country']}: {worldbank_data.format_wb_value(bottom['Value'], fmt)}")
        med = float(df["Value"].median())
        c4.metric("Median", worldbank_data.format_wb_value(med, fmt))
    try:
        import plotly.graph_objects as go
        # Choropleth map
        fig_map = go.Figure(data=[go.Choropleth(
            locations=df["ISO3"], z=df["Value"].astype(float),
            text=df["Country"], locationmode="ISO-3",
            colorscale="YlGnBu", marker_line_color="white", marker_line_width=0.4,
            colorbar=dict(title=meta["unit"]),
            hovertemplate="%{text}<br>" + meta["label"] + ": %{z:,.2f}<extra></extra>")])
        fig_map.update_layout(title=f"{meta['label']} by country ({year})", height=500,
                              margin=dict(t=55, b=10, l=10, r=10),
                              geo=dict(showframe=False, projection_type="natural earth"))
        st.plotly_chart(fig_map, use_container_width=True)
        # Top / bottom bar chart
        n = min(12, len(df))
        top_df = df.head(n)
        bot_df = df.tail(n).sort_values("Value")
        bcol1, bcol2 = st.columns(2)
        with bcol1:
            fig_top = go.Figure(data=[go.Bar(x=top_df["Value"], y=top_df["Country"], orientation="h",
                                             marker_color="#2e75b6",
                                             hovertemplate="%{y}<br>" + meta["label"] + ": %{x:,.2f}<extra></extra>")])
            fig_top.update_layout(title=f"Top {n} — {year}", height=380, yaxis=dict(autorange="reversed"),
                                  margin=dict(t=50, b=30, l=120, r=20))
            st.plotly_chart(fig_top, use_container_width=True)
        with bcol2:
            fig_bot = go.Figure(data=[go.Bar(x=bot_df["Value"], y=bot_df["Country"], orientation="h",
                                             marker_color="#c55a11",
                                             hovertemplate="%{y}<br>" + meta["label"] + ": %{x:,.2f}<extra></extra>")])
            fig_bot.update_layout(title=f"Bottom {n} — {year}", height=380, yaxis=dict(autorange="reversed"),
                                  margin=dict(t=50, b=30, l=120, r=20))
            st.plotly_chart(fig_bot, use_container_width=True)
    except Exception as e:
        st.info(f"Charts unavailable: {e}")
    st.write("**Country trend**")
    clist = df["ISO3"].tolist()
    iso = st.selectbox("Select country for historical trend", clist,
                       format_func=lambda x: f"{df.loc[df.ISO3 == x, 'Country'].iloc[0]} ({x})",
                       key="wb_country_sel")
    if iso:
        trend_rows = [r for r in payload["rows"] if r[0] == iso]
        tdf = pd.DataFrame(trend_rows, columns=["ISO3", "Country", "Year", "Value"]).sort_values("Year")
        try:
            import plotly.graph_objects as go
            fig = go.Figure(data=[go.Scatter(x=tdf["Year"], y=tdf["Value"], mode="lines+markers",
                                             line=dict(color="#1f3864", width=2),
                                             hovertemplate="%{x}<br>" + meta["label"] + ": %{y:,.2f}<extra></extra>")])
            fig.update_layout(title=f"{tdf['Country'].iloc[0]} — {meta['label']}", height=380,
                              xaxis_title="Year", yaxis_title=meta["unit"],
                              margin=dict(t=55, b=40, l=45, r=20))
            st.plotly_chart(fig, use_container_width=True)
        except Exception:
            st.dataframe(tdf, use_container_width=True, hide_index=True)
    st.write(f"**Full ranking — {meta['label']} ({year})**")
    st.dataframe(df_disp, use_container_width=True, hide_index=True)
    st.caption(f"Source: World Bank WDI indicator {code} | Fetched: {payload.get('fetched_at', 'n/a')} "
               f"| Available years: {years[0]} down to {years[-1]}")


def show_weight_pie(conn, account_id, height=360):
    try:
        import plotly.graph_objects as go
    except Exception:
        st.info("Install plotly to view the average-weighting pie chart.")
        return
    aw = export_data.average_class_weights(conn, account_id)
    if len(aw) == 0:
        st.info("No asset-class weight history yet.")
        return
    fig = go.Figure(data=[go.Pie(
        labels=aw["Asset_Class"], values=aw["Share"], hole=0.42,
        textinfo="label+percent", hovertemplate="%{label}<br>Share: %{percent}<extra></extra>",
        marker=dict(line=dict(color="#ffffff", width=1.5)))])
    title = "Average Portfolio Weighting by Asset Class"
    if bool(aw["Has_Short"].any()):
        title += " (gross exposure shares; shorts included)"
    fig.update_layout(title=title, height=height, margin=dict(t=50, b=20, l=20, r=20),
                      legend=dict(orientation="h", y=-0.05))
    st.plotly_chart(fig, use_container_width=True)


def show_daily_pnl_bar(conn, account_id, height=320):
    try:
        import plotly.graph_objects as go
    except Exception:
        st.info("Install plotly to view the daily gain/loss bar chart.")
        return
    pnl = export_data.daily_pnl_frame(conn, account_id)
    if len(pnl) == 0:
        st.info("No daily gain/loss history yet.")
        return
    colors = ["#2ca02c" if v >= 0 else "#d62728" for v in pnl["Daily_PnL"].values]
    fig = go.Figure(data=[go.Bar(
        x=pnl["Date"], y=pnl["Daily_PnL"], marker_color=colors,
        hovertemplate="%{x}<br>Daily P&L: $%{y:,.2f}<extra></extra>", name="Daily P&L")])
    fig.update_layout(title="Daily Gain / Loss ($)", height=height, xaxis_title="Date",
                      yaxis_title="Daily P&L ($)", bargap=0.15,
                      margin=dict(t=50, b=40, l=40, r=20))
    fig.add_hline(y=0, line_color="#333333", line_width=0.8)
    st.plotly_chart(fig, use_container_width=True)


def show_candlestick(conn, ticker):
    try:
        import plotly.graph_objects as go
        from plotly.subplots import make_subplots
    except Exception:
        st.info("Install plotly to view the candlestick chart.")
        return
    range_label = st.radio("Chart period", ["1M", "3M", "6M", "1Y", "2Y", "Max"],
                           index=2, horizontal=True, key=f"candle_range_{ticker}")
    days_map = {"1M": 22, "3M": 63, "6M": 126, "1Y": 252, "2Y": 504, "Max": 2000}
    n_days = days_map.get(range_label, 252)
    hist = market_extras.price_history(conn, ticker, days=max(n_days + 220, 450), ohlc=True)
    if len(hist) == 0:
        st.info("No price history available for candlestick chart.")
        return
    hist["SMA 50"] = hist["close"].rolling(50).mean()
    hist["LMA 200"] = hist["close"].rolling(200).mean()
    plot_df = hist.tail(n_days).copy()
    fig = make_subplots(rows=2, cols=1, shared_xaxes=True,
                        vertical_spacing=0.04, row_heights=[0.76, 0.24])
    fig.add_trace(go.Candlestick(
        x=plot_df["date"], open=plot_df["open"], high=plot_df["high"],
        low=plot_df["low"], close=plot_df["close"], name=ticker,
        increasing_line_color="#26a69a", increasing_fillcolor="#26a69a",
        decreasing_line_color="#ef5350", decreasing_fillcolor="#ef5350"), row=1, col=1)
    if plot_df["SMA 50"].notna().any():
        fig.add_trace(go.Scatter(x=plot_df["date"], y=plot_df["SMA 50"], mode="lines",
                                 name="SMA 50", line=dict(color="#f39c12", width=1.3)), row=1, col=1)
    if plot_df["LMA 200"].notna().any():
        fig.add_trace(go.Scatter(x=plot_df["date"], y=plot_df["LMA 200"], mode="lines",
                                 name="LMA 200", line=dict(color="#2980b9", width=1.3)), row=1, col=1)
    if "volume" in plot_df.columns and plot_df["volume"].notna().any():
        vcolors = ["#26a69a" if c >= o else "#ef5350"
                   for c, o in zip(plot_df["close"], plot_df["open"])]
        fig.add_trace(go.Bar(x=plot_df["date"], y=plot_df["volume"], name="Volume",
                             marker_color=vcolors, opacity=0.75), row=2, col=1)
    fig.update_layout(
        title=f"{ticker} — Daily Candlestick Chart ({range_label})",
        height=560, xaxis_rangeslider_visible=False, hovermode="x unified",
        legend=dict(orientation="h", yanchor="bottom", y=1.01, x=0, xanchor="left"),
        margin=dict(t=55, b=35, l=45, r=20), template="plotly_white")
    fig.update_yaxes(title_text="Price ($)", row=1, col=1)
    fig.update_yaxes(title_text="Volume", row=2, col=1)
    st.plotly_chart(fig, use_container_width=True)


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
    st.markdown(_logo_html("login-logo-wrap"), unsafe_allow_html=True)
    st.title("AF5353 Simulation Trading")
    st.caption("Student virtual trading platform — login with your account ID and password")
    with st.form("login_form"):
        acc_input = st.text_input("Account ID (e.g. S001 / T001)")
        pw_input = st.text_input("Password", type="password")
        submitted = st.form_submit_button("Login")
    if submitted:
        conn = get_conn()
        row = conn.execute("SELECT * FROM accounts WHERE account_id=?", (acc_input.strip(),)).fetchone()
        if row is None or not row["password_hash"] or not init_db.verify_password(pw_input, row["password_hash"]):
            conn.close()
            st.error("Invalid account ID or password.")
        elif not row["active"]:
            conn.close()
            st.error("Account is inactive.")
        else:
            sid = None
            if row["role"] == "student":
                try:
                    sid = activity_tracking.start_session(conn, row["account_id"])
                except Exception:
                    sid = None
            conn.close()
            st.session_state["account_id"] = row["account_id"]
            st.session_state["display_name"] = row["display_name"]
            st.session_state["role"] = row["role"]
            st.session_state["_login_session_id"] = sid
            st.rerun()
    st.stop()

account_id = st.session_state["account_id"]
conn = get_conn()
acc = db.get_account(conn, account_id)
if st.session_state.get("_login_session_id"):
    try:
        activity_tracking.touch_session(conn, st.session_state["_login_session_id"])
    except Exception:
        pass

# ---------------------------------------------------------------------------
# Sidebar navigation
# ---------------------------------------------------------------------------
st.sidebar.markdown(_logo_html(), unsafe_allow_html=True)
st.sidebar.title("AF5353 Trading")
st.sidebar.write(f"**{acc['display_name']}**")
st.sidebar.write(f"ID: `{acc['account_id']}` | Role: `{acc['role']}`")
if acc.get("class_id"):
    st.sidebar.write(f"Class: `{acc.get('class_id')}`")
if st.sidebar.button("Logout"):
    if st.session_state.get("_login_session_id"):
        try:
            activity_tracking.end_session(conn, st.session_state["_login_session_id"])
        except Exception:
            pass
    st.session_state.clear()
    conn.close()
    st.rerun()

pages = ["Dashboard", "Asset Detail", "Macro Indicators", "Global Macro (World Bank)",
         "Expert & Teacher Trades", "History", "Performance Report", "Class & Group", "Leaderboard"]
if acc["can_trade"] == 1:
    pages.insert(1, "Trade")
if acc["role"] == "student":
    pages.insert(pages.index("Trade") + 1 if "Trade" in pages else 2, "Group Approvals")
if acc["role"] == "admin":
    pages.insert(-1, "Approvals")
    pages.insert(pages.index("Admin") if "Admin" in pages else len(pages), "Teacher Rebalance")
    pages.append("Admin")
if acc["role"] == "ta":
    pages = ["TA Inbox", "Asset Detail", "Macro Indicators", "Global Macro (World Bank)",
             "Expert & Teacher Trades", "Leaderboard"]
if acc["role"] in ("student", "test_student", "admin"):
    pages.insert(pages.index("History"), "Messages")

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
    c_left, c_right = st.columns(2)
    with c_left:
        show_weight_pie(conn, account_id, height=340)
    with c_right:
        show_daily_pnl_bar(conn, account_id, height=340)
    st.caption("Go to **Performance Report** for Brinson attribution, daily asset-class weights, "
               "daily gain/loss, per-trade P&L and the downloadable PDF report.")

    st.subheader("Download my account data")
    st.caption("Excel file contains: Daily_Portfolio (portfolio value changes, daily/cumulative returns vs benchmark), "
               "Daily_Asset_Class (weight, net value, daily return per asset class), Daily_Class_Wide, "
               "Trades (realized & unrealized P&L per trade) and Latest_Holdings.")
    excel_bytes = build_daily_balance_excel(conn, account_id)
    st.download_button(
        "Download account Excel (4 data sheets + holdings)",
        data=excel_bytes,
        file_name=f"account_data_{account_id}.xlsx",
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
    render_news(items, conn=conn)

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
    if str(asset.get("asset_type") or "").lower() == "stock":
        show_company_background(conn, ticker, asset)
    else:
        show_etf_intro(conn, ticker, asset)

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

        st.write("**Daily Candlestick Chart**")
        show_candlestick(conn, ticker)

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

    if str(asset.get("asset_type") or "").lower() == "stock":
        show_peer_comparison(conn, ticker, asset)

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
    render_news(items, f"No recent news found for {ticker}.", conn=conn)

# ---------------------------------------------------------------------------
# Macro Indicators (FRED)
# ---------------------------------------------------------------------------
elif page == "Macro Indicators":
    render_macro_page(conn)

# ---------------------------------------------------------------------------
# Global Macro (World Bank)
# ---------------------------------------------------------------------------
elif page == "Global Macro (World Bank)":
    render_worldbank_page(conn)

# ---------------------------------------------------------------------------
# Trade
# ---------------------------------------------------------------------------
elif page == "Trade":
    if acc["can_trade"] != 1:
        st.error("This account can only view the portfolio (trading disabled).")
    else:
        gt_active = acc["role"] == "student" and group_trading.is_active(conn)
        gt_group = (acc.get("group_id") or "").strip() if acc["role"] == "student" else ""
        gt_n, gt_eligible, gt_required = (group_trading.required_approvals_for_group(conn, gt_group)
                                          if gt_active else (0, 0, 0))
        gt_flash = st.session_state.pop("_gt_flash", None)
        if gt_flash:
            kind, msg = gt_flash
            (st.success if kind == "success" else st.info if kind == "info" else st.error)(msg)
        if gt_active:
            if not gt_group:
                st.warning("GROUP TRADING IS ACTIVE — but your account has no Group ID assigned. "
                           "Please contact your instructor before trading.")
            elif gt_n < 2:
                st.warning(f"GROUP TRADING IS ACTIVE — your group '{gt_group}' has fewer than 2 students; "
                           "orders cannot be approved. Contact your instructor.")
            else:
                st.warning(f"GROUP TRADING IS ACTIVE — your order will NOT execute immediately. It becomes a pending "
                           f"order and needs approval by a majority of other group members "
                           f"({gt_required} of {gt_eligible} other member(s) in group '{gt_group}'). "
                           "The execution price is frozen at submission time.")
        assets = get_assets(conn)
        latest_date = latest_price_date(conn)
        is_test_account = acc["role"] == "test_student"
        is_hist_account = acc["role"] in ("test_student", "admin")
        if is_hist_account:
            min_date = (config.TEST_STUDENT_HISTORY_START if is_test_account
                        else config.STUDENT_HISTORY_START)
            if is_test_account:
                st.caption("TEST STUDENT ACCOUNT: historical trading enabled (backdated orders at historical closing prices).")
            else:
                st.caption(f"TEACHER ACCOUNT: historical trading enabled from {min_date} "
                           "(backdated orders at historical closing prices; later history is rebuilt automatically).")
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
        st.caption(f"Financing costs: short borrow fee {float(config.SHORT_BORROW_RATE_ANNUAL)*100:.1f}%/year on short market value; "
                   f"margin financing cost {float(config.MARGIN_FINANCING_RATE_ANNUAL)*100:.1f}%/year on leveraged exposure above equity, accrued daily.")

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

        submit_label = "Submit order for group approval" if gt_active else "Submit trade"
        if st.button(submit_label):
            if trade_date is None:
                st.error("No price data available.")
            elif len((trading_log or "").strip()) < config.TRADING_LOG_MIN_CHARS:
                st.error(f"Trading log required: please write at least {config.TRADING_LOG_MIN_CHARS} "
                         "characters explaining why you are trading.")
            elif gt_active:
                res = group_trading.submit_pending_order(conn, account_id, ticker, side, int(qty),
                                                         trading_log.strip())
                if res.get("success"):
                    st.session_state["_gt_flash"] = (
                        "success",
                        f"Pending order #{res['pending_order_id']} submitted for group approval: "
                        f"{side} {qty} {ticker} at frozen price ${res['price']:,.4f} "
                        f"(reference close ${res['reference_price']:,.4f}). "
                        f"Needs {res['required_approvals']} approval(s) from {res['eligible_voters']} other group member(s). "
                        "Go to Group Approvals to track it; other group members will vote there."
                    )
                    st.rerun()
                else:
                    st.error(res.get("error") or "Could not submit pending order.")
            else:
                res = trading.execute_order(conn, account_id, ticker, side, int(qty), trade_date,
                                            trading_log=trading_log.strip(), require_log=True)
                if res.get("success"):
                    if is_hist_account:
                        try:
                            replay_engine.replay_account_history(conn, account_id)
                        except Exception as e:
                            st.warning(f"Trade executed but history rebuild warning: {type(e).__name__}: {e}")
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

        if acc["role"] == "student":
            my_orders = group_trading.list_pending_for_student(conn, account_id)
            if my_orders:
                st.subheader("My Group Orders (pending / history)")
                for o in my_orders[:30]:
                    votes = group_trading.get_votes(conn, o["pending_order_id"])
                    title = (f"#{o['pending_order_id']} [{o['status'].upper()}] {o['side']} {o['quantity']} "
                             f"{o['ticker']} @ ${float(o['price']):,.4f} — {o['order_date']} "
                             f"({o['approvals_count']}/{o['required_approvals']} approvals)")
                    with st.expander(title, expanded=(o["status"] == "pending")):
                        st.write(f"Trading log: {o.get('trading_log') or o.get('note') or ''}")
                        if o.get("failure_reason"):
                            st.caption(f"Reason / status: {o['failure_reason']}")
                        if o.get("exec_date") and o.get("exec_trade_id"):
                            st.caption(f"Executed on {o['exec_date']} as trade #{o['exec_trade_id']} at frozen price.")
                        if votes:
                            st.write("Votes: " + "; ".join(
                                f"{v['voter_id']} → {v['vote']}" + (f" ({v['note']})" if v.get("note") else "")
                                for v in votes))
                        else:
                            st.caption("No votes yet.")
                        if o["status"] == "pending":
                            creason = st.text_input("Cancellation note (optional)", key=f"cancel_note_{o['pending_order_id']}")
                            if st.button("Cancel pending order", key=f"cancel_order_{o['pending_order_id']}"):
                                cres = group_trading.cancel_pending_order(conn, o["pending_order_id"], account_id, creason)
                                if cres.get("success"):
                                    st.session_state["_gt_flash"] = ("info", f"Pending order #{o['pending_order_id']} cancelled.")
                                    st.rerun()
                                else:
                                    st.error(cres.get("error"))

# ---------------------------------------------------------------------------
# Group Approvals (students vote on group members' pending orders)
# ---------------------------------------------------------------------------
elif page == "Group Approvals":
    st.subheader("Group Trading — Approvals")
    gt_flash = st.session_state.pop("_gt_flash", None)
    if gt_flash:
        kind, msg = gt_flash
        (st.success if kind == "success" else st.info if kind == "info" else st.error)(msg)
    if not group_trading.is_active(conn):
        st.info("Group trading is not active. Student orders currently execute directly; "
                "the teacher can enable approval mode in Admin → Start Group Trading.")
    else:
        my_group = (acc.get("group_id") or "").strip()
        if not my_group:
            st.warning("You have no Group ID assigned. Please contact your instructor.")
        else:
            n_mem, eligible, required = group_trading.required_approvals_for_group(conn, my_group)
            st.caption(f"Your group: **{my_group}** | Members: {n_mem} | To approve an order you need a majority of "
                       f"other members: **{required} of {eligible}** approval(s). Rejection requires a reason.")
            queue = group_trading.approval_queue(conn, account_id)
            st.write("**Pending orders from your group awaiting your vote**")
            if not queue:
                st.info("No pending orders need your vote right now. Only other members' orders appear here; "
                        "you cannot vote on your own orders.")
            for o in queue:
                with st.expander(
                        f"Order #{o['pending_order_id']} — {o.get('proposer_name') or o['account_id']}: "
                        f"{o['side']} {o['quantity']} {o['ticker']} @ ${float(o['price']):,.4f}", expanded=True):
                    st.write(f"Submitted: {o['order_date']} | Frozen execution price: **${float(o['price']):,.4f}** "
                             f"(reference close ${float(o.get('reference_price') or o['price']):,.4f})")
                    st.write(f"Trading log: {o.get('trading_log') or ''}")
                    st.caption(f"Approvals: {o['approvals_count']}/{o['required_approvals']} required | "
                               f"Rejections: {o['rejections_count']} | Eligible other members: {o['eligible_voters']}")
                    votes = group_trading.get_votes(conn, o["pending_order_id"])
                    if votes:
                        st.caption("Votes so far: " + "; ".join(
                            f"{v['voter_id']} → {v['vote']}" + (f" ({v['note']})" if v.get("note") else "")
                            for v in votes))
                    note = st.text_input("Note / reason (required for rejection)", key=f"gt_vote_note_{o['pending_order_id']}")
                    vc1, vc2 = st.columns(2)
                    if vc1.button("Approve order", key=f"gt_approve_{o['pending_order_id']}"):
                        res = group_trading.cast_vote(conn, o["pending_order_id"], account_id, "approve", note)
                        if res.get("success"):
                            st.session_state["_gt_flash"] = ("success", res.get("message") or "Vote recorded.")
                            st.rerun()
                        else:
                            st.error(res.get("error"))
                    if vc2.button("Reject order", key=f"gt_reject_{o['pending_order_id']}"):
                        if not note.strip():
                            st.error("Please write a reason in the note box before rejecting.")
                        else:
                            res = group_trading.cast_vote(conn, o["pending_order_id"], account_id, "reject", note)
                            if res.get("success"):
                                st.session_state["_gt_flash"] = ("info", res.get("message") or "Rejection recorded.")
                                st.rerun()
                            else:
                                st.error(res.get("error"))
            st.markdown("---")
            st.write("**All group orders and vote history**")
            hist = group_trading.list_group_orders(conn, my_group)
            if not hist:
                st.info("No group orders yet.")
            for o in hist:
                status_icon = {"pending": "⏳", "executed": "✅", "rejected": "❌", "cancelled": "🚫", "failed": "⚠️"}.get(o["status"], "")
                with st.expander(
                        f"{status_icon} #{o['pending_order_id']} [{o['status']}] {o['account_id']} "
                        f"{o['side']} {o['quantity']} {o['ticker']} @ ${float(o['price']):,.4f} — "
                        f"{o['approvals_count']}/{o['required_approvals']} approvals"):
                    st.write(f"Order date: {o['order_date']} | Trading log: {o.get('trading_log') or ''}")
                    if o.get("exec_date"):
                        st.caption(f"Execution date: {o['exec_date']} | Trade ID: {o.get('exec_trade_id') or '-'}")
                    if o.get("failure_reason"):
                        st.caption(f"Reason: {o['failure_reason']}")
                    if o.get("cancel_reason"):
                        st.caption(f"Cancellation note: {o['cancel_reason']}")
                    if o["votes"]:
                        for v in o["votes"]:
                            st.caption(f"{v['voted_at']} · {v['voter_id']} → {v['vote']}"
                                       + (f" · {v['note']}" if v.get("note") else ""))
                    else:
                        st.caption("No votes yet.")

# ---------------------------------------------------------------------------
# Expert & Teacher daily rebalances (visible to students / all roles)
# ---------------------------------------------------------------------------
elif page == "Expert & Teacher Trades":
    st.subheader("Expert & Teacher Daily Rebalances")
    st.caption("Daily rebalances of all virtual expert / AI traders and the teacher account (T001). "
               "Students can review every trade, the rationale / trading log, and the resulting holdings and weights.")
    expert_rows = [db._rowdict(r) for r in conn.execute(
        "SELECT account_id, display_name, role, strategy_type, strategy_description FROM accounts "
        "WHERE active=1 AND (role IN ('virtual_expert','virtual_ai') OR account_id='T001') ORDER BY account_id").fetchall()]
    expert_ids = [r["account_id"] for r in expert_rows]
    name_map = {r["account_id"]: r["display_name"] for r in expert_rows}
    latest_dt = latest_price_date(conn)
    min_dt = conn.execute("SELECT MIN(date) AS d FROM prices").fetchone()["d"]
    etabs = st.tabs(["Daily Rebalance Trades", "Daily Holdings & Weights", "Trader Profiles"])
    with etabs[0]:
        opts = ["All Experts & Teacher"] + [f"{aid} — {name_map.get(aid,'')}" for aid in expert_ids]
        sel = st.selectbox("Trader filter", opts, key="et_trader_filter")
        sel_ids = expert_ids if sel == "All Experts & Teacher" else [sel.split(" — ")[0]]
        default_start = max(pd.to_datetime(min_dt).date(),
                            (pd.to_datetime(latest_dt) - pd.Timedelta(days=21)).date()) if latest_dt else pd.to_datetime(min_dt).date()
        dc1, dc2 = st.columns(2)
        d_from = dc1.date_input("From date", value=default_start, min_value=pd.to_datetime(min_dt).date(),
                                max_value=pd.to_datetime(latest_dt).date(), key="et_from")
        d_to = dc2.date_input("To date", value=pd.to_datetime(latest_dt).date(),
                              min_value=pd.to_datetime(min_dt).date(),
                              max_value=pd.to_datetime(latest_dt).date(), key="et_to")
        if d_from > d_to:
            st.warning("From date is after To date; please adjust the dates.")
        else:
            ph = ",".join(["?"] * len(sel_ids))
            q = f"""SELECT t.date, t.account_id, a.display_name AS trader, t.ticker,
                           COALESCE(ast.name,'') AS asset_name, t.side, t.quantity, t.price,
                           t.amount, t.spread_cost, t.impact_cost, t.fee,
                           COALESCE(t.trading_log, t.note, '') AS trading_log
                    FROM trades t JOIN accounts a ON t.account_id=a.account_id
                    LEFT JOIN assets ast ON t.ticker=ast.ticker
                    WHERE t.account_id IN ({ph}) AND t.date>=? AND t.date<=?
                      AND COALESCE(t.voided,0)=0
                    ORDER BY t.date DESC, t.trade_id DESC LIMIT 2500"""
            rows = [db._rowdict(r) for r in conn.execute(q, tuple(sel_ids) + (d_from.isoformat(), d_to.isoformat())).fetchall()]
            if not rows:
                st.info("No rebalance trades in this period.")
            else:
                tdf = pd.DataFrame(rows)
                tdf["date"] = tdf["date"].astype(str)
                summary = tdf.groupby(["date", "account_id", "trader"]).agg(
                    Trades=("ticker", "count"),
                    Buy_Value=("amount", lambda s: float(s[tdf.loc[s.index, "side"] == "BUY"].sum())),
                    Sell_Value=("amount", lambda s: float(s[tdf.loc[s.index, "side"].isin(["SELL", "SHORT", "COVER"])].sum())),
                ).reset_index().rename(columns={"date": "Date", "account_id": "Account", "trader": "Trader"})
                st.write("**Daily rebalance summary**")
                st.dataframe(summary.sort_values(["Date", "Account"], ascending=[False, True]),
                             use_container_width=True, hide_index=True)
                st.write("**Detailed trades**")
                disp = tdf.rename(columns={"date": "Date", "account_id": "Account", "trader": "Trader",
                                           "ticker": "Ticker", "asset_name": "Name", "side": "Side",
                                           "quantity": "Qty", "price": "Price", "amount": "Amount",
                                           "spread_cost": "Spread_Cost", "impact_cost": "Impact_Cost",
                                           "fee": "Fee", "trading_log": "Trading_Log"})
                for c in ["Price", "Amount", "Spread_Cost", "Impact_Cost", "Fee"]:
                    if c in disp.columns:
                        disp[c] = pd.to_numeric(disp[c], errors="coerce").round(4)
                st.dataframe(disp, use_container_width=True, hide_index=True)
                st.caption("Click any expert's individual account in Trader filter to see only their daily rebalances. "
                           "Expert accounts rebalance daily via their published strategies; teacher T001 trades come from "
                           "approved news-based suggestions or teacher historical trades.")
    with etabs[1]:
        h_acc = st.selectbox("Select trader", expert_ids, format_func=lambda x: f"{x} — {name_map.get(x,'')}",
                             key="et_hold_acc")
        h_dates = [r["date"] for r in conn.execute(
            "SELECT DISTINCT date FROM portfolio_daily WHERE account_id=? ORDER BY date DESC", (h_acc,)).fetchall()]
        if not h_dates:
            st.info("No portfolio snapshot available for this trader.")
        else:
            h_date = st.selectbox("Date", h_dates, key="et_hold_date")
            summ, hold = get_portfolio(conn, h_acc, h_date)
            show_portfolio(summ, hold, title=f"{h_acc} — {name_map.get(h_acc,'')} ({h_date})")
    with etabs[2]:
        prof = pd.DataFrame(expert_rows).rename(columns={
            "account_id": "Account", "display_name": "Trader", "role": "Role",
            "strategy_type": "Strategy Type", "strategy_description": "Strategy Description"})
        st.dataframe(prof, use_container_width=True, hide_index=True)

# ---------------------------------------------------------------------------
# Teacher Rebalance (admin only): DeepSeek news sentiment suggestions + approval
# ---------------------------------------------------------------------------
elif page == "Teacher Rebalance":
    st.subheader("Teacher Rebalance — AI News Suggestions")
    st.caption("Each day DeepSeek analyzes the latest news (sentiment, affected markets/tickers) and proposes "
               "rebalance trades for the teacher portfolio T001. Trades are executed only after teacher approval, "
               "at the latest closing price.")
    teacher_acct = "T001"
    if "_teacher_adv_msg" in st.session_state:
        kind, msg = st.session_state.pop("_teacher_adv_msg")
        (st.success if kind == "success" else st.info if kind == "info" else st.error)(msg)
    if llm_ai.deepseek_available():
        st.success(f"DeepSeek API configured (model: {llm_ai.get_model()}).")
    else:
        st.warning("DeepSeek API key not configured. Add DEEPSEEK_API_KEY in Streamlit Secrets (or .env.local) to generate suggestions.")
    latest_d = teacher_advisor.latest_price_date(conn)
    bc1, bc2 = st.columns([1.4, 2.6])
    if bc1.button("Generate new suggestion (DeepSeek)", type="primary", disabled=not llm_ai.deepseek_available(),
                  key="gen_teacher_suggestion"):
        with st.spinner("DeepSeek is analyzing latest news and your portfolio…"):
            gres = teacher_advisor.generate_daily_suggestion(conn, teacher_acct, force=True)
        if gres.get("success"):
            st.session_state["_teacher_adv_msg"] = ("success", f"New suggestion generated for {gres['suggestion'].get('suggestion_date')}.")
        else:
            st.session_state["_teacher_adv_msg"] = ("error", gres.get("error") or "Generation failed.")
        st.rerun()
    bc2.caption(f"Latest price date: {latest_d} | Suggestion is based on current holdings, latest market news and whitelist constraints. "
                "Daily automation also generates a suggestion after market close.")
    sugs = teacher_advisor.list_suggestions(conn, teacher_acct, limit=30)
    pending = next((s for s in sugs if s.get("status") == "pending"), None)
    if pending is None:
        st.info("No pending suggestion. Click **Generate new suggestion** to create one from the latest news.")
    else:
        st.markdown(f"### Pending Suggestion #{pending['suggestion_id']} — {pending['suggestion_date']}")
        st.caption(f"Model: {pending.get('model')} | Created: {pending.get('created_at')}")
        if pending.get("market_summary"):
            st.write(f"**Market summary:** {pending['market_summary']}")
        if pending.get("sentiment_summary"):
            st.write(f"**News sentiment:** {pending['sentiment_summary']}")
        if pending.get("rationale"):
            st.write(f"**Rationale:** {pending['rationale']}")
        if pending.get("risks"):
            st.write(f"**Risks / notes:** {pending['risks']}")
        items = pending.get("items") or []
        if not items:
            st.info("DeepSeek suggests no trades today (hold / no strong news-driven action).")
        else:
            st.write("**Suggested trades**")
            selected = []
            for i, it in enumerate(items):
                est = it.get("est_amount")
                est_txt = f" | Est. amount ${float(est):,.2f}" if est is not None else ""
                label = (f"{it.get('ticker')} {it.get('side')} {it.get('quantity')} shares"
                         f" (latest price ~${float(it.get('est_price') or 0):,.2f}{est_txt})")
                checked = st.checkbox(label, value=True, key=f"sug_item_{pending['suggestion_id']}_{i}")
                if checked:
                    selected.append(i)
                if it.get("reason"):
                    st.caption(f"Reason: {it['reason']}" + (f" | News refs: {it.get('news_refs')}" if it.get("news_refs") else ""))
            tnote = st.text_input("Teacher note (optional for approval; recommended for rejection)",
                                  key=f"sug_note_{pending['suggestion_id']}")
            ac1, ac2 = st.columns(2)
            if ac1.button("Approve selected & execute", key=f"approve_sug_{pending['suggestion_id']}",
                          disabled=not selected):
                with st.spinner("Executing approved trades and rebuilding teacher history…"):
                    rres = teacher_advisor.review_suggestion(conn, pending["suggestion_id"], "approve",
                                                             account_id, tnote, selected)
                if rres.get("success"):
                    st.session_state["_teacher_adv_msg"] = ("success", rres.get("message") or "Approved and executed.")
                else:
                    st.session_state["_teacher_adv_msg"] = ("error", rres.get("error") or "Approval failed.")
                st.rerun()
            if ac2.button("Reject suggestion", key=f"reject_sug_{pending['suggestion_id']}"):
                rres = teacher_advisor.review_suggestion(conn, pending["suggestion_id"], "reject",
                                                         account_id, tnote)
                if rres.get("success"):
                    st.session_state["_teacher_adv_msg"] = ("info", rres.get("message") or "Rejected.")
                else:
                    st.session_state["_teacher_adv_msg"] = ("error", rres.get("error") or "Rejection failed.")
                st.rerun()
        with st.expander("News items used for this suggestion"):
            for n in (pending.get("news") or []):
                st.write(f"**{n.get('title')}** — {n.get('sentiment')} "
                         f"(affected: {', '.join(n.get('affected_markets') or [])}; tickers: {', '.join(n.get('affected_tickers') or [])})")
                if n.get("impact"):
                    st.caption(n["impact"])
    st.markdown("---")
    st.write("### Current Teacher Portfolio (T001)")
    tsumm, thold = get_portfolio(conn, teacher_acct)
    show_portfolio(tsumm, thold, title="Teacher Portfolio — Total Equity Gross vs Net of All Costs")
    st.markdown("---")
    st.write("### Suggestion History")
    if not sugs:
        st.info("No suggestions yet.")
    for s in sugs:
        if s.get("status") == "pending":
            continue
        icon = {"approved": "✅", "rejected": "❌", "superseded": "↩️"}.get(s.get("status"), "")
        with st.expander(f"{icon} #{s['suggestion_id']} [{s.get('status')}] {s['suggestion_date']} — "
                         f"{len(s.get('items') or [])} suggested trade(s)"):
            st.write(f"Reviewed: {s.get('reviewed_at')} by {s.get('reviewed_by')} | Note: {s.get('review_note') or '-'}")
            if s.get("market_summary"):
                st.caption(f"Market: {s['market_summary']}")
            if s.get("rationale"):
                st.caption(f"Rationale: {s['rationale']}")
            for it in (s.get("items") or []):
                st.caption(f"• {it.get('ticker')} {it.get('side')} {it.get('quantity')}: {it.get('reason')}")
            es = s.get("exec_summary") or {}
            if es.get("trades"):
                st.write(f"Execution summary ({es.get('date')}): {es.get('executed',0)} executed, {es.get('failed',0)} failed")
                for tr in es["trades"]:
                    st.caption(f"  - {tr.get('ticker')} {tr.get('side')} {tr.get('quantity')}: "
                               f"{'executed @ $' + format(float(tr.get('price') or 0), ',.4f') if tr.get('success') else 'failed: ' + str(tr.get('error'))}")

# ---------------------------------------------------------------------------
# History
# ---------------------------------------------------------------------------
elif page == "History":
    tabs = st.tabs(["Trades", "Daily Gain/Loss", "Daily Asset-Class Weights"])
    with tabs[0]:
        tlist = export_data.trade_pnl_details(conn, account_id)
        st.write("**My trades (realized & unrealized P&L)**")
        if not tlist:
            st.info("No trades yet.")
        else:
            tdf = pd.DataFrame(tlist)
            st.dataframe(tdf, use_container_width=True, hide_index=True)
            st.caption("Opening trades (BUY/SHORT) show Unrealized P&L on remaining lots and any realized portion once partly/fully closed; "
                       "closing trades (SELL/COVER) show FIFO Realized P&L. Execution price includes spread + impact.")
        if acc["role"] in ("admin", "test_student"):
            st.markdown("---")
            with st.expander("Undo / void one of my historical trades (as if it never happened)", expanded=False):
                my_trades = conn.execute(
                    """SELECT t.trade_id, t.date, t.ticker, t.side, t.quantity, t.price
                       FROM trades t WHERE t.account_id=? AND COALESCE(t.voided,0)=0
                       ORDER BY t.date DESC, t.trade_id DESC""", (account_id,)).fetchall()
                if not my_trades:
                    st.info("No trades available to undo.")
                else:
                    opts = {int(r["trade_id"]): f"#{r['trade_id']} | {r['date']} | {r['side']} {r['quantity']} {r['ticker']} @ ${float(r['price']):,.4f}"
                            for r in my_trades}
                    sel_tid = st.selectbox("Select trade to undo", list(opts.keys()),
                                           format_func=lambda x: opts[x], key="self_void_trade_sel")
                    vnote = st.text_input("Reason / note (required)", key="self_void_note")
                    if st.button("Undo this trade (rebuild all later history)", key="self_void_btn"):
                        if not vnote.strip():
                            st.error("Please write a reason/note before undoing the trade.")
                        else:
                            vr = ta_workflow.self_void_trade(conn, sel_tid, account_id, vnote.strip())
                            if vr.get("success"):
                                st.success(f"Trade #{sel_tid} voided; account history rebuilt as if it never happened.")
                                st.rerun()
                            else:
                                st.error(vr.get("error"))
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
        st.write("**Portfolio charts**")
        ch1, ch2 = st.columns(2)
        with ch1:
            show_weight_pie(conn, account_id, height=360)
        with ch2:
            show_daily_pnl_bar(conn, account_id, height=360)

        st.markdown("---")
        show_attribution(conn, account_id)

        st.markdown("---")
        tabs = st.tabs(["Daily Asset-Class Weights", "Daily Gain/Loss", "Trades & Logs"])
        with tabs[0]:
            show_class_weights_table(conn, account_id)
        with tabs[1]:
            show_daily_pnl_table(conn, account_id)
        with tabs[2]:
            tlist = export_data.trade_pnl_details(conn, account_id)
            if not tlist:
                st.info("No trades yet.")
            else:
                st.dataframe(pd.DataFrame(tlist), use_container_width=True, hide_index=True)

    st.markdown("---")
    st.subheader("Download Account Data")
    frames = export_data.build_frames(conn, account_id)
    excel_bytes = build_daily_balance_excel(conn, account_id)
    dc1, dc2, dc3, dc4 = st.columns(4)
    with dc1:
        st.download_button("Download Excel (all sheets)", data=excel_bytes,
                           file_name=f"account_data_{account_id}.xlsx",
                           mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                           key="perf_download_excel")
    with dc2:
        df = frames.get("Daily_Portfolio")
        if df is not None:
            st.download_button("CSV: Daily_Portfolio", data=df.to_csv(index=False).encode("utf-8"),
                               file_name=f"{account_id}_Daily_Portfolio.csv", mime="text/csv",
                               key=f"csv_Daily_Portfolio_{account_id}")
    with dc3:
        df = frames.get("Daily_Asset_Class")
        if df is not None:
            st.download_button("CSV: Daily_Asset_Class", data=df.to_csv(index=False).encode("utf-8"),
                               file_name=f"{account_id}_Daily_Asset_Class.csv", mime="text/csv",
                               key=f"csv_Daily_Asset_Class_{account_id}")
    with dc4:
        dfw = frames.get("Daily_Class_Wide")
        if dfw is not None:
            st.download_button("CSV: Daily_Class_Wide", data=dfw.to_csv(index=False).encode("utf-8"),
                               file_name=f"{account_id}_Daily_Class_Wide.csv", mime="text/csv",
                               key=f"csv_Daily_Class_Wide_{account_id}")
        dft = frames.get("Trades")
        if dft is not None:
            st.download_button("CSV: Trades", data=dft.to_csv(index=False).encode("utf-8"),
                               file_name=f"{account_id}_Trades.csv", mime="text/csv",
                               key=f"csv_Trades_{account_id}")

    st.markdown("---")
    st.subheader("PDF Report")
    st.caption("The PDF includes your performance metrics vs benchmark, equity curve, average-weighting pie chart, "
               "daily gain/loss bar chart, Brinson attribution, daily asset-class weights, daily gain/loss, "
               "and every trade with realized/unrealized P&L and trading log.")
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
# Student Messages / Correction Requests
# ---------------------------------------------------------------------------
elif page == "Messages":
    st.subheader("Messages to TA / Correction Requests")
    st.caption("Send a message to your TA or request to void a trade entered by mistake. "
               "Void requests go: Student → TA → Teacher approval → TA executes void. Every step is logged with notes.")
    tab_new, tab_my = st.tabs(["New Request", "My Requests"])
    with tab_new:
        req_label = st.radio("Request type", ["General message to TA", "Request to void a trade"],
                             horizontal=True, key="msg_req_type")
        req_type = "void_trade" if req_label.startswith("Request") else "message"
        selected_trade_id = None
        if req_type == "void_trade":
            tlist = ta_workflow.get_student_trades(conn, account_id)
            if not tlist:
                st.info("You have no trades available to void.")
            else:
                opts = {}
                for t in tlist:
                    opts[f"#{t['trade_id']} | {t['date']} | {t['side']} {t['quantity']} {t['ticker']} @ {float(t['price']):,.2f}"] = int(t["trade_id"])
                sel = st.selectbox("Select the erroneous trade", list(opts.keys()), key="msg_trade_sel")
                selected_trade_id = opts.get(sel)
        subj = st.text_input("Subject (optional)", key="msg_subject")
        note = st.text_area("Note / reason (required)", key="msg_note",
                            placeholder="e.g. I bought 500 shares by mistake — please void this trade. Treat it as never happened.")
        if st.button("Send to TA", key="msg_send"):
            if req_type == "void_trade" and not selected_trade_id:
                st.error("Please select a trade (or you have no trades).")
            else:
                res = ta_workflow.send_request(conn, account_id, req_type, selected_trade_id, subj, note)
                if res.get("success"):
                    st.success(f"Request #{res['request_id']} sent to TA.")
                    st.rerun()
                else:
                    st.error(res.get("error") or "Could not send request.")
    with tab_my:
        reqs = ta_workflow.list_requests(conn, student_id=account_id)
        if not reqs:
            st.info("No requests/messages yet.")
        for r in reqs:
            title = f"#{r['request_id']} [{r['status']}] {r.get('subject') or r['request_type']}"
            with st.expander(title):
                st.write(f"**Type:** {r['request_type']} | **Created:** {r['created_at']}")
                if r.get("trade_id"):
                    tr = conn.execute("SELECT date, ticker, side, quantity, price, voided FROM trades WHERE trade_id=?",
                                      (int(r["trade_id"]),)).fetchone()
                    if tr:
                        st.write(f"**Trade:** #{r['trade_id']} {tr['date']} {tr['side']} {tr['quantity']} {tr['ticker']} @ {float(tr['price']):,.2f}"
                                 + (" (voided)" if int(tr["voided"] or 0) else ""))
                if r.get("ta_note"):
                    st.write(f"**TA note:** {r['ta_note']}")
                if r.get("teacher_note"):
                    st.write(f"**Teacher note ({r['status']}):** {r['teacher_note']}")
                if r.get("ta_action_note"):
                    st.write(f"**TA action note:** {r['ta_action_note']}")
                st.write("**Notes history:**")
                for msg in ta_workflow.get_messages(conn, r["request_id"]):
                    st.caption(f"{msg['created_at']} · {msg['sender_id']} ({msg['sender_role']}): {msg['note']}")

# ---------------------------------------------------------------------------
# TA Inbox
# ---------------------------------------------------------------------------
elif page == "TA Inbox":
    st.subheader("TA Inbox — Student Messages / Correction Requests")
    st.caption("Review student requests, add notes, forward to the teacher for approval, and void approved trades.")
    reqs = ta_workflow.list_requests(conn)
    if not reqs:
        st.info("No requests yet.")
    else:
        status_filter = st.multiselect("Filter by status", ["sent_to_ta", "forwarded", "approved", "rejected", "completed"],
                                       default=["sent_to_ta", "forwarded", "approved"])
        shown = [r for r in reqs if r["status"] in status_filter] if status_filter else reqs
        if not shown:
            st.info("No requests in selected statuses.")
        else:
            labels = {f"#{r['request_id']} | {r['student_id']} | {r['request_type']} | [{r['status']}] | {r.get('subject') or ''}": r for r in shown}
            sel = st.selectbox("Select request", list(labels.keys()), key="ta_req_sel")
            r = labels[sel]
            st.write(f"**Request #{r['request_id']}** — Student: `{r['student_id']}` ({r.get('student_name') or ''}) | "
                     f"Type: `{r['request_type']}` | Status: `{r['status']}` | Created: {r['created_at']}")
            st.write(f"**Student note:** {r.get('student_note') or ''}")
            if r.get("trade_id"):
                tr = conn.execute("SELECT date, ticker, side, quantity, price, voided FROM trades WHERE trade_id=?",
                                  (int(r["trade_id"]),)).fetchone()
                if tr:
                    st.write(f"**Trade to void:** #{r['trade_id']} — {tr['date']} {tr['side']} {tr['quantity']} {tr['ticker']} @ {float(tr['price']):,.2f}"
                             + (" (already voided)" if int(tr["voided"] or 0) else ""))
            st.write("**Notes history:**")
            for msg in ta_workflow.get_messages(conn, r["request_id"]):
                st.caption(f"{msg['created_at']} · {msg['sender_id']} ({msg['sender_role']}): {msg['note']}")
            st.markdown("---")
            ta_note = st.text_area("TA note", key=f"ta_note_{r['request_id']}")
            c1, c2, c3 = st.columns(3)
            with c1:
                if st.button("Add note", key=f"ta_addnote_{r['request_id']}"):
                    if not ta_note.strip():
                        st.error("Please write a note.")
                    else:
                        ta_workflow.add_note(conn, r["request_id"], account_id, "ta", ta_note.strip())
                        st.success("Note added.")
                        st.rerun()
            with c2:
                if r["status"] == "sent_to_ta":
                    if st.button("Forward to Teacher", key=f"ta_fwd_{r['request_id']}"):
                        res = ta_workflow.ta_forward(conn, r["request_id"], account_id, ta_note.strip())
                        if res.get("success"):
                            st.success("Forwarded to teacher for approval.")
                            st.rerun()
                        else:
                            st.error(res.get("error"))
            with c3:
                if r["status"] == "approved" and r["request_type"] == "void_trade":
                    if st.button("Void Trade (teacher approved)", key=f"ta_void_{r['request_id']}"):
                        if not ta_note.strip():
                            st.error("TA action note is required before voiding.")
                        else:
                            with st.spinner("Voiding trade and rebuilding student history…"):
                                res = ta_workflow.ta_complete_void(conn, r["request_id"], account_id, ta_note.strip())
                            if res.get("success"):
                                st.success("Trade voided. Student positions/cash/history rebuilt as if the trade never happened.")
                                st.rerun()
                            else:
                                st.error(res.get("error"))
            if r["status"] == "forwarded":
                st.info("Waiting for teacher approval.")
            elif r["status"] == "approved" and r["request_type"] != "void_trade":
                st.info("Teacher approved this message; no trade operation needed.")
            elif r["status"] in ("rejected", "completed"):
                st.caption(f"Final status: {r['status']}")

# ---------------------------------------------------------------------------
# Teacher Approvals
# ---------------------------------------------------------------------------
elif page == "Approvals":
    st.subheader("Teacher Approvals — Student Requests")
    st.caption("Review requests forwarded by TAs, write a note, and approve or reject. Only approved void requests can be executed by a TA.")
    reqs = ta_workflow.list_requests(conn)
    tab_pending, tab_all, tab_audit = st.tabs(["Pending Approval", "All Requests", "Audit Log"])
    with tab_pending:
        pending = [r for r in reqs if r["status"] == "forwarded"]
        if not pending:
            st.info("No requests waiting for teacher approval.")
        else:
            labels = {f"#{r['request_id']} | {r['student_id']} | {r['request_type']} | {r.get('subject') or ''}": r for r in pending}
            sel = st.selectbox("Select forwarded request", list(labels.keys()), key="teacher_req_sel")
            r = labels[sel]
            st.write(f"**Request #{r['request_id']}** — Student: `{r['student_id']}` | Type: `{r['request_type']}` | TA: `{r.get('ta_id')}`")
            st.write(f"**Student note:** {r.get('student_note') or ''}")
            if r.get("ta_note"):
                st.write(f"**TA note:** {r['ta_note']}")
            if r.get("trade_id"):
                tr = conn.execute("SELECT date, ticker, side, quantity, price FROM trades WHERE trade_id=?",
                                  (int(r["trade_id"]),)).fetchone()
                if tr:
                    st.write(f"**Trade:** #{r['trade_id']} — {tr['date']} {tr['side']} {tr['quantity']} {tr['ticker']} @ {float(tr['price']):,.2f}")
            st.write("**Notes history:**")
            for msg in ta_workflow.get_messages(conn, r["request_id"]):
                st.caption(f"{msg['created_at']} · {msg['sender_id']} ({msg['sender_role']}): {msg['note']}")
            teacher_note = st.text_area("Teacher approval / rejection note", key=f"teacher_note_{r['request_id']}")
            a1, a2 = st.columns(2)
            with a1:
                if st.button("Approve", key=f"teacher_approve_{r['request_id']}"):
                    if not teacher_note.strip():
                        st.error("Please write an approval note.")
                    else:
                        res = ta_workflow.teacher_review(conn, r["request_id"], account_id, "approve", teacher_note.strip())
                        if res.get("success"):
                            st.success("Approved. TA can now execute the void.")
                            st.rerun()
                        else:
                            st.error(res.get("error"))
            with a2:
                if st.button("Reject", key=f"teacher_reject_{r['request_id']}"):
                    if not teacher_note.strip():
                        st.error("Please write a rejection note.")
                    else:
                        res = ta_workflow.teacher_review(conn, r["request_id"], account_id, "reject", teacher_note.strip())
                        if res.get("success"):
                            st.success("Rejected.")
                            st.rerun()
                        else:
                            st.error(res.get("error"))
    with tab_all:
        if reqs:
            st.dataframe(pd.DataFrame([{
                "Request": r["request_id"], "Student": r["student_id"], "Type": r["request_type"],
                "Trade": r.get("trade_id"), "Subject": r.get("subject"),
                "Status": r["status"], "TA": r.get("ta_id"), "Teacher": r.get("teacher_id"),
                "Created": r["created_at"], "Updated": r["updated_at"],
            } for r in reqs]), use_container_width=True, hide_index=True)
        else:
            st.info("No requests.")
    with tab_audit:
        try:
            audit = pd.read_sql_query(
                "SELECT audit_id, created_at, actor_id, actor_role, action, target_id, details, note "
                "FROM audit_log ORDER BY audit_id DESC LIMIT 500", conn)
            if len(audit):
                st.dataframe(audit, use_container_width=True, hide_index=True)
            else:
                st.info("No audit log entries yet.")
        except Exception as e:
            st.info(f"No audit log yet ({e}).")

# ---------------------------------------------------------------------------
# Admin
# ---------------------------------------------------------------------------
elif page == "Admin":
    st.subheader("Admin / Teacher Panel")
    if "_admin_gt_msg" in st.session_state:
        kind, msg = st.session_state.pop("_admin_gt_msg")
        (st.success if kind == "success" else st.info if kind == "info" else st.warning)(msg)
    st.markdown("### Group Trading Control")
    gt_active = group_trading.is_active(conn)
    phase_date = db.get_setting(conn, "group_phase_start_date", "") or "not set"
    gc1, gc2, gc3, gc4 = st.columns([1.2, 1.4, 1.2, 1.2])
    gc1.metric("Group Trading", "ACTIVE" if gt_active else "OFF")
    gc2.metric("Group phase start date", phase_date)
    with gc3:
        st.write("")
        if st.button("Start Group Trading", type="primary", key="admin_start_gt", disabled=gt_active,
                     use_container_width=True):
            res = group_trading.start_group_trading(conn, account_id, acc.get("role") or "admin")
            msg = (f"Group Trading started. Group phase start date set to {res['phase_date']}. "
                   "Student orders now require majority approval from other group members.")
            warns = res.get("warnings") or []
            if warns:
                msg += " Warnings: " + " ".join(warns)
                st.session_state["_admin_gt_msg"] = ("warning", msg)
            else:
                st.session_state["_admin_gt_msg"] = ("success", msg)
            st.rerun()
    with gc4:
        st.write("")
        if st.button("Stop Group Trading", key="admin_stop_gt", disabled=not gt_active,
                     use_container_width=True):
            group_trading.stop_group_trading(conn, account_id, acc.get("role") or "admin")
            st.session_state["_admin_gt_msg"] = ("info", "Group Trading stopped. Student orders execute directly again; "
                                                "the group phase start date is kept.")
            st.rerun()
    if not gt_active:
        st.caption("When you press Start Group Trading: the group phase start date becomes today, and each student "
                   "order must be approved by a majority of other members in the student's Group ID. "
                   "Assign Class/Group IDs in the Settings tab first. Groups need at least 2 students.")
    warnings_now = group_trading.group_warnings(conn)
    for w in warnings_now:
        st.warning(w)
    tabs = st.tabs(["Accounts", "Student Portfolio", "By Asset", "Margin Events",
                    "Daily Close", "Export", "Settings", "Group Trading", "All Reports",
                    "Login Activity"])

    with tabs[0]:
        accounts = get_accounts(conn)
        latest_snaps = get_leaderboard(conn)
        try:
            act_df = activity_tracking.student_activity_summary(conn)
            if len(act_df):
                act_cols = act_df[["Student ID", "Last Login", "Total Online Time", "Online Now"]].rename(
                    columns={"Student ID": "account_id"})
                latest_snaps = latest_snaps.merge(act_cols, on="account_id", how="left")
        except Exception:
            pass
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

    with tabs[7]:
        st.write("**Group orders — pending and history**")
        st.caption("Orders submitted by students while Group Trading is active. Other group members vote; "
                   "a strict majority of the other members is required to execute at the frozen order price.")
        all_orders = group_trading.list_all_orders(conn)
        if not all_orders:
            st.info("No group orders yet.")
        else:
            counts = pd.Series([o["status"] for o in all_orders]).value_counts().to_dict()
            st.caption("Status summary: " + " | ".join(f"{k}: {v}" for k, v in counts.items()))
            odf = pd.DataFrame([{
                "Order": o["pending_order_id"], "Group": o.get("group_id"), "Student": o["account_id"],
                "Name": o.get("proposer_name"), "Date": o["order_date"], "Ticker": o["ticker"],
                "Side": o["side"], "Qty": o["quantity"], "Frozen Price": round(float(o["price"]), 4),
                "Status": o["status"], "Approvals": f"{o['approvals_count']}/{o['required_approvals']}",
                "Rejections": o["rejections_count"], "Exec Date": o.get("exec_date"),
                "Trade ID": o.get("exec_trade_id"), "Reason": o.get("failure_reason") or o.get("cancel_reason") or "",
                "Trading Log": o.get("trading_log") or "",
            } for o in all_orders])
            st.dataframe(odf, use_container_width=True, hide_index=True)
            for o in all_orders[:50]:
                if o["votes"]:
                    with st.expander(f"Order #{o['pending_order_id']} — votes & notes"):
                        for v in o["votes"]:
                            st.caption(f"{v['voted_at']} · {v['voter_id']} → {v['vote']}"
                                       + (f" · {v['note']}" if v.get("note") else ""))

    with tabs[8]:
        st.write("**All Students & Groups Performance Report**")
        st.caption("Combined PDF report for the teacher: executive summary, class performance summary, "
                   "group performance summary, all-student ranking and methodology. "
                   "Individual student PDF reports are available in Admin → Student Portfolio.")
        if st.button("Generate All Students & Groups PDF Report", key="gen_all_report"):
            with st.spinner("Generating class & group report…"):
                try:
                    st.session_state["_all_report_pdf"] = report_pdf.generate_class_group_report_pdf(conn)
                    st.success("Class & group report generated.")
                except Exception as e:
                    st.error(f"Could not generate report: {type(e).__name__}: {e}")
        if st.session_state.get("_all_report_pdf"):
            st.download_button(
                "Download All Students & Groups PDF Report",
                data=st.session_state["_all_report_pdf"],
                file_name="class_group_performance_report.pdf",
                mime="application/pdf",
                key="dl_all_report",
            )

    with tabs[9]:
        st.write("**Student Login Activity**")
        st.caption("Last login time, total online duration (sum of login sessions), and current online status "
                   "(online = active within the last 5 minutes and not logged out).")
        try:
            adf = activity_tracking.student_activity_summary(conn)
        except Exception as e:
            adf = pd.DataFrame()
            st.error(f"Could not load login activity: {e}")
        if len(adf):
            disp_cols = ["Student ID", "Name", "Class", "Group", "Last Login", "Total Online Time",
                         "Sessions", "Online Now"]
            st.dataframe(adf[disp_cols], use_container_width=True, hide_index=True)
            st.download_button("Download login activity CSV",
                               data=adf.to_csv(index=False).encode("utf-8"),
                               file_name="student_login_activity.csv", mime="text/csv",
                               key="dl_login_activity")
        else:
            st.info("No student login activity yet.")
        with st.expander("Recent login sessions (latest 200)"):
            try:
                rec = activity_tracking.recent_sessions(conn, limit=200)
                if rec:
                    rdf = pd.DataFrame(rec)[["session_id", "account_id", "display_name", "login_at",
                                            "last_seen_at", "logout_at", "duration"]]
                    rdf.columns = ["Session", "Student ID", "Name", "Login At", "Last Seen", "Logout At", "Duration"]
                    st.dataframe(rdf, use_container_width=True, hide_index=True)
                else:
                    st.info("No sessions recorded yet.")
            except Exception as e:
                st.info(f"No session details: {e}")

conn.close()
