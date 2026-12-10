"""Kurzfrist-Modell (Swing auf 4h-Kerzen): erst das Marktregime bestimmen, dann die passende Taktik.

Regime (mit Hysterese, damit es nicht ständig wechselt):
- trend_up    ADX ≥ 23 und EMA50 > EMA200 → Ausbrüche über das 20-Kerzen-Hoch kaufen, ATR-Trailing-Stop
- trend_down  ADX ≥ 23 und EMA50 < EMA200 → kein Kauf (Alpaca erlaubt bei Krypto keine Leerverkäufe)
- range       ADX ≤ 18                    → Rücksetzer unter das untere Bollinger-Band (RSI < 35) kaufen, Ziel Bandmitte
- crash       ATR weit über normal oder −8 % in 24 h → nichts kaufen, offene Position schließen

Die gleiche Klasse läuft im Backtest und live, damit beides exakt dieselben Regeln nutzt.
"""
from __future__ import annotations

from .indicators import adx, atr, ema, rolling_max, rolling_median, rsi, sma, stdev

DEFAULT_PARAMS = {
    "adx_on": 23.0, "adx_off": 18.0, "donchian": 20, "bb_n": 20, "bb_k": 2.0, "rsi_buy": 35.0,
    "init_stop_atr": 2.5, "trail_atr": 3.0, "range_stop_atr": 2.0, "range_max_bars": 12,
    "crash_atr_factor": 2.5, "crash_drop_pct": 8.0, "risk_pct": 2.0, "max_alloc": 1.0,
}

REGIME_TXT = {"trend_up": "Aufwärtstrend", "trend_down": "Abwärtstrend", "range": "Seitwärts", "crash": "Crash/Panik", None: "–"}


def prepare(cols: dict, params: dict | None = None) -> dict:
    p = {**DEFAULT_PARAMS, **(params or {})}
    c, h, l = cols["c"], cols["h"], cols["l"]
    a = atr(h, l, c, 14)
    atr_pct = [x / c[i] if x else None for i, x in enumerate(a)]
    mid, sd = sma(c, p["bb_n"]), stdev(c, p["bb_n"])
    don = rolling_max(h, p["donchian"])
    return {
        **cols, "ema50": ema(c, 50), "ema200": ema(c, 200), "adx": adx(h, l, c, 14), "atr": a, "atr_pct": atr_pct,
        "atr_med": rolling_median(atr_pct, 180), "rsi": rsi(c, 14), "bb_mid": mid,
        "bb_low": [m - p["bb_k"] * s if m is not None else None for m, s in zip(mid, sd)],
        "don_prev": [None] + don[:-1],  # Hoch der vorigen 20 Kerzen, ohne die aktuelle
    }


def new_state() -> dict:
    return {"pos": False, "mode": None, "entry": None, "stop": None, "target": None, "bars": 0, "high": None,
            "regime": None, "size_frac": 0.0, "entry_t": None}


class Swing:
    def __init__(self, params: dict | None = None):
        self.p = {**DEFAULT_PARAMS, **(params or {})}

    def ready(self, ind, i) -> bool:
        return all(ind[k][i] is not None for k in ("ema200", "adx", "atr", "bb_low", "rsi", "don_prev"))

    def regime(self, ind, i, prev):
        p = self.p
        c = ind["c"]
        drop = (c[i] / c[i - 6] - 1) * 100 if i >= 6 else 0  # 6 × 4 h = 24 h
        med = ind["atr_med"][i]
        if (med and ind["atr_pct"][i] > p["crash_atr_factor"] * med) or drop <= -p["crash_drop_pct"]:
            return "crash"
        a = ind["adx"][i]
        if a >= p["adx_on"]:
            return "trend_up" if ind["ema50"][i] > ind["ema200"][i] else "trend_down"
        if a <= p["adx_off"] or prev in (None, "crash"):
            return "range"
        if prev in ("trend_up", "trend_down"):  # Hysterese: Richtung bleibt, solange ADX zwischen den Schwellen
            return "trend_up" if ind["ema50"][i] > ind["ema200"][i] else "trend_down"
        return prev

    def check_intrabar(self, st, low, high, open_):
        """Stop oder Ziel innerhalb der Kerze erreicht? Liefert (Ausstiegskurs, Grund) oder None.
        Live wird das jede Minute mit dem aktuellen Kurs aufgerufen (low = high = open = Kurs)."""
        if not st["pos"]:
            return None
        if low <= st["stop"]:
            return (min(open_, st["stop"]), "Stop-Loss" if st["mode"] == "range" or st["stop"] <= st["entry"] else "Trailing-Stop")
        if st["mode"] == "range" and st["target"] and high >= st["target"]:
            return (max(open_, st["target"]), "Ziel Bandmitte erreicht")
        return None

    def on_close(self, ind, i, st, blocked=False):
        """Am Ende jeder 4h-Kerze. Ändert den Zustand und liefert eine Aktion oder None:
        {"side": "buy", "price", "size_frac", "mode", "why"} oder {"side": "sell", "price", "why"}."""
        p = self.p
        if not self.ready(ind, i):
            return None
        c, a = ind["c"][i], ind["atr"][i]
        st["regime"] = self.regime(ind, i, st.get("regime"))
        rg = st["regime"]
        if st["pos"]:
            st["bars"] += 1
            st["high"] = max(st["high"], c)
            if rg == "crash":
                return {"side": "sell", "price": c, "why": "Crash-Regime: raus aus dem Markt"}
            if rg == "trend_down":
                return {"side": "sell", "price": c, "why": "Regime kippt in Abwärtstrend"}
            if st["mode"] == "trend":
                st["stop"] = max(st["stop"], st["high"] - p["trail_atr"] * a)
            else:
                if c >= st["target"]:
                    return {"side": "sell", "price": c, "why": "Ziel Bandmitte erreicht"}
                if st["bars"] >= p["range_max_bars"]:
                    return {"side": "sell", "price": c, "why": f"Zeitstopp nach {st['bars']} Kerzen"}
                st["target"] = ind["bb_mid"][i]  # Ziel wandert mit der Bandmitte
            return None
        if blocked:
            return None
        if rg == "trend_up" and c > ind["don_prev"][i]:
            stop = c - p["init_stop_atr"] * a
            return self._entry(st, "trend", c, stop, None, ind["t"][i],
                               f"Ausbruch über das 20-Kerzen-Hoch {ind['don_prev'][i]:,.0f} $ im Aufwärtstrend (ADX {ind['adx'][i]:.0f})")
        if rg == "range" and c < ind["bb_low"][i] and ind["rsi"][i] < p["rsi_buy"]:
            stop = c - p["range_stop_atr"] * a
            return self._entry(st, "range", c, stop, ind["bb_mid"][i], ind["t"][i],
                               f"Rücksetzer unter das untere Bollinger-Band, RSI {ind['rsi'][i]:.0f} (Seitwärtsphase)")
        return None

    def _entry(self, st, mode, c, stop, target, t, why):
        dist = max(1e-6, (c - stop) / c)
        frac = min(self.p["max_alloc"], self.p["risk_pct"] / 100 / dist)
        st.update(pos=True, mode=mode, entry=c, stop=stop, target=target, bars=0, high=c, size_frac=frac, entry_t=t)
        return {"side": "buy", "price": c, "size_frac": frac, "mode": mode, "stop": stop, "target": target, "why": why}

    @staticmethod
    def flat(st):
        st.update(pos=False, mode=None, entry=None, stop=None, target=None, bars=0, high=None, size_frac=0.0, entry_t=None)
