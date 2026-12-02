"""Handelsregeln, Risikogrenzen und Freigaben.

Einstieg („buy the rumor“), nur wenn ALLES zutrifft:
  - Gerüchte-Wert ≥ entry_score, mindestens min_signal_types verschiedene Signaltypen, Zustand „rumor“ (nicht bestätigt)
  - Markt offen, nicht in den ersten 15 und letzten 20 Minuten
  - Kurs ≥ min_price, Anstieg der letzten 5 Tage < max_run_up_pct (nicht hinterherlaufen)
  - Budget, Positionsgröße, Anzahl Positionen, Käufe pro Tag und Tagesverlust-Limit eingehalten, Not-Aus nicht aktiv
  - optional: Claude hält das Gerücht für echt
Momentum-Fall (größere Position bis momentum_max_position_usd), nur wenn zusätzlich ALLES zutrifft:
  - Gerüchte-Wert ≥ momentum_score und mindestens 3 verschiedene Signaltypen
  - Volumen heute ≥ momentum_min_rvol × Durchschnitt und Kurs in 5 Tagen gestiegen (aber unter max_run_up_pct)
  - Claude-Prüfung „rumor“ mit Sicherheit ≥ momentum_min_ai_confidence (ohne API-Key: nie Momentum)
  Gesamtbudget, Tagesverlust-Limit und Stop-Loss gelten unverändert.
Marktumfeld und Trends (market.py):
  - Abverkauf im S&P 500 → keine Käufe; S&P 500 unter 20-Tage-Schnitt → halbe Größe, kein Momentum
  - keine Käufe kurz vor Quartalszahlen (earnings_block_days)
  - Bonus/Abzug auf den Gerüchte-Wert für Watchlist, gleiche Branche, starke/schwache Sektoren
Ausstieg („sell the news“), automatisch:
  - Nachricht bestätigt (Deal verkündet, Zahlen raus …) nach dem Kauf
  - Trailing-Stop: ab +trailing_start_pct Gewinn, Verkauf bei trailing_pct Rückgang vom Hoch
  - Zeitstopp nach max_hold_days Handelstagen, oder Gerücht ist eingeschlafen
  - Stop-Loss und Gewinnziel liegen zusätzlich als Bracket-Order beim Broker (greifen auch ohne Bot)
"""
from __future__ import annotations

import json
import math
import time
import uuid
from datetime import datetime
from zoneinfo import ZoneInfo

from . import analyst, perf
from .broker import BrokerError
from .collectors.volume import session_fraction

BERLIN = ZoneInfo("Europe/Berlin")
NY = ZoneInfo("America/New_York")
APPROVAL_TTL = 20 * 60


def business_days(since_ts: float, now: float) -> int:
    d0 = datetime.fromtimestamp(since_ts, NY).date(); d1 = datetime.fromtimestamp(now, NY).date()
    n, cur = 0, d0
    from datetime import timedelta
    while cur < d1:
        cur += timedelta(days=1)
        if cur.weekday() < 5:
            n += 1
    return n


def momentum_check(cand: dict, plan: dict, ai: dict | None, s) -> tuple[bool, str]:
    """Ist das ein Momentum-Fall, der eine größere Position rechtfertigt? Gibt (ja/nein, Begründung) zurück."""
    size = float(s.raw.get("momentum_max_position_usd") or 0)
    if size <= float(s.max_per_position_usd):
        return False, "Momentum aus"
    if cand.get("score", 0) < float(s.raw.get("momentum_score", 65)):
        return False, f"Wert {cand.get('score', 0):.0f} unter Momentum-Schwelle"
    if cand.get("types", 0) < 3:
        return False, "weniger als 3 Signaltypen"
    rvol = plan.get("rvol")
    if rvol is None or rvol < float(s.raw.get("momentum_min_rvol", 2.0)):
        return False, "Volumen nicht auffällig" if rvol is not None else "keine Volumendaten"
    run5 = plan.get("run5")
    if run5 is None or run5 <= 0:
        return False, "Kurs läuft nicht mit"
    if not ai or ai.get("verdict") != "rumor" or int(ai.get("confidence") or 0) < int(s.raw.get("momentum_min_ai_confidence", 4)):
        return False, "Claude-Sicherheit zu gering"
    return True, f"Momentum: Wert {cand['score']:.0f}, {cand['types']} Signaltypen, Volumen {rvol:.1f}×, {run5:+.1f} % in 5 Tagen, Claude {ai.get('confidence')}/5"


class Trader:
    def __init__(self, ctx):
        self.ctx = ctx
        ctx.ha.handlers.append(self.on_action)

    # ---------- Zustand
    @property
    def halted(self) -> dict | None:
        return self.ctx.db.get("halt")

    def halt(self, reason):
        self.ctx.db.set("halt", {"ts": time.time(), "reason": reason})
        self.ctx.db.log(f"NOT-AUS: {reason}", "warn")

    def resume(self):
        self.ctx.db.set("halt", None)
        self.ctx.db.log("Not-Aus aufgehoben, Bot handelt wieder")

    def today(self):
        return datetime.now(NY).strftime("%Y-%m-%d")

    # ---------- Hauptschritt (jede Minute)
    async def tick(self, scores: dict):
        c = self.ctx
        if not c.broker:
            return
        try:
            acct = await c.broker.account()
            clock = await c.broker.clock()
            positions = await c.broker.positions()
            orders = await c.broker.open_orders()
        except BrokerError as e:
            c.db.log(f"Broker nicht erreichbar: {e}", "warn")
            return
        c.account, c.positions, c.orders = acct, positions, orders
        c.market_open = bool(clock.get("is_open"))
        now = time.time()
        self._sync_meta(positions, now)

        # Tagesverlust-Limit
        equity, last_eq = float(acct.get("equity") or 0), float(acct.get("last_equity") or 0)
        day_pl = equity - last_eq
        c.day_pl = day_pl
        if day_pl <= -abs(c.settings.daily_loss_limit_usd) and c.db.get("loss_day") != self.today():
            c.db.set("loss_day", self.today())
            c.db.log(f"Tagesverlust {day_pl:.0f} $ erreicht das Limit: heute keine neuen Käufe", "warn")
            await c.ha.notify("Depotbot: Verlustlimit erreicht", f"Heute {day_pl:+.0f} $. Bis morgen keine neuen Käufe.", critical=True)

        await self._exits(scores, positions, now)
        await self._expire_approvals(now)
        if c.market_open and self._entry_window(clock):
            await self._entries(scores, positions, orders, acct, now)
        await self._publish(acct, positions, scores)
        await self._daily_summary(acct, positions, now)

    def _entry_window(self, clock) -> bool:
        try:
            nxt_close = datetime.fromisoformat(clock["next_close"]).timestamp()
        except Exception:
            return True
        n = datetime.now(NY)
        after_open = (n.hour * 60 + n.minute) >= 9 * 60 + 45
        return after_open and nxt_close - time.time() > 20 * 60

    def _sync_meta(self, positions, now):
        db = self.ctx.db
        held = set()
        for p in positions:
            t = p["symbol"]; held.add(t)
            px = float(p.get("current_price") or 0)
            m = db.q("SELECT * FROM positions_meta WHERE ticker=?", (t,))
            if not m:
                db.x("INSERT INTO positions_meta VALUES(?,?,?,?,?,?)", (t, now, float(p["avg_entry_price"]), px, 0, "vorhanden"))
            elif px > (m[0]["high_price"] or 0):
                db.x("UPDATE positions_meta SET high_price=? WHERE ticker=?", (px, t))
        for m in db.q("SELECT ticker FROM positions_meta"):
            if m["ticker"] not in held:
                db.x("DELETE FROM positions_meta WHERE ticker=?", (m["ticker"],))
                db.set("cooldown:" + m["ticker"], now)

    # ---------- Ausstieg
    async def _exits(self, scores, positions, now):
        c = self.ctx
        s = c.settings
        for p in positions:
            t = p["symbol"]
            if float(p.get("qty") or 0) <= 0:
                continue  # keine Leerverkäufe, nichts anfassen
            meta = (c.db.q("SELECT * FROM positions_meta WHERE ticker=?", (t,)) or [{}])[0]
            entry_ts = meta.get("entry_ts") or now
            px = float(p.get("current_price") or 0)
            entry = float(p.get("avg_entry_price") or 0)
            gain = (px / entry - 1) * 100 if entry else 0
            high = max(meta.get("high_price") or px, px)
            sc = scores.get(t, {})
            reason = None
            conf = [x for x in sc.get("confirmed", []) if x["ts"] > entry_ts]
            if sc.get("state") == "confirmed" and conf:
                reason = f"Sell the news: {conf[0]['title'][:120]}"
            elif high and entry and (high / entry - 1) * 100 >= s.trailing_start_pct and px <= high * (1 - s.trailing_pct / 100):
                reason = f"Trailing-Stop: {s.trailing_pct:g} % unter Hoch ({high:.2f} $)"
            elif s.raw.get("trump_sell_on_negative", True) and any(
                    x["ts"] > entry_ts and x["weight"] >= 2 for x in sc.get("trump_neg", [])):
                reason = "Trump negativ: " + [x for x in sc["trump_neg"] if x["ts"] > entry_ts][0]["title"][7:120]
            elif business_days(entry_ts, now) >= s.max_hold_days:
                reason = f"Haltedauer von {s.max_hold_days} Handelstagen erreicht"
            elif business_days(entry_ts, now) >= 3 and sc.get("score", 0) < 10 and meta.get("reason") != "vorhanden":
                reason = "Gerücht ist eingeschlafen (Wert unter 10)"
            if not reason or not c.market_open:
                continue
            if c.db.get(f"exiting:{t}") and now - c.db.get(f"exiting:{t}") < 600:
                continue
            if s.approval_mode == "signal":
                if c.db.get(f"exitsig:{t}") != self.today():
                    c.db.set(f"exitsig:{t}", self.today())
                    await c.ha.notify(f"Depotbot: {t} verkaufen?", f"{reason}\nKurs {px:.2f} $ ({gain:+.1f} %). Nur Signal, keine Order.")
                continue
            c.db.set(f"exiting:{t}", now)
            try:
                await c.broker.close_position(t)
                self._record(t, "sell", float(p["qty"]), px, "", reason)
                c.db.log(f"VERKAUF {t} {p['qty']} Stk ~{px:.2f} $ ({gain:+.1f} %) – {reason}")
                await c.ha.notify(f"Depotbot: {t} verkauft", f"{reason}\n{p['qty']} Stk zu ~{px:.2f} $, {gain:+.1f} %.")
            except BrokerError as e:
                c.db.log(f"Verkauf {t} fehlgeschlagen: {e}", "warn")

    # ---------- Einstieg
    async def _entries(self, scores, positions, orders, acct, now):
        c = self.ctx
        s = c.settings
        if self.halted or c.db.get("loss_day") == self.today():
            return
        mk = getattr(c, "market", None)
        reg = mk.regime() if mk else {"state": "aus", "factor": 1.0, "text": ""}
        if reg["factor"] <= 0:
            if c.db.get("regime_block") != self.today():
                c.db.set("regime_block", self.today())
                c.db.log(f"Marktfilter: {reg['text']}", "warn")
                await c.ha.notify("Depotbot: Marktfilter", reg["text"])
            return
        held = {p["symbol"] for p in positions}
        pending_buy = {o["symbol"] for o in orders if o["side"] == "buy"}
        open_appr = {a["ticker"]: a for a in c.db.q("SELECT * FROM approvals WHERE status='pending'")}
        invested = sum(float(p.get("market_value") or 0) for p in positions)
        reserved = sum(float(o.get("limit_price") or 0) * float(o.get("qty") or 0) for o in orders if o["side"] == "buy")
        reserved += sum(a["qty"] * a["limit_price"] for a in open_appr.values())
        new_today = c.db.get("new:" + self.today(), 0)
        slots = s.max_positions - len(held) - len(pending_buy) - len(open_appr)
        cands = []
        for x in scores.values():
            if x["state"] != "rumor" or x["types"] < s.min_signal_types or x["ticker"] in held \
                    or x["ticker"] in pending_buy or x["ticker"] in open_appr:
                continue
            info = mk.info(x["ticker"]) if mk else {"bonus": 0.0, "bonus_why": "", "earnings": None}
            eff = x["score"] + info["bonus"]
            if eff >= s.entry_score:
                cands.append(dict(x, eff_score=round(eff, 1), market=info))
        cands.sort(key=lambda x: -x["eff_score"])
        for cand in cands:
            if slots <= 0 or new_today >= s.max_new_per_day:
                break
            t = cand["ticker"]
            if now - (c.db.get("cooldown:" + t) or 0) < 3 * 86400 or now - (c.db.get("rejected:" + t) or 0) < 86400:
                continue
            if c.db.get(f"skip:{t}") and now - c.db.get(f"skip:{t}")["ts"] < 3 * 3600:
                continue
            er = cand["market"].get("earnings")
            if er and er >= datetime.now(NY).date().isoformat():
                self._skip(t, f"Quartalszahlen am {er[8:10]}.{er[5:7]}. – kein Kauf davor")
                continue
            budget_left = s.budget_usd - invested - reserved
            free = min(budget_left, float(acct.get("buying_power") or 0))
            size = min(s.max_per_position_usd, free) * reg["factor"]
            plan = await self._plan(cand, size)
            if not plan:
                continue
            # Volumen und Kursverlauf gehen mit in die Claude-Prüfung
            cand["vol"] = {**(cand.get("vol") or {}), "rvol": round(plan["rvol"], 2) if plan.get("rvol") is not None else None,
                           "run5": round(plan["run5"], 1) if plan.get("run5") is not None else None}
            v = None
            if c.settings.ai_ready:
                v = await analyst.check(c, cand)
                if v and v.get("verdict") != "rumor":
                    self._skip(t, f"Claude: {v.get('verdict')} – {v.get('summary', '')}")
                    continue
                plan["ai"] = v
            mom, mwhy = momentum_check(cand, plan, v, s)
            if mom and reg["factor"] < 1:
                mom = False
            if mom:
                big = math.floor(min(float(s.raw.get("momentum_max_position_usd")), free) / plan["limit"])
                if big > plan["qty"]:
                    plan["qty"], plan["momentum"] = big, mwhy
                    c.db.log(f"{t}: {mwhy} → Position bis {s.raw.get('momentum_max_position_usd'):g} $")
            plan["meta"] = {"parts": cand["parts"], "score": cand["score"], "eff_score": cand["eff_score"],
                            "bonus": cand["market"].get("bonus_why", ""), "sector": cand["market"].get("etf"),
                            "regime": reg["state"], "momentum": bool(plan.get("momentum")), "rvol": plan.get("rvol")}
            slots -= 1; new_today += 1; reserved += plan["qty"] * plan["limit"]
            c.db.set("new:" + self.today(), new_today)
            await self._propose(cand, plan)

    def _skip(self, t, why):
        self.ctx.db.set(f"skip:{t}", {"ts": time.time(), "why": why})
        self.ctx.db.log(f"{t} übersprungen: {why}")

    async def _plan(self, cand, size):
        c = self.ctx
        s = c.settings
        t = cand["ticker"]
        asset = await c.broker.asset(t)
        if not asset or not asset.get("tradable") or asset.get("status") != "active":
            return self._skip(t, "bei Alpaca nicht handelbar")
        snap = (await c.broker.snapshots([t])).get(t) or {}
        q = snap.get("latestQuote") or {}
        last = (snap.get("latestTrade") or {}).get("p") or (snap.get("dailyBar") or {}).get("c")
        if not last:
            return self._skip(t, "kein aktueller Kurs")
        ask = q.get("ap") or 0
        ref = ask if ask and abs(ask / last - 1) < 0.02 else last  # veraltete Quotes ignorieren
        if ref < s.min_price_usd:
            return self._skip(t, f"Kurs {ref:.2f} $ unter Mindestkurs")
        vol = cand.get("vol") or {}
        run5, rvol = vol.get("run5"), vol.get("rvol")
        if run5 is None or rvol is None:
            bars = (await c.broker.daily_bars([t], days=30)).get(t) or []
            today = snap.get("dailyBar") or {}
            hist = [x for x in bars if x.get("t", "")[:10] != today.get("t", "")[:10]][-20:]
            if run5 is None and len(hist) >= 5:
                run5 = (last / hist[-5]["c"] - 1) * 100
            if rvol is None and len(hist) >= 10 and today.get("v"):
                avg = sum(x["v"] for x in hist) / len(hist)
                rvol = (today["v"] / session_fraction()) / avg if avg > 0 else None
        if run5 is not None and run5 >= s.max_run_up_pct:
            return self._skip(t, f"schon {run5:.0f} % in 5 Tagen gestiegen")
        limit = round(ref * 1.004, 2)
        qty = math.floor(size / limit) if size > 0 else 0
        if qty < 1:
            return self._skip(t, f"Budget reicht nicht für 1 Stück ({limit:.2f} $)")
        return {"qty": qty, "limit": limit, "tp": round(limit * (1 + s.take_profit_pct / 100), 2),
                "sl": round(limit * (1 - s.stop_loss_pct / 100), 2), "run5": run5, "rvol": rvol}

    async def _propose(self, cand, plan):
        c = self.ctx
        s = c.settings
        t = cand["ticker"]
        why = self._why(cand)
        aid = uuid.uuid4().hex[:10]
        bon = (cand.get("market") or {}).get("bonus_why")
        text = (f"Gerüchte-Wert {cand['score']:.0f}{f' ({bon})' if bon else ''} · {why}\n"
                f"{plan['qty']} Stk × {plan['limit']:.2f} $ = {plan['qty'] * plan['limit']:.0f} $ · "
                f"Stop {plan['sl']:.2f} · Ziel {plan['tp']:.2f}")
        if plan.get("momentum"):
            text += f"\n🚀 {plan['momentum']}"
        if plan.get("ai"):
            text += f"\nClaude: {plan['ai'].get('summary', '')}"
        if s.approval_mode == "auto":
            await self._place(t, plan, cand, auto=True)
            return
        status = "pending" if s.approval_mode == "approve" else "signal"
        c.db.x("INSERT INTO approvals VALUES(?,?,?,?,?,?,?,?,?,?)",
               (aid, time.time(), t, "buy", plan["qty"], plan["limit"], why, status, None, json.dumps({"plan": plan, "cand": cand})))
        if status == "signal":
            await c.ha.notify(f"Depotbot-Signal: {t} ({c.tickers.name(t)[:30]})", text + "\nNur Signal, keine Order.", tag=f"depotbot-{t}")
            c.db.log(f"Signal {t}: {why}")
            return
        await c.ha.notify(f"Depotbot: {t} kaufen?", text + "\nGilt 20 Minuten.", tag=f"depotbot-{aid}",
                          actions=[{"action": f"DEPOTBOT_APPROVE_{aid}", "title": "Kaufen"},
                                   {"action": f"DEPOTBOT_REJECT_{aid}", "title": "Ablehnen", "destructive": True}],
                          critical=True)
        c.db.log(f"Freigabe angefragt {t}: {plan['qty']} Stk zu {plan['limit']:.2f} $ – {why}")

    def _why(self, cand):
        labels = {"social": "Reddit", "filing": "SEC-Meldung", "news": "Gerücht in News", "volume": "Volumen", "claude": "Gerüchte-Radar"}
        parts = ", ".join(f"{labels[k]} {v:.0f}" for k, v in sorted(cand["parts"].items(), key=lambda kv: -kv[1]) if v > 0)
        ev = cand["evidence"][0]["title"][:90] if cand.get("evidence") else ""
        return parts + (f" – {ev}" if ev else "")

    async def _place(self, t, plan, cand, auto=False, approval_id=None):
        c = self.ctx
        try:
            o = await c.broker.buy_bracket(t, plan["qty"], plan["limit"], plan["tp"], plan["sl"], f"depotbot-{uuid.uuid4().hex[:12]}")
        except BrokerError as e:
            c.db.log(f"Kauf {t} abgelehnt: {e}", "warn")
            await c.ha.notify(f"Depotbot: Kauf {t} fehlgeschlagen", str(e))
            return False
        self._record(t, "buy", plan["qty"], plan["limit"], o.get("id", ""), ("🚀 " if plan.get("momentum") else "") + self._why(cand),
                     plan.get("meta"))
        c.db.x("INSERT OR REPLACE INTO positions_meta VALUES(?,?,?,?,?,?)", (t, time.time(), plan["limit"], plan["limit"], cand["score"], self._why(cand)))
        mom = " · Momentum" if plan.get("momentum") else ""
        c.db.log(f"KAUF {t} {plan['qty']} Stk Limit {plan['limit']:.2f} $ (Stop {plan['sl']:.2f}, Ziel {plan['tp']:.2f}){' automatisch' if auto else ''}{mom}")
        await c.ha.notify(f"Depotbot: Kauforder {t}{' 🚀' if mom else ''}",
                          f"{plan['qty']} Stk Limit {plan['limit']:.2f} $ = {plan['qty'] * plan['limit']:.0f} $ · Stop {plan['sl']:.2f} · Ziel {plan['tp']:.2f}"
                          + (f"\n{plan['momentum']}" if mom else ""))
        return True

    def _record(self, t, side, qty, price, oid, reason, data=None):
        self.ctx.db.x("INSERT INTO trades VALUES(?,?,?,?,?,?,?,?,?)",
                      (uuid.uuid4().hex, time.time(), t, side, qty, price, oid, reason, json.dumps(data or {})))

    # ---------- Freigaben
    async def decide(self, aid: str, approve: bool, via="iPhone") -> str:
        c = self.ctx
        row = c.db.q("SELECT * FROM approvals WHERE id=?", (aid,))
        if not row:
            return "Unbekannte Freigabe"
        a = row[0]
        if a["status"] != "pending":
            return f"Schon erledigt ({a['status']})"
        if not approve:
            c.db.x("UPDATE approvals SET status='rejected', decided_ts=? WHERE id=?", (time.time(), aid))
            c.db.set("rejected:" + a["ticker"], time.time())
            c.db.log(f"Freigabe {a['ticker']} abgelehnt ({via})")
            return "Abgelehnt"
        if time.time() - a["ts"] > APPROVAL_TTL:
            c.db.x("UPDATE approvals SET status='expired' WHERE id=?", (aid,))
            return "Abgelaufen"
        if self.halted:
            return "Not-Aus aktiv"
        d = json.loads(a["data"])
        plan, cand = d["plan"], d["cand"]
        # Kurs darf sich seit dem Vorschlag nicht zu weit bewegt haben
        snap = (await c.broker.snapshots([a["ticker"]])).get(a["ticker"]) or {}
        last = (snap.get("latestTrade") or {}).get("p")
        if last and last > plan["limit"] * 1.03:
            c.db.x("UPDATE approvals SET status='stale', decided_ts=? WHERE id=?", (time.time(), aid))
            await c.ha.notify(f"Depotbot: {a['ticker']} nicht gekauft", f"Kurs ist auf {last:.2f} $ gestiegen (Vorschlag {plan['limit']:.2f} $).")
            return "Kurs davongelaufen"
        c.db.x("UPDATE approvals SET status='approved', decided_ts=? WHERE id=?", (time.time(), aid))
        ok = await self._place(a["ticker"], plan, cand, approval_id=aid)
        return "Order gesendet" if ok else "Order abgelehnt"

    async def on_action(self, action: str, data: dict):
        if action.startswith("APPROVE_"):
            await self.decide(action[8:], True)
        elif action.startswith("REJECT_"):
            await self.decide(action[7:], False)
        elif action == "STOP":
            self.halt("per Push-Nachricht")

    async def _expire_approvals(self, now):
        for a in self.ctx.db.q("SELECT * FROM approvals WHERE status='pending' AND ts<?", (now - APPROVAL_TTL,)):
            self.ctx.db.x("UPDATE approvals SET status='expired' WHERE id=?", (a["id"],))
            self.ctx.db.log(f"Freigabe {a['ticker']} nach 20 Minuten verfallen")

    # ---------- Ausgaben
    async def _publish(self, acct, positions, scores):
        c = self.ctx
        if c.db.get("pub_ts", 0) > time.time() - 120:
            return
        c.db.set("pub_ts", time.time())
        top = sorted(scores.values(), key=lambda x: -x["score"])[:5]
        await c.ha.set_sensor("sensor.depotbot_depotwert", round(float(acct.get("equity") or 0), 2),
                              {"unit_of_measurement": "USD", "friendly_name": "Depotbot Depotwert", "icon": "mdi:robot-outline",
                               "tagesergebnis": round(c.day_pl, 2), "positionen": len(positions),
                               "modus": "Echtgeld" if c.settings.live else "Testkonto"})
        await c.ha.set_sensor("sensor.depotbot_status", "Not-Aus" if self.halted else ("handelt" if c.market_open else "Markt geschlossen"),
                              {"friendly_name": "Depotbot Status", "icon": "mdi:robot-outline", "freigabe": c.settings.approval_mode})
        mk = getattr(c, "market", None)
        if mk:
            reg = mk.regime()
            secs = (c.db.get("market") or {}).get("sectors") or []
            await c.ha.set_sensor("sensor.depotbot_marktlage", reg["state"],
                                  {"friendly_name": "Depotbot Marktlage", "icon": "mdi:chart-bell-curve-cumulative", "text": reg.get("text", ""),
                                   "starke_sektoren": [f"{x['name']} {x['vs_spy']:+.1f} %" for x in secs[:3]],
                                   "schwache_sektoren": [f"{x['name']} {x['vs_spy']:+.1f} %" for x in secs[-3:]]})
        try:
            pf = await perf.compute(c)
            g = {x["key"]: x for x in pf["groups"]}
            alle = g.get("alle") or {}
            await c.ha.set_sensor("sensor.depotbot_auswertung", alle.get("hit_rate") if alle.get("hit_rate") is not None else "unbekannt",
                                  {"friendly_name": "Depotbot Trefferquote", "icon": "mdi:target", "unit_of_measurement": "%",
                                   "trades": alle.get("trades", 0), "ergebnis_usd": alle.get("pl_usd", 0),
                                   "schnitt_vs_sp500": alle.get("avg_vs_spy"),
                                   "quellen": {x["name"]: {"trades": x["trades"], "treffer_pct": x["hit_rate"], "schnitt_pct": x["avg_pct"],
                                                           "vs_sp500": x["avg_vs_spy"]} for x in pf["groups"]}})
        except Exception as e:
            c.db.log(f"Auswertung: {e}", "warn")
        await c.ha.set_sensor("sensor.depotbot_top_geruecht", top[0]["ticker"] if top else "–",
                              {"friendly_name": "Depotbot Top-Gerücht", "icon": "mdi:ear-hearing",
                               "kandidaten": [{"ticker": x["ticker"], "wert": x["score"], "zustand": x["state"]} for x in top]})

    async def _daily_summary(self, acct, positions, now):
        c = self.ctx
        b = datetime.now(BERLIN)
        key = b.strftime("%Y-%m-%d")
        if b.weekday() >= 5 or b.hour < 22 or (b.hour == 22 and b.minute < 15) or c.db.get("summary_day") == key:
            return
        c.db.set("summary_day", key)
        since = time.time() - 86400
        tr = c.db.q("SELECT * FROM trades WHERE ts>=? ORDER BY ts", (since,))
        lines = [f"Depotwert {float(acct.get('equity') or 0):,.0f} $ ({c.day_pl:+.0f} $ heute), {len(positions)} Positionen."]
        if tr:
            lines.append("Trades: " + ", ".join(f"{'Kauf' if x['side'] == 'buy' else 'Verkauf'} {x['ticker']}" for x in tr))
        for p in positions:
            lines.append(f"{p['symbol']}: {float(p['unrealized_plpc']) * 100:+.1f} %")
        await c.ha.notify("Depotbot: Tagesbilanz", "\n".join(lines))
