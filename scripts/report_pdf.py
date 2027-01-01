"""Professional performance report PDF for AF5353 Simulation Trading.

Layout follows the AF5353 strategy report style (navy header band with PolyU logo,
section rules, KPI tiles, clean tables, drawdown chart and disclaimer footer).

Report frequency:
  - formal students / other non-test accounts: daily performance detail
  - test_student accounts: monthly performance detail only
"""

from __future__ import annotations

import io
import math
from datetime import date
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.dates as mdates
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
from matplotlib.backends.backend_pdf import PdfPages
from matplotlib.patches import FancyBboxPatch, Patch, Rectangle

import config
import db

try:
    import analytics
    import export_data
    import trading
except Exception:  # pragma: no cover
    from scripts import analytics
    from scripts import export_data
    from scripts import trading

PAGE_W, PAGE_H = 8.5, 11.0
NAVY = "#1f3864"
BLUE = "#4c78a8"
ORANGE = "#f58518"
GRAY = "#555555"
LGRAY = "#e5e9f0"
BG_TILE = "#f2f5fa"
RED = "#b03a2e"
GREEN = "#1e8449"
FOOTER = ("For academic and teaching use only. Past performance is not indicative of future results. "
          "Data: AF5353 Simulation Trading platform, Yahoo Finance / yfinance, FRED DGS3MO.")
ASSETS_DIR = Path(__file__).resolve().parents[1] / "assets"
LOGO_PATH = ASSETS_DIR / "polyu_logo.png"


# ---------------------------------------------------------------------------
# Layout helpers (inches from top-left)
# ---------------------------------------------------------------------------
def _fx(x):
    return x / PAGE_W


def _fy(y):
    return 1.0 - y / PAGE_H


def _text(fig, x, y, s, size=8.5, color="#222222", weight="normal", ha="left", va="top", zorder=10, style="normal"):
    fig.text(_fx(x), _fy(y), str(s), fontsize=size, color=color, fontweight=weight,
             ha=ha, va=va, zorder=zorder, style=style)


def _draw_logo(fig):
    if not LOGO_PATH.exists():
        return
    try:
        img = plt.imread(str(LOGO_PATH))
        panel_h, panel_w = 0.70, 2.70
        fig.add_artist(Rectangle((0, 1 - panel_h / PAGE_H), _fx(panel_w),
                                 panel_h / PAGE_H, transform=fig.transFigure,
                                 facecolor="white", edgecolor="none", zorder=4.5))
        img_h = 0.42
        img_w = img_h * img.shape[1] / img.shape[0]
        if img_w > panel_w - 0.20:
            img_w = panel_w - 0.20
            img_h = img_w * img.shape[0] / img.shape[1]
        x0 = (panel_w - img_w) / 2.0
        y0 = (panel_h - img_h) / 2.0
        ax_img = fig.add_axes([_fx(x0), _fy(y0 + img_h), _fx(img_w), img_h / PAGE_H], zorder=6)
        ax_img.imshow(img, interpolation="lanczos")
        ax_img.axis("off")
    except Exception:
        pass


def _header(fig, title, subtitle, page_no, total_pages):
    fig.add_artist(Rectangle((0, 1 - 0.95 / PAGE_H), 1, 0.95 / PAGE_H,
                             transform=fig.transFigure, facecolor=NAVY, edgecolor="none", zorder=4))
    _draw_logo(fig)
    title_size = min(13.5, max(9.5, 260.0 / (0.60 * max(1, len(title)))))
    _text(fig, 3.18, 0.20, title, size=title_size, color="white", weight="bold")
    _text(fig, 0.40, 0.71, subtitle, size=7.4, color="#c9d6ea")
    _text(fig, 8.10, 0.22, "AF5353", size=8.8, color="white", weight="bold", ha="right")
    _text(fig, 8.10, 0.54, f"Page {page_no} of {total_pages}", size=7.4, color="#c9d6ea", ha="right")


def _footer(fig):
    fig.add_artist(Rectangle((_fx(0.45), _fy(10.70)), _fx(7.60), 0.008 / PAGE_H,
                             transform=fig.transFigure, facecolor=LGRAY, edgecolor="none"))
    _text(fig, 0.45, 10.78, FOOTER, size=5.9, color="#777777")


def _section(fig, x, y, w, title):
    _text(fig, x, y, title.upper(), size=9.1, color=NAVY, weight="bold")
    fig.add_artist(Rectangle((_fx(x), _fy(y + 0.22)), _fx(w), 0.010 / PAGE_H,
                             transform=fig.transFigure, facecolor=NAVY, edgecolor="none"))
    return y + 0.34


def _table(fig, x, y, w, rows, col_labels=None, col_widths=None, row_h=0.23,
           fontsize=7.6, head_fontsize=7.6, aligns=None, color_fn=None,
           bold_rows=(), bg_rows=None):
    if not rows:
        return y
    ncol = len(rows[0])
    if col_widths is None:
        col_widths = [1.0 / ncol] * ncol
    cw = np.asarray(col_widths, dtype=float)
    if cw.sum() > 1.5:
        cw = cw / cw.sum()
    if aligns is None:
        aligns = ["left"] + ["right"] * (ncol - 1)
    header = col_labels is not None
    nrow = len(rows) + (1 if header else 0)
    h = row_h * nrow
    ax = fig.add_axes([_fx(x), _fy(y + h), _fx(w), h / PAGE_H], zorder=2)
    ax.set_xlim(0, 1)
    ax.set_ylim(0, nrow)
    ax.axis("off")
    xs = np.concatenate([[0.0], np.cumsum(cw)])
    for i in range(nrow):
        ybot = nrow - 1 - i
        if header and i == 0:
            bg, fg, fs, wt = NAVY, "white", head_fontsize, "bold"
            cells = col_labels
        else:
            r = i - (1 if header else 0)
            cells = rows[r]
            bg = "white"
            if bg_rows and r in bg_rows:
                bg = bg_rows[r]
            elif r % 2 == 1:
                bg = "#f5f7fb"
            fg, fs = "#222222", fontsize
            wt = "bold" if r in bold_rows else "normal"
        ax.add_patch(Rectangle((0, ybot), 1, 1, facecolor=bg, edgecolor="none", zorder=0))
        for j, val in enumerate(cells):
            s = "" if val is None else str(val)
            ha = aligns[j]
            tx = xs[j] + 0.010 if ha == "left" else (xs[j + 1] - 0.010 if ha == "right" else (xs[j] + xs[j + 1]) / 2)
            col = fg
            if not (header and i == 0) and color_fn is not None and (ha == "right" or ha == "center"):
                col = color_fn(s) or fg
            ax.text(tx, ybot + 0.5, s, ha=ha, va="center", fontsize=fs,
                    color=col, fontweight=wt, clip_on=False)
    ax.plot([0, 1], [0, 0], color="#c9d3e0", lw=0.6, clip_on=False)
    return y + h


def _tile(fig, x, y, w, h, label, value, sub=None, value_color=NAVY):
    fig.add_artist(FancyBboxPatch(
        (_fx(x), _fy(y + h)), _fx(w), h / PAGE_H,
        boxstyle="round,pad=0,rounding_size=0.008", transform=fig.transFigure,
        facecolor=BG_TILE, edgecolor="#c9d6e8", linewidth=0.8, zorder=1))
    _text(fig, x + 0.11, y + 0.10, label.upper(), size=5.9, color="#5b6b82", weight="bold")
    _text(fig, x + 0.11, y + 0.28, value, size=12.8, color=value_color, weight="bold")
    if sub:
        _text(fig, x + 0.11, y + 0.63, sub, size=6.2, color="#5b6b82")


def _tiles(fig, x, y, w, tiles, h=0.86, gap=0.12):
    n = len(tiles)
    bw = (w - gap * (n - 1)) / n
    for i, t in enumerate(tiles):
        _tile(fig, x + i * (bw + gap), y, bw, h, t["label"], t["value"], t.get("sub"), t.get("color", NAVY))
    return y + h


def _chart_ax(fig, x, y, w, h):
    ax = fig.add_axes([_fx(x), _fy(y + h), _fx(w), h / PAGE_H], zorder=2)
    for s in ("top", "right"):
        ax.spines[s].set_visible(False)
    ax.spines["left"].set_color("#9aa7b8")
    ax.spines["bottom"].set_color("#9aa7b8")
    ax.tick_params(colors="#333333", labelsize=7.2)
    ax.grid(alpha=0.25, color="#9aa7b8", linewidth=0.5)
    ax.set_axisbelow(True)
    return ax


def _fmt_pct(v, d=2, signed=True):
    try:
        if v is None or (isinstance(v, float) and (np.isnan(v) or np.isinf(v))):
            return "n/a"
        return f"{float(v) * 100:+,.{d}f}%" if signed else f"{float(v) * 100:,.{d}f}%"
    except Exception:
        return "n/a"


def _fmt_money(v, d=2, signed=False):
    try:
        if v is None or (isinstance(v, float) and (np.isnan(v) or np.isinf(v))):
            return "n/a"
        if signed:
            return f"{float(v):+,.{d}f}"
        return f"${float(v):,.{d}f}"
    except Exception:
        return "n/a"


def _fmt_num(v, d=3):
    try:
        if v is None or (isinstance(v, float) and (np.isnan(v) or np.isinf(v))):
            return "n/a"
        return f"{float(v):,.{d}f}"
    except Exception:
        return "n/a"


def _signed_color(s):
    s = str(s).strip()
    if s.startswith("-") and s not in ("-", "-0", "-0.00%"):
        return RED
    if s.startswith("+"):
        return GREEN
    return None


# ---------------------------------------------------------------------------
# Data preparation
# ---------------------------------------------------------------------------
def _benchmark_metrics(conn, dp, init_cash):
    if len(dp) == 0:
        return {}
    bvals = dp["Benchmark_Value"].astype(float).values
    brets = dp["Benchmark_Daily_Return"].astype(float).values
    n = max(1, len(brets))
    total = bvals[-1] / init_cash - 1.0 if init_cash else 0.0
    ann_ret = (1 + total) ** (config.TRADING_DAYS_PER_YEAR / n) - 1.0 if total > -1 else -1.0
    vol = float(np.std(brets, ddof=1) * np.sqrt(config.TRADING_DAYS_PER_YEAR)) if len(brets) > 1 else 0.0
    # T-bill alignment for benchmark Sharpe
    trows = conn.execute("SELECT date, daily_rf FROM tbill_rates ORDER BY date").fetchall()
    tdates = [str(r["date"]) for r in trows]
    tvals = [float(r["daily_rf"]) if r["daily_rf"] is not None else 0.0 for r in trows]
    rf = []
    for d in dp["Date"].astype(str):
        import bisect
        idx = bisect.bisect_right(tdates, d) - 1
        rf.append(tvals[idx] if idx >= 0 else 0.0)
    rf = np.array(rf)
    ex = brets - rf
    std_ex = float(np.std(ex, ddof=1)) if len(ex) > 1 else 0.0
    sharpe = float(np.mean(ex) / std_ex * np.sqrt(config.TRADING_DAYS_PER_YEAR)) if len(ex) > 1 and std_ex > 1e-9 else 0.0
    peak = init_cash
    mdd = 0.0
    for v in bvals:
        peak = max(peak, v)
        if peak > 0:
            mdd = min(mdd, v / peak - 1.0)
    return {"total_return": total, "annualized_return": ann_ret, "annualized_vol": vol,
            "sharpe": sharpe, "max_drawdown": abs(mdd), "bvals": bvals, "brets": brets}


def _monthly_table(dp, init_cash):
    if len(dp) == 0:
        return pd.DataFrame()
    d = dp.copy()
    d["dt"] = pd.to_datetime(d["Date"])
    d["MonthKey"] = d["dt"].dt.strftime("%Y-%m")
    rows = []
    prev_val = float(init_cash)
    prev_bench = float(init_cash)
    for key, grp in d.groupby("MonthKey", sort=True):
        grp = grp.sort_values("dt")
        end = grp.iloc[-1]
        val = float(end["Portfolio_Value"])
        bval = float(end["Benchmark_Value"])
        mret = val / prev_val - 1.0 if prev_val else 0.0
        bret = bval / prev_bench - 1.0 if prev_bench else 0.0
        rows.append({
            "MonthKey": key,
            "Month": pd.Timestamp(key + "-01").strftime("%b %Y"),
            "End Value": val,
            "Monthly P&L": val - prev_val,
            "Monthly Return": mret,
            "Cumulative Return": val / init_cash - 1.0 if init_cash else 0.0,
            "Benchmark Return": bret,
            "Active Return": mret - bret,
        })
        prev_val = val
        prev_bench = bval
    return pd.DataFrame(rows)


def _yearly_table(dp, init_cash):
    if len(dp) == 0:
        return []
    d = dp.copy()
    d["dt"] = pd.to_datetime(d["Date"])
    d["Year"] = d["dt"].dt.year
    rows = []
    prev_val = float(init_cash)
    prev_bench = float(init_cash)
    for yr, grp in d.groupby("Year", sort=True):
        grp = grp.sort_values("dt")
        end = grp.iloc[-1]
        val = float(end["Portfolio_Value"])
        bval = float(end["Benchmark_Value"])
        pret = val / prev_val - 1.0 if prev_val else 0.0
        bret = bval / prev_bench - 1.0 if prev_bench else 0.0
        rows.append((str(int(yr)), _fmt_pct(pret), _fmt_pct(bret), _fmt_pct(pret - bret)))
        prev_val = val
        prev_bench = bval
    return rows


def _drawdown_series(vals):
    v = np.asarray(vals, dtype=float)
    if len(v) == 0:
        return v
    peak = np.maximum.accumulate(v)
    with np.errstate(divide="ignore", invalid="ignore"):
        dd = np.where(peak > 0, v / peak - 1.0, 0.0) * 100.0
    return dd


def _safe_truncate(s, n):
    s = str(s or "")
    return s if len(s) <= n else s[: n - 1] + "…"


# ---------------------------------------------------------------------------
# Page builders
# ---------------------------------------------------------------------------
def _page_summary(fig, ctx):
    acc, m, bm, dp = ctx["acc"], ctx["m"], ctx["bm"], ctx["dp"]
    y = 1.18
    y = _section(fig, 0.45, y, 7.6, "Account Profile")
    class_id = acc.get("class_id") or "-"
    role_lbl = {"student": "Student", "test_student": "Test student (backdated trading)",
                "admin": "Teacher / Admin", "ta": "Teaching Assistant",
                "virtual_expert": "Virtual strategy expert", "virtual_ai": "Virtual AI expert",
                "benchmark": "Benchmark account"}.get(acc.get("role"), acc.get("role") or "")
    mandate = ("Discretionary multi-asset trading; each trade requires a trading log"
               if acc.get("role") in ("student", "test_student") else
               (acc.get("strategy_description") or "Systematic strategy account"))
    profile_rows = [
        ["Account holder", f"{acc.get('display_name')} ({acc.get('account_id')})"],
        ["Role / class", f"{role_lbl}  |  Class: {class_id}"],
        ["Strategy / mandate", _safe_truncate(mandate, 118)],
        ["Benchmark", "Equal-weight 7 asset classes incl. Cash/T-bill, 1/7 each, daily rebalanced"],
        ["Reporting frequency", "Monthly (test student account)" if ctx["is_test"] else "Daily"],
        ["Reporting period", f"{ctx['start_date']} – {ctx['end_date']} ({ctx['n_days']} trading snapshots)"],
        ["Execution & costs", "Daily close + bid-ask spread + temporary market impact; "
                              "short borrow 2.0%/year; margin financing 5.0%/year"],
        ["Equity (Gross vs Net of all costs)",
         (lambda cs, e: f"Gross: {_fmt_money(e + cs['total_cost'])}  |  Net: {_fmt_money(e)}  |  "
                        f"Cumulative all costs: {_fmt_money(cs['total_cost'])} "
                        f"(spread {_fmt_money(cs['spread_cost'])}, impact {_fmt_money(cs['impact_cost'])}, "
                        f"fees {_fmt_money(cs['fees'])}, financing {_fmt_money(cs['financing_cost'])})")(
             ctx.get("costs") or {"total_cost": 0, "spread_cost": 0, "impact_cost": 0, "fees": 0, "financing_cost": 0},
             float(m.get("end_equity") or 0))],
        ["Data sources", "AF5353 Simulation Trading platform; Yahoo Finance / yfinance; FRED DGS3MO T-bill"],
    ]
    y = _table(fig, 0.45, y, 7.6, profile_rows, col_labels=None,
               col_widths=[0.215, 0.785], row_h=0.235, fontsize=7.3, aligns=["left", "left"])
    y += 0.22

    # KPI tiles (2 rows x 4)
    y = _section(fig, 0.45, y, 7.6, "Performance Summary")
    bw = (7.6 - 3 * 0.12) / 4
    tiles1 = [
        {"label": "Total return", "value": _fmt_pct(m.get("total_return")),
         "sub": f"Benchmark: {_fmt_pct(m.get('benchmark_return'))}",
         "color": GREEN if (m.get("total_return") or 0) >= 0 else RED},
        {"label": "Benchmark return", "value": _fmt_pct(m.get("benchmark_return")),
         "sub": f"Excess: {_fmt_pct(m.get('excess_return'))}"},
        {"label": "Excess return", "value": _fmt_pct(m.get("excess_return")),
         "sub": "Portfolio minus benchmark",
         "color": GREEN if (m.get("excess_return") or 0) >= 0 else RED},
        {"label": "Ending equity", "value": _fmt_money(m.get("end_equity")),
         "sub": f"Initial: {_fmt_money(m.get('initial_cash'))}"},
    ]
    _tiles(fig, 0.45, y, 7.6, tiles1, h=0.80)
    y2 = y + 0.80 + 0.10
    tiles2 = [
        {"label": "Sharpe ratio", "value": _fmt_num(m.get("sharpe"), 3), "sub": "Excess-return Sharpe"},
        {"label": "Max drawdown", "value": _fmt_pct(m.get("max_drawdown"), signed=False), "sub": "Peak-to-trough"},
        {"label": "Alpha (annualized)", "value": _fmt_pct(m.get("alpha")),
         "sub": f"p-value: {_fmt_num(m.get('alpha_pvalue'), 4)}"},
        {"label": "Beta", "value": _fmt_num(m.get("beta"), 3), "sub": "vs equal-weight benchmark"},
    ]
    _tiles(fig, 0.45, y2, 7.6, tiles2, h=0.80)
    y = y2 + 0.80 + 0.16

    # Cumulative performance chart
    y = _section(fig, 0.45, y, 7.6, "Cumulative Performance vs Benchmark")
    ax = _chart_ax(fig, 0.62, y, 7.30, 3.32)
    if len(dp):
        x = pd.to_datetime(dp["Date"])
        ax.plot(x, dp["Portfolio_Value"], color=BLUE, lw=1.8, label="Portfolio")
        ax.plot(x, dp["Benchmark_Value"], color=ORANGE, lw=1.4, ls="--", label="Equal-weight 7-class benchmark")
        ax.axhline(m.get("initial_cash", config.INITIAL_CASH), color="#888888", lw=0.8, ls=":")
        ax.set_ylabel("Portfolio value ($)", fontsize=7.8)
        ax.yaxis.set_major_formatter(matplotlib.ticker.FuncFormatter(lambda v, _: f"${v:,.0f}"))
        span_years = max(1.0, (x.max() - x.min()).days / 365.25)
        interval = max(1, int(round(span_years / 6.0))) if span_years > 1.5 else 1
        ax.xaxis.set_major_locator(mdates.YearLocator(interval))
        ax.xaxis.set_major_formatter(mdates.DateFormatter("%Y"))
        if span_years <= 2.5:
            ax.xaxis.set_major_locator(mdates.MonthLocator(interval=max(3, int(span_years * 6))))
            ax.xaxis.set_major_formatter(mdates.DateFormatter("%b %Y"))
            plt.setp(ax.get_xticklabels(), rotation=25, ha="right")
        ax.legend(frameon=False, fontsize=7.2, loc="upper left", ncol=2)
        # end value annotation
        ax.annotate(f"${dp['Portfolio_Value'].iloc[-1]:,.0f}", xy=(x.iloc[-1], dp["Portfolio_Value"].iloc[-1]),
                    xytext=(6, 0), textcoords="offset points", va="center", fontsize=6.8, color=BLUE)
        ax.annotate(f"${dp['Benchmark_Value'].iloc[-1]:,.0f}", xy=(x.iloc[-1], dp["Benchmark_Value"].iloc[-1]),
                    xytext=(6, 0), textcoords="offset points", va="center", fontsize=6.8, color=ORANGE)
    _text(fig, 0.62, y + 3.88, "Cumulative value of the account versus the equal-weight 7-asset-class benchmark. "
          "Benchmark starts at the initial account value.", size=6.3, color="#666666")


def _page_statistics(fig, ctx):
    acc, m, bm, dp = ctx["acc"], ctx["m"], ctx["bm"], ctx["dp"]
    y = 1.18
    y = _section(fig, 0.45, y, 7.6, "Performance & Risk Statistics")
    def pct_or(v, signed=True):
        return _fmt_pct(v, signed=signed)
    def diff(a, b):
        return _fmt_pct((a or 0) - (b or 0))
    rows = [
        ["Total return", pct_or(m.get("total_return")), pct_or(bm.get("total_return")),
         diff(m.get("total_return"), bm.get("total_return"))],
        ["Annualized return", pct_or(m.get("annualized_return")), pct_or(bm.get("annualized_return")),
         diff(m.get("annualized_return"), bm.get("annualized_return"))],
        ["Annualized volatility", pct_or(m.get("annualized_vol"), False), pct_or(bm.get("annualized_vol"), False),
         diff(m.get("annualized_vol"), bm.get("annualized_vol"))],
        ["Sharpe ratio", _fmt_num(m.get("sharpe")), _fmt_num(bm.get("sharpe")),
         f"{(m.get('sharpe') or 0) - (bm.get('sharpe') or 0):+,.3f}"],
        ["Max drawdown", pct_or(m.get("max_drawdown"), False), pct_or(bm.get("max_drawdown"), False),
         diff(m.get("max_drawdown"), bm.get("max_drawdown"))],
        ["Excess return (vs benchmark)", pct_or(m.get("excess_return")), "—", "—"],
        ["Alpha (annualized)", pct_or(m.get("alpha")), "—", "—"],
        ["Beta", _fmt_num(m.get("beta")), "—", "—"],
        ["Alpha p-value", _fmt_num(m.get("alpha_pvalue"), 4), "—", "—"],
        ["Tracking error", pct_or(m.get("tracking_error"), False), "—", "—"],
        ["Information ratio", _fmt_num(m.get("information_ratio")), "—", "—"],
        ["Closed-trade win rate / trades", f"{pct_or(m.get('win_rate'), False)} / {int(m.get('n_trades') or 0)}", "—", "—"],
        ["Trading-log quality", f"{float(m.get('trading_log_quality') or 0):.2f} / 1.00", "—", "—"],
        ["Total financing costs", _fmt_money(m.get("total_financing_cost")), "—", "—"],
    ]
    y = _table(fig, 0.45, y, 7.6, rows,
               col_labels=["Metric", "Portfolio", "Benchmark", "Difference"],
               col_widths=[0.36, 0.21, 0.21, 0.22], row_h=0.225, fontsize=7.5,
               aligns=["left", "right", "right", "right"], color_fn=_signed_color)
    y += 0.20
    y = _section(fig, 0.45, y, 7.6, "Calendar-Year Returns")
    cal_rows = _yearly_table(dp, float(m.get("initial_cash") or config.INITIAL_CASH))
    y = _table(fig, 0.45, y, 7.6, cal_rows, col_labels=["Year", "Portfolio", "Benchmark", "Difference"],
               col_widths=[0.16, 0.28, 0.28, 0.28], row_h=0.225, fontsize=7.5,
               aligns=["left", "right", "right", "right"], color_fn=_signed_color)
    y += 0.18
    y = _section(fig, 0.45, y, 7.6, "Drawdown Profile")
    chart_h = max(1.9, min(3.0, 10.35 - y))
    ax = _chart_ax(fig, 0.62, y, 7.30, chart_h)
    if len(dp):
        x = pd.to_datetime(dp["Date"])
        dd_p = _drawdown_series(dp["Portfolio_Value"].values)
        dd_b = _drawdown_series(dp["Benchmark_Value"].values)
        ax.fill_between(x, dd_p, 0, color=BLUE, alpha=0.28, lw=0)
        ax.plot(x, dd_p, color=BLUE, lw=1.1, label="Portfolio drawdown")
        ax.plot(x, dd_b, color=ORANGE, lw=1.0, ls="--", label="Benchmark drawdown")
        ax.set_ylabel("Drawdown (%)", fontsize=7.8)
        ax.yaxis.set_major_formatter(matplotlib.ticker.FuncFormatter(lambda v, _: f"{v:.0f}%"))
        span_years = max(1.0, (x.max() - x.min()).days / 365.25)
        if span_years <= 2.5:
            ax.xaxis.set_major_locator(mdates.MonthLocator(interval=max(3, int(span_years * 6))))
            ax.xaxis.set_major_formatter(mdates.DateFormatter("%b %Y"))
            plt.setp(ax.get_xticklabels(), rotation=25, ha="right")
        else:
            ax.xaxis.set_major_locator(mdates.YearLocator(max(1, int(round(span_years / 6.0)))))
            ax.xaxis.set_major_formatter(mdates.DateFormatter("%Y"))
        ax.legend(frameon=False, fontsize=7.0, loc="lower left", ncol=2)
        ax.text(0.985, 0.05, f"Max DD: {float(np.min(dd_p)):.1f}%", transform=ax.transAxes,
                ha="right", va="bottom", fontsize=6.8, color="#444444")


def _page_allocation(fig, ctx):
    acc, aw, dp, totals, att = ctx["acc"], ctx["aw"], ctx["dp"], ctx["totals"], ctx["att"]
    y = 1.18
    y = _section(fig, 0.45, y, 7.6, "Portfolio Allocation — Average Weighting")
    palette = [NAVY, BLUE, "#8faadc", ORANGE, "#c55a11", "#70ad47", "#a5a5a5", "#7030a0", "#bf9000"]
    ax_pie = fig.add_axes([_fx(0.62), _fy(y + 2.78), _fx(3.20), 2.70 / PAGE_H], zorder=2)
    if len(aw):
        shares = aw["Share"].astype(float).values
        labels = aw["Asset_Class"].astype(str).values
        colors = [palette[i % len(palette)] for i in range(len(labels))]
        wedges, texts, autotexts = ax_pie.pie(
            shares, labels=None, autopct=lambda p: f"{p:.1f}%" if p >= 4 else "",
            colors=colors, startangle=90, pctdistance=0.80,
            wedgeprops=dict(width=0.42, edgecolor="white", linewidth=1.2),
            textprops=dict(fontsize=6.8, color="#222222"))
        ax_pie.text(0, 0, "Average\nweights", ha="center", va="center", fontsize=7.0, color=NAVY, weight="bold")
        ax_pie.axis("equal")
        legend_labels = [f"{c} — avg {w*100:.1f}%" for c, w in zip(labels, aw["Average_Weight"].values)]
        fig.legend(wedges, legend_labels, loc="upper left", bbox_to_anchor=(_fx(0.55), _fy(y + 2.92)),
                   fontsize=5.9, frameon=False, ncol=2, columnspacing=1.2, handlelength=1.2)
        if bool(aw["Has_Short"].any()):
            _text(fig, 0.60, y + 3.16, "Short positions exist; pie shows average gross exposure shares.",
                  size=6.0, color="#666666")
    else:
        _text(fig, 0.60, y + 0.8, "No asset-class history.", size=8, color="#666666")

    # right table: average + latest weights/value
    dac = ctx["frames"].get("Daily_Asset_Class", pd.DataFrame())
    latest = pd.DataFrame()
    if len(dac):
        last_d = dac["Date"].max()
        latest = dac[dac["Date"] == last_d][["Asset_Class", "Weight", "Net_Value"]].copy()
    trows = []
    avg_map = {str(r["Asset_Class"]): r for _, r in aw.iterrows()} if len(aw) else {}
    lat_map = {str(r["Asset_Class"]): r for _, r in latest.iterrows()} if len(latest) else {}
    order = ["US Equity", "International Equity", "Fixed Income", "Commodities", "Gold",
             "Real Estate", "Cash / T-bill"]
    classes = [c for c in order if c in avg_map or c in lat_map] + \
              [c for c in set(list(avg_map) + list(lat_map)) if c not in order]
    for c in classes:
        avg_r = avg_map.get(c)
        lat_r = lat_map.get(c)
        aw_v = float(avg_r["Average_Weight"]) if avg_r is not None else 0.0
        lw_v = float(lat_r["Weight"]) if lat_r is not None and pd.notna(lat_r["Weight"]) else 0.0
        lv_v = float(lat_r["Net_Value"]) if lat_r is not None and pd.notna(lat_r["Net_Value"]) else 0.0
        trows.append([c, f"{aw_v*100:.1f}%", f"{lw_v*100:.1f}%", _fmt_money(lv_v)])
    _table(fig, 4.15, y + 0.02, 3.9, trows,
           col_labels=["Asset class", "Avg weight", "End weight", "End value"],
           col_widths=[0.34, 0.20, 0.20, 0.26], row_h=0.255, fontsize=7.3,
           aligns=["left", "right", "right", "right"])
    y = y + 3.40

    y = _section(fig, 0.45, y, 7.6, "Performance Attribution vs Benchmark (Brinson)")
    tile_list = [
        {"label": "Allocation effect", "value": _fmt_pct(totals.get("allocation")),
         "color": GREEN if (totals.get("allocation") or 0) >= 0 else RED},
        {"label": "Selection effect", "value": _fmt_pct(totals.get("selection")),
         "color": GREEN if (totals.get("selection") or 0) >= 0 else RED},
        {"label": "Interaction effect", "value": _fmt_pct(totals.get("interaction")),
         "color": GREEN if (totals.get("interaction") or 0) >= 0 else RED},
        {"label": "Total attribution", "value": _fmt_pct(totals.get("total")),
         "color": GREEN if (totals.get("total") or 0) >= 0 else RED},
    ]
    _tiles(fig, 0.45, y, 7.6, tile_list, h=0.78)
    y += 0.92
    bc = totals.get("by_class") or {}
    b_rows = []
    order_all = list(config.BENCHMARK_CLASSES) + sorted(set(bc) - set(config.BENCHMARK_CLASSES))
    for cls in order_all:
        if cls not in bc:
            continue
        v = bc[cls]
        tot = v["allocation"] + v["selection"] + v["interaction"]
        b_rows.append([cls, _fmt_pct(v["allocation"]), _fmt_pct(v["selection"]),
                       _fmt_pct(v["interaction"]), _fmt_pct(tot)])
    y_table_end = _table(fig, 0.45, y, 4.20, b_rows,
                         col_labels=["Asset class", "Allocation", "Selection", "Interaction", "Total"],
                         col_widths=[0.26, 0.19, 0.18, 0.19, 0.18], row_h=0.222, fontsize=6.9,
                         aligns=["left", "right", "right", "right", "right"], color_fn=_signed_color)
    # by-class total bar chart
    ax_bar = _chart_ax(fig, 5.45, y + 0.02, 2.55, max(1.7, min(2.7, 10.25 - y)))
    if bc:
        labels = [c for c in order_all if c in bc]
        alloc = [bc[c]["allocation"] * 100 for c in labels]
        sel = [bc[c]["selection"] * 100 for c in labels]
        inter = [bc[c]["interaction"] * 100 for c in labels]
        yy = np.arange(len(labels))
        ax_bar.barh(yy, alloc, color=BLUE, label="Allocation")
        ax_bar.barh(yy, sel, left=alloc, color=ORANGE, label="Selection")
        ax_bar.barh(yy, inter, left=np.array(alloc) + np.array(sel), color="#a5a5a5", label="Interaction")
        ax_bar.set_yticks(yy)
        ax_bar.set_yticklabels(labels, fontsize=5.8)
        ax_bar.invert_yaxis()
        ax_bar.axvline(0, color="#333333", lw=0.7)
        ax_bar.set_xlabel("Cumulative attribution (%)", fontsize=7.0)
        ax_bar.legend(frameon=False, fontsize=5.6, loc="lower right")
    _text(fig, 0.45, max(y_table_end + 0.12, y + 3.26),
          "Net weights (long − short); Cash/T-bill is treated as a separate asset class. "
          "Allocation = (w_p − w_b)(r_b − r_B); Selection = w_b(r_p − r_b); Interaction = (w_p − w_b)(r_p − r_b).",
          size=6.0, color="#666666")


def _page_monthly_performance(fig, ctx, part=0, chunk=None):
    y = 1.18
    title = "MONTHLY PERFORMANCE DETAIL" if part == 0 else "MONTHLY PERFORMANCE DETAIL (CONTINUED)"
    y = _section(fig, 0.45, y, 7.6, title)
    if part == 0:
        _text(fig, 0.45, y, "Test student account — reporting is presented at monthly frequency. "
              "Monthly returns compare month-end portfolio value with prior month-end value.",
              size=6.6, color="#555555")
        y += 0.26
    rows = []
    for _, r in chunk.iterrows():
        rows.append([
            r["Month"], _fmt_money(r["End Value"]), _fmt_money(r["Monthly P&L"], signed=True),
            _fmt_pct(r["Monthly Return"]), _fmt_pct(r["Cumulative Return"]),
            _fmt_pct(r["Benchmark Return"]), _fmt_pct(r["Active Return"]),
        ])
    _table(fig, 0.45, y, 7.6, rows,
           col_labels=["Month", "End value", "Monthly P&L", "Monthly return",
                       "Cumulative return", "Benchmark return", "Active return"],
           col_widths=[0.12, 0.15, 0.14, 0.14, 0.15, 0.15, 0.15],
           row_h=0.212, fontsize=7.1, aligns=["left", "right", "right", "right", "right", "right", "right"],
           color_fn=_signed_color)


def _page_daily_overview(fig, ctx):
    dp = ctx["dp"]
    y = 1.18
    y = _section(fig, 0.45, y, 7.6, "Daily Gain / Loss")
    ax = _chart_ax(fig, 0.62, y, 7.30, 2.60)
    if len(dp):
        x = pd.to_datetime(dp["Date"])
        vals = dp["Equity_Daily_PnL"].astype(float).values
        colors = [GREEN if v >= 0 else RED for v in vals]
        ax.bar(x, vals, color=colors, width=0.8, linewidth=0)
        ax.axhline(0, color="#333333", lw=0.7)
        ax.set_ylabel("Daily P&L ($)", fontsize=7.6)
        ax.yaxis.set_major_formatter(matplotlib.ticker.FuncFormatter(lambda v, _: f"${v:,.0f}"))
        span_years = max(1.0, (x.max() - x.min()).days / 365.25)
        if span_years <= 2.5:
            ax.xaxis.set_major_locator(mdates.MonthLocator(interval=3))
            ax.xaxis.set_major_formatter(mdates.DateFormatter("%b %Y"))
            plt.setp(ax.get_xticklabels(), rotation=25, ha="right")
        else:
            ax.xaxis.set_major_locator(mdates.YearLocator(max(1, int(round(span_years / 6.0)))))
            ax.xaxis.set_major_formatter(mdates.DateFormatter("%Y"))
    y = y + 2.60 + 0.46
    y = _section(fig, 0.45, y, 7.6, "Monthly Return Summary")
    mdf = ctx["monthly"]
    rows = []
    for _, r in mdf.iterrows():
        rows.append([
            r["Month"], _fmt_money(r["End Value"]), _fmt_money(r["Monthly P&L"], signed=True),
            _fmt_pct(r["Monthly Return"]), _fmt_pct(r["Cumulative Return"]),
            _fmt_pct(r["Benchmark Return"]), _fmt_pct(r["Active Return"]),
        ])
    avail_rows = int((10.30 - y) / 0.20) - 1
    rows_show = rows[:max(1, avail_rows)]
    _table(fig, 0.45, y, 7.6, rows_show,
           col_labels=["Month", "End value", "Monthly P&L", "Monthly return",
                       "Cumulative return", "Benchmark return", "Active return"],
           col_widths=[0.12, 0.15, 0.14, 0.14, 0.15, 0.15, 0.15],
           row_h=0.20, fontsize=6.9, aligns=["left", "right", "right", "right", "right", "right", "right"],
           color_fn=_signed_color)


def _page_daily_detail(fig, ctx, part=0, chunk=None):
    y = 1.18
    title = "DAILY PERFORMANCE DETAIL" if part == 0 else "DAILY PERFORMANCE DETAIL (CONTINUED)"
    y = _section(fig, 0.45, y, 7.6, title)
    if part == 0:
        _text(fig, 0.45, y, "Formal student account — every trading day's value, return and gain/loss. Benchmark return is "
              "cumulative; active return is daily portfolio return minus daily benchmark return.",
              size=6.1, color="#555555")
        y += 0.25
    rows = []
    for _, r in chunk.iterrows():
        rows.append([
            str(r["Date"]), _fmt_money(r["Portfolio_Value"]), _fmt_money(r["Equity_Daily_PnL"], signed=True),
            _fmt_pct(r["Daily_Portfolio_Return"]), _fmt_pct(r["Cumulative_Portfolio_Return"]),
            _fmt_pct(r["Benchmark_Cumulative_Return"]), _fmt_pct(r["Active_Return"]),
        ])
    _table(fig, 0.45, y, 7.6, rows,
           col_labels=["Date", "Portfolio value", "Daily P&L", "Daily return",
                       "Cum. return", "Bench. cum. return", "Active (daily)"],
           col_widths=[0.125, 0.145, 0.14, 0.125, 0.14, 0.17, 0.155],
           row_h=0.208, fontsize=7.0, head_fontsize=6.8,
           aligns=["left", "right", "right", "right", "right", "right", "right"],
           color_fn=_signed_color)


def _page_trades(fig, ctx, part=0, chunk=None, total_pages_section=1):
    y = 1.18
    title = "TRADING ACTIVITY & TRADING LOGS" if part == 0 else "TRADING ACTIVITY & TRADING LOGS (CONTINUED)"
    y = _section(fig, 0.45, y, 7.6, title)
    trades = ctx["trades"]
    if part == 0:
        if not trades:
            _text(fig, 0.45, y + 0.15, "No trades were executed during the reporting period.",
                  size=8.5, color="#555555", style="italic")
            _text(fig, 0.45, y + 0.45, "Opening trades show Unrealized P&L on remaining FIFO lots; closing trades show "
                  "FIFO Realized P&L; partially closed trades show both.", size=6.6, color="#666666")
            return y
        _text(fig, 0.45, y, "Per-trade realized (FIFO) and unrealized P&L. Opening trades show unrealized P&L on "
              "remaining lots; closing trades show realized P&L.", size=6.6, color="#555555")
        y += 0.25
    rows = []
    for r in chunk or []:
        rows.append([
            str(r["Date"])[:10], r["Ticker"], r["Side"], f"{float(r['Quantity']):,.0f}",
            _fmt_money(r["Execution_Price"], 2), _fmt_money(r.get("Realized_PnL"), 2, signed=True),
            _fmt_money(r.get("Unrealized_PnL"), 2, signed=True),
            _fmt_money(r.get("Total_PnL"), 2, signed=True), r.get("P&L_Status", ""),
            _safe_truncate(r.get("Trading_Log", ""), 58),
        ])
    _table(fig, 0.45, y, 7.6, rows,
           col_labels=["Date", "Ticker", "Side", "Qty", "Price", "Realized", "Unrealized",
                       "Total P&L", "Status", "Trading log"],
           col_widths=[0.095, 0.06, 0.055, 0.05, 0.075, 0.11, 0.115, 0.105, 0.095, 0.24],
           row_h=0.225, fontsize=6.6, head_fontsize=6.2,
           aligns=["left", "left", "left", "right", "right", "right",
                   "right", "right", "left", "left"],
           color_fn=_signed_color)


def _page_methodology(fig, ctx):
    y = 1.20
    y = _section(fig, 0.45, y, 7.6, "Methodology & Notes")
    if not ctx.get("trades"):
        _text(fig, 0.45, y, "Trading activity: No trades were executed during the reporting period.",
              size=7.8, color="#444444", style="italic")
        y += 0.28
    blocks = [
        ("Benchmark",
         "The benchmark portfolio is an equal-weighted allocation of 1/7 to each of seven asset classes: US Equity (IVV), "
         "International Equity (IEFA), Fixed Income (AGG), Commodities (DBC), Gold (GLD), Real Estate (IYR) and Cash / T-bill. "
         "The benchmark is rebalanced daily to equal weights; the Cash component accrues the daily T-bill rate from FRED DGS3MO."),
        ("Execution and trading costs",
         "Orders execute at the latest daily closing price adjusted for half of the asset's simulated bid-ask spread plus a "
         "temporary square-root market-impact cost of min(3% × sqrt(order value / ADV), 10%). Opening and closing prices include "
         "these frictions. Each student trade requires a written trading log."),
        ("Profit and loss",
         "Realized P&L is computed on a first-in, first-out (FIFO) basis when positions are sold or covered. Unrealized P&L "
         "marks remaining open lots to the latest closing price. Opening trades report unrealized P&L on remaining lots and "
         "any realized portion once partly closed."),
        ("Financing costs",
         "Short positions accrue a stock-borrow fee of 2.0% per year on short market value. Leveraged exposure above equity "
         "accrues margin financing interest of 5.0% per year. Both are charged daily to cash and reduce portfolio value."),
        ("Performance metrics",
         "Daily returns are based on end-of-day portfolio snapshots. Annualized return = (1 + total return)^(252 / n) − 1; "
         "annualized volatility = std(daily returns) × sqrt(252). Sharpe ratio uses excess returns over the daily T-bill rate. "
         "Beta and alpha come from a CAPM-style regression of daily excess portfolio returns on daily excess benchmark returns; "
         "alpha is annualized by multiplying the daily intercept by 252. Maximum drawdown is the largest peak-to-trough decline. "
         "Brinson attribution uses net weights (long − short) with Cash/T-bill as a separate asset class."),
        ("Data and disclosures",
         "Portfolio and transaction data come from the AF5353 Simulation Trading platform. Market prices and fundamentals come from "
         "Yahoo Finance via yfinance; the risk-free rate comes from FRED (DGS3MO). Fundamentals and analyst estimates are snapshots "
         "and may be delayed or incomplete. This report is for academic and teaching use only and is not investment advice."),
    ]
    for head, body in blocks:
        _text(fig, 0.45, y, head, size=8.2, color=NAVY, weight="bold")
        y += 0.22
        _text(fig, 0.45, y, _wrap_text(body, 118), size=7.1, color="#333333")
        # estimate lines
        nlines = max(1, len(_wrap_text(body, 118).split("\n")))
        y += nlines * 0.135 + 0.16


def _wrap_text(text, width=110):
    import textwrap
    return "\n".join(textwrap.wrap(str(text), width=width))


def _page_checkpoint(fig, ctx, kind, part=0, chunk=None):
    pass


# ---------------------------------------------------------------------------
# Report assembly
# ---------------------------------------------------------------------------
def generate_report_pdf(conn, account_id):
    acc = db.get_account(conn, account_id)
    if acc is None:
        raise ValueError(f"Unknown account: {account_id}")
    m = analytics.account_metrics(conn, account_id) or {}
    all_m = analytics.all_student_metrics(conn)
    if all_m:
        m["composite_score"] = analytics.composite_score(m, all_m)
    frames = export_data.build_frames(conn, account_id)
    dp = frames.get("Daily_Portfolio", pd.DataFrame()).copy()
    if len(dp):
        dp["Date"] = dp["Date"].astype(str)
    init_cash = float(acc.get("initial_cash") or config.INITIAL_CASH)
    bm = _benchmark_metrics(conn, dp, init_cash)
    if dp.empty:
        bm = {"total_return": 0.0, "annualized_return": 0.0, "annualized_vol": 0.0,
              "sharpe": 0.0, "max_drawdown": 0.0}
    att, totals = analytics.attribution(conn, account_id)
    aw = export_data.average_class_weights(conn, account_id)
    trades = export_data.trade_pnl_details(conn, account_id)
    is_test = acc.get("role") == "test_student"
    start_date = str(dp["Date"].iloc[0]) if len(dp) else "n/a"
    end_date = str(dp["Date"].iloc[-1]) if len(dp) else "n/a"
    monthly = _monthly_table(dp, init_cash)
    costs = trading.cost_summary(conn, account_id, end_date if end_date != "n/a" else None)
    ctx = {"acc": acc, "m": m, "bm": bm, "frames": frames, "dp": dp, "att": att,
           "totals": totals, "aw": aw, "trades": trades, "is_test": is_test,
           "init_cash": init_cash, "start_date": start_date, "end_date": end_date,
           "n_days": len(dp), "monthly": monthly, "costs": costs}
    prepared = date.today().strftime("%d %B %Y")
    freq = "Monthly" if is_test else "Daily"
    subtitle = (f"{acc.get('account_id')}  |  {acc.get('display_name')}  |  Class: {acc.get('class_id') or '-'}  |  "
                f"Reporting: {freq}  |  Prepared {prepared}")
    monthly_pages = max(1, math.ceil(len(monthly) / 38.0)) if is_test else 0
    daily_pages = 0 if is_test else (1 + max(1, math.ceil(len(dp) / 40.0)))
    trade_pages = math.ceil(len(trades) / 30.0) if trades else 0
    total_pages = 3 + monthly_pages + daily_pages + trade_pages + 1

    bio = io.BytesIO()
    with PdfPages(bio, metadata={"Title": f"AF5353 Portfolio Performance Report — {account_id}",
                                 "Author": "AF5353 Simulation Trading"}) as pdf:
        page_no = 0

        def new_page(title, sub=subtitle):
            nonlocal page_no
            page_no += 1
            fig = plt.figure(figsize=(PAGE_W, PAGE_H))
            fig.patch.set_facecolor("white")
            _header(fig, title, sub, page_no, total_pages)
            _footer(fig)
            return fig

        def save_fig(fig):
            pdf.savefig(fig)
            plt.close(fig)

        # Page 1: Executive Summary
        fig = new_page("PORTFOLIO PERFORMANCE REPORT")
        _page_summary(fig, ctx)
        save_fig(fig)
        # Page 2: Statistics, calendar-year returns, drawdown
        fig = new_page("PERFORMANCE DETAILS")
        _page_statistics(fig, ctx)
        save_fig(fig)
        # Page 3: Allocation & attribution
        fig = new_page("ALLOCATION & ATTRIBUTION")
        _page_allocation(fig, ctx)
        save_fig(fig)

        if is_test:
            if len(monthly) == 0:
                fig = new_page("PERFORMANCE HISTORY — MONTHLY")
                _page_monthly_performance(fig, ctx, part=0, chunk=monthly)
                save_fig(fig)
            else:
                chunks = [monthly.iloc[i:i + 38] for i in range(0, len(monthly), 38)]
                for i, ch in enumerate(chunks):
                    fig = new_page("PERFORMANCE HISTORY — MONTHLY" + (" (CONTINUED)" if i else ""))
                    _page_monthly_performance(fig, ctx, part=i, chunk=ch)
                    save_fig(fig)
        else:
            fig = new_page("DAILY RETURNS & GAIN / LOSS")
            _page_daily_overview(fig, ctx)
            save_fig(fig)
            if len(dp) == 0:
                fig = new_page("PERFORMANCE HISTORY — DAILY DETAIL")
                _page_daily_detail(fig, ctx, part=0, chunk=dp)
                save_fig(fig)
            else:
                chunks = [dp.iloc[i:i + 40] for i in range(0, len(dp), 40)]
                for i, ch in enumerate(chunks):
                    fig = new_page("PERFORMANCE HISTORY — DAILY DETAIL" + (" (CONTINUED)" if i else ""))
                    _page_daily_detail(fig, ctx, part=i, chunk=ch)
                    save_fig(fig)

        if trades:
            chunks = [trades[i:i + 30] for i in range(0, len(trades), 30)]
            for i, ch in enumerate(chunks):
                fig = new_page("TRADING ACTIVITY & LOGS" + (" (CONTINUED)" if i else ""))
                _page_trades(fig, ctx, part=i, chunk=ch)
                save_fig(fig)

        fig = new_page("METHODOLOGY & DISCLOSURES")
        _page_methodology(fig, ctx)
        save_fig(fig)
    return bio.getvalue()


def save_report(conn, account_id, path):
    data = generate_report_pdf(conn, account_id)
    with open(path, "wb") as f:
        f.write(data)
    return path


# ---------------------------------------------------------------------------
# Teacher report: all students & groups
# ---------------------------------------------------------------------------
def generate_class_group_report_pdf(conn, include_test=False):
    """Combined teacher PDF report covering all students, classes and groups."""
    summary = analytics.class_group_summary(conn, include_test=include_test)
    metrics = summary.get("metrics") or []
    classes = summary.get("classes") or []
    groups = summary.get("groups") or []
    p2 = summary.get("phase2", False)
    metrics_sorted = sorted(metrics, key=lambda x: (-float(x.get("composite_score") or 0),
                                                    -float(x.get("total_return") or 0)))
    prepared = date.today().strftime("%d %B %Y")
    subtitle = (f"AF5353 Simulation Trading  |  {len(metrics)} students  |  {len(classes)} classes  |  "
                f"{len(groups)} groups  |  Group phase: {'started' if p2 else 'not started'}  |  Prepared {prepared}")

    def avg(key):
        if not metrics:
            return 0.0
        return float(np.mean([float(m.get(key) or 0.0) for m in metrics]))

    class_rows = []
    for c in classes:
        class_rows.append([
            str(c.get("name")), str(c.get("students", 0)), f"{float(c.get('avg_composite') or 0):.2f}",
            _fmt_pct(c.get("avg_return")), f"{float(c.get('avg_sharpe') or 0):.3f}",
            _fmt_pct(c.get("avg_max_drawdown"), signed=False), str(c.get("best_student_id") or "-"),
        ])
    group_rows = []
    for g in groups:
        group_rows.append([
            str(g.get("name")), str(g.get("students", 0)), f"{float(g.get('avg_composite') or 0):.2f}",
            _fmt_pct(g.get("avg_return")), f"{float(g.get('avg_sharpe') or 0):.3f}",
            _fmt_pct(g.get("avg_max_drawdown"), signed=False), str(g.get("best_student_id") or "-"),
        ])
    student_rows = []
    for m in metrics_sorted:
        student_rows.append([
            str(m.get("account_id")), _safe_truncate(m.get("display_name") or "", 20),
            str(m.get("class_id") or "-"), str(m.get("group_id") or "-"),
            _fmt_pct(m.get("total_return")), _fmt_pct(m.get("benchmark_return")),
            _fmt_pct(m.get("excess_return")), f"{float(m.get('sharpe') or 0):.3f}",
            _fmt_pct(m.get("max_drawdown"), signed=False), _fmt_pct(m.get("alpha")),
            f"{float(m.get('trading_log_quality') or 0):.2f}",
            f"{float(m.get('composite_score') or 0):.1f}",
        ])

    g_per_page, s_per_page = 28, 32
    group_pages = max(1, math.ceil(len(group_rows) / g_per_page)) if groups else 1
    student_pages = max(1, math.ceil(len(student_rows) / s_per_page)) if metrics else 1
    total_pages = 1 + group_pages + student_pages + 1
    bio = io.BytesIO()
    with PdfPages(bio, metadata={"Title": "AF5353 Simulation Trading — Class & Group Performance Report",
                                 "Author": "AF5353 Simulation Trading"}) as pdf:
        page_no = 0

        def new_page(title, sub=subtitle):
            nonlocal page_no
            page_no += 1
            fig = plt.figure(figsize=(PAGE_W, PAGE_H))
            fig.patch.set_facecolor("white")
            _header(fig, title, sub, page_no, total_pages)
            _footer(fig)
            return fig

        def save_fig(fig):
            pdf.savefig(fig)
            plt.close(fig)

        # ---------------- Page 1: Executive summary + class summary ----------------
        fig = new_page("CLASS & GROUP PERFORMANCE REPORT")
        y = 1.18
        y = _section(fig, 0.45, y, 7.6, "Executive Summary")
        tiles1 = [
            {"label": "Students", "value": f"{len(metrics)}", "sub": f"{len(classes)} classes / {len(groups)} groups"},
            {"label": "Avg total return", "value": _fmt_pct(avg("total_return")),
             "sub": f"Benchmark avg: {_fmt_pct(avg('benchmark_return'))}"},
            {"label": "Avg excess return", "value": _fmt_pct(avg("excess_return")),
             "sub": "Portfolio minus benchmark", "color": GREEN if avg("excess_return") >= 0 else RED},
            {"label": "Avg composite score", "value": f"{avg('composite_score'):.1f}",
             "sub": "Min-max normalised across students"},
        ]
        _tiles(fig, 0.45, y, 7.6, tiles1, h=0.82)
        y += 0.94
        tiles2 = [
            {"label": "Avg Sharpe", "value": f"{avg('sharpe'):.3f}", "sub": "Excess-return Sharpe"},
            {"label": "Avg max drawdown", "value": _fmt_pct(avg("max_drawdown"), signed=False), "sub": "Peak-to-trough"},
            {"label": "Avg alpha (annualized)", "value": _fmt_pct(avg("alpha")), "sub": "CAPM vs benchmark alpha"},
            {"label": "Avg trading-log quality", "value": f"{avg('trading_log_quality'):.2f}",
             "sub": "0 = empty / 1 = complete"},
        ]
        _tiles(fig, 0.45, y, 7.6, tiles2, h=0.82)
        y += 0.98
        y = _section(fig, 0.45, y, 7.6, "Class Performance Summary")
        if class_rows:
            _table(fig, 0.45, y, 7.6, class_rows,
                   col_labels=["Class", "Students", "Avg Composite", "Avg Return", "Avg Sharpe",
                               "Avg Max DD", "Best Student ID"],
                   col_widths=[0.14, 0.09, 0.14, 0.13, 0.12, 0.14, 0.24],
                   row_h=0.235, fontsize=8.0, head_fontsize=7.6,
                   aligns=["left", "right", "right", "right", "right", "right", "left"],
                   color_fn=_signed_color)
        else:
            _text(fig, 0.45, y, "No student performance records yet.", size=9, color="#555555")
        y += 0.30 + max(1, len(class_rows)) * 0.235
        if not p2:
            _text(fig, 0.45, min(10.1, y + 0.05),
                  "Note: Group phase is not active yet — groups currently equal each student's class. "
                  "The teacher can start Group Trading / group phase in Admin.", size=6.6, color="#666666")
        save_fig(fig)

        # ---------------- Group summary pages ----------------
        for pi in range(group_pages):
            chunk = group_rows[pi * g_per_page:(pi + 1) * g_per_page]
            title = "GROUP PERFORMANCE SUMMARY" + (" (CONTINUED)" if pi else "")
            fig = new_page(title)
            y = 1.18
            y = _section(fig, 0.45, y, 7.6, title)
            if pi == 0:
                note_txt = _wrap_text(
                    "One row per group; averages are simple means of member metrics. Composite score is "
                    "min-max normalised across all students and weighted: total return 40%, Sharpe 25%, "
                    "max drawdown 15%, alpha 10%, trading-log quality 10%.", 138)
                _text(fig, 0.45, y, note_txt, size=6.4, color="#555555")
                y += max(1, len(note_txt.split("\n"))) * 0.13 + 0.12
            if chunk:
                _table(fig, 0.45, y, 7.6, chunk,
                       col_labels=["Group", "Students", "Avg Composite", "Avg Return", "Avg Sharpe",
                                   "Avg Max DD", "Best Student ID"],
                       col_widths=[0.17, 0.09, 0.14, 0.13, 0.12, 0.13, 0.22],
                       row_h=0.235, fontsize=8.0, head_fontsize=7.6,
                       aligns=["left", "right", "right", "right", "right", "right", "left"],
                       color_fn=_signed_color)
            else:
                _text(fig, 0.45, y, "No group performance records yet.", size=9, color="#555555")
            save_fig(fig)

        # ---------------- Student ranking pages ----------------
        for pi in range(student_pages):
            chunk = student_rows[pi * s_per_page:(pi + 1) * s_per_page]
            title = "ALL STUDENTS — PERFORMANCE RANKING" + (" (CONTINUED)" if pi else "")
            fig = new_page(title)
            y = 1.18
            y = _section(fig, 0.45, y, 7.6, title)
            if pi == 0:
                _text(fig, 0.45, y, "Sorted by Composite Score (descending). Returns, benchmark, excess, Sharpe, "
                      "max drawdown and alpha are computed over each student's full available history.",
                      size=6.6, color="#555555")
                y += 0.30
            if chunk:
                _table(fig, 0.45, y, 7.6, chunk,
                       col_labels=["Student ID", "Name", "Class", "Group", "Return", "Benchmark", "Excess",
                                   "Sharpe", "Max DD", "Alpha", "Log", "Composite"],
                       col_widths=[0.085, 0.165, 0.075, 0.085, 0.075, 0.08, 0.075, 0.06, 0.07, 0.07, 0.055, 0.075],
                       row_h=0.218, fontsize=6.5, head_fontsize=6.1,
                       aligns=["left", "left", "left", "left", "right", "right", "right",
                               "right", "right", "right", "right", "right"],
                       color_fn=_signed_color)
            else:
                _text(fig, 0.45, y, "No student performance records yet.", size=9, color="#555555")
            save_fig(fig)

        # ---------------- Methodology ----------------
        fig = new_page("METHODOLOGY & DISCLOSURES")
        y = 1.20
        y = _section(fig, 0.45, y, 7.6, "Report Notes & Definitions")
        blocks = [
            ("Reporting population",
             "Includes all active student accounts (testing accounts excluded). Each student's metrics use their "
             "full daily snapshot history from the simulation platform."),
            ("Benchmark",
             "Equal-weight 7 asset classes (US Equity, International Equity, Fixed Income, Commodities, Gold, "
             "Real Estate and Cash/T-bill), 1/7 each, rebalanced daily; Cash accrues the daily FRED DGS3MO T-bill rate."),
            ("Performance metrics",
             "Returns and volatility are based on end-of-day portfolio snapshots. Sharpe uses excess returns over "
             "daily T-bill rates; alpha and beta come from a CAPM-style regression on daily excess returns; "
             "max drawdown is the largest peak-to-trough decline."),
            ("Composite score",
             "Min-max normalised across all students and weighted: total return 40%, Sharpe 25%, max drawdown 15% "
             "(lower drawdown is better), alpha 10%, trading-log quality 10%."),
            ("Groups & classes",
             "Before the group phase, each student's group equals their class. When the teacher starts group "
             "trading (phase start date = date the button is pressed), each student uses their assigned Group ID."),
            ("Data sources & disclaimer",
             "Portfolio/trade data: AF5353 Simulation Trading platform; market prices: Yahoo Finance via yfinance; "
             "risk-free rate: FRED. For academic and teaching use only; past performance is not indicative of future results."),
        ]
        for head, body in blocks:
            _text(fig, 0.45, y, head, size=8.0, color=NAVY, weight="bold")
            y += 0.21
            wrapped = _wrap_text(body, 118)
            _text(fig, 0.45, y, wrapped, size=6.9, color="#333333")
            y += max(1, len(wrapped.split("\n"))) * 0.132 + 0.14
        save_fig(fig)
    return bio.getvalue()
