"""Handelsablauf: zwei getrennte Töpfe (Zyklus und Swing) auf einem Alpaca-Konto.

- Jede Minute: Kurs holen, Swing-Stop/Ziel prüfen, Tagesverlust-Limit prüfen.
- Nach jeder abgeschlossenen 4h-Kerze: Swing-Modell rechnen, ggf. kaufen/verkaufen.
- Einmal täglich nach 00:10 UTC: Zyklusphase bestimmen, Zyklus-Topf auf die Zielgewichtung bringen, Backtest auffrischen.

Die Töpfe werden im Bot verbucht (Bargeld und BTC je Topf). Der Bot handelt nie mehr als das eingestellte Budget,
auch wenn das Alpaca-Konto mehr Geld hat. Im Modus „signal“ werden die Käufe nur simuliert und gemeldet.
"""
from __future__ import annotations

import asyncio
import time
import uuid
from datetime import datetime, timezone

from . import backtest, cycle, swing
from .broker import BrokerError
from .indicators import bars_to_cols

H4 = 4 * 3600
HISTORY_START = "2021-01-01T00:00:00Z"


def utc_today():
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def iso_ts(t):
    return datetime.fromisoformat(t.replace("Z", "+00:00")).timestamp()


class Trader:
    def __init__(self, ctx):
        self.ctx = ctx
        self.s = ctx.settings
        self.db = ctx.db
        self.broker = ctx.broker
        self.sw = swing.Swing(self.s.swing_params())
        self.fee = float(self.s.fee_pct) / 100
        self.price = None
        self.phase = self.db.get("phase")
        self.st = self.db.get("swing_state")
        self._init_sleeves()
        self._last_sensor = 0
        self._last_equity = 0
        self._surplus_warned = False

    # ---------- Töpfe
    def _init_sleeves(self):
        budget, share = float(self.s.budget_usd), float(self.s.long_share_pct) / 100
        want = {"cycle": round(budget * share, 2), "swing": round(budget * (1 - share), 2)}
        sl = self.db.get("sleeves")
        if not sl:
            sl = {k: {"alloc": v, "cash": v, "btc": 0.0} for k, v in want.items()}
            self.db.log(f"Töpfe angelegt: Zyklus {want['cycle']:.0f} $, Swing {want['swing']:.0f} $")
        else:
            for k, v in want.items():
                d = v - sl[k]["alloc"]
                if abs(d) > 0.005:
                    sl[k]["cash"] = max(0.0, sl[k]["cash"] + d)
                    sl[k]["alloc"] = v
                    self.db.log(f"Budget {k}: um {d:+.0f} $ angepasst (neue Einstellung)")
        self.sleeves = sl
        self.db.set("sleeves", sl)

    def save(self):
        self.db.set("sleeves", self.sleeves)
        self.db.set("swing_state", self.st)

    def eq(self, k, px=None):
        px = px or self.price or 0
        return self.sleeves[k]["cash"] + self.sleeves[k]["btc"] * px

    @property
    def halted(self):
        return self.db.get("halted")

    def halt(self, reason):
        self.db.set("halted", {"ts": time.time(), "reason": reason})
        self.db.log(f"Not-Aus: {reason}", "warn")

    def resume(self):
        self.db.set("halted", None)
        self.db.log("Not-Aus aufgehoben")

    def loss_halt(self):
        return self.db.get("loss_day") == utc_today()

    # ---------- Ausführung
    async def _buy(self, model, usd, reason, px):
        sl = self.sleeves[model]
        usd = min(usd, sl["cash"])
        if usd < 10:
            return None
        cid = f"btcbot-{model}-{uuid.uuid4().hex[:10]}"
        if self.s.auto:
            o = await self.broker.market("buy", cid, notional=usd)
            if o.get("status") != "filled":
                self.db.log(f"Kauf {model} nicht ausgeführt: Status {o.get('status')}", "warn")
                return None
            q, p = float(o["filled_qty"]), float(o["filled_avg_price"])
            spent, oid = q * p, o["id"]
        else:
            p, oid = px, None
            q, spent = usd / px, usd
        net = q * (1 - self.fee)  # Alpaca zieht die Gebühr in BTC ab
        sl["cash"] -= spent
        sl["btc"] += net
        self.db.add_trade(id=cid, model=model, side="buy", qty=net, price=p, usd=spent, order_id=oid, reason=reason,
                          data={"simulated": not self.s.auto})
        self.save()
        self.db.log(f"{'KAUF' if self.s.auto else 'Signal Kauf'} {model}: {spent:.2f} $ zu {p:,.0f} $ · {reason}")
        await self._push(f"₿ {'Kauf' if self.s.auto else 'Signal: Kauf'} ({self._mname(model)})",
                         f"{spent:,.0f} $ zu {p:,.0f} $\n{reason}")
        return {"qty": net, "price": p, "usd": spent}

    async def _sell(self, model, qty, reason, px, pnl_base=None):
        sl = self.sleeves[model]
        qty = min(qty, sl["btc"])
        if qty * px < 1:
            sl["btc"] = max(0.0, sl["btc"] - qty)
            self.save()
            return None
        cid = f"btcbot-{model}-{uuid.uuid4().hex[:10]}"
        if self.s.auto:
            avail = await self.broker.btc_qty()
            qty = min(qty, avail)
            if qty <= 0:
                self.db.log(f"Verkauf {model}: keine BTC im Konto", "warn")
                sl["btc"] = 0.0
                self.save()
                return None
            o = await self.broker.market("sell", cid, qty=qty)
            if o.get("status") != "filled":
                self.db.log(f"Verkauf {model} nicht ausgeführt: Status {o.get('status')}", "warn")
                return None
            q, p, oid = float(o["filled_qty"]), float(o["filled_avg_price"]), o["id"]
        else:
            q, p, oid = qty, px, None
        proceeds = q * p * (1 - self.fee)
        sl["btc"] = max(0.0, sl["btc"] - q)
        sl["cash"] += proceeds
        pnl = proceeds - pnl_base if pnl_base else None
        self.db.add_trade(id=cid, model=model, side="sell", qty=q, price=p, usd=proceeds, order_id=oid, reason=reason,
                          pnl_usd=pnl, data={"simulated": not self.s.auto})
        self.save()
        self.db.log(f"{'VERKAUF' if self.s.auto else 'Signal Verkauf'} {model}: {q:.6f} BTC zu {p:,.0f} $ · {reason}"
                    + (f" · Ergebnis {pnl:+.2f} $" if pnl is not None else ""))
        await self._push(f"₿ {'Verkauf' if self.s.auto else 'Signal: Verkauf'} ({self._mname(model)})",
                         f"{q * p:,.0f} $ zu {p:,.0f} $" + (f" · {pnl:+.2f} $" if pnl is not None else "") + f"\n{reason}")
        return {"qty": q, "price": p, "usd": proceeds, "pnl": pnl}

    @staticmethod
    def _mname(m):
        return {"cycle": "Zyklus", "swing": "Swing"}[m]

    async def _push(self, title, msg, critical=False):
        if self.s.push_trades or critical:
            await self.ctx.ha.notify(title, msg, tag="btcbot", critical=critical)

    async def reconcile(self):
        """Gleicht die Töpfe mit dem echten BTC-Bestand ab (Gebühren, Rundung, manuelle Verkäufe)."""
        if not self.s.auto:
            return
        have = await self.broker.btc_qty()
        total = self.sleeves["cycle"]["btc"] + self.sleeves["swing"]["btc"]
        if total > 0 and have < total * 0.999:
            f = have / total
            for k in self.sleeves:
                self.sleeves[k]["btc"] *= f
            self.save()
            if f < 0.98:
                self.db.log(f"Weniger BTC im Konto als verbucht: Töpfe auf {f * 100:.1f} % angepasst", "warn")
        elif have > total * 1.01 + 1e-5 and not self._surplus_warned:
            self._surplus_warned = True
            self.db.log(f"Im Konto liegen {have - total:.6f} BTC mehr als der Bot verbucht hat; die rührt er nicht an.", "warn")

    # ---------- Ablauf
    async def tick(self):
        px = await self.broker.price()
        self.price = px
        await self.reconcile()
        today = utc_today()
        if self.db.get("day") != today:
            self.db.set("day", today)
            self.db.set("swing_day_start", self.eq("swing", px))
        start = self.db.get("swing_day_start") or self.eq("swing", px)
        limit = float(self.s.daily_loss_limit_usd)
        if limit > 0 and not self.loss_halt() and self.eq("swing", px) < start - limit:
            self.db.set("loss_day", today)
            self.db.log(f"Tagesverlust-Limit Swing erreicht ({start - self.eq('swing', px):.2f} $): heute keine neuen Swing-Käufe", "warn")
            await self._push("₿ Tagesverlust-Limit", "Swing-Topf: heute keine neuen Käufe mehr.", critical=True)

        # Stop/Ziel des Swing-Trades mit dem aktuellen Kurs
        if self.st and self.st.get("pos"):
            hit = self.sw.check_intrabar(self.st, px, px, px)
            if hit:
                await self._close_swing(hit[1], px)

        await self._maybe_4h()
        await self._maybe_daily()

        now = time.time()
        if now - self._last_equity >= 900:
            self._last_equity = now
            self.db.add_equity(self.eq("cycle") + self.eq("swing"), self.eq("cycle"), self.eq("swing"), px)
        if now - self._last_sensor >= 300:
            self._last_sensor = now
            await self.publish()

    async def _close_swing(self, why, px):
        cost = self.st.get("cost")
        await self._sell("swing", self.sleeves["swing"]["btc"], why, px, pnl_base=cost)
        swing.Swing.flat(self.st)
        self.save()

    async def _maybe_4h(self):
        now = time.time()
        last_done = int(now // H4) * H4 - H4  # Beginn der letzten abgeschlossenen 4h-Kerze
        if now - (last_done + H4) < 60:  # eine Minute Puffer, bis Alpaca die Kerze fertig hat
            last_done -= H4
        if (self.db.get("swing_last_bar") or 0) >= last_done:
            return
        bars = await self.broker.bars("4Hour", days=150)
        bars = [b for b in bars if iso_ts(b["t"]) <= last_done]
        if len(bars) < 400:
            self.db.log(f"Zu wenige 4h-Kerzen ({len(bars)}), Swing wartet", "warn")
            return
        ind = swing.prepare(bars_to_cols(bars), self.s.swing_params())
        ts = [iso_ts(b["t"]) for b in bars]
        self.db.set("swing_ind", {k: ind[k][-1] for k in ("c", "ema50", "ema200", "adx", "atr", "rsi", "bb_low", "bb_mid", "don_prev")}
                    | {"t": bars[-1]["t"]})
        if not self.st:  # erster Start: Regime aus der Vergangenheit herleiten, ohne zu handeln
            self.st = swing.new_state()
            for i in range(len(bars)):
                self.sw.on_close(ind, i, self.st, blocked=True)
            self.db.set("swing_last_bar", ts[-1])
            self.save()
            self.db.log(f"Swing-Modell bereit · Regime: {swing.REGIME_TXT[self.st['regime']]}")
            return
        prev = self.db.get("swing_last_bar") or 0
        todo = [i for i in range(len(bars)) if ts[i] > prev]
        for i in todo:
            newest = i == len(bars) - 1
            blocked = bool(self.halted or self.loss_halt() or not newest)
            was_pos = self.st.get("pos")
            act = self.sw.on_close(ind, i, self.st, blocked)
            if act and act["side"] == "buy":
                usd = self.eq("swing") * act["size_frac"]
                res = await self._buy("swing", usd, f"Swing ({'Trend' if act['mode'] == 'trend' else 'Seitwärts'}): {act['why']}", self.price)
                if res:
                    self.st["cost"] = res["usd"]
                    self.st["entry"] = res["price"]
                else:
                    swing.Swing.flat(self.st)
            elif act and act["side"] == "sell" and was_pos:
                await self._close_swing(act["why"], self.price)
        self.db.set("swing_last_bar", ts[-1])
        self.save()

    async def _maybe_daily(self, force=False):
        now = datetime.now(timezone.utc)
        today = utc_today()
        if not force and (self.db.get("cycle_day") == today or now.hour * 60 + now.minute < 10):
            return
        self.db.set("cycle_day", today)
        daily = [b for b in await self.broker.bars("1Day", start=HISTORY_START) if b["t"][:10] < today]
        if len(daily) < 230:
            self.db.log(f"Zu wenige Tageskerzen ({len(daily)}) für das Zyklus-Modell", "warn")
            return
        cols = bars_to_cols(daily)
        series = cycle.analyze(cols, self.s.cycle_params())
        ev = series[-1]
        self.db.set("cycle_series", [[x["t"][:10], round(x["price"], 2), x["sma200"], x["phase"], x["target"]] for x in series[-730:] if x])
        old = (self.phase or {}).get("phase")
        self.phase = ev
        self.db.set("phase", ev)
        if old != ev["phase"]:
            self.db.log(f"Zyklusphase: {ev['name']} (Ziel {ev['target'] * 100:.0f} % BTC) · {', '.join(ev['why'])}")
            if old and self.s.push_phase_change:
                await self.ctx.ha.notify(f"₿ Neue Zyklusphase: {ev['name']}", f"{ev['empfehlung']}\n{', '.join(ev['why'])}", tag="btcbot-phase")
        await self.rebalance_cycle()
        await self.publish()
        asyncio.create_task(self.run_backtest(daily))

    async def rebalance_cycle(self):
        ev, px = self.phase, self.price
        if not ev or not px:
            return
        sl = self.sleeves["cycle"]
        equity = self.eq("cycle", px)
        w = sl["btc"] * px / equity if equity else 0
        band = float(self.s.rebalance_band_pct) / 100
        if abs(ev["target"] - w) < band and not (ev["target"] == 0 and sl["btc"] > 0):
            return
        delta = ev["target"] * equity - sl["btc"] * px
        why = f"Zyklus {ev['name']}: Ziel {ev['target'] * 100:.0f} % BTC (bisher {w * 100:.0f} %)"
        if delta > 0:
            if self.halted:
                self.db.log("Zyklus-Kauf ausgelassen: Not-Aus aktiv")
                return
            await self._buy("cycle", delta, why, px)
        elif delta < 0:
            await self._sell("cycle", -delta / px, why, px)

    async def run_backtest(self, daily=None):
        try:
            if daily is None:
                daily = [b for b in await self.broker.bars("1Day", start=HISTORY_START) if b["t"][:10] < utc_today()]
            h4 = await self.broker.bars("4Hour", start=HISTORY_START)
            s = self.s
            res = await asyncio.to_thread(
                backtest.run_all, bars_to_cols(daily), bars_to_cols(h4), float(s.long_share_pct) / 100, self.fee, 0.0005,
                s.cycle_params(), s.swing_params(), float(s.rebalance_band_pct) / 100,
                float(s.daily_loss_limit_usd) / max(1.0, float(s.budget_usd) * (1 - float(s.long_share_pct) / 100)))
            self.db.set("backtest", res)
            if "error" not in res:
                self.db.log(f"Backtest {res['start']}–{res['end']}: Zyklus {res['cycle']['metrics']['total_pct']:+.0f} %, "
                            f"Swing {res['swing']['metrics']['total_pct']:+.0f} %, Gesamt {res['combined']['metrics']['total_pct']:+.0f} %, "
                            f"Halten {res['buy_hold']['metrics']['total_pct']:+.0f} %")
        except Exception as e:
            self.db.log(f"Backtest fehlgeschlagen: {e}", "warn")

    async def close_all(self):
        px = self.price or await self.broker.price()
        if self.st and self.st.get("pos"):
            await self._close_swing("Not-Aus: alles verkaufen", px)
        if self.sleeves["cycle"]["btc"] > 0:
            await self._sell("cycle", self.sleeves["cycle"]["btc"], "Not-Aus: alles verkaufen", px)

    # ---------- Home Assistant
    async def publish(self):
        ha, px = self.ctx.ha, self.price
        if not px:
            return
        ev = self.phase
        if ev:
            await ha.set_sensor("sensor.btcbot_phase", ev["name"], {
                "friendly_name": "BTC-Zyklusphase", "icon": ev["icon"], "farbe": ev["farbe"], "empfehlung": ev["empfehlung"],
                "zielgewicht_pct": round(ev["target"] * 100), "mayer_multiple": ev["mayer"], "abstand_allzeithoch_pct": ev["drawdown"],
                "schnitt_200_tage": ev["sma200"], "schnitt_200_wochen": ev["sma200w"], "halving": ev["halving"]["text"],
                "tage_seit_halving": ev["halving"]["days_since"], "gruende": ev["why"], "stand": ev["t"][:10]})
        st = self.st or {}
        await ha.set_sensor("sensor.btcbot_swing", swing.REGIME_TXT.get(st.get("regime")), {
            "friendly_name": "BTC-Swing", "icon": "mdi:chart-timeline-variant",
            "position": "investiert" if st.get("pos") else "kein Trade", "art": {"trend": "Trend", "range": "Seitwärts"}.get(st.get("mode")),
            "einstieg": round(st["entry"], 2) if st.get("entry") else None, "stop": round(st["stop"], 2) if st.get("stop") else None,
            "ziel": round(st["target"], 2) if st.get("target") else None})
        c, s = self.eq("cycle", px), self.eq("swing", px)
        alloc = self.sleeves["cycle"]["alloc"] + self.sleeves["swing"]["alloc"]
        await ha.set_sensor("sensor.btcbot_wert", round(c + s, 2), {
            "friendly_name": "BTC-Bot Depotwert", "unit_of_measurement": "USD", "device_class": "monetary", "icon": "mdi:bitcoin",
            "zyklus_usd": round(c, 2), "swing_usd": round(s, 2), "ergebnis_usd": round(c + s - alloc, 2),
            "ergebnis_pct": round((c + s) / alloc * 100 - 100, 2) if alloc else None, "konto": "Echtgeld" if self.s.live else "Testkonto"})
        await ha.set_sensor("sensor.btcbot_kurs", round(px, 2), {
            "friendly_name": "Bitcoin-Kurs (BTC-Bot)", "unit_of_measurement": "USD", "device_class": "monetary", "icon": "mdi:currency-btc"})
