"""Fast direct Yahoo Finance chart-API price fetcher (requests only, no yfinance).

Fetches daily close/adj_close and dividends/splits for tickers missing from the
prices table (or explicit tickers). Includes hard HTTP timeouts, so it will not
hang like a slow yfinance call.

Usage:
    python scripts/fetch_prices_direct.py
    python scripts/fetch_prices_direct.py --tickers SGOV SHV SPY
"""

import argparse
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import requests

import config
import db

CHART_URL = "https://query1.finance.yahoo.com/v8/finance/chart/{ticker}"
HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AF5353Simulation/1.0"}


def _period1(start):
    dt = datetime.strptime(str(start), "%Y-%m-%d").replace(tzinfo=timezone.utc)
    return int(dt.timestamp())


def fetch_one(conn, ticker, start=None, end=None, timeout=12):
    ticker = ticker.upper()
    p1 = _period1(start or config.DATA_START_DATE)
    if end:
        p2 = int(datetime.strptime(str(end), "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp()) + 86400
    else:
        p2 = int(datetime.now(timezone.utc).timestamp()) + 86400
    params = {"period1": p1, "period2": p2, "interval": "1d",
              "events": "div,split", "includeAdjustedClose": "true"}
    r = requests.get(CHART_URL.format(ticker=ticker), params=params,
                     headers=HEADERS, timeout=timeout)
    if r.status_code != 200:
        raise RuntimeError(f"HTTP {r.status_code}")
    js = r.json()
    chart = js.get("chart") or {}
    if chart.get("error"):
        raise RuntimeError(str(chart.get("error")))
    results = chart.get("result") or []
    if not results:
        raise RuntimeError("no result")
    res = results[0]
    ts = res.get("timestamp") or []
    if not ts:
        raise RuntimeError("no timestamps")
    ind = res.get("indicators") or {}
    quotes = (ind.get("quote") or [{}])[0]
    closes = quotes.get("close") or []
    opens = quotes.get("open") or []
    highs = quotes.get("high") or []
    lows = quotes.get("low") or []
    vols = quotes.get("volume") or []
    adj_list = ((ind.get("adjclose") or [{}])[0]).get("adjclose") or closes
    rows = []
    for i, t in enumerate(ts):
        c = closes[i] if i < len(closes) else None
        if c is None:
            continue
        a = adj_list[i] if i < len(adj_list) and adj_list[i] is not None else c
        o = opens[i] if i < len(opens) and opens[i] is not None else c
        h = highs[i] if i < len(highs) and highs[i] is not None else c
        l = lows[i] if i < len(lows) and lows[i] is not None else c
        v = vols[i] if i < len(vols) and vols[i] is not None else None
        d = datetime.fromtimestamp(int(t), tz=timezone.utc).strftime("%Y-%m-%d")
        rows.append((ticker, d, float(o), float(h), float(l), float(c), float(a),
                     float(v) if v is not None else None))
    if not rows:
        raise RuntimeError("no rows")
    db.bulk_upsert_prices(conn, rows)

    n_div = n_split = 0
    events = res.get("events") or {}
    for _, ev in (events.get("dividends") or {}).items():
        try:
            d = datetime.fromtimestamp(int(ev["date"]), tz=timezone.utc).strftime("%Y-%m-%d")
            amt = float(ev["amount"])
            if amt > 0:
                conn.execute("INSERT OR IGNORE INTO corporate_actions (ticker, date, action_type, value) VALUES (?,?,?,?)",
                             (ticker, d, "dividend", amt))
                n_div += 1
        except Exception:
            pass
    for _, ev in (events.get("splits") or {}).items():
        try:
            d = datetime.fromtimestamp(int(ev["date"]), tz=timezone.utc).strftime("%Y-%m-%d")
            ratio = ev.get("splitRatio")
            if not ratio and ev.get("numerator") and ev.get("denominator"):
                ratio = float(ev["numerator"]) / float(ev["denominator"])
            if ratio:
                conn.execute("INSERT OR IGNORE INTO corporate_actions (ticker, date, action_type, value) VALUES (?,?,?,?)",
                             (ticker, d, "split", float(ratio)))
                n_split += 1
        except Exception:
            pass
    conn.commit()
    return {"ticker": ticker, "rows": len(rows), "dividends": n_div, "splits": n_split}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--tickers", nargs="*", default=None)
    ap.add_argument("--timeout", type=int, default=12)
    ap.add_argument("--local", action="store_true", help="explicitly use the local SQLite file data/simulation.db")
    ap.add_argument("--all", action="store_true", help="refresh all active assets (including OHLCV)")
    args = ap.parse_args()
    conn = db.get_connection(config.DB_PATH if args.local else None)
    try:
        if args.tickers:
            tickers = [t.upper() for t in args.tickers]
        elif args.all:
            tickers = [r[0] for r in conn.execute("SELECT ticker FROM assets WHERE active=1 ORDER BY ticker")]
        else:
            have = {r[0] for r in conn.execute(
                "SELECT ticker FROM prices WHERE open IS NOT NULL GROUP BY ticker").fetchall()}
            allt = [r[0] for r in conn.execute("SELECT ticker FROM assets WHERE active=1 ORDER BY ticker")]
            tickers = [t for t in allt if t not in have]
        print(f"Fetching {len(tickers)} tickers...", flush=True)
        ok, failed = [], []
        for i, t in enumerate(tickers, 1):
            try:
                res = fetch_one(conn, t, timeout=args.timeout)
                ok.append(t)
                print(f"[{i}/{len(tickers)}] {t}: {res['rows']} rows, {res['dividends']} div, {res['splits']} split", flush=True)
            except Exception as e:
                failed.append(t)
                try:
                    conn.rollback()
                except Exception:
                    pass
                print(f"[{i}/{len(tickers)}] {t}: FAILED {type(e).__name__}: {str(e)[:100]}", flush=True)
            time.sleep(0.1)
        print(f"DONE ok={len(ok)} failed={len(failed)} failed_list={' '.join(failed)}", flush=True)
    finally:
        conn.close()


if __name__ == "__main__":
    main()
