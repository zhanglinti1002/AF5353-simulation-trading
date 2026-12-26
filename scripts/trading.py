"""AF5353 Simulation Trading — trading & portfolio engine (Step 4).

Implements:
  - daily order execution at closing price (BUY / SELL / SHORT / COVER)
  - corporate actions (splits adjust quantities/costs; dividends -> cash)
  - T-bill daily interest on cash / short collateral
  - short-selling margin rules (50% initial, 25% maintenance, forced cover)
  - daily portfolio snapshots (portfolio_daily + portfolio_daily_holdings)
"""

import sqlite3
from collections import defaultdict

import config
import db

VALID_SIDES = ("BUY", "SELL", "SHORT", "COVER")


# ---------------------------------------------------------------------------
# Price / rate helpers
# ---------------------------------------------------------------------------
def get_exact_close(conn, ticker, date):
    row = conn.execute(
        "SELECT close FROM prices WHERE ticker=? AND date=?", (ticker, str(date))
    ).fetchone()
    if row is None or row["close"] is None:
        return None
    return float(row["close"])


def get_latest_close(conn, ticker, date):
    row = conn.execute(
        "SELECT close FROM prices WHERE ticker=? AND date<=? ORDER BY date DESC LIMIT 1",
        (ticker, str(date)),
    ).fetchone()
    if row is None or row["close"] is None:
        return None
    return float(row["close"])


def get_prev_close(conn, ticker, date):
    row = conn.execute(
        "SELECT close FROM prices WHERE ticker=? AND date<? ORDER BY date DESC LIMIT 1",
        (ticker, str(date)),
    ).fetchone()
    if row is None or row["close"] is None:
        return None
    return float(row["close"])


def get_daily_rf(conn, date):
    row = conn.execute(
        "SELECT daily_rf FROM tbill_rates WHERE date<=? ORDER BY date DESC LIMIT 1",
        (str(date),),
    ).fetchone()
    if row is None or row["daily_rf"] is None:
        return None
    return float(row["daily_rf"])


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------
def _account(conn, account_id):
    row = conn.execute("SELECT * FROM accounts WHERE account_id=?", (account_id,)).fetchone()
    return dict(row) if row else None


def _reject(conn, account_id, date, ticker, side, quantity, reason):
    conn.execute(
        """INSERT INTO order_log (account_id, date, ticker, side, quantity, status, reject_reason)
           VALUES (?,?,?,?,?,?,?)""",
        (account_id, str(date), ticker, side, quantity, "REJECTED", reason),
    )
    conn.commit()
    return {"success": False, "reject_reason": reason}


def _accept_log(conn, account_id, date, ticker, side, quantity):
    conn.execute(
        """INSERT INTO order_log (account_id, date, ticker, side, quantity, status)
           VALUES (?,?,?,?,?,?)""",
        (account_id, str(date), ticker, side, quantity, "ACCEPTED"),
    )


def _insert_trade(conn, account_id, date, ticker, side, quantity, price, amount,
                  fee=0.0, realized_pnl=None, forced=0, note=None):
    sql = """INSERT INTO trades
             (account_id, date, ticker, side, quantity, price, amount, fee,
              realized_pnl, forced, note)
             VALUES (?,?,?,?,?,?,?,?,?,?,?)"""
    params = (account_id, str(date), ticker, side, int(quantity), float(price),
              float(amount), float(fee), realized_pnl, int(forced), note)
    if getattr(conn, "dialect", "sqlite") == "postgres":
        row = conn.execute(sql + " RETURNING trade_id", params).fetchone()
        return row["trade_id"] if row else None
    cur = conn.execute(sql, params)
    return cur.lastrowid


def _get_long(conn, account_id, ticker):
    return conn.execute(
        "SELECT * FROM positions_long WHERE account_id=? AND ticker=?",
        (account_id, ticker),
    ).fetchone()


def _get_short(conn, account_id, ticker):
    return conn.execute(
        "SELECT * FROM positions_short WHERE account_id=? AND ticker=?",
        (account_id, ticker),
    ).fetchone()


def _short_collateral(conn, account_id):
    row = conn.execute(
        "SELECT COALESCE(SUM(collateral), 0) AS c FROM positions_short WHERE account_id=?",
        (account_id,),
    ).fetchone()
    return float(row["c"] or 0.0)


def _short_smv(conn, account_id, date):
    rows = conn.execute(
        "SELECT ticker, quantity, entry_price FROM positions_short WHERE account_id=?",
        (account_id,),
    ).fetchall()
    total = 0.0
    for r in rows:
        px = get_latest_close(conn, r["ticker"], date)
        if px is None:
            px = float(r["entry_price"])
        total += float(r["quantity"]) * px
    return total


# ---------------------------------------------------------------------------
# Order execution
# ---------------------------------------------------------------------------
def execute_order(conn, account_id, ticker, side, quantity, date,
                  fee=0.0, forced=0, note=None):
    """Execute one order at the closing price on `date`.

    Returns dict: {success: bool, trade_id / reject_reason, ...}
    """
    ticker = str(ticker).strip().upper()
    side = str(side).strip().upper()
    try:
        quantity = int(quantity)
    except Exception:
        return _reject(conn, account_id, date, ticker, side, quantity, "invalid quantity")
    if quantity <= 0:
        return _reject(conn, account_id, date, ticker, side, quantity, "invalid quantity")
    if side not in VALID_SIDES:
        return _reject(conn, account_id, date, ticker, side, quantity, "invalid side")

    acc = _account(conn, account_id)
    if acc is None or acc["active"] != 1:
        return _reject(conn, account_id, date, ticker, side, quantity, "account not found/inactive")
    asset = conn.execute("SELECT * FROM assets WHERE ticker=? AND active=1", (ticker,)).fetchone()
    if asset is None:
        return _reject(conn, account_id, date, ticker, side, quantity, "asset not in whitelist")
    asset = dict(asset)

    price = get_exact_close(conn, ticker, date)
    if price is None:
        if forced:
            price = get_latest_close(conn, ticker, date)
        if price is None:
            return _reject(conn, account_id, date, ticker, side, quantity, "no closing price")
    fee = float(fee or 0.0)

    # ---------------- BUY ----------------
    if side == "BUY":
        if not asset["allow_long"]:
            return _reject(conn, account_id, date, ticker, side, quantity, "asset not allowed for long")
        amount = price * quantity
        cost = amount + fee
        if acc["cash"] + 1e-9 < cost:
            return _reject(conn, account_id, date, ticker, side, quantity, "insufficient cash")
        conn.execute("UPDATE accounts SET cash = cash - ? WHERE account_id=?", (cost, account_id))
        pos = _get_long(conn, account_id, ticker)
        if pos:
            new_qty = pos["quantity"] + quantity
            new_avg = (pos["quantity"] * pos["avg_cost"] + quantity * price) / new_qty
            conn.execute(
                "UPDATE positions_long SET quantity=?, avg_cost=? WHERE account_id=? AND ticker=?",
                (new_qty, new_avg, account_id, ticker),
            )
        else:
            conn.execute(
                "INSERT INTO positions_long (account_id, ticker, quantity, avg_cost) VALUES (?,?,?,?)",
                (account_id, ticker, quantity, price),
            )
        trade_id = _insert_trade(conn, account_id, date, ticker, "BUY", quantity, price,
                                 amount, fee, None, forced, note)
        _accept_log(conn, account_id, date, ticker, side, quantity)
        conn.commit()
        return {"success": True, "trade_id": trade_id, "side": "BUY", "ticker": ticker,
                "quantity": quantity, "price": price, "amount": amount}

    # ---------------- SELL ----------------
    if side == "SELL":
        pos = _get_long(conn, account_id, ticker)
        if pos is None or pos["quantity"] < quantity:
            return _reject(conn, account_id, date, ticker, side, quantity, "insufficient holdings")
        amount = price * quantity
        proceeds = amount - fee
        realized = (price - pos["avg_cost"]) * quantity
        conn.execute("UPDATE accounts SET cash = cash + ? WHERE account_id=?", (proceeds, account_id))
        remain = pos["quantity"] - quantity
        if remain <= 0:
            conn.execute("DELETE FROM positions_long WHERE account_id=? AND ticker=?", (account_id, ticker))
        else:
            conn.execute(
                "UPDATE positions_long SET quantity=? WHERE account_id=? AND ticker=?",
                (remain, account_id, ticker),
            )
        trade_id = _insert_trade(conn, account_id, date, ticker, "SELL", quantity, price,
                                 amount, fee, realized, forced, note)
        _accept_log(conn, account_id, date, ticker, side, quantity)
        conn.commit()
        return {"success": True, "trade_id": trade_id, "side": "SELL", "ticker": ticker,
                "quantity": quantity, "price": price, "amount": amount, "realized_pnl": realized}

    # ---------------- SHORT ----------------
    if side == "SHORT":
        if not asset["allow_short"]:
            return _reject(conn, account_id, date, ticker, side, quantity,
                           "asset not allowed for short")
        amount = price * quantity
        existing_smv = _short_smv(conn, account_id, date)
        collateral = _short_collateral(conn, account_id)
        free_cash = acc["cash"] - collateral
        required = config.INITIAL_MARGIN_RATE * (existing_smv + amount)
        if free_cash + 1e-9 < required:
            return _reject(conn, account_id, date, ticker, side, quantity,
                           f"insufficient initial margin (need {required:.2f}, free cash {free_cash:.2f})")
        proceeds = amount - fee
        conn.execute("UPDATE accounts SET cash = cash + ? WHERE account_id=?", (proceeds, account_id))
        pos = _get_short(conn, account_id, ticker)
        if pos:
            new_qty = pos["quantity"] + quantity
            new_entry = (pos["quantity"] * pos["entry_price"] + quantity * price) / new_qty
            new_coll = pos["collateral"] + proceeds
            conn.execute(
                """UPDATE positions_short SET quantity=?, entry_price=?, collateral=?
                   WHERE account_id=? AND ticker=?""",
                (new_qty, new_entry, new_coll, account_id, ticker),
            )
        else:
            conn.execute(
                """INSERT INTO positions_short (account_id, ticker, quantity, entry_price, collateral)
                   VALUES (?,?,?,?,?)""",
                (account_id, ticker, quantity, price, proceeds),
            )
        trade_id = _insert_trade(conn, account_id, date, ticker, "SHORT", quantity, price,
                                 amount, fee, None, forced, note)
        _accept_log(conn, account_id, date, ticker, side, quantity)
        conn.commit()
        return {"success": True, "trade_id": trade_id, "side": "SHORT", "ticker": ticker,
                "quantity": quantity, "price": price, "amount": amount}

    # ---------------- COVER ----------------
    if side == "COVER":
        pos = _get_short(conn, account_id, ticker)
        if pos is None or pos["quantity"] < quantity:
            return _reject(conn, account_id, date, ticker, side, quantity, "insufficient short position")
        amount = price * quantity
        cost = amount + fee
        if not forced and acc["cash"] + 1e-9 < cost:
            return _reject(conn, account_id, date, ticker, side, quantity,
                           "insufficient cash to cover short")
        realized = (pos["entry_price"] - price) * quantity
        conn.execute("UPDATE accounts SET cash = cash - ? WHERE account_id=?", (cost, account_id))
        remain = pos["quantity"] - quantity
        if remain <= 0:
            conn.execute("DELETE FROM positions_short WHERE account_id=? AND ticker=?", (account_id, ticker))
        else:
            coll_remain = pos["collateral"] * (remain / pos["quantity"])
            conn.execute(
                "UPDATE positions_short SET quantity=?, collateral=? WHERE account_id=? AND ticker=?",
                (remain, coll_remain, account_id, ticker),
            )
        trade_id = _insert_trade(conn, account_id, date, ticker, "COVER", quantity, price,
                                 amount, fee, realized, forced, note)
        _accept_log(conn, account_id, date, ticker, side, quantity)
        conn.commit()
        return {"success": True, "trade_id": trade_id, "side": "COVER", "ticker": ticker,
                "quantity": quantity, "price": price, "amount": amount, "realized_pnl": realized}


# ---------------------------------------------------------------------------
# Corporate actions
# ---------------------------------------------------------------------------
def process_corporate_actions(conn, date):
    actions = conn.execute(
        "SELECT * FROM corporate_actions WHERE date=? AND processed=0 ORDER BY id",
        (str(date),),
    ).fetchall()
    processed = []
    for a in actions:
        a = dict(a)
        ticker = a["ticker"]
        if a["action_type"] == "split":
            ratio = float(a["value"])
            if ratio and ratio > 0:
                longs = conn.execute(
                    "SELECT account_id, quantity, avg_cost FROM positions_long WHERE ticker=?", (ticker,)
                ).fetchall()
                for r in longs:
                    conn.execute(
                        "UPDATE positions_long SET quantity=?, avg_cost=? WHERE account_id=? AND ticker=?",
                        (r["quantity"] * ratio, r["avg_cost"] / ratio, r["account_id"], ticker),
                    )
                shorts = conn.execute(
                    "SELECT account_id, quantity, entry_price FROM positions_short WHERE ticker=?", (ticker,)
                ).fetchall()
                for r in shorts:
                    conn.execute(
                        "UPDATE positions_short SET quantity=?, entry_price=? WHERE account_id=? AND ticker=?",
                        (r["quantity"] * ratio, r["entry_price"] / ratio, r["account_id"], ticker),
                    )
            conn.execute("UPDATE corporate_actions SET processed=1 WHERE id=?", (a["id"],))
            processed.append(a)
        elif a["action_type"] == "dividend":
            div = float(a["value"])
            longs = conn.execute(
                "SELECT account_id, quantity FROM positions_long WHERE ticker=?", (ticker,)
            ).fetchall()
            for r in longs:
                conn.execute("UPDATE accounts SET cash = cash + ? WHERE account_id=?",
                             (r["quantity"] * div, r["account_id"]))
            shorts = conn.execute(
                "SELECT account_id, quantity FROM positions_short WHERE ticker=?", (ticker,)
            ).fetchall()
            for r in shorts:
                conn.execute("UPDATE accounts SET cash = cash - ? WHERE account_id=?",
                             (r["quantity"] * div, r["account_id"]))
            conn.execute("UPDATE corporate_actions SET processed=1 WHERE id=?", (a["id"],))
            processed.append(a)
        else:
            conn.execute("UPDATE corporate_actions SET processed=1 WHERE id=?", (a["id"],))
    conn.commit()
    return processed


# ---------------------------------------------------------------------------
# T-bill interest
# ---------------------------------------------------------------------------
def accrue_tbill(conn, date):
    rf = get_daily_rf(conn, date)
    if rf is None:
        return None
    conn.execute("UPDATE accounts SET cash = cash * (1 + ?) WHERE active=1", (rf,))
    conn.commit()
    return rf


# ---------------------------------------------------------------------------
# Benchmark initialisation (TA accounts: 100% S&P 500 via IVV)
# ---------------------------------------------------------------------------
def initialize_benchmarks(conn, date):
    rows = conn.execute(
        "SELECT account_id, benchmark_ticker, cash FROM accounts WHERE role='benchmark' AND active=1"
    ).fetchall()
    results = []
    for r in rows:
        acc_id = r["account_id"]
        ticker = r["benchmark_ticker"]
        if not ticker:
            continue
        n_trades = conn.execute("SELECT COUNT(*) FROM trades WHERE account_id=?", (acc_id,)).fetchone()[0]
        if n_trades > 0:
            continue
        price = get_exact_close(conn, ticker, date) or get_latest_close(conn, ticker, date)
        if not price:
            continue
        qty = int(float(r["cash"]) // price)
        if qty > 0:
            res = execute_order(conn, acc_id, ticker, "BUY", qty, date, note="benchmark initial buy")
            results.append({"account_id": acc_id, "ticker": ticker, "result": res})
    return results


# ---------------------------------------------------------------------------
# Margin check & forced cover
# ---------------------------------------------------------------------------
def check_margin_and_force_cover(conn, date):
    events = []
    acc_rows = conn.execute(
        "SELECT DISTINCT account_id FROM positions_short"
    ).fetchall()
    for r in acc_rows:
        acc_id = r["account_id"]
        acc = _account(conn, acc_id)
        if acc is None:
            continue
        smv = _short_smv(conn, acc_id, date)
        if smv <= 0:
            continue
        collateral = _short_collateral(conn, acc_id)
        free_cash = acc["cash"] - collateral
        required = config.MAINTENANCE_MARGIN_RATE * smv
        if free_cash + 1e-9 < required:
            deficit = required - free_cash
            conn.execute(
                """INSERT INTO margin_events
                   (account_id, date, short_mv, cash_available, required_margin, deficit, action, note)
                   VALUES (?,?,?,?,?,?,?,?)""",
                (acc_id, str(date), smv, free_cash, required, deficit, "forced_cover",
                 "Maintenance margin breach: free cash < 25% of short market value; forced cover")
            )
            conn.commit()
            positions = conn.execute(
                "SELECT ticker, quantity FROM positions_short WHERE account_id=?", (acc_id,)
            ).fetchall()
            cover_results = []
            for p in positions:
                res = execute_order(conn, acc_id, p["ticker"], "COVER", p["quantity"], date,
                                    forced=1, note="forced cover - margin call")
                cover_results.append(res)
            events.append({"account_id": acc_id, "short_mv": smv, "free_cash": free_cash,
                           "required": required, "deficit": deficit, "covers": cover_results})
    return events


# ---------------------------------------------------------------------------
# Portfolio snapshot
# ---------------------------------------------------------------------------
def snapshot_account(conn, account_id, date, margin_call=0, forced_cover=0):
    date = str(date)
    acc = _account(conn, account_id)
    if acc is None:
        return None
    longs = conn.execute(
        "SELECT ticker, quantity, avg_cost FROM positions_long WHERE account_id=?", (account_id,)
    ).fetchall()
    shorts = conn.execute(
        "SELECT ticker, quantity, entry_price, collateral FROM positions_short WHERE account_id=?",
        (account_id,),
    ).fetchall()

    long_mv = 0.0
    short_mv = 0.0
    short_coll = sum(float(s["collateral"] or 0) for s in shorts)
    holdings = []
    tickers = set()

    for p in longs:
        ticker = p["ticker"]
        qty = float(p["quantity"])
        px = get_latest_close(conn, ticker, date)
        if px is None:
            px = float(p["avg_cost"])
        prev_px = get_prev_close(conn, ticker, date)
        if prev_px is None:
            prev_px = px
        mv = qty * px
        long_mv += mv
        tickers.add(ticker)
        avg_cost = float(p["avg_cost"])
        upnl = (px - avg_cost) * qty
        upnl_pct = upnl / (avg_cost * qty) if avg_cost * qty != 0 else None
        daily_pnl = (px - prev_px) * qty
        holdings.append({
            "ticker": ticker, "side": "LONG", "quantity": qty, "close_price": px,
            "market_value": mv, "signed_value": mv, "avg_cost": avg_cost,
            "unrealized_pnl": upnl, "unrealized_pnl_pct": upnl_pct, "daily_pnl": daily_pnl,
        })

    for p in shorts:
        ticker = p["ticker"]
        qty = float(p["quantity"])
        px = get_latest_close(conn, ticker, date)
        if px is None:
            px = float(p["entry_price"])
        prev_px = get_prev_close(conn, ticker, date)
        if prev_px is None:
            prev_px = px
        mv = qty * px
        short_mv += mv
        tickers.add(ticker)
        entry = float(p["entry_price"])
        upnl = (entry - px) * qty
        upnl_pct = upnl / (entry * qty) if entry * qty != 0 else None
        daily_pnl = (prev_px - px) * qty
        holdings.append({
            "ticker": ticker, "side": "SHORT", "quantity": qty, "close_price": px,
            "market_value": mv, "signed_value": -mv, "avg_cost": entry,
            "unrealized_pnl": upnl, "unrealized_pnl_pct": upnl_pct, "daily_pnl": daily_pnl,
        })

    cash = float(acc["cash"])
    equity = cash + long_mv - short_mv

    prev = conn.execute(
        "SELECT equity FROM portfolio_daily WHERE account_id=? AND date<? ORDER BY date DESC LIMIT 1",
        (account_id, date),
    ).fetchone()
    daily_pnl_total = equity - float(prev["equity"]) if prev else equity - float(acc["initial_cash"])
    total_return = equity / float(acc["initial_cash"]) - 1.0 if acc["initial_cash"] else None

    conn.execute(
        """INSERT OR REPLACE INTO portfolio_daily
           (account_id, date, cash, risk_free_balance, long_mv, short_mv, short_collateral,
            equity, daily_pnl, total_return, num_assets, num_long_positions, num_short_positions,
            margin_call, forced_cover)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (account_id, date, cash, cash, long_mv, short_mv, short_coll,
         equity, daily_pnl_total, total_return, len(tickers), len(longs), len(shorts),
         int(margin_call), int(forced_cover)),
    )
    conn.execute(
        "DELETE FROM portfolio_daily_holdings WHERE account_id=? AND date=?",
        (account_id, date),
    )
    for h in holdings:
        weight = h["signed_value"] / equity if equity != 0 else None
        conn.execute(
            """INSERT INTO portfolio_daily_holdings
               (account_id, date, ticker, side, quantity, close_price, market_value,
                weight, avg_cost, unrealized_pnl, unrealized_pnl_pct, daily_pnl)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
            (account_id, date, h["ticker"], h["side"], h["quantity"], h["close_price"],
             h["market_value"], weight, h["avg_cost"], h["unrealized_pnl"],
             h["unrealized_pnl_pct"], h["daily_pnl"]),
        )
    conn.commit()
    return {"account_id": account_id, "date": date, "cash": cash, "long_mv": long_mv,
            "short_mv": short_mv, "equity": equity, "num_assets": len(tickers),
            "num_long_positions": len(longs), "num_short_positions": len(shorts)}


# ---------------------------------------------------------------------------
# Daily close orchestration
# ---------------------------------------------------------------------------
def run_daily_close(conn, date, orders=None, init_benchmarks=True, run_virtual=True):
    """Run the complete end-of-day process for `date`.

    orders: optional list of dicts:
        [{"account_id": "S001", "ticker": "AAPL", "side": "BUY", "quantity": 10}, ...]
    Idempotent: if portfolio_daily already has rows for `date`, returns skipped.
    """
    date = str(date)
    already = conn.execute("SELECT COUNT(*) FROM portfolio_daily WHERE date=?", (date,)).fetchone()[0]
    if already > 0:
        return {"date": date, "skipped": True, "reason": "date already processed"}

    actions = process_corporate_actions(conn, date)
    bench = initialize_benchmarks(conn, date) if init_benchmarks else []
    order_results = []
    if orders:
        for o in orders:
            res = execute_order(
                conn, o["account_id"], o["ticker"], o["side"], o["quantity"], date,
                fee=o.get("fee", 0.0), note=o.get("note"),
            )
            order_results.append(res)

    # virtual accounts (benchmark / industry experts / AI expert) rebalance daily at close
    virtual_res = {}
    if run_virtual:
        try:
            import virtual_strategies
            virtual_res = virtual_strategies.run_all_virtual_strategies(conn, date)
        except Exception as e:
            virtual_res = {"error": f"{type(e).__name__}: {e}"}

    rf = accrue_tbill(conn, date)
    margin_events = check_margin_and_force_cover(conn, date)
    forced_accounts = {e["account_id"] for e in margin_events}

    snapshots = []
    accounts = conn.execute("SELECT account_id FROM accounts WHERE active=1 ORDER BY account_id").fetchall()
    for r in accounts:
        acc_id = r["account_id"]
        snap = snapshot_account(
            conn, acc_id, date,
            margin_call=1 if acc_id in forced_accounts else 0,
            forced_cover=1 if acc_id in forced_accounts else 0,
        )
        snapshots.append(snap)

    return {
        "date": date,
        "skipped": False,
        "corporate_actions": len(actions),
        "benchmark_init": bench,
        "orders": order_results,
        "virtual_strategies": virtual_res,
        "daily_rf": rf,
        "margin_events": margin_events,
        "snapshots": snapshots,
    }
