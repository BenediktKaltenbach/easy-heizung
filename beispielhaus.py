"""Ein erfundenes Haus. Für das eigene Haus nach mein_haus.py kopieren und anpassen.

Welcher Ausgang, Merker und Baustein wozu gehört, steht im Ausdruck des easySoft-Programms.
mein_haus.py wird von Git übergangen, damit Angaben zum Gebäude nicht versehentlich veröffentlicht werden.
"""


def _woche(*eintraege):
    """("Sa 16:00", ...) -> [(6, 960), ...], Sonntag = 0"""
    tage = ("So", "Mo", "Di", "Mi", "Do", "Fr", "Sa")
    return [(tage.index(e[:2]), int(e[3:5]) * 60 + int(e[6:8])) for e in eintraege]


# --- Heizung
# ein/aus: Wochenuhren (HW), die die App stellt. fuehler: Skalierung (LS) des Istwerts, der Sollwert ist die nächste.
# fest: im Gerät fest eingestellte Uhren (für warm, für abgesenkt).
# Ein Gerät kann zwei Räume regeln. Bei Gerät 8 gehören hier die Uhren 13/14 zum ersten Regler.
RAEUME = (
    {"id": "halle", "name": "Halle", "geraet": 5, "ein": 11, "aus": 12, "fuehler": 2, "fest": ((1, 3), (2, 4))},
    {"id": "kueche", "name": "Küche", "geraet": 3, "ein": 11, "aus": 12, "fuehler": 2, "fest": ((1, 3), (2, 4))},
    {"id": "kurs", "name": "Kursraum", "geraet": 4, "ein": 11, "aus": 12, "fuehler": 2, "fest": ((1, 3), (2, 4))},
    {"id": "cafe", "name": "Café", "geraet": 4, "ein": 13, "aus": 14, "fuehler": 6, "fest": ((5, 7), (6, 8))},
    {"id": "atelier", "name": "Atelier", "geraet": 6, "ein": 11, "aus": 12, "fuehler": 2, "fest": ((1, 3), (2, 4))},
    {"id": "werk", "name": "Werkraum", "geraet": 7, "ein": 11, "aus": 12, "fuehler": 2, "fest": ((1, 3), (2, 4))},
    {"id": "lese", "name": "Leseraum", "geraet": 7, "ein": 13, "aus": 14, "fuehler": 6, "fest": ((5, 7), (6, 8))},
    {"id": "musik", "name": "Musikraum", "geraet": 8, "ein": 11, "aus": 12, "fuehler": 6, "fest": ((5, 7), (6, 8))},
    {"id": "tee", "name": "Teeküche", "geraet": 8, "ein": 13, "aus": 14, "fuehler": 2, "fest": ((1, 3), (2, 4)),
     "hinweis": "Beispiel für einen Hinweis zum Raum"},
)
GRUPPEN = [
    {"id": "g1", "name": "Kursraum, Café, Küche", "raeume": ["kurs", "cafe", "kueche"]},
    {"id": "g2", "name": "Obergeschoss", "raeume": ["werk", "lese", "musik"]},
]
VORHEIZEN = {"halle": 120}  # Minuten, wo es vom Standard (90) abweicht
# Nur für die Demo. Im Betrieb werden die festen Zeiten aus den Geräten gelesen.
_A = {"ein": _woche("Mo 09:00", "Do 18:00"), "aus": _woche("Mo 12:00", "Do 21:30")}
_B = {"ein": _woche("Di 10:00", "Fr 15:30"), "aus": _woche("Di 11:30", "Fr 19:00")}
FESTE_ZEITEN = {
    "halle": {"ein": _woche("Do 17:00", "So 07:00"), "aus": _woche("Do 22:00", "So 12:00")},
    "kueche": {"ein": [], "aus": []},
    "kurs": _A, "werk": _A, "tee": _A, "cafe": _B, "lese": _B, "musik": _B, "atelier": _B,
}

# --- Licht
# Name, Gerät, Ausgang (Q = Grundgerät, S = Erweiterung), Merker. Der Wandtaster schaltet denselben Merker um.
# Merker None: Der Ausgang hängt direkt am Wandschalter, die App kann ihn nur anzeigen.
LICHT = (
    ("Halle", (("Mitte", 5, "Q5", 1), ("Seite", 5, "Q6", 2), ("Empore", 5, "Q8", 3))),
    ("Kursraum", (("Decke", 4, "Q1", 1),)),
    ("Café", (("Decke", 4, "S2", 10), ("Theke", 4, "S3", 11))),
    ("Küche", (("Decke", 3, "Q4", 2),)),
    ("Flure", (("Eingang", 4, "S8", 14), ("Flur", 4, "Q3", 3))),
    ("Atelier", (("Nische", 6, "Q1", None), ("Lager", 6, "Q2", None))),
    ("Leseraum", (("Decke", 7, "Q3", 3),)),
    ("Außen", (("Weg", 1, "Q7", 9), ("Vordach", 1, "S3", 19))),
    ("Steckdosen Halle", (("Nr. 1", 1, "Q1", 1), ("Nr. 2 (Uhr)", 1, "Q4", 4))),
)
NACHTS_EGAL = ("Außen", "Steckdosen Halle")  # keine Warnung "Licht noch an"
OHNE_GRUPPE = ("Flure",)  # in der Warnung reicht der Name des Lichts
NICHT_BEI_ALLE = {(1, 4)}  # bleibt von "Alle an" und "Alle aus" unberührt
# Ausgänge, die noch einen zweiten Grund haben, an zu sein
BLEIBT_AN = {(1, 4): "die Zeitschaltuhr läuft", (1, 9): "das Vordach an ist"}

# --- Fenster, Jalousien, Technik
FENSTER = tuple((f"Fenster {n}", 3, f"S{n + 1}") for n in range(1, 7))
FENSTER_ZU = (3, 20)  # Merker "Zentral zu"; je Impuls schließt ein Fenster
# Name, Gerät, Ausgang auf, Ausgang ab, Worte
ANTRIEBE = tuple(
    (f"Jalousie {n}", 2, f"{'Q' if n < 5 else 'S'}{(n - 1) % 4 * 2 + 1}", f"{'Q' if n < 5 else 'S'}{(n - 1) % 4 * 2 + 2}", ("hoch", "runter"))
    for n in range(1, 9)
) + (
    ("Jalousie 9", 3, "Q1", "Q2", ("hoch", "runter")),
    ("Leinwand", 1, "S5", "S6", ("hoch", "runter")),
    ("Vorhang", 1, "S7", "S8", ("auf", "zu")),
)
JALOUSIEN = tuple(a[0] for a in ANTRIEBE if a[0].startswith("Jalousie"))
# Merker je Fahrtrichtung (auf, ab). Jeder wirkt wie ein kurzer Druck auf den Taster: Steht der Antrieb,
# fährt er los, fährt er schon in diese Richtung, hält er an. Die Laufzeit begrenzt das Programm im Gerät.
# Der Merker hält die Gegenrichtung NICHT an, das macht EasyAnlage.fahre.
FAHR_MERKER = {f"Jalousie {n}": (2 * n, 2 * n + 1) for n in range(1, 9)} | {
    "Jalousie 9": (31, 32), "Leinwand": (25, 26), "Vorhang": (27, 28)}
VENTILE = {"kueche": (3, "Q7"), "kurs": (4, "Q5"), "cafe": (4, "Q6"), "halle": (5, "Q1"), "atelier": (6, "Q6"),
           "werk": (7, "Q5"), "lese": (7, "Q6"), "musik": (8, "Q6"), "tee": (8, "Q5")}
PUMPE, ABZUG, NOTRUF = (5, "Q3"), (3, "Q3"), (4, "S6")
SONSTIGE = {(6, "Q7")}  # bekannt, aber nicht der Rede wert, z. B. Lämpchen am Thermostat
# Wird alle paar Minuten aufgezeichnet: Außenfühler (Gerät 2), dann drei weitere Fühler der Halle (Gerät 5)
MESSWERTE = {"aussen": "Außentemperatur", "halle_west": "Halle West", "halle_ost": "Halle Ost", "empore": "Empore"}
EXTRA_RAUM = "halle"  # bei diesem Raum erscheinen die weiteren Fühler

# --- Demo-Kalender: Wochentag (0 = Sonntag), Titel, Ort, Beginn, Ende
DEMO_KALENDER = (
    (1, "Chorprobe", "Große Halle", "19:30", "21:00"),
    (2, "Handarbeit", "", "14:30", "16:00"),
    (3, "Spielgruppe", "Obergeschoss", "09:30", "11:00"),
    (3, "Vortrag", "Große Halle", "14:00", "16:00"),
    (3, "Besprechung", "Große Halle", "16:45", "18:00"),
    (4, "Lesekreis", "Kursraum", "19:30", "21:00"),
)
