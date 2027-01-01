"""Performance analytics for AF5353 Simulation Trading.

Covers:
  - equal-weight 7 asset-class benchmark (6 risk classes + Cash/T-bill, daily rebalanced)
  - performance metrics vs benchmark (return, vol, Sharpe, drawdown, alpha/beta, p-value)
  - Brinson attribution (asset allocation / selection / interaction) with net weights
  - daily class weights, daily gain/loss, per-trade P&L, trading-log quality
  - composite performance scores and class/group leaderboards
"""

from __future__ import annotations

import bisect
import math
from datetime import date as _date

import numpy as np
import pandas as pd

import config
import db
import trading

CASH_CLASS = "Cash"


def _d(row):
    return db._rowdict(row) if not isinstance(row, dict) else row


def _class_norm(name):
    s = str(name or "").strip()
    if s.lower().startswith("cash"):
        return "Cash"
    return s


# ---------------------------------------------------------------------------
# Benchmark
# ---------------------------------------------------------------------------
def benchmark_class_returns(conn, start=None, end=None):
    """Return DataFrame indexed by date with columns: each benchmark class + 'bench_ret', 'bench_equity'."""
    rep_tickers = sorted({t for ts in config.BENCHMARK_REPRESENTATIVES.values() for t in ts})
    if not rep_tickers:
        return pd.DataFrame()
    ph = ",".join(["?"] * len(rep_tickers))
    sql = f"SELECT ticker, date, close, adj_close FROM prices WHERE ticker IN ({ph})"
    params = list(rep_tickers)
    if start:
        sql += " AND date >= ?"
        params.append(str(start))
    if end:
        sql += " AND date <= ?"
        params.append(str(end))
    sql += " ORDER BY date"
    rows = conn.execute(sql, params).fetchall()
    if not rows:
        return pd.DataFrame()
    recs = [_d(r) for r in rows]
    df = pd.DataFrame(recs)
    df["price"] = df.apply(lambda r: r["adj_close"] if pd.notna(r["adj_close"]) and r["adj_close"] else r["close"], axis=1)
    piv = df.pivot_table(index="date", columns="ticker", values="price", aggfunc="last").sort_index()
    rets = piv.pct_change(fill_method=None)
    out = pd.DataFrame(index=rets.index)
    for cls in config.BENCHMARK_CLASSES:
        if cls == "Cash":
            # T-bill daily return
            tr = conn.execute("SELECT date, daily_rf FROM tbill_rates ORDER BY date").fetchall()
            rf_map = {r["date"]: float(r["daily_rf"] or 0.0) for r in tr}
            out[cls] = [rf_map.get(d, 0.0) for d in out.index]
            continue
        reps = [t for t in config.BENCHMARK_REPRESENTATIVES.get(cls, []) if t in rets.columns]
        if reps:
            out[cls] = rets[reps].mean(axis=1).fillna(0.0)
        else:
            out[cls] = 0.0
    out = out.fillna(0.0)
    n = len(config.BENCHMARK_CLASSES)
    out["bench_ret"] = sum(out[c] for c in config.BENCHMARK_CLASSES) / n
    out["bench_equity"] = config.INITIAL_CASH * (1.0 + out["bench_ret"]).cumprod()
    out.index.name = "date"
    return out.reset_index()


def benchmark_equity_for_dates(conn, dates):
    """Benchmark equity series aligned to dates, starting at INITIAL_CASH on first date."""
    dates = [str(d) for d in dates]
    if not dates:
        return pd.DataFrame(columns=["date", "bench_ret", "bench_equity"])
    bdf = benchmark_class_returns(conn, start=min(dates), end=max(dates))
    if bdf.empty:
        return pd.DataFrame({"date": dates, "bench_ret": 0.0, "bench_equity": config.INITIAL_CASH})
    m = bdf.set_index("date")
    out = []
    eq = config.INITIAL_CASH
    prev_date = None
    first = True
    for d in dates:
        if d in m.index:
            r = float(m.loc[d, "bench_ret"])
        else:
            # last available before d
            sub = m.loc[:d]
            r = float(sub.iloc[-1]["bench_ret"]) if len(sub) else 0.0
        if first:
            first = False
            out.append({"date": d, "bench_ret": r, "bench_equity": eq})
        else:
            eq = eq * (1.0 + r)
            out.append({"date": d, "bench_ret": r, "bench_equity": eq})
        prev_date = d
    return pd.DataFrame(out)


# ---------------------------------------------------------------------------
# Metrics
# ---------------------------------------------------------------------------
def trading_log_quality(conn, account_id):
    rows = conn.execute(
        "SELECT trading_log, note FROM trades WHERE account_id=? AND COALESCE(voided,0)=0",
        (account_id,)).fetchall()
    if not rows:
        return 0.0
    scores = []
    min_chars = max(1, int(getattr(config, "TRADING_LOG_MIN_CHARS", 10)))
    for r in rows:
        txt = str(r["trading_log"] or r["note"] or "").strip()
        if not txt:
            scores.append(0.0)
        else:
            scores.append(min(1.0, len(txt) / 80.0))
    return float(sum(scores) / len(scores)) if scores else 0.0


def account_metrics(conn, account_id):
    acc = db.get_account(conn, account_id)
    if acc is None:
        return None
    rows = conn.execute(
        "SELECT * FROM portfolio_daily WHERE account_id=? ORDER BY date", (account_id,)).fetchall()
    rows = [_d(r) for r in rows]
    init = float(acc.get("initial_cash") or config.INITIAL_CASH)
    m = {
        "account_id": account_id, "display_name": acc.get("display_name"),
        "role": acc.get("role"), "class_id": acc.get("class_id"),
        "group_id": acc.get("group_id"), "initial_cash": init,
        "end_equity": init, "total_return": 0.0, "annualized_return": 0.0,
        "annualized_vol": 0.0, "sharpe": 0.0, "max_drawdown": 0.0,
        "benchmark_return": 0.0, "excess_return": 0.0, "alpha": 0.0,
        "beta": 0.0, "alpha_pvalue": None, "tracking_error": 0.0,
        "information_ratio": 0.0, "n_trades": 0, "win_rate": 0.0,
        "trading_log_quality": trading_log_quality(conn, account_id),
        "n_days": len(rows), "composite_score": 0.0,
        "total_borrow_cost": 0.0, "total_margin_interest": 0.0,
        "total_financing_cost": 0.0,
    }
    if not rows:
        return m
    eq = [init] + [float(r["equity"]) for r in rows]
    dates = [str(r["date"]) for r in rows]
    port_ret = []
    prev = init
    for r in rows:
        cur = float(r["equity"])
        port_ret.append(cur / prev - 1.0 if prev else 0.0)
        prev = cur
    bdf = benchmark_equity_for_dates(conn, dates)
    bench_ret = bdf["bench_ret"].astype(float).tolist() if len(bdf) == len(rows) else [0.0] * len(rows)
    bench_eq = bdf["bench_equity"].astype(float).tolist() if len(bdf) == len(rows) else [init] * len(rows)
    end_eq = eq[-1]
    total_ret = end_eq / init - 1.0 if init else 0.0
    n = max(1, len(rows))
    ann_ret = (1.0 + total_ret) ** (config.TRADING_DAYS_PER_YEAR / n) - 1.0 if total_ret > -1 else -1.0
    arr = np.array(port_ret, dtype=float)
    barr = np.array(bench_ret, dtype=float)
    # daily risk-free rate aligned to snapshot dates (T-bill daily_rf, forward-filled)
    trows = conn.execute("SELECT date, daily_rf FROM tbill_rates ORDER BY date").fetchall()
    tb_dates = [str(r["date"]) for r in trows]
    tb_vals = [float(r["daily_rf"]) if r["daily_rf"] is not None else 0.0 for r in trows]
    rf_list = []
    for d in dates:
        idx = bisect.bisect_right(tb_dates, d) - 1
        rf_list.append(tb_vals[idx] if idx >= 0 else 0.0)
    rf_arr = np.array(rf_list, dtype=float)
    ex_p = arr - rf_arr
    ex_b = barr - rf_arr
    vol = float(np.std(arr, ddof=1) * math.sqrt(config.TRADING_DAYS_PER_YEAR)) if len(arr) > 1 else 0.0
    mean_p = float(np.mean(arr)) if len(arr) else 0.0
    mean_b = float(np.mean(barr)) if len(barr) else 0.0
    mean_ex_p = float(np.mean(ex_p)) if len(ex_p) else 0.0
    mean_ex_b = float(np.mean(ex_b)) if len(ex_b) else 0.0
    std_ex = float(np.std(ex_p, ddof=1)) if len(ex_p) > 1 else 0.0
    # Standard Sharpe ratio on excess returns over T-bill daily_rf
    sharpe = (mean_ex_p / std_ex * math.sqrt(config.TRADING_DAYS_PER_YEAR)) if len(arr) > 1 and std_ex > 1e-9 else 0.0
    # max drawdown
    peak = init
    max_dd = 0.0
    for e in eq[1:]:
        peak = max(peak, e)
        if peak > 0:
            max_dd = min(max_dd, e / peak - 1.0)
    max_dd = abs(max_dd)
    # CAPM alpha / beta regression on excess returns (r_p - rf on r_b - rf)
    beta = 0.0
    alpha = 0.0
    pval = None
    if len(arr) > 2 and np.var(ex_b, ddof=1) > 1e-12:
        beta = float(np.cov(ex_p, ex_b, ddof=1)[0, 1] / np.var(ex_b, ddof=1))
        alpha_daily = mean_ex_p - beta * mean_ex_b
        alpha = alpha_daily * config.TRADING_DAYS_PER_YEAR
        try:
            from scipy import stats
            x = ex_b; y = ex_p
            res = stats.linregress(x, y)
            alpha_daily2 = res.intercept
            se_alpha = res.stderr * math.sqrt(np.mean(x ** 2)) if res.stderr else None
            if se_alpha and se_alpha > 0:
                tstat = alpha_daily2 / se_alpha
                pval = float(2 * (1 - stats.t.cdf(abs(tstat), max(1, len(arr) - 2))))
        except Exception:
            pval = None
    diffs = arr - barr
    te = float(np.std(diffs, ddof=1) * math.sqrt(config.TRADING_DAYS_PER_YEAR)) if len(diffs) > 1 else 0.0
    ir = float(np.mean(diffs) / np.std(diffs, ddof=1) * math.sqrt(config.TRADING_DAYS_PER_YEAR)) if len(diffs) > 1 and np.std(diffs, ddof=1) > 0 else 0.0
    # trades / win rate
    trades = conn.execute(
        "SELECT realized_pnl FROM trades WHERE account_id=? AND realized_pnl IS NOT NULL AND COALESCE(voided,0)=0",
        (account_id,)).fetchall()
    n_trades = conn.execute(
        "SELECT COUNT(*) FROM trades WHERE account_id=? AND COALESCE(voided,0)=0", (account_id,)).fetchone()[0]
    closed = [float(r["realized_pnl"]) for r in trades]
    win_rate = (sum(1 for x in closed if x > 0) / len(closed)) if closed else 0.0
    bench_total = float(bench_eq[-1]) / init - 1.0 if bench_eq else 0.0
    m.update({
        "end_equity": end_eq, "total_return": total_ret,
        "annualized_return": ann_ret, "annualized_vol": vol, "sharpe": sharpe,
        "max_drawdown": max_dd, "benchmark_return": bench_total,
        "excess_return": total_ret - bench_total, "alpha": alpha, "beta": beta,
        "alpha_pvalue": pval, "tracking_error": te, "information_ratio": ir,
        "n_trades": int(n_trades), "win_rate": win_rate,
    })
    try:
        crow = conn.execute(
            "SELECT COALESCE(SUM(borrow_cost),0) b, COALESCE(SUM(margin_interest),0) mi, "
            "COALESCE(SUM(financing_cost),0) fc FROM portfolio_daily WHERE account_id=?",
            (account_id,)).fetchone()
        m["total_borrow_cost"] = float(crow["b"] or 0)
        m["total_margin_interest"] = float(crow["mi"] or 0)
        m["total_financing_cost"] = float(crow["fc"] or 0)
    except Exception:
        m["total_borrow_cost"] = 0.0
        m["total_margin_interest"] = 0.0
        m["total_financing_cost"] = 0.0
    return m


def composite_score(metrics_row, all_metrics):
    """Min-max normalize metrics across a cohort and weight them (0-100)."""
    weights = config.COMPOSITE_WEIGHTS
    if not all_metrics:
        return 0.0
    def norm(key, invert=False):
        vals = [float(r.get(key) or 0.0) for r in all_metrics]
        v = float(metrics_row.get(key) or 0.0)
        lo, hi = min(vals), max(vals)
        if hi - lo <= 1e-12:
            return 1.0
        x = (v - lo) / (hi - lo)
        return 1.0 - x if invert else x
    score = 0.0
    for k, w in weights.items():
        if k == "max_drawdown":
            score += w * norm("max_drawdown", invert=True)
        elif k == "trading_log_quality":
            score += w * norm("trading_log_quality", invert=False)
        else:
            score += w * norm(k, invert=False)
    return round(float(score * 100.0), 2)


def all_student_metrics(conn, include_test=False):
    rows = conn.execute(
        "SELECT account_id FROM accounts WHERE active=1 AND role='student' ORDER BY account_id"
    ).fetchall()
    metrics = []
    for r in rows:
        # test flag check
        acc = db.get_account(conn, r["account_id"])
        if not include_test and acc and int(acc.get("is_test", 0) or 0):
            continue
        mm = account_metrics(conn, r["account_id"])
        if mm:
            metrics.append(mm)
    for mm in metrics:
        mm["composite_score"] = composite_score(mm, metrics)
    return metrics


# ---------------------------------------------------------------------------
# Attribution
# ---------------------------------------------------------------------------
def attribution(conn, account_id):
    """Brinson attribution at asset-class level using net weights vs equal-weight benchmark."""
    rows = conn.execute(
        "SELECT * FROM portfolio_daily WHERE account_id=? ORDER BY date", (account_id,)).fetchall()
    rows = [_d(r) for r in rows]
    dates = [str(r["date"]) for r in rows]
    if not dates:
        return pd.DataFrame(), {"allocation": 0.0, "selection": 0.0, "interaction": 0.0, "total": 0.0}
    bdf = benchmark_class_returns(conn, start=min(dates), end=max(dates))
    bmap = bdf.set_index("date") if len(bdf) else pd.DataFrame()
    class_rows = conn.execute(
        "SELECT * FROM portfolio_daily_class WHERE account_id=? ORDER BY date, asset_class",
        (account_id,)).fetchall()
    class_by_date = {}
    prev_signed = {}
    for r in class_rows:
        r = _d(r)
        d = str(r["date"])
        cls = _class_norm(r["asset_class"])
        class_by_date.setdefault(d, {})[cls] = r
    results = []
    totals = {"allocation": 0.0, "selection": 0.0, "interaction": 0.0}
    by_class = {}
    _acc_row = db.get_account(conn, account_id) or {}
    _init_cash = float(_acc_row.get("initial_cash") or config.INITIAL_CASH)
    bench_w = {c: (1.0 / len(config.BENCHMARK_CLASSES) if c in config.BENCHMARK_CLASSES else 0.0)
               for c in set(config.BENCHMARK_CLASSES)}
    for idx, row in enumerate(rows):
        d = str(row["date"])
        eq = float(row.get("equity") or 0.0)
        prev_eq = float(rows[idx - 1]["equity"]) if idx > 0 else _init_cash
        port_ret = eq / prev_eq - 1.0 if prev_eq else 0.0
        if len(bmap) and d in bmap.index:
            br = float(bmap.loc[d, "bench_ret"])
            bclass = {c: float(bmap.loc[d, c]) for c in config.BENCHMARK_CLASSES}
        else:
            br = 0.0
            bclass = {c: 0.0 for c in config.BENCHMARK_CLASSES}
        cr = class_by_date.get(d, {})
        classes = set(config.BENCHMARK_CLASSES) | set(cr.keys())
        alloc = sel = inter = 0.0
        details = {}
        for cls in classes:
            wb = bench_w.get(cls, 0.0)
            wp = float(cr.get(cls, {}).get("weight") or 0.0)
            rb = bclass.get(cls, 0.0)
            # portfolio class return: use stored daily_pnl / previous signed exposure
            rp = 0.0
            if cls == "Cash":
                rp = rb
            else:
                prev_s = prev_signed.get(cls, 0.0)
                pnl = cr.get(cls, {}).get("daily_pnl")
                if prev_s and pnl is not None and abs(prev_s) > 1e-9:
                    rp = float(pnl) / abs(prev_s)
            a_i = (wp - wb) * (rb - br)
            s_i = wb * (rp - rb)
            x_i = (wp - wb) * (rp - rb)
            alloc += a_i; sel += s_i; inter += x_i
            details[cls] = {"wp": wp, "wb": wb, "rp": rp, "rb": rb,
                            "allocation": a_i, "selection": s_i, "interaction": x_i}
            bc = by_class.setdefault(cls, {"allocation": 0.0, "selection": 0.0, "interaction": 0.0})
            bc["allocation"] += a_i; bc["selection"] += s_i; bc["interaction"] += x_i
            if cls != "Cash":
                prev_signed[cls] = float(cr.get(cls, {}).get("signed_value") or 0.0)
        results.append({
            "date": d, "portfolio_return": port_ret, "benchmark_return": br,
            "active_return": port_ret - br, "allocation": alloc,
            "selection": sel, "interaction": inter,
        })
        totals["allocation"] += alloc; totals["selection"] += sel; totals["interaction"] += inter
    df = pd.DataFrame(results)
    totals["total"] = totals["allocation"] + totals["selection"] + totals["interaction"]
    totals["by_class"] = by_class
    return df, totals


def daily_class_weights(conn, account_id):
    rows = conn.execute(
        "SELECT date, asset_class, signed_value, weight, long_mv, short_mv, daily_pnl "
        "FROM portfolio_daily_class WHERE account_id=? ORDER BY date, asset_class",
        (account_id,)).fetchall()
    return pd.DataFrame([_d(r) for r in rows])


# ---------------------------------------------------------------------------
# Class / group leaderboards
# ---------------------------------------------------------------------------
def phase2_active(conn, today=None):
    today = str(today or _date.today())
    start = db.get_setting(conn, "group_phase_start_date", "")
    if not start:
        start = getattr(config, "DEFAULT_GROUP_PHASE_START_DATE", None) or ""
    return bool(start and str(start) <= today)


def class_group_summary(conn, include_test=False, today=None):
    metrics = all_student_metrics(conn, include_test=include_test)
    p2 = phase2_active(conn, today)
    for mm in metrics:
        acc = db.get_account(conn, mm["account_id"]) or {}
        cls = (acc.get("class_id") or "Unassigned").strip() or "Unassigned"
        mm["class_id"] = cls
        if p2:
            grp = (acc.get("group_id") or cls).strip() or cls
        else:
            grp = cls
        mm["group_id"] = grp
    def _agg(by):
        out = []
        for name in sorted({m[by] for m in metrics}):
            sub = [m for m in metrics if m[by] == name]
            if not sub:
                continue
            best = max(sub, key=lambda x: (x["composite_score"], x["total_return"]))
            out.append({
                "name": name, "students": len(sub),
                "avg_composite": round(float(np.mean([x["composite_score"] for x in sub])), 2),
                "avg_return": round(float(np.mean([x["total_return"] for x in sub])), 4),
                "avg_sharpe": round(float(np.mean([x["sharpe"] for x in sub])), 3),
                "avg_max_drawdown": round(float(np.mean([x["max_drawdown"] for x in sub])), 4),
                "best_student_id": best["account_id"],
            })
        return sorted(out, key=lambda x: -x["avg_composite"])
    return {"metrics": metrics, "classes": _agg("class_id"), "groups": _agg("group_id"),
            "phase2": p2}
