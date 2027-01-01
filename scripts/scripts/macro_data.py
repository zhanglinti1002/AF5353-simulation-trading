"""FRED macroeconomic indicators for the Macro Indicators page.

Fetches selected FRED series via the public fredgraph CSV endpoint (same source
as scripts/fetch_tbill.py — no API key required), computes transformations
(level / YoY % / QoQ annualized % / change) and caches in the `asset_cache` table.
"""

from __future__ import annotations

import io
import json
from pathlib import Path

import numpy as np
import pandas as pd
import requests

import config
import market_extras

FRED_CSV = "https://fred.stlouisfed.org/graph/fredgraph.csv?id={sid}&cosd=2010-01-01"

# id, label, category, unit, freq, transform, description
MACRO_SERIES = [
    # Interest rates
    {"id": "DFF", "label": "Fed Funds Effective Rate", "category": "Interest Rates",
     "unit": "%", "freq": "Daily", "transform": "level",
     "desc": "Overnight effective federal funds rate — the anchor for short-term borrowing costs and all asset valuations."},
    {"id": "DGS3MO", "label": "3-Month Treasury Yield", "category": "Interest Rates",
     "unit": "%", "freq": "Daily", "transform": "level",
     "desc": "Short-term government borrowing rate; closely tracks expected policy rates."},
    {"id": "DGS10", "label": "10-Year Treasury Yield", "category": "Interest Rates",
     "unit": "%", "freq": "Daily", "transform": "level",
     "desc": "Long-term benchmark rate; key discount rate for equity valuations and mortgages."},
    {"id": "T10Y3M", "label": "10Y-3M Treasury Spread", "category": "Interest Rates",
     "unit": "pp", "freq": "Daily", "transform": "level",
     "desc": "Yield curve slope; negative values (inversion) have historically preceded recessions."},
    {"id": "T10Y2Y", "label": "10Y-2Y Treasury Spread", "category": "Interest Rates",
     "unit": "pp", "freq": "Daily", "transform": "level",
     "desc": "Another widely followed yield curve slope measure."},
    {"id": "MORTGAGE30US", "label": "30-Year Mortgage Rate", "category": "Interest Rates",
     "unit": "%", "freq": "Weekly", "transform": "level",
     "desc": "Average 30-year fixed mortgage rate; affects housing demand and household cash flow."},
    # Inflation
    {"id": "CPIAUCSL", "label": "CPI Inflation (YoY)", "category": "Inflation",
     "unit": "%", "freq": "Monthly", "transform": "yoy",
     "desc": "Headline consumer price inflation vs one year ago — the most watched inflation gauge."},
    {"id": "CPILFESL", "label": "Core CPI Inflation (YoY)", "category": "Inflation",
     "unit": "%", "freq": "Monthly", "transform": "yoy",
     "desc": "CPI excluding food and energy; smoother signal of underlying inflation pressure."},
    {"id": "PCEPI", "label": "PCE Inflation (YoY)", "category": "Inflation",
     "unit": "%", "freq": "Monthly", "transform": "yoy",
     "desc": "Personal Consumption Expenditures price index — the Federal Reserve's preferred inflation measure."},
    {"id": "PCEPILFE", "label": "Core PCE Inflation (YoY)", "category": "Inflation",
     "unit": "%", "freq": "Monthly", "transform": "yoy",
     "desc": "Core PCE excluding food and energy; primary input to Fed policy decisions."},
    # Labor market
    {"id": "UNRATE", "label": "Unemployment Rate", "category": "Labor Market",
     "unit": "%", "freq": "Monthly", "transform": "level",
     "desc": "Civilian unemployment rate; rises in recessions and cools when the labor market tightens."},
    {"id": "PAYEMS", "label": "Nonfarm Payrolls (Monthly Change)", "category": "Labor Market",
     "unit": "k jobs", "freq": "Monthly", "transform": "diff",
     "desc": "Monthly change in total nonfarm employment (thousands of jobs)."},
    {"id": "ICSA", "label": "Initial Jobless Claims", "category": "Labor Market",
     "unit": "claims", "freq": "Weekly", "transform": "level",
     "desc": "Weekly new unemployment benefit claims — a timely leading indicator of labor market stress."},
    # Growth
    {"id": "GDPC1", "label": "Real GDP Growth (QoQ annualized)", "category": "Growth",
     "unit": "%", "freq": "Quarterly", "transform": "qoq_ann",
     "desc": "US real GDP growth quarter-over-quarter at an annualized rate."},
    {"id": "INDPRO", "label": "Industrial Production (YoY)", "category": "Growth",
     "unit": "%", "freq": "Monthly", "transform": "yoy",
     "desc": "Output of manufacturing, mining and utilities vs a year ago."},
    {"id": "RSAFS", "label": "Retail Sales (YoY)", "category": "Growth",
     "unit": "%", "freq": "Monthly", "transform": "yoy",
     "desc": "Retail sales vs a year ago — a key gauge of consumer spending."},
    {"id": "HOUST", "label": "Housing Starts (thousands, SAAR)", "category": "Growth",
     "unit": "k units", "freq": "Monthly", "transform": "level",
     "desc": "New residential construction starts; sensitive to interest rates and the economic cycle."},
    # Sentiment & markets
    {"id": "UMCSENT", "label": "Consumer Sentiment", "category": "Sentiment & Markets",
     "unit": "index", "freq": "Monthly", "transform": "level",
     "desc": "University of Michigan consumer sentiment index; leads consumer spending."},
    {"id": "VIXCLS", "label": "VIX Volatility Index", "category": "Sentiment & Markets",
     "unit": "index", "freq": "Daily", "transform": "level",
     "desc": "Implied volatility of S&P 500 options — the market's 'fear gauge'."},
    {"id": "DCOILWTICO", "label": "WTI Crude Oil Price", "category": "Sentiment & Markets",
     "unit": "$/bbl", "freq": "Daily", "transform": "level",
     "desc": "US benchmark crude oil price; affects inflation, energy stocks and commodities."},
    {"id": "DTWEXBGS", "label": "US Dollar Index (Broad)", "category": "Sentiment & Markets",
     "unit": "index", "freq": "Daily", "transform": "level",
     "desc": "Trade-weighted value of the US dollar against major trading partners."},
]

MACRO_META = {m["id"]: m for m in MACRO_SERIES}
MACRO_CATEGORIES = ["Interest Rates", "Inflation", "Labor Market", "Growth", "Sentiment & Markets"]
KEY_MACRO = ["DFF", "DGS10", "T10Y3M", "CPIAUCSL", "PCEPILFE", "UNRATE", "PAYEMS", "GDPC1"]


def _transform(df, transform, freq):
    dates = pd.to_datetime(df["date"], errors="coerce")
    vals = pd.to_numeric(df["value"], errors="coerce")
    s = pd.Series(vals.values, index=dates)
    s = s.dropna()
    s = s[~s.index.isna()].sort_index()
    s = s[~s.index.duplicated(keep="last")]
    if transform == "yoy":
        if freq == "Monthly":
            periods = 12
        elif freq == "Quarterly":
            periods = 4
        elif freq == "Weekly":
            periods = 52
        elif freq == "Daily":
            periods = 252
        else:
            periods = 12
        out = (s / s.shift(periods) - 1.0) * 100.0
    elif transform == "qoq_ann":
        out = ((s / s.shift(1)) ** 4 - 1.0) * 100.0
    elif transform == "diff":
        out = s.diff()
    else:
        out = s
    out = out.replace([np.inf, -np.inf], np.nan).dropna()
    return out


def fetch_fred_series(sid, timeout=20):
    r = requests.get(FRED_CSV.format(sid=sid), timeout=timeout,
                     headers={"User-Agent": "Mozilla/5.0 AF5353Simulation/1.0"})
    r.raise_for_status()
    df = pd.read_csv(io.StringIO(r.text))
    cols = list(df.columns)
    date_col = "observation_date" if "observation_date" in cols else cols[0]
    val_col = sid if sid in cols else cols[1]
    df = df.rename(columns={date_col: "date", val_col: "value"})
    return df[["date", "value"]]


def _local_parquet_fallback(sid, meta):
    """Fallback if FRED network fails and local macro_rotation parquet exists."""
    p = Path(r"C:\Users\lintzhang\Downloads\FRED_indicators\fred_indicators_monthly.parquet")
    if not p.exists():
        return None
    try:
        df = pd.read_parquet(p)
        if sid not in df.columns:
            return None
        tmp = pd.DataFrame({"date": pd.to_datetime(df["date"]).dt.strftime("%Y-%m-%d"), "value": df[sid]})
        return tmp
    except Exception:
        return None


def get_macro_indicator(conn, sid, force=False):
    meta = MACRO_META.get(sid)
    if meta is None:
        return None
    key = f"macro:{sid}"
    if not force:
        cached = market_extras.cache_get(conn, key, int(config.CACHE_MACRO_HOURS * 60))
        if cached is not None:
            return cached
    raw = None
    err = None
    try:
        raw = fetch_fred_series(sid)
    except Exception as e:
        err = f"{type(e).__name__}: {e}"
    if (raw is None or raw.empty):
        fb = _local_parquet_fallback(sid, meta)
        if fb is not None and not fb.empty:
            raw = fb
            err = None
    if raw is None or raw.empty:
        stale = market_extras.cache_get(conn, key, 60 * 24 * 365)
        if stale:
            stale["stale"] = True
            return stale
        return {"id": sid, **meta, "error": err or "No data available", "dates": [], "values": [],
                "latest": None, "previous": None, "change": None, "latest_date": None}
    try:
        out = _transform(raw, meta["transform"], meta["freq"])
    except Exception as e:
        return {"id": sid, **meta, "error": f"transform error: {e}", "dates": [], "values": [],
                "latest": None, "previous": None, "change": None, "latest_date": None}
    if len(out):
        out = out[out.index >= pd.Timestamp("2012-01-01")]
    dates = [d.strftime("%Y-%m-%d") for d in out.index]
    values = [float(v) for v in out.values]
    latest = values[-1] if values else None
    previous = values[-2] if len(values) > 1 else None
    change = (latest - previous) if (latest is not None and previous is not None) else None
    payload = {
        "id": sid, "label": meta["label"], "category": meta["category"], "unit": meta["unit"],
        "freq": meta["freq"], "transform": meta["transform"], "desc": meta["desc"],
        "dates": dates, "values": values, "latest": latest, "previous": previous,
        "change": change, "latest_date": dates[-1] if dates else None,
        "prev_date": dates[-2] if len(dates) > 1 else None,
        "fetched_at": market_extras._now().strftime("%Y-%m-%d %H:%M UTC"),
    }
    market_extras.cache_set(conn, key, payload)
    return payload


def get_all_macro(conn, force=False, ids=None):
    ids = ids or [m["id"] for m in MACRO_SERIES]
    return {sid: get_macro_indicator(conn, sid, force=force) for sid in ids}


def format_macro_value(payload, value=None):
    v = payload.get("latest") if value is None else value
    if v is None:
        return "n/a"
    unit = payload.get("unit")
    if unit == "%":
        return f"{v:,.2f}%"
    if unit == "$/bbl":
        return f"${v:,.2f}"
    if unit == "k jobs":
        return f"{v:+,.0f}k"
    if unit == "claims":
        return f"{v:,.0f}"
    if unit == "k units":
        return f"{v:,.0f}k"
    if unit == "pp":
        return f"{v:+,.2f} pp"
    return f"{v:,.2f}"
