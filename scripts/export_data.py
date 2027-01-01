"""Student downloadable datasets (Excel/CSV) and chart data helpers.

Frames:
  - Daily_Portfolio: portfolio value changes + portfolio/benchmark returns
  - Daily_Asset_Class: daily weight/value/P&L/return for each asset class
  - Daily_Class_Wide: one row per day, wide columns per asset class
  - Trades: per-trade P&L with realized (FIFO) and unrealized (open lots)
"""

from __future__ import annotations

import io

import numpy as np
import pandas as pd

import config
import db
import analytics


def _class_name(c):
    s = str(c or "").strip()
    return "Cash / T-bill" if s.lower().startswith("cash") else s


def _latest_prices(conn):
    rows = conn.execute(
        "SELECT ticker, close, date FROM prices p WHERE date = "
        "(SELECT MAX(date) FROM prices p2 WHERE p2.ticker = p.ticker)").fetchall()
    return {r["ticker"]: (float(r["close"]), str(r["date"])) for r in rows if r["close"] is not None}


def trade_pnl_details(conn, account_id):
    """Per-trade realized / unrealized P&L.

    - Opening trades (BUY/SHORT): unrealized P&L of remaining FIFO lots tied to that trade_id;
      realized_attributed = FIFO realized P&L from lots that were later sold/covered.
    - Closing trades (SELL/COVER): realized P&L (trade_pnl / realized_pnl).
    """
    trades = [db._rowdict(r) for r in conn.execute(
        """SELECT t.*, a.name AS asset_name, a.asset_class AS asset_class
           FROM trades t LEFT JOIN assets a ON a.ticker=t.ticker
           WHERE t.account_id=? AND COALESCE(t.voided,0)=0 ORDER BY t.date DESC, t.trade_id DESC""",
        (account_id,)).fetchall()]
    latest_px = _latest_prices(conn)
    # remaining lots by origin trade
    lots_by_trade = {}
    for r in conn.execute(
            "SELECT trade_id, ticker, side, remaining, cost_price FROM position_lots "
            "WHERE account_id=? AND trade_id IS NOT NULL AND remaining > 1e-9",
            (account_id,)).fetchall():
        lots_by_trade.setdefault(int(r["trade_id"]), []).append(db._rowdict(r))
    out = []
    for t in trades:
        side = t["side"]
        qty = float(t["quantity"] or 0)
        tid = int(t["trade_id"])
        realized = None
        unrealized = 0.0
        if side in ("BUY", "SHORT"):
            realized = float(t.get("realized_attributed") or 0.0)
            lots = lots_by_trade.get(tid, [])
            remaining = sum(float(l["remaining"]) for l in lots)
            for l in lots:
                px, _ = latest_px.get(l["ticker"], (None, None))
                if px is None:
                    px = float(l["cost_price"])
                if l["side"] == "LONG":
                    unrealized += (px - float(l["cost_price"])) * float(l["remaining"])
                else:
                    unrealized += (float(l["cost_price"]) - px) * float(l["remaining"])
            if remaining <= 1e-9:
                status = "Realized"
            elif remaining < qty - 1e-9:
                status = "Partially realized"
            else:
                status = "Unrealized"
        else:
            realized = t.get("trade_pnl")
            if realized is None:
                realized = t.get("realized_pnl")
            unrealized = 0.0
            status = "Realized"
        realized = float(realized) if realized is not None else 0.0
        total = realized + unrealized
        out.append({
            "Trade_ID": tid, "Date": str(t["date"]), "Ticker": t["ticker"],
            "Name": t.get("asset_name") or "", "Asset_Class": t.get("asset_class") or "",
            "Side": side, "Quantity": qty,
            "Execution_Price": float(t["price"] or 0),
            "Reference_Price": float(t["reference_price"]) if t.get("reference_price") is not None else None,
            "Amount": float(t["amount"] or 0), "Fee": float(t["fee"] or 0),
            "Spread_Cost": float(t["spread_cost"]) if t.get("spread_cost") is not None else None,
            "Impact_Cost": float(t["impact_cost"]) if t.get("impact_cost") is not None else None,
            "Slippage_bps": float(t["slippage_bps"]) if t.get("slippage_bps") is not None else None,
            "Realized_PnL": round(realized, 4),
            "Unrealized_PnL": round(unrealized, 4),
            "Total_PnL": round(total, 4),
            "P&L_Status": status,
            "Trading_Log": t.get("trading_log") or t.get("note") or "",
        })
    return out


def build_frames(conn, account_id):
    acc = db.get_account(conn, account_id) or {}
    init_cash = float(acc.get("initial_cash") or config.INITIAL_CASH)
    rows = [db._rowdict(r) for r in conn.execute(
        "SELECT * FROM portfolio_daily WHERE account_id=? ORDER BY date", (account_id,)).fetchall()]
    dates = [str(r["date"]) for r in rows]

    # benchmark aligned
    bdf = analytics.benchmark_equity_for_dates(conn, dates) if dates else pd.DataFrame()
    bmap = {}
    if len(bdf) == len(dates):
        for i, (_, br) in enumerate(bdf.iterrows()):
            bmap[dates[i]] = (float(br["bench_equity"]), float(br["bench_ret"]))

    # Daily_Portfolio
    trade_cost_by_date = {}
    for tr in conn.execute(
            "SELECT date, COALESCE(SUM(COALESCE(spread_cost,0)+COALESCE(impact_cost,0)+COALESCE(fee,0)),0) AS c "
            "FROM trades WHERE account_id=? AND COALESCE(voided,0)=0 GROUP BY date", (account_id,)).fetchall():
        trade_cost_by_date[str(tr["date"])] = float(tr["c"] or 0)
    trade_cost_dates = sorted(trade_cost_by_date)
    import bisect as _bisect
    _cost_prefix = [0.0]
    for _td in trade_cost_dates:
        _cost_prefix.append(_cost_prefix[-1] + trade_cost_by_date[_td])
    dp = []
    prev_eq = None
    cum_financing = 0.0
    for r in rows:
        d = str(r["date"])
        eq = float(r["equity"])
        if prev_eq is None:
            daily_ret = eq / init_cash - 1.0 if init_cash else None
        else:
            daily_ret = eq / prev_eq - 1.0 if prev_eq else None
        bench_val, bench_ret = bmap.get(d, (init_cash, 0.0))
        # first snapshot date: benchmark starts at initial_cash (no prior day return)
        if prev_eq is None:
            bench_val = init_cash
            bench_ret = 0.0
        cum_financing += float(r.get("financing_cost") or 0)
        cum_trade_cost = _cost_prefix[_bisect.bisect_right(trade_cost_dates, d)]
        total_cost = cum_trade_cost + cum_financing
        dp.append({
            "Date": d,
            "Portfolio_Value": round(eq, 4),
            "Portfolio_Value_Net": round(eq, 4),
            "Portfolio_Value_Gross": round(eq + total_cost, 4),
            "Cumulative_All_Costs": round(total_cost, 4),
            "Cumulative_Trading_Costs": round(cum_trade_cost, 4),
            "Cumulative_Financing_Costs": round(cum_financing, 4),
            "Cash_Tbill": round(float(r["cash"] or 0), 4),
            "Long_MV": round(float(r["long_mv"] or 0), 4),
            "Short_MV": round(float(r["short_mv"] or 0), 4),
            "Equity_Daily_PnL": round(float(r["daily_pnl"] or 0), 4),
            "Daily_Portfolio_Return": daily_ret,
            "Cumulative_Portfolio_Return": (eq / init_cash - 1.0) if init_cash else None,
            "Benchmark_Value": round(bench_val, 4),
            "Benchmark_Daily_Return": bench_ret,
            "Benchmark_Cumulative_Return": (bench_val / init_cash - 1.0) if init_cash else None,
            "Active_Return": (daily_ret - bench_ret) if daily_ret is not None else None,
            "Short_Borrow_Cost": round(float(r.get("borrow_cost") or 0), 4),
            "Margin_Interest": round(float(r.get("margin_interest") or 0), 4),
            "Total_Financing_Cost": round(float(r.get("financing_cost") or 0), 4),
        })
        prev_eq = eq
    df_port = pd.DataFrame(dp)

    # Daily_Asset_Class
    cw = [db._rowdict(r) for r in conn.execute(
        "SELECT * FROM portfolio_daily_class WHERE account_id=? ORDER BY date, asset_class",
        (account_id,)).fetchall()]
    # previous signed value per class for fallback daily_return
    prev_signed = {}
    dac = []
    for r in sorted(cw, key=lambda x: (str(x["date"]), str(x["asset_class"]))):
        d = str(r["date"])
        cls = _class_name(r["asset_class"])
        sv = float(r["signed_value"] or 0.0)
        pnl = float(r["daily_pnl"] or 0.0)
        ret = r.get("daily_return")
        if ret is None:
            if cls == "Cash / T-bill":
                ret = None
            else:
                pv = prev_signed.get(cls)
                ret = (pnl / abs(pv)) if pv and abs(pv) > 1e-9 else None
        dac.append({
            "Date": d, "Asset_Class": cls,
            "Weight": r["weight"], "Net_Value": round(sv, 4),
            "Long_MV": round(float(r["long_mv"] or 0), 4),
            "Short_MV": round(float(r["short_mv"] or 0), 4),
            "Daily_PnL": round(pnl, 4),
            "Daily_Return": ret,
        })
        prev_signed[cls] = sv
    df_class = pd.DataFrame(dac)

    # Daily_Class_Wide
    wide_rows = []
    if len(df_class):
        classes = list(config.BENCHMARK_CLASSES)
        cash_lbl = "Cash / T-bill"
        classes = [cash_lbl if c == "Cash" else c for c in classes]
        for c in sorted(set(df_class["Asset_Class"]) - set(classes)):
            classes.append(c)
        for d in sorted(df_class["Date"].unique()):
            sub = df_class[df_class["Date"] == d]
            row = {"Date": d}
            for c in classes:
                rr = sub[sub["Asset_Class"] == c]
                row[f"{c} Weight"] = float(rr["Weight"].iloc[0]) if len(rr) and rr["Weight"].iloc[0] is not None else 0.0
                row[f"{c} Net_Value"] = float(rr["Net_Value"].iloc[0]) if len(rr) else 0.0
                row[f"{c} Daily_Return"] = (float(rr["Daily_Return"].iloc[0])
                                            if len(rr) and rr["Daily_Return"].iloc[0] is not None else None)
            wide_rows.append(row)
    df_wide = pd.DataFrame(wide_rows)

    # Trades
    trades = trade_pnl_details(conn, account_id)
    df_trades = pd.DataFrame(trades) if trades else pd.DataFrame(columns=[
        "Trade_ID", "Date", "Ticker", "Name", "Asset_Class", "Side", "Quantity",
        "Execution_Price", "Reference_Price", "Amount", "Fee", "Spread_Cost",
        "Impact_Cost", "Slippage_bps", "Realized_PnL", "Unrealized_PnL",
        "Total_PnL", "P&L_Status", "Trading_Log"])
    return {"Daily_Portfolio": df_port, "Daily_Asset_Class": df_class,
            "Daily_Class_Wide": df_wide, "Trades": df_trades}


def build_excel_bytes(conn, account_id, extra_sheets=None):
    frames = build_frames(conn, account_id)
    bio = io.BytesIO()
    with pd.ExcelWriter(bio, engine="openpyxl") as writer:
        for name, df in frames.items():
            df.to_excel(writer, sheet_name=name[:31], index=False)
        if extra_sheets:
            for name, df in extra_sheets.items():
                df.to_excel(writer, sheet_name=name[:31], index=False)
    return bio.getvalue()


def average_class_weights(conn, account_id):
    """Return (DataFrame with Asset_Class, Average_Weight, Gross_Share, Negative_Flag)."""
    cw = [db._rowdict(r) for r in conn.execute(
        "SELECT date, asset_class, weight FROM portfolio_daily_class WHERE account_id=? ORDER BY date",
        (account_id,)).fetchall()]
    if not cw:
        return pd.DataFrame(columns=["Asset_Class", "Average_Weight", "Share", "Has_Short"])
    by = {}
    for r in cw:
        cls = _class_name(r["asset_class"])
        by.setdefault(cls, []).append(float(r["weight"] or 0.0))
    rows = []
    has_short = any(v < -1e-9 for vals in by.values() for v in vals)
    for cls, vals in by.items():
        avg = float(np.mean(vals))
        if has_short:
            share = float(np.mean([abs(v) for v in vals]))
        else:
            share = max(avg, 0.0)
        rows.append({"Asset_Class": cls, "Average_Weight": avg,
                     "Share": share, "Has_Short": has_short})
    df = pd.DataFrame(rows)
    total = df["Share"].sum()
    if total > 0:
        df["Share"] = df["Share"] / total
    order = [(_class_name(c)) for c in config.BENCHMARK_CLASSES]
    df["_ord"] = df["Asset_Class"].apply(lambda x: order.index(x) if x in order else 99)
    df = df.sort_values("_ord").drop(columns="_ord").reset_index(drop=True)
    return df


def daily_pnl_frame(conn, account_id):
    rows = [db._rowdict(r) for r in conn.execute(
        "SELECT date, equity, daily_pnl, total_return FROM portfolio_daily WHERE account_id=? ORDER BY date",
        (account_id,)).fetchall()]
    if not rows:
        return pd.DataFrame(columns=["Date", "Daily_PnL", "Daily_Return", "Equity", "Benchmark_Daily_Return"])
    dates = [str(r["date"]) for r in rows]
    bdf = analytics.benchmark_equity_for_dates(conn, dates)
    bmap = {dates[i]: float(bdf.iloc[i]["bench_ret"]) for i in range(min(len(dates), len(bdf)))}
    out = []
    prev = None
    for i, r in enumerate(rows):
        eq = float(r["equity"])
        ret = (eq / prev - 1.0) if prev else 0.0
        out.append({"Date": str(r["date"]), "Daily_PnL": float(r["daily_pnl"] or 0.0),
                    "Daily_Return": ret, "Equity": eq,
                    "Benchmark_Daily_Return": 0.0 if i == 0 else bmap.get(str(r["date"]), 0.0)})
        prev = eq
    return pd.DataFrame(out)
