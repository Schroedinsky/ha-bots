"""Trump-Meldungen (Truth Social) als Signalquelle.

Quelle: öffentliches Archiv trumpstruth.org (RSS, alle Truth-Social-Beiträge, auch Video-Abschriften und Bildbeschreibungen).
Jeder neue Beitrag wird von Claude eingeordnet: Ist er börsenrelevant? Welche Aktien und Sektoren sind betroffen,
positiv oder negativ, wie stark? Daraus entstehen
  - Ereignisse „trump/positive“ bzw. „trump/negative“ je Aktie (Signaltyp „Politik“ im Gerüchte-Wert),
  - Sektor-Effekte (z. B. Zölle auf Chips → Halbleiter negativ) für den Trend-Bonus,
  - eine Marktwarnung bei stark negativen Beiträgen für den ganzen Markt (Marktfilter: halbe Größe bis Tagesende),
  - eine Push-Nachricht bei relevanten Beiträgen, besonders wenn eine gehaltene Aktie betroffen ist.
Ohne Anthropic-API-Key werden nur ausdrücklich genannte Ticker ($TSLA) als neutrales Signal übernommen.
"""
from __future__ import annotations

import html
import json
import re
import time
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime

FEED = "https://trumpstruth.org/feed"
ETFS = ["XLK", "XLF", "XLE", "XLV", "XLY", "XLP", "XLI", "XLB", "XLU", "XLRE", "XLC", "SMH"]

SYSTEM = """Du bewertest Beiträge von Donald Trump auf Truth Social für einen Aktien-Handelsbot (US-Aktien).
Entscheide nüchtern, ob der Beitrag den Kurs bestimmter US-Aktien oder Sektoren in den nächsten Tagen bewegen kann.
Börsenrelevant sind z. B. Zölle, Handelsdeals, Aufträge/Lob/Angriffe auf Firmen, Regulierung, Subventionen, Sanktionen,
Öl/Energie, Rüstung, Pharma-Preise, Chips/Exportkontrollen, Krypto, Zinsen/Fed. Wahlkampf, Beleidigungen und Innenpolitik
ohne Firmen- oder Branchenbezug sind NICHT relevant.
Nenne nur Ticker, die eindeutig betroffen sind (Firma genannt oder klar gemeint), höchstens 5.
Sektoren nur aus dieser Liste: XLK Technologie, XLF Finanzen, XLE Energie, XLV Gesundheit, XLY zykl. Konsum, XLP Basiskonsum,
XLI Industrie/Rüstung, XLB Rohstoffe, XLU Versorger, XLRE Immobilien, XLC Kommunikation, SMH Halbleiter.
Stärke: 1 = leicht, 2 = deutlich, 3 = sehr stark (z. B. konkrete neue Zölle mit Datum, Großauftrag, direkter Angriff auf eine Firma).
Antworte ausschließlich mit JSON:
{"relevant":true|false,"markt":"positiv|negativ|neutral","markt_staerke":0-3,
 "aktien":[{"ticker":"XYZ","richtung":"positiv|negativ","staerke":1-3,"grund":"kurz"}],
 "sektoren":[{"etf":"SMH","richtung":"positiv|negativ","staerke":1-3}],
 "zusammenfassung":"1 Satz auf Deutsch"}"""


def _text(el, tag, ns=None):
    x = el.find(tag, ns or {})
    return (x.text or "").strip() if x is not None and x.text else ""


def parse_feed(xml_text: str) -> list[dict]:
    """RSS von trumpstruth.org in Beiträge zerlegen (ohne entfernte Beiträge und reine Reposts ohne Text)."""
    root = ET.fromstring(xml_text)
    out = []
    for it in root.iter("item"):
        # Namensräume sind je nach Feed-Version unterschiedlich benannt: nach lokalem Namen suchen
        fields = {child.tag.split("}")[-1]: (child.text or "") for child in it}
        if fields.get("removed", "").lower() == "true":
            continue
        desc = re.sub(r"<[^>]+>", " ", html.unescape(fields.get("description", "")))
        title = html.unescape(fields.get("title", ""))
        body = re.sub(r"\s+", " ", desc if len(desc) > len(title) else title).strip()
        if not body or body.lower().startswith(("video post from", "image post from")) and len(body) < 40:
            continue
        try:
            ts = parsedate_to_datetime(fields.get("pubDate", "")).timestamp()
        except (TypeError, ValueError):
            ts = time.time()
        out.append({"id": fields.get("originalId") or fields.get("guid") or fields.get("link"), "ts": ts, "text": body[:3000],
                    "url": fields.get("originalUrl") or fields.get("link", ""), "type": fields.get("postType", "original")})
    return out


def apply_verdict(db, tickers, post: dict, v: dict) -> tuple[int, list[str]]:
    """Ergebnis der Einordnung als Ereignisse, Sektor-Effekte und Marktwarnung speichern. Gibt (neue Ereignisse, Ticker) zurück."""
    new, hit = 0, []
    if not v or not v.get("relevant"):
        return 0, []
    summ = v.get("zusammenfassung") or post["text"][:140]
    for a in (v.get("aktien") or [])[:5]:
        t = str(a.get("ticker", "")).upper().strip().lstrip("$")
        if not t or not tickers.known(t):
            continue
        kind = "negative" if a.get("richtung") == "negativ" else "positive"
        st = max(1, min(3, int(a.get("staerke") or 1)))
        new += db.add_event(f"trump:{post['id']}:{t}", post["ts"], t, "trump", kind, float(st),
                            f"Trump: {summ}"[:300], post["url"], {"grund": a.get("grund", ""), "excerpt": post["text"][:400]})
        hit.append(f"{t} {'▲' if kind == 'positive' else '▼'}")
    secs = db.get("trump_sectors") or []
    secs = [s for s in secs if time.time() - s["ts"] < 3 * 86400]
    for s in (v.get("sektoren") or [])[:4]:
        etf = str(s.get("etf", "")).upper()
        if etf in ETFS:
            secs.append({"etf": etf, "dir": -1 if s.get("richtung") == "negativ" else 1,
                         "st": max(1, min(3, int(s.get("staerke") or 1))), "ts": post["ts"], "text": summ[:200]})
    db.set("trump_sectors", secs[-40:])
    if v.get("markt") == "negativ" and int(v.get("markt_staerke") or 0) >= 3:
        db.set("trump_market_warning", {"ts": post["ts"], "text": summ[:200]})
    return new, hit


def sector_effect(db, etf: str | None, now: float | None = None) -> tuple[float, str]:
    """Summe der Trump-Effekte auf einen Sektor-ETF, abklingend über 3 Tage: (−3 … +3, Begründung)."""
    if not etf:
        return 0.0, ""
    now = now or time.time()
    tot, why = 0.0, ""
    for s in db.get("trump_sectors") or []:
        age = (now - s["ts"]) / 86400
        if s["etf"] == etf and age < 3:
            tot += s["dir"] * s["st"] * (1 - age / 3)
            why = s.get("text", "")
    return max(-3.0, min(3.0, tot)), why


class Trump:
    name = "trump"
    interval = 120

    def __init__(self, ctx):
        self.ctx = ctx

    async def _classify(self, post: dict) -> dict | None:
        c = self.ctx
        s = c.settings
        if not s.ai_ready:
            return None
        day = time.strftime("%Y-%m-%d")
        used = c.db.get("trump_ai:" + day, 0)
        if used >= int(s.raw.get("trump_ai_checks_per_day", 40) or 0):
            return None
        try:
            async with c.http.post("https://api.anthropic.com/v1/messages", json={
                "model": s.anthropic_model, "max_tokens": 500, "system": SYSTEM,
                "messages": [{"role": "user", "content": f"Beitrag vom {time.strftime('%d.%m.%Y %H:%M', time.localtime(post['ts']))}:\n{post['text']}"}],
            }, headers={"x-api-key": s.anthropic_api_key, "anthropic-version": "2023-06-01", "content-type": "application/json"}) as r:
                j = await r.json(content_type=None)
                if r.status >= 400:
                    c.db.log(f"Trump-Einordnung: {j.get('error', {}).get('message', r.status)}", "warn")
                    return None
        except Exception as e:
            c.db.log(f"Trump-Einordnung: {e}", "warn")
            return None
        c.db.set("trump_ai:" + day, used + 1)
        text = "".join(b.get("text", "") for b in j.get("content", []) if b.get("type") == "text")
        try:
            return json.loads(text[text.index("{"): text.rindex("}") + 1])
        except ValueError:
            return None

    async def run_once(self):
        c = self.ctx
        if not c.settings.raw.get("trump_enabled", True):
            return 0
        async with c.http.get(FEED, headers={"User-Agent": "Depotbot (Home Assistant)"}) as r:
            if r.status >= 400:
                raise RuntimeError(f"trumpstruth.org {r.status}")
            posts = parse_feed(await r.text())
        seen = set(c.db.get("trump_seen") or [])
        first_run = not seen
        new = 0
        for p in sorted(posts, key=lambda x: x["ts"]):
            if p["id"] in seen:
                continue
            seen.add(p["id"])
            if first_run or time.time() - p["ts"] > 12 * 3600:
                continue  # beim ersten Start nicht den ganzen Feed nachbewerten
            v = await self._classify(p)
            if v is None:  # ohne Claude: nur ausdrücklich genannte $TICKER, neutral
                for t in {m.upper() for m in re.findall(r"\$([A-Za-z]{1,5})\b", p["text"])} :
                    if c.tickers.known(t):
                        new += c.db.add_event(f"trump:{p['id']}:{t}", p["ts"], t, "trump", "mention", 1.0,
                                              f"Trump nennt ${t}", p["url"], {"excerpt": p["text"][:400]})
                continue
            n, hit = apply_verdict(c.db, c.tickers, p, v)
            new += n
            log = c.db.get("trump_recent") or []
            log.insert(0, {"ts": p["ts"], "url": p["url"], "text": p["text"][:280], "relevant": bool(v.get("relevant")),
                           "summary": v.get("zusammenfassung", ""), "markt": v.get("markt"), "aktien": hit,
                           "sektoren": [f"{x.get('etf')} {'▲' if x.get('richtung') != 'negativ' else '▼'}" for x in v.get("sektoren") or []]})
            c.db.set("trump_recent", log[:30])
            if v.get("relevant"):
                c.db.log(f"Trump-Beitrag relevant: {v.get('zusammenfassung', '')} {' '.join(hit)}")
                held = {x["symbol"] for x in c.positions}
                affected = [h for h in hit if h.split()[0] in held]
                if c.settings.raw.get("trump_push", True) or affected:
                    title = "Depotbot: Trump betrifft dein Depot" if affected else "Depotbot: Trump-Meldung"
                    await c.ha.notify(title, f"{v.get('zusammenfassung', '')}\n{' · '.join(hit)}".strip(), critical=bool(affected))
        c.db.set("trump_seen", list(seen)[-500:])
        return new
