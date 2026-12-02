"""Depotbot: sammelt Gerüchte-Signale, bewertet sie und handelt nach festen Regeln über Alpaca."""
from __future__ import annotations

import asyncio
import time

import aiohttp

from . import scoring, settings as settings_mod
from .broker import Alpaca
from .collectors.apewisdom import ApeWisdom
from .collectors.edgar import Edgar
from .collectors.news import News
from .collectors.reddit import Reddit
from .collectors.volume import Volume
from .collectors.trump import Trump
from .db import DB
from .market import Market
from .ha import HomeAssistant
from .tickers import TickerBook
from .trader import Trader
from . import web


class Ctx:
    def __init__(self):
        self.settings = settings_mod.load()
        self.db = DB(self.settings.data_dir / "depotbot.sqlite")
        self.tickers = TickerBook(self.settings.data_dir)
        self.tickers.load_cached()
        self.http: aiohttp.ClientSession | None = None
        self.broker: Alpaca | None = None
        self.ha: HomeAssistant | None = None
        self.trader: Trader | None = None
        self.market: Market | None = None
        self.account, self.positions, self.orders = {}, [], []
        self.market_open = False
        self.day_pl = 0.0
        self.scores: dict = {}
        self.collector_state: dict = {}
        self.started = time.time()


async def run_collector(ctx: Ctx, col):
    st = ctx.collector_state.setdefault(col.name, {"ok": None, "last": 0, "new": 0, "error": ""})
    await asyncio.sleep(2)
    while True:
        try:
            n = await col.run_once()
            st.update(ok=True, last=time.time(), new=n or 0, error="")
        except Exception as e:  # eine Quelle darf den Bot nie anhalten
            st.update(ok=False, last=time.time(), error=str(e)[:300])
            ctx.db.log(f"Quelle {col.name}: {e}", "warn")
        await asyncio.sleep(col.interval)


async def brain(ctx: Ctx):
    """Jede Minute: Werte neu berechnen, Handelsregeln anwenden."""
    first = ctx.db.get("first_start") or time.time()
    ctx.db.set("first_start", first)
    while True:
        try:
            history_days = (time.time() - first) / 86400
            ctx.scores = scoring.compute(ctx.db, history_days=history_days)
            scoring.store(ctx.db, ctx.scores)
            if ctx.trader:
                await ctx.trader.tick(ctx.scores)
            if int(time.time()) % 86400 < 60:
                ctx.db.prune()
        except Exception as e:
            ctx.db.log(f"Fehler im Hauptablauf: {e}", "error")
        await asyncio.sleep(60)


async def main():
    ctx = Ctx()
    s = ctx.settings
    ctx.http = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30))
    ctx.ha = HomeAssistant(ctx)
    if s.alpaca_ready:
        ctx.broker = Alpaca(ctx)
        ctx.trader = Trader(ctx)
    ctx.db.log(f"Depotbot gestartet · {'ECHTGELD' if s.live else 'Testkonto'} · Freigabe: {s.approval_mode} · "
               f"Alpaca {'bereit' if s.alpaca_ready else 'fehlt'} · Reddit {'API' if s.reddit_ready else 'über ApeWisdom'} · "
               f"Claude-Prüfung {'an' if s.ai_ready else 'aus'} · Marktfilter {'an' if s.raw.get('market_filter', True) else 'aus'} · "
               f"Momentum bis {float(s.raw.get('momentum_max_position_usd') or 0):.0f} $")
    cols = [Edgar(ctx), ApeWisdom(ctx), Trump(ctx)]
    if ctx.broker:  # Nachrichten und Kursdaten kommen über das Alpaca-Konto
        ctx.market = Market(ctx)
        cols += [News(ctx), Volume(ctx), ctx.market]
    if s.reddit_ready:
        cols.append(Reddit(ctx))
    tasks = [asyncio.create_task(run_collector(ctx, c)) for c in cols]
    tasks.append(asyncio.create_task(brain(ctx)))
    tasks.append(asyncio.create_task(ctx.ha.listen()))
    await web.serve(ctx)
    await asyncio.gather(*tasks)


if __name__ == "__main__":
    asyncio.run(main())
