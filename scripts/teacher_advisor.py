"""Teacher daily rebalance advisor using DeepSeek news sentiment analysis.

Generates a pending suggestion for T001; the teacher must approve before any
trade executes. Approvals execute trades at the latest close and rebuild the
teacher's history via replay_engine.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone

import config
import db
import market_extras
import llm_ai
import trading
import replay_engine

DEFAULT_TEACHER_ACCOUNT = "T001"


def _now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _audit(conn, actor_id, actor_role, action, target_id, details="", note=""):
    conn.execute(
        "INSERT INTO audit_log (actor_id, actor_role, action, target_id, details, note, created_at) "
        "VALUES (?,?,?,?,?,?,?)",
        (str(actor_id), str(actor_role), action, str(target_id), str(details), str(note), _now()))


def latest_price_date(conn):
    r = conn.execute("SELECT MAX(date) AS d FROM prices").fetchone()
    return r["d"] if r else None


def _row_parse(row):
    d = db._rowdict(row)
    for k in ("items", "news", "exec_summary"):
        src = {"items": "items_json", "news": "news_json", "exec_summary": "exec_summary_json"}[k]
        try:
            d[k] = json.loads(d.get(src) or "[]" if k != "exec_summary" else d.get(src) or "{}")
        except Exception:
            d[k] = [] if k != "exec_summary" else {}
    return d


def portfolio_context(conn, account_id=DEFAULT_TEACHER_ACCOUNT):
    latest = latest_price_date(conn)
    row = conn.execute(
        "SELECT * FROM portfolio_daily WHERE account_id=? ORDER BY date DESC LIMIT 1",
        (account_id,)).fetchone()
    holdings = []
    if row is not None:
        row = db._rowdict(row)
        hrows = conn.execute(
            "SELECT ticker, side, quantity, close_price, market_value, weight "
            "FROM portfolio_daily_holdings WHERE account_id=? AND date=? ORDER BY ABS(market_value) DESC",
            (account_id, row["date"])).fetchall()
        holdings = [db._rowdict(r) for r in hrows]
        cash = float(row.get("cash") or 0.0)
        equity = float(row.get("equity") or 0.0)
        long_mv = float(row.get("long_mv") or 0.0)
        short_mv = float(row.get("short_mv") or 0.0)
        date = row.get("date")
    else:
        acc = db.get_account(conn, account_id) or {}
        cash = float(acc.get("cash") or 0.0)
        long_mv = short_mv = 0.0
        equity = cash
        date = latest
        for p in conn.execute("SELECT ticker, quantity FROM positions_long WHERE account_id=?", (account_id,)).fetchall():
            px = trading.get_latest_close(conn, p["ticker"], latest) or 0.0
            mv = float(p["quantity"]) * float(px)
            long_mv += mv
            holdings.append({"ticker": p["ticker"], "side": "LONG", "quantity": p["quantity"],
                             "close_price": px, "market_value": mv, "weight": mv / equity if equity else 0})
        for p in conn.execute("SELECT ticker, quantity FROM positions_short WHERE account_id=?", (account_id,)).fetchall():
            px = trading.get_latest_close(conn, p["ticker"], latest) or 0.0
            mv = float(p["quantity"]) * float(px)
            short_mv += mv
            holdings.append({"ticker": p["ticker"], "side": "SHORT", "quantity": p["quantity"],
                             "close_price": px, "market_value": mv, "weight": -mv / equity if equity else 0})
        equity = cash + long_mv - short_mv
    # asset universe with latest prices
    assets = [db._rowdict(r) for r in conn.execute(
        "SELECT ticker, name, asset_class, allow_long, allow_short, spread_bps, adv_usd "
        "FROM assets WHERE active=1 ORDER BY ticker").fetchall()]
    prices = {}
    try:
        rows = conn.execute(
            """SELECT p.ticker, p.close FROM prices p
               JOIN (SELECT ticker, MAX(date) AS d FROM prices WHERE date<=? GROUP BY ticker) m
                 ON p.ticker=m.ticker AND p.date=m.d""", (latest,)).fetchall()
        prices = {r["ticker"]: float(r["close"]) for r in rows if r["close"] is not None}
    except Exception:
        prices = {}
    return {
        "account_id": account_id,
        "date": date or latest,
        "cash": cash, "long_mv": long_mv, "short_mv": short_mv, "equity": equity,
        "holdings": holdings, "assets": assets, "prices": prices,
    }


def _news_brief(enriched, limit=12):
    out = []
    for it in enriched[:limit]:
        out.append({
            "title": str(it.get("title") or ""),
            "source": str(it.get("source") or ""),
            "published": str(it.get("published") or ""),
            "link": str(it.get("link") or ""),
            "summary": str(it.get("summary") or "")[:500],
            "importance": it.get("importance"),
            "sentiment": it.get("sentiment"),
            "confidence": it.get("confidence"),
            "affected_markets": it.get("affected_markets") or [],
            "affected_tickers": it.get("affected_tickers") or [],
            "impact": it.get("impact") or "",
        })
    return out


def _build_prompt(ctx, news_brief):
    holdings_lines = []
    if ctx["holdings"]:
        for h in ctx["holdings"][:30]:
            holdings_lines.append(
                f"- {h.get('ticker')} ({h.get('side')}): qty={h.get('quantity')}, "
                f"value=${float(h.get('market_value') or 0):,.0f}, weight={float(h.get('weight') or 0)*100:.1f}%")
    else:
        holdings_lines.append("- No current positions (all cash / T-bill).")
    asset_lines = []
    for a in ctx["assets"]:
        flags = ("L" if a.get("allow_long") else "") + ("S" if a.get("allow_short") else "")
        px = ctx["prices"].get(a["ticker"])
        px_s = f"{px:.2f}" if px is not None else "na"
        asset_lines.append(f"{a['ticker']}|{a.get('asset_class')}|px={px_s}|{flags}")
    news_lines = []
    for i, n in enumerate(news_brief, 1):
        news_lines.append(
            f"[{i}] {n['title']} ({n.get('source')}; {n.get('published')})\n"
            f"    sentiment={n.get('sentiment')} conf={n.get('confidence')}; "
            f"markets={','.join(n.get('affected_markets') or [])}; "
            f"tickers={','.join(n.get('affected_tickers') or [])}; impact={n.get('impact')}\n"
            f"    summary={n.get('summary','')[:380]}")
    prompt = f"""You are an investment portfolio advisor for a university trading course teacher.
Date: {ctx.get('date')}
Teacher account: {ctx.get('account_id')}
Portfolio: total equity=${ctx['equity']:,.2f}; cash/T-bill=${ctx['cash']:,.2f}; long MV=${ctx['long_mv']:,.2f}; short MV=${ctx['short_mv']:,.2f}.
Current holdings:
{chr(10).join(holdings_lines)}

Tradeable universe (TICKER|asset_class|latest_price|L=long allowed,S=short allowed):
{chr(10).join(asset_lines)}

Latest news with sentiment analysis:
{chr(10).join(news_lines)}

Task: Based on the news sentiment, affected markets/tickers and portfolio positioning, propose a daily rebalance for the teacher.
Rules:
- Suggest 0 to 5 actionable trades. If news is mixed/neutral and no strong action is warranted, it is fine to suggest fewer or no trades.
- Each trade must use a ticker from the tradeable universe and respect L/S flags.
- Sides allowed: BUY, SELL, SHORT, COVER. Use integer share quantities that are realistic relative to portfolio equity and the latest price.
- Do not recommend trading an asset if it would obviously violate cash/holdings constraints (the system will validate on approval).
- Explain each trade by referencing the relevant news indices (1-based).
- Return ONLY valid JSON in this exact shape:
{{"market_summary":"...","sentiment_summary":"...","rationale":"...","risks":"...","suggested_trades":[{{"ticker":"IVV","side":"BUY","quantity":5,"reason":"...","news_refs":[1,2]}}]}}"""
    return prompt


def generate_daily_suggestion(conn, account_id=DEFAULT_TEACHER_ACCOUNT, force=False, date_str=None):
    if not llm_ai.deepseek_available():
        return {"success": False,
                "error": "DeepSeek API key is not configured (set DEEPSEEK_API_KEY in Streamlit Secrets / .env.local)."}
    suggestion_date = date_str or latest_price_date(conn)
    if not suggestion_date:
        return {"success": False, "error": "No price data available."}
    existing = conn.execute(
        "SELECT * FROM teacher_suggestions WHERE account_id=? AND suggestion_date=? ORDER BY suggestion_id DESC LIMIT 1",
        (account_id, suggestion_date)).fetchone()
    if existing is not None and not force:
        return {"success": True, "suggestion": _row_parse(existing), "reused": True}
    if existing is not None and force:
        conn.execute("UPDATE teacher_suggestions SET status='superseded' WHERE account_id=? AND suggestion_date=? AND status='pending'",
                     (account_id, suggestion_date))
        conn.commit()
    try:
        ctx = portfolio_context(conn, account_id)
        news = market_extras.get_market_news(conn, limit=12, force=False)
        enriched = llm_ai.enrich_news_items(conn, news, max_items=12, force=False)
        brief = _news_brief(enriched, limit=12)
        prompt = _build_prompt(ctx, brief)
        content, model = llm_ai.deepseek_chat([
            {"role": "system",
             "content": "You are a disciplined portfolio advisor. Always return valid JSON only."},
            {"role": "user", "content": prompt},
        ], temperature=0.25, max_tokens=1800)
        parsed = llm_ai._extract_json(content)
    except Exception as e:
        return {"success": False, "error": f"Could not generate suggestion: {type(e).__name__}: {e}"}
    if not isinstance(parsed, dict):
        return {"success": False, "error": "LLM returned an unexpected format."}
    asset_map = {a["ticker"]: a for a in ctx["assets"]}
    raw_trades = parsed.get("suggested_trades") or parsed.get("trades") or []
    clean = []
    rejected_notes = []
    for t in raw_trades[:10]:
        if not isinstance(t, dict):
            continue
        ticker = str(t.get("ticker") or "").strip().upper()
        side = str(t.get("side") or "").strip().upper()
        try:
            qty = int(float(t.get("quantity") or 0))
        except Exception:
            qty = 0
        if ticker not in asset_map:
            rejected_notes.append(f"{ticker or '?'}: not in whitelist")
            continue
        a = asset_map[ticker]
        if side not in ("BUY", "SELL", "SHORT", "COVER"):
            rejected_notes.append(f"{ticker}: invalid side {side}")
            continue
        if side in ("BUY", "COVER") and not a.get("allow_long") and side == "BUY":
            rejected_notes.append(f"{ticker}: long not allowed")
            continue
        if side == "SHORT" and not a.get("allow_short"):
            rejected_notes.append(f"{ticker}: short not allowed")
            continue
        if qty <= 0:
            rejected_notes.append(f"{ticker}: invalid quantity")
            continue
        px = ctx["prices"].get(ticker)
        clean.append({
            "ticker": ticker, "side": side, "quantity": qty,
            "reason": str(t.get("reason") or "").strip()[:500],
            "news_refs": t.get("news_refs") or [],
            "est_price": px,
            "est_amount": (px * qty) if px is not None else None,
        })
    market_summary = str(parsed.get("market_summary") or "").strip()
    sentiment_summary = str(parsed.get("sentiment_summary") or "").strip()
    rationale = str(parsed.get("rationale") or "").strip()
    risks = str(parsed.get("risks") or "").strip()
    if rejected_notes:
        risks = (risks + " " if risks else "") + "Dropped invalid suggestions: " + "; ".join(rejected_notes[:5])
    now = _now()
    sql = """INSERT INTO teacher_suggestions
             (suggestion_date, account_id, status, model, market_summary, sentiment_summary,
              rationale, risks, items_json, news_json, exec_summary_json, created_at)
             VALUES (?,?,?,?,?,?,?,?,?,?,?,?)"""
    params = (str(suggestion_date), account_id, "pending", model or llm_ai.get_model(),
              market_summary, sentiment_summary, rationale, risks,
              json.dumps(clean, default=str), json.dumps(brief, default=str), "{}", now)
    if getattr(conn, "dialect", "sqlite") == "postgres":
        row = conn.execute(sql + " RETURNING suggestion_id", params).fetchone()
        sid = int(row["suggestion_id"])
    else:
        sid = int(conn.execute(sql, params).lastrowid)
    _audit(conn, account_id, "admin", "generate_teacher_suggestion", sid,
           f"date={suggestion_date}; trades={len(clean)}; model={model or llm_ai.get_model()}",
           (market_summary or "")[:300])
    conn.commit()
    row = conn.execute("SELECT * FROM teacher_suggestions WHERE suggestion_id=?", (sid,)).fetchone()
    return {"success": True, "suggestion": _row_parse(row), "reused": False}


def list_suggestions(conn, account_id=None, limit=40):
    if account_id:
        rows = conn.execute(
            "SELECT * FROM teacher_suggestions WHERE account_id=? ORDER BY suggestion_id DESC LIMIT ?",
            (account_id, int(limit))).fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM teacher_suggestions ORDER BY suggestion_id DESC LIMIT ?", (int(limit),)).fetchall()
    return [_row_parse(r) for r in rows]


def review_suggestion(conn, suggestion_id, decision, reviewer_id, note="", selected_indices=None):
    row = conn.execute("SELECT * FROM teacher_suggestions WHERE suggestion_id=?",
                       (int(suggestion_id),)).fetchone()
    if row is None:
        return {"success": False, "error": "Suggestion not found."}
    sug = _row_parse(row)
    if sug["status"] != "pending":
        return {"success": False, "error": f"Suggestion is not pending (status: {sug['status']})."}
    decision = str(decision or "").lower()
    if decision not in ("approve", "reject"):
        return {"success": False, "error": "Decision must be approve or reject."}
    now = _now()
    if decision == "reject":
        conn.execute(
            "UPDATE teacher_suggestions SET status='rejected', reviewed_at=?, reviewed_by=?, review_note=? "
            "WHERE suggestion_id=?", (now, str(reviewer_id), str(note or "").strip(), int(suggestion_id)))
        _audit(conn, reviewer_id, "admin", "reject_teacher_suggestion", suggestion_id, "", note)
        conn.commit()
        return {"success": True, "status": "rejected", "message": "Suggestion rejected; no trades executed."}
    items = sug.get("items") or []
    if selected_indices is None:
        idxs = list(range(len(items)))
    else:
        idxs = [int(i) for i in selected_indices if 0 <= int(i) < len(items)]
    if not idxs:
        return {"success": False, "error": "No trade selected for approval."}
    exec_date = latest_price_date(conn)
    results = []
    any_success = False
    for i in idxs:
        it = items[i]
        ticker = it.get("ticker")
        side = it.get("side")
        qty = int(it.get("quantity") or 0)
        reason = str(it.get("reason") or "").strip()
        log = (f"Teacher approved AI suggestion #{suggestion_id} ({exec_date}): "
               f"{reason or sug.get('rationale') or sug.get('market_summary') or 'news-based rebalance'}")
        if len(log) < int(getattr(config, "TRADING_LOG_MIN_CHARS", 10)):
            log = log + " | News-driven rebalance approved by teacher."
        res = trading.execute_order(
            conn, sug["account_id"], ticker, side, qty, exec_date,
            trading_log=log, require_log=True,
            note=f"Teacher-approved AI suggestion #{suggestion_id}")
        rec = {"index": i, "ticker": ticker, "side": side, "quantity": qty,
               "success": bool(res.get("success")),
               "trade_id": res.get("trade_id"),
               "price": res.get("price"),
               "reference_price": res.get("reference_price"),
               "error": res.get("reject_reason")}
        results.append(rec)
        if res.get("success"):
            any_success = True
    rebuild = None
    if any_success:
        try:
            rebuild = replay_engine.replay_account_history(conn, sug["account_id"])
        except Exception as e:
            rebuild = {"error": f"{type(e).__name__}: {e}"}
    exec_summary = {"date": exec_date, "trades": results, "rebuild": rebuild,
                    "executed": sum(1 for r in results if r["success"]),
                    "failed": sum(1 for r in results if not r["success"])}
    conn.execute(
        "UPDATE teacher_suggestions SET status='approved', reviewed_at=?, reviewed_by=?, review_note=?, "
        "exec_summary_json=? WHERE suggestion_id=?",
        (now, str(reviewer_id), str(note or "").strip(), json.dumps(exec_summary, default=str),
         int(suggestion_id)))
    _audit(conn, reviewer_id, "admin", "approve_teacher_suggestion", suggestion_id,
           f"selected={idxs}; executed={exec_summary['executed']}; failed={exec_summary['failed']}", note)
    conn.commit()
    ok_n = exec_summary["executed"]
    msg = f"Approved: {ok_n} of {len(results)} suggested trade(s) executed at latest close ({exec_date})."
    if exec_summary["failed"]:
        msg += f" {exec_summary['failed']} failed (see results)."
    return {"success": True, "status": "approved", "exec_summary": exec_summary, "message": msg}
