"""Optional Google Drive upload for PDF reports via a Google Apps Script Web App.

Configuration (env vars, Streamlit secrets, or app_settings in the DB):
    - URL:   GOOGLE_DRIVE_UPLOAD_URL  or GAS_URL  or setting 'drive_upload_url'
    - Token: GOOGLE_DRIVE_UPLOAD_TOKEN or GAS_TOKEN or setting 'drive_upload_token'
    - (optional) folder id is not needed for the Apps Script bridge; reports are
      saved under AF5353 Simulation Trading Reports / <Class> / <Account ID> /

Apps Script code is in `google_apps_script_drive_bridge.txt` at the project root.
"""

from __future__ import annotations

import base64
import os
from datetime import datetime, timezone

import requests

import db


def _setting_any(names, setting_key):
    for n in names:
        v = os.environ.get(n)
        if v and str(v).strip():
            return str(v).strip()
    try:
        v = db.get_setting(db.get_connection(), setting_key, "")
        if v and str(v).strip():
            return str(v).strip()
    except Exception:
        pass
    try:
        import streamlit as st
        for n in names:
            v = st.secrets.get(n)
            if v and str(v).strip():
                return str(v).strip()
    except Exception:
        pass
    return ""


def _config(conn):
    url = ""
    for n in ("GOOGLE_DRIVE_UPLOAD_URL", "GAS_URL"):
        v = os.environ.get(n)
        if v and str(v).strip():
            url = str(v).strip()
            break
    if not url:
        url = db.get_setting(conn, "drive_upload_url", "") or ""
    if not url:
        try:
            import streamlit as st
            url = str(st.secrets.get("GOOGLE_DRIVE_UPLOAD_URL") or st.secrets.get("GAS_URL") or "").strip()
        except Exception:
            pass

    token = ""
    for n in ("GOOGLE_DRIVE_UPLOAD_TOKEN", "GAS_TOKEN"):
        v = os.environ.get(n)
        if v and str(v).strip():
            token = str(v).strip()
            break
    if not token:
        token = db.get_setting(conn, "drive_upload_token", "") or ""
    if not token:
        try:
            import streamlit as st
            token = str(st.secrets.get("GOOGLE_DRIVE_UPLOAD_TOKEN") or st.secrets.get("GAS_TOKEN") or "").strip()
        except Exception:
            pass
    return url, token


def is_configured(conn):
    url, token = _config(conn)
    return bool(url and token)


def upload_report(conn, account_id, filename, pdf_bytes):
    """Upload PDF bytes to Google Drive via the Apps Script endpoint; record in report_files."""
    url, token = _config(conn)
    if not url or not token:
        return {"success": False, "error": "Google Drive upload is not configured yet."}
    acc = db.get_account(conn, account_id) or {}
    payload = {
        "action": "upload_report",
        "token": token,
        "filename": filename,
        "mimeType": "application/pdf",
        "data_b64": base64.b64encode(pdf_bytes).decode("ascii"),
        "account_id": account_id,
        "class_id": acc.get("class_id") or "",
    }
    try:
        r = requests.post(url, json=payload, timeout=90, allow_redirects=True,
                          headers={"Content-Type": "application/json"})
        if r.status_code != 200:
            return {"success": False, "error": f"Upload endpoint returned HTTP {r.status_code}: {r.text[:200]}"}
        try:
            data = r.json()
        except Exception:
            return {"success": False, "error": f"Upload endpoint returned non-JSON: {r.text[:200]}"}
        if not data.get("ok"):
            return {"success": False, "error": str(data.get("error") or "unknown error")}
        file_id = data.get("file_id") or ""
        file_url = data.get("file_url") or (f"https://drive.google.com/file/d/{file_id}/view" if file_id else "")
        conn.execute(
            """INSERT INTO report_files
               (account_id, report_type, generated_at, file_id, file_url, note)
               VALUES (?,?,?,?,?,?)""",
            (account_id, "performance_pdf",
             datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
             file_id, file_url, filename),
        )
        conn.commit()
        report_id = None
        try:
            row = conn.execute(
                "SELECT report_id FROM report_files WHERE account_id=? ORDER BY report_id DESC LIMIT 1",
                (account_id,)).fetchone()
            report_id = row[0] if row else None
        except Exception:
            pass
        return {"success": True, "report_id": report_id, "file_id": file_id, "file_url": file_url}
    except Exception as e:
        return {"success": False, "error": f"{type(e).__name__}: {e}"}
