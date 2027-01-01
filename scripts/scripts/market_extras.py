"""Market extras: asset indicators, fundamentals (yfinance + SEC fallback),
and news feeds (RSS + yfinance), all cached in the `asset_cache` table.
"""

from __future__ import annotations

import hashlib
import html
import json
import math
import re
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode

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


def price_history(conn, ticker, days=365, ohlc=False):
    limit = int(days)
    if ohlc:
        rows = conn.execute(
            "SELECT date, open, high, low, close, adj_close, volume FROM prices WHERE ticker=? ORDER BY date DESC LIMIT ?",
            (ticker, limit)).fetchall()
        if not rows:
            return pd.DataFrame(columns=["date", "open", "high", "low", "close", "adj_close", "volume"])
        df = pd.DataFrame([db._rowdict(r) for r in rows]).iloc[::-1].reset_index(drop=True)
        for c in ("open", "high", "low", "close", "adj_close", "volume"):
            df[c] = pd.to_numeric(df[c], errors="coerce")
        # fill missing OHLC from close as a defensive fallback
        for c in ("open", "high", "low"):
            df[c] = df[c].fillna(df["close"])
        return df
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
        desc = g("description")
        desc = re.sub(r"<[^>]+>", " ", html.unescape(desc))
        desc = re.sub(r"\s+", " ", desc).strip()
        out.append({
            "title": title, "link": link, "source": source or default_source,
            "published": dt.strftime("%Y-%m-%d %H:%M UTC") if dt else (pub or ""),
            "ts": dt.isoformat() if dt else "",
            "description": desc[:1500],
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

# ---------------------------------------------------------------------------
# News summarization / importance highlighting (extractive, free)
# ---------------------------------------------------------------------------
HIGH_IMPACT = [
    "federal reserve", "fed", "interest rate", "rate cut", "rate hike", "inflation",
    "cpi", "tariff", "trade war", "recession", "gdp", "jobs report", "payrolls",
    "unemployment", "earnings", "guidance", "oil", "opec", "bond yields",
    "treasury yields", "default", "debt ceiling", "bank crisis", "war", "sanctions",
]
MEDIUM_IMPACT = [
    "stocks", "equities", "bonds", "gold", "dollar", "euro", "yen", "china",
    "europe", "asia", "chip", "semiconductor", "artificial intelligence", "ai",
    "nvidia", "apple", "tesla", "microsoft", "amazon", "google", "meta",
    "merger", "acquisition", "ipo", "dividend", "buyback", "ecb", "boj",
    "bank of japan", "jobs", "retail sales", "housing", "consumer", "manufacturing",
    "pmi", "crypto", "bitcoin", "forecast", "outlook",
]
ALL_KEYWORDS = HIGH_IMPACT + MEDIUM_IMPACT


def _strip_html(text):
    s = html.unescape(str(text or ""))
    s = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", s, flags=re.I | re.S)
    s = re.sub(r"<[^>]+>", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def _fetch_article_text(url, timeout=4):
    if not url:
        return ""
    try:
        r = requests.get(url, headers={"User-Agent": UA}, timeout=timeout)
        if r.status_code != 200:
            return ""
        txt = r.text
        paras = re.findall(r"<p[^>]*>(.*?)</p>", txt, flags=re.I | re.S)
        clean = []
        for p in paras:
            s = _strip_html(p)
            if len(s) >= 40:
                clean.append(s)
            if sum(len(x) for x in clean) > 3600:
                break
        return " ".join(clean)[:4500]
    except Exception:
        return ""


def _kw_in(kw, text_low):
    return bool(re.search(r"(?<![a-z])" + re.escape(kw.lower()) + r"(?![a-z])", text_low))


def google_ai_search_url(title, summary="", extra=""):
    """Build a Google AI Mode search URL (free Google Search AI page, no Gemini app)."""
    parts = [str(title or "").strip()]
    if summary:
        parts.append(str(summary).strip())
    if extra:
        parts.append(str(extra).strip())
    q = " ".join(p for p in parts if p)[:420]
    return "https://www.google.com/search?" + urlencode({"q": q, "udm": "50", "hl": "en"})


def _summarize_text(title, raw_text, max_sentences=4):
    text = _strip_html(raw_text)
    if len(text) < 60:
        return "", []
    parts = re.split(r"(?<=[.!?])\s+", text)
    sents = [s.strip() for s in parts if 35 <= len(s.strip()) <= 360]
    if not sents:
        return text[:320], []
    low_title = str(title or "").lower()
    scored = []
    for i, s in enumerate(sents[:24]):
        low = s.lower()
        score = 0.0
        for kw in HIGH_IMPACT:
            if _kw_in(kw, low):
                score += 2.0
        for kw in MEDIUM_IMPACT:
            if _kw_in(kw, low):
                score += 1.0
        if re.search(r"\d+(\.\d+)?%|\$\d", s):
            score += 0.5
        if i < 2:
            score += 0.7
        if any(_kw_in(k, low_title) for k in HIGH_IMPACT):
            score += 0.4
        score -= max(0, len(s) - 240) / 500.0
        scored.append((score, i, s))
    top = sorted(scored, key=lambda x: (-x[0], x[1]))[:max_sentences]
    top = sorted(top, key=lambda x: x[1])
    # build summary up to ~780 chars (about 110-140 words)
    chosen = []
    total = 0
    for _, _, s in top:
        if chosen and total + len(s) > 780:
            continue
        chosen.append(s)
        total += len(s)
    summary = " ".join(chosen)
    if len(summary) > 820:
        summary = summary[:817].rsplit(" ", 1)[0] + "..."
    combined = (str(title or "") + " " + summary).lower()
    highlights = []
    for kw in ALL_KEYWORDS:
        if _kw_in(kw, combined) and kw not in highlights:
            highlights.append(kw)
    return summary, highlights[:8]


def _importance(title, summary, highlights):
    t = str(title or "").lower()
    s = str(summary or "").lower()
    score = 0
    for kw in HIGH_IMPACT:
        if _kw_in(kw, t):
            score += 2
        elif _kw_in(kw, s):
            score += 1
    if len(highlights) >= 3:
        score += 1
    if score >= 3:
        return "High"
    if score >= 1:
        return "Medium"
    return "Low"


def _enrich_item(item, fetch_text=True):
    """Return (summary, highlights, importance) for a news item (no DB access)."""
    title = item.get("title") or ""
    desc = item.get("description") or item.get("summary") or ""
    text = desc
    if len(_strip_html(text)) < 260 and fetch_text and item.get("link"):
        art = _fetch_article_text(item.get("link"))
        if art and len(art) > len(_strip_html(text)):
            text = art
    summary, highlights = _summarize_text(title, text)
    if len(summary.split()) < 55 and fetch_text and item.get("link"):
        art = _fetch_article_text(item.get("link"), timeout=6)
        if art and len(art) > len(_strip_html(text)) + 40:
            s2, h2 = _summarize_text(title, art)
            if len(s2.split()) >= len(summary.split()):
                summary, highlights = s2, h2
    if not summary:
        summary = _strip_html(desc)[:320]
        combined = (title + " " + summary).lower()
        highlights = [kw for kw in ALL_KEYWORDS if _kw_in(kw, combined)][:8]
    imp = _importance(title, summary, highlights)
    return summary, highlights, imp


def _enrich_news_items(conn, items, max_items=12, force=False):
    test_items = [dict(it) for it in items[:max_items]]
    # cache lookup
    need = []
    for it in test_items:
        link = it.get("link") or it.get("title") or ""
        key = "newssumv2:" + hashlib.sha1(link.encode("utf-8", "ignore")).hexdigest()
        it["_cache_key"] = key
        cached = None if force else cache_get(conn, key, 60 * 24)
        if cached:
            it["summary"] = cached.get("summary", "")
            it["highlights"] = cached.get("highlights", [])
            it["importance"] = cached.get("importance", "Low")
        else:
            need.append(it)

    def work(it):
        return it["_cache_key"], _enrich_item(it)

    if need:
        with ThreadPoolExecutor(max_workers=4) as ex:
            results = list(ex.map(work, need))
        for key, (summary, highlights, imp) in results:
            payload = {"summary": summary, "highlights": highlights, "importance": imp}
            cache_set(conn, key, payload)
        for it in need:
            key = it["_cache_key"]
            payload = cache_get(conn, key, 60 * 24 * 7) or {}
            it["summary"] = payload.get("summary", "")
            it["highlights"] = payload.get("highlights", [])
            it["importance"] = payload.get("importance", "Low")
    for it in test_items:
        it.pop("_cache_key", None)
    return test_items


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
        enriched = _enrich_news_items(conn, items, max_items=min(len(items), 20), force=force)
        rich = [it for it in enriched if len(str(it.get("summary") or "").split()) >= 30]
        short = [it for it in enriched if len(str(it.get("summary") or "").split()) < 30]
        items = (rich + short)[:limit]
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
                desc = content.get("summary") or content.get("description") or ""
            else:
                title = n.get("title") or ""
                link = n.get("link") or ""
                source = n.get("publisher") or "Yahoo Finance"
                pub = n.get("providerPublishTime")
                if isinstance(pub, (int, float)):
                    pub = datetime.fromtimestamp(pub, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                desc = n.get("summary") or n.get("description") or ""
            dt = _parse_ts(pub)
            if title:
                items.append({"title": title, "link": link, "source": source,
                              "published": dt.strftime("%Y-%m-%d %H:%M UTC") if dt else str(pub or ""),
                              "ts": dt.isoformat() if dt else "",
                              "description": _strip_html(desc)[:600]})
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
        enriched = _enrich_news_items(conn, items, max_items=min(len(items), 12), force=force)
        rich = [it for it in enriched if len(str(it.get("summary") or "").split()) >= 20]
        short = [it for it in enriched if len(str(it.get("summary") or "").split()) < 20]
        items = (rich + short)[:limit]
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
        # company background fields
        "longBusinessSummary", "fullTimeEmployees", "city", "state", "website", "address1",
        "phone", "exchange", "legalType", "fundInceptionDate",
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


def get_company_profile(conn, ticker, asset_row=None, force=False):
    """Return company background / ETF profile fields from cached fundamentals."""
    ticker = ticker.upper()
    f = get_fundamentals(conn, ticker, asset_row=asset_row, force=force)
    return f or {}


# yfinance field -> display label; pct_fields are fractions (0.25 = 25%)
PEER_METRICS = [
    ("trailingPE", "P/E (TTM)", "num"),
    ("forwardPE", "Forward P/E", "num"),
    ("priceToBook", "P/B", "num"),
    ("priceToSalesTrailing12Months", "P/S", "num"),
    ("enterpriseToEbitda", "EV/EBITDA", "num"),
    ("returnOnEquity", "ROE", "pct"),
    ("returnOnAssets", "ROA", "pct"),
    ("grossMargins", "Gross Margin", "pct"),
    ("operatingMargins", "Operating Margin", "pct"),
    ("profitMargins", "Net Margin", "pct"),
    ("debtToEquity", "Debt/Equity", "num"),
    ("revenueGrowth", "Revenue Growth", "pct"),
    ("earningsGrowth", "Earnings Growth", "pct"),
    ("dividendYield", "Dividend Yield", "pct_direct"),
    ("marketCap", "Market Cap", "usd_big"),
    ("beta", "Beta", "num"),
    ("recommendationMean", "Analyst Rating (1=Buy, 5=Sell)", "num"),
]


def get_peer_ratios(conn, ticker, force=False):
    """Fetch financial ratios for peer companies in the same industry group."""
    ticker = ticker.upper()
    peers = list(config.STOCK_PEERS.get(ticker, [ticker]))
    if ticker not in peers:
        peers.insert(0, ticker)
    rows = []
    for tk in peers:
        try:
            f = get_fundamentals(conn, tk, force=force)
        except Exception:
            f = {}
        row = {"Ticker": tk, "Company": f.get("longName") or f.get("shortName") or tk}
        for key, label, kind in PEER_METRICS:
            row[label] = f.get(key)
        row["_sector"] = f.get("sector")
        row["_industry"] = f.get("industry")
        rows.append(row)
    return rows


def peer_label(rows, ticker):
    r = next((x for x in rows if x["Ticker"] == ticker.upper()), None)
    if r and (r.get("_industry") or r.get("_sector")):
        return r.get("_industry") or r.get("_sector")
    return ""


