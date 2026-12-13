"""Alpaca für Krypto: Konto, BTC-Position, Market-Orders (Betrag oder Stückzahl) und Kursdaten (BTC/USD)."""
from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone

SYMBOL = "BTC/USD"
POS_SYMBOL = "BTCUSD"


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
            text = (await r.text()).strip()
            try:
                body = json.loads(text) if text else None
            except ValueError:
                body = None
            where = url.split("//", 1)[-1].split("?", 1)[0]
            if r.status >= 400:
                msg = body.get("message") if isinstance(body, dict) else (text[:200] or "leere Antwort")
                if r.status in (401, 403):
                    msg = f"{msg} – Key-ID/Secret prüfen (Testkonto-Schlüssel, Krypto freigeschaltet?)"
                raise BrokerError(f"Alpaca {r.status} bei {where}: {msg}")
            if body is None and text:
                raise BrokerError(f"Alpaca {r.status} bei {where}: keine JSON-Antwort ({text[:200]})")
            return body

    # ---------- Konto und Orders
    async def account(self):
        return await self._req("GET", f"{self.base}/v2/account")

    async def btc_qty(self) -> float:
        try:
            p = await self._req("GET", f"{self.base}/v2/positions/{POS_SYMBOL}")
            return float(p.get("qty_available") or p.get("qty") or 0)
        except BrokerError as e:
            if "404" in str(e):
                return 0.0
            raise

    async def market(self, side, cid, notional=None, qty=None):
        """Market-Order für BTC/USD. Kauf über Dollar-Betrag, Verkauf über Stückzahl. Wartet bis zu 30 s auf die Ausführung."""
        body = {"symbol": SYMBOL, "side": side, "type": "market", "time_in_force": "gtc", "client_order_id": cid}
        if notional is not None:
            body["notional"] = f"{notional:.2f}"
        else:
            body["qty"] = f"{qty:.9f}".rstrip("0").rstrip(".")
        o = await self._req("POST", f"{self.base}/v2/orders", json=body)
        for _ in range(30):
            if o.get("status") in ("filled", "canceled", "expired", "rejected"):
                break
            await asyncio.sleep(1)
            o = await self._req("GET", f"{self.base}/v2/orders/{o['id']}")
        return o

    async def recent_orders(self, n=50):
        return await self._req("GET", f"{self.base}/v2/orders", params={"status": "all", "limit": n, "symbols": SYMBOL}) or []

    # ---------- Kursdaten
    async def price(self) -> float:
        j = await self._req("GET", f"{self.DATA}/v1beta3/crypto/us/latest/trades", params={"symbols": SYMBOL})
        return float(j["trades"][SYMBOL]["p"])

    async def bars(self, timeframe="1Day", start=None, days=None):
        """Kerzen [{t,o,h,l,c,v}] aufsteigend; start als ISO-Datum oder days zurück."""
        if start is None:
            start = (datetime.now(timezone.utc) - timedelta(days=days or 30)).strftime("%Y-%m-%dT00:00:00Z")
        out, token = [], None
        while True:
            params = {"symbols": SYMBOL, "timeframe": timeframe, "start": start, "limit": 10000, "sort": "asc"}
            if token:
                params["page_token"] = token
            j = await self._req("GET", f"{self.DATA}/v1beta3/crypto/us/bars", params=params)
            out.extend((j.get("bars") or {}).get(SYMBOL) or [])
            token = j.get("next_page_token")
            if not token:
                return out
