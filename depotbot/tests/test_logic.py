"""Prüft die Bot-Logik mit nachgebauten Daten (ohne Netz): Ticker-Erkennung, Texte, EDGAR-Auswertung, Score, Handelsregeln."""
import asyncio
import json
import os
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import scoring  # noqa: E402
from app.collectors.edgar import parse_feed, parse_form4  # noqa: E402
from app.collectors.reddit import Reddit  # noqa: E402
from app.db import DB  # noqa: E402
from app.textsignals import classify_headline, forum_rumor, sentiment  # noqa: E402
from app.tickers import TickerBook  # noqa: E402
from app import trader as trader_mod  # noqa: E402
from app import market as market_mod, perf as perf_mod  # noqa: E402
from app.collectors import trump as trump_mod  # noqa: E402

OK = 0


def check(cond, msg):
    global OK
    if not cond:
        raise AssertionError(msg)
    OK += 1


tmp = Path(tempfile.mkdtemp())
book = TickerBook(tmp)
book._ingest({str(i): r for i, r in enumerate([
    {"cik_str": 1, "ticker": "CMG", "title": "Chipotle Mexican Grill"}, {"cik_str": 2, "ticker": "MAT", "title": "Mattel"},
    {"cik_str": 3, "ticker": "PTC", "title": "PTC Inc"}, {"cik_str": 4, "ticker": "AAPL", "title": "Apple"},
    {"cik_str": 5, "ticker": "ALL", "title": "Allstate"}, {"cik_str": 6, "ticker": "F", "title": "Ford"},
    {"cik_str": 7, "ticker": "DD", "title": "DuPont"}, {"cik_str": 8, "ticker": "BULL", "title": "Webull"},
])})

# --- Ticker-Erkennung
check(book.extract("Loading $CMG calls, buyout incoming") == {"CMG"}, "Cashtag")
check(book.extract("ALL IN on MAT, DD below") == {"MAT"}, "Stoppwörter ALL/DD")
check(book.extract("$F is cheap, F alone not") == {"F"}, "Einbuchstabe nur mit $")
check(book.extract("I think PTC") == {"PTC"}, "Großbuchstaben")

# --- Texte
check(classify_headline("Starbucks has explored a takeover of Chipotle, people familiar say") == "rumor", "Gerücht")
check(classify_headline("Schneider Electric agrees to acquire PTC for $205 a share") == "confirmed", "bestätigt")
check(classify_headline("Mattel reportedly in talks; deal could be announced") == "rumor", "Gerücht 2")
check(classify_headline("Apple unveils new iPhone") is None, "neutral")
check(forum_rumor("heard a buyout rumor on MAT"), "Forum-Gerücht")
check(sentiment("buying calls 🚀🚀") == 1 and sentiment("puts on this, overvalued") == -1, "Stimmung")

# --- EDGAR
atom = """<?xml version="1.0" encoding="ISO-8859-1" ?><feed xmlns="http://www.w3.org/2005/Atom">
<entry><title>SCHEDULE 13D - Mattel (0000000002) (Subject)</title><link rel="alternate" type="text/html" href="https://www.sec.gov/x-index.htm"/>
<summary type="html"> &lt;b&gt;Filed:&lt;/b&gt; 2026-11-24 &lt;b&gt;AccNo:&lt;/b&gt; 0001234567-26-000001 &lt;b&gt;Size:&lt;/b&gt; 30 KB</summary><updated>2026-11-24T10:00:00-05:00</updated></entry>
<entry><title>SCHEDULE 13D - Big Fund LP (0000099999) (Filed by)</title><link href="https://www.sec.gov/y"/><summary>AccNo:&lt;/b&gt; 0001234567-26-000001</summary><updated>2026-11-24T10:00:00-05:00</updated></entry>
<entry><title>8-K - PTC Inc (0000000003) (Filer)</title><link href="https://www.sec.gov/z"/><summary type="html">&lt;b&gt;AccNo:&lt;/b&gt; 0000000003-26-000009 Item 1.01: Entry into a Material Definitive Agreement Item 9.01</summary><updated>2026-11-24T11:00:00-05:00</updated></entry>
</feed>"""
fs = list(parse_feed(atom))
check(len(fs) == 3 and fs[0]["role"] == "Subject" and fs[0]["cik"] == 2 and fs[0]["acc"] == "0001234567-26-000001", "Atom 13D")
check(fs[2]["items"] == ["1.01", "9.01"], "8-K Items")
f4 = """<ownershipDocument><reportingOwner><reportingOwnerId><rptOwnerName>Doe Jane</rptOwnerName></reportingOwnerId>
<reportingOwnerRelationship><isDirector>1</isDirector><isOfficer>1</isOfficer><officerTitle>CEO</officerTitle></reportingOwnerRelationship></reportingOwner>
<nonDerivativeTable><nonDerivativeTransaction><transactionCoding><transactionCode>P</transactionCode></transactionCoding>
<transactionAmounts><transactionShares><value>10000</value></transactionShares><transactionPricePerShare><value>15.5</value></transactionPricePerShare></transactionAmounts></nonDerivativeTransaction>
<nonDerivativeTransaction><transactionCoding><transactionCode>S</transactionCode></transactionCoding>
<transactionAmounts><transactionShares><value>500</value></transactionShares><transactionPricePerShare><value>16</value></transactionPricePerShare></transactionAmounts></nonDerivativeTransaction></nonDerivativeTable></ownershipDocument>"""
info = parse_form4(f4)
check(info["value"] == 155000 and "CEO" in info["role"] and info["owner"] == "Doe Jane", "Form 4 Kauf")

# --- Score
db = DB(tmp / "t.sqlite")
now = time.time()
db.add_event("edgar:a:MAT", now - 3600, "MAT", "edgar_13d", "stake", 1, "SCHEDULE 13D: Mattel", "u", {"amendment": False})
db.add_event("news:1:MAT", now - 7200, "MAT", "news", "rumor", 1, "Mattel reportedly in talks with Authentic Brands", "u", {})
for i in range(12):
    db.add_event(f"reddit:t3_{i}:MAT", now - 600 * i, "MAT", "reddit", "rumor_post" if i < 4 else "mention", 2, "MAT buyout?", "u", {"sent": 1, "comment": False})
db.add_event("news:2:PTC", now - 1800, "PTC", "news", "confirmed", 1, "Schneider agrees to acquire PTC for $205", "u", {})
db.add_event("news:3:PTC", now - 86400, "PTC", "news", "rumor", 1, "PTC in advanced talks", "u", {})
db.set("volstats", {"MAT": {"rvol": 3.4, "run5": 6.0, "price": 15.2, "ts": now}})
sc = scoring.compute(db, now=now, history_days=0)
check(sc["MAT"]["state"] == "rumor" and sc["MAT"]["types"] >= 3 and sc["MAT"]["score"] >= 60, f"MAT-Score {sc['MAT']}")
check(sc["PTC"]["state"] == "confirmed", f"PTC bestätigt {sc['PTC']}")
scoring.store(db, sc)


# --- Handelsregeln mit nachgebautem Broker
class FakeHA:
    ready = True
    def __init__(self): self.handlers, self.sent = [], []
    async def notify(self, title, message, **kw): self.sent.append((title, message, kw))
    async def set_sensor(self, *a): pass


class FakeBroker:
    def __init__(self): self.orders_sent, self.closed, self.pos = [], [], []
    async def account(self): return {"equity": "100000", "last_equity": "100050", "buying_power": "100000", "cash": "100000"}
    async def clock(self): return {"is_open": True, "next_close": "2099-01-01T16:00:00-05:00"}
    async def positions(self): return self.pos
    async def open_orders(self): return []
    async def asset(self, s): return {"tradable": True, "status": "active"}
    async def snapshots(self, syms): return {s: {"latestTrade": {"p": 15.2}, "latestQuote": {"ap": 15.22}, "dailyBar": {"c": 15.2}} for s in syms}
    async def daily_bars(self, syms, days=10): return {}
    async def buy_bracket(self, *a): self.orders_sent.append(a); return {"id": "o1"}
    async def close_position(self, s): self.closed.append(s); return {}


class Settings:
    def __init__(self, mode):
        self.raw = dict(approval_mode=mode, budget_usd=2000, max_per_position_usd=300, max_positions=6, max_new_per_day=3,
                        daily_loss_limit_usd=100, stop_loss_pct=8, take_profit_pct=20, trailing_start_pct=10, trailing_pct=7,
                        max_hold_days=10, entry_score=45, min_signal_types=2, max_run_up_pct=30, min_price_usd=2, notify_service="notify.x")
        self.ai_ready = False; self.live = False
    def __getattr__(self, k): return self.raw[k]


class Ctx:
    def __init__(self, mode):
        self.settings = Settings(mode); self.db = DB(tmp / f"{mode}-{time.time_ns()}.sqlite"); self.ha = FakeHA(); self.broker = FakeBroker()
        self.tickers = book; self.market_open = True; self.day_pl = 0


trader_mod.Trader._entry_window = lambda self, clock: True


async def run():
    # Freigabe-Modus: Vorschlag per Push, nach „Kaufen“ geht die Bracket-Order raus
    c = Ctx("approve"); t = trader_mod.Trader(c)
    await t.tick(sc)
    appr = c.db.q("SELECT * FROM approvals WHERE status='pending'")
    check(len(appr) == 1 and appr[0]["ticker"] == "MAT", f"Freigabe angefragt {appr}")
    check(appr[0]["qty"] == 19 and abs(appr[0]["limit_price"] - 15.28) < 0.01, f"Stückzahl/Limit {appr[0]}")
    check(any("DEPOTBOT_APPROVE_" in a["action"] for a in c.ha.sent[-1][2]["actions"]), "Push mit Knöpfen")
    check(not any(a["ticker"] == "PTC" for a in appr), "bestätigte Nachricht wird nicht gekauft")
    await t.on_action("APPROVE_" + appr[0]["id"], {})
    check(len(c.broker.orders_sent) == 1 and c.broker.orders_sent[0][0] == "MAT", "Order nach Freigabe")
    sym, qty, lim, tp, sl, _ = c.broker.orders_sent[0]
    check(abs(sl - lim * 0.92) < 0.02 and abs(tp - lim * 1.2) < 0.02, "Stop und Ziel")
    # Zweiter Durchlauf: keine doppelte Anfrage
    await t.tick(sc)
    check(len(c.db.q("SELECT * FROM approvals WHERE ticker='MAT'")) == 1, "keine Doppel-Anfrage")

    # Sell the news: gehaltene PTC-Position mit Bestätigung nach dem Kauf -> Verkauf
    c2 = Ctx("approve"); t2 = trader_mod.Trader(c2)
    c2.broker.pos = [{"symbol": "PTC", "qty": "2", "avg_entry_price": "180", "current_price": "203", "market_value": "406", "unrealized_plpc": "0.12"}]
    c2.db.x("INSERT INTO positions_meta VALUES(?,?,?,?,?,?)", ("PTC", now - 3 * 3600, 180, 203, 50, "Gerücht"))
    await t2.tick(sc)
    check(c2.broker.closed == ["PTC"], "Sell the news")

    # Not-Aus: keine neuen Käufe
    c3 = Ctx("auto"); t3 = trader_mod.Trader(c3); t3.halt("Test")
    await t3.tick(sc)
    check(not c3.broker.orders_sent, "Not-Aus blockiert Käufe")
    t3.resume(); await t3.tick(sc)
    check(len(c3.broker.orders_sent) == 1, "Automatik kauft nach Aufheben")

    # Hinterherlaufen: 5-Tage-Anstieg über Grenze -> überspringen
    c4 = Ctx("auto"); t4 = trader_mod.Trader(c4)
    sc2 = json.loads(json.dumps(sc)); sc2["MAT"]["vol"] = {"run5": 45}
    await t4.tick(sc2)
    check(not c4.broker.orders_sent and "45 %" in c4.db.get("skip:MAT")["why"], "Schutz vor Hinterherlaufen")

    # Verlustlimit
    c5 = Ctx("auto"); t5 = trader_mod.Trader(c5)
    async def acct(): return {"equity": "99800", "last_equity": "100000", "buying_power": "1000"}
    c5.broker.account = acct
    await t5.tick(sc)
    check(not c5.broker.orders_sent and c5.db.get("loss_day"), "Tagesverlust-Limit")

    # Momentum: starkes Signal + Volumen + Claude 4/5 -> größere Position (600 $ statt 300 $)
    async def ai_strong(ctx, cand): return {"verdict": "rumor", "confidence": 4, "summary": "konkret"}
    async def ai_weak(ctx, cand): return {"verdict": "rumor", "confidence": 3, "summary": "vage"}
    orig = trader_mod.analyst.check
    scm = json.loads(json.dumps(sc)); scm["MAT"]["vol"] = {"rvol": 3.4, "run5": 6.0}
    c6 = Ctx("auto"); c6.settings.ai_ready = True; c6.settings.raw.update(momentum_max_position_usd=600, momentum_score=60,
                                                                           momentum_min_rvol=2, momentum_min_ai_confidence=4)
    trader_mod.analyst.check = ai_strong
    await trader_mod.Trader(c6).tick(scm)
    check(len(c6.broker.orders_sent) == 1 and c6.broker.orders_sent[0][1] == 39, f"Momentum-Größe {c6.broker.orders_sent}")
    check("🚀" in c6.ha.sent[-1][0], "Momentum in Push")
    # schwache Claude-Sicherheit -> normale Größe
    c7 = Ctx("auto"); c7.settings.ai_ready = True; c7.settings.raw.update(momentum_max_position_usd=600, momentum_score=60)
    trader_mod.analyst.check = ai_weak
    await trader_mod.Trader(c7).tick(scm)
    check(c7.broker.orders_sent[0][1] == 19, "ohne Momentum normale Größe")
    # kein Volumen -> normale Größe
    c8 = Ctx("auto"); c8.settings.ai_ready = True; c8.settings.raw.update(momentum_max_position_usd=600, momentum_score=60)
    trader_mod.analyst.check = ai_strong
    scv = json.loads(json.dumps(sc)); scv["MAT"]["vol"] = {"rvol": 1.2, "run5": 6.0}
    await trader_mod.Trader(c8).tick(scv)
    check(c8.broker.orders_sent[0][1] == 19, "Momentum braucht Volumen")
    # Gesamtbudget begrenzt auch Momentum
    c9 = Ctx("auto"); c9.settings.ai_ready = True; c9.settings.raw.update(momentum_max_position_usd=600, momentum_score=60, budget_usd=400)
    await trader_mod.Trader(c9).tick(scm)
    check(c9.broker.orders_sent[0][1] == 26 and 26 * 15.28 <= 400, f"Budget begrenzt Momentum {c9.broker.orders_sent}")
    trader_mod.analyst.check = orig

    # --- Marktumfeld und Trends
    bars = [{"t": f"2026-11-{i:02d}", "c": 600 + i} for i in range(1, 25)]
    check(market_mod.regime_from(bars, 630, 628, 2)["state"] == "gut", "Markt gut")
    check(market_mod.regime_from(bars, 605, 606, 2)["state"] == "schwach", "Markt schwach")
    check(market_mod.regime_from(bars, 600, 620, 2)["factor"] == 0, "Abverkauf")
    sb = {"SPY": [{"c": 100}] * 20 + [{"c": 102}]}
    for i, e in enumerate(market_mod.ETF_NAME):
        sb[e] = [{"c": 100}] * 20 + [{"c": 100 + i}]
    rk = market_mod.rank_sectors(sb)
    check(rk[0]["etf"] == "SMH" and rk[-1]["etf"] == "XLK" and rk[0]["vs_spy"] == 9.0, f"Sektor-Rangfolge {rk[:2]}")
    check(market_mod.etf_for("Technology", "Semiconductors") == "SMH" and market_mod.etf_for("Finance", "Banks") == "XLF", "Sektor-ETF")

    def mctx(mode="auto", **opts):
        c = Ctx(mode); c.settings.raw.update(opts); c.market = market_mod.Market(c)
        c.db.set("market", {"ts": time.time(), "regime": {"state": "gut", "factor": 1.0, "text": "gut"}, "sectors": rk})
        c.db.set("sector_map", {"ts": time.time(), "map": {"MAT": ["Consumer Staples", "Toys"], "HAS": ["Consumer Staples", "Toys"],
                                                           "LOWX": ["Technology", "Software"]}})
        return c

    c = mctx(); c.db.set("market", {"ts": time.time(), "regime": {"state": "abverkauf", "factor": 0.0, "text": "S&P −3 %"}, "sectors": rk})
    await trader_mod.Trader(c).tick(sc)
    check(not c.broker.orders_sent and "Marktfilter" in c.ha.sent[-1][0], "Abverkauf blockiert Käufe")
    c = mctx(); c.db.set("market", {"ts": time.time(), "regime": {"state": "schwach", "factor": 0.5, "text": "schwach"}, "sectors": rk})
    await trader_mod.Trader(c).tick(sc)
    check(c.broker.orders_sent[0][1] == 9, f"halbe Größe im schwachen Markt {c.broker.orders_sent}")
    today = trader_mod.datetime.now(trader_mod.NY).date().isoformat()
    c = mctx(); c.db.set("earnings", {"day": today, "dates": {"MAT": today}})
    await trader_mod.Trader(c).tick(sc)
    check(not c.broker.orders_sent and "Quartalszahlen" in c.db.get("skip:MAT")["why"], "Sperre vor Zahlen")
    # Watchlist-Bonus hebt einen knappen Kandidaten über die Schwelle, gleiche Branche halber Bonus
    c = mctx(watchlist="HAS", watchlist_bonus=10, sector_bonus=0)
    info = c.market.info("MAT")
    check(info["bonus"] == 5 and "Branche" in info["bonus_why"], f"Branchen-Bonus {info}")
    c = mctx(watchlist="MAT", watchlist_bonus=10, sector_bonus=5)
    info = c.market.info("MAT")
    check(info["bonus"] == 10, f"Watchlist-Bonus (XLP ist mittig, kein Sektor-Bonus) {info}")
    check(mctx(watchlist="", sector_bonus=5).market.info("LOWX")["bonus"] == -5, "schwacher Sektor zieht ab")
    scl = json.loads(json.dumps(sc)); scl["MAT"]["score"] = 42
    c = mctx(watchlist="MAT", watchlist_bonus=5)
    await trader_mod.Trader(c).tick(scl)
    check(len(c.broker.orders_sent) == 1, "Bonus hebt über Kaufschwelle")
    buy = c.db.q("SELECT data FROM trades WHERE side='buy'")[0]
    meta = json.loads(buy["data"])
    check(meta["parts"] and meta["regime"] == "gut" and "Watchlist" in meta["bonus"], f"Kauf-Daten gespeichert {meta}")

    # --- Erfolgskontrolle
    rows = [{"pct": 10, "open": False, "pl": 30, "vs_spy": 8, "parts": {"news": 25, "social": 20}, "momentum": True},
            {"pct": -8, "open": False, "pl": -24, "vs_spy": -9, "parts": {"news": 25, "filing": 30}},
            {"pct": 2, "open": True, "pl": 6, "vs_spy": 1, "parts": {"social": 12}, "bonus": "Watchlist +5"}]
    g = {x["key"]: x for x in perf_mod.summarize(rows)}
    check(g["alle"]["trades"] == 3 and g["alle"]["hit_rate"] == 50 and g["alle"]["pl_usd"] == 12, f"Auswertung alle {g['alle']}")
    check(g["news"]["hit_rate"] == 50 and g["social"]["trades"] == 2 and g["momentum"]["avg_vs_spy"] == 8, "Auswertung je Quelle")
    check(g["bonus"]["closed"] == 0 and g["bonus"]["hit_rate"] is None, "offene Trades ohne Trefferquote")
    o = {"status": "filled", "filled_avg_price": "10", "legs": [{"side": "sell", "status": "filled", "filled_avg_price": "12", "filled_at": "2026-11-20T15:00:00Z"},
                                                               {"side": "sell", "status": "canceled"}]}
    check(perf_mod.exit_from_order(o) == (12.0, "2026-11-20T15:00:00Z"), "Ausstieg aus Bracket")
    spy = [{"t": "2026-11-18T05:00:00Z", "c": 600}, {"t": "2026-11-19T05:00:00Z", "c": 606}, {"t": "2026-11-21T05:00:00Z", "c": 612}]
    check(perf_mod.spy_close_on(spy, "2026-11-20T15:00:00Z") == 606 and perf_mod.spy_close_on(spy, None) == 612, "SPY-Vergleichskurs")

    # Auswertung durchgängig: gekaufte MAT-Position, Gewinnziel beim Broker ausgeführt
    c.broker.base = "x"
    async def req(method, url, **kw):
        return {"status": "filled", "filled_avg_price": "15.28", "filled_qty": "19", "filled_at": "2026-11-18T15:00:00Z",
                "legs": [{"side": "sell", "status": "filled", "filled_avg_price": "18.34", "filled_at": "2026-11-21T15:00:00Z"}]}
    async def bars(syms, days=10): return {"SPY": spy}
    c.broker._req, c.broker.daily_bars = req, bars
    pf = await perf_mod.compute(c, force=True)
    r0 = pf["rows"][0]
    check(r0["pct"] == 20.03 and not r0["open"] and abs(r0["vs_spy"] - 18.03) < 0.01, f"Auswertung aus Alpaca-Order {r0}")
    check(any(x["key"] == "bonus" for x in pf["groups"]), "Bonus-Gruppe")

    # --- Trump-Meldungen
    rss = """<?xml version="1.0"?><rss version="2.0" xmlns:truth="https://truthsocial.com/ns" xmlns:archive="https://trumpstruth.org/ns" xmlns:dc="http://purl.org/dc/elements/1.1/">
<channel><title>Trump</title>
<item><title>Mattel is moving production back to the USA. Great company!</title><link>https://trumpstruth.org/statuses/1</link>
<description>&lt;p&gt;Mattel is moving production back to the USA. Great company!&lt;/p&gt;</description><pubDate>Tue, 01 Dec 2026 23:17:07 +0000</pubDate>
<guid>https://trumpstruth.org/statuses/1</guid><truth:originalUrl>https://truthsocial.com/@realDonaldTrump/1</truth:originalUrl><truth:originalId>111</truth:originalId>
<archive:postType>original</archive:postType><archive:removed>false</archive:removed></item>
<item><title>deleted</title><link>x</link><description>x</description><pubDate>Tue, 01 Dec 2026 22:00:00 +0000</pubDate><guid>g2</guid><archive:removed>true</archive:removed></item>
<item><title>Video post from 12/01/2026</title><link>y</link><description></description><pubDate>Tue, 01 Dec 2026 21:00:00 +0000</pubDate><guid>g3</guid></item>
</channel></rss>"""
    ps = trump_mod.parse_feed(rss)
    check(len(ps) == 1 and ps[0]["id"] == "111" and "Mattel" in ps[0]["text"] and ps[0]["url"].startswith("https://truthsocial"), f"Trump-Feed {ps}")
    c = mctx(watchlist="", sector_bonus=0)
    post = dict(ps[0], ts=time.time())
    v = {"relevant": True, "markt": "neutral", "aktien": [{"ticker": "MAT", "richtung": "positiv", "staerke": 2}, {"ticker": "ZZZZ", "richtung": "positiv"}],
         "sektoren": [{"etf": "XLP", "richtung": "positiv", "staerke": 3}], "zusammenfassung": "Lob für Mattel"}
    n, hit = trump_mod.apply_verdict(c.db, book, post, v)
    check(n == 1 and hit == ["MAT ▲"], f"Trump-Ereignis {hit}")
    sct = scoring.compute(c.db, now=time.time())
    check(sct["MAT"]["parts"].get("politik") == 16, f"Politik-Punkte {sct['MAT']['parts']}")
    eff, _ = trump_mod.sector_effect(c.db, "XLP")
    check(2.9 < eff <= 3 and abs(c.market.info("MAT")["bonus"] - 10) < 0.2, f"Trump-Sektor-Bonus {c.market.info('MAT')}")
    # deutlich negative Meldung nach dem Kauf -> Verkauf
    c = mctx(); c.broker.pos = [{"symbol": "MAT", "qty": "10", "avg_entry_price": "15", "current_price": "14.5", "market_value": "145", "unrealized_plpc": "-0.03"}]
    c.db.x("INSERT INTO positions_meta VALUES(?,?,?,?,?,?)", ("MAT", time.time() - 7200, 15, 15.2, 50, "Gerücht"))
    trump_mod.apply_verdict(c.db, book, dict(post, id="222"), {"relevant": True, "aktien": [{"ticker": "MAT", "richtung": "negativ", "staerke": 3}],
                                                                "markt": "negativ", "markt_staerke": 3, "zusammenfassung": "Zölle auf Spielzeug"})
    scn = scoring.compute(c.db, now=time.time())
    await trader_mod.Trader(c).tick(scn)
    check(c.broker.closed == ["MAT"], "Verkauf bei negativer Trump-Meldung")
    check(c.market.regime()["factor"] == 0.5 and "Trump" in c.market.regime()["text"], "Trump-Marktwarnung")

asyncio.run(run())
print(f"Alle {OK} Prüfungen bestanden.")
