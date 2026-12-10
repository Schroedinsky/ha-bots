"""Backtest beider Modelle auf echten Alpaca-Kursen, mit Gebühren und Schlupf, im Vergleich zu „einfach halten“.

Wichtig für die Ehrlichkeit des Ergebnisses:
- Jede Entscheidung nutzt nur Kerzen, die zu diesem Zeitpunkt abgeschlossen waren.
- Käufe und Verkäufe kosten Gebühr (Alpaca-Taker-Gebühr) plus Schlupf.
- Stops werden innerhalb der Kerze geprüft; springt der Kurs darüber hinweg, gilt der schlechtere Eröffnungskurs.
"""
from __future__ import annotations

import math
from datetime import datetime, timezone

from . import cycle, swing


def _day(t):
    return t[:10]


def _ts(t):
    return datetime.fromisoformat(t.replace("Z", "+00:00")).timestamp()


def metrics(curve, trades=None, fees=0.0, exposure=None):
    """curve: [(t_iso, equity)] mit Startwert 1.0."""
    if len(curve) < 2:
        return None
    eq = [e for _, e in curve]
    years = max(1e-9, (_ts(curve[-1][0]) - _ts(curve[0][0])) / (365.25 * 86400))
    total = eq[-1] / eq[0] - 1
    peak, mdd = eq[0], 0.0
    for e in eq:
        peak = max(peak, e)
        mdd = min(mdd, e / peak - 1)
    # Tagesrenditen für die Schwankung (Sharpe ohne Zins)
    daily, last_day, last_eq = [], None, eq[0]
    for t, e in curve:
        d = _day(t)
        if last_day and d != last_day:
            daily.append(e / last_eq - 1)
            last_eq = e
        last_day = d
    sharpe = None
    if len(daily) > 30:
        m = sum(daily) / len(daily)
        sd = math.sqrt(sum((x - m) ** 2 for x in daily) / len(daily))
        sharpe = round(m / sd * math.sqrt(365), 2) if sd else None
    years_ret, start_of_year, cur_year = {}, eq[0], _day(curve[0][0])[:4]
    prev_e = eq[0]
    for t, e in curve:
        y = t[:4]
        if y != cur_year:
            years_ret[cur_year] = round((prev_e / start_of_year - 1) * 100, 1)
            start_of_year, cur_year = prev_e, y
        prev_e = e
    years_ret[cur_year] = round((eq[-1] / start_of_year - 1) * 100, 1)
    out = {
        "total_pct": round(total * 100, 1),
        "cagr_pct": round(((eq[-1] / eq[0]) ** (1 / years) - 1) * 100, 1) if eq[-1] > 0 else -100.0,
        "max_dd_pct": round(mdd * 100, 1), "sharpe": sharpe, "years": round(years, 2), "per_year": years_ret,
        "fees_pct": round(fees * 100, 2),
    }
    if trades is not None:
        closed = [x for x in trades if x.get("pnl_pct") is not None]
        wins = [x for x in closed if x["pnl_pct"] > 0]
        out.update(trades=len(closed), win_rate=round(len(wins) / len(closed) * 100) if closed else None,
                   avg_trade_pct=round(sum(x["pnl_pct"] for x in closed) / len(closed), 2) if closed else None)
    if exposure is not None:
        out["exposure_pct"] = round(exposure * 100)
    return out


def run_cycle(daily: dict, params=None, fee=0.0025, slip=0.0005, band=0.1):
    ev = cycle.analyze(daily, params)
    cash, btc, fees, curve, trades, held = 1.0, 0.0, 0.0, [], [], 0
    first = next((i for i, x in enumerate(ev) if x), None)
    if first is None:
        return None
    for i in range(first, len(ev)):
        e, px = ev[i], daily["c"][i]
        if e is None:
            continue
        equity = cash + btc * px
        w = btc * px / equity if equity else 0
        if i == first or abs(e["target"] - w) >= band or (e["target"] == 0 and btc > 0):
            delta = e["target"] * equity - btc * px  # + kaufen, − verkaufen
            if delta > 1e-9:
                p = px * (1 + slip)
                q = delta * (1 - fee) / p
                cash -= delta; btc += q; fees += delta * fee
                trades.append({"t": daily["t"][i], "side": "buy", "price": p, "usd": delta, "phase": e["phase"], "target": e["target"]})
            elif delta < -1e-9:
                p = px * (1 - slip)
                q = min(btc, -delta / px)
                cash += q * p * (1 - fee); btc -= q; fees += q * p * fee
                trades.append({"t": daily["t"][i], "side": "sell", "price": p, "usd": q * p, "phase": e["phase"], "target": e["target"]})
        held += 1 if btc > 0 else 0
        curve.append((daily["t"][i], cash + btc * px))
    n = len(ev) - first
    m = metrics(curve, None, fees, held / n if n else 0)
    m["trades"] = len(trades)
    phases = {}
    for x in ev[first:]:
        if x:
            phases[x["phase"]] = phases.get(x["phase"], 0) + 1
    return {"curve": curve, "trades": trades, "metrics": m, "phase_days": phases}


def run_swing(bars4h: dict, params=None, fee=0.0025, slip=0.0005, daily_loss_frac=None):
    eng = swing.Swing(params)
    ind = swing.prepare(bars4h, params)
    st = swing.new_state()
    cash, btc, fees, curve, trades, held, n = 1.0, 0.0, 0.0, [], [], 0, 0
    day, day_start, blocked = None, 1.0, False
    regimes = {}
    for i in range(len(bars4h["c"])):
        t, o, h, l, c = (bars4h[k][i] for k in ("t", "o", "h", "l", "c"))
        if day != _day(t):
            day, day_start, blocked = _day(t), cash + btc * o, False
        hit = eng.check_intrabar(st, l, h, o)
        if hit:
            px, why = hit
            p = px * (1 - slip)
            proceeds = btc * p * (1 - fee)
            fees += btc * p * fee
            trades[-1].update(exit_t=t, exit=p, why_exit=why, pnl_pct=round((proceeds / trades[-1]["cost"] - 1) * 100, 2))
            cash += proceeds; btc = 0.0
            swing.Swing.flat(st)
        equity = cash + btc * c
        if daily_loss_frac and equity < day_start * (1 - daily_loss_frac):
            blocked = True
        if not eng.ready(ind, i):
            continue
        act = eng.on_close(ind, i, st, blocked)
        if act and act["side"] == "buy":
            spend = equity * act["size_frac"]
            p = c * (1 + slip)
            btc = spend * (1 - fee) / p; cash -= spend; fees += spend * fee
            trades.append({"t": t, "side": "buy", "price": p, "cost": spend, "mode": act["mode"], "why": act["why"], "size_frac": round(act["size_frac"], 3)})
        elif act and act["side"] == "sell":
            p = c * (1 - slip)
            proceeds = btc * p * (1 - fee)
            fees += btc * p * fee
            trades[-1].update(exit_t=t, exit=p, why_exit=act["why"], pnl_pct=round((proceeds / trades[-1]["cost"] - 1) * 100, 2))
            cash += proceeds; btc = 0.0
            swing.Swing.flat(st)
        regimes[st["regime"]] = regimes.get(st["regime"], 0) + 1
        n += 1
        held += 1 if btc > 0 else 0
        curve.append((t, cash + btc * c))
    if not curve:
        return None
    return {"curve": curve, "trades": trades, "metrics": metrics(curve, trades, fees, held / n if n else 0), "regimes": regimes}


def buy_hold(cols: dict, start_t: str, fee=0.0025, slip=0.0005):
    idx = next((i for i, t in enumerate(cols["t"]) if t >= start_t), None)
    if idx is None:
        return None
    q = (1 - fee) / (cols["c"][idx] * (1 + slip))
    curve = [(cols["t"][i], q * cols["c"][i]) for i in range(idx, len(cols["c"]))]
    return {"curve": curve, "metrics": metrics(curve, None, fee, 1.0)}


def _daily_points(curve):
    """Eine Zahl pro Tag (Tagesende) für die Grafik."""
    out = {}
    for t, e in curve:
        out[_day(t)] = e
    return out


def combine(cyc, sw, long_share):
    """Gesamtdepot: Anteil long_share im Zyklus-Modell, Rest im Swing-Modell, beide ab dem gemeinsamen Start."""
    a, b = _daily_points(cyc["curve"]), _daily_points(sw["curve"])
    days = sorted(set(a) & set(b))
    if len(days) < 2:
        return None
    a0, b0 = a[days[0]], b[days[0]]
    curve = [(d + "T23:59:59Z", long_share * a[d] / a0 + (1 - long_share) * b[d] / b0) for d in days]
    return {"curve": curve, "metrics": metrics(curve)}


def run_all(daily: dict, bars4h: dict, long_share=0.3, fee=0.0025, slip=0.0005, cycle_params=None, swing_params=None,
            band=0.1, daily_loss_frac=None):
    res = {"ts": datetime.now(timezone.utc).isoformat(), "fee_pct": fee * 100, "slip_pct": slip * 100, "long_share": long_share}
    cyc = run_cycle(daily, cycle_params, fee, slip, band)
    sw = run_swing(bars4h, swing_params, fee, slip, daily_loss_frac)
    sw0 = run_swing(bars4h, swing_params, 0.0, 0.0, daily_loss_frac)
    if not cyc or not sw:
        res["error"] = "Zu wenig Kursdaten für den Backtest"
        return res
    start = max(cyc["curve"][0][0], sw["curve"][0][0])[:10]
    bh = buy_hold(daily, start, fee, slip)
    comb = combine(cyc, sw, long_share)
    # Teilstrecken ab dem gemeinsamen Start, damit alle Zahlen vergleichbar sind
    cyc_c = [(t, e) for t, e in cyc["curve"] if t[:10] >= start]
    sw_c = [(t, e) for t, e in sw["curve"] if t[:10] >= start]
    res.update(
        start=start, end=daily["t"][-1][:10],
        cycle={"metrics": metrics(cyc_c, None, 0, cyc["metrics"].get("exposure_pct", 0) / 100) | {"trades": sum(1 for x in cyc["trades"] if x["t"][:10] >= start)},
               "metrics_full": cyc["metrics"], "phase_days": cyc["phase_days"], "trades": cyc["trades"][-40:], "full_start": cyc["curve"][0][0][:10]},
        swing={"metrics": metrics(sw_c, [x for x in sw["trades"] if x["t"][:10] >= start], 0, sw["metrics"].get("exposure_pct", 0) / 100),
               "metrics_full": sw["metrics"], "metrics_no_fees": sw0["metrics"] if sw0 else None,
               "regimes": sw["regimes"], "trades": sw["trades"][-60:]},
        combined={"metrics": comb["metrics"]} if comb else None,
        buy_hold={"metrics": bh["metrics"]} if bh else None,
    )
    # Grafik: alle Kurven ab gemeinsamem Start auf 1.000 $ normiert, ein Punkt pro Tag
    series = {}
    for key, cv in (("cycle", cyc_c), ("swing", sw_c), ("combined", comb["curve"] if comb else []), ("buy_hold", bh["curve"] if bh else [])):
        pts = _daily_points(cv)
        days = sorted(d for d in pts if d >= start)
        if days:
            base = pts[days[0]]
            series[key] = [[d, round(pts[d] / base * 1000, 2)] for d in days]
    res["series"] = series
    return res
