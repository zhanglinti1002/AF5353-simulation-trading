"""DeepSeek LLM integration for news sentiment / market impact and teacher advice."""

from __future__ import annotations

import hashlib
import json
import os
import re
from datetime import datetime, timezone

import requests

import market_extras

BASE_URL = "https://api.deepseek.com/chat/completions"
DEFAULT_MODEL = "deepseek-chat"
SENTIMENT_CACHE_TTL_MIN = 7 * 24 * 60
SENTIMENT_KEY_PREFIX = "sentiv1:"


def _now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def get_api_key():
    key = os.getenv("DEEPSEEK_API_KEY", "").strip()
    if key:
        return key
    try:
        import streamlit as st
        try:
            key = str(st.secrets.get("DEEPSEEK_API_KEY", "") or "").strip()
        except Exception:
            key = ""
        if not key:
            try:
                for sec in st.secrets:
                    try:
                        v = st.secrets[sec]
                        if isinstance(v, dict) and v.get("DEEPSEEK_API_KEY"):
                            key = str(v["DEEPSEEK_API_KEY"]).strip()
                            break
                    except Exception:
                        pass
            except Exception:
                pass
        return key
    except Exception:
        return ""


def get_model():
    m = os.getenv("DEEPSEEK_MODEL", "").strip()
    if m:
        return m
    try:
        import streamlit as st
        m = str(st.secrets.get("DEEPSEEK_MODEL", "") or "").strip()
        if m:
            return m
    except Exception:
        pass
    return DEFAULT_MODEL


def deepseek_available():
    return bool(get_api_key())


def _extract_json(text):
    s = str(text or "").strip()
    s = re.sub(r"^```(?:json)?\s*", "", s, flags=re.I)
    s = re.sub(r"\s*```$", "", s)
    try:
        return json.loads(s)
    except Exception:
        pass
    a, b = s.find("{"), s.rfind("}")
    if a >= 0 and b > a:
        try:
            return json.loads(s[a:b + 1])
        except Exception:
            pass
    a, b = s.find("["), s.rfind("]")
    if a >= 0 and b > a:
        try:
            return json.loads(s[a:b + 1])
        except Exception:
            pass
    raise ValueError("LLM response was not valid JSON")


def deepseek_chat(messages, model=None, temperature=0.2, max_tokens=1500, timeout=60,
                  json_mode=True):
    key = get_api_key()
    if not key:
        raise RuntimeError("DEEPSEEK_API_KEY is not configured.")
    payload = {
        "model": model or get_model(),
        "messages": messages,
        "temperature": float(temperature),
        "max_tokens": int(max_tokens),
        "stream": False,
    }
    if json_mode:
        payload["response_format"] = {"type": "json_object"}
    try:
        r = requests.post(BASE_URL, json=payload, timeout=timeout,
                          headers={"Content-Type": "application/json",
                                   "Authorization": f"Bearer {key}"})
    except Exception as e:
        raise RuntimeError(f"DeepSeek request failed: {type(e).__name__}: {e}")
    if r.status_code >= 400:
        raise RuntimeError(f"DeepSeek HTTP {r.status_code}: {r.text[:300]}")
    try:
        data = r.json()
        content = data["choices"][0]["message"]["content"]
        return content, str(data.get("model") or payload["model"])
    except Exception as e:
        raise RuntimeError(f"DeepSeek response parse error: {type(e).__name__}: {e}")


# ---------------------------------------------------------------------------
# Rule-based fallback sentiment + market impact
# ---------------------------------------------------------------------------
POS_WORDS = [
    "surge", "surges", "rally", "rallies", "gain", "gains", "rise", "rises", "rising",
    "record high", "beats", "strong", "strength", "optimism", "optimistic", "growth",
    "upgrade", "upgrades", "boost", "boosts", "profit", "profits", "jump", "jumps",
    "soar", "soars", "recovery", "recover", "expands", "expansion", "resilient",
    "beat expectations", "better than expected", "outperform", "bullish", "rebound",
]
NEG_WORDS = [
    "fall", "falls", "drop", "drops", "decline", "declines", "slump", "slumps",
    "plunge", "plunges", "selloff", "sell-off", "loss", "losses", "weak", "weakness",
    "recession", "fear", "fears", "worry", "worries", "downgrade", "downgrades",
    "cut", "cuts", "miss", "misses", "slower", "slowdown", "layoff", "layoffs",
    "bearish", "crash", "tumble", "tumbles", "pressure", "pressured", "risk",
    "crisis", "default", "war", "tariff", "tariffs", "sanction", "sanctions",
]

MARKET_KEYWORDS = {
    "US Equity": ["fed", "inflation", "cpi", "jobs", "payroll", "s&P", "nasdaq", "dow", "equity", "stock", "stocks", "wall street", "earnings", "gdp", "consumer", "retail"],
    "Technology": ["ai", "artificial intelligence", "chip", "chips", "semiconductor", "technology", "tech", "software", "cloud", "nvidia", "apple", "tesla"],
    "Fixed Income": ["bond", "bonds", "yield", "yields", "treasury", "treasuries", "interest rate", "rate cut", "rate hike", "central bank"],
    "Energy": ["oil", "crude", "opec", "energy", "gasoline", "natural gas", "refinery"],
    "Commodities": ["commodity", "commodities", "copper", "industrial metals", "agriculture", "wheat"],
    "Gold": ["gold", "bullion", "precious metal", "safe haven"],
    "Real Estate": ["housing", "homebuilder", "real estate", "reit", "mortgage", "property"],
    "International Equity": ["china", "eu", "europe", "japan", "emerging", "asia", "global", "tariff", "trade"],
    "Cash": ["cash", "money market", "t-bill", "t bill", "risk-free", "risk free"],
}

TICKER_KEYWORDS = {
    "IVV": ["s&P", "nasdaq", "dow", "us equity", "wall street", "stock", "stocks", "fed", "cpi", "jobs", "earnings"],
    "IYW": ["ai", "technology", "tech", "software", "cloud", "chip", "chips", "semiconductor"],
    "AAPL": ["apple", "iphone"],
    "TSLA": ["tesla", "ev", "electric vehicle"],
    "IYE": ["energy", "oil", "opec", "crude"],
    "USO": ["oil", "crude", "opec", "gasoline"],
    "AGG": ["bond", "bonds", "yield", "yields", "treasury", "fed", "interest rate"],
    "IEFA": ["europe", "japan", "international", "developed", "global", "tariff"],
    "DBC": ["commodity", "commodities", "copper", "agriculture"],
    "GLD": ["gold", "bullion", "safe haven"],
    "IYR": ["real estate", "reit", "housing", "mortgage", "property"],
    "KO": ["coca-cola", "coca cola", "consumer staples"],
    "WMT": ["walmart", "retail", "consumer"],
}


def _contains_any(text, words):
    for w in words:
        if re.search(r"(?<![a-z])" + re.escape(w.lower()) + r"(?![a-z])", text):
            return True
    return False


def rule_sentiment(title, summary=""):
    text = f"{title} {summary}".lower()
    pos = sum(1 for w in POS_WORDS if _contains_any(text, [w]))
    neg = sum(1 for w in NEG_WORDS if _contains_any(text, [w]))
    score = pos - neg
    if score >= 1:
        sent = "Bullish"
    elif score <= -1:
        sent = "Bearish"
    else:
        sent = "Neutral"
    conf = min(0.85, 0.45 + 0.08 * abs(score))
    markets = []
    for mkt, kws in MARKET_KEYWORDS.items():
        if _contains_any(text, kws):
            markets.append(mkt)
    if not markets:
        markets = ["US Equity"]
    tickers = []
    for tk, kws in TICKER_KEYWORDS.items():
        if _contains_any(text, kws):
            tickers.append(tk)
    if sent == "Bullish":
        impact = ("Positive tone may support " + ", ".join(markets[:2]) +
                  (" and related tickers " + ", ".join(tickers[:4]) if tickers else "") + ".")
    elif sent == "Bearish":
        impact = ("Negative tone may pressure " + ", ".join(markets[:2]) +
                  (" and related tickers " + ", ".join(tickers[:4]) if tickers else "") + ".")
    else:
        impact = "Mixed / neutral tone; watch " + ", ".join(markets[:2]) + " for follow-through."
    return {
        "sentiment": sent,
        "confidence": round(conf, 2),
        "affected_markets": markets[:4],
        "affected_tickers": tickers[:6],
        "impact": impact,
        "source": "rule",
    }


def _normalise_sentiment(obj, fallback_title="", fallback_summary=""):
    base = rule_sentiment(fallback_title, fallback_summary)
    if not isinstance(obj, dict):
        return base
    sent = str(obj.get("sentiment") or "").strip().lower()
    if sent.startswith("bull") or sent in ("positive", "up"):
        sent = "Bullish"
    elif sent.startswith("bear") or sent in ("negative", "down"):
        sent = "Bearish"
    elif sent in ("neutral", "mixed", "flat"):
        sent = "Neutral"
    else:
        sent = base["sentiment"]
    try:
        conf = float(obj.get("confidence", base["confidence"]))
    except Exception:
        conf = base["confidence"]
    conf = max(0.0, min(1.0, conf))
    if conf > 1.0:
        conf = conf / 100.0
    markets = obj.get("affected_markets") or obj.get("markets") or base["affected_markets"]
    if isinstance(markets, str):
        markets = [markets]
    tickers = obj.get("affected_tickers") or obj.get("tickers") or base["affected_tickers"]
    if isinstance(tickers, str):
        tickers = [x.strip() for x in re.split(r"[,; ]+", tickers) if x.strip()]
    impact = str(obj.get("impact") or obj.get("market_impact") or base["impact"]).strip()
    return {
        "sentiment": sent,
        "confidence": round(conf, 2),
        "affected_markets": [str(x).strip() for x in list(markets)[:6] if str(x).strip()],
        "affected_tickers": [str(x).strip().upper() for x in list(tickers)[:8] if str(x).strip()],
        "impact": impact[:400],
        "source": "deepseek",
    }


def _cache_key(item):
    raw = (str(item.get("title") or "") + "|" + str(item.get("summary") or "")[:220]).encode("utf-8", "ignore")
    return SENTIMENT_KEY_PREFIX + hashlib.sha1(raw).hexdigest()[:28]


def _analyze_batch_with_llm(batch):
    lines = []
    for i, it in enumerate(batch, 1):
        lines.append(f"[{i}] TITLE: {str(it.get('title') or '')[:240]}\n"
                     f"SUMMARY: {str(it.get('summary') or '')[:520]}")
    prompt = (
        "Analyze the following financial news items for a university investments course. "
        "For EACH item return sentiment (Bullish/Neutral/Bearish), confidence 0-1, "
        "affected_markets (choose from: US Equity, International Equity, Technology, Fixed Income, "
        "Energy, Commodities, Gold, Real Estate, Cash), affected_tickers (up to 5 tickers from: "
        "IVV,IYW,AAPL,TSLA,IYE,USO,AGG,IEFA,DBC,GLD,IYR,KO,WMT), and a one-sentence market impact. "
        "Return ONLY JSON: {\"analyses\":[{\"id\":1,\"sentiment\":\"Bullish\",\"confidence\":0.75,"
        "\"affected_markets\":[\"US Equity\"],\"affected_tickers\":[\"IVV\"],\"impact\":\"...\"}]}\n\n"
        + "\n\n".join(lines)
    )
    content, model = deepseek_chat([
        {"role": "system", "content": "You are a concise financial news analyst. Always return valid JSON only."},
        {"role": "user", "content": prompt},
    ], temperature=0.2, max_tokens=1400)
    parsed = _extract_json(content)
    if isinstance(parsed, dict):
        analyses = parsed.get("analyses") or parsed.get("items") or parsed.get("results") or []
    elif isinstance(parsed, list):
        analyses = parsed
    else:
        analyses = []
    return analyses, model


def enrich_news_items(conn, items, max_items=12, force=False):
    """Attach sentiment / affected markets / market impact to news items using DeepSeek
    with cache; falls back to rule-based sentiment when no key or API fails."""
    if not items:
        return items
    out = [dict(x) for x in items]
    pending = []
    for i, it in enumerate(out):
        if i >= max_items:
            fb = rule_sentiment(it.get("title") or "", it.get("summary") or "")
            if not it.get("sentiment"):
                for k, v in fb.items():
                    it[k] = v
            continue
        key = _cache_key(it)
        cached = None
        if conn is not None and not force:
            try:
                cached = market_extras.cache_get(conn, key, SENTIMENT_CACHE_TTL_MIN)
            except Exception:
                cached = None
        if cached:
            for k, v in cached.items():
                it[k] = v
        else:
            pending.append(i)
    if pending:
        use_llm = deepseek_available()
        batch_size = 7
        for start in range(0, len(pending), batch_size):
            idxs = pending[start:start + batch_size]
            batch = [out[i] for i in idxs]
            result_map = {}
            model_used = None
            if use_llm:
                try:
                    analyses, model_used = _analyze_batch_with_llm(batch)
                    for j, a in enumerate(analyses):
                        if isinstance(a, dict):
                            aid = a.get("id", a.get("index"))
                            try:
                                k = int(aid) - 1
                            except Exception:
                                k = j
                            if 0 <= k < len(idxs):
                                result_map[idxs[k]] = a
                except Exception:
                    result_map = {}
            for i in idxs:
                it = out[i]
                if i in result_map:
                    s = _normalise_sentiment(result_map[i], it.get("title") or "", it.get("summary") or "")
                    if model_used:
                        s["model"] = model_used
                    if conn is not None:
                        try:
                            market_extras.cache_set(conn, _cache_key(it), s)
                        except Exception:
                            pass
                else:
                    s = rule_sentiment(it.get("title") or "", it.get("summary") or "")
                for k, v in s.items():
                    it[k] = v
    return out
