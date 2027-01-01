"""PDF performance report generator (matplotlib PdfPages, no extra dependency).

Report contents:
  1. Performance summary + equity curve vs equal-weight 7-class benchmark
  2. Brinson attribution (allocation / selection / interaction) + latest holdings
  3. Daily asset-class weights (net weights, Cash separate)
  4. Daily gain/loss vs benchmark
  5. Per-trade P&L and trading logs
"""

from __future__ import annotations

import io
from datetime import datetime
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
from matplotlib.backends.backend_pdf import PdfPages

import config
import db

try:
    import analytics
    import export_data
except Exception:  # pragma: no cover
    from scripts import analytics
    from scripts import export_data

PAGE_W, PAGE_H = 8.27, 11.69
LEFT, RIGHT = 0.055, 0.945
ASSETS_DIR = Path(__file__).resolve().parents[1] / "assets"
LOGO_PATH = ASSETS_DIR / "polyu_logo.png"
BG_PATH = ASSETS_DIR / "tradingbackground_small.jpg"


def _pct(x, d=2):
    if x is None or (isinstance(x, float) and (np.isnan(x) or np.isinf(x))):
        return "n/a"
    return f"{x * 100:,.{d}f}%"


def _money(x, d=2):
    if x is None or (isinstance(x, float) and (np.isnan(x) or np.isinf(x))):
        return "n/a"
    return f"${x:,.{d}f}"


def _num(x, d=2):
    if x is None or (isinstance(x, float) and (np.isnan(x) or np.isinf(x))):
        return "n/a"
    return f"{x:,.{d}f}"


def _add_logo(fig):
    try:
        if LOGO_PATH.exists():
            import matplotlib.image as mpimg
            logo = mpimg.imread(str(LOGO_PATH))
            h = logo.shape[0]
            w = logo.shape[1]
            width = 0.19
            height = width * (h / w) * (PAGE_W / PAGE_H)
            ax_l = fig.add_axes([RIGHT - width, 0.957, width, height])
            ax_l.imshow(logo)
            ax_l.axis("off")
    except Exception:
        pass


def _add_background(fig, alpha=0.10):
    try:
        if BG_PATH.exists():
            import matplotlib.image as mpimg
            bg = mpimg.imread(str(BG_PATH))
            ax_bg = fig.add_axes([0, 0, 1, 1], zorder=-10)
            ax_bg.imshow(bg, aspect="auto", alpha=alpha)
            ax_bg.axis("off")
    except Exception:
        pass


def _new_page(title=None, subtitle=None, logo=True, background=False):
    fig = plt.figure(figsize=(PAGE_W, PAGE_H))
    fig.patch.set_facecolor("white")
    if background:
        _add_background(fig)
    if logo:
        _add_logo(fig)
    y = 0.965
    if title:
        fig.text(LEFT, y, title, fontsize=16, fontweight="bold", color="#1f3864", va="top")
        y -= 0.028
    if subtitle:
        fig.text(LEFT, y, subtitle, fontsize=9, color="#555555", va="top")
        y -= 0.022
    return fig, y


def _footer(fig, page_no, account_id):
    fig.text(LEFT, 0.025, f"AF5353 Simulation Trading — Performance Report — {account_id} — page {page_no}",
             fontsize=7.5, color="#777777")
    fig.text(RIGHT, 0.025, f"Generated {datetime.now().strftime('%Y-%m-%d %H:%M')}",
             fontsize=7.5, color="#777777", ha="right")


def _draw_table(fig, y_top, headers, rows, col_widths, font_size=7.5, row_h=0.0205,
                header_color="#1f3864", max_rows=None):
    """Draw a simple text table; returns y bottom. col_widths are fractions summing to 1."""
    x0 = LEFT
    total_w = RIGHT - LEFT
    rows = rows if max_rows is None else rows[:max_rows]
    y = y_top
    # header
    x = x0
    for h, w in zip(headers, col_widths):
        fig.text(x + 0.004, y, str(h), fontsize=font_size, fontweight="bold", color=header_color, va="top")
        x += w * total_w
    y -= row_h * 1.15
    fig.add_artist(plt.Line2D([x0, RIGHT], [y + row_h * 0.45, y + row_h * 0.45],
                              color="#1f3864", linewidth=0.8))
    for i, row in enumerate(rows):
        if y < 0.055:
            break
        x = x0
        color = "#111111" if i % 2 == 0 else "#333333"
        for val, w in zip(row, col_widths):
            fig.text(x + 0.004, y, str(val), fontsize=font_size, color=color, va="top")
            x += w * total_w
        y -= row_h
    return y


def _paginate_rows(rows, n):
    return [rows[i:i + n] for i in range(0, len(rows), n)] or [[]]


def _page_summary(conn, acc, m, pdf, page_no):
    fig, y = _new_page("Student Performance Report",
                       f"{acc.get('display_name')}  ({acc.get('account_id')})   Class: {acc.get('class_id') or 'n/a'}   "
                       f"Role: {acc.get('role')}", background=True)
    c1 = f"Composite score: {m.get('composite_score', 0):.1f} / 100      " \
         f"As of: {conn.execute('SELECT MAX(date) d FROM portfolio_daily WHERE account_id=?', (acc['account_id'],)).fetchone()['d'] or 'n/a'}"
    fig.text(LEFT, y - 0.005, c1, fontsize=9.5, color="#1f3864", va="top")
    y -= 0.038

    metrics = [
        ("Total Return", _pct(m.get("total_return")), "Benchmark Return", _pct(m.get("benchmark_return"))),
        ("Excess Return", _pct(m.get("excess_return")), "Annualized Return", _pct(m.get("annualized_return"))),
        ("Annualized Volatility", _pct(m.get("annualized_vol")), "Sharpe Ratio", _num(m.get("sharpe"), 3)),
        ("Max Drawdown", _pct(m.get("max_drawdown")), "Alpha (annualized)", _pct(m.get("alpha"))),
        ("Beta", _num(m.get("beta"), 3), "Alpha p-value", _num(m.get("alpha_pvalue"), 4)),
        ("Tracking Error", _pct(m.get("tracking_error")), "Information Ratio", _num(m.get("information_ratio"), 3)),
        ("Ending Equity", _money(m.get("end_equity")), "Initial Cash", _money(m.get("initial_cash"))),
        ("Number of Trades", str(m.get("n_trades", 0)), "Closed-trade Win Rate", _pct(m.get("win_rate"), 1)),
        ("Trading Log Quality", f"{float(m.get('trading_log_quality') or 0):.2f} / 1.00", "Trading Days", str(m.get("n_days", 0))),
        ("Total Financing Costs", _money(m.get("total_financing_cost")), "Composite Score", f"{float(m.get('composite_score') or 0):.1f}"),
    ]
    headers = ["Metric", "Value", "Metric", "Value"]
    rows = [[a, b, c, d] for a, b, c, d in metrics]
    y = _draw_table(fig, y, headers, rows, [0.28, 0.22, 0.28, 0.22], font_size=9, row_h=0.023)
    y -= 0.018
    fig.text(LEFT, y, "Benchmark: 7 asset classes equal weight (US Equity, International Equity, Fixed Income, "
                      "Commodities, Gold, Real Estate, Cash/T-bill), 1/7 each, rebalanced daily.",
             fontsize=8, color="#444444", va="top")
    y -= 0.025

    # Equity curve chart
    bal = conn.execute(
        "SELECT date, equity FROM portfolio_daily WHERE account_id=? ORDER BY date",
        (acc["account_id"],)).fetchall()
    if bal:
        dates = [str(r["date"]) for r in bal]
        eq = np.array([float(r["equity"]) for r in bal])
        bdf = analytics.benchmark_equity_for_dates(conn, dates)
        bench = bdf["bench_equity"].astype(float).values if len(bdf) == len(dates) else None
        ax = fig.add_axes([LEFT + 0.015, y - 0.38, RIGHT - LEFT - 0.03, 0.35])
        x = np.arange(len(dates))
        ax.plot(x, eq, color="#1f3864", linewidth=1.8, label="Portfolio equity")
        if bench is not None and len(bench) == len(x):
            ax.plot(x, bench, color="#c55a11", linewidth=1.5, linestyle="--",
                    label="Equal-weight 7-class benchmark")
        step = max(1, len(x) // 8)
        ax.set_xticks(x[::step])
        ax.set_xticklabels([dates[i] for i in range(0, len(x), step)], rotation=30, ha="right", fontsize=7)
        ax.set_ylabel("Equity ($)", fontsize=8)
        ax.set_title("Equity Curve vs Benchmark", fontsize=11, color="#1f3864")
        ax.grid(alpha=0.25)
        ax.legend(fontsize=8, loc="best")
        ax.tick_params(axis="y", labelsize=7)
    _footer(fig, page_no, acc["account_id"])
    pdf.savefig(fig)
    plt.close(fig)
    return page_no + 1


def _page_charts(conn, acc, pdf, page_no):
    aw = export_data.average_class_weights(conn, acc["account_id"])
    pnl = export_data.daily_pnl_frame(conn, acc["account_id"])
    fig, y = _new_page("Portfolio Charts",
                       "Average asset-class weighting and daily gain / loss (financing costs included in daily P&L)")
    palette = ["#1f3864", "#2e75b6", "#8faadc", "#c55a11", "#ed7d31", "#a5a5a5", "#70ad47", "#7030a0", "#bf9000"]
    if len(aw):
        ax1 = fig.add_axes([LEFT + 0.01, 0.49, 0.45, 0.37])
        shares = aw["Share"].values
        labels = aw["Asset_Class"].values
        colors = [palette[i % len(palette)] for i in range(len(labels))]
        def _fmt(pct):
            return f"{pct:.1f}%" if pct >= 0.04 else ""
        ax1.pie(shares, labels=None, autopct=_fmt, colors=colors, startangle=90,
                textprops={"fontsize": 7})
        ax1.set_title("Average Asset-Class Weighting", fontsize=11, color="#1f3864")
        ax1.axis("equal")
        # legend below
        legend_labels = []
        for c, s, w in zip(labels, shares, aw["Average_Weight"].values):
            legend_labels.append(f"{c}: {s*100:.1f}% (avg net {w*100:.1f}%)")
        fig.legend(legend_labels, loc="upper left", bbox_to_anchor=(LEFT + 0.02, 0.475),
                   fontsize=7, frameon=False, ncol=2)
        if aw["Has_Short"].any():
            fig.text(LEFT + 0.01, 0.40,
                     "Note: short positions exist; pie shares show average gross exposure (absolute weights).",
                     fontsize=7, color="#666666")
    else:
        fig.text(LEFT, y - 0.02, "No asset-class weight history yet.", fontsize=10, color="#666666", va="top")

    if len(pnl):
        ax2 = fig.add_axes([LEFT + 0.06, 0.10, 0.86, 0.27])
        x = np.arange(len(pnl))
        vals = pnl["Daily_PnL"].astype(float).values
        colors = ["#2ca02c" if v >= 0 else "#d62728" for v in vals]
        ax2.bar(x, vals, color=colors, width=0.8)
        ax2.axhline(0, color="#333333", linewidth=0.7)
        step = max(1, len(x) // 8)
        ax2.set_xticks(x[::step])
        ax2.set_xticklabels([str(d)[:10] for d in pnl["Date"].values[::step]], rotation=30, ha="right", fontsize=6.5)
        ax2.set_ylabel("Daily P&L ($)", fontsize=8)
        ax2.set_title("Daily Gain / Loss", fontsize=11, color="#1f3864")
        ax2.tick_params(axis="y", labelsize=7)
        ax2.grid(axis="y", alpha=0.25)
    else:
        fig.text(LEFT, 0.28, "No daily P&L history yet.", fontsize=10, color="#666666", va="top")
    _footer(fig, page_no, acc["account_id"])
    pdf.savefig(fig)
    plt.close(fig)
    return page_no + 1


def _page_attribution(conn, acc, pdf, page_no):
    att, totals = analytics.attribution(conn, acc["account_id"])
    fig, y = _new_page("Brinson Performance Attribution", "Net weights (long − short); Cash/T-bill is a separate asset class. "
                                                          "Benchmark = 1/7 in each of 7 asset classes, daily rebalanced.")
    headers = ["Effect", "Cumulative contribution"]
    rows = [
        ["Asset Allocation", _pct(totals.get("allocation"))],
        ["Asset Selection (Stock/ETF)", _pct(totals.get("selection"))],
        ["Interaction", _pct(totals.get("interaction"))],
        ["Total Attribution", _pct(totals.get("total"))],
    ]
    y = _draw_table(fig, y, headers, rows, [0.5, 0.5], font_size=10, row_h=0.026)
    y -= 0.018

    bc = totals.get("by_class") or {}
    if bc:
        fig.text(LEFT, y, "Cumulative attribution by asset class", fontsize=11,
                 fontweight="bold", color="#1f3864", va="top")
        y -= 0.024
        headers = ["Asset class", "Allocation", "Selection", "Interaction", "Total"]
        rows = []
        for cls in list(config.BENCHMARK_CLASSES) + sorted(set(bc) - set(config.BENCHMARK_CLASSES)):
            if cls not in bc:
                continue
            d = bc[cls]
            tot_c = d["allocation"] + d["selection"] + d["interaction"]
            rows.append([cls, _pct(d["allocation"]), _pct(d["selection"]),
                         _pct(d["interaction"]), _pct(tot_c)])
        y = _draw_table(fig, y, headers, rows, [0.28, 0.18, 0.18, 0.18, 0.18],
                        font_size=8, row_h=0.0205)
    y -= 0.02

    # Latest class weights/returns table
    fig.text(LEFT, y, "Latest snapshot: class weights and class returns (net weights)", fontsize=11,
             fontweight="bold", color="#1f3864", va="top")
    y -= 0.025
    cw = analytics.daily_class_weights(conn, acc["account_id"])
    if len(cw):
        latest = cw["date"].max()
        sub = cw[cw["date"] == latest].copy()
        sub["cls"] = sub["asset_class"].apply(analytics._class_norm)
        headers = ["Asset class", "Portfolio weight", "Benchmark weight", "Net value ($)", "Daily P&L ($)"]
        rows = []
        for cls in config.BENCHMARK_CLASSES:
            r = sub[sub["cls"] == cls]
            w = float(r["weight"].iloc[0]) if len(r) else 0.0
            sv = float(r["signed_value"].iloc[0]) if len(r) else 0.0
            pnl = float(r["daily_pnl"].iloc[0]) if len(r) and r["daily_pnl"].iloc[0] is not None else 0.0
            rows.append([cls, _pct(w), _pct(1.0 / len(config.BENCHMARK_CLASSES)), _money(sv), _money(pnl)])
        for cls in sorted(set(sub["cls"]) - set(config.BENCHMARK_CLASSES)):
            r = sub[sub["cls"] == cls]
            rows.append([f"{cls} (not in benchmark)", _pct(float(r["weight"].iloc[0])), _pct(0.0),
                         _money(float(r["signed_value"].iloc[0])),
                         _money(float(r["daily_pnl"].iloc[0]) if r["daily_pnl"].iloc[0] is not None else 0.0)])
        y = _draw_table(fig, y, headers, rows,
                        [0.26, 0.17, 0.17, 0.20, 0.20], font_size=8.5, row_h=0.023)
        fig.text(LEFT, y - 0.004, f"Latest snapshot date: {latest}", fontsize=7.5, color="#666666", va="top")
    else:
        fig.text(LEFT, y, "No daily class-weight snapshots yet.", fontsize=9, color="#666666", va="top")
    _footer(fig, page_no, acc["account_id"])
    pdf.savefig(fig)
    plt.close(fig)
    return page_no + 1


def _page_class_weights(conn, acc, pdf, page_no):
    cw = analytics.daily_class_weights(conn, acc["account_id"])
    fig, y = _new_page("Daily Asset-Class Investment Weights",
                       "Each row is one trading day. Weights are net weights (long − short) as a share of total equity; "
                       "Cash / T-bill is shown separately.")
    if not len(cw):
        fig.text(LEFT, y - 0.02, "No daily class-weight data yet.", fontsize=10, color="#666666", va="top")
        _footer(fig, page_no, acc["account_id"]); pdf.savefig(fig); plt.close(fig)
        return page_no + 1
    cw = cw.copy()
    cw["cls"] = cw["asset_class"].apply(analytics._class_norm)
    classes = list(config.BENCHMARK_CLASSES) + sorted(set(cw["cls"]) - set(config.BENCHMARK_CLASSES))
    piv = cw.pivot_table(index="date", columns="cls", values="weight", aggfunc="sum").fillna(0.0)
    for c in classes:
        if c not in piv.columns:
            piv[c] = 0.0
    piv = piv.sort_index(ascending=False)
    headers = ["Date"] + classes
    n = len(headers)
    widths = [0.13] + [(0.87 / max(1, n - 1))] * (n - 1)
    font = 7.0 if n <= 9 else 6.2
    rows = []
    for d, r in piv.iterrows():
        rows.append([str(d)[:10]] + [f"{float(r[c]) * 100:.1f}%" for c in classes])
    pages = _paginate_rows(rows, 38)
    for pi, chunk in enumerate(pages):
        if pi > 0:
            fig, y = _new_page("Daily Asset-Class Investment Weights (continued)")
        y = _draw_table(fig, y, headers, chunk, widths, font_size=font, row_h=0.0195)
        _footer(fig, page_no, acc["account_id"]); pdf.savefig(fig); plt.close(fig)
        page_no += 1
    return page_no


def _page_daily_pnl(conn, acc, pdf, page_no):
    rows = conn.execute(
        "SELECT date, equity, daily_pnl, total_return FROM portfolio_daily WHERE account_id=? ORDER BY date DESC",
        (acc["account_id"],)).fetchall()
    data = [db._rowdict(r) for r in rows]
    fig, y = _new_page("Daily Gain / Loss vs Benchmark",
                       "Daily P&L is the change in total equity from the previous trading day; benchmark daily return is "
                       "the equal-weight 7-class benchmark return on the same date.")
    if not data:
        fig.text(LEFT, y - 0.02, "No daily performance data yet.", fontsize=10, color="#666666", va="top")
        _footer(fig, page_no, acc["account_id"]); pdf.savefig(fig); plt.close(fig)
        return page_no + 1
    dates = sorted(str(r["date"]) for r in data)
    bdf = analytics.benchmark_equity_for_dates(conn, dates)
    bmap = {str(r["date"]): float(r["bench_ret"]) for _, r in bdf.iterrows()} if len(bdf) else {}
    out = []
    prev_eq = None
    for r in sorted(data, key=lambda x: str(x["date"])):
        d = str(r["date"])
        eq = float(r["equity"])
        pnl = float(r["daily_pnl"] or 0.0)
        ret = (eq / prev_eq - 1.0) if prev_eq else None
        br = bmap.get(d, 0.0)
        out.append([d, _money(eq), _money(pnl), _pct(ret) if ret is not None else "n/a",
                    _pct(br), _pct((ret - br) if ret is not None else None)])
        prev_eq = eq
    out = out[::-1]
    headers = ["Date", "Equity", "Daily P&L", "Portfolio Return", "Benchmark Return", "Active Return"]
    pages = _paginate_rows(out, 38)
    for pi, chunk in enumerate(pages):
        if pi > 0:
            fig, y = _new_page("Daily Gain / Loss vs Benchmark (continued)")
        y = _draw_table(fig, y, headers, chunk, [0.15, 0.17, 0.17, 0.17, 0.17, 0.17], font_size=7.5, row_h=0.0195)
        _footer(fig, page_no, acc["account_id"]); pdf.savefig(fig); plt.close(fig)
        page_no += 1
    return page_no


def _page_holdings(conn, acc, pdf, page_no):
    row = conn.execute(
        "SELECT date FROM portfolio_daily WHERE account_id=? ORDER BY date DESC LIMIT 1",
        (acc["account_id"],)).fetchone()
    fig, y = _new_page("Latest Holdings", "")
    if not row:
        fig.text(LEFT, y - 0.02, "No portfolio snapshot yet.", fontsize=10, color="#666666", va="top")
        _footer(fig, page_no, acc["account_id"]); pdf.savefig(fig); plt.close(fig)
        return page_no + 1
    d = row["date"]
    fig.text(LEFT, y, f"Snapshot date: {d}", fontsize=9, color="#555555", va="top")
    y -= 0.024
    holds = conn.execute(
        """SELECT h.ticker, a.name, h.side, h.quantity, h.close_price, h.market_value, h.weight,
                  h.avg_cost, h.unrealized_pnl, h.daily_pnl
           FROM portfolio_daily_holdings h LEFT JOIN assets a ON h.ticker=a.ticker
           WHERE h.account_id=? AND h.date=? ORDER BY h.side, h.market_value DESC""",
        (acc["account_id"], d)).fetchall()
    headers = ["Ticker", "Name", "Side", "Qty", "Close", "Market Value", "Weight", "Unrealized P&L", "Daily P&L"]
    rows = []
    for r in holds:
        r = db._rowdict(r)
        rows.append([r["ticker"], (r.get("name") or "")[:28], r["side"], f"{float(r['quantity']):,.0f}",
                     _num(r["close_price"]), _money(r["market_value"]), _pct(r["weight"]),
                     _money(r["unrealized_pnl"]), _money(r["daily_pnl"])])
    if not rows:
        rows = [["—", "No positions (all cash)", "", "", "", "", "", "", ""]]
    y = _draw_table(fig, y, headers, rows[:38], [0.09, 0.24, 0.07, 0.08, 0.09, 0.13, 0.09, 0.11, 0.10],
                    font_size=7.5, row_h=0.021)
    _footer(fig, page_no, acc["account_id"]); pdf.savefig(fig); plt.close(fig)
    return page_no + 1


def _page_trades(conn, acc, pdf, page_no):
    trades = export_data.trade_pnl_details(conn, acc["account_id"])
    headers = ["Date", "Ticker", "Side", "Qty", "Price", "Realized P&L", "Unrealized P&L", "Total P&L", "Status", "Trading Log"]
    out = []
    for t in trades:
        out.append([
            str(t["Date"])[:10], t["Ticker"], t["Side"], f"{float(t['Quantity']):,.0f}",
            _num(t["Execution_Price"], 4),
            _money(t.get("Realized_PnL")), _money(t.get("Unrealized_PnL")),
            _money(t.get("Total_PnL")), t.get("P&L_Status", ""),
            str(t.get("Trading_Log") or "")[:64],
        ])
    if not out:
        out = [["—", "No trades yet", "", "", "", "", "", "", "", ""]]
    pages = _paginate_rows(out, 36)
    widths = [0.09, 0.06, 0.06, 0.05, 0.07, 0.10, 0.11, 0.10, 0.12, 0.24]
    for pi, chunk in enumerate(pages):
        fig, y = _new_page("Trade History, Per-Trade P&L and Trading Logs" + (" (continued)" if pi else ""),
                           "Opening trades show Unrealized P&L on remaining FIFO lots (and realized portion once partly closed); "
                           "closing trades show FIFO Realized P&L." if pi == 0 else None)
        y = _draw_table(fig, y, headers, chunk, widths, font_size=6.8, row_h=0.021)
        _footer(fig, page_no, acc["account_id"]); pdf.savefig(fig); plt.close(fig)
        page_no += 1
    return page_no


def generate_report_pdf(conn, account_id):
    """Generate a multi-page PDF performance report and return bytes."""
    acc = db.get_account(conn, account_id)
    if acc is None:
        raise ValueError(f"Unknown account: {account_id}")
    m = analytics.account_metrics(conn, account_id)
    all_m = analytics.all_student_metrics(conn)
    if all_m:
        m["composite_score"] = analytics.composite_score(m, all_m)
    bio = io.BytesIO()
    with PdfPages(bio, metadata={"Title": f"AF5353 Performance Report — {account_id}",
                                 "Author": "AF5353 Simulation Trading"}) as pdf:
        page_no = 1
        page_no = _page_summary(conn, acc, m, pdf, page_no)
        page_no = _page_charts(conn, acc, pdf, page_no)
        page_no = _page_attribution(conn, acc, pdf, page_no)
        page_no = _page_holdings(conn, acc, pdf, page_no)
        page_no = _page_class_weights(conn, acc, pdf, page_no)
        page_no = _page_daily_pnl(conn, acc, pdf, page_no)
        page_no = _page_trades(conn, acc, pdf, page_no)
    return bio.getvalue()


def save_report(conn, account_id, path):
    data = generate_report_pdf(conn, account_id)
    with open(path, "wb") as f:
        f.write(data)
    return path
