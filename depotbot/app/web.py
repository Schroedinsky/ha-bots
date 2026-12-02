"""Web-Oberfläche (in Home Assistant über die Seitenleiste) und JSON-Schnittstelle für Depotblick.

Zugriff über die HA-Seitenleiste (Ingress) ist bereits durch Home Assistant geschützt.
Direkter Zugriff im Heimnetz (Port 8099) braucht den Zugangsschlüssel: Header „Authorization: Bearer …“ oder ?token=…
"""
from __future__ import annotations

import json
import time
from pathlib import Path

from aiohttp import web

from . import perf

INGRESS_IP = "172.30.32.2"
STATIC = Path(__file__).parent / "static"


def _authorized(ctx, req: web.Request) -> bool:
    if req.remote == INGRESS_IP:
        return True
    tok = ctx.settings.api_token
    hdr = req.headers.get("Authorization", "")
    return hdr == f"Bearer {tok}" or req.query.get("token") == tok


@web.middleware
async def cors_auth(request, handler):
    ctx = request.app["ctx"]
    if request.method == "OPTIONS":
        resp = web.Response()
    elif request.path.startswith("/api/") and not _authorized(ctx, request):
        resp = web.json_response({"error": "Zugangsschlüssel fehlt oder ist falsch"}, status=401)
    else:
        resp = await handler(request)
    resp.headers["Access-Control-Allow-Origin"] = "*"
    resp.headers["Access-Control-Allow-Headers"] = "Authorization, Content-Type"
    resp.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
    return resp


def _status(ctx):
    s = ctx.settings
    t = ctx.trader
    return {
        "mode": "live" if s.live else "paper", "approval": s.approval_mode,
        "alpaca": s.alpaca_ready, "reddit_api": s.reddit_ready, "ai": s.ai_ready, "ha": ctx.ha.ready,
        "halted": t.halted if t else None, "loss_halt": ctx.db.get("loss_day") == (t.today() if t else ""),
        "market_open": ctx.market_open, "day_pl": ctx.day_pl,
        "account": {k: ctx.account.get(k) for k in ("equity", "last_equity", "cash", "buying_power", "status")} if ctx.account else None,
        "collectors": ctx.collector_state, "started": ctx.started,
        "limits": {k: s.raw[k] for k in ("budget_usd", "max_per_position_usd", "max_positions", "max_new_per_day", "daily_loss_limit_usd",
                                          "stop_loss_pct", "take_profit_pct", "trailing_start_pct", "trailing_pct", "max_hold_days",
                                          "entry_score", "min_signal_types", "max_run_up_pct", "min_price_usd")
                   if k in s.raw},
        "market": _market(ctx),
        "ts": time.time(),
    }


def _market(ctx):
    mk = getattr(ctx, "market", None)
    if not mk:
        return None
    m = ctx.db.get("market") or {}
    er = ctx.db.get("earnings") or {}
    return {"regime": mk.regime(), "sectors": m.get("sectors") or [], "earnings_count": len(er.get("dates") or {}),
            "sector_map": bool((ctx.db.get("sector_map") or {}).get("map")),
            "watchlist": ctx.settings.raw.get("watchlist", "")}


async def h_trump(req):
    return web.json_response({"posts": req.app["ctx"].db.get("trump_recent") or [],
                              "sectors": req.app["ctx"].db.get("trump_sectors") or [],
                              "warning": req.app["ctx"].db.get("trump_market_warning")})


async def h_sources(req):
    ctx = req.app["ctx"]
    return web.json_response(await perf.compute(ctx, force=req.query.get("force") == "1"))


async def h_index(req):
    return web.FileResponse(STATIC / "index.html")


async def h_status(req):
    ctx = req.app["ctx"]
    out = _status(ctx)
    if req.remote == INGRESS_IP:  # nur in der HA-Oberfläche anzeigen
        out["api_token"] = ctx.settings.api_token
    return web.json_response(out)


async def h_signals(req):
    ctx = req.app["ctx"]
    rows = sorted(ctx.scores.values(), key=lambda x: -x["score"])[:60]
    ai = {r["ticker"]: json.loads(r["ai"]) for r in ctx.db.q("SELECT ticker, ai FROM scores WHERE ai IS NOT NULL")}
    for r in rows:
        r["name"] = ctx.tickers.name(r["ticker"])
        r["ai"] = ai.get(r["ticker"])
        if getattr(ctx, "market", None):
            r["market"] = ctx.market.info(r["ticker"])
        sk = ctx.db.get("skip:" + r["ticker"])
        r["skip"] = sk if sk and time.time() - sk["ts"] < 6 * 3600 else None
    return web.json_response({"signals": rows, "entry_score": ctx.settings.entry_score, "min_types": ctx.settings.min_signal_types})


async def h_ticker(req):
    ctx = req.app["ctx"]
    t = req.match_info["t"].upper()
    ev = [dict(e) | {"data": json.loads(e["data"] or "{}")} for e in ctx.db.events_since(time.time() - 10 * 86400, t)][:80]
    return web.json_response({"ticker": t, "name": ctx.tickers.name(t), "score": ctx.scores.get(t), "events": ev})


async def h_positions(req):
    ctx = req.app["ctx"]
    meta = {m["ticker"]: m for m in ctx.db.q("SELECT * FROM positions_meta")}
    return web.json_response({"positions": [p | {"meta": meta.get(p["symbol"])} for p in ctx.positions], "orders": ctx.orders})


async def h_approvals(req):
    ctx = req.app["ctx"]
    rows = ctx.db.q("SELECT id, ts, ticker, side, qty, limit_price, reason, status, decided_ts FROM approvals ORDER BY ts DESC LIMIT 30")
    return web.json_response({"approvals": rows})


async def h_decide(req):
    ctx = req.app["ctx"]
    body = await req.json()
    if not ctx.trader:
        return web.json_response({"error": "Alpaca ist nicht eingerichtet"}, status=400)
    msg = await ctx.trader.decide(body["id"], bool(body.get("approve")), via="Dashboard")
    return web.json_response({"result": msg})


async def h_trades(req):
    ctx = req.app["ctx"]
    return web.json_response({"trades": ctx.db.q("SELECT * FROM trades ORDER BY ts DESC LIMIT 100")})


async def h_log(req):
    return web.json_response({"log": req.app["ctx"].db.recent_log(120)})


async def h_perf(req):
    ctx = req.app["ctx"]
    if not ctx.broker:
        return web.json_response({"error": "Alpaca ist nicht eingerichtet"}, status=400)
    period = req.query.get("period", "1M")
    hist = await ctx.broker.portfolio_history(period)
    spy = []
    try:
        bars = (await ctx.broker.daily_bars(["SPY"], days={"1W": 7, "1M": 31, "3M": 92, "1A": 365}.get(period, 31))).get("SPY", [])
        spy = [{"t": b["t"], "c": b["c"]} for b in bars]
    except Exception:
        pass
    return web.json_response({"history": hist, "spy": spy})


async def h_halt(req):
    ctx = req.app["ctx"]
    body = await req.json()
    if not ctx.trader:
        return web.json_response({"error": "Alpaca ist nicht eingerichtet"}, status=400)
    if body.get("halt"):
        ctx.trader.halt(body.get("reason") or "über das Dashboard")
    else:
        ctx.trader.resume()
    if body.get("close_all"):
        await ctx.broker.close_all()
        ctx.db.log("Alle Positionen und Orders über das Dashboard geschlossen", "warn")
        await ctx.ha.notify("Depotbot: alles verkauft", "Alle Positionen wurden über das Dashboard geschlossen.", critical=True)
    return web.json_response(_status(ctx))


async def h_claude_import(req):
    """Übernimmt das JSON aus dem Gerüchte-Radar (Knopf „Für Depotblick kopieren“) als zusätzliches Signal."""
    ctx = req.app["ctx"]
    try:
        d = await req.json()
        if isinstance(d, dict) and "text" in d:
            t = d["text"]; d = json.loads(t[t.index("{"): t.rindex("}") + 1])
    except Exception:
        return web.json_response({"error": "Kein gültiges Gerüchte-Radar-Ergebnis"}, status=400)
    at = (d.get("at") or time.time() * 1000) / 1000
    n = 0
    for kind, key in (("rumor", "rumor"), ("confirmed", "goodnews")):
        for x in d.get(key) or []:
            t = str(x.get("ticker", "")).upper().strip()
            if not t:
                continue
            src = (x.get("sources") or [""])[0]
            n += ctx.db.add_event(f"claude:{int(at)}:{kind}:{t}", at, t, "claude", kind, float(x.get("strength") or 1),
                                  f"Gerüchte-Radar: {x.get('catalyst') or x.get('why', '')[:120]}", src, x)
    ctx.db.log(f"Gerüchte-Radar übernommen: {n} Einträge")
    return web.json_response({"imported": n})


async def serve(ctx):
    app = web.Application(middlewares=[cors_auth])
    app["ctx"] = ctx
    app.add_routes([
        web.get("/", h_index),
        web.get("/api/status", h_status), web.get("/api/signals", h_signals), web.get("/api/ticker/{t}", h_ticker),
        web.get("/api/positions", h_positions), web.get("/api/approvals", h_approvals), web.post("/api/decide", h_decide),
        web.get("/api/trades", h_trades), web.get("/api/log", h_log), web.get("/api/performance", h_perf), web.get("/api/sources", h_sources), web.get("/api/trump", h_trump),
        web.post("/api/halt", h_halt), web.post("/api/claude-import", h_claude_import),
        web.route("OPTIONS", "/{tail:.*}", lambda r: web.Response()),
    ])
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", 8099).start()
    ctx.db.log(f"Oberfläche läuft auf Port 8099 · Zugangsschlüssel für Depotblick: {ctx.settings.api_token}")
