# Conversation Log — AF5353 Simulation Trading Platform (2027-01-02 continuation)

Project folder: `C:\Users\lintzhang\Documents\AF5353 Simulation Trading`  
GitHub repository: `https://github.com/zhanglinti1002/AF5353-simulation-trading`  
Deployed app: `https://af5353-simulation-trading.streamlit.app`  
Database: Neon PostgreSQL for cloud, local SQLite copy at `data/simulation.db`  
Secrets are stored in `.env.local` (local), Streamlit Cloud Secrets, and GitHub Actions secrets. They are **not** in the GitHub repo or this log.

This log continues `Conversation_Log_AF5353_Simulation_Trading_2027-01-01.md` and covers the later work in the same session.

---

## 1. Group Trading Approval Mode

### User requirements
- Teacher/admin has a **Start Group Trading** button.
- Only after pressing it, students are split into groups and every order from every group member must be approved by other group members before taking effect.
- Approval requires a majority of the other group members.
- Execution price is the **price at order submission**, regardless of when approval happens.
- Pressing Start Group Trading sets the **group phase start date = that day**.
- Groups must have at least 2 students; no single-member groups.
- Students can cancel pending orders; rejection must include a reason.
- Teacher should be able to generate reports for all students and groups.
- Teacher report PDF should cover all students and groups.
- Rules clarified: majority = strict majority of other members, `floor((N-1)/2)+1`; e.g. group of 2 needs 1 approval, 3 needs 2, 4 needs 2, 5 needs 3. Proposer cannot vote on own order; outside-group students cannot vote.

### Implemented
- New tables: `pending_orders`, `pending_order_votes` (migrated Neon + local).
- New module: `scripts/group_trading.py`
  - `is_active` reads `app_settings['group_trading_active']`.
  - `start_group_trading(conn, actor_id)` sets `group_phase_start_date = today` and `group_trading_active = '1'`, returns warnings for missing/singleton groups.
  - `stop_group_trading` turns approval mode off and keeps group phase date.
  - `submit_pending_order` validates log (min chars), whitelist, long/short flags, cash/holdings/margin at submission; freezes execution price from latest close + spread + temporary impact; stores price, reference price, spread/impact/slippage, required approvals, eligible voters.
  - `cast_vote`: validates same group, not self, one vote per member, reject requires note; computes approvals/rejections; executes when majority reached; rejects when majority impossible or all voted without majority.
  - Approved orders execute via `trading.execute_order(..., execution_price=<frozen>)` at frozen price on execution date; updates pending order status/exec trade/date; snapshot updated if exists.
  - If execution fails (e.g. insufficient cash changed since submission), order marked `failed` with reason.
  - `cancel_pending_order` only owner, pending only.
  - `list_pending_for_student`, `approval_queue`, `list_group_orders`, `list_all_orders`.
  - All actions audited in `audit_log`.
- Student UI:
  - **Trade** page shows active banner when group trading is on; submit button becomes **Submit order for group approval**; orders become pending, not executed; `My Group Orders` list shows votes/status and allows cancel.
  - New **Group Approvals** page: queue of other members' pending orders; Approve / Reject with note (reject requires reason); all group orders and vote history.
  - Only role `student` uses group approval; `TEST001` / virtual experts / benchmark / admin unaffected.
- Admin UI:
  - Top of **Admin** page has **Group Trading Control**: status, phase date, **Start Group Trading**, **Stop Group Trading**, warnings for missing/singleton groups.
  - New Admin tabs **Group Trading** (all pending/history orders + votes + reasons) and **All Reports**.
- Teacher report PDF:
  - `report_pdf.generate_class_group_report_pdf(conn)` produces combined PDF:
    1. Executive summary + class performance summary
    2. Group performance summary
    3. All students performance ranking (paginated)
    4. Methodology & disclosures
  - Admin → All Reports → **Generate All Students & Groups PDF Report** → download.
  - Individual account PDF reports remain under Admin → Student Portfolio.
- Tests: `tests/test_group_trading.py` added (frozen price after price changes, majority approvals, group of 2, rejection reason requirement, cancel, report PDF, start/stop). Passed.

---

## 2. Student Login Time & Total Online Duration

- New table: `login_sessions` (`session_id`, `account_id`, `login_at`, `last_seen_at`, `logout_at`, `duration_seconds`, `user_agent`).
- New module: `scripts/activity_tracking.py`
  - `start_session` on student login.
  - `touch_session` on app rerun with 15-second throttle; updates `last_seen_at` and duration.
  - `end_session` on Logout; sets `logout_at` and final duration.
  - `student_activity_summary`: per student Last Login, Total Online Time, Sessions, Online Now (active in last 5 minutes and no logout).
  - `recent_sessions` for detail table.
- App:
  - Login creates student session and stores `_login_session_id` in session state.
  - Logout ends session.
  - Admin new tab **Login Activity**: summary table + CSV download + recent 200 sessions.
  - Admin **Accounts** table also merges Last Login, Total Online Time, Online Now.
- Online time = sum of session durations; if browser closes without logout, duration reflects last activity/last_seen_at.

---

## 3. News UI: 3-Column Cards + Google AI Search Links

- User clarified: wants **3-column news cards**; clicking news should open a **free Google AI search page** (not Gemini API/app, not the original article link).
- `render_news` changed to render cards in rows of 3 via `st.columns(3)`.
- News card title links to Google AI Mode search:
  - Built by `market_extras.google_ai_search_url(title, summary[:300])`.
  - URL format: `https://www.google.com/search?q=<encoded title + summary>&udm=50&hl=en`.
  - No Gemini API used; free Google Search AI Mode page.
- News cards keep importance badge, source/time, summary with highlights, keyword chips.
- Also added later: DeepSeek sentiment block on each card (see section 4).

---

## 4. DeepSeek API Integration — News Sentiment & Market Impact

- User chose **DeepSeek API** (`deepseek-chat`; response JSON mode; key stored locally in `.env.local` and in Streamlit Cloud Secrets — not committed).
- New module: `scripts/llm_ai.py`
  - `get_api_key()` checks env `DEEPSEEK_API_KEY` then Streamlit secrets; `get_model()` uses `DEEPSEEK_MODEL` or `deepseek-chat`.
  - `deepseek_chat(...)` calls `https://api.deepseek.com/chat/completions` with JSON mode.
  - `enrich_news_items(conn, items, max_items=12, force=False)`:
    - Runs DeepSeek batch analysis (7 items per batch) for sentiment, confidence, affected markets, affected tickers, one-sentence market impact.
    - Caches each item in `asset_cache` under key prefix `sentiv1:` for 7 days.
    - Falls back to rule-based sentiment lexicon + keyword market/ticker mapping if no key or API error.
  - `rule_sentiment` covers Bullish/Neutral/Bearish, markets (US Equity, International Equity, Technology, Fixed Income, Energy, Commodities, Gold, Real Estate, Cash) and tickers (IVV, IYW, AAPL, TSLA, IYE, USO, AGG, IEFA, DBC, GLD, IYR, KO, WMT).
- News cards show:
  - Sentiment badge (green Bullish / red Bearish / gray Neutral) + confidence
  - Affected markets + affected tickers chips
  - **Market impact:** sentence
- Tested live on deployed app; cards display e.g. Bearish Energy/Commodities with IYE/USO/DBC.

---

## 5. Teacher Daily News-Based Rebalance Suggestions

### User requirements
- Each day, based on new news, suggest how the teacher should adjust the portfolio.
- Teacher approves before any trade executes.
- Trades visible to students as teacher daily rebalances.
- LLM API (DeepSeek) should provide sentiment analysis, affected markets, and suggestions.

### Implemented
- New table: `teacher_suggestions`:
  - `suggestion_id`, `suggestion_date`, `account_id` (default `T001`), `status` (pending/approved/rejected/superseded), `model`, `market_summary`, `sentiment_summary`, `rationale`, `risks`, `items_json`, `news_json`, `exec_summary_json`, `created_at`, `reviewed_at`, `reviewed_by`, `review_note`.
- New module: `scripts/teacher_advisor.py`
  - `portfolio_context` builds current `T001` holdings, cash, equity, latest prices, tradeable universe with L/S flags.
  - `generate_daily_suggestion`:
    - Fetches latest market news, enriches with DeepSeek sentiment, builds prompt with current holdings + news + universe; asks DeepSeek for 0–5 suggested trades in strict JSON with market summary, sentiment summary, rationale, risks.
    - Validates tickers/sides/quantities against whitelist and long/short flags; drops invalid suggestions and notes them.
    - Stores pending suggestion (one per date; reuses existing unless force=True; force marks previous pending superseded).
  - `review_suggestion`:
    - Reject marks rejected with teacher note.
    - Approve executes selected suggested trades for `T001` at latest close via `trading.execute_order` with trading log; then replays `T001` history via `replay_engine.replay_account_history`; stores exec summary per trade; audit log.
  - `list_suggestions`.
- New admin page **Teacher Rebalance**:
  - Checks DeepSeek configuration status.
  - **Generate new suggestion (DeepSeek)** button.
  - Shows pending suggestion details: market summary, sentiment summary, rationale, risks, suggested trades (checkboxes), teacher note, **Approve selected & execute**, **Reject suggestion**; news used expander.
  - Shows current teacher portfolio with Gross/Net equity and costs.
  - Shows suggestion history with execution results.
- Daily automation integration in `scripts/run_daily_automation.py`:
  - After daily close, if `DEEPSEEK_API_KEY` configured, calls `teacher_advisor.generate_daily_suggestion(conn, "T001", force=False)` unless `--no-suggest`.
  - Prints suggestion id, reused/generated, number of trades, status.
- Live state:
  - Generated **Pending Suggestion #1** for `2026-12-31` on Neon (status pending, 5 suggested trades: DBC BUY 150, GLD BUY 20, SHY BUY 100, AAPL SELL 1, EWC SHORT 50). Not approved yet — waiting for teacher review.
  - Model returned displayed as `deepseek-flash` / configured `deepseek-chat`.

---

## 6. Students Can See Expert & Teacher Daily Rebalances

- User clarified Expert includes **all traders** (all expert/AI accounts).
- New page **Expert & Teacher Trades** (students, teachers, TAs):
  - Accounts included: all 9 virtual expert/AI accounts:
    - `EXP001` (AI/Tech industry expert)
    - `EXP002` (Energy industry expert)
    - `AI001` (Virtual AI Expert)
    - `EXP_FACTOR`, `EXP_STYLE`, `EXP_ML`, `EXP_MACRO`, `EXP_EVENT`, `EXP_TS`
    - plus teacher account `T001`
  - Tabs:
    1. **Daily Rebalance Trades**: trader filter, date range, daily summary table + detailed trades with spread/impact/fee and trading log/reason.
    2. **Daily Holdings & Weights**: select trader + date, shows portfolio summary (Gross/Net equity) and holdings table.
    3. **Trader Profiles**: role, strategy type, strategy description.
- `AI001` remains a separate strategy account and does **not** automatically copy the teacher's suggestions.

---

## 7. History Start Date Changed to 2025-09-01

- User requested start from **2025-09-01** with initial cash $100,000.
- Changed `config.STUDENT_HISTORY_START = "2025-09-01"` (affects students and teacher/admin `T001`).
- Replayed user accounts on Neon and local SQLite:
  - `S001`: 2025-09-02 → 2026-12-31, 336 trading snapshots (2025-09-01 was Labor Day, first trading day 2025-09-02)
  - `T001`: 2025-09-02 → 2026-12-31, 336 snapshots (had 1 AAPL trade remaining)
  - `TEST001`: 2020-01-02 → 2026-12-31, 1,759 snapshots
- Benchmark (`TA001`/`TA002`) and virtual experts remain simulated from **2025-01-02** for longer track record.
- Updated `tests/test_advanced_features.py` dates to Sep 2025 to match new start.

---

## 8. Teacher Historical Trading & Self-Undo (Teacher + TEST001)

- Trade page:
  - Teacher `T001` now has historical trade date selector, min date `2025-09-01` (same as students).
  - `TEST001` still has historical trading from `2020-01-02`.
  - After any teacher/TEST001 trade, full history is rebuilt with `replay_engine.replay_account_history` so later portfolio snapshots/returns reflect the backdated trade.
- Undo/void:
  - User chose option A: void a single historical trade, treated as never happened.
  - `ta_workflow.void_trade` extended to allow `admin`/`teacher` roles only for their own trades; `ta_workflow.self_void_trade(conn, trade_id, actor_id, note)` added with required reason.
  - On **History → Trades** for `admin` and `test_student`: expander **Undo / void one of my historical trades**, select trade, note required, button calls self-void and rebuilds all later history; audited.
  - TEST001 retains separate test start date 2020.

---

## 9. Total Equity Gross vs Net of All Costs

- User wants everyone to see total equity value **gross** and **net of trading costs**, with all costs added back for gross.
- Implemented in `scripts/trading.py`:
  - `cost_summary(conn, account_id, as_of_date=None)` sums:
    - spread_cost + impact_cost + fees from non-voided trades
    - short borrow cost + margin interest / financing costs from `daily_costs`
    - returns `spread_cost`, `impact_cost`, `fees`, `borrow_cost`, `margin_interest`, `financing_cost`, `trading_cost`, `total_cost`.
- Dashboard / portfolio cards (`get_portfolio` + `show_portfolio`):
  - **Total Equity (Gross)** = net equity + cumulative all costs
  - **Total Equity (Net)** = actual portfolio equity
  - **Cumulative All Costs**
  - Breakdown: Spread Cost, Impact Cost, Fees, Short Borrow, Margin Interest
  - Assets / Positions
- Excel export `scripts/export_data.py` `Daily_Portfolio` adds:
  - `Portfolio_Value_Net`, `Portfolio_Value_Gross`, `Cumulative_All_Costs`, `Cumulative_Trading_Costs`, `Cumulative_Financing_Costs`
- PDF report `scripts/report_pdf.py`: profile row **Equity (Gross vs Net of all costs)** with cumulative all costs and breakdown.
- Live verified on `T001` Dashboard: e.g. Gross $105,252.72, Net $105,252.72, Cumulative All Costs $0.00 (no costs on remaining AAPL 1 share position).

---

## 10. Deployment & GitHub Upload Notes

- GitHub repository had accidental nested duplicate uploads from manual browser upload (`scripts/scripts/...`, `scripts/data/...`, `scripts/assets/...`, `scripts/tests/...`, `scripts/docs/...`, plus `scripts/app.py`, `scripts/config.py`, `scripts/db.py`, etc.) caused by uploading the whole `github_upload` folder into `scripts`.
- Fix applied in `app.py`:
  - `sys.path` order changed to prefer project root (`sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(ROOT / "scripts"))` reversed to scripts insert first then root insert) so root `config.py` / `db.py` are imported before accidental copies in `scripts/`.
- Uploaded latest root files via GitHub web (README.md, app.py, config.py, db.py).
- Uploaded new/updated scripts directly to `scripts/`: `llm_ai.py`, `teacher_advisor.py`, `trading.py`, `export_data.py`, `ta_workflow.py`, `report_pdf.py`, `run_daily_automation.py`.
- Credential issue: `git push` via GitHub Credential Manager failed (credential request cancelled), so used Chrome GitHub web upload and Streamlit Cloud UI instead.
- Streamlit Cloud Secrets updated with:
  - `DATABASE_URL` (Neon connection string)
  - `DEEPSEEK_API_KEY`
  - `DEEPSEEK_MODEL = "deepseek-chat"`
  (first attempt unquoted invalid TOML; fixed to quoted TOML, saved successfully).
- Rebooted Streamlit Cloud app; verified:
  - Login page loads
  - `T001` login works
  - Dashboard shows Gross/Net cards and costs
  - Sidebar has Expert & Teacher Trades, Teacher Rebalance
  - Teacher Rebalance shows DeepSeek API configured and Pending Suggestion #1
  - News cards show sentiment + markets + tickers + impact
- Note: accidental nested folders/duplicates under GitHub `scripts/` still exist but app runtime works because root path has precedence; optional cleanup later.

---

## 11. Daily Automatic Updates — GitHub Actions

### Workflow created
File: `.github/workflows/daily_update.yml` (committed to GitHub via web UI, commit `13e988f`).
```yaml
name: Daily market data and portfolio update

on:
  schedule:
    - cron: "30 22 * * 1-5"   # after US market close, approx 06:30 HKT next day
  workflow_dispatch:

permissions:
  contents: read

jobs:
  daily-update:
    runs-on: ubuntu-latest
    timeout-minutes: 40
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with:
          python-version: "3.12"
          cache: pip
      - name: Install dependencies
        run: |
          python -m pip install --upgrade pip
          pip install -r requirements.txt
      - name: Run daily update (prices, T-bill, daily close, teacher suggestion)
        env:
          DATABASE_URL: ${{ secrets.DATABASE_URL }}
          DEEPSEEK_API_KEY: ${{ secrets.DEEPSEEK_API_KEY }}
          DEEPSEEK_MODEL: deepseek-chat
          PYTHONUNBUFFERED: "1"
        run: python scripts/run_daily_automation.py --fetch
```

### Secrets added to GitHub repository Actions secrets
- `DATABASE_URL`
- `DEEPSEEK_API_KEY`

### Automation script improvement
- `scripts/run_daily_automation.py --fetch` updated to use **Direct Yahoo Chart API** (`scripts/fetch_prices_direct.py`) for a recent window (last stored price date minus 10 days) instead of yfinance full-history sequential fetch, with fallback to old yfinance fetch on error.
- Added `--no-suggest` flag; otherwise after daily close it generates teacher DeepSeek suggestion if key available.

### Manual test run
- Triggered GitHub Actions workflow manually (run ID `53166167338`, workflow run #1) at 2027-01-01 16:29 UTC.
- Wait: first test run checked out the earlier commit before fast-fetch script upload; it used full history fetch (102 tickers × ~1759 rows) and took about 14 minutes, still within 40 min timeout.
- Result: **completed / success**, steps all success.
- Log summary:
  - 102/102 tickers processed; 177,925 price rows; 25 splits; 3,084 dividends
  - FRED DGS3MO: 1,749 rows inserted
  - Date range 2020-01-02 to 2026-12-30
  - Latest 2026-12-30 yield 4.46
  - Date 2026-12-31 already processed (no duplicate snapshot)
  - Teacher suggestion #1 reused existing (5 trades, status pending)
- Latest fast-fetch script uploaded to GitHub after run started and verified via GitHub Contents API (`fetch_prices_direct` + `start_fetch` present). Quick local check: IVV with start `2026-12-21` fetched 8 rows, 0 dividends/splits, confirming recent-window logic.
- Note: Since 2026-12-31 was already processed and 2027-01-01 is a market holiday, the first run mainly refreshed prices/T-bill and reused the pending suggestion; the next scheduled trading-day run will fetch new data and run daily close.

---

## 12. Tests Run (all passed)

- `tests/test_db.py` — 26 tables incl. new `pending_orders`, `pending_order_votes`, `login_sessions`, `teacher_suggestions`; 16 accounts, 102 assets, 89 shortable.
- `tests/test_data.py` — PASS
- `tests/test_trading.py` — PASS
- `tests/test_step6.py` — PASS
- `tests/test_new_features.py` — PASS
- `tests/test_advanced_features.py` — updated dates to Sep 2025; PASS
- `tests/test_group_trading.py` — PASS (group workflow + activity tracking + Google AI URL)
- `tests/test_teacher_ai_features.py` — PASS (gross/net costs, teacher suggestion approve/reject, self-void teacher & TEST001, rule sentiment)
- Streamlit AppTest smoke tests: student pages (Dashboard, Trade, Group Approvals, History, Expert & Teacher Trades) and teacher pages (Dashboard, Expert & Teacher Trades, Teacher Rebalance, History) — 0 exceptions.

---

## 13. Key Files Added / Changed

Added:
- `scripts/group_trading.py`
- `scripts/activity_tracking.py`
- `scripts/llm_ai.py`
- `scripts/teacher_advisor.py`
- `.github/workflows/daily_update.yml`
- `tests/test_group_trading.py`
- `tests/test_teacher_ai_features.py`
- `docs/Conversation_Log_AF5353_Simulation_Trading_2027-01-02.md`

Changed:
- `app.py` (group approval UI, login activity, 3-column news + DeepSeek sentiment, Teacher Rebalance, Expert & Teacher Trades, historical trading, self-void, gross/net cards, sys.path order)
- `db.py` (tables pending_orders, pending_order_votes, login_sessions, teacher_suggestions; migrations)
- `config.py` (`STUDENT_HISTORY_START = "2025-09-01"`)
- `scripts/trading.py` (fixed execution price params, `cost_summary`)
- `scripts/market_extras.py` (`google_ai_search_url`)
- `scripts/export_data.py` (gross/net/cost columns in Daily_Portfolio)
- `scripts/ta_workflow.py` (teacher self-void support)
- `scripts/report_pdf.py` (gross/net/all costs line; class & group combined report)
- `scripts/run_daily_automation.py` (direct recent-window price fetch, teacher suggestion generation)
- `tests/test_advanced_features.py` (dates updated for Sep 2025 start)
- `README.md` (feature documentation)

---

## 14. Current Pending / Follow-Ups

- **Pending Suggestion #1** for `2026-12-31` on Neon is waiting for teacher review in **Teacher Rebalance** (5 suggested trades).
- Daily automatic schedule is live via GitHub Actions:
  - next scheduled runs Mon–Fri 22:30 UTC; manual `workflow_dispatch` available.
- Optional cleanup: accidental nested duplicate folders/files in GitHub `scripts/` (`scripts/scripts`, `scripts/data`, `scripts/assets`, `scripts/tests`, `scripts/docs`, duplicate root files) can be removed later; app works now due sys.path fix.
- Optional confirmation: benchmark/virtual experts still start 2025-01-02 while students/teacher start 2025-09-01; user did not request changing experts/benchmark.
- Any future secret changes should be made in Streamlit Cloud Secrets and GitHub Actions secrets, not committed to repo.
