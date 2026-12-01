"""SEC EDGAR: Schedule 13D (Beteiligung >5 % mit Einflussabsicht), Form 4 (Insiderkäufe), 8-K (wichtige Ereignisse).

Quelle: der öffentliche „Latest Filings“-Atom-Feed. Die SEC verlangt einen User-Agent mit Kontaktadresse
und höchstens 10 Abrufe pro Sekunde.
"""
from __future__ import annotations

import asyncio
import re
import time
import xml.etree.ElementTree as ET
from datetime import datetime

ATOM = "{http://www.w3.org/2005/Atom}"
FEED = "https://www.sec.gov/cgi-bin/browse-edgar?action=getcurrent&type={t}&company=&dateb=&owner=include&start=0&count=100&output=atom"
TITLE_RE = re.compile(r"^(?P<form>.+?) - (?P<name>.+?) \((?P<cik>\d{6,10})\) \((?P<role>[^)]+)\)")
ACC_RE = re.compile(r"AccNo:</b>\s*([\d-]+)")
ITEM_RE = re.compile(r"Item (\d\.\d\d)")

# 8-K-Punkte, die für Gerüchte/Deals relevant sind
ITEMS_DEAL = {"1.01": "Wesentlicher Vertrag", "2.01": "Übernahme abgeschlossen", "5.01": "Kontrollwechsel"}
ITEMS_WATCH = {"5.02": "Wechsel in Vorstand/Aufsicht", "8.01": "Sonstige Ereignisse", "7.01": "Veröffentlichung (Reg FD)"}


def parse_feed(xml_text: str):
    root = ET.fromstring(xml_text)
    for e in root.findall(f"{ATOM}entry"):
        title = (e.findtext(f"{ATOM}title") or "").strip()
        m = TITLE_RE.match(title)
        if not m:
            continue
        summary = e.findtext(f"{ATOM}summary") or ""
        link = e.find(f"{ATOM}link")
        updated = e.findtext(f"{ATOM}updated") or ""
        acc = ACC_RE.search(summary)
        try:
            ts = datetime.fromisoformat(updated).timestamp()
        except ValueError:
            ts = time.time()
        yield {
            "form": m["form"].strip(), "name": m["name"], "cik": int(m["cik"]), "role": m["role"],
            "acc": acc.group(1) if acc else "", "url": link.get("href") if link is not None else "",
            "items": ITEM_RE.findall(summary), "ts": ts,
        }


def parse_form4(xml_text: str) -> dict:
    """Summe der offenen Marktkäufe (Transaktionscode P) und Rolle des Insiders."""
    root = ET.fromstring(xml_text)
    rel = root.find(".//reportingOwnerRelationship")
    role = []
    if rel is not None:
        if (rel.findtext("isDirector") or "").strip() in ("1", "true"): role.append("Director")
        if (rel.findtext("isOfficer") or "").strip() in ("1", "true"): role.append(rel.findtext("officerTitle") or "Officer")
        if (rel.findtext("isTenPercentOwner") or "").strip() in ("1", "true"): role.append("10%-Eigner")
    owner = root.findtext(".//reportingOwnerId/rptOwnerName") or ""
    shares = value = 0.0
    for t in root.findall(".//nonDerivativeTransaction"):
        if (t.findtext(".//transactionCoding/transactionCode") or "").strip() != "P":
            continue
        try:
            s = float(t.findtext(".//transactionAmounts/transactionShares/value") or 0)
            p = float(t.findtext(".//transactionAmounts/transactionPricePerShare/value") or 0)
        except ValueError:
            continue
        shares += s; value += s * p
    return {"owner": owner, "role": ", ".join(role), "shares": shares, "value": value}


class Edgar:
    name = "edgar"
    interval = 180  # Sekunden

    def __init__(self, ctx):
        self.ctx = ctx

    @property
    def ua(self):
        mail = self.ctx.settings.sec_contact_email or "depotbot@example.com"
        return f"Depotbot private research {mail}"

    async def _get(self, url):
        await asyncio.sleep(0.15)  # unter 10 Abrufe/s bleiben
        async with self.ctx.http.get(url, headers={"User-Agent": self.ua, "Accept-Encoding": "gzip, deflate"}) as r:
            r.raise_for_status()
            return await r.text()

    async def run_once(self):
        c = self.ctx
        await c.tickers.refresh(c.http, self.ua)
        new = 0
        for t in ("SCHEDULE 13D", "SC 13D"):
            for f in parse_feed(await self._get(FEED.format(t=t.replace(" ", "+")))):
                if f["role"] != "Subject":
                    continue
                tk = c.tickers.from_cik(f["cik"])
                if not tk:
                    continue
                amend = "/A" in f["form"]
                new += c.db.add_event(f"edgar:{f['acc']}:{tk}", f["ts"], tk, "edgar_13d", "stake",
                                      0.4 if amend else 1.0, f"{f['form']}: {f['name']}", f["url"], {"amendment": amend})
        for f in parse_feed(await self._get(FEED.format(t="8-K"))):
            tk = c.tickers.from_cik(f["cik"])
            if not tk or f["role"] not in ("Filer", "Subject"):
                continue
            deal = [i for i in f["items"] if i in ITEMS_DEAL]
            watch = [i for i in f["items"] if i in ITEMS_WATCH]
            if not deal and not watch:
                continue
            labels = ", ".join(ITEMS_DEAL.get(i) or ITEMS_WATCH[i] for i in deal + watch)
            new += c.db.add_event(f"edgar:{f['acc']}:{tk}", f["ts"], tk, "edgar_8k", "filing_deal" if deal else "filing",
                                  1.0 if deal else 0.5, f"8-K: {labels}", f["url"], {"items": f["items"]})
        # Form 4: nur Emittenten-Einträge, dann die XML-Datei holen und Käufe summieren
        seen = 0
        for f in parse_feed(await self._get(FEED.format(t="4"))):
            if f["role"] != "Issuer" or not f["acc"]:
                continue
            tk = c.tickers.from_cik(f["cik"])
            eid = f"edgar:{f['acc']}:{tk}"
            if not tk or c.db.q("SELECT 1 FROM events WHERE id=?", (eid,)) or c.db.get("f4seen:" + f["acc"]):
                continue
            seen += 1
            if seen > 40:
                break
            c.db.set("f4seen:" + f["acc"], 1)
            try:
                folder = f"https://www.sec.gov/Archives/edgar/data/{f['cik']}/{f['acc'].replace('-', '')}/"
                idx = await self._json(folder + "index.json")
                xml_name = next((i["name"] for i in idx["directory"]["item"] if i["name"].endswith(".xml") and "FilingSummary" not in i["name"]), None)
                if not xml_name:
                    continue
                info = parse_form4(await self._get(folder + xml_name))
            except Exception as e:  # einzelne Meldung überspringen
                c.db.log(f"EDGAR Form 4 {tk}: {e}", "debug")
                continue
            if info["value"] < 20000:  # Kleinstkäufe ignorieren
                continue
            new += c.db.add_event(eid, f["ts"], tk, "edgar_form4", "insider_buy", min(2.0, info["value"] / 250000 + 0.5),
                                  f"Insiderkauf {info['owner']} ({info['role'] or 'Insider'}): {info['value']:,.0f} $", f["url"], info)
        return new

    async def _json(self, url):
        import json
        return json.loads(await self._get(url))
