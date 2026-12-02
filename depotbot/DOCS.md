# Depotbot

Sammelt öffentliche Hinweise auf Gerüchte, bewertet sie und handelt nach festen Regeln nach dem Prinzip
„Buy the rumor, sell the news“. Gehandelt wird über **Alpaca**, zuerst im **Testkonto mit Spielgeld**.

> Keine Anlageberatung. Der Bot kann Geld verlieren. Er nutzt nur öffentliche Informationen.

## Woher die Signale kommen

| Quelle | Was | Wie oft |
|---|---|---|
| SEC EDGAR | Schedule 13D (Großaktionär >5 % mit Einflussabsicht), Form 4 (Insiderkäufe), 8-K (Deals, Kontrollwechsel) | alle 3 Min. |
| Reddit-API | Beiträge und Kommentare aus r/wallstreetbets, r/stocks, r/investing und weiteren: Ticker, Gerüchte-Begriffe, Stimmung | alle 5 Min. |
| ApeWisdom | Reddit-Erwähnungen im Vergleich zum Vortag (Ersatz ohne Reddit-Zugang) | alle 15 Min. |
| Alpaca-News | Schlagzeilen: Gerüchte-Formulierungen („reportedly“, „in talks“) und bestätigte Deals | alle 2 Min. |
| Volumen | Tagesvolumen gegenüber dem 20-Tage-Schnitt | alle 10 Min. (Handelszeit) |
| Gerüchte-Radar | deine tägliche Claude-Analyse, im Dashboard eingefügt | manuell |

Daraus entsteht pro Aktie ein **Gerüchte-Wert von 0 bis 100**. Ist die Nachricht bestätigt, steht die Aktie auf „Bestätigt“.

## Regeln

**Kauf** nur, wenn alles stimmt: Wert über der Kaufschwelle, mindestens zwei verschiedene Signaltypen, noch nicht bestätigt,
nicht schon stark gestiegen, Markt seit 15 Min. offen, Budget und Grenzen frei, kein Not-Aus.
Gekauft wird mit Limit-Order; Stop-Loss und Gewinnziel liegen gleich mit beim Broker.

**Verkauf** automatisch, wenn die Nachricht bestätigt wird („sell the news“), der Trailing-Stop greift,
die Haltedauer abläuft oder das Gerücht einschläft.

## Momentum: größere Position

Bei besonders starken Fällen darf der Bot mehr investieren, Standard **600 $ statt 300 $** pro Aktie.
Das gilt nur, wenn alles zusammenkommt:

- Gerüchte-Wert ab 65 und mindestens 3 verschiedene Signaltypen
- Volumen heute mindestens 2× so hoch wie im Schnitt
- Kurs in den letzten 5 Tagen gestiegen, aber unter der Grenze „Nicht kaufen nach Anstieg über“
- Claude-Prüfung hält das Gerücht für echt, mit Sicherheit ab 4 von 5

Gesamtbudget, Tagesverlust-Limit, Stop-Loss und Gewinnziel gelten unverändert. Momentum-Käufe sind in Push und Log mit 🚀 markiert.
Ausschalten: „Momentum – Höchstbetrag“ auf 0 setzen.

## Marktumfeld und Trends (ab 1.2.0)

- **Marktfilter:** Fällt der S&P 500 an einem Tag um 2 % oder mehr, kauft der Bot nichts. Liegt er unter seinem 20-Tage-Schnitt,
  kauft er nur halbe Positionen und ohne Momentum.
- **Quartalszahlen:** Kein Neukauf, wenn die Aktie in den nächsten 2 Handelstagen Zahlen meldet (Nasdaq-Kalender).
- **Watchlist:** Deine Depotwerte und Themen (Standard: NVDA, IONQ, Chips und Quanten). Treffer bekommen +5 Punkte,
  Aktien aus derselben Branche +2,5.
- **Sektor-Trend:** Die 3 stärksten Sektoren der letzten 20 Handelstage (gegenüber dem S&P 500) bekommen +5 Punkte, die 3 schwächsten −5.
- **Volumen vor der Claude-Prüfung:** Volumen und 5-Tage-Verlauf werden für jeden Kandidaten geholt und an Claude übergeben.

## Trump-Meldungen (ab 1.3.0)

Der Bot liest alle 2 Minuten Trumps Truth-Social-Beiträge (öffentliches Archiv trumpstruth.org). Claude ordnet jeden neuen
Beitrag ein: börsenrelevant ja/nein, betroffene Aktien und Sektoren, positiv oder negativ, Stärke 1–3.

- **Positiv über eine Aktie:** Signaltyp „Trump“ im Gerüchte-Wert (8 Punkte je Stärkestufe, max. 25).
- **Negativ über eine Aktie:** 10 Punkte Abzug je Stärkestufe. Gehaltene Aktien werden ab Stärke 2 verkauft (abschaltbar).
- **Sektoren:** z. B. Zölle auf Chips → Halbleiter bis −10 Punkte, klingt über 3 Tage ab.
- **Ganzer Markt stark negativ** (z. B. neue Zölle mit Datum): für den Rest des Tages halbe Positionen, kein Momentum.
- **Push** bei jeder relevanten Meldung, besonders laut, wenn eine Aktie im Depot betroffen ist.

Ohne Anthropic-API-Key werden nur ausdrücklich genannte Ticker ($TSLA) übernommen.

## Erfolgskontrolle

Die Bot-Oberfläche zeigt je Signalquelle (Reddit, News, SEC, Volumen, Gerüchte-Radar, Momentum, Trend-Bonus):
Käufe, Trefferquote, Ø Ergebnis, Vergleich zum S&P 500 im selben Zeitraum und Gewinn/Verlust.
Sensoren: `sensor.depotbot_auswertung` (Trefferquote, Quellen als Attribute) und `sensor.depotbot_marktlage`.

## Freigabe auf dem iPhone

Im Modus `approve` kommt jede Kaufidee als Push-Nachricht mit **Kaufen** und **Ablehnen**.
Lange drücken (oder nach unten ziehen), um die Knöpfe zu sehen. Ein Vorschlag gilt 20 Minuten.
Ist der Kurs bis zur Freigabe um mehr als 3 % gestiegen, wird nicht gekauft.

## Not-Aus

Im Dashboard oben rechts. Stoppt alle neuen Käufe; Stop-Loss und Verkäufe laufen weiter.

## Sensoren in Home Assistant

`sensor.depotbot_depotwert`, `sensor.depotbot_status`, `sensor.depotbot_top_geruecht` – für Dashboards und Automationen.
