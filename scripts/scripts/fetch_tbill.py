"""Fetch FRED DGS3MO (3-month Treasury bill rate) and store daily_rf in tbill_rates.

daily_rf = (1 + yield_pct / 100) ** (1 / 252) - 1

Usage:
    python scripts/fetch_tbill.py
"""

import io
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pandas as pd
import requests

import config
import db

FRED_URL = "https://fred.stlouisfed.org/graph/fredgraph.csv?id={series}"


def fetch_tbill(start=None):
    start = start or config.DATA_START_DATE
    url = FRED_URL.format(series=config.TBILL_FRED_SERIES)
    last_err = None
    for attempt in range(3):
        try:
            resp = requests.get(url, timeout=60)
            resp.raise_for_status()
            df = pd.read_csv(io.StringIO(resp.text))
            break
        except Exception as e:
            last_err = e
            print(f"FRED fetch attempt {attempt + 1} failed: {e}")
    else:
        raise last_err
    df.columns = [c.strip() for c in df.columns]
    date_col = "observation_date" if "observation_date" in df.columns else df.columns[0]
    val_col = config.TBILL_FRED_SERIES if config.TBILL_FRED_SERIES in df.columns else df.columns[1]
    df = df.rename(columns={date_col: "date", val_col: "yield_pct"})
    df["date"] = pd.to_datetime(df["date"], errors="coerce")
    df["yield_pct"] = pd.to_numeric(df["yield_pct"], errors="coerce")
    df = df.dropna(subset=["date", "yield_pct"])
    if start:
        df = df[df["date"] >= pd.to_datetime(start)]
    df = df.sort_values("date")
    df["daily_rf"] = (1.0 + df["yield_pct"] / 100.0) ** (1.0 / config.TRADING_DAYS_PER_YEAR) - 1.0
    df["date"] = df["date"].dt.strftime("%Y-%m-%d")

    import argparse
    ap = argparse.ArgumentParser() if __name__ == "__main__" else None
    local = False
    if ap is not None:
        ap.add_argument("--local", action="store_true")
        args = ap.parse_args()
        local = args.local
    conn = db.get_connection(config.DB_PATH if local else None)
    try:
        rows = [(str(r["date"])[:10], float(r["yield_pct"]), float(r["daily_rf"])) for _, r in df.iterrows()]
        if getattr(conn, "dialect", "sqlite") == "postgres":
            from psycopg2.extras import execute_values
            cur = conn._conn.cursor()
            execute_values(cur,
                "INSERT INTO tbill_rates (date, yield_pct, daily_rf) VALUES %s "
                "ON CONFLICT (date) DO UPDATE SET yield_pct=EXCLUDED.yield_pct, daily_rf=EXCLUDED.daily_rf",
                rows, page_size=500)
        else:
            conn.executemany(
                "INSERT OR REPLACE INTO tbill_rates (date, yield_pct, daily_rf) VALUES (?,?,?)",
                rows
            )
        conn.commit()
        print(f"FRED {config.TBILL_FRED_SERIES}: {len(rows)} rows inserted")
        if rows:
            print(f"Date range: {rows[0][0]} to {rows[-1][0]}")
            print("Latest:", rows[-1])
        return len(rows)
    finally:
        conn.close()


if __name__ == "__main__":
    fetch_tbill()

