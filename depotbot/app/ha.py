"""Home Assistant: Push-Nachrichten mit Knöpfen, Rückmeldungen per WebSocket, Sensoren für Dashboards."""
from __future__ import annotations

import asyncio
import json

import aiohttp

ACTION_PREFIX = "DEPOTBOT_"


class HomeAssistant:
    def __init__(self, ctx):
        self.ctx = ctx
        s = ctx.settings
        self.url, self.ws_url, self.token = s.ha_url, s.ha_ws_url, s.ha_token
        self.handlers = []  # async fn(action: str, data: dict)

    @property
    def ready(self):
        return bool(self.url and self.token)

    async def call(self, domain, service, data):
        if not self.ready:
            return
        async with self.ctx.http.post(f"{self.url}/api/services/{domain}/{service}", json=data,
                                      headers={"Authorization": f"Bearer {self.token}"}) as r:
            if r.status >= 400:
                self.ctx.db.log(f"HA {domain}.{service}: {r.status} {await r.text()}", "warn")

    async def notify(self, title, message, actions=None, tag=None, url=None, critical=False):
        svc = (self.ctx.settings.notify_service or "notify.notify").split(".", 1)
        data = {"title": title, "message": message}
        extra = {}
        if actions:
            extra["actions"] = actions
        if tag:
            extra["tag"] = tag
        if url:
            extra["url"] = url  # iOS: Tippen öffnet diese Seite
        if critical:
            extra["push"] = {"interruption-level": "time-sensitive"}
        if extra:
            data["data"] = extra
        await self.call(svc[0], svc[1] if len(svc) > 1 else "notify", data)

    async def set_sensor(self, entity, state, attrs):
        if not self.ready:
            return
        try:
            async with self.ctx.http.post(f"{self.url}/api/states/{entity}", json={"state": state, "attributes": attrs},
                                          headers={"Authorization": f"Bearer {self.token}"}) as r:
                await r.read()
        except aiohttp.ClientError:
            pass

    async def listen(self):
        """Wartet auf Knopfdrücke in Push-Nachrichten (Ereignis mobile_app_notification_action)."""
        if not self.ready or not self.ws_url:
            return
        while True:
            try:
                async with self.ctx.http.ws_connect(self.ws_url, heartbeat=30) as ws:
                    await ws.receive_json()  # auth_required
                    await ws.send_json({"type": "auth", "access_token": self.token})
                    if (await ws.receive_json()).get("type") != "auth_ok":
                        self.ctx.db.log("HA-WebSocket: Anmeldung abgelehnt", "warn")
                        await asyncio.sleep(300); continue
                    await ws.send_json({"id": 1, "type": "subscribe_events", "event_type": "mobile_app_notification_action"})
                    self.ctx.db.log("Verbunden mit Home Assistant, warte auf Freigaben vom iPhone")
                    async for msg in ws:
                        if msg.type != aiohttp.WSMsgType.TEXT:
                            continue
                        m = json.loads(msg.data)
                        if m.get("type") != "event":
                            continue
                        d = m["event"].get("data", {})
                        action = d.get("action", "")
                        if action.startswith(ACTION_PREFIX):
                            for h in self.handlers:
                                await h(action[len(ACTION_PREFIX):], d)
            except Exception as e:
                self.ctx.db.log(f"HA-WebSocket getrennt: {e}", "debug")
            await asyncio.sleep(15)
