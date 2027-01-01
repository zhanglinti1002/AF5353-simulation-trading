"""Import student accounts from a CSV file into the database.

CSV columns:
    account_id,display_name,email,initial_cash,password   (optional: class_id,group_id)

Example:
    account_id,display_name,email,initial_cash,password,class_id,group_id
    S101,Chan Tai Man,chan.tm@connect.polyu.hk,100000,PolyU2026!,Class A,
    S102,Lee Siu Ming,lee.sm@connect.polyu.hk,100000,,Class A,Group 1

If password is blank/missing, config.DEFAULT_PASSWORD is used.
Existing account_ids are skipped (not overwritten).

Usage:
    python scripts/import_students.py data/students_template.csv
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pandas as pd

import config
import db
import init_db


def import_students(conn, csv_path):
    df = pd.read_csv(csv_path)
    required = {"account_id", "display_name", "email"}
    if not required.issubset(set(df.columns)):
        raise ValueError(f"CSV must contain columns: {sorted(required)}")

    added, skipped = [], []
    for _, r in df.iterrows():
        acc_id = str(r["account_id"]).strip()
        if not acc_id:
            continue
        exists = conn.execute("SELECT 1 FROM accounts WHERE account_id=?", (acc_id,)).fetchone()
        if exists:
            skipped.append(acc_id)
            continue
        cash = float(r.get("initial_cash", config.INITIAL_CASH) if pd.notna(r.get("initial_cash", None)) else config.INITIAL_CASH)
        pw = config.DEFAULT_PASSWORD
        if "password" in df.columns and pd.notna(r.get("password")) and str(r.get("password")).strip():
            pw = str(r.get("password")).strip()
        def opt(col):
            if col not in df.columns:
                return None
            v = r.get(col)
            if v is None or (isinstance(v, float) and pd.isna(v)):
                return None
            s = str(v).strip()
            return s or None
        conn.execute(
            """INSERT INTO accounts
               (account_id, display_name, email, password_hash, role, account_type,
                initial_cash, cash, can_trade, active, class_id, group_id)
               VALUES (?,?,?,?,?,?,?,?,?,1,?,?)""",
            (acc_id, r["display_name"], r["email"], init_db.hash_password(pw),
             "student", "student", cash, cash, 1,
             opt("class_id"), opt("group_id")),
        )
        added.append(acc_id)
    conn.commit()
    # Give newly imported students the standard all-Cash/T-bill backfill history
    # (2025-01-02 through the latest available price date), unless they already have snapshots.
    if added:
        try:
            import replay_engine
        except Exception:
            try:
                from scripts import replay_engine
            except Exception:
                replay_engine = None
        if replay_engine is not None:
            for acc_id in added:
                try:
                    has = conn.execute(
                        "SELECT COUNT(*) FROM portfolio_daily WHERE account_id=?", (acc_id,)).fetchone()[0]
                    if not has:
                        replay_engine.replay_account_history(conn, acc_id)
                except Exception as e:
                    print(f"Warning: history backfill for {acc_id} skipped: {e}")
    return {"added": added, "skipped": skipped}


if __name__ == "__main__":
    if len(sys.argv) < 2:
        raise SystemExit("Usage: python scripts/import_students.py <students.csv>")
    conn = db.get_connection()
    try:
        res = import_students(conn, sys.argv[1])
        print(f"Added {len(res['added'])} students: {res['added']}")
        if res["skipped"]:
            print(f"Skipped existing {len(res['skipped'])}: {res['skipped']}")
    finally:
        conn.close()
