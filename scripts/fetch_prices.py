"""Fetch daily closing prices and corporate actions (splits, dividends) for all
active assets in the database and store them in `prices` and `corporate_actions`.

Usage:
    python scripts/fetch_prices.py
    python scripts/fetch_prices.py --start 2024-01-01 --end 2025-12-31
"""

import argparse
import sys
import time
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pandas as pd
import yfinance as yf

import config
import db


def fetch_prices(start=None, end=None, tickers=None):
    start = start or config.DATA_START_DATE
    end = end or config.DATA_END_DATE
    conn = db.get_connection()
    try:
        if tickers is None:
            tickers = [r["ticker"] for r in conn.execute(
                "SELECT ticker FROM assets WHERE active = 1 ORDER BY ticker"
            ).fetchall()]

        total_prices = 0
        total_splits = 0
        total_divs = 0
        failed = []

        for i, ticker in enumerate(tickers, 1):
            try:
                t = yf.Ticker(ticker)
                kwargs = dict(auto_adjust=False, actions=True, timeout=15)
                if start:
                    kwargs["start"] = str(start)
                if end:
                    kwargs["end"] = str(end)
                hist = t.history(**kwargs)
                if hist is None or hist.empty:
                    failed.append(ticker)
                    print(f"[{i}/{len(tickers)}] {ticker}: NO DATA")
                    continue

                hist = hist.dropna(subset=["Close"]).copy()
                hist.index = pd.to_datetime(hist.index).tz_localize(None).normalize()

                price_rows = []
                for dt, row in hist.iterrows():
                    adj = row.get("Adj Close")
                    if pd.isna(adj):
                        adj = row["Close"]
                    o = row.get("Open")
                    h = row.get("High")
                    l = row.get("Low")
                    v = row.get("Volume")
                    price_rows.append((ticker, dt.strftime("%Y-%m-%d"),
                                       float(o) if pd.notna(o) else float(row["Close"]),
                                       float(h) if pd.notna(h) else float(row["Close"]),
                                       float(l) if pd.notna(l) else float(row["Close"]),
                                       float(row["Close"]), float(adj),
                                       float(v) if pd.notna(v) else None))
                db.bulk_upsert_prices(conn, price_rows)
                total_prices += len(price_rows)

                # corporate actions
                if "Stock Splits" in hist.columns:
                    splits = hist[hist["Stock Splits"] > 0]
                    for dt, row in splits.iterrows():
                        conn.execute(
                            "INSERT OR REPLACE INTO corporate_actions (ticker, date, action_type, value) VALUES (?,?,?,?)",
                            (ticker, dt.strftime("%Y-%m-%d"), "split", float(row["Stock Splits"]))
                        )
                        total_splits += 1

                if "Dividends" in hist.columns:
                    divs = hist[hist["Dividends"] > 0]
                    for dt, row in divs.iterrows():
                        conn.execute(
                            "INSERT OR REPLACE INTO corporate_actions (ticker, date, action_type, value) VALUES (?,?,?,?)",
                            (ticker, dt.strftime("%Y-%m-%d"), "dividend", float(row["Dividends"]))
                        )
                        total_divs += 1

                conn.commit()
                print(f"[{i}/{len(tickers)}] {ticker}: {len(price_rows)} price rows, "
                      f"{len(splits)} splits, {len(divs)} dividends")
            except Exception as e:
                conn.rollback()
                failed.append(ticker)
                print(f"[{i}/{len(tickers)}] {ticker}: ERROR {type(e).__name__}: {e}")
            time.sleep(0.1)

        print("\nDONE")
        print(f"Tickers processed: {len(tickers) - len(failed)}/{len(tickers)} | "
              f"price rows: {total_prices:,} | splits: {total_splits} | dividends: {total_divs}")
        if failed:
            print("Failed tickers:", failed)
        return {"prices": total_prices, "splits": total_splits,
                "dividends": total_divs, "failed": failed}
    finally:
        conn.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--start", default=None)
    parser.add_argument("--end", default=None)
    parser.add_argument("--tickers", nargs="*", default=None)
    args = parser.parse_args()
    fetch_prices(start=args.start, end=args.end, tickers=args.tickers)
