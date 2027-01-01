"""Virtual account strategies (Step 6).

Accounts:
  - benchmark (TA): 100% S&P 500 via benchmark_ticker (IVV) — rebalanced to fully
    invested daily (dividends/cash reinvested)
  - virtual_expert with strategy_type 'ai_tech_sector': equal-weight IYW/AAPL/TSLA
  - virtual_expert with strategy_type 'energy_sector': equal-weight IYE/USO
  - virtual_ai with strategy_type 'ai_strategy': momentum strategy — 60-day price
    momentum across all long-allowed assets, hold top 5 positive-momentum assets
    equal-weighted; daily rebalance at close
"""

import math

import config
import db
import trading


def _account_equity(conn, account_id, date):
    acc = db.get_account(conn, account_id)
    if acc is None:
        return 0.0
    longs = conn.execute(
        "SELECT ticker, quantity, avg_cost FROM positions_long WHERE account_id=?", (account_id,)
    ).fetchall()
    shorts = conn.execute(
        "SELECT ticker, quantity, entry_price FROM positions_short WHERE account_id=?", (account_id,)
    ).fetchall()
    long_mv = 0.0
    for r in longs:
        px = trading.get_latest_close(conn, r["ticker"], date) or float(r["avg_cost"])
        long_mv += float(r["quantity"]) * px
    short_mv = 0.0
    for r in shorts:
        px = trading.get_latest_close(conn, r["ticker"], date) or float(r["entry_price"])
        short_mv += float(r["quantity"]) * px
    return float(acc["cash"]) + long_mv - short_mv


def rebalance_to_weights(conn, account_id, weights, date, note="daily rebalance"):
    """Rebalance long positions of `account_id` to target `weights` (ticker -> weight)."""
    date = str(date)
    equity = _account_equity(conn, account_id, date)
    if equity <= 0:
        return []

    cur = {r["ticker"]: int(round(float(r["quantity"]))) for r in conn.execute(
        "SELECT ticker, quantity FROM positions_long WHERE account_id=?", (account_id,)
    ).fetchall()}

    total_w = sum(max(float(w), 0.0) for w in weights.values())
    n_pos_weights = len([w for w in weights.values() if float(w) > 0])
    budget = equity * (0.997 if (total_w > 0.98 and n_pos_weights > 1) else 1.0)

    deltas = {}
    universe = set(cur.keys()) | set(weights.keys())
    for ticker in universe:
        w = max(float(weights.get(ticker, 0.0)), 0.0)
        price = trading.get_exact_close(conn, ticker, date)
        if price is None or price <= 0:
            # no closing price on this date -> leave existing position untouched
            continue
        target_qty = int(math.floor(budget * w / price + 1e-9))
        delta = target_qty - cur.get(ticker, 0)
        if delta != 0:
            deltas[ticker] = delta

    results = []
    # sells first (free cash)
    for ticker, delta in sorted(deltas.items(), key=lambda kv: kv[1]):
        if delta < 0:
            res = trading.execute_order(conn, account_id, ticker, "SELL", -delta, date,
                                        note=note)
            results.append({"ticker": ticker, "delta": delta, **res})
    # then buys
    for ticker, delta in sorted(deltas.items(), key=lambda kv: kv[1]):
        if delta > 0:
            res = trading.execute_order(conn, account_id, ticker, "BUY", delta, date,
                                        note=note)
            results.append({"ticker": ticker, "delta": delta, **res})
    return results


def ai_momentum_weights(conn, date, lookback=None, top_n=None):
    """Return equal weights on top-N positive-momentum long-eligible assets."""
    lookback = config.AI_MOMENTUM_LOOKBACK if lookback is None else lookback
    top_n = config.AI_TOP_N if top_n is None else top_n
    assets = conn.execute(
        "SELECT ticker FROM assets WHERE active=1 AND allow_long=1 ORDER BY ticker"
    ).fetchall()
    scores = []
    for a in assets:
        ticker = a["ticker"]
        if trading.get_exact_close(conn, ticker, date) is None:
            continue
        rows = conn.execute(
            "SELECT close FROM prices WHERE ticker=? AND date<=? ORDER BY date DESC LIMIT ?",
            (ticker, str(date), lookback + 1),
        ).fetchall()
        if len(rows) < lookback + 1:
            continue
        p_now = float(rows[0]["close"])
        p_old = float(rows[lookback]["close"])
        if p_old <= 0:
            continue
        mom = p_now / p_old - 1.0
        if mom > 0:
            scores.append((ticker, mom))
    scores.sort(key=lambda x: x[1], reverse=True)
    selected = [t for t, _ in scores[:top_n]]
    if not selected:
        return {}
    w = 1.0 / len(selected)
    return {t: w for t in selected}


def benchmark_equal_weight_7(conn, date):
    """7 asset classes equal weight (6 risk representative ETFs + 1/7 Cash/T-bill)."""
    weights = {}
    n_classes = len(config.BENCHMARK_CLASSES)
    risk_classes = [c for c in config.BENCHMARK_CLASSES if c != "Cash"]
    w_each = 1.0 / n_classes
    for cls in risk_classes:
        reps = config.BENCHMARK_REPRESENTATIVES.get(cls) or []
        reps = [t for t in reps if trading.get_exact_close(conn, t, date) is not None]
        if reps:
            for t in reps:
                weights[t] = weights.get(t, 0.0) + w_each / len(reps)
    return weights


def _momentum_score(conn, ticker, date, lookback=60):
    rows = conn.execute(
        "SELECT close FROM prices WHERE ticker=? AND date<=? ORDER BY date DESC LIMIT ?",
        (ticker, str(date), lookback + 1)).fetchall()
    if len(rows) < lookback + 1:
        return None
    p0 = float(rows[-1]["close"]); p1 = float(rows[0]["close"])
    if p0 <= 0:
        return None
    return p1 / p0 - 1.0


def _volatility(conn, ticker, date, lookback=60):
    rows = conn.execute(
        "SELECT close FROM prices WHERE ticker=? AND date<=? ORDER BY date DESC LIMIT ?",
        (ticker, str(date), lookback + 1)).fetchall()
    if len(rows) < 10:
        return None
    closes = [float(r["close"]) for r in rows][::-1]
    rets = [closes[i] / closes[i - 1] - 1.0 for i in range(1, len(closes)) if closes[i - 1] > 0]
    if len(rets) < 5:
        return None
    mean = sum(rets) / len(rets)
    var = sum((r - mean) ** 2 for r in rets) / max(1, len(rets) - 1)
    return math.sqrt(var)


def _top_momentum_weights(conn, date, tickers, top_n=3, lookback=60):
    scores = []
    for t in tickers:
        if trading.get_exact_close(conn, t, date) is None:
            continue
        m = _momentum_score(conn, t, date, lookback)
        if m is not None and m > 0:
            scores.append((t, m))
    scores.sort(key=lambda x: x[1], reverse=True)
    sel = [t for t, _ in scores[:top_n]]
    if not sel:
        return {}
    return {t: 1.0 / len(sel) for t in sel}


def style_expert_weights(conn, date):
    return _top_momentum_weights(conn, date, config.STYLE_ETFS, top_n=3, lookback=60)


def factor_expert_weights(conn, date):
    return _top_momentum_weights(conn, date, config.FACTOR_ETFS, top_n=3, lookback=120)


def time_series_expert_weights(conn, date):
    ticker = "IVV"
    rows = conn.execute(
        "SELECT close FROM prices WHERE ticker=? AND date<=? ORDER BY date DESC LIMIT ?",
        (ticker, str(date), max(config.SMA_DEFAULT, config.LMA_DEFAULT) + 1)).fetchall()
    if len(rows) < config.LMA_DEFAULT + 1:
        return {}
    closes = [float(r["close"]) for r in rows]
    sma = sum(closes[:config.SMA_DEFAULT]) / config.SMA_DEFAULT
    lma = sum(closes[:config.LMA_DEFAULT]) / config.LMA_DEFAULT
    return {ticker: 1.0} if sma > lma else {}


def macro_expert_weights(conn, date):
    eq = _momentum_score(conn, "IVV", date, 60)
    bond = _momentum_score(conn, "IEF", date, 60)
    if eq is None or bond is None:
        return {}
    basket = config.MACRO_SECTOR_ETFS if eq > bond else config.MACRO_DEFENSIVE_ETFS
    avail = [t for t in basket if trading.get_exact_close(conn, t, date) is not None]
    if not avail:
        return {}
    return {t: 1.0 / len(avail) for t in avail}


def ml_expert_weights(conn, date):
    assets = [r["ticker"] for r in conn.execute(
        "SELECT ticker FROM assets WHERE active=1 AND allow_long=1 ORDER BY ticker").fetchall()]
    scored = []
    for t in assets:
        if trading.get_exact_close(conn, t, date) is None:
            continue
        m = _momentum_score(conn, t, date, 60)
        v = _volatility(conn, t, date, 60)
        if m is not None and v is not None and v > 0 and m > 0:
            scored.append((t, m / v))
    scored.sort(key=lambda x: x[1], reverse=True)
    sel = [t for t, _ in scored[:5]]
    return {t: 1.0 / len(sel) for t in sel} if sel else {}


def event_expert_weights(conn, date):
    # Proxy: recent 5-day positive momentum among long-allowed liquid ETFs/stocks
    assets = [r["ticker"] for r in conn.execute(
        "SELECT ticker FROM assets WHERE active=1 AND allow_long=1 ORDER BY ticker").fetchall()]
    scored = []
    for t in assets:
        m5 = _momentum_score(conn, t, date, 5)
        m20 = _momentum_score(conn, t, date, 20)
        if m5 is not None and m20 is not None and m5 > 0 and m20 > 0:
            scored.append((t, m5))
    scored.sort(key=lambda x: x[1], reverse=True)
    sel = [t for t, _ in scored[:5]]
    return {t: 1.0 / len(sel) for t in sel} if sel else {}


def run_all_virtual_strategies(conn, date):
    """Run daily rebalancing for all virtual / benchmark accounts."""
    date = str(date)
    accounts = conn.execute(
        "SELECT account_id, role, strategy_type, benchmark_ticker FROM accounts WHERE active=1 ORDER BY account_id"
    ).fetchall()
    summary = {}
    strategy_funcs = {
        "style_expert": style_expert_weights,
        "factor_expert": factor_expert_weights,
        "time_series_expert": time_series_expert_weights,
        "macro_expert": macro_expert_weights,
        "ml_expert": ml_expert_weights,
        "event_expert": event_expert_weights,
    }
    for acc in accounts:
        acc_id = acc["account_id"]
        role = acc["role"]
        stype = acc["strategy_type"] or ""
        if role == "benchmark":
            if stype == "equal_weight_7_classes":
                weights = benchmark_equal_weight_7(conn, date)
                summary[acc_id] = rebalance_to_weights(
                    conn, acc_id, weights, date, note="benchmark equal-weight 7 classes rebalance")
            else:
                ticker = acc["benchmark_ticker"]
                if ticker:
                    summary[acc_id] = rebalance_to_weights(
                        conn, acc_id, {ticker: 1.0}, date, note="benchmark rebalance"
                    )
        elif role == "virtual_expert":
            if stype in strategy_funcs:
                weights = strategy_funcs[stype](conn, date)
                summary[acc_id] = rebalance_to_weights(
                    conn, acc_id, weights, date,
                    note=f"{stype} rebalance: risk-adjusted momentum/regime signal")
            else:
                universe = config.EXPERT_UNIVERSES.get(stype)
                if universe:
                    weights = {t: 1.0 / len(universe) for t in universe}
                    summary[acc_id] = rebalance_to_weights(conn, acc_id, weights, date, note="expert rebalance")
        elif role == "virtual_ai":
            weights = ai_momentum_weights(conn, date)
            summary[acc_id] = rebalance_to_weights(conn, acc_id, weights, date, note="AI momentum rebalance")
    return summary
