"""BTC-Bot: Zyklus-Modell (lang) und Swing-Modell (4h) für Bitcoin über Alpaca."""
from __future__ import annotations

import asyncio
import time

import aiohttp

from . import settings as settings_mod
from . import web
from .broker import Alpaca
from .db import DB
from .ha import HomeAssistant
from .trader import Trader


class Ctx:
    def __init__(self):
        self.settings = settings_mod.load()
        self.db = DB(self.settings.data_dir / "btcbot.sqlite")
        self.http: aiohttp.ClientSession | None = None
        self.broker: Alpaca | None = None
        self.ha: HomeAssistant | None = None
        self.trader: Trader | None = None
        self.account = {}
        self.last_ok = 0.0
        self.last_error = ""
        self.started = time.time()


async def loop(ctx: Ctx):
    n = 0
    while True:
        try:
            await ctx.trader.tick()
            if n % 10 == 0:
                ctx.account = await ctx.broker.account()
            if n % 1440 == 0:
                ctx.db.prune()
            ctx.last_ok, ctx.last_error = time.time(), ""
        except Exception as e:
            ctx.last_error = str(e)[:300]
            ctx.db.log(f"Fehler im Ablauf: {e}", "error")
        n += 1
        await asyncio.sleep(60)


async def main():
    ctx = Ctx()
    s = ctx.settings
    ctx.http = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=60))
    ctx.ha = HomeAssistant(ctx)
    await web.serve(ctx)
    if not s.alpaca_ready:
        ctx.db.log("Alpaca-Zugang fehlt: Key-ID und Secret in der App-Konfiguration eintragen", "warn")
        while True:
            await asyncio.sleep(3600)
    ctx.broker = Alpaca(ctx)
    ctx.trader = Trader(ctx)
    ctx.db.log(f"BTC-Bot gestartet · {'ECHTGELD' if s.live else 'Testkonto'} · "
               f"{'handelt selbst' if s.auto else 'nur Signale (simuliert)'} · Budget {float(s.budget_usd):.0f} $ "
               f"({float(s.long_share_pct):.0f} % Zyklus / {100 - float(s.long_share_pct):.0f} % Swing)")
    if not ctx.db.get("backtest"):
        asyncio.create_task(ctx.trader.run_backtest())
    await loop(ctx)


if __name__ == "__main__":
    asyncio.run(main())
