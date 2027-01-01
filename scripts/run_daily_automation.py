"""Daily automation runner (Step 6).

Typical daily run after US market close:
    1. (optional) fetch latest prices & T-bill rates
    2. run trading.run_daily_close(date) which processes corporate actions,
       benchmark init, student orders (if provided), virtual-account strategies
       (TA benchmark / AI-Tech expert / Energy expert / AI momentum expert),
       T-bill accrual, margin checks, portfolio snapshots.

Usage:
    python scripts/run_daily_automation.py --fetch
    python scripts/run_daily_automation.py --date 2026-12-24
    python scripts/run_daily_automation.py --date 2026-12-24 --no-virtual
"""

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import db
import trading


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--date", default=None, help="trading date YYYY-MM-DD (default: latest price date)")
    parser.add_argument("--fetch", action="store_true", help="fetch latest prices and T-bill before processing")
    parser.add_argument("--no-virtual", action="store_true", help="skip virtual account strategies")
    parser.add_argument("--no-suggest", action="store_true",
                        help="skip generating the teacher's DeepSeek news-based rebalance suggestion")
    args = parser.parse_args()

    if args.fetch:
        import fetch_prices
        import fetch_tbill
        fetch_prices.fetch_prices()
        fetch_tbill.fetch_tbill()

    conn = db.get_connection()
    try:
        date = args.date
        if not date:
            row = conn.execute("SELECT MAX(date) AS d FROM prices").fetchone()
            date = row["d"]
        if not date:
            raise SystemExit("No price data found; run fetch_prices.py first.")

        res = trading.run_daily_close(conn, date, run_virtual=not args.no_virtual)
        if res.get("skipped"):
            print(f"Date {date}: {res['reason']}")
        else:
            print(f"Daily close complete for {date}")
            print(f"  corporate actions processed: {res['corporate_actions']}")
            print(f"  benchmark initial buys: {len(res['benchmark_init'])}")
            print(f"  student orders: {len(res['orders'])}")
            print(f"  virtual strategies: {list(res.get('virtual_strategies', {}).keys())}")
            print(f"  daily_rf: {res['daily_rf']}")
            print(f"  margin events: {len(res['margin_events'])}")
            print(f"  snapshots: {len(res['snapshots'])}")
        if not args.no_suggest:
            try:
                import llm_ai
                import teacher_advisor
                if llm_ai.deepseek_available():
                    sres = teacher_advisor.generate_daily_suggestion(conn, "T001", force=False)
                    if sres.get("success"):
                        sug = sres["suggestion"]
                        print(f"  teacher suggestion #{sug.get('suggestion_id')}: "
                              f"{'reused existing' if sres.get('reused') else 'generated'} "
                              f"({len(sug.get('items') or [])} trade(s), status={sug.get('status')})")
                    else:
                        print("  teacher suggestion failed:", sres.get("error"))
                else:
                    print("  teacher suggestion skipped: DEEPSEEK_API_KEY not configured")
            except Exception as e:
                print(f"  teacher suggestion error: {type(e).__name__}: {e}")
    finally:
        conn.close()


if __name__ == "__main__":
    main()
