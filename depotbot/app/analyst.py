"""Optionale Tiefenprüfung durch Claude (Anthropic-API): Ist an dem Gerücht etwas dran, ist es schon bestätigt, oder ist es Rauschen?
Läuft nur, wenn ein Anthropic-API-Key hinterlegt ist, und nur für Kandidaten über der Kaufschwelle."""
from __future__ import annotations

import json
import time

SYSTEM = """Du prüfst für einen Handelsbot nach dem Prinzip "Buy the rumor, sell the news" eine einzelne Aktie.
Du bekommst gesammelte öffentliche Hinweise (Reddit-Beiträge, SEC-Meldungen, Schlagzeilen, Volumen).
Beurteile nüchtern:
- "rumor": Es kursiert ein konkretes, plausibles Gerücht oder ein erwartetes Ereignis, das noch NICHT eingetreten/bestätigt ist.
- "confirmed": Das Ereignis ist bereits offiziell (Deal verkündet, Zahlen veröffentlicht, Zulassung erteilt).
- "noise": Kein konkreter Anlass, nur Hype, Spam, Verwechslung des Tickers oder alte Nachrichten.
Erfinde nichts. Antworte ausschließlich mit JSON:
{"verdict":"rumor|confirmed|noise","confidence":1-5,"catalyst":"kurz","summary":"1-2 Sätze auf Deutsch"}"""


async def check(ctx, cand: dict) -> dict | None:
    s = ctx.settings
    if not s.ai_ready:
        return None
    day = time.strftime("%Y-%m-%d")
    used = ctx.db.get("ai_used:" + day, 0)
    if used >= s.max_ai_checks_per_day:
        return None
    ev = ctx.db.events_since(time.time() - 5 * 86400, cand["ticker"])
    lines = []
    for e in list(ev)[:40]:
        d = json.loads(e["data"] or "{}")
        extra = d.get("excerpt") or d.get("summary") or ""
        lines.append(f"[{e['source']}/{e['kind']} {time.strftime('%d.%m. %H:%M', time.localtime(e['ts']))}] {e['title']} {extra[:400]}")
    prompt = (f"Aktie: {cand['ticker']} ({ctx.tickers.name(cand['ticker'])})\nGerüchte-Wert: {cand['score']} "
              f"Bausteine: {json.dumps(cand['parts'])}\nVolumen: {json.dumps(cand.get('vol'))}\n\nHinweise:\n" + "\n".join(lines))
    try:
        async with ctx.http.post("https://api.anthropic.com/v1/messages", json={
            "model": s.anthropic_model, "max_tokens": 600, "system": SYSTEM,
            "messages": [{"role": "user", "content": prompt}],
        }, headers={"x-api-key": s.anthropic_api_key, "anthropic-version": "2023-06-01", "content-type": "application/json"}) as r:
            j = await r.json(content_type=None)
            if r.status >= 400:
                ctx.db.log(f"Claude-Prüfung {cand['ticker']}: {j.get('error', {}).get('message', r.status)}", "warn")
                return None
    except Exception as e:
        ctx.db.log(f"Claude-Prüfung {cand['ticker']}: {e}", "warn")
        return None
    ctx.db.set("ai_used:" + day, used + 1)
    text = "".join(b.get("text", "") for b in j.get("content", []) if b.get("type") == "text")
    try:
        out = json.loads(text[text.index("{"): text.rindex("}") + 1])
    except ValueError:
        return None
    out["ts"] = time.time()
    ctx.db.x("UPDATE scores SET ai=? WHERE ticker=?", (json.dumps(out), cand["ticker"]))
    ctx.db.log(f"Claude zu {cand['ticker']}: {out.get('verdict')} ({out.get('confidence')}/5) – {out.get('summary', '')}")
    return out
