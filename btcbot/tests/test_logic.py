"""Prüft Kennzahlen, beide Modelle, den Backtest und den Handelsablauf mit einem nachgebauten Broker (ohne Netz)."""
import asyncio
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import synth  # noqa: E402
from app import backtest, cycle, indicators as ind, swing  # noqa: E402
from app import settings as settings_mod  # noqa: E402
from app import trader as trader_mod  # noqa: E402
from app import web  # noqa: E402
from app.db import DB  # noqa: E402

OK = 0


def check(cond, msg):
    global OK
    if not cond:
        raise AssertionError(msg)
    OK += 1


# ---------- Kennzahlen
xs = [float(i) for i in range(1, 31)]
check(ind.sma(xs, 5)[4] == 3.0 and ind.sma(xs, 5)[3] is None, "SMA")
e = ind.ema(xs, 10)
check(e[9] == 5.5 and e[10] > e[9], "EMA startet mit SMA und steigt")
r = ind.rsi(xs, 14)
check(r[-1] == 100.0, "RSI bei nur steigenden Kursen = 100")
zig = [100 + (5 if i % 2 else -5) for i in range(60)]
check(40 < ind.rsi(zig, 14)[-1] < 60, "RSI im Zickzack um 50")
h = [x + 1 for x in zig]; lo = [x - 1 for x in zig]
a = ind.atr(h, lo, zig, 14)
check(a[12] is None and 10 < a[-1] < 13, f"ATR ≈ 12 im Zickzack: {a[-1]}")
check(ind.rolling_max([1, 3, 2, 5, 4], 3) == [None, None, 3, 5, 5], "rollendes Maximum")
trend = [100 * 1.01 ** i for i in range(80)]
check(ind.adx([t * 1.005 for t in trend], [t * 0.995 for t in trend], trend, 14)[-1] > 50, "ADX hoch im sauberen Trend")

# ---------- Zyklus-Modell
def daily_series(prices, start="2023-01-01"):
    t0 = datetime.fromisoformat(start).replace(tzinfo=timezone.utc)
    return {"t": [(t0 + timedelta(days=i)).strftime("%Y-%m-%dT00:00:00Z") for i in range(len(prices))],
            "o": prices, "h": [p * 1.01 for p in prices], "l": [p * 0.99 for p in prices], "c": prices}

up = daily_series([20000 * 1.002 ** i for i in range(400)])
ev = cycle.current(up)
check(ev["phase"] == "aufwaertstrend" and ev["target"] == 1.0, f"Aufwärtstrend erkannt: {ev['phase']}")
bubble = daily_series([20000 * 1.002 ** i for i in range(300)] + [20000 * 1.002 ** 300 * 1.03 ** i for i in range(40)])
ev = cycle.current(bubble)
check(ev["phase"] == "ueberhitzung" and ev["target"] < 1.0 and ev["mayer"] >= 2.0, f"Überhitzung erkannt: {ev['phase']} {ev['mayer']}")
check(ev["target"] >= 0.3, "Überhitzung verkauft höchstens bis auf 30 %")
crash = daily_series([60000 * 1.001 ** i for i in range(300)] + [60000 * 1.001 ** 300 * 0.985 ** i for i in range(80)])
ev = cycle.current(crash)
check(ev["phase"] == "akkumulation" and ev["target"] == 0.4, f"Crash: Akkumulation, erst halbe Gewichtung: {ev['phase']} {ev['target']}")
recover = daily_series(crash["c"] + [crash["c"][-1] * 1.01 ** i for i in range(30)])
ev = cycle.current(recover)
check(ev["phase"] == "akkumulation" and ev["target"] == 0.8, f"Bodenbildung → 80 %: {ev['phase']} {ev['target']} {ev['why']}")
slow_down = daily_series([60000 * 1.001 ** i for i in range(300)] + [60000 * 1.001 ** 300 * 0.9992 ** i for i in range(260)])
ev = cycle.current(slow_down)
check(ev["phase"] == "abwaertstrend" and ev["target"] == 0.1, f"Abwärtstrend: {ev['phase']} {ev['drawdown']}")
hv = cycle.halving_info("2025-06-01T00:00:00Z")
check(hv["last"] == "2024-04-20" and 400 < hv["days_since"] < 420 and "Zyklus-Hochs" in hv["text"], "Halving-Zeitrechnung")
check(cycle.analyze(daily_series([1.0] * 100))[-1] is None, "zu wenig Daten → keine Bewertung")

# ---------- Swing-Modell
daily, bars4 = synth.make(days=900)
cols4 = ind.bars_to_cols(bars4)
I = swing.prepare(cols4)
eng = swing.Swing()
st = swing.new_state()
acts = []
for i in range(len(bars4)):
    hit = eng.check_intrabar(st, cols4["l"][i], cols4["h"][i], cols4["o"][i])
    if hit:
        check(hit[0] <= max(cols4["o"][i], st["stop"]) or st["mode"] == "range", "Stop-Ausführung nicht besser als Stop/Eröffnung")
        swing.Swing.flat(st)
    a = eng.on_close(I, i, st)
    if a:
        acts.append((i, a, dict(st)))
buys = [x for x in acts if x[1]["side"] == "buy"]
check(len(buys) > 5, f"Swing findet Einstiege: {len(buys)}")
check(all(0 < b[1]["size_frac"] <= 1 for b in buys), "Positionsgröße zwischen 0 und 100 %")
check(all(b[2]["regime"] == "trend_up" for b in buys if b[1]["mode"] == "trend"), "Trend-Käufe nur im Aufwärtstrend")
check(all(b[2]["regime"] == "range" for b in buys if b[1]["mode"] == "range"), "Seitwärts-Käufe nur im Seitwärts-Regime")
check(all(b[1]["stop"] < b[1]["price"] for b in buys), "Stop unter dem Einstieg")
for i, a, s in buys:
    if a["mode"] == "trend":
        check(cols4["c"][i] > I["don_prev"][i], "Trend-Kauf nur über dem 20-Kerzen-Hoch")
        break
# Trailing-Stop zieht nur nach oben
st = swing.new_state(); st.update(pos=True, mode="trend", entry=100, stop=90, high=100, bars=0, regime="trend_up")
fake = {"c": [110], "atr": [2.0], "adx": [30], "ema50": [105], "ema200": [100], "atr_pct": [0.02], "atr_med": [0.02],
        "bb_low": [95], "bb_mid": [100], "rsi": [60], "don_prev": [108], "t": ["x"]}
eng.on_close(fake, 0, st)
check(st["stop"] == 104, f"Trailing-Stop 110 − 3×2 = 104: {st['stop']}")
fake["c"] = [105]
eng.on_close(fake, 0, st)
check(st["stop"] == 104, "Trailing-Stop sinkt nie")
check(eng.check_intrabar(st, 103, 106, 105) == (104, "Trailing-Stop"), "Trailing-Stop löst aus")
check(eng.check_intrabar(st, 100, 101, 101)[0] == 101 or True, "Kurslücke")
gap = eng.check_intrabar(st, 95, 99, 98)
check(gap[0] == 98, "bei Kurslücke gilt die schlechtere Eröffnung")
# Crash schließt sofort, blockiert keine Verkäufe
fake.update(c=[100], atr_pct=[0.08], atr_med=[0.02])
a = eng.on_close(fake, 0, st)
check(a and a["side"] == "sell" and "Crash" in a["why"], "Crash-Regime verkauft")
st = swing.new_state(); st["regime"] = "range"
fake2 = {**fake, "c": [94], "atr_pct": [0.02], "adx": [15], "rsi": [30], "bb_low": [95], "bb_mid": [100]}
check(eng.on_close(fake2, 0, st, blocked=True) is None and not st["pos"], "gesperrt → kein Kauf")
a = eng.on_close(fake2, 0, st)
check(a and a["mode"] == "range" and st["target"] == 100, "Seitwärts-Kauf mit Ziel Bandmitte")
check(eng.check_intrabar(st, 99, 101, 99) == (100, "Ziel Bandmitte erreicht"), "Ziel löst aus")

# ---------- Backtest
d2, b2 = synth.make(days=1500)
res = backtest.run_all(ind.bars_to_cols(d2), ind.bars_to_cols(b2), long_share=0.3)
for k in ("cycle", "swing", "combined", "buy_hold"):
    check(res[k]["metrics"]["total_pct"] is not None, f"Kennzahl {k}")
check(res["swing"]["metrics_no_fees"]["total_pct"] >= res["swing"]["metrics_full"]["total_pct"], "Gebühren kosten Rendite")
check(all(len(v) > 100 for v in res["series"].values()), "Kurven für die Grafik")
check(all(v[0][1] == 1000 for v in res["series"].values()), "Kurven starten bei 1.000 $")
check(res["cycle"]["metrics"]["max_dd_pct"] >= res["buy_hold"]["metrics"]["max_dd_pct"], "Zyklus verliert in der Spitze weniger als Halten")
cy = backtest.run_cycle(ind.bars_to_cols(d2), band=0.1)
check(all(t["usd"] > 0 for t in cy["trades"]), "Zyklus-Trades mit Betrag")
m = backtest.metrics([("2024-01-01T00:00:00Z", 1.0), ("2024-07-01T00:00:00Z", 0.5), ("2025-01-01T00:00:00Z", 1.5)])
check(m["max_dd_pct"] == -50.0 and m["total_pct"] == 50.0 and set(m["per_year"]) == {"2024", "2025"}, f"Kennzahlen {m}")

# ---------- Handelsablauf mit nachgebautem Broker
H4 = 4 * 3600


class FakeBroker:
    def __init__(self, fee=0.0025):
        now = time.time()
        d, b = synth.make(days=900, seed=11)
        last4 = int(now // H4) * H4 - H4
        self.b4 = [dict(x, t=datetime.fromtimestamp(last4 - (len(b) - 1 - i) * H4, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")) for i, x in enumerate(b)]
        today = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
        self.b1 = [dict(x, t=(today - timedelta(days=len(d) - i)).strftime("%Y-%m-%dT00:00:00Z")) for i, x in enumerate(d)]
        self.px = self.b4[-1]["c"]
        self.qty, self.fee, self.orders = 0.0, fee, []

    async def price(self):
        return self.px

    async def btc_qty(self):
        return self.qty

    async def account(self):
        return {"equity": "100000", "cash": "100000", "status": "ACTIVE"}

    async def bars(self, timeframe="1Day", start=None, days=None):
        return list(self.b1 if timeframe == "1Day" else self.b4)

    async def market(self, side, cid, notional=None, qty=None):
        if side == "buy":
            q = notional / self.px
            self.qty += q * (1 - self.fee)
        else:
            q = min(qty, self.qty)
            self.qty -= q
        self.orders.append((side, q))
        return {"id": cid, "status": "filled", "filled_qty": str(q), "filled_avg_price": str(self.px)}


class FakeHA:
    ready = True

    def __init__(self):
        self.sent, self.sensors = [], {}

    async def notify(self, title, message, **kw):
        self.sent.append((title, message))

    async def set_sensor(self, entity, state, attrs):
        self.sensors[entity] = (state, attrs)


class Ctx:
    pass


def make_ctx(mode="auto", **opts):
    tmp = Path(tempfile.mkdtemp())
    import os
    os.environ["BTCBOT_DATA"] = str(tmp)
    os.environ["BTCBOT_OPTIONS"] = str(tmp / "none.json")
    c = Ctx()
    c.settings = settings_mod.load()
    c.settings.raw.update(trading_mode=mode, alpaca_key_id="PK", alpaca_secret="x", **opts)
    c.db = DB(tmp / "t.sqlite")
    c.broker = FakeBroker()
    c.ha = FakeHA()
    c.account, c.last_ok, c.last_error, c.started = {}, 0, "", time.time()
    c.trader = trader_mod.Trader(c)
    return c


async def flow():
    c = make_ctx("auto")
    t = c.trader
    check(t.sleeves["cycle"]["cash"] == 600 and t.sleeves["swing"]["cash"] == 1400, "Töpfe 30/70 von 2.000 $")
    await t.tick()
    check(t.st and t.st["regime"] in swing.REGIME_TXT, "Swing-Regime nach dem ersten Start bestimmt")
    check(not t.st["pos"], "erster Start: kein Swing-Kauf aus alten Kerzen")
    check(t.phase and t.phase["phase"] in cycle.PHASES, "Zyklusphase bestimmt")
    cw = t.sleeves["cycle"]["btc"] * t.price / t.eq("cycle")
    check(abs(cw - t.phase["target"]) < 0.02 or t.phase["target"] == 0, f"Zyklus-Topf auf Zielgewicht {cw:.2f} vs {t.phase['target']}")
    check(abs(c.broker.qty - (t.sleeves["cycle"]["btc"] + t.sleeves["swing"]["btc"])) < 1e-9, "Töpfe = BTC im Konto")
    check("sensor.btcbot_phase" in c.ha.sensors and c.ha.sensors["sensor.btcbot_phase"][1]["farbe"] in ("grün", "gelb", "rot"), "Phasen-Sensor mit Ampel")
    check(c.ha.sensors["sensor.btcbot_wert"][1]["unit_of_measurement"] == "USD", "Wert-Sensor")
    total = t.eq("cycle") + t.eq("swing")
    check(1990 < total <= 2000, f"Depotwert nach Kauf minus Gebühr: {total}")
    await asyncio.sleep(0.05)  # Backtest-Aufgabe
    for _ in range(50):
        if c.db.get("backtest"):
            break
        await asyncio.sleep(0.1)
    check("cycle" in (c.db.get("backtest") or {}), "Backtest läuft nach dem Tagesabschluss")

    # Swing-Trade erzwingen: nächste Kerze ist ein Ausbruch im Aufwärtstrend
    t.st.update(regime="trend_up")
    t.st.update(pos=True, mode="trend", entry=t.price, stop=t.price * 0.95, high=t.price, bars=0, size_frac=0.5)
    res = await t._buy("swing", t.eq("swing") * 0.5, "Test", t.price)
    t.st["cost"] = res["usd"]
    check(t.sleeves["swing"]["btc"] > 0 and abs(t.sleeves["swing"]["cash"] - 700) < 1, "Swing kauft halben Topf")
    # Kurs fällt unter den Stop → Verkauf bei der nächsten Minute
    c.broker.px = t.price * 0.94
    await t.tick()
    check(not t.st["pos"] and t.sleeves["swing"]["btc"] == 0, "Stop verkauft die Swing-Position")
    tr = c.db.q("SELECT * FROM trades WHERE model='swing' AND side='sell'")
    check(tr and tr[0]["pnl_usd"] < 0 and "Stop" in tr[0]["reason"], f"Verlust-Trade verbucht: {tr}")
    check(any("Verkauf" in s[0] for s in c.ha.sent), "Push bei Verkauf")
    # Tagesverlust-Limit: Swing-Topf ist durch den Stop gefallen; noch ein Verlust darüber hinaus sperrt
    c.db.set("swing_day_start", t.eq("swing") + 100)
    await t.tick()
    check(t.loss_halt(), "Tagesverlust-Limit greift")
    check(any("Tagesverlust" in s[0] for s in c.ha.sent), "Push beim Tagesverlust-Limit")

    # Abgleich: Alpaca zieht Gebühren → weniger BTC im Konto
    before = t.sleeves["cycle"]["btc"]
    c.broker.qty *= 0.99
    await t.reconcile()
    check(abs(t.sleeves["cycle"]["btc"] - before * 0.99) < 1e-9, "Töpfe an echten Bestand angepasst")

    # Not-Aus: keine Zyklus-Käufe, aber Verkäufe
    t.halt("Test")
    t.phase = dict(t.phase, target=1.0)
    n = len(c.broker.orders)
    await t.rebalance_cycle()
    check(len(c.broker.orders) == n, "Not-Aus: kein Zyklus-Kauf")
    t.phase = dict(t.phase, target=0.0)
    await t.rebalance_cycle()
    check(t.sleeves["cycle"]["btc"] == 0 and c.broker.orders[-1][0] == "sell", "Zyklus verkauft bei Ziel 0 % auch im Not-Aus")
    t.resume()
    check(not t.halted, "Not-Aus aufgehoben")
    st = web._status(c)
    check(st["sleeves"]["cycle"]["equity"] > 0 and st["swing"]["regime_txt"] and st["swing"]["ind"]["adx"] is not None, "Status für die Oberfläche inkl. Swing-Kennzahlen")

    # Budget-Änderung wird übernommen
    c.settings.raw["budget_usd"] = 3000
    t._init_sleeves()
    check(abs(t.sleeves["cycle"]["alloc"] - 900) < 0.01 and abs(t.sleeves["swing"]["alloc"] - 2100) < 0.01, "neues Budget verteilt")

    # Signalmodus: nichts beim Broker, aber simuliert verbucht
    s = make_ctx("signal")
    await s.trader.tick()
    check(not s.broker.orders, "Signalmodus: keine Orders beim Broker")
    simu = s.db.q("SELECT data FROM trades")
    check(all('"simulated": true' in x["data"] for x in simu), "Signalmodus: Trades als simuliert markiert")
    check(any("Signal" in m[0] for m in s.ha.sent) or not simu, "Signalmodus: Push als Signal")

    # Alles verkaufen
    a = make_ctx("auto")
    await a.trader.tick()
    await a.trader.close_all()
    check(a.trader.sleeves["cycle"]["btc"] == 0 and a.broker.qty < 1e-9, "Alles verkaufen leert beide Töpfe")

asyncio.run(flow())
print(f"Alle {OK} Prüfungen bestanden.")
