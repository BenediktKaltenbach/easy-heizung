"""Licht, Fenster, Jalousien und Technik: was die Steuergeräte außer der Heizung tun.

Schalten lassen sich Lichter, Jalousien, Leinwand und Vorhang; die Fenster nur alle zusammen zu.
Alles andere ist reine Anzeige. Die Belegung steht in beispielhaus.py oder mein_haus.py.
"""

from datetime import datetime, timedelta

from haus_daten import daten

GERAETE = range(1, 9)
LICHT, NACHTS_EGAL, NICHT_BEI_ALLE, BLEIBT_AN = daten.LICHT, daten.NACHTS_EGAL, daten.NICHT_BEI_ALLE, daten.BLEIBT_AN
FENSTER, FENSTER_ZU, ANTRIEBE, JALOUSIEN, FAHR_MERKER = daten.FENSTER, daten.FENSTER_ZU, daten.ANTRIEBE, daten.JALOUSIEN, daten.FAHR_MERKER
VENTILE, PUMPE, ABZUG, NOTRUF = daten.VENTILE, daten.PUMPE, daten.ABZUG, daten.NOTRUF
SONSTIGE, MESSWERTE = daten.SONSTIGE, daten.MESSWERTE
LICHT_MERKER = {(g, m) for _, teile in LICHT for _, g, _, m in teile if m}
IMPULS_MERKER = {(g, m) for name, g, *_ in ANTRIEBE for m in FAHR_MERKER[name]} | {FENSTER_ZU}
BEKANNT = (
    {(g, a) for _, teile in LICHT for _, g, a, _ in teile} | {(g, a) for _, g, a in FENSTER}
    | {(g, a) for _, g, auf, ab, _ in ANTRIEBE for a in (auf, ab)} | set(VENTILE.values()) | {PUMPE, ABZUG, NOTRUF} | SONSTIGE
)


def ausgaenge(geraet, q, s):
    return {(geraet, f"{art}{i + 1}"): bool(byte >> i & 1) for art, byte in (("Q", q), ("S", s)) for i in range(8)}


def aussentemperatur(roh):
    """Annahme: 0..1023 entspricht -50..+50 Grad. Der Ausdruck nennt keine Umrechnung."""
    return round(roh / 1023 * 100 - 50, 1)


class Uhrvergleich:
    """Die Geräte zeigen nur Minuten. Aus mehreren Ablesungen lässt sich die Abweichung eingrenzen."""

    def __init__(self):
        self.grenzen = {}

    def melde(self, geraet, nun, gezeigt):
        """gezeigt = (Stunde, Minute, Tag, Monat, Jahr ab 2000)"""
        h, m, tag, monat, jahr = gezeigt
        hoch = (nun - datetime(2000 + jahr, monat, tag, h, m)).total_seconds()
        klein, gross = self.grenzen.get(geraet, (hoch - 60, hoch))
        klein, gross = max(klein, hoch - 60), min(gross, hoch)
        self.grenzen[geraet] = (klein, gross) if klein <= gross else (hoch - 60, hoch)  # Uhr wurde verstellt

    def nachgang(self, geraet):
        """Minuten, die die Uhr nachgeht, innerhalb einer Woche; None = noch nicht genau genug."""
        klein, gross = self.grenzen.get(geraet, (0, 999))
        if gross - klein > 25:
            return None
        return ((klein + gross) / 120 + 5040) % 10080 - 5040


class Haus:
    def __init__(self, gespeichert=None):
        """gespeichert: Zustand vom letzten Mal, damit "seit" einen Neustart übersteht."""
        g = gespeichert or {}
        self.an = {}
        self.alt = g.get("an", {})
        self.seit, self.lauf = g.get("seit", {}), g.get("lauf", {})
        self.gemessen, self.aussen, self.sturm, self.grenze, self.zaehler, self.halle = None, None, None, 540, [], None
        self.notruf = None

    def speicherbar(self):
        return {"an": {**self.alt, **{k: v for k, v in self.an.items() if v is not None}}, "seit": self.seit, "lauf": self.lauf}

    def melde(self, geraet, nun, roh):
        """Verarbeitet eine Ablesung (None = Gerät stumm). Liefert True, wenn sich etwas geändert hat."""
        text, neues = nun.isoformat(timespec="minutes"), False
        if roh is None:
            for k in ausgaenge(geraet, 0, 0):
                self._merke(k, None)
            if geraet == 2:
                self.aussen, self.sturm, self.zaehler = None, None, []
            if geraet == 5:
                self.halle = None
            return False
        for k, an in ausgaenge(geraet, roh["q"], roh["s"]).items():
            name = f"{k[0]}{k[1]}"
            vorher, zuletzt = self.an.get(name), self.alt.get(name)
            if an != zuletzt:
                neues = True
                # Nur wenn vorher durchgehend beobachtet wurde, ist der Zeitpunkt bekannt.
                self.seit[name] = text if vorher is not None else None
                if an and vorher is not None:
                    for antrieb, g, auf, ab, worte in ANTRIEBE:
                        if g == geraet and k[1] in (auf, ab):
                            self.lauf[antrieb] = [worte[k[1] == ab], text]
            self.an[name] = self.alt[name] = an
        if self.ist(NOTRUF):
            self.notruf = nun
        self.gemessen = text
        if "aussen" in roh:
            self.aussen, self.sturm, self.grenze = aussentemperatur(roh["aussen"]), roh["sturm"], roh["grenze"] or 540
            # Das Gerät zählt jede Minute von vorn; der höchste Stand der letzten zwei Minuten ist etwa der Wert je Minute.
            self.zaehler = [(t, z) for t, z in self.zaehler if nun - t <= timedelta(minutes=2)] + [(nun, roh["wind"])]
        if "halle" in roh:
            self.halle = [round(x / 1023 * 50, 1) for x in roh["halle"]]
        return neues

    def _merke(self, k, an):
        self.an[f"{k[0]}{k[1]}"] = an

    def ist(self, k):
        return self.an.get(f"{k[0]}{k[1]}")

    def wind(self):
        return round(100 * max(z for _, z in self.zaehler) / self.grenze) if self.zaehler else None

    def messwerte(self):
        """Temperaturen für die Aufzeichnung; None = gerade nicht lesbar."""
        return dict(zip(MESSWERTE, (self.aussen, *(self.halle or (None,) * 3))))

    def stand(self, raumnamen):
        def teil(name, g, a):
            return {"name": name, "an": self.ist((g, a)), "seit": self.seit.get(f"{g}{a}")}

        antriebe = []
        for name, g, auf, ab, worte in ANTRIEBE:
            faehrt = worte[0] if self.ist((g, auf)) else worte[1] if self.ist((g, ab)) else None
            zuletzt = self.lauf.get(name) or [None, None]
            antriebe.append({"name": name, "worte": worte, "faehrt": faehrt, "zuletzt": zuletzt[0], "zeit": zuletzt[1]})
        unbekannt = [k for k, an in self.an.items() if an and (int(k[0]), k[1:]) not in BEKANNT]
        return {
            "gemessen": self.gemessen, "aussen": self.aussen, "sturm": self.sturm,
            "wind": self.wind(), "messwerte": [{"id": k, "name": MESSWERTE[k], "temp": t} for k, t in self.messwerte().items()],
            "pumpe": self.ist(PUMPE), "abzug": self.ist(ABZUG),
            "ventile": [raumnamen[r] for r, k in VENTILE.items() if self.ist(k)],
            "unbekannt": [f"Gerät {k[0]}, Ausgang {k[1:]}" for k in sorted(unbekannt)],
            "licht": [{"gruppe": gruppe, "teile": [{**teil(*t[:3]), "nur": t[3] is None} for t in teile]} for gruppe, teile in LICHT],
            "fenster": [teil(*t) for t in FENSTER], "antriebe": antriebe,
        }

    def warnungen(self, nun):
        texte = []
        if self.notruf and nun - self.notruf <= timedelta(minutes=30):
            texte.append(f"Notruf im WC um {self.notruf:%H:%M} Uhr")
        if nun.hour >= 23 or nun.hour < 6:
            an = [name if gruppe in daten.OHNE_GRUPPE else f"{gruppe} {name}"
                  for gruppe, teile in LICHT if gruppe not in NACHTS_EGAL for name, g, a, _ in teile if self.ist((g, a))]
            if an:
                texte.append("Licht noch an: " + ", ".join(an))
        return texte
