"""Langfrist-Modell: erkennt die Phase im Bitcoin-Zyklus aus Tageskerzen und leitet eine Zielgewichtung
(0–100 % des Zyklus-Topfs in BTC) ab.

Bausteine (alle nur aus dem Kurs, nachvollziehbar und ohne Kurvenanpassung an einzelne Jahre):
- 200-Tage-Durchschnitt und seine Steigung (Trend)
- Mayer Multiple = Kurs / 200-Tage-Durchschnitt (über 2,0–2,4 historisch überhitzt, unter 0,8–0,9 historisch günstig)
- Abstand zum Allzeithoch (tiefer als −50 % war historisch Akkumulationszone)
- 200-Wochen-Durchschnitt (≈ 1400 Tage, historisch der Boden), sobald genug Daten da sind
- Halving-Zyklus (Zeit seit dem letzten Halving) als kleine Korrektur in der Überhitzung
"""
from __future__ import annotations

from datetime import datetime, timezone

from .indicators import sma

HALVINGS = ["2012-11-28", "2016-07-09", "2020-05-11", "2024-04-20"]
NEXT_HALVING_EST = "2028-04-15"

PHASES = {
    "akkumulation": {"name": "Akkumulation", "farbe": "grün", "icon": "mdi:basket-plus",
                     "empfehlung": "Historisch günstige Zone. Sparplan läuft, Zusatzkäufe sind in dieser Phase am ehesten sinnvoll."},
    "aufwaertstrend": {"name": "Aufwärtstrend", "farbe": "grün", "icon": "mdi:trending-up",
                       "empfehlung": "Intakter Aufwärtstrend. Sparplan normal weiterlaufen lassen."},
    "neutral": {"name": "Übergang", "farbe": "gelb", "icon": "mdi:swap-vertical",
                "empfehlung": "Keine klare Richtung. Sparplan normal, keine großen Einmalkäufe."},
    "ueberhitzung": {"name": "Überhitzung", "farbe": "rot", "icon": "mdi:fire",
                     "empfehlung": "Kurs weit über dem Langfrist-Schnitt. Keine Zusatzkäufe; Teilgewinne sichern ist hier historisch sinnvoll gewesen."},
    "abwaertstrend": {"name": "Abwärtstrend", "farbe": "rot", "icon": "mdi:trending-down",
                      "empfehlung": "Fallender Langfrist-Trend. Sparplan kann laufen, keine Einmalkäufe; auf die Akkumulationszone warten."},
}

DEFAULT_PARAMS = {
    "overheat_mayer": 2.0, "overheat_full_mayer": 2.5, "overheat_min_weight": 0.3,
    "accum_drawdown": -0.5, "accum_mayer": 0.85, "accum_200w_factor": 1.15,
    "w_accum": 0.8, "w_accum_falling": 0.4, "w_up": 1.0, "w_neutral": 0.5, "w_down": 0.1,
    "halving_modifier": True,
}


def _days(t_iso: str) -> float:
    return datetime.fromisoformat(t_iso.replace("Z", "+00:00")).timestamp() / 86400


def halving_info(t_iso: str) -> dict:
    d = _days(t_iso)
    past = [h for h in HALVINGS if _days(h + "T00:00:00Z") <= d]
    last = past[-1] if past else HALVINGS[0]
    since = int(d - _days(last + "T00:00:00Z"))
    until = int(_days(NEXT_HALVING_EST + "T00:00:00Z") - d) if last == HALVINGS[-1] else None
    if since < 365:
        txt = "1. Jahr nach dem Halving: historisch meist Aufwärtsphase"
    elif since < 600:
        txt = "12–20 Monate nach dem Halving: historisch der Zeitraum der Zyklus-Hochs"
    elif since < 1000:
        txt = "20–33 Monate nach dem Halving: historisch Bärenmarkt und Bodenbildung"
    else:
        txt = "Vorlauf zum nächsten Halving: historisch Erholung"
    return {"last": last, "days_since": since, "days_until_next": until, "text": txt}


def analyze(cols: dict, params: dict | None = None) -> list:
    """Bewertet jeden Tag (nur mit Daten bis einschließlich dieses Tages). Liefert Liste mit None bis genug Vorlauf da ist."""
    p = {**DEFAULT_PARAMS, **(params or {})}
    c, h, t = cols["c"], cols["h"], cols["t"]
    s200, s50, s1400 = sma(c, 200), sma(c, 50), sma(c, 1400)
    out, ath, rising = [None] * len(c), 0.0, False
    for i in range(len(c)):
        ath = max(ath, h[i])
        if s200[i] is None or i < 220:
            continue
        price = c[i]
        mayer = price / s200[i]
        slope = s200[i] / s200[i - 20] - 1
        dd = price / ath - 1
        w200 = s1400[i]
        hv = halving_info(t[i])
        why = []
        overheat = mayer >= p["overheat_mayer"]
        accum = (dd <= p["accum_drawdown"] or mayer <= p["accum_mayer"]
                 or (w200 is not None and price <= w200 * p["accum_200w_factor"]))
        if overheat:
            phase = "ueberhitzung"
            span = max(1e-9, p["overheat_full_mayer"] - p["overheat_mayer"])
            frac = min(1.0, (mayer - p["overheat_mayer"]) / span)
            target = 1.0 - frac * (1.0 - p["overheat_min_weight"])
            why.append(f"Mayer Multiple {mayer:.2f} ≥ {p['overheat_mayer']:.1f}")
        elif accum:
            phase = "akkumulation"
            # Hysterese: Bodenbildung erst ab 3 % über dem 50-Tage-Schnitt, vorbei erst bei 5 % darunter
            if s50[i] is not None:
                rising = price > s50[i] * (0.95 if rising else 1.03)
            if not rising:
                target = p["w_accum_falling"]
                why.append("fällt noch (unter 50-Tage-Schnitt) → erst halbe Gewichtung")
            else:
                target = p["w_accum"]
                why.append("Bodenbildung (über 50-Tage-Schnitt)")
            if dd <= p["accum_drawdown"]:
                why.append(f"{dd * 100:.0f} % unter dem Allzeithoch")
            if mayer <= p["accum_mayer"]:
                why.append(f"Mayer Multiple {mayer:.2f} ≤ {p['accum_mayer']:.2f}")
            if w200 is not None and price <= w200 * p["accum_200w_factor"]:
                why.append("nahe am 200-Wochen-Schnitt")
        elif price > s200[i] and slope > 0:
            phase, target = "aufwaertstrend", p["w_up"]
            why.append("Kurs über steigendem 200-Tage-Schnitt")
        elif price < s200[i] and slope < 0:
            phase, target = "abwaertstrend", p["w_down"]
            why.append("Kurs unter fallendem 200-Tage-Schnitt")
        else:
            phase, target = "neutral", p["w_neutral"]
            why.append("Kurs und 200-Tage-Schnitt ohne gemeinsame Richtung")
        if phase != "akkumulation":
            rising = False
        if p["halving_modifier"] and phase in ("ueberhitzung", "aufwaertstrend") and 365 <= hv["days_since"] < 600 and mayer >= 1.6:
            target *= 0.8
            why.append("Zeitfenster der früheren Zyklus-Hochs → 20 % vorsichtiger")
        out[i] = {
            "t": t[i], "price": price, "phase": phase, "target": round(max(0.0, min(1.0, target)), 3),
            "mayer": round(mayer, 3), "sma200": round(s200[i], 2), "sma50": round(s50[i], 2) if s50[i] else None,
            "sma200w": round(w200, 2) if w200 else None, "slope200": round(slope * 100, 2),
            "ath": round(ath, 2), "drawdown": round(dd * 100, 1), "halving": hv, "why": why,
            **{k: PHASES[phase][k] for k in ("name", "farbe", "icon", "empfehlung")},
        }
    return out


def current(cols: dict, params: dict | None = None) -> dict | None:
    res = analyze(cols, params)
    return res[-1] if res else None
