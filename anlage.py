"""Verbindung zur Heizung: simuliert (Demo) oder echt über das serielle Kabel."""

import random
import struct
import threading
import time
from datetime import datetime, timedelta

import absenkung as ab
import heizung_lesen as hl
from haus import ANTRIEBE, FAHR_MERKER, FENSTER, FENSTER_ZU, IMPULS_MERKER, LICHT, LICHT_MERKER, ausgaenge
from haus_daten import daten
from logik import RAEUME, RAUM

OBJ_AUSGAENGE = 0x01
# Objektnummern der Steuergeräte
OBJ_AUSGAENGE_S, OBJ_ANALOG, OBJ_UHR = 0x03, 0x08, 0x1B
OBJ_MERKER_STELLEN = 0x04
ZAEHLER, ZEITRELAIS = 0x14, 0x21
ANTRIEB = {name: (g, (auf, ab)) for name, g, auf, ab, _ in ANTRIEBE}
SCHREIBBARE_UHREN = (11, 12, 13, 14)  # nur diese hat auch das alte Programm gestellt


FESTE_ZEITEN = daten.FESTE_ZEITEN


class DemoAnlage:
    """Spielt eine Heizung vor. Es ist kein Gerät beteiligt."""

    # Aufheizen/Auskühlen je 5 Minuten
    TRAEGHEIT = {"halle": (0.022, 0.0035), "atelier": (0.045, 0.007), "tee": (0.0, 0.004)}

    def __init__(self):
        self.gestellt, self.abgesenkt, self.fahrt, self.zu = {}, {}, {}, False

    def absenkung(self, raum, grad=None):
        if grad is not None:
            self.abgesenkt[raum] = float(grad)
        return self.abgesenkt.get(raum, 17.0)

    def feste_zeiten(self):
        return FESTE_ZEITEN

    def licht(self, schritte):
        self.gestellt.update({(g, m): an for g, m, an in schritte})
        return {g: self.haus(g, datetime.now()) for g in {g for g, _, _ in schritte}}

    def fahre(self, auftraege):
        for name, richtung in auftraege:
            self.fahrt[name] = (richtung, datetime.now() + timedelta(seconds=30))
        return {g: self.haus(g, datetime.now()) for g in {ANTRIEB[name][0] for name, _ in auftraege}}

    def fenster_zu(self):
        self.zu = True
        return {3: self.haus(3, datetime.now())}

    def schritt(self, raum, temperatur, heizt):
        """Temperatur fünf Minuten später."""
        warm, kalt = self.TRAEGHEIT.get(raum, (0.05, 0.005))
        ziel = 10.5 if raum == "tee" else 16.5
        if heizt and warm:
            neu = temperatur + (25 - temperatur) * warm if temperatur < 22 else 22 - 0.1
        else:
            neu = temperatur + (ziel - temperatur) * kalt
            if raum != "tee":
                neu = max(neu, 17.4)
        return neu + random.uniform(-0.04, 0.04)

    def setze(self, raum, art, zeitpunkt):
        return True

    def haus(self, geraet, nun, nachgang=0):
        """Ein paar Lichter, ein offenes Fenster; Jalousie 1 fährt jede volle Stunde."""
        q, s = {1: (0x08, 0), 2: (int(nun.minute < 2), 0), 3: (0x08, 0x20), 4: (0x04, 0x86)}.get(geraet, (0, 0))
        for _, teile in LICHT:
            for _, g, a, m in teile:
                an = self.gestellt.get((g, m))
                if g == geraet and an is not None:
                    bit = 1 << int(a[1]) - 1
                    if a[0] == "Q":
                        q = q | bit if an else q & ~bit
                    else:
                        s = s | bit if an else s & ~bit
        for name, (richtung, ende) in self.fahrt.items():
            for i, a in enumerate(ANTRIEB[name][1]):
                if ANTRIEB[name][0] == geraet:
                    bit, faehrt = 1 << int(a[1]) - 1, richtung == i and nun < ende
                    if a[0] == "Q":
                        q = q | bit if faehrt else q & ~bit
                    else:
                        s = s | bit if faehrt else s & ~bit
        if geraet == 3 and self.zu:
            s &= ~0x7E
        g = nun - timedelta(minutes=nachgang)
        roh = {"q": q, "s": s, "uhr": (g.hour, g.minute, g.day, g.month, g.year - 2000)}
        if geraet == 2:
            roh.update(aussen=560, wind=nun.second, grenze=540, sturm=False)
        if geraet == 5:
            roh["halle"] = (365, 370, 380)
        return roh


def geraete_wort(zeitpunkt):
    return (zeitpunkt.isoweekday() % 7) << 11 | zeitpunkt.hour << 6 | zeitpunkt.minute


def schreib_telegramm(geraet, uhr, beginn, ende):
    """Stellt Kanal 1 einer Wochenuhr.

    'E' | Länge | 1<<5 + Gerät | 0 | 0x10 | Uhr, 0x1C | 1, 2 | Beginn | Ende | CRC
    """
    if uhr not in SCHREIBBARE_UHREN:
        raise ValueError("Diese Uhr darf die App nicht verändern")
    if not 3 <= geraet <= 8:
        raise ValueError("Unbekanntes Gerät")
    rumpf = struct.pack(
        "<BBBBHBBHH", 13, 1 << 5 | geraet, 0, hl.OBJ_BAUSTEIN, hl.WOCHENUHR << 8 | uhr, 1, 2, beginn, ende
    )
    return b"E" + rumpf + struct.pack("<H", hl.crc16(rumpf))


def licht_telegramm(geraet, merker, an):
    """Stellt den Merker eines Lichts, wie es der Wandtaster tut."""
    if (geraet, merker) not in LICHT_MERKER:
        raise ValueError("Diesen Merker darf die App nicht verändern")
    return _merker_telegramm(geraet, merker, an)


def impuls_telegramm(geraet, merker):
    """Setzt den Merker eines Antriebs. Das Gerät löscht ihn im nächsten Durchlauf selbst."""
    if (geraet, merker) not in IMPULS_MERKER:
        raise ValueError("Diesen Merker darf die App nicht verändern")
    return _merker_telegramm(geraet, merker, True)


def _merker_telegramm(geraet, merker, an):
    rumpf = struct.pack("<BBBBHB", 8, 1 << 5 | geraet, 0, OBJ_MERKER_STELLEN, merker - 1, int(bool(an)))
    return b"E" + rumpf + struct.pack("<H", hl.crc16(rumpf))


class EasyAnlage:
    """Echte Geräte. Schreibt nur, wenn schreiben=True (Betriebsart "live")."""

    def __init__(self, anschluss, schreiben=False):
        self.name, self.schreiben = anschluss, schreiben
        self.sperre, self.easy = threading.RLock(), None

    def _mit_easy(self, funktion):
        import serial

        with self.sperre:
            try:
                if self.easy is None:
                    self.easy = hl.Easy(hl.oeffne(serial, self.name, 9600))
                return funktion(self.easy)
            except (serial.SerialException, OSError) as fehler:
                self.easy = None
                raise hl.KeineAntwort(f"Anschluss: {fehler}") from fehler

    def temperatur(self, raum):
        """Auf etwa 0,05 Grad genau, aus dem Rohwert des Fühlers gerechnet."""
        r = RAUM[raum]
        daten = self._mit_easy(lambda e: e.baustein(r["geraet"], hl.SKALIERUNG, r["fuehler"]))
        roh, x1, y1, x2, y2 = struct.unpack_from("<5i", daten, 8)
        if x2 == x1:
            raise hl.KeineAntwort("Fühlerwert unbrauchbar")
        return round(y1 + (roh - x1) * (y2 - y1) / (x2 - x1), 2)

    def warm(self, raum):
        """Will das Gerät den Raum gerade wärmer als abgesenkt haben? Liest nur den Sollwert."""
        r = RAUM[raum]
        daten = self._mit_easy(lambda e: e.baustein(r["geraet"], hl.SKALIERUNG, r["fuehler"] + 1))
        _, _, abgesenkt, _, _, jetzt = struct.unpack_from("<6i", daten, 8)
        return jetzt > abgesenkt + 20  # 20 = etwa 1 Grad

    def absenkung(self, raum, grad=None):
        """Absenktemperatur lesen oder stellen. Liefert, was danach im Gerät steht."""
        if grad is not None and not self.schreiben:
            raise hl.KeineAntwort("Nur Überwachung")

        def tue(easy):
            if grad is not None:
                ab.stelle(easy, raum, grad, lambda *text: None)
            return ab.abgesenkt(easy, raum)

        return self._mit_easy(tue)

    def feste_zeiten(self):
        def lies(easy, r, uhren):
            beginne = [k[0] for u in uhren for k in easy.kanaele(r["geraet"], u)]
            return [(w >> 11, (w >> 6 & 31) * 60 + (w & 63)) for w in beginne]

        return self._mit_easy(lambda e: {
            r["id"]: {"ein": lies(e, r, r["fest"][0]), "aus": lies(e, r, r["fest"][1])} for r in RAEUME
        })

    def zustand(self, raum):
        """(Uhr ein schaltet gerade, Uhr aus schaltet gerade, Ausgänge). Liest nur."""
        r = RAUM[raum]

        def lies(easy):
            ein, aus = (easy.baustein(r["geraet"], hl.WOCHENUHR, r[a])[2] for a in ("ein", "aus"))
            return ein, aus, easy.lies(r["geraet"], OBJ_AUSGAENGE).hex(" ")

        return self._mit_easy(lies)

    def haus(self, geraet, nun=None, nachgang=0):
        """Rohwerte für den Reiter Haus. Liest nur."""
        def lies(easy):
            roh = {
                "q": easy.lies(geraet, OBJ_AUSGAENGE)[0], "s": easy.lies(geraet, OBJ_AUSGAENGE_S)[0],
                "uhr": tuple(easy.lies(geraet, OBJ_UHR)[:5]),
            }
            if geraet == 2:
                zaehler = easy.baustein(2, ZAEHLER, 1)
                roh.update(
                    aussen=struct.unpack_from("<4H", easy.lies(2, OBJ_ANALOG))[3],
                    grenze=struct.unpack_from("<i", zaehler, 8)[0], wind=struct.unpack_from("<i", zaehler, 20)[0],
                    sturm=bool(easy.baustein(2, ZEITRELAIS, 2)[2] & 1),
                )
            if geraet == 5:
                roh["halle"] = struct.unpack_from("<4H", easy.lies(5, OBJ_ANALOG))[1:]
            return roh

        return self._mit_easy(lies)

    def licht(self, schritte):
        """schritte: (Gerät, Merker, an). Liefert danach die Ausgänge der betroffenen Geräte."""
        if not self.schreiben:
            raise hl.KeineAntwort("Nur Überwachung")

        def tue(easy):
            for schritt in schritte:
                self._stelle(easy, licht_telegramm(*schritt))
            time.sleep(0.3)  # der Ausgang folgt erst im nächsten Durchlauf des Geräts
            return self._lies_ausgaenge(easy, {s[0] for s in schritte})

        return self._mit_easy(tue)

    @staticmethod
    def _stelle(easy, telegramm):
        easy.anschluss.reset_input_buffer()
        easy.anschluss.write(telegramm)
        try:
            fehler, _, daten = easy._antwort()
        except hl.KeineAntwort:
            return  # es zählt das Zurücklesen
        if fehler:
            raise hl.GeraeteFehler(daten[0] if daten else fehler)

    @staticmethod
    def _lies_ausgaenge(easy, geraete):
        return {g: {"q": easy.lies(g, OBJ_AUSGAENGE)[0], "s": easy.lies(g, OBJ_AUSGAENGE_S)[0]} for g in geraete}

    def fahre(self, auftraege):
        """auftraege: (Name, 0 = auf, 1 = ab, None = anhalten). Liefert danach die Ausgänge der Geräte.

        Beide Richtungen dürfen nie zugleich an sein. Darum erst anhalten, nachsehen, warten, dann losfahren.
        """
        if not self.schreiben:
            raise hl.KeineAntwort("Nur Überwachung")
        geraete = {ANTRIEB[name][0] for name, _ in auftraege}

        def tue(easy):
            def laeuft(name, roh):
                g, aus = ANTRIEB[name]
                an = ausgaenge(g, roh[g]["q"], roh[g]["s"])
                return [i for i in (0, 1) if an[g, aus[i]]]

            def impuls(name, richtung):
                self._stelle(easy, impuls_telegramm(ANTRIEB[name][0], FAHR_MERKER[name][richtung]))

            def halte(liste):
                """Hält alles an, was nicht in die gewünschte Richtung fährt."""
                angehalten = False
                for _ in range(5):
                    roh = self._lies_ausgaenge(easy, geraete)
                    falsch = [(name, i) for name, r in liste for i in laeuft(name, roh) if i != r]
                    if not falsch:
                        return angehalten
                    angehalten = True
                    for f in falsch:
                        impuls(*f)
                    time.sleep(0.2)
                raise hl.KeineAntwort("Antrieb hält nicht an")

            if halte(auftraege):
                time.sleep(0.7)  # Motor auslaufen lassen, bevor er umkehrt
            for _ in range(2):
                for name, r in auftraege:
                    # Direkt davor nachsehen: Ein zweiter Impuls hielte ihn wieder an, und am Taster kann jemand stehen.
                    if r is not None and not laeuft(name, self._lies_ausgaenge(easy, {ANTRIEB[name][0]})):
                        impuls(name, r)
                time.sleep(0.2)
            roh = self._lies_ausgaenge(easy, geraete)
            beide = [(name, None) for name, _ in auftraege if len(laeuft(name, roh)) == 2]
            if beide:
                halte(beide)
                roh = self._lies_ausgaenge(easy, geraete)
            return roh

        return self._mit_easy(tue)

    def fenster_zu(self):
        """Schließt alle Fenster. Das Gerät nimmt sie der Reihe nach, je Impuls eines."""
        if not self.schreiben:
            raise hl.KeineAntwort("Nur Überwachung")

        def tue(easy):
            for _ in range(len(FENSTER) + 3):
                self._stelle(easy, impuls_telegramm(*FENSTER_ZU))
                time.sleep(0.2)
                roh = self._lies_ausgaenge(easy, {3})
                an = ausgaenge(3, roh[3]["q"], roh[3]["s"])
                if not any(an[g, a] for _, g, a in FENSTER):
                    break
            return roh

        return self._mit_easy(tue)

    def setze(self, raum, art, zeitpunkt):
        """zeitpunkt ist Gerätezeit. Liefert True, wenn das Zurücklesen stimmt."""
        if not self.schreiben:
            return False
        r = RAUM[raum]
        beginn = geraete_wort(zeitpunkt)
        ende = geraete_wort(zeitpunkt + timedelta(minutes=1))

        def tue(easy):
            easy.anschluss.reset_input_buffer()
            easy.anschluss.write(schreib_telegramm(r["geraet"], r[art], beginn, ende))
            try:
                fehler, _, daten = easy._antwort()
            except hl.KeineAntwort:
                pass  # Form der Quittung ist noch nicht erprobt, es zählt das Zurücklesen
            else:
                if fehler:
                    raise hl.GeraeteFehler(daten[0] if daten else fehler)
            gelesen = easy.baustein(r["geraet"], hl.WOCHENUHR, r[art])
            return struct.unpack_from("<HH", gelesen, 8) == (beginn, ende)

        return self._mit_easy(tue)
