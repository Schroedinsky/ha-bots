"""Gerüchte-Wert je Aktie (0–100) aus allen gesammelten Ereignissen.

Bausteine (Signaltypen):
  social   – Reddit-Erwähnungen steigen stark, Gerüchte-Begriffe in Beiträgen, Stimmung
  filing   – Schedule 13D (Großaktionär mit Einflussabsicht), Insiderkäufe (Form 4)
  news     – Schlagzeilen mit Gerüchte-Formulierungen („reportedly“, „in talks“, „exploring sale“)
  volume   – Handelsvolumen deutlich über dem Schnitt
  claude   – übernommene Einschätzung aus dem täglichen Gerüchte-Radar
  politik  – Trump-Beiträge auf Truth Social (positiv: Punkte, negativ: Abzug)
Ein bestätigter Deal bzw. eine eingetretene gute Nachricht setzt den Zustand auf „confirmed“:
dann wird nicht mehr gekauft, gehaltene Stücke werden verkauft („sell the news“).
"""
from __future__ import annotations

import json
import math
import time
from collections import defaultdict

H = 3600
D = 86400
ETF_LIKE = {"SPY", "QQQ", "IWM", "DIA", "VOO", "VTI", "TQQQ", "SQQQ", "UVXY", "VIX", "ARKK", "SOXL", "SOXS", "TLT", "GLD", "SLV", "XLF", "XLE"}


def _ev(r):
    d = dict(r)
    d["data"] = json.loads(d.get("data") or "{}")
    return d


def compute(db, now: float | None = None, history_days: float = 0) -> dict[str, dict]:
    now = now or time.time()
    rows = [_ev(r) for r in db.events_since(now - 10 * D)]
    by = defaultdict(list)
    for r in rows:
        by[r["ticker"]].append(r)
    ape = (db.get("apewisdom_snapshot") or {}).get("rows", {})
    vol = db.get("volstats", {})
    ai = {r["ticker"]: json.loads(r["ai"]) for r in db.q("SELECT ticker, ai FROM scores WHERE ai IS NOT NULL AND ai!=''")}
    out = {}
    for t, evs in by.items():
        if t in ETF_LIKE:
            continue
        parts, evidence = {}, []

        # --- social
        red24 = [e for e in evs if e["source"] == "reddit" and e["ts"] >= now - D]
        red_base = [e for e in evs if e["source"] == "reddit" and now - 8 * D <= e["ts"] < now - D]
        m24 = sum(e["weight"] for e in red24)
        pts = 0.0
        if red24 and history_days >= 3:
            base = sum(e["weight"] for e in red_base) / 7
            ratio = (m24 + 1) / (base + 1)
            if len(red24) >= 8:
                pts += max(0.0, min(25.0, 8 * math.log2(ratio)))
        elif t in ape:  # Ersatz: ApeWisdom-Vergleich mit dem Vortag
            a = ape[t]
            if a["mentions"] >= 15:
                pts += max(0.0, min(25.0, 8 * math.log2((a["mentions"] + 1) / (a["m24"] + 1))))
        elif red24 and len(red24) >= 8:
            pts += min(10.0, len(red24) / 3)  # Bot läuft noch zu kurz für einen Vergleich
        spikes = [e for e in evs if e["source"] == "apewisdom" and e["ts"] >= now - D]
        if spikes and pts < 8:
            pts = max(pts, min(20.0, 8 * max(e["weight"] for e in spikes)))
        rumor_posts = {e["id"].split(":")[1] for e in red24 if e["kind"] == "rumor_post" and not e["data"].get("comment")}
        rumor_comments = [e for e in red24 if e["kind"] == "rumor_post" and e["data"].get("comment")]
        pts += min(15.0, 4 * len(rumor_posts) + 1 * len(rumor_comments))
        sents = [e["data"].get("sent", 0) for e in red24 if e["data"].get("sent", 0) != 0]
        if len(sents) >= 5:
            bull = sum(1 for s in sents if s > 0) / len(sents)
            pts += 5 if bull > 0.65 else -5 if bull < 0.35 else 0
        if pts > 0:
            parts["social"] = round(pts, 1)
            evidence += sorted([e for e in red24 if e["kind"] == "rumor_post"], key=lambda e: -e["weight"])[:3] + spikes[:1]

        # --- filings
        pts = 0.0
        d13 = [e for e in evs if e["source"] == "edgar_13d" and e["ts"] >= now - 10 * D]
        if d13:
            pts += 30 if any(not e["data"].get("amendment") for e in d13) else 10
            evidence += d13[:2]
        ins = [e for e in evs if e["source"] == "edgar_form4" and e["ts"] >= now - 14 * D]
        owners = {e["data"].get("owner") for e in ins}
        if owners:
            pts += min(20.0, 8 * len(owners) + (5 if sum(e["data"].get("value", 0) for e in ins) > 250000 else 0))
            evidence += ins[:2]
        k8 = [e for e in evs if e["source"] == "edgar_8k" and e["ts"] >= now - 3 * D and e["kind"] == "filing"]
        if k8:
            pts += 3
        if pts > 0:
            parts["filing"] = round(pts, 1)

        # --- news
        nr = [e for e in evs if e["source"] == "news" and e["kind"] == "rumor" and e["ts"] >= now - 3 * D]
        if nr:
            parts["news"] = min(35.0, 25 + 5 * (len(nr) - 1))
            evidence += nr[:3]
        confirmed = [e for e in evs if e["ts"] >= now - 3 * D and (
            (e["source"] == "news" and e["kind"] == "confirmed") or
            (e["source"] == "edgar_8k" and any(i in ("2.01", "5.01") for i in e["data"].get("items", []))))]

        # --- volume
        v = vol.get(t)
        if v and now - v.get("ts", 0) < 8 * H:
            if v["rvol"] >= 3:
                parts["volume"] = 15.0
            elif v["rvol"] >= 2:
                parts["volume"] = 8.0

        # --- Politik (Trump)
        tr = [e for e in evs if e["source"] == "trump" and e["ts"] >= now - 3 * D]
        pos = sum(e["weight"] for e in tr if e["kind"] == "positive")
        neg = sum(e["weight"] for e in tr if e["kind"] == "negative")
        ment = [e for e in tr if e["kind"] == "mention"]
        if pos or ment:
            parts["politik"] = min(25.0, 8 * pos + 4 * len(ment))
            evidence += [e for e in tr if e["kind"] != "negative"][:2]
        trump_neg = neg

        # --- Claude (Gerüchte-Radar)
        cl = [e for e in evs if e["source"] == "claude" and e["ts"] >= now - 2 * D]
        if cl:
            c = max(cl, key=lambda e: e["ts"])
            if c["kind"] == "rumor":
                parts["claude"] = 4.0 * c["weight"]
            elif c["kind"] == "confirmed":
                confirmed.append(c)
            evidence.append(c)

        score = sum(parts.values()) - 10 * trump_neg
        verdict = ai.get(t)
        if verdict and now - verdict.get("ts", 0) < D:
            if verdict.get("verdict") == "noise":
                score *= 0.3
            elif verdict.get("verdict") == "confirmed":
                confirmed.append({"source": "ai", "ts": verdict["ts"], "title": verdict.get("summary", ""), "url": "", "kind": "confirmed", "data": {}})
            elif verdict.get("verdict") == "rumor":
                score += 5 * (int(verdict.get("confidence", 3)) - 3)
        score = max(0.0, min(100.0, score))
        types = sum(1 for k in ("social", "filing", "news", "volume", "claude", "politik") if parts.get(k, 0) > 0)
        last_rumor = max([e["ts"] for e in evs if e["kind"] in ("rumor", "rumor_post", "stake", "mention_spike")] or [0])
        conf_ts = max([e["ts"] for e in confirmed] or [0])
        state = "confirmed" if confirmed and conf_ts >= last_rumor - 6 * H else "rumor" if score >= 20 else "quiet"
        if score < 5 and state != "confirmed" and not trump_neg:
            continue
        out[t] = {
            "ticker": t, "score": round(score, 1), "state": state, "types": types, "parts": parts,
            "confirmed": [{"title": e["title"], "url": e["url"], "ts": e["ts"], "source": e["source"]} for e in confirmed[:3]],
            "evidence": [{"title": e["title"], "url": e["url"], "ts": e["ts"], "source": e["source"]} for e in evidence[:8]],
            "mentions24": len(red24), "vol": v,
            "trump_neg": [{"title": e["title"], "ts": e["ts"], "weight": e["weight"], "url": e["url"]} for e in tr if e["kind"] == "negative"][:3],
        }
    return out


def store(db, scores: dict[str, dict]):
    now = time.time()
    for t, s in scores.items():
        db.con.execute(
            "INSERT INTO scores(ticker, ts, score, state, types, parts, ai) VALUES(?,?,?,?,?,?,NULL) "
            "ON CONFLICT(ticker) DO UPDATE SET ts=excluded.ts, score=excluded.score, state=excluded.state, types=excluded.types, parts=excluded.parts",
            (t, now, s["score"], s["state"], s["types"], json.dumps(s)))
    db.con.execute("DELETE FROM scores WHERE ts < ?", (now - 3 * D,))
    db.con.commit()
