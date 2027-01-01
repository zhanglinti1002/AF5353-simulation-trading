# AF5353 Simulation Trading — Rules Specification v1

**Last updated:** 2026-12-26
**Status:** Step 1 agreed rules; pending instructor confirmation of TBD virtual-account strategies.

---

## 1. Accounts and roles

All accounts start with **$100,000** cash. Account types are stored in `data/accounts.csv`.

| account_id | Account | Role | account_type | Initial cash | Trading rule |
|---|---|---|---|---|---|
| T001 | Teacher (instructor) | `admin` | `teacher` | $100,000 | Instructor trades manually + full admin rights (manage students, reset, export, edit whitelist) |
| TA001 | TA Benchmark 1 | `benchmark` | `ta_benchmark` | $100,000 | Auto: 100% S&P 500 via IVV buy-and-hold; no manual trading |
| TA002 | TA Benchmark 2 | `benchmark` | `ta_benchmark` | $100,000 | Auto: 100% S&P 500 via IVV buy-and-hold; no manual trading |
| EXP001 | Virtual Industry Expert 1 — AI/Tech | `virtual_expert` | `virtual_expert` | $100,000 | AI/technology-focused; daily rebalancing allowed; theme universe (e.g. IYW, technology-related assets) |
| EXP002 | Virtual Industry Expert 2 — Energy | `virtual_expert` | `virtual_expert` | $100,000 | Energy-focused; daily rebalancing allowed; theme universe (e.g. IYE, USO, energy-related assets) |
| AI001 | Virtual AI Expert | `virtual_ai` | `virtual_ai` | $100,000 | AI Expert account managed by AI assistant (Claude); daily rebalancing allowed; AI-driven strategy with trade rationale logged |
| S001 ... | Students | `student` | `student` | $100,000 | Manual daily trading under Section 2 |

**Leaderboard rule:** student ranking is separate. Teacher, TA benchmarks, virtual experts and AI expert are shown in a separate “reference / non-student” leaderboard or marked `is_student = 0` so they do not mix with student rankings.

**Strategy rules for TA / virtual accounts:**
- TA benchmark accounts: buy IVV (iShares Core S&P 500 ETF) at initial date with all capital and hold; no rebalancing/trading thereafter (or monthly mark-to-market only).
- Industry experts / AI expert strategies must be fixed and documented before the simulation starts (no hindsight selection); rebalance dates and rules must be deterministic.

### Virtual-account strategies (Step 6 implementation)

Implemented in `scripts/virtual_strategies.py`, executed automatically in `trading.run_daily_close(..., run_virtual=True)`:

| Account | strategy_type | Rule (daily rebalance at closing price) |
|---|---|---|
| TA001, TA002 | `sp500_100pct` | 100% S&P 500 via `IVV`; cash/dividends reinvested daily so account stays fully invested in IVV |
| EXP001 — AI/Tech Expert | `ai_tech_sector` | Equal-weight across `IYW`, `AAPL`, `TSLA` (AI/technology theme) |
| EXP002 — Energy Expert | `energy_sector` | Equal-weight across `IYE`, `USO` (energy theme; USO long-only) |
| AI001 — AI Expert | `ai_strategy` | 60-trading-day price momentum across all active `allow_long` assets; hold top 5 with positive momentum, equal-weighted; if fewer positive, hold fewer/cash; managed by AI assistant with trade rationale logged |

- All virtual accounts trade only whitelist assets within `allow_long` / `allow_short` flags and are included in daily snapshots (`portfolio_daily`, `portfolio_daily_holdings`).
- Students see virtual accounts only in the separate reference leaderboard.

---

## 2. Daily trading rules

- Students can trade **once per day at the closing price** (one daily rebalance window; multiple orders/adjustments are allowed within that day's submission).
- Submission cutoff: before market close (suggest 15:30 ET / 15:30 HKT depending on market); orders are processed after the official closing price is available.
- **Execution price = official closing price of that trading day.**
- Only **market orders** (buy, sell, short, cover) are supported; no limit/stop orders in v1.
- Quantities are integer shares; no fractional shares.
- **No position limits / trade count limits / trade size limits** — the only constraints are available cash, holdings, shortable list and margin requirements.
- Reject an order if: ticker not in whitelist; asset not allowed for that direction (`allow_long` / `allow_short`); insufficient cash/holdings/margin; no closing price (suspended/not trading); invalid quantity.
- Non-trading days: no trading.

---

## 3. Tradable asset universe (iShares ETFs)

- Whitelist stored in `data/assets.csv` with columns:
  `ticker, name, asset_type, category, country_or_sector, allow_long, allow_short`
- Only assets in this CSV can be traded; **ETF and any approved individual stocks** must be added here with flags.
- **CSI 300 is excluded** for now (instructor decision).
- **USO (oil) is accepted as long-only** (`allow_short = 0`).
- Initial universe: iShares country/region ETFs (IVV, IWM, EWJ, EWT, EWY, INDA, EWH, FXI, MCHI, EWU, EWG, EWQ, EWI, EWA, EWC, EWZ, IEFA, IEMG), US sector ETFs (IYW, IYF, IYE, IYH, IYK, IYC, IYJ, IYM, IDU, IYR, IYZ), bond ETFs (AGG, TLT, IEF, LQD, HYG, EMB, TIP), commodities (IAU, SLV; USO long-only), IBIT Bitcoin (long-only), CNYA and additional country ETFs long-only (EWW, EZA, EIDO, THD, EWM, TUR).
- **US individual stocks added:** `TSLA` (Tesla Inc), `AAPL` (Apple Inc), `WMT` (Walmart Inc), `KO` (The Coca-Cola Company) — currently `allow_long = 1`, `allow_short = 0` (to be confirmed by instructor if stocks should be shortable). More individual stocks can be added to `assets.csv` later.

### Shortable list (allow_short = 1)
- US broad: IVV, IWM
- Country/region: EWJ, EWT, EWY, INDA, EWH, FXI, MCHI, EWU, EWG, EWQ, EWI, EWA, EWC, EWZ, IEFA, IEMG
- US sectors: IYW, IYF, IYE, IYH, IYK, IYC, IYJ, IYM, IDU, IYR, IYZ
- Bonds/commodities: AGG, TLT, IEF, LQD, HYG, EMB, TIP, IAU, SLV

### Long-only (allow_short = 0)
- USO, IBIT, CNYA, EWW, EZA, EIDO, THD, EWM, TUR

Rationale: shortable set restricted to large, liquid ETFs to avoid hard-to-borrow / squeeze / extreme volatility problems; oil, bitcoin and less liquid country ETFs are long-only initially.

---

## 4. Cash and risk-free asset (T-bill)

- All account cash and short-sale collateral are invested in the **risk-free asset (T-bill)** and earn interest daily.
- **Data source:** FRED series **DGS3MO** (3-Month Treasury Bill Secondary Market Rate, daily, percent per annum), fetched daily; on non-trading days use the latest available value.
- Daily risk-free return:
  `daily_rf(t) = (1 + DGS3MO(t)/100)^(1/252) - 1`
  (instructor confirmed this compounding).
- Apply daily interest to:
  - free cash / risk-free balance;
  - short collateral (short-sale proceeds held in cash also earn T-bill interest).
- Dividends received on long positions go to cash and are automatically invested in T-bill.
- Dividends payable on short positions are debited from cash (short seller pays the dividend) — confirm with instructor if different.
- No transaction cost for T-bill investment; T-bill balance can be used as cash for trading/margin.

---

## 5. Short selling and margin call

**Confirmed parameters:**
- Initial margin: **50%**
- Maintenance margin: **25%**
- Margin call action: **forced buy-to-cover of the short position at the same day's closing price**.

### Accounting / marking
- For each short position: `SMV_i = |short_qty_i| × close_price_i`
- Total short market value: `SMV = Σ SMV_i`
- Short collateral = short-sale proceeds held in the account (earns T-bill interest).
- Margin requirement is checked against the **cash / risk-free portion** of the account (instructor's rule: if the cash portion cannot satisfy the margin call, terminate the short sale).

### Opening a short
- Only if `allow_short = 1` for the ticker.
- Required initial margin: `0.50 × SMV`.
- The short-sale proceeds are held as collateral in cash.
- If available cash/risk-free balance cannot cover the initial margin requirement, reject the short order (or reduce).

### Daily maintenance check (after close)
- Required maintenance margin: `0.25 × SMV`.
- If available cash / risk-free assets < `0.25 × SMV` (or after student top-up within the daily window still insufficient):
  - trigger **margin call**;
  - if cash cannot satisfy → **forced cover** at that day's closing price:
    - record a `COVER` trade with `forced = 1`;
    - update cash, positions, short collateral, margin;
    - student is notified and cannot cancel the forced cover.
- If multiple short positions and total cash is insufficient, decide allocation rule in implementation (e.g., close largest short position first / all shorts needed to restore maintenance requirement); to be fixed in code.
- Short positions also face stock splits/dividend adjustments: splits adjust short quantity/price basis; dividends on shorts are debited from cash.

**Open question for implementation:** whether available cash for margin check includes or excludes the short collateral itself (short proceeds are part of cash; need exact formula once coding). Default: include all cash/risk-free balances; document in code.

---

## 6. Corporate actions

- **Stock splits (拆股):** automatically adjust long/short quantities and average cost by the split ratio; no cash impact.
- **Cash dividends:** long positions → cash credit (invested in T-bill); short positions → cash debit (dividend obligation).
- **Mergers/delistings:** not in v1 scope; whitelist should avoid such events; handle manually by instructor if occurs.
- Use split/dividend data from market data source (e.g., yfinance actions or teacher-provided CSV); document source.

---

## 7. Daily workflow (system)

1. Students submit orders before cutoff (multiple orders allowed).
2. Fetch daily closing prices (for whitelisted assets) and FRED DGS3MO.
3. Process corporate actions (splits/dividends) for the day.
4. Validate and execute orders at closing prices (cash/holdings/shortability/margin).
5. Accrue T-bill interest on cash and short collateral.
6. Mark-to-market all positions; check maintenance margin (25% × SMV) for shorts; handle margin calls/forced cover at closing price.
7. Write `portfolio_daily` snapshot (cash, long MV, short MV, equity, return, margin flags).
8. Update leaderboards (students separate from reference accounts).
9. Log all trades, rejections, margin events; exportable by instructor.

---

## 8. Data and platform (to implement in Step 2)

- Storage: SQLite database `data/simulation.db`.
- Planned tables: `users/accounts`, `assets`, `prices`, `tbill_rates`, `trades`, `positions`, `short_positions`/`margin_events`, `portfolio_daily`, **`portfolio_daily_holdings`** (per account × date × asset holding detail), `corporate_actions`.
- App: Streamlit (`app.py`) + Python (`db.py`, `trading.py`, `fetch_prices.py`, `fetch_tbill.py`, `daily_close.py`, `init_db.py`).
- Price data: daily close for whitelist tickers; split/dividend actions; T-bill FRED DGS3MO.
- Admin functions: reset account, reset password, download trades/portfolio CSV, edit whitelist (import CSV), view margin/forced-cover log.

---

## 9. Portfolio display requirements (teacher requirement)

For each student (and teacher/virtual/reference accounts separately), the app should display the **current day's portfolio** broken down by asset:

**Per student / account, as of date t (latest trading day):**
- Account summary: account_id, display_name, role/account_type, cash + risk-free/T-bill balance, total long market value, total short market value, short collateral, total equity, daily P&L and cumulative return.
- **Position-count / asset-count metrics:** `num_assets` (number of distinct tickers held, long or short), `num_long_positions`, `num_short_positions`, `num_asset_classes` (e.g. how many categories/countries/sectors/assets held), gross exposure `= long MV + short MV`, net exposure `= long MV − short MV`.
- **Per-asset portfolio table (每只资产/持仓):**
  `ticker, name, asset_type, side (LONG/SHORT), quantity, closing price(t), market_value (current position value), portfolio_weight_%, avg_cost, unrealized_pnl, unrealized_pnl_%, daily_pnl`
  - `market_value` = quantity × close price (current value of the position)
  - `unrealized_pnl` = (close − avg_cost) × qty for LONG; (avg_cost − close) × qty for SHORT
  - `unrealized_pnl_%` = unrealized_pnl / (avg_cost × qty)
  - `portfolio_weight_%` = market_value / total_equity (long positive; short negative or absolute with a separate sign column; document the rule in app)
- Totals row: long MV, short MV, cash/T-bill, equity; margin ratio for shorts if any.
- Cost basis method: weighted-average cost; realized P&L recorded on sell/cover and reported separately from unrealized P&L.

**Historical daily snapshot:** store `portfolio_daily_holdings(account_id, date, ticker, side, quantity, close_price, market_value, weight, avg_cost, unrealized_pnl, unrealized_pnl_pct, daily_pnl)` so the app can show any past day's portfolio, not only current day. Also store `portfolio_daily.num_assets, num_long_positions, num_short_positions` summary counts.

**Admin/teacher view:**
- Select any student and date to view their portfolio snapshot;
- Also possible to view by asset: for each asset/ticker, which students hold it (long/short) and total quantity/value;
- Export daily portfolios (CSV/Excel).

**Student view:** only see their own current portfolio, positions, cash/T-bill, trades, and P&L; leaderboard shows students separately from reference accounts.

---

## 10. Open items before go-live

1. Confirm whether the four individual stocks (`TSLA`, `AAPL`, `WMT`, `KO`) should be shortable or remain long-only (current default: long-only).
2. Confirm a sample student account login (account_id/password format) — current template has `S001` sample student.
3. Confirm start/end dates of the simulation and student roster upload format.
4. Confirm exact theme asset universe for the two Virtual Industry Experts (AI/Tech and Energy) — daily rebalancing allowed.
5. Confirm whether short dividends should be debited (default yes) and whether short collateral is included in cash for margin test (default yes).
