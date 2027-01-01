"""Account history replay / rebuild engine.

Rebuilds a non-virtual account's cash, positions, FIFO lots and daily snapshots
from its non-voided trade history, starting from initial_cash all in Cash/T-bill
on a start date. Used for:
  - historical backfill of students (2025-01-02) and TEST001 (2020-01-02)
  - TA voiding an erroneous trade ("as if it never happened")
"""

from __future__ import annotations

import bisect
from collections import defaultdict

import config
import db


def _bulk_insert(conn, table, columns, rows):
    if not rows:
        return
    if getattr(conn, "dialect", "sqlite") == "postgres":
        from psycopg2.extras import execute_values
        cur = conn._conn.cursor()
        col_sql = ", ".join(columns)
        sql = f"INSERT INTO {table} ({col_sql}) VALUES %s"
        for i in range(0, len(rows), 500):
            execute_values(cur, sql, rows[i:i + 500], page_size=500)
        conn.commit()
    else:
        ph = ",".join(["?"] * len(columns))
        conn.executemany(f"INSERT INTO {table} ({', '.join(columns)}) VALUES ({ph})", rows)
        conn.commit()


def _bulk_insert_rows(conn, table, rows):
    if not rows:
        return
    cols = list(rows[0].keys())
    _bulk_insert(conn, table, cols, [tuple(r[c] for c in cols) for r in rows])


def _account_start(acc, trades):
    role = (acc.get("role") or "").strip()
    start = config.TEST_STUDENT_HISTORY_START if role == "test_student" else config.STUDENT_HISTORY_START
    for t in trades:
        if str(t["date"]) < start:
            start = str(t["date"])
    return start


def replay_account_history(conn, account_id, start_date=None, end_date=None, write=True):
    acc = db.get_account(conn, account_id)
    if acc is None:
        return None
    init_cash = float(acc.get("initial_cash") or config.INITIAL_CASH)
    trades = [db._rowdict(r) for r in conn.execute(
        "SELECT * FROM trades WHERE account_id=? AND COALESCE(voided,0)=0 ORDER BY date, trade_id",
        (account_id,)).fetchall()]
    if start_date is None:
        start_date = _account_start(acc, trades)
    if end_date is None:
        row = conn.execute("SELECT MAX(date) AS d FROM prices WHERE ticker='IVV'").fetchone()
        end_date = row["d"] if row else None
    if not end_date:
        return None
    dates = [str(r["date"]) for r in conn.execute(
        "SELECT date FROM prices WHERE ticker='IVV' AND date>=? AND date<=? ORDER BY date",
        (str(start_date), str(end_date))).fetchall()]
    if not dates:
        return None

    tickers = sorted({t["ticker"] for t in trades})
    # ---------- load prices ----------
    px_dates = {}
    px_close = {}
    for tk in tickers:
        rows = conn.execute(
            "SELECT date, close FROM prices WHERE ticker=? ORDER BY date", (tk,)).fetchall()
        px_dates[tk] = [str(r["date"]) for r in rows]
        px_close[tk] = [float(r["close"]) if r["close"] is not None else 0.0 for r in rows]

    def price_at(tk, d, fallback=None):
        arr = px_close.get(tk)
        if not arr:
            return fallback
        idx = bisect.bisect_right(px_dates[tk], str(d)) - 1
        if idx < 0:
            return fallback
        return arr[idx]

    def prev_price_at(tk, d, fallback=None):
        arr = px_close.get(tk)
        if not arr:
            return fallback
        idx = bisect.bisect_left(px_dates[tk], str(d)) - 1
        if idx < 0:
            return fallback
        return arr[idx]

    # ---------- corporate actions ----------
    actions_by_date = defaultdict(list)
    for tk in tickers:
        for r in conn.execute(
            "SELECT date, action_type, value FROM corporate_actions WHERE ticker=? AND date>=? AND date<=? ORDER BY date, id",
            (tk, str(start_date), str(end_date))).fetchall():
            actions_by_date[str(r["date"])].append((tk, r["action_type"], float(r["value"])))

    # ---------- T-bill rates ----------
    tb = conn.execute("SELECT date, daily_rf FROM tbill_rates ORDER BY date").fetchall()
    tb_dates = [str(r["date"]) for r in tb]
    tb_vals = [float(r["daily_rf"]) if r["daily_rf"] is not None else 0.0 for r in tb]

    def rf_at(d):
        idx = bisect.bisect_right(tb_dates, str(d)) - 1
        return tb_vals[idx] if idx >= 0 else None

    # ---------- asset classes ----------
    asset_class = {}
    for r in conn.execute("SELECT ticker, asset_class FROM assets").fetchall():
        asset_class[r["ticker"]] = r["asset_class"] or "Other"

    # ---------- state ----------
    cash = init_cash
    longs = {}   # ticker -> {"qty", "avg_cost", "lots": [dict]}
    shorts = {}  # ticker -> {"qty", "avg_cost", "collateral", "lots": [...]}
    trades_by_date = defaultdict(list)
    trade_status = {}
    for t in trades:
        trades_by_date[str(t["date"])].append(t)
        if t["side"] in ("BUY", "SHORT"):
            trade_status[int(t["trade_id"])] = {"side": t["side"], "open": True,
                                                "realized_pnl": None, "trade_pnl": None,
                                                "realized_attributed": 0.0}
        else:
            trade_status[int(t["trade_id"])] = {"side": t["side"], "open": False,
                                                "realized_pnl": None, "trade_pnl": None,
                                                "realized_attributed": None}

    daily_rows = []
    holding_rows = []
    class_rows = []
    cost_rows = []
    prev_equity = None
    prev_class_signed = {}
    last_equity = init_cash

    def consume_lots(state, side, qty, exit_price):
        realized = 0.0
        rem = float(qty)
        lots = state.get("lots", [])
        for lot in lots:
            if rem <= 1e-12:
                break
            if lot["remaining"] <= 1e-12:
                continue
            take = min(rem, lot["remaining"])
            entry = float(lot["cost_price"])
            piece = (float(exit_price) - entry) * take if side == "LONG" else (entry - float(exit_price)) * take
            realized += piece
            otid = lot.get("trade_id")
            if otid is not None and int(otid) in trade_status:
                trade_status[int(otid)]["realized_attributed"] = float(
                    trade_status[int(otid)].get("realized_attributed") or 0.0) + piece
            lot["remaining"] -= take
            rem -= take
        state["lots"] = [l for l in lots if l["remaining"] > 1e-12]
        return realized

    def apply_trade(t):
        nonlocal cash
        side = t["side"]
        tk = t["ticker"]
        qty = float(t["quantity"])
        price = float(t["price"])
        amount = float(t["amount"]) if t["amount"] is not None else price * qty
        fee = float(t["fee"] or 0.0)
        tid = int(t["trade_id"])
        if side == "BUY":
            cash -= amount + fee
            st = longs.setdefault(tk, {"qty": 0.0, "avg_cost": 0.0, "lots": []})
            new_qty = st["qty"] + qty
            st["avg_cost"] = ((st["qty"] * st["avg_cost"]) + qty * price) / new_qty if new_qty > 0 else price
            st["qty"] = new_qty
            st["lots"].append({"trade_id": tid, "remaining": qty, "cost_price": price})
        elif side == "SELL":
            st = longs.get(tk)
            if st is None or st["qty"] + 1e-9 < qty:
                raise ValueError(f"Cannot replay SELL trade {tid}: insufficient long position in {tk}")
            realized = consume_lots(st, "LONG", qty, price)
            cash += amount - fee
            st["qty"] -= qty
            if st["qty"] <= 1e-9:
                longs.pop(tk, None)
            trade_status[tid]["realized_pnl"] = realized
            trade_status[tid]["trade_pnl"] = realized
        elif side == "SHORT":
            cash += amount - fee
            st = shorts.setdefault(tk, {"qty": 0.0, "avg_cost": 0.0, "collateral": 0.0, "lots": []})
            new_qty = st["qty"] + qty
            st["avg_cost"] = ((st["qty"] * st["avg_cost"]) + qty * price) / new_qty if new_qty > 0 else price
            st["qty"] = new_qty
            st["collateral"] += amount - fee
            st["lots"].append({"trade_id": tid, "remaining": qty, "cost_price": price})
        elif side == "COVER":
            st = shorts.get(tk)
            if st is None or st["qty"] + 1e-9 < qty:
                raise ValueError(f"Cannot replay COVER trade {tid}: insufficient short position in {tk}")
            realized = consume_lots(st, "SHORT", qty, price)
            cash -= amount + fee
            old_qty = st["qty"]
            st["qty"] -= qty
            if old_qty > 0:
                st["collateral"] *= max(0.0, (old_qty - qty) / old_qty)
            if st["qty"] <= 1e-9:
                shorts.pop(tk, None)
            trade_status[tid]["realized_pnl"] = realized
            trade_status[tid]["trade_pnl"] = realized

    for d in dates:
        # 1) corporate actions on positions held entering the day
        for tk, atype, val in actions_by_date.get(str(d), []):
            if atype == "split" and val > 0:
                if tk in longs:
                    st = longs[tk]
                    st["qty"] *= val
                    st["avg_cost"] /= val
                    for lot in st["lots"]:
                        lot["remaining"] *= val
                        lot["cost_price"] /= val
                if tk in shorts:
                    st = shorts[tk]
                    st["qty"] *= val
                    st["avg_cost"] /= val
                    for lot in st["lots"]:
                        lot["remaining"] *= val
                        lot["cost_price"] /= val
            elif atype == "dividend":
                if tk in longs:
                    cash += longs[tk]["qty"] * val
                if tk in shorts:
                    cash -= shorts[tk]["qty"] * val

        # 2) execute trades on this date
        for t in trades_by_date.get(str(d), []):
            apply_trade(t)

        # 3) T-bill accrual on cash
        rf = rf_at(d)
        interest_income = cash * float(rf) if rf is not None else 0.0
        if rf is not None:
            cash *= (1.0 + float(rf))

        # 4) short borrow and margin financing costs + mark-to-market
        long_mv = 0.0
        short_mv = 0.0
        short_collateral = 0.0
        for tk, st in longs.items():
            px = price_at(tk, d, st["avg_cost"])
            long_mv += st["qty"] * px
        for tk, st in shorts.items():
            px = price_at(tk, d, st["avg_cost"])
            short_mv += st["qty"] * px
            short_collateral += st["collateral"]
        # provisional equity before costs (costs are small intraday charges)
        equity_pre = cash + long_mv - short_mv
        borrow_cost = short_mv * float(getattr(config, "SHORT_BORROW_RATE_ANNUAL", 0.0)) / 252.0
        margin_used = max(0.0, long_mv + short_mv - equity_pre)
        margin_interest = margin_used * float(getattr(config, "MARGIN_FINANCING_RATE_ANNUAL", 0.0)) / 252.0
        financing_cost = borrow_cost + margin_interest
        cash -= financing_cost
        equity = cash + long_mv - short_mv

        # 5) holdings snapshot
        holdings = []
        class_agg = {}
        for tk, st in longs.items():
            px = price_at(tk, d, st["avg_cost"])
            prev_px = prev_price_at(tk, d, px)
            qty = st["qty"]
            mv = qty * px
            upnl = (px - st["avg_cost"]) * qty
            h = {
                "ticker": tk, "side": "LONG", "quantity": qty, "close_price": px,
                "market_value": mv, "signed_value": mv, "avg_cost": st["avg_cost"],
                "unrealized_pnl": upnl,
                "unrealized_pnl_pct": upnl / (st["avg_cost"] * qty) if st["avg_cost"] * qty else None,
                "daily_pnl": (px - prev_px) * qty,
            }
            holdings.append(h)
            ac = asset_class.get(tk, "Other")
            ca = class_agg.setdefault(ac, {"signed": 0.0, "long": 0.0, "short": 0.0, "pnl": 0.0})
            ca["signed"] += mv; ca["long"] += mv; ca["pnl"] += h["daily_pnl"]
        for tk, st in shorts.items():
            px = price_at(tk, d, st["avg_cost"])
            prev_px = prev_price_at(tk, d, px)
            qty = st["qty"]
            mv = qty * px
            upnl = (st["avg_cost"] - px) * qty
            h = {
                "ticker": tk, "side": "SHORT", "quantity": qty, "close_price": px,
                "market_value": mv, "signed_value": -mv, "avg_cost": st["avg_cost"],
                "unrealized_pnl": upnl,
                "unrealized_pnl_pct": upnl / (st["avg_cost"] * qty) if st["avg_cost"] * qty else None,
                "daily_pnl": (prev_px - px) * qty,
            }
            holdings.append(h)
            ac = asset_class.get(tk, "Other")
            ca = class_agg.setdefault(ac, {"signed": 0.0, "long": 0.0, "short": 0.0, "pnl": 0.0})
            ca["signed"] -= mv; ca["short"] += mv; ca["pnl"] += h["daily_pnl"]

        cash_pnl = interest_income - financing_cost
        class_agg["Cash / T-bill"] = {"signed": cash, "long": 0.0, "short": 0.0, "pnl": cash_pnl}

        total_pnl = equity - prev_equity if prev_equity is not None else equity - init_cash
        total_ret = equity / init_cash - 1.0 if init_cash else None

        holding_rows_this = []
        for h in holdings:
            holding_rows_this.append({
                "account_id": account_id, "date": d, "ticker": h["ticker"], "side": h["side"],
                "quantity": h["quantity"], "close_price": h["close_price"],
                "market_value": h["market_value"],
                "weight": (h["signed_value"] / equity) if equity else None,
                "avg_cost": h["avg_cost"], "unrealized_pnl": h["unrealized_pnl"],
                "unrealized_pnl_pct": h["unrealized_pnl_pct"], "daily_pnl": h["daily_pnl"],
            })
        holding_rows.extend(holding_rows_this)

        class_rows_this = []
        for ac, ca in class_agg.items():
            if ac == "Cash / T-bill":
                c_ret = float(rf) if rf is not None else 0.0
            else:
                pv = prev_class_signed.get(ac)
                c_ret = (ca["pnl"] / abs(pv)) if pv and abs(pv) > 1e-9 else None
            class_rows_this.append({
                "account_id": account_id, "date": d, "asset_class": ac,
                "signed_value": ca["signed"],
                "weight": (ca["signed"] / equity) if equity else None,
                "long_mv": ca["long"], "short_mv": ca["short"],
                "daily_pnl": ca["pnl"], "daily_return": c_ret,
            })
        class_rows.extend(class_rows_this)

        daily_rows.append({
            "account_id": account_id, "date": d, "cash": cash, "risk_free_balance": cash,
            "long_mv": long_mv, "short_mv": short_mv, "short_collateral": short_collateral,
            "equity": equity, "daily_pnl": total_pnl, "total_return": total_ret,
            "num_assets": len(holdings), "num_long_positions": len(longs),
            "num_short_positions": len(shorts), "margin_call": 0, "forced_cover": 0,
            "borrow_cost": borrow_cost, "margin_interest": margin_interest,
            "financing_cost": financing_cost,
        })
        if short_mv > 0 or margin_used > 0 or financing_cost > 0:
            cost_rows.append({
                "account_id": account_id, "date": d, "short_mv": short_mv,
                "borrow_cost": borrow_cost, "margin_used": margin_used,
                "margin_interest": margin_interest, "financing_cost": financing_cost,
            })
        prev_equity = equity
        last_equity = equity
        prev_class_signed = {ac: ca["signed"] for ac, ca in class_agg.items()}

    if write:
        # replace snapshots
        for tbl in ("portfolio_daily", "portfolio_daily_holdings", "portfolio_daily_class", "daily_costs"):
            conn.execute(f"DELETE FROM {tbl} WHERE account_id=?", (account_id,))
        conn.commit()
        _bulk_insert_rows(conn, "portfolio_daily", daily_rows)
        _bulk_insert_rows(conn, "portfolio_daily_holdings", holding_rows)
        _bulk_insert_rows(conn, "portfolio_daily_class", class_rows)
        _bulk_insert_rows(conn, "daily_costs", cost_rows)

        # replace positions & lots
        conn.execute("DELETE FROM positions_long WHERE account_id=?", (account_id,))
        conn.execute("DELETE FROM positions_short WHERE account_id=?", (account_id,))
        conn.execute("DELETE FROM position_lots WHERE account_id=?", (account_id,))
        conn.commit()
        pl_rows = []
        for tk, st in longs.items():
            pl_rows.append({"account_id": account_id, "ticker": tk,
                            "quantity": st["qty"], "avg_cost": st["avg_cost"]})
            for lot in st["lots"]:
                if lot["remaining"] > 1e-12:
                    # find open date from original trade
                    od = next((t["date"] for t in trades if int(t["trade_id"]) == int(lot["trade_id"])), dates[-1])
                    conn.execute(
                        "INSERT INTO position_lots (account_id, ticker, side, open_date, quantity, remaining, cost_price, trade_id) "
                        "VALUES (?,?,?,?,?,?,?,?)",
                        (account_id, tk, "LONG", str(od), float(lot["remaining"]), float(lot["remaining"]),
                         float(lot["cost_price"]), lot["trade_id"]))
        _bulk_insert_rows(conn, "positions_long", pl_rows)
        ps_rows = []
        for tk, st in shorts.items():
            ps_rows.append({"account_id": account_id, "ticker": tk, "quantity": st["qty"],
                            "entry_price": st["avg_cost"], "collateral": st["collateral"]})
            for lot in st["lots"]:
                if lot["remaining"] > 1e-12:
                    od = next((t["date"] for t in trades if int(t["trade_id"]) == int(lot["trade_id"])), dates[-1])
                    conn.execute(
                        "INSERT INTO position_lots (account_id, ticker, side, open_date, quantity, remaining, cost_price, trade_id) "
                        "VALUES (?,?,?,?,?,?,?,?)",
                        (account_id, tk, "SHORT", str(od), float(lot["remaining"]), float(lot["remaining"]),
                         float(lot["cost_price"]), lot["trade_id"]))
        _bulk_insert_rows(conn, "positions_short", ps_rows)

        # update realized P&L fields on trades
        for tid, st in trade_status.items():
            if st["side"] in ("BUY", "SHORT"):
                conn.execute(
                    "UPDATE trades SET realized_pnl=NULL, trade_pnl=NULL, realized_attributed=? WHERE trade_id=?",
                    (float(st.get("realized_attributed") or 0.0), tid))
            else:
                conn.execute(
                    "UPDATE trades SET realized_pnl=?, trade_pnl=?, realized_attributed=NULL WHERE trade_id=?",
                    (st.get("realized_pnl"), st.get("trade_pnl"), tid))
        conn.execute("UPDATE accounts SET cash=? WHERE account_id=?", (cash, account_id))
        conn.commit()

    return {"account_id": account_id, "start": dates[0], "end": dates[-1],
            "n_days": len(daily_rows), "final_equity": last_equity, "final_cash": cash,
            "n_trades": len(trades)}
