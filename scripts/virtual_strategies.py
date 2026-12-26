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

    deltas = {}
    universe = set(cur.keys()) | set(weights.keys())
    for ticker in universe:
        w = max(float(weights.get(ticker, 0.0)), 0.0)
        price = trading.get_exact_close(conn, ticker, date)
        if price is None or price <= 0:
            # no closing price on this date -> leave existing position untouched
            continue
        target_qty = int(math.floor(equity * w / price + 1e-9))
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


def run_all_virtual_strategies(conn, date):
    """Run daily rebalancing for all virtual / benchmark accounts."""
    date = str(date)
    accounts = conn.execute(
        "SELECT account_id, role, strategy_type, benchmark_ticker FROM accounts WHERE active=1 ORDER BY account_id"
    ).fetchall()
    summary = {}
    for acc in accounts:
        acc_id = acc["account_id"]
        role = acc["role"]
        stype = acc["strategy_type"] or ""
        if role == "benchmark":
            ticker = acc["benchmark_ticker"]
            if ticker:
                summary[acc_id] = rebalance_to_weights(
                    conn, acc_id, {ticker: 1.0}, date, note="benchmark rebalance"
                )
        elif role == "virtual_expert":
            universe = config.EXPERT_UNIVERSES.get(stype)
            if universe:
                weights = {t: 1.0 / len(universe) for t in universe}
                summary[acc_id] = rebalance_to_weights(conn, acc_id, weights, date, note="expert rebalance")
        elif role == "virtual_ai":
            weights = ai_momentum_weights(conn, date)
            summary[acc_id] = rebalance_to_weights(conn, acc_id, weights, date, note="AI momentum rebalance")
    return summary
