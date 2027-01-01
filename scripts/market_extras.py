"""Market extras: asset indicators, fundamentals (yfinance + SEC fallback),
and news feeds (RSS + yfinance), all cached in the `asset_cache` table.
"""

from __future__ import annotations

import json
import math
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone

import pandas as pd
import requests

import config
import db

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AF5353Simulation/1.0"
SEC_UA = "AF5353 Simulation Trading admin@placeholder.polyu.hk"


def _now():
    return datetime.now(timezone.utc)


def _parse_ts(s):
    if not s:
        return None
    s = str(s).strip()
    for fmt in ("%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%d %H:%M:%S%z",
                "%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            dt = datetime.strptime(s, fmt)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.astimezone(timezone.utc)
        except Exception:
            pass
    try:
        from email.utils import parsedate_to_datetime
        dt = parsedate_to_datetime(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        return None


# ---------------------------------------------------------------------------
# Cache
# ---------------------------------------------------------------------------
def cache_get(conn, key, ttl_minutes):
    try:
        row = conn.execute("SELECT payload_json, updated_at FROM asset_cache WHERE cache_key=?",
                           (key,)).fetchone()
    except Exception:
        return None
    if not row:
        return None
    ts = _parse_ts(row["updated_at"])
    if ts is None or (_now() - ts) > timedelta(minutes=ttl_minutes):
        return None
    try:
        return json.loads(row["payload_json"])
    except Exception:
        return None


def cache_set(conn, key, payload):
    try:
        conn.execute(
            "INSERT OR REPLACE INTO asset_cache (cache_key, payload_json, updated_at) VALUES (?,?,?)",
            (key, json.dumps(payload, default=str), _now().strftime("%Y-%m-%dT%H:%M:%SZ")),
        )
        conn.commit()
    except Exception:
        try:
            conn.rollback()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Asset overrides (manual ETF metadata etc.)
# ---------------------------------------------------------------------------
def get_asset_override(conn, ticker):
    raw = db.get_setting(conn, f"asset_override:{ticker}", "")
    if not raw:
        return {}
    try:
        return json.loads(raw)
    except Exception:
        return {}


def set_asset_override(conn, ticker, data: dict):
    db.set_setting(conn, f"asset_override:{ticker}", json.dumps(data or {}))


# ---------------------------------------------------------------------------
# Indicators
# ---------------------------------------------------------------------------
def asset_indicators(conn, ticker, asof=None, sma=None, lma=None):
    sma = int(sma or config.SMA_DEFAULT)
    lma = int(lma or config.LMA_DEFAULT)
    need = max(252, sma, lma) + 5
    if asof:
        rows = conn.execute(
            "SELECT date, close, adj_close FROM prices WHERE ticker=? AND date<=? ORDER BY date DESC LIMIT ?",
            (ticker, str(asof), need)).fetchall()
    else:
        rows = conn.execute(
            "SELECT date, close, adj_close FROM prices WHERE ticker=? ORDER BY date DESC LIMIT ?",
            (ticker, need)).fetchall()
    if not rows:
        return None
    rows = [db._rowdict(r) for r in rows]
    closes = [float(r["close"]) for r in rows]
    adj = [float(r["adj_close"]) if r.get("adj_close") not in (None, "") else float(r["close"]) for r in rows]
    latest_close = closes[0]
    latest_date = rows[0]["date"]
    def avg(arr, n):
        return sum(arr[:n]) / n if len(arr) >= n else None
    sma_val = avg(closes, sma)
    lma_val = avg(closes, lma)
    def ret(n):
        if len(adj) > n and adj[n] > 0:
            return adj[0] / adj[n] - 1.0
        return None
    high_52w = max(closes[:252]) if closes else None
    low_52w = min(closes[:252]) if closes else None
    asset = db.get_asset(conn, ticker) or {}
    spread_bps = float(asset.get("spread_bps") or config.DEFAULT_SPREAD_BPS)
    half = spread_bps / 20000.0
    return {
        "ticker": ticker, "date": latest_date, "latest_close": latest_close,
        "sma": sma_val, "sma_window": sma, "lma": lma_val, "lma_window": lma,
        "sma_signal": ("Above SMA" if sma_val and latest_close > sma_val else
                       ("Below SMA" if sma_val else None)),
        "lma_signal": ("Above LMA" if lma_val and latest_close > lma_val else
                       ("Below LMA" if lma_val else None)),
        "return_3m": ret(config.RETURN_3M_DAYS), "return_6m": ret(config.RETURN_6M_DAYS),
        "high_52w": high_52w, "low_52w": low_52w,
        "pct_from_52w_high": (latest_close / high_52w - 1.0) if high_52w else None,
        "spread_bps": spread_bps,
        "bid": latest_close * (1.0 - half), "ask": latest_close * (1.0 + half),
    }


def price_history(conn, ticker, days=365):
    limit = int(days)
    rows = conn.execute(
        "SELECT date, close, adj_close FROM prices WHERE ticker=? ORDER BY date DESC LIMIT ?",
        (ticker, limit)).fetchall()
    if not rows:
        return pd.DataFrame(columns=["date", "close", "adj_close"])
    df = pd.DataFrame([db._rowdict(r) for r in rows]).iloc[::-1].reset_index(drop=True)
    df["close"] = pd.to_numeric(df["close"], errors="coerce")
    df["adj_close"] = pd.to_numeric(df["adj_close"], errors="coerce")
    return df


# ---------------------------------------------------------------------------
# News
# ---------------------------------------------------------------------------
def _parse_rss(xml_text, default_source="", limit=30):
    out = []
    try:
        root = ET.fromstring(xml_text.encode("utf-8") if isinstance(xml_text, str) else xml_text)
    except Exception:
        return out
    items = root.findall(".//item")
    for it in items:
        def g(tag):
            el = it.find(tag)
            return (el.text or "").strip() if el is not None and el.text else ""
        title = g("title")
        link = g("link")
        if not title or not link:
            continue
        src_el = it.find("source")
        source = (src_el.text.strip() if src_el is not None and src_el.text else default_source)
        pub = g("pubDate") or g("date")
        dt = _parse_ts(pub)
        out.append({
            "title": title, "link": link, "source": source or default_source,
            "published": dt.strftime("%Y-%m-%d %H:%M UTC") if dt else (pub or ""),
            "ts": dt.isoformat() if dt else "",
        })
    return out[:limit]


def _clean_news(items, limit=15):
    seen = set()
    cleaned = []
    for it in items:
        t = str(it.get("title") or "").strip()
        if not t:
            continue
        if re.search(r"(Historical Prices|Interactive Stock Chart|Stock Historical Prices)", t, re.I):
            continue
        if re.search(r"\((?:[A-Z]{1,6}\d{6}[PC]\d{8})\)|\b\d+(?:\.\d+)?\s+(?:put|call)\b", t, re.I):
            continue
        # English-only heuristic: require mostly ASCII latin characters
        letters = [c for c in t if c.isalpha()]
        if letters:
            latin = sum(1 for c in letters if ord(c) < 0x0250)
            if latin / len(letters) < 0.8:
                continue
        key = re.sub(r"\W+", "", t.lower())[:120]
        if key in seen:
            continue
        seen.add(key)
        cleaned.append(it)
    cleaned.sort(key=lambda x: x.get("ts") or "", reverse=True)
    return cleaned[:limit]


MARKET_FEEDS = [
    ("Yahoo Finance", "https://finance.yahoo.com/news/rssindex"),
    ("CNBC", "https://www.cnbc.com/id/100003114/device/rss/rss.html"),
    ("MarketWatch", "https://feeds.content.dowjones.io/public/rss/mw_topstories"),
]


def get_market_news(conn, limit=12, force=False):
    key = "news:market"
    if not force:
        cached = cache_get(conn, key, config.CACHE_NEWS_MINUTES)
        if cached is not None:
            return cached[:limit]
    items = []
    for source, url in MARKET_FEEDS:
        try:
            r = requests.get(url, headers={"User-Agent": UA}, timeout=8)
            if r.status_code == 200:
                items.extend(_parse_rss(r.text, source))
        except Exception:
            continue
    items = _clean_news(items, limit=max(limit, 25))
    if items:
        cache_set(conn, key, items)
    else:
        cached = cache_get(conn, key, 60 * 24 * 7)  # stale cache fallback
        if cached:
            return cached[:limit]
    return items[:limit]


def get_asset_news(conn, ticker, limit=12, force=False):
    key = f"news:asset:{ticker.upper()}"
    if not force:
        cached = cache_get(conn, key, config.CACHE_NEWS_MINUTES)
        if cached is not None:
            return cached[:limit]
    items = []
    # 1) yfinance news
    try:
        import yfinance as yf
        raw = yf.Ticker(ticker).news or []
        for n in raw[:25]:
            if not isinstance(n, dict):
                continue
            content = n.get("content") if isinstance(n.get("content"), dict) else None
            if content:
                title = content.get("title") or ""
                link = ((content.get("canonicalUrl") or {}).get("url")
                        if isinstance(content.get("canonicalUrl"), dict) else None) or n.get("link") or ""
                prov = content.get("provider") or {}
                source = prov.get("displayName") if isinstance(prov, dict) else "Yahoo Finance"
                pub = content.get("pubDate") or content.get("displayTime") or ""
            else:
                title = n.get("title") or ""
                link = n.get("link") or ""
                source = n.get("publisher") or "Yahoo Finance"
                pub = n.get("providerPublishTime")
                if isinstance(pub, (int, float)):
                    pub = datetime.fromtimestamp(pub, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            dt = _parse_ts(pub)
            if title:
                items.append({"title": title, "link": link, "source": source,
                              "published": dt.strftime("%Y-%m-%d %H:%M UTC") if dt else str(pub or ""),
                              "ts": dt.isoformat() if dt else ""})
    except Exception:
        pass
    # 2) Google News RSS query (English)
    try:
        q = requests.utils.quote(f"{ticker} stock OR ETF")
        url = f"https://news.google.com/rss/search?q={q}&hl=en-US&gl=US&ceid=US:en"
        r = requests.get(url, headers={"User-Agent": UA}, timeout=8)
        if r.status_code == 200:
            items.extend(_parse_rss(r.text, "Google News", limit=25))
    except Exception:
        pass
    items = _clean_news(items, limit=max(limit, 20))
    if items:
        cache_set(conn, key, items)
    else:
        cached = cache_get(conn, key, 60 * 24 * 7)
        if cached:
            return cached[:limit]
    return items[:limit]


# ---------------------------------------------------------------------------
# Fundamentals
# ---------------------------------------------------------------------------
def _f(v):
    try:
        if v is None:
            return None
        x = float(v)
        if math.isnan(x) or math.isinf(x):
            return None
        return x
    except Exception:
        return None


def _sec_fundamentals(ticker):
    """Best-effort SEC EDGAR XBRL fallback for US-listed stocks."""
    try:
        r = requests.get("https://www.sec.gov/files/company_tickers.json",
                         headers={"User-Agent": SEC_UA}, timeout=8)
        if r.status_code != 200:
            return {}
        data = r.json()
        cik = None
        for _, row in data.items():
            if str(row.get("ticker", "")).upper() == ticker.upper():
                cik = int(row["cik_str"])
                break
        if not cik:
            return {}
        url = f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik:010d}.json"
        r2 = requests.get(url, headers={"User-Agent": SEC_UA}, timeout=10)
        if r2.status_code != 200:
            return {}
        facts = r2.json().get("facts", {}).get("us-gaap", {})
        def latest(tag):
            node = facts.get(tag)
            if not node:
                return None
            units = node.get("units", {})
            for unit in ("USD", "USD/shares", "shares"):
                if unit in units and units[unit]:
                    vals = sorted(units[unit], key=lambda x: x.get("end", ""))
                    for v in reversed(vals):
                        if v.get("form") in ("10-K", "10-Q") and v.get("val") is not None:
                            return _f(v["val"])
            return None
        rev = latest("RevenueFromContractWithCustomerExcludingAssessedTax") or latest("Revenues")
        ni = latest("NetIncomeLoss")
        equity = latest("StockholdersEquity")
        assets = latest("Assets")
        liab = latest("Liabilities")
        eps = latest("EarningsPerShareDiluted")
        out = {"source": "SEC EDGAR XBRL", "totalRevenue": rev, "netIncome": ni,
               "totalAssets": assets, "totalLiabilities": liab, "trailingEps": eps}
        if ni is not None and equity and equity > 0:
            out["returnOnEquity"] = ni / equity
        if ni is not None and assets and assets > 0:
            out["returnOnAssets"] = ni / assets
        if liab is not None and equity and equity > 0:
            out["debtToEquity"] = liab / equity
        if ni is not None and rev and rev > 0:
            out["profitMargins"] = ni / rev
        return {k: v for k, v in out.items() if v is not None}
    except Exception:
        return {}


def _parse_yf_info(info, ticker):
    keys = [
        "longName", "shortName", "quoteType", "sector", "industry", "country", "currency",
        "marketCap", "enterpriseValue", "trailingPE", "forwardPE", "priceToBook",
        "priceToSalesTrailing12Months", "enterpriseToEbitda", "enterpriseToRevenue",
        "returnOnEquity", "returnOnAssets", "profitMargins", "grossMargins",
        "operatingMargins", "ebitdaMargins", "debtToEquity", "currentRatio", "quickRatio",
        "beta", "dividendYield", "dividendRate", "payoutRatio", "trailingEps", "forwardEps",
        "fiftyTwoWeekHigh", "fiftyTwoWeekLow", "currentPrice", "regularMarketPrice",
        "previousClose", "targetMeanPrice", "targetHighPrice", "targetLowPrice",
        "targetMedianPrice", "recommendationMean", "recommendationKey",
        "numberOfAnalystOpinions", "totalRevenue", "revenueGrowth", "earningsGrowth",
        "freeCashflow", "operatingCashflow", "totalCash", "totalDebt",
        # ETF fields
        "totalAssets", "netExpenseRatio", "annualReportExpenseRatio", "expenseRatio",
        "yield", "fundFamily", "category", "navPrice", "ytdReturn", "inceptionDate",
        "averageVolume", "averageDailyVolume10Day", "fiftyDayAverage", "twoHundredDayAverage",
    ]
    out = {"source": "Yahoo Finance (yfinance)"}
    for k in keys:
        if k in info and info[k] is not None:
            v = info[k]
            if isinstance(v, (int, float)):
                fv = _f(v)
                if fv is not None:
                    out[k] = fv
            else:
                out[k] = v
    return out


def _analyst_details(ticker):
    out = {}
    try:
        import yfinance as yf
        t = yf.Ticker(ticker)
        try:
            rec = t.recommendations
            if rec is not None and hasattr(rec, "empty") and not rec.empty:
                rec = rec.tail(5)
                out["rating_history"] = rec.reset_index().astype(str).to_dict(orient="records")
        except Exception:
            pass
        try:
            out["recommendations_summary"] = getattr(t, "recommendations_summary", None).to_dict(orient="records") if getattr(t, "recommendations_summary", None) is not None else None
        except Exception:
            pass
        try:
            ud = t.upgrades_downgrades
            if ud is not None and hasattr(ud, "empty") and not ud.empty:
                ud = ud.reset_index().head(15)
                out["upgrades_downgrades"] = ud.astype(str).to_dict(orient="records")
        except Exception:
            pass
    except Exception:
        pass
    return out


def get_fundamentals(conn, ticker, asset_row=None, force=False):
    ticker = ticker.upper()
    key = f"fund:{ticker}"
    if not force:
        cached = cache_get(conn, key, int(config.CACHE_FUNDAMENTALS_HOURS * 60))
        if cached is not None:
            return _merge_override(conn, ticker, cached)
    asset = asset_row or db.get_asset(conn, ticker) or {}
    is_etf = str(asset.get("asset_type") or "").lower() == "etf"
    data = {"ticker": ticker, "asset_type": asset.get("asset_type"),
            "fetched_at": _now().strftime("%Y-%m-%d %H:%M UTC"), "source": None}
    try:
        import yfinance as yf
        t = yf.Ticker(ticker)
        try:
            info = t.info or {}
        except Exception:
            info = {}
        if info:
            data.update(_parse_yf_info(info, ticker))
            data["source"] = "Yahoo Finance (yfinance)"
        if not is_etf:
            data.update({k: v for k, v in _analyst_details(ticker).items() if v})
            # If key stock fields missing, try SEC EDGAR fallback
            if not info or (data.get("trailingPE") is None and data.get("priceToBook") is None):
                sec = _sec_fundamentals(ticker)
                if sec:
                    for k, v in sec.items():
                        data.setdefault(k, v)
                    data["sec_fallback"] = True
        else:
            # ETF metadata fallback
            if data.get("netExpenseRatio") is None and data.get("annualReportExpenseRatio") is not None:
                data["netExpenseRatio"] = data["annualReportExpenseRatio"]
            if data.get("expenseRatio") is None and data.get("netExpenseRatio") is not None:
                data["expenseRatio"] = data["netExpenseRatio"]
    except Exception as e:
        data["error"] = str(e)
        if not is_etf:
            sec = _sec_fundamentals(ticker)
            if sec:
                data.update(sec)
    cache_set(conn, key, data)
    return _merge_override(conn, ticker, data)


def _merge_override(conn, ticker, data):
    ov = get_asset_override(conn, ticker)
    if not ov:
        return data
    merged = dict(data)
    for k, v in ov.items():
        if v not in (None, ""):
            merged[k] = v
    merged["has_manual_override"] = True
    return merged
