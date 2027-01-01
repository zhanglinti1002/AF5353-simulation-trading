"""Student <-> TA <-> Teacher messaging and trade-void workflow.

Statuses:
  sent_to_ta -> forwarded -> approved / rejected -> completed (after TA voids trade)
"""

from __future__ import annotations

from datetime import datetime, timezone

import db
import replay_engine


def _now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _audit(conn, actor_id, actor_role, action, target_id, details="", note=""):
    conn.execute(
        "INSERT INTO audit_log (actor_id, actor_role, action, target_id, details, note, created_at) "
        "VALUES (?,?,?,?,?,?,?)",
        (str(actor_id), str(actor_role), action, str(target_id), str(details), str(note), _now()))


def _add_msg(conn, request_id, sender_id, sender_role, note):
    conn.execute(
        "INSERT INTO request_messages (request_id, sender_id, sender_role, note, created_at) VALUES (?,?,?,?,?)",
        (int(request_id), str(sender_id), str(sender_role), str(note or ""), _now()))


def send_request(conn, student_id, request_type="message", trade_id=None, subject="", note=""):
    if not str(note or "").strip():
        return {"success": False, "error": "Please write a note explaining the request/message."}
    if request_type == "void_trade":
        if not trade_id:
            return {"success": False, "error": "Please select a trade to void."}
        tr = conn.execute(
            "SELECT trade_id, account_id, voided FROM trades WHERE trade_id=?", (int(trade_id),)).fetchone()
        if tr is None:
            return {"success": False, "error": "Trade not found."}
        if tr["account_id"] != student_id:
            return {"success": False, "error": "You can only request voiding your own trade."}
        if int(tr["voided"] or 0) == 1:
            return {"success": False, "error": "This trade is already voided."}
    now = _now()
    sql = """INSERT INTO student_requests
           (student_id, request_type, trade_id, subject, student_note, status, created_at, updated_at)
           VALUES (?,?,?,?,?,?,?,?)"""
    params = (student_id, request_type, int(trade_id) if trade_id else None, str(subject or ""),
              str(note).strip(), "sent_to_ta", now, now)
    if getattr(conn, "dialect", "sqlite") == "postgres":
        row = conn.execute(sql + " RETURNING request_id", params).fetchone()
        rid = row["request_id"] if row else None
    else:
        rid = conn.execute(sql, params).lastrowid
    _add_msg(conn, rid, student_id, "student", str(note).strip())
    _audit(conn, student_id, "student", "send_request", rid, f"type={request_type}; trade_id={trade_id}", note)
    conn.commit()
    return {"success": True, "request_id": rid}


def add_note(conn, request_id, sender_id, sender_role, note):
    req = conn.execute("SELECT * FROM student_requests WHERE request_id=?", (int(request_id),)).fetchone()
    if req is None:
        return {"success": False, "error": "Request not found."}
    _add_msg(conn, request_id, sender_id, sender_role, note)
    conn.execute("UPDATE student_requests SET updated_at=? WHERE request_id=?", (_now(), int(request_id)))
    _audit(conn, sender_id, sender_role, "add_note", request_id, "", note)
    conn.commit()
    return {"success": True}


def ta_forward(conn, request_id, ta_id, note=""):
    req = conn.execute("SELECT * FROM student_requests WHERE request_id=?", (int(request_id),)).fetchone()
    if req is None:
        return {"success": False, "error": "Request not found."}
    if req["status"] != "sent_to_ta":
        return {"success": False, "error": f"Request status is {req['status']}; only sent_to_ta can be forwarded."}
    now = _now()
    conn.execute(
        "UPDATE student_requests SET status='forwarded', ta_id=?, ta_note=?, updated_at=? WHERE request_id=?",
        (ta_id, note, now, int(request_id)))
    if note:
        _add_msg(conn, request_id, ta_id, "ta", f"TA note (forwarded to teacher): {note}")
    _audit(conn, ta_id, "ta", "forward_to_teacher", request_id, f"student={req['student_id']}", note)
    conn.commit()
    return {"success": True}


def teacher_review(conn, request_id, teacher_id, decision, note=""):
    req = conn.execute("SELECT * FROM student_requests WHERE request_id=?", (int(request_id),)).fetchone()
    if req is None:
        return {"success": False, "error": "Request not found."}
    if req["status"] != "forwarded":
        return {"success": False, "error": f"Request status is {req['status']}; only forwarded requests can be reviewed."}
    decision = str(decision).lower()
    if decision not in ("approve", "reject"):
        return {"success": False, "error": "Decision must be approve or reject."}
    status = "approved" if decision == "approve" else "rejected"
    now = _now()
    conn.execute(
        "UPDATE student_requests SET status=?, teacher_id=?, teacher_note=?, updated_at=? WHERE request_id=?",
        (status, teacher_id, note, now, int(request_id)))
    _add_msg(conn, request_id, teacher_id, "teacher",
             f"Teacher {status}: {note}" if note else f"Teacher {status}.")
    _audit(conn, teacher_id, "admin", f"teacher_{decision}", request_id,
           f"student={req['student_id']}; trade_id={req['trade_id']}", note)
    conn.commit()
    return {"success": True}


def void_trade(conn, trade_id, actor_id, actor_role="ta", note=""):
    tr = conn.execute("SELECT * FROM trades WHERE trade_id=?", (int(trade_id),)).fetchone()
    if tr is None:
        return {"success": False, "error": "Trade not found."}
    tr = db._rowdict(tr)
    if int(tr.get("voided") or 0) == 1:
        return {"success": False, "error": "Trade is already voided."}
    acc = db.get_account(conn, tr["account_id"])
    if acc is None:
        return {"success": False, "error": "Account not found."}
    role = acc.get("role")
    if role not in ("student", "test_student", "admin", "teacher"):
        return {"success": False, "error": "Only student / test_student / teacher trades can be voided."}
    if role in ("admin", "teacher"):
        if actor_role not in ("admin", "teacher") or str(actor_id) != str(tr["account_id"]):
            return {"success": False, "error": "Teachers can only void their own trades."}
    conn.execute(
        "UPDATE trades SET voided=1, voided_at=?, voided_by=?, void_note=? WHERE trade_id=?",
        (_now(), str(actor_id), str(note or ""), int(trade_id)))
    conn.commit()
    try:
        res = replay_engine.replay_account_history(conn, tr["account_id"])
    except Exception as e:
        conn.rollback()
        return {"success": False, "error": f"Void failed while rebuilding account: {type(e).__name__}: {e}"}
    _audit(conn, actor_id, actor_role, "void_trade", tr["account_id"],
           f"trade_id={trade_id}; side={tr['side']}; ticker={tr['ticker']}; qty={tr['quantity']}", note)
    conn.commit()
    return {"success": True, "rebuild": res}


def self_void_trade(conn, trade_id, actor_id, note=""):
    """Teacher / TEST001 self-service: void own trade (as if never happened)."""
    note = str(note or "").strip()
    if not note:
        return {"success": False, "error": "Please write a reason/note before voiding a trade."}
    tr = conn.execute("SELECT account_id FROM trades WHERE trade_id=?", (int(trade_id),)).fetchone()
    if tr is None:
        return {"success": False, "error": "Trade not found."}
    if str(tr["account_id"]) != str(actor_id):
        return {"success": False, "error": "You can only void your own trades."}
    acc = db.get_account(conn, actor_id)
    if acc is None or acc.get("role") not in ("test_student", "admin", "teacher"):
        return {"success": False, "error": "Self-service void is only available to teacher and TEST001 accounts."}
    return void_trade(conn, trade_id, actor_id, actor_role=acc.get("role"), note=note)


def ta_complete_void(conn, request_id, ta_id, note=""):
    req = conn.execute("SELECT * FROM student_requests WHERE request_id=?", (int(request_id),)).fetchone()
    if req is None:
        return {"success": False, "error": "Request not found."}
    req = db._rowdict(req)
    if req["status"] != "approved":
        return {"success": False, "error": f"Request status is {req['status']}; teacher approval is required first."}
    if req["request_type"] != "void_trade" or not req["trade_id"]:
        return {"success": False, "error": "This request is not a trade-void request."}
    if not str(note or "").strip():
        return {"success": False, "error": "TA action note is required."}
    res = void_trade(conn, int(req["trade_id"]), ta_id, actor_role="ta", note=note)
    if not res.get("success"):
        return res
    now = _now()
    conn.execute(
        "UPDATE student_requests SET status='completed', ta_id=?, ta_action_note=?, updated_at=? WHERE request_id=?",
        (ta_id, note, now, int(request_id)))
    _add_msg(conn, request_id, ta_id, "ta", f"Trade voided by TA: {note}")
    _audit(conn, ta_id, "ta", "complete_void_request", request_id,
           f"trade_id={req['trade_id']}; student={req['student_id']}", note)
    conn.commit()
    return {"success": True, "rebuild": res.get("rebuild")}


def list_requests(conn, student_id=None, statuses=None):
    sql = """SELECT r.*, a.display_name AS student_name FROM student_requests r
             LEFT JOIN accounts a ON a.account_id = r.student_id WHERE 1=1"""
    params = []
    if student_id:
        sql += " AND r.student_id=?"
        params.append(student_id)
    if statuses:
        ph = ",".join(["?"] * len(statuses))
        sql += f" AND r.status IN ({ph})"
        params.extend(list(statuses))
    sql += " ORDER BY r.request_id DESC"
    return [db._rowdict(r) for r in conn.execute(sql, params).fetchall()]


def get_messages(conn, request_id):
    rows = conn.execute(
        "SELECT * FROM request_messages WHERE request_id=? ORDER BY msg_id", (int(request_id),)).fetchall()
    return [db._rowdict(r) for r in rows]


def get_student_trades(conn, student_id):
    rows = conn.execute(
        "SELECT t.*, a.name AS asset_name FROM trades t LEFT JOIN assets a ON a.ticker=t.ticker "
        "WHERE t.account_id=? AND COALESCE(t.voided,0)=0 ORDER BY t.trade_id DESC",
        (student_id,)).fetchall()
    return [db._rowdict(r) for r in rows]
