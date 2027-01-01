"""Load test: 100 students place orders simultaneously on an isolated Neon database.

Creates a temporary database `af5353_loadtest` in the Neon project, seeds 100 test
accounts + minimal assets/prices, runs 100 concurrent BUY orders (one new
Postgres connection per student, mimicking Streamlit sessions), reports results,
then drops the temporary database. The main `neondb` database is NOT modified.
"""

import sys
import time
import statistics
import urllib.parse
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import psycopg2
import config
import db
import trading

TEST_DB = "af5353_loadtest"
N_ACCOUNTS = 100
TRADE_DATE = "2026-12-24"


def replace_db(url, dbname):
    p = urllib.parse.urlsplit(url)
    return urllib.parse.urlunsplit((p.scheme, p.netloc, "/" + dbname, p.query, p.fragment))


def main():
    url = db._get_database_url()
    if not url:
        raise SystemExit("No DATABASE_URL found")
    admin_url = replace_db(url, "neondb")
    test_url = replace_db(url, TEST_DB)

    # create fresh test database
    admin = psycopg2.connect(admin_url)
    admin.autocommit = True
    cur = admin.cursor()
    cur.execute(f"DROP DATABASE IF EXISTS {TEST_DB} WITH (FORCE)")
    cur.execute(f"CREATE DATABASE {TEST_DB}")
    cur.close()
    admin.close()
    print(f"Created temporary database {TEST_DB}")

    conn = db.PostgresConnection(test_url)
    db.create_schema(conn, drop=False)
    # minimal assets/prices
    for ticker, allow_long, allow_short in [("AAPL", 1, 0), ("IVV", 1, 1), ("TSLA", 1, 0)]:
        conn.execute(
            "INSERT INTO assets (ticker,name,asset_type,allow_long,allow_short) VALUES (?,?,?,?,?)",
            (ticker, ticker, "stock", allow_long, allow_short),
        )
        conn.execute(
            "INSERT INTO prices (ticker,date,close,adj_close) VALUES (?,?,?,?)",
            (ticker, TRADE_DATE, 100.0, 100.0),
        )
    for i in range(1, N_ACCOUNTS + 1):
        acc_id = f"LT{i:03d}"
        conn.execute(
            """INSERT INTO accounts
               (account_id, display_name, email, password_hash, role, account_type,
                initial_cash, cash, can_trade, active)
               VALUES (?,?,?,?,?,?,?,?,?,1)""",
            (acc_id, acc_id, f"{acc_id}@loadtest.local", "x", "student", "student",
             100000.0, 100000.0, 1),
        )
    conn.commit()
    conn.close()
    print(f"Seeded {N_ACCOUNTS} accounts, 3 assets/prices")

    def worker(i):
        acc_id = f"LT{i:03d}"
        t0 = time.perf_counter()
        try:
            c = db.PostgresConnection(test_url)
            res = trading.execute_order(c, acc_id, "AAPL", "BUY", 10, TRADE_DATE)
            c.close()
            dur = time.perf_counter() - t0
            return {"i": i, "success": bool(res.get("success")),
                    "reason": res.get("reject_reason"), "dur": dur, "exc": None}
        except Exception as e:
            dur = time.perf_counter() - t0
            return {"i": i, "success": False, "reason": None, "dur": dur,
                    "exc": f"{type(e).__name__}: {e}"}

    t_start = time.perf_counter()
    results = []
    with ThreadPoolExecutor(max_workers=N_ACCOUNTS) as ex:
        futs = [ex.submit(worker, i) for i in range(1, N_ACCOUNTS + 1)]
        for f in as_completed(futs):
            results.append(f.result())
    total = time.perf_counter() - t_start

    ok = [r for r in results if r["success"]]
    fail = [r for r in results if not r["success"]]
    durs = sorted(r["dur"] for r in results)
    p95 = durs[int(0.95 * len(durs)) - 1] if durs else 0
    print("\n=== LOAD TEST RESULT ===")
    print(f"Accounts/orders: {N_ACCOUNTS} | total wall time: {total:.2f}s")
    print(f"Success: {len(ok)} | Failed: {len(fail)}")
    if durs:
        print(f"Latency: avg {statistics.mean(durs):.3f}s | median {statistics.median(durs):.3f}s | "
              f"p95 {p95:.3f}s | max {max(durs):.3f}s")
    if fail:
        print("Failures:")
        for r in fail[:20]:
            print(f"  account LT{r['i']:03d}: exc={r['exc']} reason={r['reason']}")

    # verify DB state
    conn = db.PostgresConnection(test_url)
    n_trades = conn.execute("SELECT COUNT(*) FROM trades WHERE side='BUY'").fetchone()[0]
    n_pos = conn.execute("SELECT COUNT(*) FROM positions_long WHERE ticker='AAPL'").fetchone()[0]
    cash_min = conn.execute("SELECT MIN(cash) AS m FROM accounts").fetchone()["m"]
    cash_max = conn.execute("SELECT MAX(cash) AS m FROM accounts").fetchone()["m"]
    print(f"DB check: trades={n_trades}, positions={n_pos}, cash range={cash_min:.2f}..{cash_max:.2f}")
    # also test 100 concurrent reads (dashboard style)
    def read_worker(i):
        t0 = time.perf_counter()
        try:
            c = db.PostgresConnection(test_url)
            c.execute("SELECT * FROM accounts WHERE account_id=?", (f"LT{i:03d}",)).fetchone()
            c.execute("SELECT * FROM positions_long WHERE account_id=?", (f"LT{i:03d}",)).fetchall()
            c.close()
            return time.perf_counter() - t0, None
        except Exception as e:
            return time.perf_counter() - t0, f"{type(e).__name__}: {e}"
    rt = []
    with ThreadPoolExecutor(max_workers=N_ACCOUNTS) as ex:
        for d, err in ex.map(read_worker, range(1, N_ACCOUNTS + 1)):
            rt.append((d, err))
    ok_reads = [d for d, e in rt if e is None]
    print(f"Concurrent reads (100): success {len(ok_reads)}, failed {len(rt)-len(ok_reads)}")
    conn.close()

    # cleanup: drop temp database
    admin = psycopg2.connect(admin_url)
    admin.autocommit = True
    cur = admin.cursor()
    cur.execute(f"DROP DATABASE IF EXISTS {TEST_DB} WITH (FORCE)")
    cur.close()
    admin.close()
    print(f"Dropped temporary database {TEST_DB} (main neondb untouched)")


if __name__ == "__main__":
    main()
