"""Web-Oberfläche (HA-Seitenleiste über Ingress) und JSON-Schnittstelle.
Direkter Zugriff im Heimnetz (Port 8098) braucht den Zugangsschlüssel: Header „Authorization: Bearer …“ oder ?token=…"""
from __future__ import annotations

import time
from pathlib import Path

from aiohttp import web

from . import swing

INGRESS_IP = "172.30.32.2"
STATIC = Path(__file__).parent / "static"


def _authorized(ctx, req):
    if req.remote == INGRESS_IP:
        return True
    tok = ctx.settings.api_token
    return req.headers.get("Authorization", "") == f"Bearer {tok}" or req.query.get("token") == tok


@web.middleware
async def auth(request, handler):
    ctx = request.app["ctx"]
    if request.path.startswith("/api/") and not _authorized(ctx, request):
        return web.json_response({"error": "Zugangsschlüssel fehlt oder ist falsch"}, status=401)
    return await handler(request)


def _status(ctx):
    s, t = ctx.settings, ctx.trader
    out = {"mode": "live" if s.live else "paper", "auto": s.auto, "alpaca": s.alpaca_ready, "ha": ctx.ha.ready,
           "started": ctx.started, "last_ok": ctx.last_ok, "error": ctx.last_error, "ts": time.time(),
           "account": {k: ctx.account.get(k) for k in ("equity", "cash", "status")} if ctx.account else None,
           "limits": {k: s.raw[k] for k in ("budget_usd", "long_share_pct", "rebalance_band_pct", "swing_risk_pct", "swing_max_alloc_pct",
                                             "daily_loss_limit_usd", "init_stop_atr", "trail_atr", "overheat_mayer", "accum_drawdown_pct", "fee_pct")}}
    if t:
        px = t.price
        sl = t.sleeves
        st = t.st or {}
        out.update(
            price=px, halted=t.halted, loss_halt=t.loss_halt(), phase=t.phase,
            sleeves={k: {**v, "equity": t.eq(k, px) if px else None, "btc_value": v["btc"] * px if px else None} for k, v in sl.items()},
            swing={**st, "regime_txt": swing.REGIME_TXT.get(st.get("regime")), "ind": ctx.db.get("swing_ind")},
        )
    return out


async def h_index(req):
    return web.FileResponse(STATIC / "index.html")


async def h_status(req):
    ctx = req.app["ctx"]
    out = _status(ctx)
    if req.remote == INGRESS_IP:
        out["api_token"] = ctx.settings.api_token
    return web.json_response(out)


async def h_backtest(req):
    return web.json_response(req.app["ctx"].db.get("backtest") or {})


async def h_rebacktest(req):
    ctx = req.app["ctx"]
    if not ctx.trader:
        return web.json_response({"error": "Alpaca ist nicht eingerichtet"}, status=400)
    await ctx.trader.run_backtest()
    return web.json_response(ctx.db.get("backtest") or {})


async def h_chart(req):
    ctx = req.app["ctx"]
    return web.json_response({"cycle": ctx.db.get("cycle_series") or [],
                              "equity": ctx.db.q("SELECT ts, total, cycle, swing, price FROM equity WHERE ts>? ORDER BY ts", (time.time() - 90 * 86400,))})


async def h_trades(req):
    return web.json_response({"trades": req.app["ctx"].db.q("SELECT * FROM trades ORDER BY ts DESC LIMIT 100")})


async def h_log(req):
    return web.json_response({"log": req.app["ctx"].db.recent_log(150)})


async def h_halt(req):
    ctx = req.app["ctx"]
    body = await req.json()
    if not ctx.trader:
        return web.json_response({"error": "Alpaca ist nicht eingerichtet"}, status=400)
    if body.get("halt"):
        ctx.trader.halt(body.get("reason") or "über die Oberfläche")
    else:
        ctx.trader.resume()
    if body.get("close_all"):
        await ctx.trader.close_all()
        await ctx.ha.notify("₿ BTC-Bot: alles verkauft", "Alle BTC beider Töpfe wurden über die Oberfläche verkauft.", critical=True)
    return web.json_response(_status(ctx))


async def serve(ctx):
    app = web.Application(middlewares=[auth])
    app["ctx"] = ctx
    app.add_routes([
        web.get("/", h_index), web.get("/api/status", h_status), web.get("/api/backtest", h_backtest),
        web.post("/api/backtest", h_rebacktest), web.get("/api/chart", h_chart), web.get("/api/trades", h_trades),
        web.get("/api/log", h_log), web.post("/api/halt", h_halt),
    ])
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", 8098).start()
    ctx.db.log("Oberfläche läuft auf Port 8098")
