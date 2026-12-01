"""Tickerliste der SEC (Symbol, Name, CIK) und Erkennung von Tickern in Freitext."""
from __future__ import annotations

import json
import re
import time
from pathlib import Path

# Wörter, die wie Ticker aussehen, aber in Foren fast nie einer sind
STOP = set("""
A I AM AN AND ARE AS AT BE BY DO GO HE IF IN IS IT ME MY NO OF ON OR SO TO UP US WE
ALL ANY ARE BIG BUY CAN CEO CFO COO CTO DAY DD EPS ETF FDA FED FOR GDP GET HAS HIM HIS HOW
IMO IPO ITM ATM OTM IV LOL MOM NEW NOT NOW ONE OUT OWN PE PM PR PT RIP SEC SO TA THE TOO TV USA
USD EUR WSB YOLO FOMO HODL ATH ATL EOD EOW EOY YTD YOY QOQ API AI ML EV EVS IRA OTC CPI PPI FOMC
NYSE AMEX RH TLDR EDIT LMAO WTF OMG BTW FYI ASAP GG GL HF DM PM AM UK EU CEO JUST LIKE GOOD
REAL BEST LOVE CASH HOLD MOON PUMP DUMP BEAR BULL CALL PUTS LONG SELL HUGE NEXT WEEK YEAR OPEN
PLAY RUN SAFE TECH GAIN LOSS FUND RATE DATA NEWS FREE HELP LOW HIGH VERY WELL WILL WHAT WHEN
THAT THIS THEY THEM THAN THEN EVER EVEN BACK ONLY SOME MUCH MOST MORE LESS FAST CARE FUN TOP
OP ER ED CC DTE EV DCA LEAP LEAPS IRS UBI PSA ELI TIL AMA IV SPAC SPACS OG GOAT CAGR ROI ROE
""".split())

ALIASES_KEEP = {"SPY", "QQQ"}  # werden erkannt, aber später als ETF ausgefiltert


class TickerBook:
    def __init__(self, data_dir: Path):
        self.path = data_dir / "sec_tickers.json"
        self.by_ticker: dict[str, dict] = {}
        self.by_cik: dict[int, dict] = {}
        self.loaded_at = 0.0

    def load_cached(self):
        if self.path.exists():
            self._ingest(json.loads(self.path.read_text()))

    def _ingest(self, raw: dict):
        self.by_ticker.clear(); self.by_cik.clear()
        for row in raw.values():
            t = str(row["ticker"]).upper()
            rec = {"ticker": t, "name": row.get("title", ""), "cik": int(row["cik_str"])}
            self.by_ticker.setdefault(t, rec)
            self.by_cik.setdefault(rec["cik"], rec)  # erste Zeile = Hauptgattung
        self.loaded_at = time.time()

    async def refresh(self, http, user_agent: str):
        if self.by_ticker and time.time() - self.loaded_at < 7 * 86400:
            return
        async with http.get("https://www.sec.gov/files/company_tickers.json", headers={"User-Agent": user_agent}) as r:
            r.raise_for_status()
            raw = await r.json(content_type=None)
        self.path.write_text(json.dumps(raw))
        self._ingest(raw)

    def known(self, t: str) -> bool:
        return t in self.by_ticker

    def name(self, t: str) -> str:
        return self.by_ticker.get(t, {}).get("name", "")

    def from_cik(self, cik: int) -> str | None:
        r = self.by_cik.get(int(cik))
        return r["ticker"] if r else None

    _cash = re.compile(r"\$([A-Za-z]{1,5})\b")
    _caps = re.compile(r"\b([A-Z]{2,5})\b")

    def extract(self, text: str) -> set[str]:
        """$TSLA wird immer gezählt (wenn bekannt); nackte Großbuchstaben nur ab 2 Zeichen und nicht in der Stoppliste."""
        found = set()
        for m in self._cash.finditer(text or ""):
            t = m.group(1).upper()
            if self.known(t):
                found.add(t)
        for m in self._caps.finditer(text or ""):
            t = m.group(1)
            if t in STOP or not self.known(t):
                continue
            found.add(t)
        return found
