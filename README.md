# AF5353 Simulation Trading

Local workspace for the AF5353 virtual trading platform (students start with US$100,000; daily closing-price trading; short selling with margin rules; T-bill risk-free asset; special benchmark/virtual accounts).

## Folder structure

```
AF5353 Simulation Trading/
    README.md
    requirements.txt
    docs/
        spec_v1.md          Rules v1 (accounts, trading, margin, T-bill, assets)
    data/
        assets.csv          Tradable ETF whitelist with allow_long / allow_short flags
        accounts.csv        Special accounts template (teacher, TAs, experts, AI expert, sample student)
    scripts/                fetch_prices.py, fetch_tbill.py, trading.py,
                            virtual_strategies.py, run_daily_automation.py, import_students.py
    tests/                  test_db.py, test_data.py, test_trading.py, test_step6.py
    app.py                  Streamlit web app (Step 5)
```

## Current status — Steps 1–6 completed

- [x] Step 1: rules specification, asset whitelist (51 assets: 47 ETFs + 4 US stocks; 38 shortable), account template
- [x] Step 2: SQLite database (`data/simulation.db`) + `config.py`, `db.py`, `init_db.py`, tests
- [x] Step 3: market data: 88,492 price rows (51 tickers, 2020-01-02 to 2026-12-24), 13 splits, 1,320 dividends, 1,744 T-bill rows
- [x] Step 4: trading engine (`scripts/trading.py`) + tests
- [x] Step 5: Streamlit UI (`app.py`)
- [x] Step 6: virtual strategies (`scripts/virtual_strategies.py`), daily automation (`scripts/run_daily_automation.py`), student import (`scripts/import_students.py` + `data/students_template.csv`), tests (`tests/test_step6.py`)

## Virtual-account strategies

- TA benchmarks: 100% IVV, daily rebalance/reinvest cash into IVV
- EXP001 AI/Tech expert: equal-weight IYW, AAPL, TSLA daily
- EXP002 Energy expert: equal-weight IYE, USO daily
- AI001 AI expert: 60-day momentum top-5 long-allowed assets equal-weight daily (cash if no positive momentum)

## Run the app locally

```
cd "C:\Users\lintzhang\Documents\AF5353 Simulation Trading"
streamlit run app.py
```

Default password for all seeded accounts: `PolyU2026!` (sample student S001, teacher T001).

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

## Key rules summary

- Daily trading at closing price, multiple orders per day, no position/trade limits besides available funds/holdings/margin.
- Whitelist only (`data/assets.csv`); short only where `allow_short = 1`.
- Initial margin 50%, maintenance margin 25%; margin call triggered if cash/risk-free portion insufficient; forced cover at same-day closing price.
- Cash and short collateral invested in T-bill (FRED DGS3MO, daily compounding `(1 + y/100)^(1/252) - 1`).
- Splits auto-adjust positions; long dividends → cash/T-bill; short dividends debited.
