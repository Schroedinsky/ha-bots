"""Einordnung von Schlagzeilen und Forenbeiträgen: Gerücht, bestätigte Nachricht, Stimmung."""
from __future__ import annotations

import re

# Formulierungen, die ein noch NICHT bestätigtes Ereignis beschreiben
RUMOR = re.compile(
    r"\b(reportedly|people familiar|sources say|according to (people|sources)|in talks|in advanced talks|"
    r"exploring (a )?(sale|options|strategic)|strategic (review|alternatives)|weighs?|weighing|considering (a |an )?(sale|bid|offer)|"
    r"takeover (interest|approach|bid|target|speculation)|buyout (interest|talks|rumou?rs?)|approach(ed)? (by|about)|"
    r"rumou?r(s|ed)?|speculation|could be acquired|potential (deal|bid|buyer|acquirer)|activist (stake|investor)|"
    r"explores? sale|nears? deal|closing in on (a )?deal|said to|is said to|mulls?)\b",
    re.I,
)
# Formulierungen, die eine EINGETRETENE gute Nachricht beschreiben ("sell the news")
CONFIRMED = re.compile(
    r"\b(definitive (merger )?agreement|agrees? to (be )?(acquire|acquired|buy|sell)|to acquire .{0,40} for \$|"
    r"announces? (the )?acquisition|completes? (the )?(acquisition|merger)|enters? into (a )?merger|"
    r"tender offer (commenced|launched)|raises? (full[- ]year )?guidance|beats? (estimates|expectations)|tops? estimates|"
    r"record (quarter|revenue|results)|fda approv(es|al|ed)|wins? approval|receives? approval|"
    r"deal (is )?(announced|confirmed)|confirms? (talks|deal|offer))\b",
    re.I,
)
# Forumsbegriffe für Übernahme- oder Gerüchte-Fantasie
FORUM_RUMOR = re.compile(
    r"\b(buyout|takeover|acquisition|acquire[ds]?|merger|m&a|bid|offer|rumou?r|leak(ed)?|insider|13d|activist|"
    r"squeeze|catalyst|in talks|strategic review)\b",
    re.I,
)
BULL = re.compile(r"\b(calls?|moon|buy(ing)?|long|bullish|undervalued|squeeze|rocket|tendies|load(ing|ed) up|breakout)\b|🚀|📈", re.I)
BEAR = re.compile(r"\b(puts?|short(ing)?|sell(ing)?|bearish|overvalued|dump(ing)?|bagholder|crash|rug ?pull)\b|📉|🌈🐻", re.I)


def classify_headline(text: str) -> str | None:
    """'confirmed' hat Vorrang: wenn der Deal verkündet ist, ist das Gerücht vorbei."""
    if not text:
        return None
    if CONFIRMED.search(text):
        return "confirmed"
    if RUMOR.search(text):
        return "rumor"
    return None


def forum_rumor(text: str) -> bool:
    return bool(text and FORUM_RUMOR.search(text))


def sentiment(text: str) -> int:
    """+1 bullisch, -1 bärisch, 0 neutral/gemischt."""
    b = len(BULL.findall(text or "")); s = len(BEAR.findall(text or ""))
    return 1 if b > s else -1 if s > b else 0
