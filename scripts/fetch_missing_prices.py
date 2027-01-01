"""Fetch prices for tickers missing from the prices table, one subprocess per ticker
with a hard timeout so a single hung Yahoo request cannot block the whole run.

Usage:
    python scripts/fetch_missing_prices.py [--timeout 30]
"""

import argparse
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import db


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--timeout", type=int, default=30)
    args = ap.parse_args()
    conn = db.get_connection()
    try:
        have = {r[0] for r in conn.execute("SELECT DISTINCT ticker FROM prices").fetchall()}
        allt = [r[0] for r in conn.execute("SELECT ticker FROM assets WHERE active=1 ORDER BY ticker")]
        missing = [t for t in allt if t not in have]
    finally:
        conn.close()
    print(f"Missing tickers ({len(missing)}): {' '.join(missing)}", flush=True)
    script = str(Path(__file__).resolve().parent / "fetch_prices.py")
    ok, failed = [], []
    for i, t in enumerate(missing, 1):
        try:
            proc = subprocess.run([sys.executable, script, "--tickers", t],
                                  capture_output=True, text=True, timeout=args.timeout)
            out = (proc.stdout or "").strip().splitlines()
            tail = out[-1] if out else ""
            if proc.returncode == 0 and "NO DATA" not in (proc.stdout or ""):
                ok.append(t)
                print(f"[{i}/{len(missing)}] {t}: OK", flush=True)
            else:
                failed.append(t)
                print(f"[{i}/{len(missing)}] {t}: FAILED {tail[:160]}", flush=True)
        except subprocess.TimeoutExpired:
            failed.append(t)
            print(f"[{i}/{len(missing)}] {t}: TIMEOUT", flush=True)
    print(f"DONE ok={len(ok)} failed={len(failed)} failed_list={' '.join(failed)}", flush=True)


if __name__ == "__main__":
    main()
