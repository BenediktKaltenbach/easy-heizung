import io
import json
import os
import random
import struct
import tempfile
import threading
import types
import unittest
import urllib.error
import urllib.request
from datetime import datetime as D
from datetime import timedelta
from pathlib import Path
from unittest import mock

os.environ["EASY_HAUS"] = "beispielhaus"  # die Tests kennen nur dieses Haus

import anlage as an
import haus as hs
import heizung_lesen as hl
import kalender as ka
import logik as lo
import qr
import server as sv

E = {"vor": 90, "nach": 0, "bruecke": True, "bruecke_min": 60, "raum_vor": {"halle": 120}}


def h(von, bis, raeume=("halle",), **mehr):
    return {"id": von, "titel": "T", "raeume": list(raeume), "von": von, "bis": bis, **mehr}


def bl(*heizzeiten, raum="halle", e=E):
    return lo.bloecke(lo.vorkommen(heizzeiten, D(2026, 12, 20), D(2027, 1, 20)), raum, e)


class Logik(unittest.TestCase):
    halle = an.FESTE_ZEITEN["halle"]

    def test_vorheizen_und_bruecke(self):
        a, b = h("2026-12-30T14:00", "2026-12-30T16:00"), h("2026-12-30T16:45", "2026-12-30T18:00")
        self.assertEqual([(x["a"].hour, x["b"].hour) for x in bl(a, b)], [(12, 18)])
        kurz = {**E, "raum_vor": {"halle": 15}}
        self.assertEqual(len(bl(a, b, e=kurz)), 1)
        self.assertEqual(len(bl(a, {**b, "trennen": True}, e=kurz)), 2)
        self.assertEqual(len(bl(a, b, e={**kurz, "bruecke": False})), 2)

    def test_woechentlich(self):
        v = lo.vorkommen([h("2026-12-02T10:00", "2026-12-02T11:00", woche=True)], D(2026, 12, 28), D(2027, 1, 8))
        self.assertEqual([x["a"].day for x in v], [30, 6])

    def test_woechentlich_mit_enddatum(self):
        def tage(ende):
            x = h("2026-12-02T10:00", "2026-12-02T11:00", woche=True, woche_bis=ende)
            return [v["a"].day for v in lo.vorkommen([x], D(2026, 12, 14), D(2027, 1, 8))]

        self.assertEqual(tage("2026-12-30"), [16, 23, 30])
        self.assertEqual(tage("2026-12-29"), [16, 23])
        self.assertEqual(tage(""), [16, 23, 30, 6])
        self.assertEqual(tage("2026-12-09"), [])

    def test_feste_zeiten_werden_aufgehoben(self):
        # Sonntag 27.12.: Gerät schaltet fest 7:00 ein und 12:00 aus, geheizt werden soll 8 bis 13 Uhr
        plan = bl(h("2026-12-27T10:00", "2026-12-27T13:00"))
        i = lo.impulse(plan, self.halle, D(2026, 12, 27), D(2026, 12, 28))
        self.assertEqual([(t.strftime("%H:%M"), a) for t, a in i],
                         [("07:01", "aus"), ("08:00", "ein"), ("12:01", "ein"), ("13:00", "aus")])
        i = lo.impulse(plan, self.halle, D(2026, 12, 27), D(2026, 12, 28), 35)
        self.assertIn((D(2026, 12, 27, 12, 36), "ein"), i)

    def test_ablauf_einer_woche(self):
        """Minute für Minute: Das Gerät darf höchstens kurz vom Plan abweichen."""
        zufall, start = random.Random(1), D(2026, 12, 27)
        for raum in ("halle", "kurs", "cafe", "atelier", "kueche", "werk"):
            fest = an.FESTE_ZEITEN[raum]
            for nach in (-3458,) if raum == "werk" else (0, 35, -24):
                zeiten = []
                for tag in range(7):
                    a = start + tag * lo.TAG + zufall.randrange(8 * 60, 18 * 60) * lo.MINUTE
                    zeiten.append(h(lo.text(a), lo.text(a + zufall.randrange(30, 240) * lo.MINUTE), [raum]))
                plan = bl(*zeiten, raum=raum)
                impulse = {a: set(lo.feste_impulse(fest, a, start - lo.TAG, start + 8 * lo.TAG, nach)) for a in ("ein", "aus")}
                z, heizt, t, falsch, laengste = {"an": False, "ein": None, "aus": None}, False, start, 0, 0
                while t < start + 7 * lo.TAG:
                    z = lo.naechster_schritt(z, plan, fest, t, nach)
                    if t in impulse["aus"] or t == z["aus"]:
                        heizt = False
                    if t in impulse["ein"] or t == z["ein"]:
                        heizt = True
                    falsch = 0 if heizt == lo.aktiv(plan, t) else falsch + 1
                    laengste = max(laengste, falsch)
                    t += lo.MINUTE
                self.assertLessEqual(laengste, 4, (raum, nach))

    def test_uhr_um_tage_falsch(self):
        # Samstag 20:02 echt, im Gerät schon Dienstag 5:40. Dessen Donnerstag 17:00 ist also echt
        # Dienstag 7:22 und dessen Sonntag 7:00 echt Donnerstag 21:22.
        t = lo.feste_impulse(self.halle, "ein", D(2026, 12, 26), D(2027, 1, 2), -3458)
        self.assertEqual(t, [D(2026, 12, 29, 7, 22), D(2026, 12, 31, 21, 22)])

    def test_start_mitten_in_fester_zeit(self):
        t = D(2026, 12, 27, 9)
        z = lo.naechster_schritt({"an": False, "ein": None, "aus": None}, [], self.halle, t)
        self.assertEqual((z["an"], z["aus"]), (True, D(2026, 12, 27, 9, 2)))

    def test_sofort_heizen_und_loeschen(self):
        leer, t = {"ein": [], "aus": []}, D(2026, 12, 26, 17, 0, 10)
        plan = bl(h("2026-12-26T17:00", "2026-12-26T19:00"))
        z = lo.naechster_schritt({"an": False, "ein": None, "aus": None}, plan, leer, t)
        self.assertEqual(z["ein"], D(2026, 12, 26, 17, 2))
        z = lo.naechster_schritt(z, plan, leer, t + timedelta(minutes=5))
        self.assertTrue(z["an"])
        z = lo.naechster_schritt(z, [], leer, t + timedelta(minutes=10))
        self.assertEqual(z["aus"], D(2026, 12, 26, 17, 12))

    def test_raum_erkennen(self):
        k = {"regeln": [{"text": "Spiel", "raeume": ["werk"]}]}
        self.assertEqual(lo.erkenne("Probe", "Haus Große Halle", k), ("klar", ["halle"]))
        self.assertEqual(lo.erkenne("Essen", "Teeküche", k), ("klar", ["tee"]))
        self.assertEqual(lo.erkenne("Treffen", "Obergeschoss", k), ("unklar", []))
        self.assertEqual(lo.erkenne("Spielgruppe", "Obergeschoss", k), ("klar", ["werk"]))

    def test_regel_und_raumname(self):
        k = {"regeln": [{"text": "Turmzimmer", "raeume": ["atelier"]}, {"text": "Fest Haus", "raeume": ["halle"]}, {"text": "Kochen", "raeume": ["tee"]}, {"text": "", "raeume": ["halle"]}]}
        stand, raeume = lo.erkenne("Workshop", "Kursraum (+ Café und Turmzimmer für Kleingruppen)", k)
        self.assertEqual((stand, sorted(raeume)), ("klar", ["atelier", "cafe", "kurs"]))
        self.assertEqual(lo.erkenne("Yoga", "Turmzimmer", k), ("klar", ["atelier"]))
        self.assertEqual(lo.erkenne("Fest", "Haus", k), ("klar", ["halle"]))
        self.assertEqual(lo.erkenne("Themenwoche", "Mo + Mi Haus Halle", k), ("klar", ["halle"]))
        for titel, ort in (("Fest", ""), ("Fest nur Nachbarort", ""), ("Reinigung Haus", "Frau G.")):
            self.assertEqual(lo.erkenne(titel, ort, k), ("unklar", []))
        # Eine gemerkte Regel mit dem ganzen Titel gilt allein.
        self.assertEqual(lo.erkenne("Kochen", "Küche", k), ("klar", ["tee"]))


class FalscherAnschluss:
    """Antwortet wie ein Gerät und merkt sich, was geschrieben wurde."""

    def __init__(self):
        self.gesendet, self.uhr, self.puffer = [], b"\0" * 8 + b"\xff" * 16, b""

    def reset_input_buffer(self):
        self.puffer = b""

    def write(self, t):
        self.gesendet.append(t)
        daten = b""
        if t[2] >> 5 == 1:
            self.uhr = self.uhr[:8] + t[9:13] + self.uhr[12:]
        elif t[4] == hl.OBJ_GERAETETYP:
            daten = b"\x00\x41"
        elif t[4] == hl.OBJ_BAUSTEIN and t[6] == hl.SKALIERUNG:
            daten = struct.pack("<8i", 1, 0, 0xDE, 0, 0, 1023, 50, 10)
        else:
            daten = self.uhr
        rumpf = bytes((len(daten) + 4, 0, 0)) + daten
        self.puffer = b"e" + rumpf + struct.pack("<H", hl.crc16(rumpf))

    def read(self, n):
        a, self.puffer = self.puffer[:n], self.puffer[n:]
        return a


class Geraet(unittest.TestCase):
    def easy(self, schreiben):
        a = an.EasyAnlage("COM0", schreiben)
        a.easy = hl.Easy(FalscherAnschluss())
        return a

    def test_schreiben_und_zuruecklesen(self):
        a = self.easy(True)
        self.assertTrue(a.setze("halle", "ein", D(2026, 12, 27, 11, 31)))
        self.assertEqual(a.easy.anschluss.gesendet[0][:13].hex(" "), "45 0d 25 00 10 0b 1c 01 02 df 02 e0 02")

    def test_lesen_schreibt_nie(self):
        a = self.easy(False)
        self.assertFalse(a.setze("halle", "ein", D(2026, 12, 27, 11, 31)))
        self.assertEqual(a.easy.anschluss.gesendet, [])

    def test_feste_uhren_sind_gesperrt(self):
        for uhr in range(1, 11):
            self.assertRaises(ValueError, an.schreib_telegramm, 5, uhr, 0, 0)

    def test_temperatur(self):
        self.assertAlmostEqual(self.easy(False).temperatur("musik"), 10.85, 2)


class QrCode(unittest.TestCase):
    def test_lesbar(self):
        try:
            import cv2
            import numpy
        except ImportError:
            self.skipTest("cv2 fehlt")
        leser = cv2.QRCodeDetector()
        for laenge in (14, 26, 42, 43, 62, 84, 106):
            soll = ("http://192.168.0.10:8080/easy-heizung.apk" + "abcdefghij" * 8)[:laenge]
            bild = numpy.pad((1 - numpy.array(qr.matrix(soll), dtype=numpy.uint8)) * 255, 4, constant_values=255)
            bild = bild.repeat(8, 0).repeat(8, 1)
            self.assertEqual(leser.detectAndDecode(bild)[0], soll, laenge)


class Absenkung(unittest.TestCase):
    def test_nur_der_eine_wert(self):
        import absenkung as ab

        geraet = {6: [398, 0, 0, 1023, 50, 19], 7: [0, 0, 396, 65535, 451, 396]}
        gesendet = []

        class Easy:
            anschluss = types.SimpleNamespace(reset_input_buffer=lambda: None)

            def baustein(self, g, art, nr):
                return bytes(8) + struct.pack("<6i", *geraet[nr])

            def _antwort(self):
                t = gesendet[-1]
                self_index, eins, feld, wert = struct.unpack_from("<HBBi", t, 5)
                assert (t[2], t[4], self_index, eins, feld) == (1 << 5 | 4, 0x10, 0x2907, 1, 4)
                assert len(t) == t[1] + 2 and hl.crc16(t[1:-2]) == struct.unpack("<H", t[-2:])[0]
                geraet[7][2] = geraet[7][5] = wert
                return 0, 0, b""

        Easy.anschluss.write = gesendet.append
        ab.time = types.SimpleNamespace(sleep=lambda s: None)
        self.assertEqual(ab.stelle(Easy(), "cafe", 17, lambda *t: None), (0, 0, 348, 65535, 451, 348))
        self.assertEqual(len(gesendet), 1)
        self.assertEqual(ab.abgesenkt(Easy(), "cafe"), 17.0)
        for grad in [g / 2 for g in range(24, 41)]:  # jeder erlaubte Wert kommt genau an
            ab.stelle(Easy(), "cafe", grad, lambda *t: None)
            self.assertAlmostEqual(ab.abgesenkt(Easy(), "cafe"), grad, delta=0.05)
        self.assertRaises(ValueError, ab.stelle, Easy(), "cafe", 11, lambda *t: None)
        self.assertRaises(ValueError, ab.stelle, Easy(), "cafe", 25, lambda *t: None)
        self.assertRaises(ValueError, ab.telegramm, 4, 2, 348)


class PlanGeraet:
    """Spielt die Geräte 1 bis 3 nach dem Schaltplan nach: Merker als Impuls, Ausgänge mit Setzen/Rücksetzen."""

    def __init__(self, an_=(), verliert=()):
        self.an, self.anschluss, self.sturm = set(an_), self, False
        self.verliert, self.impulse, self.beide = set(verliert), [], False

    def reset_input_buffer(self):
        pass

    def write(self, t):
        g, m = t[2] & 31, t[5] + t[6] * 256 + 1
        self.impulse.append((g, m))
        if len(self.impulse) - 1 in self.verliert:
            return
        for name, geraet, auf, ab, _ in hs.ANTRIEBE:
            for merker, aus in zip(hs.FAHR_MERKER[name], (auf, ab)):
                if (geraet, merker) == (g, m):
                    if (g, aus) in self.an:
                        self.an.remove((g, aus))
                    elif not (self.sturm and aus == ab and name in hs.JALOUSIEN):
                        self.an.add((g, aus))
            self.beide |= {(geraet, auf), (geraet, ab)} <= self.an
        if (g, m) == hs.FENSTER_ZU:  # jedes Fenster wartet auf das davor
            vorher = set(self.an)
            for davor, aus in zip((None, "S2", "S3", "S4", "S5", "S6"), ("S2", "S3", "S4", "S5", "S6", "S7")):
                if (3, davor) not in vorher:
                    self.an.discard((3, aus))

    def _antwort(self):
        return 0, 0, b""

    def lies(self, g, objekt):
        art = {an.OBJ_AUSGAENGE: "Q", an.OBJ_AUSGAENGE_S: "S"}[objekt]
        return bytes([sum(1 << i for i in range(8) if (g, f"{art}{i + 1}") in self.an)])


class Antriebe(unittest.TestCase):
    def setUp(self):
        self.schlaf, an.time.sleep = an.time.sleep, lambda s: None

    def tearDown(self):
        an.time.sleep = self.schlaf

    def fahre(self, geraet, *auftraege):
        a = an.EasyAnlage("x", schreiben=True)
        a._mit_easy = lambda f: f(geraet)
        return a.fahre(list(auftraege))

    def test_einzeln(self):
        for name, g, auf, ab, _ in hs.ANTRIEBE:
            e = PlanGeraet()
            for richtung, soll in ((0, {(g, auf)}), (0, {(g, auf)}), (1, {(g, ab)}), (0, {(g, auf)}), (None, set()), (None, set()), (1, {(g, ab)}), (None, set())):
                self.fahre(e, (name, richtung))
                self.assertEqual((e.an, e.beide), (soll, False), (name, richtung))

    def test_alle_und_verlorene_impulse(self):
        alle = [n for n in hs.JALOUSIEN]
        for verliert in ((), (0,), (3, 4), (9, 12)):
            e = PlanGeraet({(2, "Q2"), (2, "S1"), (3, "Q2")}, verliert)
            self.fahre(e, *((n, 0) for n in alle))
            self.assertEqual(e.an, {(g, auf) for n, g, auf, _, _ in hs.ANTRIEBE if n in alle})
            self.assertFalse(e.beide)
            self.fahre(e, *((n, None) for n in alle))
            self.assertEqual(e.an, set())

    def test_sturm_und_stoerung(self):
        e = PlanGeraet()
        e.sturm = True
        self.fahre(e, ("Jalousie 1", 1))
        self.assertEqual(e.an, set())
        e = PlanGeraet({(1, "S7"), (1, "S8")})  # beide an: wird aufgelöst
        self.fahre(e, ("Vorhang", 0))
        self.assertEqual(e.an, {(1, "S7")})
        e = PlanGeraet({(2, "Q1")}, range(99))  # hält nicht an: dann auf keinen Fall die Gegenrichtung
        with self.assertRaises(hl.KeineAntwort):
            self.fahre(e, ("Jalousie 1", 1))
        self.assertEqual(set(e.impulse), {(2, 2)})
        with self.assertRaises(hl.KeineAntwort):
            an.EasyAnlage("x").fahre([("Leinwand", 0)])
        with self.assertRaises(hl.KeineAntwort):
            an.EasyAnlage("x").fenster_zu()

    def test_fenster_zu(self):
        for offen in (("S2", "S3", "S4", "S5", "S6", "S7"), ("S5",), ()):
            e = PlanGeraet({(3, s) for s in offen} | {(3, "Q7")})
            a = an.EasyAnlage("x", schreiben=True)
            a._mit_easy = lambda f, e=e: f(e)
            a.fenster_zu()
            self.assertEqual(e.an, {(3, "Q7")})
            self.assertGreaterEqual(len(e.impulse), 1)


class Haus(unittest.TestCase):
    def test_belegung(self):
        alle = [(g, a) for _, teile in hs.LICHT for _, g, a, _ in teile] + [(g, a) for _, g, a in hs.FENSTER]
        alle += [(g, a) for _, g, auf, ab, _ in hs.ANTRIEBE for a in (auf, ab)] + list(hs.VENTILE.values())
        alle += [hs.PUMPE, hs.ABZUG, hs.NOTRUF, *hs.SONSTIGE]
        self.assertEqual(len(alle), len(set(alle)))  # kein Ausgang doppelt
        self.assertEqual([(a[2], a[3]) for a in hs.ANTRIEBE[:8]],
                         [("Q1", "Q2"), ("Q3", "Q4"), ("Q5", "Q6"), ("Q7", "Q8"), ("S1", "S2"), ("S3", "S4"), ("S5", "S6"), ("S7", "S8")])

    def test_zustand(self):
        h, t = hs.Haus(), D(2026, 12, 27, 23, 10)
        self.assertTrue(h.melde(1, t, {"q": 0x08, "s": 0}))
        h.melde(2, t, {"q": 0, "s": 0, "aussen": 587, "wind": 270, "grenze": 540, "sturm": False})
        h.melde(4, t, {"q": 0, "s": 0})
        s = h.stand({})
        dose = s["licht"][-1]["teile"][-1]
        self.assertEqual((dose["name"], dose["an"], dose["seit"]), ("Nr. 2 (Uhr)", True, None))
        self.assertEqual((s["aussen"], s["wind"]), (7.4, 50))
        self.assertEqual(h.warnungen(t), [])
        t += lo.MINUTE
        h.melde(2, t, {"q": 0x02, "s": 0, "aussen": 587, "wind": 0, "grenze": 540, "sturm": True})
        h.melde(4, t, {"q": 0x04, "s": 0x20})
        self.assertFalse(h.melde(1, t, {"q": 0x08, "s": 0}))
        self.assertEqual(h.stand({})["antriebe"][0], {"name": "Jalousie 1", "worte": ("hoch", "runter"), "faehrt": "runter", "zuletzt": "runter", "zeit": "2026-12-27T23:11"})
        self.assertEqual(h.warnungen(t), ["Notruf im WC um 23:11 Uhr", "Licht noch an: Flur"])
        # Neustart: der Zustand bleibt, ein stummes Gerät ist unbekannt
        h = hs.Haus(h.speicherbar())
        h.melde(4, t, {"q": 0x04, "s": 0})
        h.melde(2, t, None)
        s = h.stand({})
        self.assertEqual(next(x["seit"] for x in s["licht"][4]["teile"] if x["name"] == "Flur"), "2026-12-27T23:11")
        self.assertEqual((s["antriebe"][0]["faehrt"], s["antriebe"][0]["zuletzt"]), (None, "runter"))

    def test_licht_telegramm(self):
        # So sehen die Telegramme auf dem Kabel aus
        self.assertEqual(an.licht_telegramm(5, 1, True).hex(" "), "45 08 25 00 04 00 00 01 4e 05")
        self.assertEqual(an.licht_telegramm(5, 1, False).hex(" "), "45 08 25 00 04 00 00 00 8f c5")
        merker = [(g, m) for _, teile in hs.LICHT for _, g, _, m in teile if m]
        self.assertEqual((len(merker), len(set(merker))), (14, 14))
        # Heizung (M19-M22, M39-M42), Leinwand und Vorhang (Gerät 1, M13-M16 und M25-M28) sind gesperrt
        for g, m in ((5, 39), (4, 19), (1, 25), (1, 14), (2, 1), (6, 1), (7, 19), (7, 32), (8, 2), (8, 20), (8, 31)):
            with self.assertRaises(ValueError):
                an.licht_telegramm(g, m, True)
        # Antriebe: nur die Merker aus dem Schaltplan, nie der Sturmimpuls (2, 1) oder die Heizung
        for g, m in ((2, 1), (2, 18), (2, 21), (3, 9), (3, 30), (5, 39), (4, 11), (1, 9)):
            with self.assertRaises(ValueError):
                an.impuls_telegramm(g, m)
        self.assertEqual(an.impuls_telegramm(2, 2).hex(" ")[:23], "45 08 22 00 04 01 00 01")
        self.assertEqual(len(hs.IMPULS_MERKER), 23)
        self.assertTrue(set(hs.BLEIBT_AN) | hs.NICHT_BEI_ALLE <= set(merker))

    def test_zwei_regler(self):
        # Gerät 8: Die App-Uhren 13/14 gehören zum ersten Regler, 11/12 zum zweiten
        k, n = lo.RAUM["tee"], lo.RAUM["musik"]
        self.assertEqual((k["ein"], k["aus"], k["fuehler"], k["fest"], hs.VENTILE["tee"]), (13, 14, 2, ((1, 3), (2, 4)), (8, "Q5")))
        self.assertEqual((n["ein"], n["aus"], n["fuehler"], n["fest"], hs.VENTILE["musik"]), (11, 12, 6, ((5, 7), (6, 8)), (8, "Q6")))
        for r in lo.RAEUME:  # überall sonst gehört die erste App-Uhr zum ersten Regler
            if r["geraet"] != 8:
                self.assertEqual((r["ein"], r["fuehler"]) in ((11, 2), (13, 6)), True)
        h = hs.Haus()
        h.melde(7, D(2026, 12, 28, 9, 0), {"q": 0x04, "s": 0x20})
        an_ = [(g["gruppe"], t["name"]) for g in h.stand({})["licht"] for t in g["teile"] if t["an"]]
        self.assertEqual(an_, [("Leseraum", "Decke")])

    def test_nur_anzeige(self):
        h = hs.Haus()
        h.melde(6, D(2026, 12, 30, 21, 0), {"q": 0x62, "s": 0})  # Licht Abstellraum, Ventil, Lämpchen
        s = h.stand({"atelier": "Atelier"})
        self.assertEqual((s["ventile"], s["unbekannt"]), (["Atelier"], []))
        teile = next(g["teile"] for g in s["licht"] if g["gruppe"] == "Atelier")
        self.assertEqual([(t["name"], t["an"], t["nur"]) for t in teile], [("Nische", False, True), ("Lager", True, True)])
        self.assertFalse(any(g == 6 or not m for g, m in hs.LICHT_MERKER))  # nie schaltbar
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as ordner:
            z = sv.Zentrale("demo", an.DemoAnlage(), Path(ordner))
            for d in ({"an": True}, {"an": True, "name": "Nische"}):
                self.assertRaises(sv.Fehler, z.licht, {"gruppe": "Atelier", **d})
            z.db.close()

    def test_uhrvergleich(self):
        for soll in (25.2, -28.6, -3458.3):
            u, t = hs.Uhrvergleich(), D(2026, 12, 27, 8, 26, 3)
            self.assertIsNone(u.nachgang(6))
            for i in range(9):
                g = t - timedelta(minutes=soll) - (7 * 1000 * lo.TAG if soll < -1000 else 0 * lo.TAG)
                u.melde(6, t, (g.hour, g.minute, g.day, g.month, g.year - 2000))
                t += timedelta(seconds=10)
            self.assertAlmostEqual(u.nachgang(6), soll, delta=0.2)


def ics(*eintraege):
    """Kalender, wie Outlook ihn liefert."""
    zone = "BEGIN:VTIMEZONE\nTZID:W. Europe Standard Time\nBEGIN:STANDARD\nDTSTART:16010101T030000\nRRULE:FREQ=YEARLY;BYDAY=-1SU;BYMONTH=10\nEND:STANDARD\nEND:VTIMEZONE\n"
    teile = "".join(f"BEGIN:VEVENT\n{e.strip()}\nBEGIN:VALARM\nTRIGGER:-PT15M\nDURATION:PT1M\nSUMMARY:Erinnerung\nEND:VALARM\nEND:VEVENT\n" for e in eintraege)
    return f"BEGIN:VCALENDAR\nMETHOD:PUBLISH\n{zone}{teile}END:VCALENDAR\n".replace("\n", "\r\n")


def termin(uid, von, bis, titel="Chor", ort="Halle", mehr=""):
    f = "DTSTART;TZID=W. Europe Standard Time:{:%Y%m%dT%H%M%S}\nDTEND;TZID=W. Europe Standard Time:{:%Y%m%dT%H%M%S}"
    return f"UID:{uid}\nSUMMARY;LANGUAGE=de-de:{titel}\nLOCATION:{ort}\n{f.format(von, bis)}\n{mehr}"


class Kalender(unittest.TestCase):
    A, B = D(2027, 1, 1), D(2027, 5, 1)

    def lies(self, *eintraege, von=None, bis=None):
        return ka.termine(ics(*eintraege), "q", von or self.A, bis or self.B)[0]

    def zeiten(self, *eintraege, **k):
        return [t["von"] for t in self.lies(*eintraege, **k)]

    def test_texte_und_zeitzonen(self):
        t = self.lies("UID:1\nSUMMARY:Seminar\\, Teil 1\\; für\n  alle\nLOCATION:Musterhaus\\nHalle\nDTSTART:20270110T170000Z\nDTEND:20270110T183000Z")
        self.assertEqual([(x["titel"], x["ort"], x["von"], x["bis"]) for x in t],
                         [("Seminar, Teil 1; für alle", "Musterhaus Halle", "2027-01-10T18:00", "2027-01-10T19:30")])
        self.assertEqual(self.zeiten("UID:1\nDTSTART:20270410T170000Z\nDURATION:PT2H"), ["2027-04-10T19:00"])  # Sommerzeit
        self.assertEqual(self.zeiten('UID:1\nDTSTART;TZID="GMT Standard Time":20270110T170000\nDURATION:PT2H'), ["2027-01-10T18:00"])
        self.assertEqual(self.zeiten("UID:1\nDTSTART;TZID=Customized Time Zone:20270110T170000\nDURATION:PT2H"), ["2027-01-10T17:00"])

    def test_was_wegfaellt(self):
        a, b = D(2027, 1, 5, 19), D(2027, 1, 5, 21)
        self.assertEqual(self.lies(
            "UID:1\nSUMMARY:Ferien\nDTSTART;VALUE=DATE:20270105\nDTEND;VALUE=DATE:20270106",
            termin("2", a, b, mehr="STATUS:CANCELLED"), termin("3", a, b, "Abgesagt: Chor"),
            termin("4", a, a), termin("5", a, a + 3 * lo.TAG), termin("6", D(2026, 1, 1, 8), D(2026, 1, 1, 9)),
            "UID:7\nDTSTART:kaputt\nDTEND:kaputt"), [])
        self.assertEqual(len(self.lies("UID:7\nDTSTART:kaputt", termin("8", a, b))), 1)

    def test_serie_mit_ausnahmen(self):
        a = D(2026, 9, 1, 19, 30)  # Dienstag
        serie = termin("s", a, a + timedelta(hours=1.5), mehr="RRULE:FREQ=WEEKLY;UNTIL=20270209T183000Z;INTERVAL=1;BYDAY=TU;WKST=MO\nEXDATE;TZID=W. Europe Standard Time:20270105T193000,20270112T193000")
        verlegt = termin("s", D(2027, 1, 20, 18), D(2027, 1, 20, 19), "Chor verlegt", mehr="RECURRENCE-ID;TZID=W. Europe Standard Time:20270119T193000")
        abgesagt = termin("s", D(2027, 1, 26, 19, 30), D(2027, 1, 26, 21), mehr="STATUS:CANCELLED\nRECURRENCE-ID:20270126T183000Z")
        self.assertEqual(self.zeiten(serie, verlegt, abgesagt), ["2027-01-20T18:00", "2027-02-02T19:30", "2027-02-09T19:30"])
        # Die Kennung eines verlegten Termins bleibt dieselbe
        vorher = {t["von"]: t["id"] for t in self.lies(serie)}["2027-01-19T19:30"]
        self.assertEqual(self.lies(serie, verlegt)[0]["id"], vorher)

    def test_regeln(self):
        def z(start, regel, **k):
            return [t[5:10] for t in self.zeiten(termin("r", start, start + timedelta(hours=1), mehr="RRULE:" + regel), **k)]
        self.assertEqual(z(D(2027, 1, 1, 9), "FREQ=DAILY;INTERVAL=2;COUNT=4"), ["01-01", "01-03", "01-05", "01-07"])
        self.assertEqual(z(D(2027, 1, 1, 9), "FREQ=WEEKLY;COUNT=4;BYDAY=MO,WE,FR"), ["01-01", "01-04", "01-06", "01-08"])
        self.assertEqual(z(D(2026, 12, 21, 9), "FREQ=WEEKLY;INTERVAL=2;BYDAY=MO,SU;WKST=MO", bis=D(2027, 1, 20)), ["01-04", "01-10", "01-18"])
        self.assertEqual(z(D(2026, 12, 1, 9), "FREQ=MONTHLY;BYDAY=1TU"), ["01-05", "02-02", "03-02", "04-06"])
        self.assertEqual(z(D(2026, 1, 30, 9), "FREQ=MONTHLY;BYDAY=-1FR"), ["01-29", "02-26", "03-26", "04-30"])
        self.assertEqual(z(D(2026, 1, 1, 9), "FREQ=MONTHLY;BYDAY=MO,TU,WE,TH,FR,SA,SU;BYSETPOS=-1"), ["01-31", "02-28", "03-31", "04-30"])
        self.assertEqual(z(D(2026, 12, 31, 9), "FREQ=MONTHLY;BYMONTHDAY=31"), ["01-31", "03-31"])
        self.assertEqual(z(D(2020, 2, 1, 9), "FREQ=YEARLY;BYMONTH=2;BYDAY=2SU"), ["02-14"])
        self.assertEqual(z(D(2027, 2, 28, 9), "FREQ=YEARLY;BYMONTH=2;BYMONTHDAY=30"), [])  # läuft nicht ewig
        self.assertEqual(self.zeiten(termin("r", D(2027, 3, 27, 9), D(2027, 3, 27, 10), mehr="RRULE:FREQ=DAILY;COUNT=2")), ["2027-03-27T09:00", "2027-03-28T09:00"])

    def test_adresse(self):
        self.assertEqual(ka.adresse_pruefen(" webcal://a.example/x.ics "), "https://a.example/x.ics")
        self.assertEqual(ka.adresse_pruefen("https://outlook.office365.com/owa/calendar/a@b.de/c/calendar.html"), "https://outlook.office365.com/owa/calendar/a@b.de/c/calendar.ics")
        for falsch in ("", "http://a.example/x.ics", "file:///etc/passwd", "https://", "https://localhost/x", "kein link", "https://a.example/x y"):
            self.assertRaises(ka.KalenderFehler, ka.adresse_pruefen, falsch)

    def test_abruf_meldungen(self):
        class Antwort(io.BytesIO):
            pass
        geheim = "https://a.example/geheim.ics"
        def fehler(code):
            return urllib.error.HTTPError(geheim, code, "x", {}, None)
        with mock.patch("urllib.request.urlopen") as auf:
            auf.return_value = Antwort(ics(termin("1", D(2027, 1, 5, 19), D(2027, 1, 5, 20))).encode())
            self.assertIn("VCALENDAR", ka.abrufen(geheim))
            for was, wort in ((fehler(404), "ungültig"), (fehler(500), "500"), (OSError(geheim), "nicht erreichbar"),
                              (Antwort(b"<html>"), "kein Kalender"), (Antwort(b"BEGIN:VCALENDAR\nBEGIN:VEVENT"), "unvollständig")):
                auf.side_effect = [was]
                with self.assertRaises(ka.KalenderFehler) as f:
                    ka.abrufen(geheim)
                self.assertIn(wort, str(f.exception))
                self.assertNotIn("geheim", str(f.exception))


class Server(unittest.TestCase):
    def setUp(self):
        self.ordner = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.z = sv.Zentrale("demo", an.DemoAnlage(), Path(self.ordner.name))

    def tearDown(self):
        self.z.db.close()
        self.ordner.cleanup()

    def test_kein_vorheizen_vor_dem_eintragen(self):
        z, t, alt = self.z, D(2027, 3, 3, 14, 0), sv.jetzt
        plan = lambda r: [(x["a"], x["b"]) for x in z.plan(r, D(2027, 3, 3), D(2027, 3, 4))]
        n = {"id": "x", "titel": "Jetzt", "raeume": ["halle"], "von": "2027-03-03T14:00", "bis": "2027-03-03T16:00"}
        z.lege("heizzeiten", [])
        try:
            sv.jetzt = lambda: t
            z.speichern(n)
            self.assertEqual(plan("halle"), [(t, D(2027, 3, 3, 16))])
            # Ende ändern und Raum dazu, während es läuft
            t = D(2027, 3, 3, 15, 0)
            z.speichern({**n, "raeume": ["halle", "cafe"], "bis": "2027-03-03T17:00"})
            self.assertEqual(plan("halle"), [(D(2027, 3, 3, 14), D(2027, 3, 3, 17))])
            self.assertEqual(plan("cafe"), [(t, D(2027, 3, 3, 17))])
            # Kurz vorher eingetragen: Vorheizen ab dem Eintragen; die Pause davor wird nicht nachträglich gefüllt
            t = D(2027, 3, 3, 17, 30)
            z.speichern({**n, "id": "y", "von": "2027-03-03T18:00", "bis": "2027-03-03T19:00"})
            self.assertEqual(plan("halle")[1:], [(t, D(2027, 3, 3, 19))])
            # Rechtzeitig eingetragen: volles Vorheizen
            t = D(2027, 3, 3, 8, 0)
            z.lege("heizzeiten", [])
            z.speichern(n)
            self.assertEqual(plan("halle"), [(D(2027, 3, 3, 12), D(2027, 3, 3, 16))])
        finally:
            sv.jetzt = alt

    def test_vorschlag_uebernehmen_und_merken(self):
        v = next(v for v in self.z.vorschlaege(sv.jetzt()) if v["titel"] == "Spielgruppe")
        self.assertFalse(v["klar"])
        self.assertRaises(sv.Fehler, self.z.uebernehmen, {"id": v["id"], "raeume": []})
        self.z.uebernehmen({"id": v["id"], "raeume": ["lese"], "merken": True})
        self.assertIn(v["id"], [h["id"] for h in self.z.heizzeiten()])
        self.assertNotIn(v["id"], [x["id"] for x in self.z.vorschlaege(sv.jetzt())])
        self.assertEqual(self.z.einstellungen()["kalender"]["regeln"], [{"text": "Spielgruppe", "raeume": ["lese"]}])

    def test_kalender_abruf(self):
        z, link = self.z, "https://a.example/geheim/calendar.ics"
        tag = sv.jetzt().replace(hour=0, minute=0, second=0, microsecond=0) + 2 * lo.TAG
        a, b, std = tag + timedelta(hours=18), tag + timedelta(hours=20), timedelta(hours=1)

        def hole(*eintraege):
            def lies(adresse):
                self.assertEqual(adresse, link)
                return ics(*eintraege)
            z.kalender_abrufen(link, lies)

        def kaputt(_):
            raise ka.KalenderFehler("weg")

        def vorschlaege():
            return {v["titel"]: v for v in z.vorschlaege(sv.jetzt())}

        def heizt():
            return sorted((h["titel"], h["von"]) for h in z.heizzeiten() if h.get("kal"))

        self.assertRaises(sv.Fehler, z.kalender_jetzt)
        self.assertRaises(sv.Fehler, z.einstellen, {"kalender": {"adresse": "http://a.example"}})
        self.assertIn("Chorprobe", vorschlaege())  # Beispiele
        z.einstellen({"kalender": {"adresse": link}})
        self.assertEqual(vorschlaege(), {})
        self.assertTrue(z.stand()["kalender"]["laeuft"])
        hole(termin("1", a, b), termin("2", a, b, "Treff", "irgendwo"), termin("3", a + 20 * lo.TAG, b + 20 * lo.TAG, "Später"))
        s = z.stand()
        self.assertNotIn("geheim", json.dumps([s, z.paket()]))
        self.assertEqual((s["kalender"]["verbunden"], s["kalender"]["laeuft"], s["kalender"]["fehler"]), ("a.example", False, None))
        self.assertEqual({t: (v["klar"], v["raeume"]) for t, v in vorschlaege().items()}, {"Chor": (True, ["halle"]), "Treff": (False, [])})
        for t in ("Chor", "Treff"):
            z.uebernehmen({"id": vorschlaege()[t]["id"], "raeume": ["cafe"]})
        self.assertEqual(vorschlaege(), {})
        # Verschoben: die Heizzeit geht mit, der gewählte Raum bleibt
        hole(termin("1", a + std, b + std), termin("2", a, b, "Treff"))
        self.assertEqual(heizt(), [("Chor", lo.text(a + std)), ("Treff", lo.text(a))])
        self.assertTrue(all(h["raeume"] == ["cafe"] for h in z.heizzeiten() if h.get("kal")))
        # Störung oder leerer Kalender ändern nichts
        z.kalender_abrufen(link, kaputt)
        self.assertEqual(z.stand()["kalender"]["fehler"], "weg")
        hole()
        self.assertEqual(len(heizt()), 2)
        # Neue Kennung beim selben Termin: nichts doppelt
        hole(termin("1neu", a + std, b + std), termin("2", a, b, "Treff"))
        self.assertEqual((len(heizt()), vorschlaege()), (2, {}))
        # Von Hand geänderte Zeit bleibt, geänderter Raum folgt weiter
        chor, treff = sorted((h for h in z.heizzeiten() if h.get("kal")), key=lambda h: h["titel"])
        z.speichern({**chor, "raeume": ["halle"]})
        z.speichern({**treff, "von": lo.text(a - std)})
        self.assertEqual(len(heizt()), 1)
        # Gelöscht: Heizzeit weg; taucht er wieder auf, kommt er als Vorschlag
        anderer = termin("9", a + lo.TAG, b + lo.TAG, "Anderer")
        hole(anderer)
        self.assertEqual(heizt(), [])
        self.assertIn(treff["id"], [h["id"] for h in z.heizzeiten()])
        hole(anderer, termin("1neu", a, b))
        self.assertEqual(set(vorschlaege()), {"Chor", "Anderer"})
        z.einstellen({"kalender": {"auto": True}})
        z.schalten(sv.jetzt())
        self.assertEqual(len(heizt()), 2)
        # Nach einem Neustart sind die Termine noch da
        self.assertEqual(sv.Zentrale("demo", an.DemoAnlage(), Path(self.ordner.name)).kal["termine"], z.kal["termine"])
        z.einstellen({"kalender": {"adresse": ""}})
        self.assertEqual((z.stand()["kalender"], len(heizt())), ({"verbunden": ""}, 2))
        hole(termin("1neu", a, b))  # Antwort kommt erst nach dem Trennen
        self.assertEqual(z.kal, {})

    def test_automatik(self):
        self.z.einstellen({"kalender": {"auto": True}})
        self.z.schalten(sv.jetzt())
        self.assertFalse([v for v in self.z.vorschlaege(sv.jetzt()) if v["klar"]])

    def test_verlauf_und_stand(self):
        s = self.z.stand()
        self.assertEqual(len(s["raeume"]), 9)
        self.assertTrue(all(r["temp"] for r in s["raeume"]))
        v = self.z.verlauf("halle", 168)
        self.assertGreater(len(v["punkte"]), 100)
        konzert = next(x for x in v["zeiten"] if "Konzert" in x["titel"])
        self.assertTrue(19 < konzert["schnitt"] < 23)
        self.assertFalse(any(x["fest"] for x in v["zeiten"]))

    def test_platzhalter_liegt_in_geraetezeit_weit_voraus(self):
        gesetzt = []
        self.z.anlage.setze = lambda raum, art, ziel: gesetzt.append((raum, ziel)) or True
        self.z.lege("heizzeiten", [])
        self.z.fest = {r: {"ein": [], "aus": []} for r in lo.RAUM}
        self.z.lege("schaltung", {r: {"an": False, "seit": None, "ein": "2026-12-20T10:00", "aus": "2026-12-20T12:00"} for r in lo.RAUM})
        nun = D(2026, 12, 26, 20, 2)
        self.z.schalten(nun)
        self.assertEqual(len(gesetzt), 18)
        for raum, ziel in gesetzt:
            im_geraet = nun - self.z.nachgang(raum, self.z.einstellungen()) * lo.MINUTE
            self.assertGreaterEqual((ziel - im_geraet) % (7 * lo.TAG), 5 * lo.TAG, raum)

    def test_nur_freigegebene_raeume_schalten(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as ordner:
            gesetzt, anlage = [], an.DemoAnlage()
            anlage.setze = lambda raum, art, ziel: gesetzt.append((raum, art, ziel)) or True
            z = sv.Zentrale("live", anlage, Path(ordner), ["cafe"])
            z.einstellen({"uhren": {"4": 25}})
            z.fest = {r: {"ein": [], "aus": []} for r in lo.RAUM}
            nun = D(2026, 12, 26, 20, 20, 5)
            z.lege("heizzeiten", [{**h("2026-12-26T20:12", "2026-12-26T20:55", ["cafe", "kurs"]), "id": "x", "titel": "Test"}])
            z.schalten(nun)
            # Gerät 4 geht 25 Minuten nach
            self.assertEqual(gesetzt, [("cafe", "ein", D(2026, 12, 26, 19, 57)), ("cafe", "aus", D(2026, 12, 26, 20, 30))])
            z.db.close()

    def test_gleichzeitige_zugriffe(self):
        """Hintergrund, Kalender und Handys lesen und schreiben gleichzeitig."""
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as ordner:
            z, fehler = sv.Zentrale("demo", an.DemoAnlage(), Path(ordner)), []

            def viel(nr):
                try:
                    for i in range(150):
                        z.einstellungen()
                        z.messungen("halle", sv.jetzt() - timedelta(hours=1), sv.jetzt())
                        if i % 30 == 0:
                            z.lege(f"probe{nr}", i)
                except Exception as grund:
                    fehler.append(repr(grund))

            faeden = [threading.Thread(target=viel, args=(n,)) for n in range(6)]
            [f.start() for f in faeden]
            [f.join() for f in faeden]
            self.assertEqual(fehler, [])

    def test_noch_einmal_einschalten(self):
        """Steht ein Raum trotz Heizzeit nicht auf Heizen, kommen höchstens drei weitere Ein-Impulse."""
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as ordner:
            a, warm, gestellt = an.DemoAnlage(), {"halle"}, []
            a.temperatur = lambda raum: 18.0
            a.warm = lambda raum: raum in warm
            a.zustand = lambda raum: (0, 0, "00 00")
            z = sv.Zentrale("live", a, Path(ordner))
            z.fest = {r: {"ein": [], "aus": []} for r in lo.RAUM}
            z.fest_gelesen = True
            z.lege("einstellungen", {"raum_vor": {r: 0 for r in lo.RAUM}})
            z.lege("heizzeiten", [
                {**h("2026-12-28T12:00", "2026-12-28T15:00", ["halle", "tee"]), "id": "x"},
                {**h("2026-12-28T17:00", "2026-12-28T18:00", ["tee"]), "id": "y"}])
            start = nun = D(2026, 12, 28, 12, 1)

            def setze(raum, art, ziel):
                if art == "ein" and abs(ziel - nun) < timedelta(minutes=40):  # die Uhr im Gerät geht falsch
                    gestellt.append((raum, nun))
                return True

            a.setze = setze

            def bis(ende):
                nonlocal nun
                while nun < ende:
                    nun += lo.MINUTE
                    if nun.minute % 5 == 0:
                        z.messen(nun)
                    if raum_an and nun >= raum_an[0]:
                        warm.add("tee")
                    z.schalten(nun)

            raum_an = []
            bis(start + timedelta(minutes=12))
            gestellt.clear()  # der erste Impuls zu Beginn
            bis(D(2026, 12, 28, 14, 55))
            self.assertEqual([r for r, _ in gestellt], ["tee"] * 3)
            zeiten = [t for _, t in gestellt]
            self.assertTrue(all(b - a >= timedelta(minutes=10) for a, b in zip(zeiten, zeiten[1:])))
            self.assertLess(zeiten[0], start + timedelta(minutes=17))
            # Nach dem Ende kommt kein Ein-Impuls mehr, bei der nächsten Heizzeit wird neu gezählt
            gestellt.clear()
            warm.discard("halle")
            bis(D(2026, 12, 28, 16, 50))
            self.assertEqual(gestellt, [])
            raum_an.append(D(2026, 12, 28, 17, 18))
            bis(D(2026, 12, 28, 17, 58))
            self.assertEqual([r for r, _ in gestellt], ["tee"])

    def test_noch_einmal_ausschalten(self):
        """Heizt ein Raum ohne Heizzeit, kommt nach drei Stunden wieder ein Aus-Impuls, sonst nicht."""
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as ordner:
            a, warm, gestellt = an.DemoAnlage(), {"halle", "musik"}, []
            a.temperatur = lambda raum: 18.0
            a.warm = lambda raum: raum in warm
            a.zustand = lambda raum: (0, 0, "00 00")
            z = sv.Zentrale("live", a, Path(ordner))
            z.fest = {r: {"ein": [], "aus": []} for r in lo.RAUM}
            z.fest_gelesen = True
            z.einstellen({"gesperrt": ["musik"]})
            nun = D(2026, 12, 27, 20, 24)

            def setze(raum, art, ziel):
                if art == "aus" and abs(ziel - nun) < timedelta(hours=1):  # ohne Platzhalter und spätere Enden
                    gestellt.append((raum, nun))
                return True

            a.setze = setze

            def bis(ende):
                nonlocal nun
                while nun < ende:
                    nun += lo.MINUTE
                    if nun.minute % 5 == 0:
                        z.messen(nun)
                    z.schalten(nun)

            bis(nun + timedelta(minutes=175))
            self.assertEqual(gestellt, [])
            bis(nun + timedelta(minutes=195))
            self.assertEqual([r for r, _ in gestellt], ["halle", "halle"])
            self.assertEqual(gestellt[1][1] - gestellt[0][1], timedelta(hours=3))
            self.assertFalse(z.hole("schaltung")["halle"]["an"])
            warm.discard("halle")
            bis(nun + timedelta(hours=4))
            self.assertEqual(len(gestellt), 2)
            # Wer später am Taster einschaltet, hat ab dann drei Stunden, nicht sofort Schluss
            warm.add("halle")
            bis(nun + timedelta(minutes=178))
            self.assertEqual(len(gestellt), 2)
            bis(nun + timedelta(minutes=12))
            self.assertEqual(len(gestellt), 3)
            # Läuft inzwischen eine Heizzeit, wird nicht ausgeschaltet
            z.lege("heizzeiten", [{**h(lo.text(nun + 60 * lo.MINUTE), lo.text(nun + 600 * lo.MINUTE), ["halle"]), "id": "x"}])
            bis(nun + timedelta(hours=5))
            self.assertEqual(len(gestellt), 3)

    def test_warnungen(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as ordner:
            a = an.DemoAnlage()
            temp, warm, impuls = {r: 18.0 for r in lo.RAUM}, set(), [False]
            a.temperatur = lambda raum: temp[raum]
            a.warm = lambda raum: raum in warm
            a.setze = lambda raum, art, ziel: True
            a.zustand = lambda raum: (0, int(impuls[0]), "00 00")
            z = sv.Zentrale("live", a, Path(ordner))
            z.fest = {r: {"ein": [], "aus": []} for r in lo.RAUM}
            z.fest_gelesen = True
            nun = [D(2026, 12, 26, 12, 0)]

            def miss():
                nun[0] += 5 * lo.MINUTE
                z.messen(nun[0])
                return z.warnungen(nun[0], z.einstellungen())

            self.assertEqual(miss(), [])
            temp.update(halle=15.2, musik=10.5)
            z.einstellen({"gesperrt": ["musik"]})
            self.assertEqual(miss(), ["Halle: zu kalt (15,2 °C)"])
            temp.update(halle=18.0, musik=6.4)
            self.assertEqual(miss(), ["Musikraum: Frostgefahr (6,4 °C)"])
            temp["musik"] = 10.5
            warm.update(("cafe", "musik"))
            self.assertEqual(miss(), [])
            self.assertEqual(miss(), ["Café: heizt ohne Heizzeit"])
            z.lege("heizzeiten", [{**h("2026-12-26T12:00", "2026-12-26T18:00", ["cafe", "kueche"]), "id": "x"}])
            miss()
            self.assertEqual(miss(), ["Küche: heizt trotz Heizzeit nicht"])
            warm.add("kueche")
            self.assertEqual(miss(), [])

            def stumm(raum):
                if raum in weg:
                    raise hl.KeineAntwort("nichts")
                return 18.0

            weg, a.temperatur = {"halle"}, stumm
            self.assertEqual(miss(), [])
            self.assertEqual(miss(), ["Gerät 5 antwortet nicht (Halle)"])
            weg = set(lo.RAUM)
            miss()
            self.assertEqual(miss(), ["Kein Steuergerät antwortet. Kabel am Heizungs-Rechner prüfen."])
            weg = set()
            miss()

            def schaltpunkt(kommt, beginn=-1):
                """Beobachtet einen Schaltpunkt alle 20 Sekunden, danach wird er ersetzt."""
                t = nun[0].replace(second=0) + 10 * lo.MINUTE
                z.lege("schaltung", {"halle": {"an": False, "seit": None, "ein": None, "aus": lo.text(t)}})
                for s in range(beginn * 60 + 5, 125, 20):
                    impuls[0] = kommt and 0 <= s < 60
                    z.protokoll(t + timedelta(seconds=s))
                z.schalten(t + 3 * lo.MINUTE)
                return z.warnungen(nun[0], z.einstellungen())

            self.assertEqual(schaltpunkt(True), [])
            self.assertEqual(schaltpunkt(False, 0), [])  # nur teilweise beobachtet
            self.assertEqual(schaltpunkt(False), ["Gerät 5: Uhr geht anders als eingetragen"])
            self.assertEqual(schaltpunkt(True), [])
            z.db.close()

    def test_uhr_wird_nachgemessen(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as ordner:
            gesetzt, a, start = [], an.DemoAnlage(), D(2026, 12, 27, 9, 0)
            a.setze = lambda raum, art, ziel: gesetzt.append((raum, art, ziel)) or True
            z = sv.Zentrale("live", a, Path(ordner), ["atelier"])
            z.fest = {r: {"ein": [], "aus": []} for r in lo.RAUM}
            z.einstellen({"uhren": {"3": -17, "4": 25, "5": 35, "6": 0, "7": -3458, "8": -24}})
            z.lege("heizzeiten", [{**h("2026-12-27T18:00", "2026-12-27T20:00", ["atelier"]), "id": "x"}])
            z.schalten(start)
            self.assertEqual([s[2] for s in gesetzt], [D(2026, 12, 27, 16, 30), D(2026, 12, 27, 20, 0)])
            gesetzt.clear()
            echt = a.haus
            a.haus = lambda g, nun, nach: echt(g, nun, -28 if g == 6 else nach)
            t = [start]

            def uhr():
                return t[0]

            for _ in range(8):
                z.haus_lesen(uhr)
                t[0] += timedelta(seconds=10)
            z.uhren_uebernehmen(t[0])
            self.assertEqual(z.einstellungen()["uhren"], {"3": -17, "4": 25, "5": 35, "6": -28, "7": -3458, "8": -24})
            z.schalten(t[0])
            self.assertEqual([s[2] for s in gesetzt], [D(2026, 12, 27, 16, 58), D(2026, 12, 27, 20, 28)])
            gesetzt.clear()
            z.uhren_uebernehmen(t[0])
            z.schalten(t[0])
            self.assertEqual(gesetzt, [])
            z.db.close()

    def test_paket_ohne_verbindung(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as ordner:
            z = sv.Zentrale("demo", an.DemoAnlage(), Path(ordner))
            morgen = (sv.jetzt() + lo.TAG).date()
            z.lege(z.liste, [{**h(f"{morgen}T18:00", f"{morgen}T20:00", ["halle"]), "id": "x", "woche": True, "woche_bis": ""}])
            p = z.paket()
            self.assertEqual((len(p["stand"]["tage"]), len(p["plan"]["tage"])), (7, sv.VORRAT))
            self.assertEqual(p["stand"]["tage"], p["plan"]["tage"][:7])
            self.assertEqual(len(p["plan"]["vorkommen"]), 8)
            # Jede Woche aus dem Vorrat zeigt dasselbe wie die Abfrage mit Verbindung
            for ab in (0, 7, 49):
                s = z.stand(ab)
                ende = s["tage"][6] + "T24"
                self.assertEqual([v for v in p["plan"]["vorkommen"] if v["bis"] > s["tage"][0] and v["von"] < ende], s["vorkommen"])
                halle = next(r for r in s["raeume"] if r["id"] == "halle")
                self.assertEqual([b for b in p["plan"]["raeume"]["halle"]["bloecke"] if b[1] > s["tage"][0] and b[0] < ende], halle["bloecke"])
            self.assertEqual(set(p["kurven"]), set(lo.RAUM) | set(hs.MESSWERTE))
            self.assertEqual(set(p["kurven"]["halle"]), {"24", "72", "168"})
            z.db.close()

    def test_hauswerte_werden_aufgezeichnet(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as ordner:
            z = sv.Zentrale("demo", an.DemoAnlage(), Path(ordner))
            nun = sv.jetzt()
            z.messen(nun)
            self.assertEqual(z.verlauf("aussen", 24)["punkte"], [])  # noch nichts gelesen
            z.haus_lesen(lambda: nun)
            z.messen(nun)
            self.assertEqual(z.verlauf("aussen", 24)["punkte"], [[lo.text(nun), 4.7]])
            self.assertEqual([z.verlauf(k, 24)["punkte"][0][1] for k in ("halle_west", "halle_ost", "empore")], [17.8, 18.1, 18.6])
            self.assertEqual(len(z.messungen("wind", nun - lo.TAG, nun)), 1)
            z.haus.melde(2, nun, None)
            z.haus.melde(5, nun, None)
            self.assertEqual(set(z.haus.messwerte().values()), {None})
            with self.assertRaises(sv.Fehler):
                z.verlauf("wind", 24)
            z.db.close()

    def test_licht_schalten(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as ordner:
            z = sv.Zentrale("demo", an.DemoAnlage(), Path(ordner))
            z.haus_lesen(sv.jetzt)

            def an_(gruppe):
                return [t["name"] for g in z.haus.stand({r: r for r in lo.RAUM})["licht"] if g["gruppe"] == gruppe for t in g["teile"] if t["an"]]

            z.licht({"gruppe": "Halle", "name": "Empore", "an": True})
            self.assertEqual(an_("Halle"), ["Empore"])
            z.licht({"gruppe": "Halle", "an": True})
            self.assertEqual(len(an_("Halle")), 3)
            z.licht({"gruppe": "Halle", "an": False})
            self.assertEqual((an_("Halle"), an_("Steckdosen Halle")), ([], ["Nr. 2 (Uhr)"]))
            z.licht({"gruppe": "Steckdosen Halle", "an": True})
            z.licht({"gruppe": "Steckdosen Halle", "an": False})
            self.assertEqual(an_("Steckdosen Halle"), ["Nr. 2 (Uhr)"])  # die bleibt
            z.licht({"gruppe": "Steckdosen Halle", "name": "Nr. 2 (Uhr)", "an": False})
            self.assertEqual(an_("Steckdosen Halle"), [])
            z.haus_lesen(sv.jetzt)
            self.assertEqual(an_("Halle"), [])
            for falsch in ({"gruppe": "Keller", "an": True}, {"gruppe": "Halle", "name": "x", "an": True}, {"gruppe": "Halle", "an": 1}, {"gruppe": "Halle"}):
                with self.assertRaises(sv.Fehler):
                    z.licht(falsch)
            # Vordach hält das Licht am Weg fest
            z.anlage.licht = lambda schritte: {1: {"q": 0x40, "s": 0x04}}
            with self.assertRaisesRegex(sv.Fehler, "Weg bleibt an, weil das Vordach an ist"):
                z.licht({"gruppe": "Außen", "name": "Weg", "an": False})
            z.betrieb = "lesen"
            with self.assertRaises(sv.Fehler):
                z.licht({"gruppe": "Halle", "an": True})
            z.db.close()

    def test_sicherung(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as ordner:
            def neu(name, betrieb="demo"):
                return sv.Zentrale(betrieb, an.DemoAnlage(), Path(ordner) / name)

            alt, ziel = neu("a"), neu("b")
            alt.speichern({"titel": "Umzug", "raeume": ["halle"], "von": "2027-03-01T18:00", "bis": "2027-03-01T20:00"})
            alt.einstellen({"vor": 45, "kalender": {"adresse": "https://example.org/geheim.ics"}})
            alt.pin_setzen({"neu": "0417"})
            alt.db.execute("insert or replace into messung values ('halle', '2020-01-01T00:00', 12.5)")
            alt.lege("schaltung", {"halle": "von gedose"})
            daten = alt.sichern()
            ziel.lege("schaltung", {"halle": "jetzt"})
            vorher = ziel.heizzeiten()
            ziel.einspielen(daten)
            self.assertEqual((ziel.heizzeiten(), ziel.einstellungen()), (alt.heizzeiten(), alt.einstellungen()))
            self.assertEqual((ziel.hole("schaltung"), ziel.kal_laeuft, ziel.darf("")), ({"halle": "jetzt"}, True, False))
            self.assertEqual(ziel.messungen("halle", D(2020, 1, 1), D(2020, 1, 2))[0][1], 12.5)
            # Der Stand davor ist noch da, und eine gesetzte PIN bleibt
            ziel.einspielen((Path(ordner) / "b" / "vor_dem_einspielen.db").read_bytes())
            self.assertEqual((ziel.heizzeiten(), ziel.darf("")), (vorher, False))
            # Unbrauchbares ändert nichts
            stand = ziel.heizzeiten(), ziel.einstellungen()
            kaputt, demo = neu("c"), neu("d", "lesen")
            kaputt.lege("einstellungen", {"vor": "viel", "raum_vor": 3})
            kaputt.lege("heizzeiten", [{"id": 1}])
            leer = sv.sqlite3.connect(":memory:")
            leer.execute("create table x (y)")
            for falsch in (b"", b"hallo", daten[:5000], daten[:100] + bytes(len(daten) - 100), leer.serialize(), kaputt.sichern(), demo.sichern()):
                with self.assertRaises(sv.Fehler):
                    ziel.einspielen(falsch)
                self.assertEqual((ziel.heizzeiten(), ziel.einstellungen()), stand)
            leer.close()
            for z in (alt, ziel, kaputt, demo):
                z.db.close()

    def test_pin(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as ordner:
            z = sv.Zentrale("demo", an.DemoAnlage(), Path(ordner))
            server = sv.ThreadingHTTPServer(("127.0.0.1", 0), sv.handler(z))
            threading.Thread(target=server.serve_forever, daemon=True).start()

            def ruf(pfad, daten=None, keks=""):
                r = urllib.request.Request(f"http://127.0.0.1:{server.server_port}{pfad}", None if daten is None else json.dumps(daten).encode(),
                                           {"Content-Type": "application/json", "Cookie": f"a=b; {keks}"})
                try:
                    a = urllib.request.urlopen(r, timeout=20)
                except urllib.error.HTTPError as f:
                    a = f
                with a:
                    return a.status, a.read().decode(), (a.headers.get("Set-Cookie") or "").split(";")[0]

            self.assertEqual(ruf("/api/stand")[0], 200)  # ohne PIN offen wie bisher
            for falsch in ("12", "12345", "abcd", "١٢٣٤"):
                self.assertEqual(ruf("/api/pin", {"neu": falsch})[0], 400)
            code, text, eins = ruf("/api/pin", {"neu": "0417"})
            self.assertEqual((code, json.loads(text)["pin"]), (200, True))
            self.assertNotIn("0417", text)
            self.assertNotIn("0417", json.dumps(z.hole("pin")) + json.dumps(z.hole("angemeldet")))
            # Fremde Geräte bekommen gar nichts, auch nicht zum Schalten
            for pfad, daten in (("/api/stand", None), ("/api/sicherung", None), ("/api/paket", None), ("/api/verlauf?raum=halle", None), ("/api/pin", {"neu": ""}),
                                *((p, {}) for p in ("/api/heizzeit", "/api/licht", "/api/fahren", "/api/fenster/zu", "/api/einstellungen", "/api/absenkung"))):
                for keks in ("", "easy_demo=falsch", "easy_demo="):
                    self.assertEqual(ruf(pfad, daten, keks)[:2], (401, '{"fehler": "PIN nötig"}'), pfad)
            self.assertEqual((ruf("/")[0], ruf("/app.js")[0]), (200, 200))
            self.assertEqual(ruf("/api/stand", keks=eins)[0], 200)
            self.assertEqual(ruf("/api/anmelden", {"pin": "0418"})[::2], (400, ""))
            zwei = ruf("/api/anmelden", {"pin": "0417"})[2]
            self.assertEqual((ruf("/api/stand", keks=zwei)[0], ruf("/api/stand", keks=eins)[0]), (200, 200))
            # Ändern braucht die alte PIN und meldet die anderen ab
            self.assertEqual(ruf("/api/pin", {"alt": "1111", "neu": "2222"}, zwei)[0], 400)
            drei = ruf("/api/pin", {"alt": "0417", "neu": "2222"}, zwei)[2]
            self.assertEqual([ruf("/api/stand", keks=k)[0] for k in (eins, zwei, drei)], [401, 401, 200])
            # Ausprobieren wird gebremst, auch die richtige PIN muss dann warten; Angemeldete merken nichts
            for _ in range(5):
                self.assertIn("Falsche PIN", ruf("/api/anmelden", {"pin": "0000"})[1])
            self.assertIn("1 min warten", ruf("/api/anmelden", {"pin": "2222"})[1])
            self.assertIn("warten", ruf("/api/pin", {"alt": "2222", "neu": ""}, drei)[1])
            self.assertEqual(ruf("/api/stand", keks=drei)[0], 200)
            z.pin_ab = 0
            self.assertIn("Falsche PIN", ruf("/api/anmelden", {"pin": None})[1])
            self.assertGreater(z.pin_ab - sv.time.monotonic(), 100)
            z.pin_ab = 0
            self.assertEqual(ruf("/api/pin", {"alt": "2222", "neu": ""}, drei)[0], 200)
            self.assertEqual(ruf("/api/stand")[0], 200)
            z.pin_setzen({"neu": "3333"})
            z.pin_loeschen()
            self.assertTrue(z.darf(""))
            server.shutdown()
            server.server_close()
            z.db.close()

    def test_fahren(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as ordner:
            z = sv.Zentrale("demo", an.DemoAnlage(), Path(ordner))
            z.haus_lesen(sv.jetzt)

            def faehrt():
                return {a["name"]: a["faehrt"] for a in z.haus.stand({r: r for r in lo.RAUM})["antriebe"] if a["faehrt"]}

            z.fahren({"richtung": "runter"})
            self.assertEqual(faehrt(), {n: "runter" for n in hs.JALOUSIEN})
            z.fahren({"richtung": "stopp"})
            z.fahren({"name": "Vorhang", "richtung": "auf"})
            self.assertEqual(faehrt(), {"Vorhang": "auf"})
            for falsch in ({"name": "Vorhang", "richtung": "hoch"}, {"name": "x", "richtung": "auf"}, {"name": None, "richtung": "hoch"}, {"richtung": "auf"}, {}):
                with self.assertRaises(sv.Fehler):
                    z.fahren(falsch)
            z.haus.sturm = True
            with self.assertRaisesRegex(sv.Fehler, "Sturmschutz"):
                z.fahren({"name": "Jalousie 9", "richtung": "runter"})
            z.fahren({"name": "Leinwand", "richtung": "runter"})
            self.assertTrue(z.haus.ist((3, "S6")))
            z.fenster_zu({})
            self.assertFalse(any(z.haus.ist((g, a)) for _, g, a in hs.FENSTER))
            z.anlage.fahre = lambda auftraege: {2: {"q": 0, "s": 0}}
            with self.assertRaisesRegex(sv.Fehler, "Jalousie 3 fährt nicht"):
                z.fahren({"name": "Jalousie 3", "richtung": "hoch"})
            z.betrieb = "lesen"
            for tue in (lambda: z.fahren({"richtung": "hoch"}), lambda: z.fenster_zu({})):
                with self.assertRaises(sv.Fehler):
                    tue()
            z.db.close()

    def test_absenktemperatur(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as ordner:
            z = sv.Zentrale("demo", an.DemoAnlage(), Path(ordner))
            nun = sv.jetzt()
            z.messen(nun)
            grad = lambda raum: next(r["abgesenkt"] for r in z.stand()["raeume"] if r["id"] == raum)
            self.assertEqual(grad("halle"), 17)
            z.absenken({"raum": "halle", "grad": 14})
            self.assertEqual((grad("halle"), grad("cafe")), (14, 17))
            # Die Warnung "zu kalt" richtet sich nach dem Raum
            for raum in ("halle", "cafe"):
                z.db.execute("insert or replace into messung values (?, ?, ?)", (raum, lo.text(nun), 14.5))
            texte = " ".join(z.warnungen(nun, z.einstellungen()))
            self.assertIn("Café: zu kalt", texte)
            self.assertNotIn("Halle: zu kalt", texte)
            z.absenken({"raum": "halle", "grad": 14.5})
            self.assertEqual(grad("halle"), 14.5)
            for falsch in ({"raum": "halle", "grad": 14.3}, {"raum": "halle", "grad": True}, {"raum": "halle", "grad": float("nan")}, {"raum": "halle", "grad": 11}, {"raum": "halle", "grad": 21}, {"raum": "x", "grad": 17}, {"raum": "halle", "grad": "17"}, {"raum": "halle"}):
                with self.assertRaises(sv.Fehler):
                    z.absenken(falsch)
            z.anlage.absenkung = lambda raum, grad=None: 17.0
            with self.assertRaisesRegex(sv.Fehler, "nicht übernommen"):
                z.absenken({"raum": "halle", "grad": 15})
            z.db.close()

    def test_uhr_einstellen(self):
        for wert, soll in ((-3458, -3458), (6622, -3458), (0, 0), (35, 35)):
            self.z.einstellen({"uhren": {"7": wert}})
            self.assertEqual(self.z.einstellungen()["uhren"], {"7": soll})

    def test_raum_ausschliessen(self):
        nun = sv.jetzt()
        self.z.speichern(h(lo.text(nun - lo.MINUTE), lo.text(nun + timedelta(hours=2)), ["cafe", "kurs"]))
        self.z.einstellen({"gesperrt": ["cafe", "quatsch"]})
        self.assertEqual(self.z.einstellungen()["gesperrt"], ["cafe"])
        self.assertFalse(self.z.heizt("cafe", nun))
        self.assertTrue(self.z.heizt("kurs", nun))
        self.assertIn("Chorprobe", [v["titel"] for v in self.z.vorschlaege(nun)])
        self.z.einstellen({"gesperrt": ["halle"]})
        self.assertNotIn("Chorprobe", [v["titel"] for v in self.z.vorschlaege(nun)])

    def test_probe_heizzeiten_werden_nie_echt(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as ordner:
            a = an.EasyAnlage("COM0", False)
            a.easy = hl.Easy(FalscherAnschluss())
            z = sv.Zentrale("lesen", a, Path(ordner))
            nun = sv.jetzt()
            z.speichern(h(lo.text(nun - lo.MINUTE), lo.text(nun + timedelta(hours=2)), ["kueche"]))
            z.schalten(nun)
            z.messen(nun)
            self.assertFalse(z.heizt("kueche", nun))
            self.assertAlmostEqual(z.stand()["raeume"][1]["temp"], 10.85, 2)
            self.assertTrue(all(t[2] >> 5 == 0 or t[2] >> 5 == 2 for t in a.easy.anschluss.gesendet))
            z.db.close()
            live = sv.Zentrale("live", a, Path(ordner))
            self.assertEqual(live.heizzeiten(), [])
            live.db.close()

    def test_weiter_in_der_zukunft(self):
        tag = sv.jetzt() + 40 * lo.TAG
        self.z.speichern(h(f"{tag:%Y-%m-%d}T14:00", f"{tag:%Y-%m-%d}T16:00"))
        self.assertNotIn("T", [v["titel"] for v in self.z.stand()["vorkommen"]])
        s = self.z.stand(40)
        self.assertEqual(s["tage"][0], f"{tag:%Y-%m-%d}")
        self.assertEqual([v["titel"] for v in s["vorkommen"]], ["T"])
        self.assertTrue(s["raeume"][0]["bloecke"])

    def test_falsche_eingaben(self):
        gut = h("2026-12-30T14:00", "2026-12-30T16:00")
        for falsch in ({"woche": True, "woche_bis": "2026-12-29"}, {"woche": True, "woche_bis": "x"}, {"von": "x"}, {"bis": gut["von"]}, {"raeume": ["keller"]}, {"raeume": []}):
            self.assertRaises(sv.Fehler, self.z.speichern, {**gut, **falsch})


if __name__ == "__main__":
    unittest.main()
