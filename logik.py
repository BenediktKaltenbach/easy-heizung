"""Schaltlogik der easy-Heizung. Reine Rechenfunktionen, ohne Uhr und Kabel.

Alle Zeiten sind Ortszeit (datetime ohne Zeitzone).

Die Geräte kennen nur zwei Befehle: ein einminütiger Impuls stellt auf 22 Grad,
ein anderer auf 18 Grad. Zusätzlich haben sie feste wöchentliche Impulse.
"""

from datetime import datetime, timedelta

from haus_daten import daten

MINUTE = timedelta(minutes=1)
TAG = timedelta(days=1)

RAEUME = daten.RAEUME
RAUM = {r["id"]: r for r in RAEUME}


def zeit(text):
    return datetime.strptime(text, "%Y-%m-%dT%H:%M")


def text(zeitpunkt):
    return zeitpunkt.strftime("%Y-%m-%dT%H:%M")


def vorkommen(heizzeiten, von, bis):
    """Einzelne Heizzeiten im Zeitraum; wöchentliche werden aufgefächert."""
    ergebnis = []
    for h in heizzeiten:
        a, b = zeit(h["von"]), zeit(h["bis"])
        if h.get("woche") and b < von:
            wochen = (von - b).days // 7
            a, b = a + 7 * wochen * TAG, b + 7 * wochen * TAG
        letzter_tag = h.get("woche_bis") if h.get("woche") else None
        while a < bis and not (letzter_tag and str(a.date()) > letzter_tag):
            if b > von:
                ergebnis.append({**h, "a": a, "b": b})
            if not h.get("woche"):
                break
            a, b = a + 7 * TAG, b + 7 * TAG
    return sorted(ergebnis, key=lambda v: v["a"])


def bloecke(vork, raum, e):
    """Heizblöcke eines Raums: mit Vorheizen, kurze Pausen überbrückt."""
    vor = timedelta(minutes=e["raum_vor"].get(raum, e["vor"]))
    nach = timedelta(minutes=e["nach"])
    luecke = timedelta(minutes=e["bruecke_min"])
    ergebnis = []
    for v in vork:
        if raum not in v["raeume"]:
            continue
        a, b = v["a"] - vor, max(v["b"] + nach, v["a"] + MINUTE)
        ab = zeit(v["ab"][raum]) if raum in v.get("ab", {}) else datetime.min  # vorher war die Heizzeit noch nicht eingetragen
        a = max(a, ab)
        if b <= a:
            continue
        letzter = ergebnis[-1] if ergebnis else None
        verbinden = letzter and (
            a <= letzter["b"]
            or e["bruecke"] and not v.get("trennen") and ab <= letzter["b"] and v["a"] - letzter["ende"] <= luecke
        )
        if verbinden:
            letzter["a"], letzter["b"] = min(letzter["a"], a), max(letzter["b"], b)
            letzter["ende"] = max(letzter["ende"], v["b"])
        else:
            ergebnis.append({"a": a, "b": b, "ende": v["b"]})
    return ergebnis


def feste_impulse(fest, art, von, bis, nachgang=0):
    """Feste Impulse als echte Uhrzeit. fest = {"ein": [(wochentag, minute)], ...}

    nachgang: um so viele Minuten geht die Uhr im Gerät nach. Das können auch Tage sein.
    """
    ergebnis = []
    beginn = von - nachgang * MINUTE  # ab hier in Gerätezeit
    tag = datetime(beginn.year, beginn.month, beginn.day)
    while tag < bis - nachgang * MINUTE:
        for wochentag, minute in fest.get(art, ()):
            if wochentag == tag.isoweekday() % 7:
                t = tag + (minute + nachgang) * MINUTE
                if von <= t < bis:
                    ergebnis.append(t)
        tag += TAG
    return sorted(ergebnis)


def feste_fenster(fest, von, bis, nachgang=0):
    """Zeiträume, in denen das Gerät von sich aus auf 22 Grad steht."""
    frueh = von - 7 * TAG
    alle = [(t, "ein") for t in feste_impulse(fest, "ein", frueh, bis, nachgang)]
    alle += [(t, "aus") for t in feste_impulse(fest, "aus", frueh, bis + 7 * TAG, nachgang)]
    ergebnis, offen = [], None
    for t, art in sorted(alle):
        if art == "ein":
            offen = offen or t
        elif offen:
            if t > von and offen < bis:
                ergebnis.append((offen, t))
            offen = None
    return ergebnis


def impulse(blockliste, fest, von, bis, nachgang=0):
    """Impulse, die die App senden muss, als [(Zeitpunkt, "ein"/"aus")].

    Die festen Zeiten in den Geräten sind Altlasten und werden aufgehoben: Was das
    Gerät von sich aus schaltet, stellt die App eine Minute später wieder richtig.
    """
    ergebnis = [(b["a"], "ein") for b in blockliste] + [(b["b"], "aus") for b in blockliste]
    for art, richtig in (("ein", False), ("aus", True)):
        for t in feste_impulse(fest, art, von - TAG, bis, nachgang):
            if aktiv(blockliste, t + MINUTE) == richtig:
                ergebnis.append((t + MINUTE, "ein" if richtig else "aus"))
    return sorted({i for i in ergebnis if von <= i[0] < bis})


def aktiv(blockliste, jetzt):
    return any(b["a"] <= jetzt < b["b"] for b in blockliste)


def naechster_schritt(zustand, blockliste, fest, jetzt, nachgang=0):
    """Welche Zeitpunkte gehören jetzt in die Ein- und Aus-Uhr des Geräts?

    zustand = {"an": bool, "seit": Zeitpunkt|None, "ein": Zeitpunkt|None, "aus": Zeitpunkt|None}
    Es gibt je Raum nur einen Platz für "ein" und einen für "aus". Deshalb steht
    dort immer der nächste Zeitpunkt, höchstens sechs Tage voraus, weil die
    Geräte nur den Wochentag kennen.
    """
    an, seit = zustand["an"], zustand.get("seit")
    # Der letzte Impuls bestimmt, ob das Gerät heizt. Fällt ein fester mit einem
    # der App zusammen, gilt vorsichtshalber der feste; dann wird nachgebessert.
    impulse_bisher = [(zustand[a], 0, a) for a in ("ein", "aus") if zustand[a] and zustand[a] <= jetzt]
    for a in ("ein", "aus"):
        letzte = feste_impulse(fest, a, jetzt - 7 * TAG, jetzt + MINUTE, nachgang)
        impulse_bisher += [(t, 1, a) for t in letzte if t <= jetzt]
    if impulse_bisher:
        t, _, art = max(impulse_bisher)
        if seit is None or t >= seit:
            an, seit = art == "ein", t
    plan = impulse(blockliste, fest, jetzt, jetzt + 6 * TAG, nachgang)
    soll = aktiv(blockliste, jetzt)
    sofort = jetzt.replace(second=0, microsecond=0) + 2 * MINUTE
    neu = {"an": an, "seit": seit}
    for art in ("ein", "aus"):
        alt = zustand[art]
        if alt and alt <= jetzt < alt + 2 * MINUTE:
            neu[art] = alt  # Impuls läuft gerade, nicht anfassen
        elif an != soll and soll == (art == "ein"):
            neu[art] = alt if alt and jetzt < alt <= sofort else sofort
        else:
            neu[art] = next((t for t, a in plan if a == art and t > jetzt), None)
    return neu


def erkenne(titel, ort, kalender):
    """Ordnet einem Kalendertermin Räume zu: ("klar"|"unklar", Räume)."""
    t = rest = f"{titel} {ort}".lower()
    raeume = []
    for regel in kalender["regeln"]:
        wort = regel["text"].strip().lower()
        if wort and wort == titel.strip().lower() and regel["raeume"]:
            return "klar", list(regel["raeume"])  # genau dieser Termin: nur diese Räume
        if wort and wort in t:
            raeume += [r for r in regel["raeume"] if r not in raeume]
            rest = rest.replace(wort, " ")
    # Räume, die sonst noch im Termin stehen, kommen dazu.
    for r in sorted(RAEUME, key=lambda r: -len(r["name"])):
        if r["name"].lower() in rest:
            raeume += [r["id"]] if r["id"] not in raeume else []
            rest = rest.replace(r["name"].lower(), " ")
    return ("klar" if raeume else "unklar"), raeume


def auswertung(messungen, zeiten):
    """Durchschnittstemperatur je Heizzeit. messungen = [(Zeitpunkt, Temperatur)]"""
    ergebnis = []
    for v in zeiten:
        drin = [w for t, w in messungen if v["a"] <= t <= v["b"]]
        ergebnis.append({
            "titel": v["titel"], "fest": v.get("fest", False), "von": text(v["a"]), "bis": text(v["b"]),
            "schnitt": round(sum(drin) / len(drin), 1) if drin else None,
        })
    return ergebnis
