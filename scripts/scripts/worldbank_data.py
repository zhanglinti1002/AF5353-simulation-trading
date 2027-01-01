"""World Bank World Development Indicators for the Global Macro country ranking page."""

from __future__ import annotations

import requests

import config
import market_extras

WB_BASE = "https://api.worldbank.org/v2"
HEADERS = {"User-Agent": "Mozilla/5.0 AF5353Simulation/1.0"}

WORLD_BANK_INDICATORS = {
    "NY.GDP.MKTP.CD": {"label": "GDP (current US$)", "unit": "USD", "format": "usd_big"},
    "NY.GDP.PCAP.CD": {"label": "GDP per capita (current US$)", "unit": "USD", "format": "usd"},
    "NY.GDP.MKTP.KD.ZG": {"label": "GDP growth (annual %)", "unit": "%", "format": "pct"},
    "FP.CPI.TOTL.ZG": {"label": "Inflation, consumer prices (annual %)", "unit": "%", "format": "pct"},
    "SP.POP.TOTL": {"label": "Population, total", "unit": "people", "format": "int"},
    "SL.UEM.TOTL.ZS": {"label": "Unemployment rate (% of labor force)", "unit": "%", "format": "pct"},
    "SP.DYN.LE00.IN": {"label": "Life expectancy at birth (years)", "unit": "years", "format": "num1"},
    "GC.DOD.TOTL.GD.ZS": {"label": "Central government debt (% of GDP)", "unit": "%", "format": "pct"},
    "NE.EXP.GNFS.ZS": {"label": "Exports (% of GDP)", "unit": "%", "format": "pct"},
    "GC.TAX.TOTL.GD.ZS": {"label": "Tax revenue (% of GDP)", "unit": "%", "format": "pct"},
    "IT.NET.USER.ZS": {"label": "Individuals using the Internet (% of population)", "unit": "%", "format": "pct"},
    "SE.TER.ENRR": {"label": "Tertiary school enrollment (% gross)", "unit": "%", "format": "pct"},
    "EN.GHG.CO2.PC.CE.AR5": {"label": "CO2 emissions (metric tons per capita, AR5)", "unit": "t", "format": "num1"},
    "SP.DYN.TFRT.IN": {"label": "Fertility rate (births per woman)", "unit": "births", "format": "num1"},
    "SI.POV.GINI": {"label": "Gini index", "unit": "index", "format": "num1"},
    "NY.GDP.PCAP.PP.CD": {"label": "GDP per capita, PPP (current international $)", "unit": "intl$", "format": "usd"},
    "BX.KLT.DINV.WD.GD.ZS": {"label": "Foreign direct investment, net inflows (% of GDP)", "unit": "%", "format": "pct"},
    "SL.TLF.CACT.ZS": {"label": "Labor force participation rate (% of population 15+)", "unit": "%", "format": "pct"},
}


def _get_countries(conn, force=False):
    key = "wb:countries"
    if not force:
        cached = market_extras.cache_get(conn, key, int(config.CACHE_WORLD_BANK_HOURS * 60))
        if cached is not None:
            return cached
    try:
        r = requests.get(f"{WB_BASE}/country", params={"format": "json", "per_page": 400},
                         headers=HEADERS, timeout=20)
        r.raise_for_status()
        js = r.json()
        out = {}
        for c in (js[1] or []):
            if not isinstance(c, dict):
                continue
            iso3 = c.get("id")
            region = (c.get("region") or {}).get("value", "")
            if not iso3 or iso3 == "XK" and False:
                continue
            if region == "Aggregates":
                continue
            out[iso3] = c.get("name") or iso3
        market_extras.cache_set(conn, key, out)
        return out
    except Exception:
        cached = market_extras.cache_get(conn, key, 60 * 24 * 365)
        return cached or {}


def get_wb_indicator(conn, code, force=False):
    meta = WORLD_BANK_INDICATORS.get(code)
    if meta is None:
        return None, None
    key = f"wb:{code}"
    if not force:
        cached = market_extras.cache_get(conn, key, int(config.CACHE_WORLD_BANK_HOURS * 60))
        if cached is not None:
            return cached, meta
    try:
        countries = _get_countries(conn, force=force)
        r = requests.get(f"{WB_BASE}/country/all/indicator/{code}",
                         params={"format": "json", "per_page": 20000, "date": "2000:2026"},
                         headers=HEADERS, timeout=30)
        r.raise_for_status()
        js = r.json()
        data = js[1] if isinstance(js, list) and len(js) > 1 and js[1] else []
        rows = []
        for row in data:
            if not isinstance(row, dict):
                continue
            val = row.get("value")
            if val is None:
                continue
            iso3 = row.get("countryiso3code") or (row.get("country") or {}).get("id")
            if not iso3 or iso3 not in countries:
                continue
            try:
                yr = int(row.get("date"))
                v = float(val)
            except Exception:
                continue
            rows.append([iso3, countries.get(iso3, (row.get("country") or {}).get("value", iso3)), yr, v])
        years = sorted({r[2] for r in rows}, reverse=True)
        payload = {
            "code": code, "label": meta["label"], "unit": meta["unit"],
            "rows": rows, "years": years, "latest_year": years[0] if years else None,
            "fetched_at": market_extras._now().strftime("%Y-%m-%d %H:%M UTC"),
        }
        if rows:
            market_extras.cache_set(conn, key, payload)
        return payload, meta
    except Exception:
        stale = market_extras.cache_get(conn, key, 60 * 24 * 365)
        if stale:
            stale["stale"] = True
            return stale, meta
        return {"code": code, "label": meta["label"], "unit": meta["unit"], "rows": [], "years": [],
                "latest_year": None, "error": "World Bank data unavailable"}, meta


def format_wb_value(v, fmt):
    if v is None:
        return "n/a"
    if fmt == "usd_big":
        if abs(v) >= 1e12:
            return f"${v/1e12:,.2f}T"
        if abs(v) >= 1e9:
            return f"${v/1e9:,.1f}B"
        if abs(v) >= 1e6:
            return f"${v/1e6:,.1f}M"
        return f"${v:,.0f}"
    if fmt == "usd":
        return f"${v:,.0f}"
    if fmt == "pct":
        return f"{v:,.2f}%"
    if fmt == "int":
        return f"{v:,.0f}"
    if fmt == "num1":
        return f"{v:,.1f}"
    return f"{v:,.2f}"
