"""Track student login sessions, last login time and total online duration."""

from __future__ import annotations

from datetime import datetime, timezone

import pandas as pd

import db


def _now_str():
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _parse_ts(s):
    if not s:
        return None
    s = str(s).strip()
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S.%f"):
        try:
            return datetime.strptime(s[:19], fmt).replace(tzinfo=timezone.utc)
        except Exception:
            pass
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        return None


def start_session(conn, account_id, user_agent=""):
    now = _now_str()
    sql = ("INSERT INTO login_sessions (account_id, login_at, last_seen_at, logout_at, duration_seconds, user_agent) "
           "VALUES (?,?,?,NULL,0,?)")
    params = (str(account_id), now, now, str(user_agent or "")[:300])
    if getattr(conn, "dialect", "sqlite") == "postgres":
        row = conn.execute(sql + " RETURNING session_id", params).fetchone()
        sid = int(row["session_id"])
    else:
        sid = int(conn.execute(sql, params).lastrowid)
    conn.commit()
    return sid


def touch_session(conn, session_id, min_interval_seconds=15):
    """Update last_seen_at (throttled) and running duration for an active session."""
    if not session_id:
        return
    row = conn.execute(
        "SELECT login_at, last_seen_at, logout_at FROM login_sessions WHERE session_id=?",
        (int(session_id),)).fetchone()
    if row is None or row["logout_at"]:
        return
    login_dt = _parse_ts(row["login_at"])
    last_dt = _parse_ts(row["last_seen_at"])
    now_dt = datetime.now(timezone.utc)
    if login_dt is None:
        login_dt = now_dt
    if last_dt is not None and (now_dt - last_dt).total_seconds() < float(min_interval_seconds):
        return
    duration = max(0.0, (now_dt - login_dt).total_seconds())
    conn.execute(
        "UPDATE login_sessions SET last_seen_at=?, duration_seconds=? WHERE session_id=?",
        (now_dt.strftime("%Y-%m-%d %H:%M:%S"), duration, int(session_id)))
    conn.commit()


def end_session(conn, session_id):
    """Close a session on Logout and store its final duration."""
    if not session_id:
        return
    row = conn.execute(
        "SELECT login_at FROM login_sessions WHERE session_id=?", (int(session_id),)).fetchone()
    if row is None:
        return
    now_dt = datetime.now(timezone.utc)
    login_dt = _parse_ts(row["login_at"]) or now_dt
    duration = max(0.0, (now_dt - login_dt).total_seconds())
    conn.execute(
        "UPDATE login_sessions SET logout_at=?, last_seen_at=?, duration_seconds=? "
        "WHERE session_id=? AND logout_at IS NULL",
        (now_dt.strftime("%Y-%m-%d %H:%M:%S"), now_dt.strftime("%Y-%m-%d %H:%M:%S"),
         duration, int(session_id)))
    conn.commit()


def format_duration(seconds):
    try:
        sec = int(round(float(seconds or 0)))
    except Exception:
        sec = 0
    if sec <= 0:
        return "0m"
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    if h > 0:
        return f"{h}h {m:02d}m"
    if m > 0:
        return f"{m}m {s:02d}s"
    return f"{s}s"


def student_activity_summary(conn, online_window_minutes=5):
    """Return per-student last login, total online seconds, sessions count, online now."""
    students = conn.execute(
        "SELECT account_id, display_name, class_id, group_id FROM accounts "
        "WHERE active=1 AND role='student' ORDER BY account_id").fetchall()
    students = [db._rowdict(r) for r in students]
    sessions = [db._rowdict(r) for r in conn.execute(
        "SELECT * FROM login_sessions ORDER BY session_id").fetchall()]
    by_acc = {}
    for s in sessions:
        by_acc.setdefault(s["account_id"], []).append(s)
    now_dt = datetime.now(timezone.utc)
    rows = []
    for stu in students:
        aid = stu["account_id"]
        ss = by_acc.get(aid, [])
        total_sec = sum(float(x.get("duration_seconds") or 0) for x in ss)
        last_login = None
        online_now = False
        last_login_dt = None
        for x in ss:
            dt = _parse_ts(x.get("login_at"))
            if dt is not None and (last_login_dt is None or dt > last_login_dt):
                last_login_dt = dt
        if ss:
            # latest session by login time / id
            latest = max(ss, key=lambda x: (x.get("login_at") or "", int(x.get("session_id") or 0)))
            last_login = latest.get("login_at")
            last_seen = _parse_ts(latest.get("last_seen_at"))
            if not latest.get("logout_at") and last_seen is not None:
                if (now_dt - last_seen).total_seconds() <= online_window_minutes * 60:
                    online_now = True
        total_sec_display = format_duration(total_sec)
        rows.append({
            "Student ID": aid,
            "Name": stu.get("display_name"),
            "Class": stu.get("class_id") or "-",
            "Group": stu.get("group_id") or "-",
            "Last Login": last_login or "Never",
            "Total Online Time": total_sec_display,
            "Total Online (seconds)": round(total_sec, 1),
            "Sessions": len(ss),
            "Online Now": "Yes" if online_now else "No",
        })
    df = pd.DataFrame(rows)
    if len(df):
        df = df.sort_values("Last Login", ascending=False)
    return df


def recent_sessions(conn, limit=200):
    rows = conn.execute(
        """SELECT s.session_id, s.account_id, a.display_name, s.login_at, s.last_seen_at,
                  s.logout_at, s.duration_seconds
           FROM login_sessions s LEFT JOIN accounts a ON a.account_id = s.account_id
           ORDER BY s.session_id DESC LIMIT ?""", (int(limit),)).fetchall()
    out = []
    for r in rows:
        rd = db._rowdict(r)
        rd["duration"] = format_duration(rd.get("duration_seconds"))
        out.append(rd)
    return out
