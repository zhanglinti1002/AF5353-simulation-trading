# AF5353 Simulation Trading

Local workspace for the AF5353 virtual trading platform (students start with US$100,000; daily closing-price trading; short selling with margin rules; T-bill risk-free asset; special benchmark/virtual expert accounts).

## Folder structure

```
AF5353 Simulation Trading/
    README.md
    requirements.txt
    docs/
        spec_v1.md          Rules v1 (accounts, trading, margin, T-bill, assets)
    data/
        assets.csv          Tradable ETF/stock whitelist (102 assets) with asset_class,
                            sector, style, spread_bps, liquidity_tier, adv_usd, benchmark metadata
        accounts.csv        Accounts template (teacher, TAs, strategy experts, AI expert, sample student)
    scripts/                fetch_prices.py, fetch_prices_direct.py, fetch_tbill.py, trading.py,
                            virtual_strategies.py, analytics.py, market_extras.py, report_pdf.py,
                            drive_upload.py, run_daily_automation.py, import_students.py,
                            migrate_existing_db.py
    tests/                  test_db.py, test_data.py, test_trading.py, test_step6.py,
                            test_new_features.py
    app.py                  Streamlit web app
```

## Features

- **Expanded asset universe**: 98 ETFs + 4 US stocks across US Equity, International Equity, Fixed Income, Commodities, Gold, Real Estate, Cash and Alternatives, each tagged with asset_class / sector / style and simulated liquidity (bid-ask spread bps, ADV).
- **Trading frictions**: execution price = latest close adjusted for half bid-ask spread plus temporary square-root market impact `min(0.03 * sqrt(order value / ADV), 10%)`. Every student trade requires a trading log (why trade, minimum 10 characters) stored on the trade. Closing trades compute FIFO realized P&L using `position_lots`.
- **Benchmark**: equal weight 1/7 in each of 7 asset classes — US Equity (IVV), International Equity (IEFA), Fixed Income (AGG), Commodities (DBC), Gold (GLD), Real Estate (IYR), and Cash/T-bill — rebalanced daily to equal weights.
- **Strategy experts**: virtual accounts run the course strategies daily via the same engine and asset pool (EXP_FACTOR, EXP_STYLE, EXP_ML, EXP_MACRO, EXP_EVENT, EXP_TS), plus legacy virtual accounts (TA benchmarks, AI/Tech, Energy, AI momentum).
- **Performance analytics** (`scripts/analytics.py`): total return, benchmark return, excess return, annualized return/volatility, Sharpe, max drawdown, alpha/beta with p-value, tracking error, information ratio, win rate, trading-log quality, composite score (return 40%, Sharpe 25%, max drawdown 15%, alpha 10%, trading-log quality 10%).
- **Brinson attribution** vs the daily-rebalanced 7-class benchmark using net weights (Cash separate): asset allocation, selection, interaction — overall and by asset class.
- **PDF performance report** (`scripts/report_pdf.py`): metrics, equity curve vs benchmark, attribution, latest holdings, daily asset-class weights, daily gain/loss, trade history with per-trade P&L and logs. Google Drive upload via Google Apps Script Web App (`scripts/drive_upload.py` + `google_apps_script_drive_bridge.txt`): configure `GOOGLE_DRIVE_UPLOAD_URL` / `GOOGLE_DRIVE_UPLOAD_TOKEN` (or `GAS_URL` / `GAS_TOKEN`) as env vars / Streamlit secrets, or store them as `app_settings` keys `drive_upload_url` / `drive_upload_token` in the database. Reports are saved to Drive under `AF5353 Simulation Trading Reports/<Class>/<Account ID>/`. Direct download always works.
- **Asset detail page**: latest close, simulated bid/ask, SMA(50)/LMA(200), 3M/6M returns, 52-week high/low, price chart, yfinance fundamentals/analyst data cached 24h (SEC EDGAR XBRL fallback for stocks), ETF metadata with manual override, and company/ETF news dropdown.
- **News panel**: English market headlines on the Dashboard (RSS feeds cached 30 min) and per-asset news via yfinance + Google News RSS.
- **Class & Group page**: 3 classes; before the group phase group = class; after the admin-set group phase date, students' project groups are shown separately from class performance. Shows average composite performance per class/group and each class's best composite student ID.
- **Admin Settings**: group phase start date, class/group assignment, asset CSV sync, ETF metadata overrides.

## Virtual-account strategies

- TA benchmarks (TA001/TA002): equal weight 1/7 across 7 asset classes incl. Cash/T-bill, rebalanced daily
- EXP_FACTOR: top 3 factor ETFs by 120-day momentum (equal weight)
- EXP_STYLE: top 3 style ETFs by 60-day momentum (equal weight)
- EXP_ML: top 5 long-allowed assets by 60-day momentum / volatility
- EXP_MACRO: IVV vs IEF 60-day momentum regime → equal-weight sector ETFs or defensive ETFs
- EXP_EVENT: event/earnings momentum proxy (top 5 positive 5d & 20d momentum)
- EXP_TS: IVV SMA(50) vs LMA(200) — hold IVV when SMA > LMA, otherwise cash
- EXP001 AI/Tech expert: equal-weight IYW, AAPL, TSLA daily
- EXP002 Energy expert: equal-weight IYE, USO daily
- AI001 AI expert: 60-day momentum top-5 long-allowed assets equal-weight daily

## Run the app locally

```
cd "C:\Users\lintzhang\Documents\AF5353 Simulation Trading"
streamlit run app.py
```

Default password for all seeded accounts: `PolyU2026!` (sample student S001, teacher T001).

## Migrate an existing database

```
python scripts/migrate_existing_db.py
```

Adds new tables/columns, refreshes assets from `data/assets.csv`, and upserts accounts (keeping existing password hashes/cash).

## Daily automation

```
python scripts/run_daily_automation.py --fetch
# or for a specific date:
python scripts/run_daily_automation.py --date 2026-12-24
```

## Import students

```
python scripts/import_students.py data/students_template.csv
```

Optional CSV columns `class_id` and `group_id` assign a student's class and project group.
When the group phase has not started, group performance uses the student's class.

## Fetch prices for new tickers

```
python scripts/fetch_prices.py
python scripts/fetch_prices_direct.py   # fast direct Yahoo chart API fallback
```

## Key rules summary

- Daily trading at closing price adjusted for simulated bid-ask spread + temporary impact; multiple orders per day; every trade requires a trading log.
- Whitelist only (`data/assets.csv`); short only where `allow_short = 1`.
- Initial margin 50%, maintenance margin 25%; margin call triggered if cash/risk-free portion insufficient; forced cover at same-day closing price.
- Cash and short collateral invested in T-bill (FRED DGS3MO, daily compounding `(1 + y/100)^(1/252) - 1`).
- Splits auto-adjust positions and FIFO lots; long dividends → cash/T-bill; short dividends debited.
- FIFO realized P&L for closing trades (SELL/COVER).

## 2027-01-01 feature update

- **Historical backfill**: all students (and admin) start 2025-01-02 with $100,000 in Cash/T-bill earning daily_rf through 2026-12-31, then continue from that balance for live trading. TEST001 starts 2020-01-02 all Cash/T-bill (plus its existing historical test trades). Benchmark and virtual/strategy experts are backfilled 2025-01-02 to 2026-12-31.
- **OHLCV + candlestick chart**: `prices` now stores open/high/low/volume; Asset Detail shows a plotly candlestick chart with volume, SMA 50 / LMA 200 and 1M–Max range selector.
- **Charts**: average asset-class weighting pie chart, daily gain/loss bar chart (dashboard, Performance Report and PDF).
- **Enhanced downloads**: Excel with `Daily_Portfolio`, `Daily_Asset_Class`, `Daily_Class_Wide`, `Trades`, `Latest_Holdings`; individual CSV buttons on Performance Report.
- **Realized vs unrealized P&L**: FIFO lots carry opening `trade_id`; trades show realized P&L (closing trades and attributed from closed lots) and unrealized P&L on remaining lots; open/partially realized/realized status.
- **Financing costs**: short borrow fee (2%/yr on short MV) and margin financing cost (5%/yr on leveraged exposure above equity), accrued daily in `accrue_financing_costs`, stored in `daily_costs` and `portfolio_daily`.
- **TA workflow**: roles `ta` (TA101 / TA102, default password PolyU2026!) and student `Messages` page; status flow Student → TA Inbox (note + forward) → Teacher Approvals (approve/reject with note) → TA voids trade (rebuilt as if never happened via `replay_engine`) with full audit log.
- **News**: RSS / yfinance news enriched with extractive English summary, keyword highlights and High/Medium/Low importance badge (cached).
- **Branding**: PolyU logo + trading background image in `assets/` used on login/sidebar and in PDF report.
- New scripts: `analytics.py`, `export_data.py`, `replay_engine.py`, `backfill_history.py`, `ta_workflow.py`, `fetch_prices_direct.py`, `fetch_missing_prices.py`, `migrate_existing_db.py`, `market_extras.py`, `report_pdf.py`, `drive_upload.py`.

## 2027-01-01 second update — news cards, macro pages, peer ratios, asset introductions

- **News cards**: each news item displayed as a card box with title, `High/Medium/Low importance` badge, source/time, longer summary (~80-140 words where article text is available), highlighted key terms, and key-term chips. Low-content items are ranked after richer summaries. Summary cache version `newssumv2:`.
- **Company Background** (stocks): business description (`longBusinessSummary`), sector/industry, country/headquarters, exchange, employees, website, plus manual override fields (`description`, `founded`, etc.).
- **ETF Introduction** (ETFs): Style, Market focus and Benchmark index (new `assets.csv` columns `benchmark_index`, `market_focus`; migrated to Neon/local) + fund family, category, expense ratio, AUM, inception, legal type, website and description. Admin override JSON can override these.
- **Industry Peer Financial Ratios**: for AAPL / KO / TSLA / WMT, compares configured peers (`config.STOCK_PEERS`) on P/E, Forward P/E, P/B, P/S, EV/EBITDA, ROE, ROA, Gross/Operating/Net Margin, Debt/Equity, Revenue/Earnings Growth, Dividend Yield, Market Cap, Beta, Analyst Rating — table + interactive bar charts (highlight selected stock); yfinance cached 24h (prefetched).
- **Macro Indicators (FRED)** page: 21 indicators across Interest Rates, Inflation, Labor Market, Growth, Sentiment & Markets (`scripts/macro_data.py`); metric cards, full table, chart explorer with 1Y/3Y/5Y/10Y periods; data via FRED fredgraph CSV (no API key), cached 24h in `asset_cache` (prefetched).
- **Global Macro (World Bank)** page: 18 World Development Indicators (`scripts/worldbank_data.py`) with country ranking table, plotly choropleth map, top/bottom bar charts, country historical trend, year selector; World Bank API v2 (no key), cached 7 days (key indicators prefetched). Note: Hofstede individualism is not World Bank data.
- Navigation now includes **Macro Indicators** and **Global Macro (World Bank)** for all roles (TA pages too).
- New scripts: `macro_data.py`, `worldbank_data.py`; tests added to `tests/test_advanced_features.py`.

## 2027-01-01 report redesign — professional strategy-report style

- `scripts/report_pdf.py` rebuilt following the AF5353 strategy report layout: navy header band with PolyU logo, section rules, KPI tiles, navy table headers with light row shading, clean charts, footer disclaimer.
- Pages: Portfolio Performance Report (profile, KPI tiles, cumulative performance), Performance Details (metrics table, calendar-year returns, drawdown), Allocation & Attribution (average weighting donut + table, Brinson tiles/by-class table/bar), then reporting history, trades, methodology.
- Formal students: daily gain/loss bar chart + monthly return summary + full daily performance detail table (every trading day: value, daily P&L, daily return, cumulative return, benchmark cumulative return, active return).
- TEST001 / test_student: monthly report only — monthly performance table (month, end value, monthly P&L, monthly return, cumulative return, benchmark return, active return); no daily table pages.
- Trades page only added when trades exist; otherwise noted in Methodology. Methodology covers benchmark, execution costs, FIFO P&L, financing costs, metric formulas and disclosures.
- PDFs validated with PyMuPDF/pypdf; sizes reduced (S001 ~0.5MB/18 pages, TEST001 ~0.3MB/8 pages).

## Group Trading approval workflow & teacher combined report

- Teacher Admin page has **Group Trading Control**: **Start Group Trading** sets the group phase start date to today and enables approval mode; **Stop Group Trading** disables approval mode (group phase date is kept).
- When active, every student order becomes a **pending order** (`pending_orders`) with execution price frozen at submission time (latest close + spread + temporary impact). Other group members vote via the student **Group Approvals** page.
- Required approval = strict majority of the other group members: `floor((N-1)/2)+1` (group of 2 -> 1, group of 3 -> 2, group of 4 -> 2, group of 5 -> 3). All members' orders require approval; a student cannot vote on their own order; non-group members cannot vote.
- Reject requires a written reason (`pending_order_votes`). A student may cancel their own pending order. If majority approval is impossible (enough rejections or all voted without majority), the order is rejected. Approved orders execute at the **frozen submission price** regardless of approval time, using the existing FIFO/spread/impact/margin engine; if execution fails (e.g. cash changed), the order is marked failed with a reason.
- All submissions, votes, rejections, cancellations and executions are recorded in `audit_log`; teacher can view all pending/historical group orders in Admin → **Group Trading** tab.
- Teacher combined PDF report: Admin → **All Reports** → **Generate All Students & Groups PDF Report** (`report_pdf.generate_class_group_report_pdf`) produces Executive Summary, Class Performance Summary, Group Performance Summary, All Students Performance Ranking (paginated) and Methodology. Existing individual student PDF reports remain available in Admin → Student Portfolio.
- Tests added: `tests/test_group_trading.py` (submission, frozen price after price changes, majority voting, rejection reasons, cancellation, 2-member group, report PDF, start/stop toggle); all tests passing.

## Login activity tracking + 3-column news cards + Google AI search links

- `login_sessions` table + `scripts/activity_tracking.py`: records each student login session (`login_at`, `last_seen_at`, `logout_at`, `duration_seconds`). App touches the session on page activity (15s throttle) and closes it on Logout. Admin → **Login Activity** tab (and Accounts tab) shows last login, total online time, session count, Online Now (active within 5 minutes and not logged out), download CSV, and recent sessions.
- News cards are now displayed in a **3-column grid** (`render_news` uses `st.columns(3)` per row). Clicking a news title opens the free **Google AI Mode search page** (`https://www.google.com/search?q=...&udm=50&hl=en`) built from the title + summary, instead of the original article link; no Gemini API is used.
- Tests extended in `tests/test_group_trading.py` (activity tracking sessions + Google AI URL).

## DeepSeek news sentiment, teacher AI rebalance suggestions, expert/teacher rebalances, 2025-09-01 start, gross/net equity

- `config.STUDENT_HISTORY_START` changed to **2025-09-01** (first trading day 2025-09-02 due Labor Day); students + teacher T001 replayed from $100,000 all cash; TEST001 keeps 2020-01-02; benchmark/virtual experts remain 2025-01-02.
- `scripts/llm_ai.py`: DeepSeek (`DEEPSEEK_API_KEY`, default model `deepseek-chat`) news sentiment + affected markets/tickers + one-sentence impact, cached in `asset_cache` (`sentiv1:` keys, 7 days); falls back to rule-based sentiment if no key/API error. News cards display sentiment badge, affected markets/tickers and impact.
- `scripts/teacher_advisor.py` + table `teacher_suggestions`: daily (or button-triggered) DeepSeek suggestion for teacher T001 based on latest news sentiment + current portfolio + tradeable universe; teacher reviews/selects trades, approves (executes at latest close + replays T001 history) or rejects; stored history + audit; `run_daily_automation.py` generates a suggestion after daily close when DeepSeek key is configured (`--no-suggest` to skip).
- New page **Expert & Teacher Trades** (students/all roles): daily rebalance summary/trades for all 9 virtual experts/AI accounts + teacher T001, daily holdings & weights by trader/date, trader profiles/strategies.
- New admin page **Teacher Rebalance**: generate/view/approve/reject AI suggestions, current teacher portfolio, suggestion history.
- Teacher T001 now has historical trading on Trade page from 2025-09-01 (TEST001 from 2020); after any historical teacher/TEST001 trade the full history is rebuilt via `replay_engine`. Teacher and TEST001 can **undo/void their own historical trades** from History → Trades (reason required; replay as if never happened); `ta_workflow.self_void_trade`.
- **Total Equity (Gross) vs Total Equity (Net of all costs)**: `trading.cost_summary` sums spread + temporary impact + fees + short borrow + margin interest; Dashboard/portfolio cards show gross, net, total costs and breakdown; Excel `Daily_Portfolio` adds `Portfolio_Value_Gross`, `Portfolio_Value_Net`, `Cumulative_All_Costs`, `Cumulative_Trading_Costs`, `Cumulative_Financing_Costs`; PDF profile adds gross/net/all costs line.
- Tests: `tests/test_teacher_ai_features.py` added; `tests/test_advanced_features.py` dates updated for 2025-09-01 start; all tests passing.
