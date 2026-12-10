# BTC-Bot

Zwei Modelle auf einem Alpaca-Konto, in getrennten Töpfen verbucht.

## Zyklus-Modell (lang, Tageskerzen)
Bestimmt einmal täglich nach 00:10 UTC die Phase im Bitcoin-Zyklus und bringt den Zyklus-Topf auf die Zielgewichtung:

| Phase | Erkennung | Ziel BTC |
|---|---|---|
| Überhitzung | Mayer Multiple ≥ 2,0 | 100 % → 30 % (bis Mayer 2,5) |
| Akkumulation | ≥ 50 % unter Allzeithoch, Mayer ≤ 0,85 oder nahe 200-Wochen-Schnitt | 40 %, bei Bodenbildung (über 50-Tage-Schnitt) 80 % |
| Aufwärtstrend | Kurs über steigendem 200-Tage-Schnitt | 100 % |
| Abwärtstrend | Kurs unter fallendem 200-Tage-Schnitt | 10 % |
| Übergang | sonst | 50 % |

12–20 Monate nach einem Halving (historisch das Zeitfenster der Zyklus-Hochs) wird bei Mayer ≥ 1,6 um 20 % vorsichtiger gewichtet.
Der Sensor `sensor.btcbot_phase` zeigt Phase, Ampelfarbe und einen Hinweis für den eigenen Sparplan.

## Swing-Modell (4h-Kerzen)
Nach jeder abgeschlossenen 4h-Kerze: Regime bestimmen (Trend auf/ab, Seitwärts, Crash), dann
- **Aufwärtstrend:** Ausbruch über das 20-Kerzen-Hoch kaufen, Stop 2,5 × ATR, Trailing-Stop 3 × ATR vom Hoch
- **Seitwärts:** unter dem unteren Bollinger-Band mit RSI < 35 kaufen, Ziel Bandmitte, Stop 2 × ATR, Zeitstopp nach 2 Tagen
- **Abwärtstrend / Crash:** nicht kaufen, offenen Trade schließen

Stops und Ziele prüft der Bot jede Minute. Läuft der Bot nicht, greift kein Stop (Alpaca bietet für Krypto keine angehängten Stop-Orders).

## Backtest
Läuft beim ersten Start und danach täglich auf den Alpaca-Kursen ab 2021, mit Gebühr und Schlupf, im Vergleich zum reinen Halten.

## Sensoren
`sensor.btcbot_phase`, `sensor.btcbot_swing`, `sensor.btcbot_wert`, `sensor.btcbot_kurs`
