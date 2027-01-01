"""Group trading approval workflow.

When the teacher enables group trading (Admin -> Start Group Trading):
  - group_phase_start_date is set to today's date
  - app_settings['group_trading_active'] = '1'
  - every student order is stored as a pending order with its execution price
    frozen at submission time (latest close + spread + impact)
  - other members of the student's group approve/reject; strict majority of the
    other members must approve for the order to execute at the frozen price
  - rejection requires a written reason; the student may cancel a pending order
"""

from __future__ import annotations

from datetime import date, datetime, timezone

import config
import db
import trading


def _now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _audit(conn, actor_id, actor_role, action, target_id, details="", note=""):
    conn.execute(
        "INSERT INTO audit_log (actor_id, actor_role, action, target_id, details, note, created_at) "
        "VALUES (?,?,?,?,?,?,?)",
        (str(actor_id), str(actor_role), action, str(target_id), str(details), str(note), _now()))


def is_active(conn):
    return str(db.get_setting(conn, "group_trading_active", "0") or "0").strip().lower() in ("1", "true", "yes")


def latest_price_date(conn):
    row = conn.execute("SELECT MAX(date) AS d FROM prices").fetchone()
    return row["d"] if row else None


def group_members(conn, group_id):
    if not group_id:
        return []
    rows = conn.execute(
        "SELECT account_id, display_name, class_id, group_id FROM accounts "
        "WHERE active=1 AND role='student' AND group_id=? ORDER BY account_id",
        (str(group_id),)).fetchall()
    return [db._rowdict(r) for r in rows]


def required_approvals_for_group(conn, group_id):
    n = len(group_members(conn, group_id))
    eligible = max(0, n - 1)
    required = (eligible // 2) + 1 if eligible > 0 else 0
    return n, eligible, required


def group_sizes(conn):
    rows = conn.execute(
        "SELECT COALESCE(NULLIF(TRIM(group_id),''),'') AS group_id, COUNT(*) AS n "
        "FROM accounts WHERE active=1 AND role='student' GROUP BY COALESCE(NULLIF(TRIM(group_id),''),'')"
    ).fetchall()
    return {str(r["group_id"] or ""): int(r["n"]) for r in rows}


def group_warnings(conn):
    out = []
    sizes = group_sizes(conn)
    if sizes.get("", 0) > 0:
        out.append(f"{sizes['']} active student(s) have no Group ID assigned.")
    for g, n in sizes.items():
        if g and n < 2:
            out.append(f"Group '{g}' has only {n} student(s); at least 2 are required.")
    return out


def start_group_trading(conn, actor_id, actor_role="admin"):
    today = date.today().isoformat()
    db.set_setting(conn, "group_phase_start_date", today)
    db.set_setting(conn, "group_trading_active", "1")
    _audit(conn, actor_id, actor_role, "start_group_trading", today,
           "group phase start date set to today; approval mode enabled")
    conn.commit()
    return {"success": True, "phase_date": today, "warnings": group_warnings(conn)}


def stop_group_trading(conn, actor_id, actor_role="admin"):
    db.set_setting(conn, "group_trading_active", "0")
    _audit(conn, actor_id, actor_role, "stop_group_trading", "", "approval mode disabled; orders execute directly")
    conn.commit()
    return {"success": True}


def _precheck_order(conn, account_id, asset, side, quantity, exec_price, date):
    acc = db.get_account(conn, account_id)
    if acc is None:
        return "account not found"
    cash = float(acc.get("cash") or 0.0)
    amount = float(exec_price) * int(quantity)
    if side == "BUY":
        if not asset.get("allow_long"):
            return "asset not allowed for long"
        if cash + 1e-9 < amount:
            return "insufficient cash"
    elif side == "SELL":
        pos = conn.execute(
            "SELECT quantity FROM positions_long WHERE account_id=? AND ticker=?",
            (account_id, asset["ticker"])).fetchone()
        if pos is None or float(pos["quantity"]) < quantity:
            return "insufficient holdings"
    elif side == "SHORT":
        if not asset.get("allow_short"):
            return "asset not allowed for short"
        smv = trading._short_smv(conn, account_id, date)
        collateral = trading._short_collateral(conn, account_id)
        free_cash = cash - collateral
        required = float(config.INITIAL_MARGIN_RATE) * (smv + amount)
        if free_cash + 1e-9 < required:
            return (f"insufficient initial margin (need {required:.2f}, free cash {free_cash:.2f})")
    elif side == "COVER":
        pos = conn.execute(
            "SELECT quantity FROM positions_short WHERE account_id=? AND ticker=?",
            (account_id, asset["ticker"])).fetchone()
        if pos is None or float(pos["quantity"]) < quantity:
            return "insufficient short position"
        if cash + 1e-9 < amount:
            return "insufficient cash to cover short"
    return None


def submit_pending_order(conn, account_id, ticker, side, quantity, trading_log, note=None):
    if not is_active(conn):
        return {"success": False, "error": "Group trading is not active."}
    acc = db.get_account(conn, account_id)
    if acc is None or acc.get("role") != "student" or int(acc.get("active") or 0) != 1:
        return {"success": False, "error": "Only active student accounts use group approval."}
    group_id = (acc.get("group_id") or "").strip()
    if not group_id:
        return {"success": False, "error": "You have no Group ID assigned. Please contact your instructor."}
    members = group_members(conn, group_id)
    if len(members) < 2:
        return {"success": False, "error": f"Your group '{group_id}' has fewer than 2 students; approval is unavailable."}
    ticker = str(ticker).strip().upper()
    side = str(side).strip().upper()
    if side not in trading.VALID_SIDES:
        return {"success": False, "error": "Invalid side."}
    try:
        qty = int(quantity)
    except Exception:
        return {"success": False, "error": "Invalid quantity."}
    if qty <= 0:
        return {"success": False, "error": "Invalid quantity."}
    log_text = str(trading_log or "").strip()
    min_chars = int(getattr(config, "TRADING_LOG_MIN_CHARS", 10))
    if len(log_text) < min_chars:
        return {"success": False,
                "error": f"Trading log required: please write at least {min_chars} characters explaining why you are trading."}
    asset = conn.execute("SELECT * FROM assets WHERE ticker=? AND active=1", (ticker,)).fetchone()
    if asset is None:
        return {"success": False, "error": "Asset not in whitelist."}
    asset = db._rowdict(asset)
    order_date = latest_price_date(conn)
    if not order_date:
        return {"success": False, "error": "No price data available."}
    base = trading.get_exact_close(conn, ticker, order_date) or trading.get_latest_close(conn, ticker, order_date)
    if base is None:
        return {"success": False, "error": "No closing price available for this asset."}
    details = trading.execution_details(asset, base, side, qty)
    err = _precheck_order(conn, account_id, asset, side, qty, details["price"], order_date)
    if err:
        return {"success": False, "error": err}
    eligible = len(members) - 1
    required = (eligible // 2) + 1
    now = _now()
    sql = """INSERT INTO pending_orders
             (account_id, group_id, order_date, ticker, side, quantity, price, reference_price,
              spread_cost, impact_cost, slippage_bps, fee, trading_log, note, status,
              eligible_voters, required_approvals, approvals_count, rejections_count, created_at, updated_at)
             VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,0,0,?,?)"""
    params = (account_id, group_id, order_date, ticker, side, qty, details["price"],
              details["reference_price"], details["spread_cost"], details["impact_cost"],
              details["slippage_bps"], 0.0, log_text, note, "pending", eligible, required, now, now)
    if getattr(conn, "dialect", "sqlite") == "postgres":
        row = conn.execute(sql + " RETURNING pending_order_id", params).fetchone()
        pid = int(row["pending_order_id"])
    else:
        pid = int(conn.execute(sql, params).lastrowid)
    _audit(conn, account_id, "student", "submit_pending_order", pid,
           f"group={group_id}; {side} {qty} {ticker} @ {details['price']:.4f}; required={required}/{eligible}",
           log_text)
    conn.commit()
    return {"success": True, "pending_order_id": pid, "price": details["price"],
            "reference_price": details["reference_price"], "required_approvals": required,
            "eligible_voters": eligible, "order_date": order_date}


def get_votes(conn, pending_order_id):
    rows = conn.execute(
        """SELECT v.*, a.display_name AS voter_name
           FROM pending_order_votes v LEFT JOIN accounts a ON a.account_id = v.voter_id
           WHERE v.pending_order_id=? ORDER BY v.order_vote_id""",
        (int(pending_order_id),)).fetchall()
    return [db._rowdict(r) for r in rows]


def _execute_pending(conn, order):
    order = db._rowdict(order)
    pid = int(order["pending_order_id"])
    exec_date = latest_price_date(conn) or order["order_date"]
    note = f"Group order #{pid} (submitted {order['order_date']}, approved {exec_date})"
    res = trading.execute_order(
        conn, order["account_id"], order["ticker"], order["side"], int(order["quantity"]),
        exec_date, fee=float(order.get("fee") or 0.0), note=note,
        trading_log=order.get("trading_log") or order.get("note"),
        execution_price=float(order["price"]),
        reference_price=order.get("reference_price"),
        spread_cost=order.get("spread_cost"),
        impact_cost=order.get("impact_cost"),
        slippage_bps=order.get("slippage_bps"),
    )
    now = _now()
    if res.get("success"):
        conn.execute(
            "UPDATE pending_orders SET status='executed', exec_trade_id=?, exec_date=?, failure_reason=NULL, updated_at=? "
            "WHERE pending_order_id=?",
            (res.get("trade_id"), exec_date, now, pid))
        # keep the end-of-day snapshot up to date if the execution date already has one
        try:
            has_snap = conn.execute(
                "SELECT COUNT(*) FROM portfolio_daily WHERE account_id=? AND date=?",
                (order["account_id"], exec_date)).fetchone()[0]
            if has_snap:
                trading.snapshot_account(conn, order["account_id"], exec_date)
        except Exception:
            pass
        _audit(conn, "system", "system", "execute_pending_order", pid,
               f"trade_id={res.get('trade_id')}; exec_date={exec_date}; price={float(order['price']):.4f}",
               note)
        res["status"] = "executed"
    else:
        conn.execute(
            "UPDATE pending_orders SET status='failed', exec_date=?, failure_reason=?, updated_at=? "
            "WHERE pending_order_id=?",
            (exec_date, res.get("reject_reason"), now, pid))
        _audit(conn, "system", "system", "execute_pending_order_failed", pid,
               f"reason={res.get('reject_reason')}", note)
        res["status"] = "failed"
    conn.commit()
    return res


def cast_vote(conn, pending_order_id, voter_id, vote, note=""):
    order = conn.execute(
        "SELECT * FROM pending_orders WHERE pending_order_id=?", (int(pending_order_id),)).fetchone()
    if order is None:
        return {"success": False, "error": "Pending order not found."}
    order = db._rowdict(order)
    if order["status"] != "pending":
        return {"success": False, "error": f"Order is no longer pending (status: {order['status']})."}
    voter = db.get_account(conn, voter_id)
    if voter is None or voter.get("role") != "student" or int(voter.get("active") or 0) != 1:
        return {"success": False, "error": "Only active students can vote."}
    if voter_id == order["account_id"]:
        return {"success": False, "error": "You cannot vote on your own order."}
    if (voter.get("group_id") or "").strip() != (order.get("group_id") or "").strip():
        return {"success": False, "error": "You are not in the same group as this order."}
    vote = str(vote or "").strip().lower()
    if vote not in ("approve", "reject"):
        return {"success": False, "error": "Vote must be approve or reject."}
    note = str(note or "").strip()
    if vote == "reject" and not note:
        return {"success": False, "error": "A reason is required when rejecting an order."}
    exists = conn.execute(
        "SELECT 1 FROM pending_order_votes WHERE pending_order_id=? AND voter_id=?",
        (int(pending_order_id), voter_id)).fetchone()
    if exists:
        return {"success": False, "error": "You have already voted on this order."}
    now = _now()
    conn.execute(
        "INSERT INTO pending_order_votes (pending_order_id, voter_id, group_id, vote, note, voted_at) "
        "VALUES (?,?,?,?,?,?)",
        (int(pending_order_id), voter_id, order.get("group_id"), vote, note, now))
    approvals = conn.execute(
        "SELECT COUNT(*) AS n FROM pending_order_votes WHERE pending_order_id=? AND vote='approve'",
        (int(pending_order_id),)).fetchone()["n"]
    rejections = conn.execute(
        "SELECT COUNT(*) AS n FROM pending_order_votes WHERE pending_order_id=? AND vote='reject'",
        (int(pending_order_id),)).fetchone()["n"]
    conn.execute(
        "UPDATE pending_orders SET approvals_count=?, rejections_count=?, updated_at=? WHERE pending_order_id=?",
        (int(approvals), int(rejections), now, int(pending_order_id)))
    _audit(conn, voter_id, "student", "group_vote_" + vote, pending_order_id,
           f"proposer={order['account_id']}; group={order.get('group_id')}; vote={vote}", note)
    conn.commit()
    eligible = int(order.get("eligible_voters") or 0)
    required = int(order.get("required_approvals") or 1)
    if int(approvals) >= required:
        res = _execute_pending(conn, order)
        return {"success": True, "status": res.get("status", "executed"),
                "executed": bool(res.get("success")), "trade": res,
                "message": ("Order approved and executed." if res.get("success")
                            else f"Order approved but execution failed: {res.get('reject_reason')}")}
    if int(rejections) > (eligible - required) or (int(approvals) + int(rejections) >= eligible and int(approvals) < required):
        conn.execute(
            "UPDATE pending_orders SET status='rejected', failure_reason=?, updated_at=? WHERE pending_order_id=?",
            ("Rejected: majority of group members did not approve", now, int(pending_order_id)))
        _audit(conn, "system", "system", "reject_pending_order", pending_order_id,
               f"approvals={approvals}/{required}; rejections={rejections}", "")
        conn.commit()
        return {"success": True, "status": "rejected", "executed": False,
                "message": "Order rejected: majority approval was not reached."}
    return {"success": True, "status": "pending", "executed": False,
            "message": f"Vote recorded. Approvals {approvals}/{required}."}


def cancel_pending_order(conn, pending_order_id, account_id, reason=""):
    order = conn.execute(
        "SELECT * FROM pending_orders WHERE pending_order_id=?", (int(pending_order_id),)).fetchone()
    if order is None:
        return {"success": False, "error": "Pending order not found."}
    order = db._rowdict(order)
    if order["account_id"] != account_id:
        return {"success": False, "error": "You can only cancel your own order."}
    if order["status"] != "pending":
        return {"success": False, "error": f"Order is no longer pending (status: {order['status']})."}
    now = _now()
    conn.execute(
        "UPDATE pending_orders SET status='cancelled', cancelled_by=?, cancel_reason=?, updated_at=? "
        "WHERE pending_order_id=?",
        (account_id, str(reason or "").strip(), now, int(pending_order_id)))
    _audit(conn, account_id, "student", "cancel_pending_order", pending_order_id, "", reason)
    conn.commit()
    return {"success": True}


def list_pending_for_student(conn, account_id):
    rows = conn.execute(
        "SELECT * FROM pending_orders WHERE account_id=? ORDER BY pending_order_id DESC LIMIT 100",
        (account_id,)).fetchall()
    return [db._rowdict(r) for r in rows]


def approval_queue(conn, account_id):
    acc = db.get_account(conn, account_id)
    if acc is None:
        return []
    group_id = (acc.get("group_id") or "").strip()
    if not group_id:
        return []
    rows = conn.execute(
        """SELECT po.*, a.display_name AS proposer_name
           FROM pending_orders po LEFT JOIN accounts a ON po.account_id = a.account_id
           WHERE po.group_id=? AND po.account_id<>? AND po.status='pending'
             AND NOT EXISTS (SELECT 1 FROM pending_order_votes v
                             WHERE v.pending_order_id = po.pending_order_id AND v.voter_id=?)
           ORDER BY po.pending_order_id DESC""",
        (group_id, account_id, account_id)).fetchall()
    return [db._rowdict(r) for r in rows]


def list_group_orders(conn, group_id, limit=100):
    if not group_id:
        return []
    rows = conn.execute(
        """SELECT po.*, a.display_name AS proposer_name
           FROM pending_orders po LEFT JOIN accounts a ON po.account_id = a.account_id
           WHERE po.group_id=? ORDER BY po.pending_order_id DESC LIMIT ?""",
        (str(group_id), int(limit))).fetchall()
    out = [db._rowdict(r) for r in rows]
    for r in out:
        r["votes"] = get_votes(conn, r["pending_order_id"])
    return out


def list_all_orders(conn, limit=300):
    rows = conn.execute(
        """SELECT po.*, a.display_name AS proposer_name
           FROM pending_orders po LEFT JOIN accounts a ON po.account_id = a.account_id
           ORDER BY po.pending_order_id DESC LIMIT ?""", (int(limit),)).fetchall()
    out = [db._rowdict(r) for r in rows]
    for r in out:
        r["votes"] = get_votes(conn, r["pending_order_id"])
    return out
