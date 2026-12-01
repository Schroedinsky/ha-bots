"""Alpaca: Konto, Orders, Positionen (Trading-API) sowie Kurse und Nachrichten (Market-Data-API, kostenloser IEX-Feed)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone


class BrokerError(Exception):
    pass


class Alpaca:
    DATA = "https://data.alpaca.markets"

    def __init__(self, ctx):
        self.ctx = ctx
        s = ctx.settings
        self.base = "https://api.alpaca.markets" if s.live else "https://paper-api.alpaca.markets"
        self.h = {"APCA-API-KEY-ID": s.alpaca_key_id, "APCA-API-SECRET-KEY": s.alpaca_secret}

    async def _req(self, method, url, **kw):
        async with self.ctx.http.request(method, url, headers=self.h, **kw) as r:
            body = await r.json(content_type=None) if r.content_length != 0 else None
            if r.status >= 400:
                msg = (body or {}).get("message") if isinstance(body, dict) else body
                raise BrokerError(f"Alpaca {r.status}: {msg}")
            return body

    # ---------- Trading
    async def account(self):
        return await self._req("GET", f"{self.base}/v2/account")

    async def clock(self):
        return await self._req("GET", f"{self.base}/v2/clock")

    async def positions(self):
        return await self._req("GET", f"{self.base}/v2/positions") or []

    async def open_orders(self):
        return await self._req("GET", f"{self.base}/v2/orders", params={"status": "open", "limit": 200}) or []

    async def recent_orders(self, n=50):
        return await self._req("GET", f"{self.base}/v2/orders", params={"status": "all", "limit": n, "nested": "true"}) or []

    async def asset(self, symbol):
        try:
            return await self._req("GET", f"{self.base}/v2/assets/{symbol}")
        except BrokerError:
            return None

    async def buy_bracket(self, symbol, qty, limit_price, take_profit, stop_loss, cid):
        """Kauf als Limit-Order mit angehängtem Gewinnziel und Stop-Loss beim Broker.
        Der Stop greift auch dann, wenn der Bot gerade nicht läuft."""
        return await self._req("POST", f"{self.base}/v2/orders", json={
            "symbol": symbol, "qty": str(int(qty)), "side": "buy", "type": "limit", "time_in_force": "day",
            "limit_price": f"{limit_price:.2f}", "order_class": "bracket", "client_order_id": cid,
            "take_profit": {"limit_price": f"{take_profit:.2f}"},
            "stop_loss": {"stop_price": f"{stop_loss:.2f}"},
        })

    async def cancel_symbol_orders(self, symbol):
        for o in await self.open_orders():
            if o["symbol"] == symbol:
                try:
                    await self._req("DELETE", f"{self.base}/v2/orders/{o['id']}")
                except BrokerError:
                    pass

    async def close_position(self, symbol):
        """Erst die Stop-/Ziel-Orders löschen, sonst sind die Stücke blockiert, dann die Position schließen."""
        await self.cancel_symbol_orders(symbol)
        import asyncio
        await asyncio.sleep(1.5)
        return await self._req("DELETE", f"{self.base}/v2/positions/{symbol}")

    async def close_all(self):
        await self._req("DELETE", f"{self.base}/v2/orders")
        return await self._req("DELETE", f"{self.base}/v2/positions", params={"cancel_orders": "true"})

    async def portfolio_history(self, period="1M"):
        return await self._req("GET", f"{self.base}/v2/account/portfolio/history", params={"period": period, "timeframe": "1D"})

    # ---------- Marktdaten
    async def snapshots(self, symbols):
        out = {}
        syms = [s for s in symbols if s and "." not in s]
        for i in range(0, len(syms), 100):
            chunk = syms[i:i + 100]
            j = await self._req("GET", f"{self.DATA}/v2/stocks/snapshots", params={"symbols": ",".join(chunk), "feed": "iex"})
            out.update(j or {})
        return out

    async def daily_bars(self, symbols, days=40):
        start = (datetime.now(timezone.utc) - timedelta(days=days * 1.6)).strftime("%Y-%m-%d")
        out, token = {}, None
        syms = [s for s in symbols if s and "." not in s]
        if not syms:
            return out
        while True:
            params = {"symbols": ",".join(syms[:100]), "timeframe": "1Day", "start": start, "feed": "iex", "limit": 10000, "adjustment": "split"}
            if token:
                params["page_token"] = token
            j = await self._req("GET", f"{self.DATA}/v2/stocks/bars", params=params)
            for k, v in (j.get("bars") or {}).items():
                out.setdefault(k, []).extend(v)
            token = j.get("next_page_token")
            if not token:
                return out

    async def news(self, since_iso=None, symbols=None, limit=50):
        params = {"limit": limit, "sort": "desc", "include_content": "false"}
        if since_iso:
            params["start"] = since_iso
        if symbols:
            params["symbols"] = ",".join(symbols)
        j = await self._req("GET", f"{self.DATA}/v1beta1/news", params=params)
        return j.get("news", [])
