"""easy-Heizung: Web-App und Schaltprogramm.

    python3 server.py                         Demo, schickt nichts an die Heizung
    python3 server.py --betrieb lesen --anschluss /dev/ttyS0
                                              echte Temperaturen, verstellt nichts
    python3 server.py --betrieb live  --anschluss /dev/ttyS0
                                              stellt die Heizung wirklich
"""

import argparse
import hashlib
import json
import secrets
import sqlite3
import subprocess
import sys
import threading
import time
import traceback
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import absenkung as ab
import haus as hs
import kalender as ka
import logik as lo
import qr
from anlage import FESTE_ZEITEN, DemoAnlage, EasyAnlage
from haus_daten import BEISPIEL, daten
from heizung_lesen import GeraeteFehler, KeineAntwort

WEB = Path(__file__).with_name("web")
DATEIEN = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
    "/logo.svg": ("logo.svg", "image/svg+xml"),
    "/manifest.json": ("manifest.json", "application/manifest+json"),
}
APK = WEB / "easy-heizung.apk"
MESSABSTAND = 5  # Minuten
ABGESENKT, FROST = 17, 7  # Grad; die App warnt unter FROST und wenn 1 Grad zur Absenktemperatur fehlt
NOCHMAL_AUS = timedelta(hours=3)  # heizt ein Raum so lange ohne Heizzeit, schaltet die App ihn aus; so lange läuft auch der Taster "Hand Ein"
NOCHMAL_EIN, VERSUCHE_EIN = timedelta(minutes=10), 3  # steht ein Raum trotz Heizzeit nicht auf Heizen, höchstens so oft je Heizzeit
TAGE = 7  # so viele Tage zeigt die Übersicht
KALENDERTAGE = 60  # so weit im Voraus liest die App den Kalender
VORRAT = 56  # so viele Tage Heizplan merkt sich die App für den Fall ohne Verbindung
VOREINSTELLUNG = {
    "vor": 90, "nach": 0, "bruecke": True, "bruecke_min": 60, "raum_vor": daten.VORHEIZEN,
    "gesperrt": [],  # Räume, die nie geheizt werden
    "uhren": {},  # Gerät: Minuten, die seine Uhr nachgeht; wird laufend nachgemessen
    "kalender": {
        "art": "outlook", "adresse": "", "abgleich": 30, "vorschau": 7, "auto": False,
        "regeln": [],
    },
}
GRUPPEN, DEMO_KALENDER = daten.GRUPPEN, daten.DEMO_KALENDER


def jetzt():
    try:
        from zoneinfo import ZoneInfo

        return datetime.now(ZoneInfo("Europe/Berlin")).replace(tzinfo=None)
    except Exception:
        return datetime.now()


class Fehler(Exception):
    """Falsche Eingabe; der Text wird dem Benutzer gezeigt."""


class Zentrale:
    def __init__(self, betrieb, anlage, ordner, nur=None):
        """nur: Räume, die im Live-Betrieb geschaltet werden; ohne Angabe alle."""
        self.betrieb, self.anlage = betrieb, anlage
        self.schaltet = {r for r in lo.RAUM if betrieb != "lesen" and (nur is None or r in nur)}
        ordner.mkdir(parents=True, exist_ok=True)
        # Demo-Daten und echte Messwerte dürfen sich nie mischen.
        datei = ordner / ("demo.db" if betrieb == "demo" else "heizung.db")
        self.db = sqlite3.connect(datei, check_same_thread=False)
        self.db.execute("create table if not exists wert (name text primary key, inhalt text)")
        self.db.execute("create table if not exists messung (raum text, zeit text, temp real, primary key (raum, zeit))")
        self.sperre = threading.RLock()
        self.stoerung, self.zuletzt = {}, {}
        # Für die Warnungen: Raum -> wie oft hintereinander gemessen
        self.ohne_antwort, self.warm_ohne, self.kalt_trotz = {}, {}, {}
        self.warm_seit = {}  # Raum -> seit wann er ohne Heizzeit heizt oder zuletzt nachgeschaltet wurde
        self.kalt_seit = {}  # Raum -> (seit wann er trotz Heizzeit nicht heizt oder zuletzt nachgeschaltet wurde, Versuche)
        self.impulse, self.uhr_falsch = {}, set()
        self.abgesenkt = {}  # Raum -> Absenktemperatur, wie sie im Gerät steht
        self.kal = self.hole("kalender_abruf") or {}  # marke, zeit, fehler, termine
        self.kal_versuch, self.kal_laeuft, self.kal_wecker = None, False, threading.Event()
        self.ordner = ordner
        self.lege("betrieb", betrieb if betrieb == "demo" else "echt")  # damit sich Sicherungen nicht mischen
        self.pin_falsch, self.pin_ab = 0, 0  # Fehlversuche, gesperrt bis (time.monotonic)
        self.fest = FESTE_ZEITEN
        self.haus, self.uhrvergleich = hs.Haus(self.hole("haus")), hs.Uhrvergleich()
        # Zur Probe eingetragene Heizzeiten dürfen später nie von selbst echt schalten.
        self.liste = "heizzeiten_probe" if betrieb == "lesen" else "heizzeiten"
        self.fest_gelesen = betrieb == "demo"
        if betrieb == "demo" and self.hole("heizzeiten") is None:
            self._demo_fuellen()
        if betrieb == "demo" and not self.db.execute("select 1 from messung").fetchone():
            self._demo_verlauf()

    # --- Speicher
    def hole(self, name, sonst=None):
        with self.sperre:  # mehrere Fäden teilen sich die eine Verbindung
            zeile = self.db.execute("select inhalt from wert where name = ?", (name,)).fetchone()
        return json.loads(zeile[0]) if zeile else sonst

    def lege(self, name, inhalt):
        with self.sperre, self.db:
            self.db.execute("insert or replace into wert values (?, ?)", (name, json.dumps(inhalt, ensure_ascii=False)))

    def einstellungen(self):
        gespeichert = self.hole("einstellungen", {})
        return {**VOREINSTELLUNG, **gespeichert, "kalender": {**VOREINSTELLUNG["kalender"], **gespeichert.get("kalender", {})}}

    def heizzeiten(self):
        return self.hole(self.liste, [])

    def nachgang(self, raum, e):
        return e["uhren"].get(str(lo.RAUM[raum]["geraet"]), 0)

    def messungen(self, raum, von, bis):
        with self.sperre:
            zeilen = self.db.execute(
                "select zeit, temp from messung where raum = ? and zeit between ? and ? order by zeit",
                (raum, lo.text(von), lo.text(bis)),
            ).fetchall()
        return [(lo.zeit(z), t) for z, t in zeilen]

    # --- Demo
    def _demo_fuellen(self):
        heute = jetzt().replace(hour=0, minute=0, second=0, microsecond=0)

        def h(nr, titel, raeume, tag, von, bis):
            basis = heute + timedelta(days=tag)
            return {"id": f"demo{nr}", "titel": f"{titel} (Beispiel)", "raeume": raeume, "woche": False,
                    "von": lo.text(basis + timedelta(hours=von)), "bis": lo.text(basis + timedelta(hours=bis))}

        self.lege("heizzeiten", [
            h(1, "Chorprobe", ["halle"], -5, 19.5, 21), h(2, "Seminar", ["kurs", "cafe", "kueche"], -3, 13, 17),
            h(3, "Konzert", ["halle", "kueche"], -2, 17, 20), h(4, "Spieleabend", ["lese"], 0, 19, 21.5),
            h(5, "Geburtstagsfeier", ["halle", "kueche"], 1, 15, 18),
        ])
        self.lege("gruppen", GRUPPEN)

    def _demo_verlauf(self):
        heute = jetzt().replace(hour=0, minute=0, second=0, microsecond=0)
        e, ende = self.einstellungen(), jetzt()
        start = heute - timedelta(days=8)
        vork = lo.vorkommen(self.heizzeiten(), start, ende + lo.TAG)
        werte = []
        for r in lo.RAEUME:
            raum, t = r["id"], start
            temp = 10.6 if raum == "tee" else 18.0
            bl = lo.bloecke(vork, raum, e)
            while t <= ende:
                temp = self.anlage.schritt(raum, temp, lo.aktiv(bl, t))
                werte.append((raum, lo.text(t), round(temp, 2)))
                t += timedelta(minutes=MESSABSTAND)
        with self.db:
            self.db.executemany("insert or replace into messung values (?, ?, ?)", werte)

    def termine(self, nun):
        """Kalendertermine. Ohne verbundenen Kalender nur Beispiele, live gar keine."""
        kal = self.einstellungen()["kalender"]
        if kal["adresse"]:
            if self.kal.get("marke") != ka.marke(kal["adresse"]):
                return []
            ende = f"{nun.date() + timedelta(days=kal['vorschau'] + 1)}"
            return [t for t in self.kal["termine"] if lo.text(nun) < t["von"] < ende]
        if self.betrieb == "live":
            return []
        ergebnis = []
        for tage in range(self.einstellungen()["kalender"]["vorschau"] + 1):
            tag = nun.date() + timedelta(days=tage)
            for nr, (wt, titel, ort, von, bis) in enumerate(DEMO_KALENDER):
                if wt == tag.isoweekday() % 7 and f"{tag}T{von}" > lo.text(nun):
                    ergebnis.append({"id": f"k{nr}-{tag}", "titel": titel, "ort": ort, "von": f"{tag}T{von}", "bis": f"{tag}T{bis}"})
        return ergebnis

    def vorschlaege(self, nun):
        e = self.einstellungen()
        erledigt, kal = set(self.hole("erledigt", [])), e["kalender"]
        ergebnis = []
        for t in self.termine(nun):
            if t["id"] in erledigt:
                continue
            stand, raeume = lo.erkenne(t["titel"], t["ort"], kal)
            raeume = [r for r in raeume if r not in e["gesperrt"]]
            if raeume or stand == "unklar":
                ergebnis.append({**t, "klar": stand == "klar", "raeume": raeume})
        return ergebnis

    # --- PIN: einmal je Gerät eingeben, danach gilt der Schlüssel im Cookie
    @staticmethod
    def _pin_wert(pin, salz):
        return hashlib.pbkdf2_hmac("sha256", pin.encode(), bytes.fromhex(salz), 100_000).hex()

    @staticmethod
    def _schluessel_wert(schluessel):
        return hashlib.sha256(schluessel.encode()).hexdigest()

    def darf(self, schluessel):
        with self.sperre:
            return not self.hole("pin") or bool(schluessel) and self._schluessel_wert(schluessel) in self.hole("angemeldet", [])

    def _pin_pruefen(self, pin):
        """Nach fünf falschen Versuchen warten: 1, 2, 4 ... höchstens 15 Minuten. Sonst wären 10000 PINs schnell probiert."""
        rest = self.pin_ab - time.monotonic()
        if rest > 0:
            raise Fehler(f"Zu viele Versuche. Bitte {int(rest // 60) + 1} min warten.")
        gilt = self.hole("pin")
        if gilt and not secrets.compare_digest(self._pin_wert(str(pin), gilt["salz"]), gilt["wert"]):
            self.pin_falsch += 1
            if self.pin_falsch >= 5:
                self.pin_ab = time.monotonic() + 60 * min(15, 2 ** (self.pin_falsch - 5))
            raise Fehler("Falsche PIN")
        self.pin_falsch = 0

    def _schluessel_neu(self, bisher):
        schluessel = secrets.token_urlsafe(32)
        self.lege("angemeldet", (bisher + [self._schluessel_wert(schluessel)])[-200:])
        return schluessel

    def anmelden(self, d):
        with self.sperre:
            self._pin_pruefen(d.get("pin"))
            return self._schluessel_neu(self.hole("angemeldet", []))

    def pin_setzen(self, d):
        """Setzt, ändert oder entfernt (neu = "") die PIN. Alle anderen Geräte müssen sich danach neu anmelden."""
        neu = str(d.get("neu", ""))
        if neu and not (len(neu) == 4 and neu.isascii() and neu.isdigit()):
            raise Fehler("Die PIN muss 4 Ziffern haben")
        with self.sperre:
            self._pin_pruefen(d.get("alt"))
            salz = secrets.token_hex(16)
            self.lege("pin", {"salz": salz, "wert": self._pin_wert(neu, salz)} if neu else None)
            return self._schluessel_neu([])

    def pin_loeschen(self):
        self.lege("pin", None)
        self.lege("angemeldet", [])

    # --- Sicherung
    def sichern(self):
        with self.sperre:
            return self.db.serialize()

    def einspielen(self, daten):
        """Übernimmt Heizzeiten, Einstellungen und Messwerte. Was an den Geräten gerade gestellt ist, bleibt, wie es ist."""
        if not daten.startswith(b"SQLite format 3\0"):
            raise Fehler("Das ist keine Sicherung der easy-Heizung")
        quelle = sqlite3.connect(":memory:")
        try:
            quelle.deserialize(daten)
            quelle.execute("pragma trusted_schema = off")
            if quelle.execute("pragma integrity_check").fetchone()[0] != "ok":
                raise ValueError
            werte = {n: json.loads(i) for n, i in quelle.execute("select name, inhalt from wert")}
            messungen = quelle.execute(
                "select raum, zeit, temp from messung where typeof(raum) = 'text' and typeof(temp) in ('real', 'integer')"
                " and zeit glob '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]'").fetchall()
        except (sqlite3.Error, ValueError, TypeError):
            raise Fehler("Das ist keine Sicherung der easy-Heizung") from None
        finally:
            quelle.close()
        with self.sperre:
            if werte.get("betrieb") != self.hole("betrieb"):
                raise Fehler("Die Sicherung gehört zur Demo oder ist zu alt")
            (self.ordner / "vor_dem_einspielen.db").write_bytes(self.sichern())
            namen = ["einstellungen", "heizzeiten", "heizzeiten_probe", "gruppen", "erledigt"]
            if not self.hole("pin"):  # eine schon gesetzte PIN bleibt gültig
                namen += ["pin", "angemeldet"]
            try:
                for name in namen:
                    self.db.execute("delete from wert where name = ?", (name,))
                    if werte.get(name) is not None:
                        self.db.execute("insert into wert values (?, ?)", (name, json.dumps(werte[name], ensure_ascii=False)))
                self.db.executemany("insert or ignore into messung values (?, ?, ?)", messungen)
                self.paket()  # geht nur gut, wenn alles zusammenpasst
            except Exception as grund:
                self.db.rollback()
                raise Fehler("Die Sicherung passt nicht zu dieser App") from grund
            self.db.commit()
            self.kal, self.kal_laeuft = {}, bool(self.einstellungen()["kalender"]["adresse"])
            self.lege("kalender_abruf", None)
            self.kal_wecker.set()
        print(f"{jetzt():%H:%M:%S} Sicherung eingespielt", flush=True)

    # --- Kalender
    def kalender_laufe(self):
        while True:
            try:
                kal = self.einstellungen()["kalender"]
                pause = min(5, kal["abgleich"]) if self.kal.get("fehler") else kal["abgleich"]
                if kal["adresse"] and (self.kal_laeuft or self.kal_versuch is None or time.monotonic() - self.kal_versuch >= pause * 60):
                    self.kalender_abrufen(kal["adresse"])
            except Exception:
                traceback.print_exc()
            self.kal_wecker.wait(15)
            self.kal_wecker.clear()

    def kalender_jetzt(self, d=None):
        if not self.einstellungen()["kalender"]["adresse"]:
            raise Fehler("Noch kein Kalender verbunden")
        self.kal_laeuft = True
        self.kal_wecker.set()

    def kalender_abrufen(self, adresse, lies=ka.abrufen):
        """Holt den Kalender. Klappt es nicht, bleiben die zuletzt gelesenen Termine."""
        self.kal_versuch, marke, fehler = time.monotonic(), ka.marke(adresse), None
        termine, anzahl = [], 0
        try:
            text = lies(adresse)
            heute = jetzt().replace(hour=0, minute=0, second=0, microsecond=0)
            ende = heute + KALENDERTAGE * lo.TAG
            termine, anzahl = ka.termine(text, marke, heute, ende)
        except ka.KalenderFehler as grund:
            fehler = str(grund)
        nun = jetzt()
        with self.sperre:
            if self.einstellungen()["kalender"]["adresse"] != adresse:
                return  # inzwischen geändert, der neue Link ist schon vorgemerkt
            self.kal_laeuft = False
            alt = self.kal if self.kal.get("marke") == marke else {"marke": marke, "zeit": None, "termine": []}
            if fehler:
                self.kal = {**alt, "fehler": fehler}
            else:
                self.kal = {"marke": marke, "zeit": lo.text(nun), "termine": termine, "fehler": None}
                if anzahl:  # ein plötzlich leerer Kalender soll nichts löschen
                    self.nachziehen(nun, marke, ende)
            if (alt.get("fehler"), alt["termine"]) != (self.kal["fehler"], self.kal["termine"]) or not alt["zeit"]:
                self.lege("kalender_abruf", self.kal)
                print(f"{nun:%H:%M:%S} Kalender: {fehler or f'{len(termine)} Termine in {KALENDERTAGE} Tagen'}", flush=True)

    def nachziehen(self, nun, marke, ende):
        """Verschobene und gelöschte Termine auch bei den übernommenen Heizzeiten ändern."""
        nach_id = {t["id"]: t for t in self.kal["termine"]}
        gleich = {(t["titel"], t["von"], t["bis"]): t for t in self.kal["termine"]}
        neu, erledigt = [], self.hole("erledigt", [])
        for h in self.heizzeiten():
            if not h.get("kal") or not h["id"].startswith(f"kal-{marke}-") or not nun < lo.zeit(h["von"]) < ende:
                neu.append(h)
                continue
            t = nach_id.get(h["id"]) or gleich.get((h["titel"], h["von"], h["bis"]))
            if not t:  # taucht er wieder auf, wird er neu vorgeschlagen
                erledigt = [i for i in erledigt if i != h["id"]]
                print(f"{nun:%H:%M:%S} Kalender: {h['titel']} am {h['von']} entfällt", flush=True)
                continue
            if t["id"] != h["id"]:
                erledigt = erledigt + [t["id"]]
            if (t["von"], t["bis"]) != (h["von"], h["bis"]):
                print(f"{nun:%H:%M:%S} Kalender: {h['titel']} von {h['von']} auf {t['von']} verschoben", flush=True)
            neu.append({**h, "id": t["id"], "von": t["von"], "bis": t["bis"]})
        if neu != self.heizzeiten():
            self.lege(self.liste, neu)
            self.lege("erledigt", erledigt[-500:])

    def kalender_stand(self, e):
        """Für die App. Der Link selbst bleibt auf dem Heizungs-Rechner."""
        adresse = e["kalender"]["adresse"]
        if not adresse:
            return {"verbunden": ""}
        k = self.kal if self.kal.get("marke") == ka.marke(adresse) else {}
        return {"verbunden": urlparse(adresse).hostname, "laeuft": self.kal_laeuft, "zeit": k.get("zeit"), "fehler": k.get("fehler"),
                "nur_belegt": ka.nur_belegt(k.get("termine", []))}

    # --- Ablauf im Hintergrund
    def laufe(self):
        letzte = None
        while True:
            try:
                nun = jetzt()
                if letzte is None or nun - letzte >= timedelta(minutes=MESSABSTAND) or nun < letzte:
                    self.messen(nun)
                    letzte = nun
                self.uhren_uebernehmen(nun)
                self.schalten(nun)
                if self.betrieb == "live":
                    self.protokoll(jetzt())
            except Exception:
                traceback.print_exc()
            time.sleep(20)

    def beobachte(self):
        """Liest alle zehn Sekunden Licht, Fenster, Jalousien und die Uhren der Geräte."""
        while True:
            try:
                self.haus_lesen(jetzt)
            except Exception:
                traceback.print_exc()
            time.sleep(10)

    def haus_lesen(self, uhr):
        neues, uhren = False, self.einstellungen()["uhren"]
        for g in hs.GERAETE:
            try:
                roh = self.anlage.haus(g, uhr(), uhren.get(str(g), 0))
            except (KeineAntwort, GeraeteFehler):
                roh = None
            nun = uhr()
            with self.sperre:
                neues |= self.haus.melde(g, nun, roh)
            if roh:
                try:
                    self.uhrvergleich.melde(g, nun, roh["uhr"])
                except ValueError:
                    pass  # Uhr zeigt kein gültiges Datum
        if neues:
            with self.sperre:
                self.lege("haus", self.haus.speicherbar())

    def uhren_uebernehmen(self, nun):
        """Rechnet mit den wirklich abgelesenen Uhren, sobald sie von den eingetragenen abweichen."""
        with self.sperre:
            e, alle = self.einstellungen(), self.hole("schaltung", {})
            neu = {}
            for g in {r["geraet"] for r in lo.RAEUME}:
                ist = self.uhrvergleich.nachgang(g)
                alt = e["uhren"].get(str(g), 0)
                if ist is not None and abs((ist - alt + 5040) % 10080 - 5040) > 0.75:
                    neu[g] = round(ist)
            betroffen = {r: s for r, s in alle.items() if lo.RAUM[r]["geraet"] in neu}
            # Nicht mitten in einem Schaltvorgang umrechnen.
            if not neu or any(s.get(k) and abs(lo.zeit(s[k]) - nun) < 4 * lo.MINUTE for s in betroffen.values() for k in ("ein", "aus")):
                return
            print(f"{nun:%H:%M:%S} Uhrabweichung neu: {neu}", flush=True)
            self.einstellen({"uhren": {**e["uhren"], **{str(g): m for g, m in neu.items()}}})
            for s in betroffen.values():
                # Ein uraltes Datum sorgt dafür, dass beide Zeiten neu ins Gerät geschrieben werden.
                s.update(seit=s.get("seit") or lo.text(nun), ein="2000-01-01T00:00", aus="2000-01-01T00:00")
            self.lege("schaltung", alle)
            self.uhr_falsch -= set(neu)

    def protokoll(self, nun):
        """Schreibt rund um einen Schaltpunkt mit, was das Gerät tut (journalctl)."""
        for raum, s in self.hole("schaltung", {}).items():
            zeiten = [lo.zeit(s[k]) for k in ("seit", "ein", "aus") if s.get(k)]
            if raum in self.schaltet and any(-2 * lo.MINUTE <= nun - t <= 10 * lo.MINUTE for t in zeiten):
                try:
                    ein, aus, ausgaenge = self.anlage.zustand(raum)
                    neu = f"Uhr ein {ein}, Uhr aus {aus}, Ausgänge {ausgaenge}"
                    for art, an in (("ein", ein), ("aus", aus)):
                        if s.get(art):
                            self.impulse.setdefault((raum, art, s[art]), []).append((nun, bool(an)))
                except (KeineAntwort, GeraeteFehler) as grund:
                    neu = str(grund)
                if neu != self.zuletzt.get(raum):
                    print(f"{nun:%H:%M:%S} {raum}: {neu}", flush=True)
                    self.zuletzt[raum] = neu

    def uhr_pruefen(self, raum, art, soll, nun):
        """Hat das Gerät zur geplanten Minute geschaltet? Sonst stimmt die eingetragene Uhrabweichung nicht."""
        gesehen = self.impulse.pop((raum, art, soll), [])
        geraet = lo.RAUM[raum]["geraet"]
        if any(an for _, an in gesehen):
            self.uhr_falsch.discard(geraet)
        # Nur urteilen, wenn die ganze Minute beobachtet wurde.
        elif gesehen and gesehen[0][0] <= lo.zeit(soll) and sum(0 <= (t - lo.zeit(soll)).total_seconds() <= 60 for t, _ in gesehen) >= 2:
            self.uhr_falsch.add(geraet)

    def sollwert_pruefen(self, raum, nun):
        """Passt das Ziel im Gerät zu den Heizzeiten der App?"""
        if self.betrieb != "live" or raum not in self.schaltet:
            return
        try:
            warm, heizt = self.anlage.warm(raum), self.heizt(raum, nun)
        except (KeineAntwort, GeraeteFehler):
            return
        self.warm_ohne[raum] = self.warm_ohne.get(raum, 0) + 1 if warm and not heizt else 0
        self.kalt_trotz[raum] = self.kalt_trotz.get(raum, 0) + 1 if heizt and not warm else 0
        if self.warm_ohne[raum]:
            self.warm_seit.setdefault(raum, nun)
        else:
            self.warm_seit.pop(raum, None)
        if self.kalt_trotz[raum]:
            self.kalt_seit.setdefault(raum, (nun, 0))
        else:
            self.kalt_seit.pop(raum, None)

    def warnungen(self, nun, e):
        """Was gerade nicht passt. Alles außer Kälte muss zweimal hintereinander auffallen."""
        texte, stumm = self.haus.warnungen(nun), {r["geraet"] for r in lo.RAEUME if self.ohne_antwort.get(r["id"], 0) >= 2}
        if stumm == {r["geraet"] for r in lo.RAEUME}:
            texte.append("Kein Steuergerät antwortet. Kabel am Heizungs-Rechner prüfen.")
        else:
            texte += [f"Gerät {g} antwortet nicht ({', '.join(r['name'] for r in lo.RAEUME if r['geraet'] == g)})" for g in sorted(stumm)]
        for r in lo.RAEUME:
            raum, name = r["id"], r["name"]
            mess = self.messungen(raum, nun - 15 * lo.MINUTE, nun)
            grad = f"{mess[-1][1]:.1f} °C".replace(".", ",") if mess else ""
            if mess and mess[-1][1] < FROST:
                texte.append(f"{name}: Frostgefahr ({grad})")
            if raum in e["gesperrt"]:
                continue
            if mess and FROST <= mess[-1][1] < self.abgesenkt.get(raum, ABGESENKT) - 1:
                texte.append(f"{name}: zu kalt ({grad})")
            if self.warm_ohne.get(raum, 0) >= 2:
                texte.append(f"{name}: heizt ohne Heizzeit")
            if self.kalt_trotz.get(raum, 0) >= 2:
                texte.append(f"{name}: heizt trotz Heizzeit nicht")
        if e["kalender"]["adresse"] and self.kal.get("fehler") and (not self.kal["zeit"] or nun - lo.zeit(self.kal["zeit"]) > lo.TAG):
            texte.append("Kalender lässt sich nicht abrufen")
        return texte + [f"Gerät {g}: Uhr geht anders als eingetragen" for g in sorted(self.uhr_falsch)]

    def messen(self, nun):
        for r in lo.RAEUME:
            raum = r["id"]
            try:
                if self.betrieb == "demo":
                    with self.sperre:
                        alt = self.messungen(raum, nun - lo.TAG, nun)
                        temp = self.anlage.schritt(raum, alt[-1][1] if alt else 18, self.heizt(raum, nun))
                else:
                    if not self.fest_gelesen:
                        self.fest, self.fest_gelesen = self.anlage.feste_zeiten(), True
                    temp = self.anlage.temperatur(raum)
                self.abgesenkt[raum] = self.anlage.absenkung(raum)
                self.stoerung.pop(raum, None)
                self.ohne_antwort[raum] = 0
            except (KeineAntwort, GeraeteFehler) as grund:
                self.stoerung[raum] = str(grund)
                self.ohne_antwort[raum] = self.ohne_antwort.get(raum, 0) + 1
                continue
            with self.sperre, self.db:
                self.db.execute("insert or replace into messung values (?, ?, ?)", (raum, lo.text(nun), round(temp, 2)))
            self.sollwert_pruefen(raum, nun)
        with self.sperre, self.db:
            werte = {**self.haus.messwerte(), "wind": self.haus.wind()}
            self.db.executemany("insert or replace into messung values (?, ?, ?)", [(k, lo.text(nun), w) for k, w in werte.items() if w is not None])

    def plan(self, raum, von, bis, e=None):
        e = e or self.einstellungen()
        if raum in e["gesperrt"]:
            return []
        return lo.bloecke(lo.vorkommen(self.heizzeiten(), von - lo.TAG, bis + lo.TAG), raum, e)

    def heizt(self, raum, nun):
        e = self.einstellungen()
        if raum not in self.schaltet:  # da gelten noch die festen Zeiten
            fenster = lo.feste_fenster(self.fest[raum], nun - lo.TAG, nun + lo.TAG, self.nachgang(raum, e))
            return any(a <= nun < b for a, b in fenster)
        return lo.aktiv(self.plan(raum, nun, nun, e), nun)

    def schalten(self, nun):
        with self.sperre:
            e = self.einstellungen()
            if e["kalender"]["auto"]:
                for v in self.vorschlaege(nun):
                    if v["klar"]:
                        self.uebernehmen({"id": v["id"], "raeume": v["raeume"]})
            if self.betrieb == "lesen":
                return
            alle = self.hole("schaltung", {})
            auftraege, neues = [], False
            for r in lo.RAEUME:
                raum, nach = r["id"], self.nachgang(r["id"], e)
                if raum not in self.schaltet:
                    continue
                alt = alle.get(raum, {"an": False, "ein": None, "aus": None})
                if raum not in e["gesperrt"] and nun - self.warm_seit.get(raum, nun) >= NOCHMAL_AUS:
                    # Das Ausschalten hat nicht gewirkt oder jemand hat am Taster eingeschaltet
                    alt = {**alt, "an": True, "seit": lo.text(nun)}
                    self.warm_seit[raum] = nun
                    print(f"{nun:%H:%M:%S} {raum}: heizt ohne Heizzeit, wird noch einmal ausgeschaltet", flush=True)
                kalt, versuche = self.kalt_seit.get(raum, (nun, 0))
                if versuche < VERSUCHE_EIN and nun - kalt >= NOCHMAL_EIN and self.heizt(raum, nun):
                    alt = {**alt, "an": False, "seit": lo.text(nun)}
                    self.kalt_seit[raum] = nun, versuche + 1
                    print(f"{nun:%H:%M:%S} {raum}: heizt trotz Heizzeit nicht, wird noch einmal eingeschaltet", flush=True)
                z = {"an": alt["an"], **{k: lo.zeit(alt[k]) if alt.get(k) else None for k in ("seit", "ein", "aus")}}
                neu = lo.naechster_schritt(z, self.plan(raum, nun, nun + 7 * lo.TAG, e), self.fest[raum], nun, nach)
                auftraege.append((raum, nach, alt, neu))
        for raum, nach, alt, neu in auftraege:
            fertig = {"an": neu["an"], "seit": lo.text(neu["seit"]) if neu["seit"] else None, "ein": alt["ein"], "aus": alt["aus"]}
            for art in ("ein", "aus"):
                soll = lo.text(neu[art]) if neu[art] else None
                if soll == alt[art]:
                    continue
                if alt[art]:
                    self.uhr_pruefen(raum, art, alt[art], nun)
                # Ohne Auftrag kommt derselbe Platzhalter hinein wie bisher: kurz nach
                # Mitternacht, und zwar am Vortag, also frühestens in sechs Tagen.
                leer = (nun - nach * lo.MINUTE - lo.TAG).replace(hour=0, minute=0 if art == "ein" else 2, second=0, microsecond=0)
                ziel = neu[art] - nach * lo.MINUTE if neu[art] else leer
                try:
                    ok = self.anlage.setze(raum, art, ziel)
                    if self.betrieb == "live":
                        print(f"{jetzt():%H:%M:%S} {raum}: Uhr {art} auf {ziel:%d.%m. %H:%M} (Gerätezeit) {'steht im Gerät' if ok else 'NICHT übernommen'}", flush=True)
                    if ok:
                        fertig[art] = soll
                        self.stoerung.pop("schalten " + raum, None)
                    else:
                        self.stoerung["schalten " + raum] = "Zeit wurde nicht übernommen"
                except (KeineAntwort, GeraeteFehler) as grund:
                    self.stoerung["schalten " + raum] = str(grund)
            if fertig != alle.get(raum):
                alle[raum], neues = fertig, True
        if neues:  # nur bei Änderungen schreiben, das schont den Speicher-Stick
            with self.sperre:
                self.lege("schaltung", alle)

    # --- Abfragen der App
    def stand(self, ab=0, tage=TAGE):
        """Alles für die Übersicht; ab = so viele Tage nach heute beginnt sie."""
        nun = jetzt()
        with self.sperre:
            e = self.einstellungen()
            heute = nun.replace(hour=0, minute=0, second=0, microsecond=0)
            tag0 = heute + timedelta(days=max(0, min(730, ab)))
            bis = tag0 + timedelta(days=tage)

            def liste(von, ende):
                return [{"id": v["id"], "titel": v["titel"], "raeume": v["raeume"], "woche": v.get("woche", False), "ab": v.get("ab", {}),
                         "woche_bis": v.get("woche_bis", ""), "von": lo.text(v["a"]), "bis": lo.text(v["b"])}
                        for v in lo.vorkommen(self.heizzeiten(), von, ende)]

            raeume = []
            for r in lo.RAEUME:
                raum, nach = r["id"], self.nachgang(r["id"], e)
                mess = self.messungen(raum, nun - lo.TAG, nun)
                bl = self.plan(raum, tag0, bis, e)
                raeume.append({
                    "id": raum, "name": r["name"], "hinweis": r.get("hinweis"), "geraet": r["geraet"], "abgesenkt": self.abgesenkt.get(raum), "temp": mess[-1][1] if mess else None,
                    "gemessen": lo.text(mess[-1][0]) if mess else None,
                    "heizt": self.heizt(raum, nun), "stoerung": self.stoerung.get(raum) or self.stoerung.get("schalten " + raum),
                    "bloecke": [[lo.text(b["a"]), lo.text(b["b"])] for b in bl if b["b"] > tag0 and b["a"] < bis],
                    "fest": [[lo.text(a), lo.text(b)] for a, b in lo.feste_fenster(self.fest[raum], tag0, bis, nach)] if raum not in self.schaltet else [],
                })
            kal = self.kalender_stand(e)
            e["kalender"]["adresse"] = ""
            return {
                "betrieb": self.betrieb, "beispiel": BEISPIEL, "kalender": kal, "schaltet": sorted(self.schaltet), "jetzt": lo.text(nun), "raeume": raeume,
                "tage": [str((tag0 + timedelta(days=i)).date()) for i in range(tage)],
                "vorkommen": liste(tag0, bis), "vorschau": liste(heute, heute + timedelta(days=e["kalender"]["vorschau"] + 1)),
                "heizzeiten": self.heizzeiten(), "vorschlaege": self.vorschlaege(nun),
                "warnungen": self.warnungen(nun, self.einstellungen()), "haus": self.haus.stand({r["id"]: r["name"] for r in lo.RAEUME}),
                "gruppen": self.hole("gruppen", GRUPPEN), "extra_raum": daten.EXTRA_RAUM, "einstellungen": e, "apk": APK.exists(), "pin": bool(self.hole("pin")),
            }

    def paket(self):
        """Alles, was die App ohne Verbindung braucht: Stand, Heizplan der nächsten Wochen, Kurven."""
        s = self.stand(0, VORRAT)
        return {
            "stand": self.stand(),
            "plan": {"tage": s["tage"], "vorkommen": s["vorkommen"], "raeume": {r["id"]: {"bloecke": r["bloecke"], "fest": r["fest"]} for r in s["raeume"]}},
            "kurven": {r: {str(n): self.verlauf(r, n) for n in (24, 72, 168)} for r in (*lo.RAUM, *hs.MESSWERTE)},
        }

    def verlauf(self, raum, stunden):
        if raum not in lo.RAUM and raum not in hs.MESSWERTE:
            raise Fehler("Diesen Raum gibt es nicht")
        nun, stunden = jetzt(), max(1, min(24 * 30, stunden))
        if raum in hs.MESSWERTE:
            von = nun - timedelta(hours=stunden)
            with self.sperre:
                mess = self.messungen(raum, von, nun)
            return {"raum": raum, "von": lo.text(von), "bis": lo.text(nun), "bloecke": [], "zeiten": [],
                    "punkte": [[lo.text(t), w] for t, w in mess[::max(1, len(mess) // 400)]]}
        with self.sperre:
            e, nach = self.einstellungen(), self.nachgang(raum, self.einstellungen())
            von = nun - timedelta(hours=stunden)
            vork, bl = [], []
            if raum in self.schaltet:  # sonst nur zur Probe eingetragen, hat nicht geheizt
                vork = [v for v in lo.vorkommen(self.heizzeiten(), von, nun) if raum in v["raeume"]]
                bl = [b for b in self.plan(raum, von, nun, e) if b["b"] > von and b["a"] < nun]
            fenster = lo.feste_fenster(self.fest[raum], von, nun, nach) if raum not in self.schaltet else []
            zeiten = [{"titel": "Feste Zeit", "fest": True, "a": a, "b": b} for a, b in fenster] + vork
            mess = self.messungen(raum, von, nun)
            return {
                "raum": raum, "von": lo.text(von), "bis": lo.text(nun),
                "punkte": [[lo.text(t), w] for t, w in mess[::max(1, len(mess) // 400)]],
                "bloecke": [[lo.text(b["a"]), lo.text(b["b"])] for b in bl],
                "zeiten": lo.auswertung(mess, zeiten),
            }

    # --- Änderungen aus der App
    def _raeume(self, d):
        raeume = d.get("raeume")
        if not isinstance(raeume, list) or not raeume or any(r not in lo.RAUM for r in raeume):
            raise Fehler("Bitte mindestens einen Raum wählen")
        return list(dict.fromkeys(raeume))

    def speichern(self, d, kal=False):
        """kal: aus dem Kalender übernommen, folgt ihm bei Änderungen."""
        try:
            von, bis = lo.zeit(d["von"]), lo.zeit(d["bis"])
        except (KeyError, TypeError, ValueError):
            raise Fehler("Datum oder Uhrzeit fehlt") from None
        if not von < bis <= von + lo.TAG:
            raise Fehler("Das Ende muss nach dem Beginn liegen")
        woche_bis = str(d.get("woche_bis") or "") if d.get("woche") else ""
        if woche_bis:
            try:
                ende = datetime.strptime(woche_bis, "%Y-%m-%d").date()
            except ValueError:
                raise Fehler("Das Enddatum der Wiederholung ist ungültig") from None
            if ende < von.date():
                raise Fehler("Die Wiederholung muss nach dem ersten Tag enden")
            woche_bis = str(ende)
        neu = {"id": str(d.get("id") or f"h{time.time_ns()}"), "titel": str(d.get("titel") or "Ohne Titel")[:80],
               "raeume": self._raeume(d), "von": lo.text(von), "bis": lo.text(bis),
               "woche": bool(d.get("woche")), "woche_bis": woche_bis, "trennen": bool(d.get("trennen"))}
        alt = next((h for h in self.heizzeiten() if h["id"] == neu["id"]), {})
        # Vor dem Eintragen wurde nicht geheizt. Was schon läuft, behält beim Ändern seinen Beginn.
        nun, e, neu["ab"] = jetzt(), self.einstellungen(), {}
        bleibt = alt and (alt["von"] == neu["von"] or alt.get("woche") or nun < lo.zeit(alt["bis"]))
        for r in neu["raeume"]:
            lief = bleibt and r in alt["raeume"] and lo.zeit(alt["von"]) - timedelta(minutes=e["raum_vor"].get(r, e["vor"])) <= nun
            if not lief:
                neu["ab"][r] = lo.text(nun)
            elif r in alt.get("ab", {}):
                neu["ab"][r] = alt["ab"][r]
        # Wer die Zeit von Hand ändert, löst die Heizzeit vom Kalender.
        if not neu["woche"] and (kal or alt.get("kal") and (alt["von"], alt["bis"]) == (neu["von"], neu["bis"])):
            neu["kal"] = True
        self.lege(self.liste, [h for h in self.heizzeiten() if h["id"] != neu["id"]] + [neu])

    def loeschen(self, d):
        self.lege(self.liste, [h for h in self.heizzeiten() if h["id"] != d.get("id")])

    def uebernehmen(self, d):
        v = next((v for v in self.vorschlaege(jetzt()) if v["id"] == d.get("id")), None)
        if not v:
            raise Fehler("Diesen Vorschlag gibt es nicht mehr")
        raeume = self._raeume(d)
        self.speichern({**v, "raeume": raeume, "trennen": d.get("trennen")}, kal=v["id"].startswith("kal-"))
        self.ablehnen(d)
        if d.get("merken"):
            e = self.einstellungen()
            regeln = [r for r in e["kalender"]["regeln"] if r["text"] != v["titel"]]
            e["kalender"]["regeln"] = regeln + [{"text": v["titel"], "raeume": raeume}]
            self.lege("einstellungen", e)

    def ablehnen(self, d):
        self.lege("erledigt", (self.hole("erledigt", []) + [str(d.get("id"))])[-500:])

    def gruppen(self, d):
        gruppen = d.get("gruppen")
        if not isinstance(gruppen, list):
            raise Fehler("Gruppen fehlen")
        self.lege("gruppen", [{"id": str(g["id"]), "name": str(g["name"])[:60], "raeume": [r for r in g["raeume"] if r in lo.RAUM]} for g in gruppen])

    def absenken(self, d):
        raum, grad = d.get("raum"), d.get("grad")
        if raum not in lo.RAUM or type(grad) not in (int, float) or not ab.KLEIN <= grad <= ab.GROSS or grad * 2 % 1:
            raise Fehler(f"Möglich sind {ab.KLEIN} bis {ab.GROSS} °C in halben Grad")
        if self.betrieb == "lesen":
            raise Fehler("Nur Überwachung, ändern geht nicht")
        try:
            self.abgesenkt[raum] = ist = self.anlage.absenkung(raum, grad)
        except (KeineAntwort, GeraeteFehler) as grund:
            raise Fehler("Das Steuergerät antwortet nicht") from grund
        print(f"{jetzt():%H:%M:%S} Absenktemperatur {raum}: {ist} °C", flush=True)
        if abs(ist - grad) > 0.1:
            raise Fehler("Das Steuergerät hat den Wert nicht übernommen")

    def licht(self, d):
        """Ein Licht (name) oder alle einer Gruppe schalten."""
        gruppe, an = d.get("gruppe"), d.get("an")
        teile = [t for t in dict(hs.LICHT).get(gruppe, ()) if t[3]]  # ohne Merker: nur Anzeige
        if not teile or not isinstance(an, bool):
            raise Fehler("Dieses Licht gibt es nicht")
        if self.betrieb == "lesen":
            raise Fehler("Nur Überwachung, schalten geht nicht")
        if "name" in d:
            teile = [t for t in teile if t[0] == d["name"]]
        else:
            teile = [t for t in teile if (t[1], t[3]) not in hs.NICHT_BEI_ALLE]
        if not teile:
            raise Fehler("Dieses Licht gibt es nicht")
        try:
            ist = self.anlage.licht([(g, m, an) for _, g, _, m in teile])
        except (KeineAntwort, GeraeteFehler) as grund:
            raise Fehler("Das Steuergerät antwortet nicht") from grund
        nun = jetzt()
        for g, roh in ist.items():
            self.haus.melde(g, nun, {"q": roh["q"], "s": roh["s"]})
        self.lege("haus", self.haus.speicherbar())
        falsch = [(name, hs.BLEIBT_AN.get((g, m)) if not an else None) for name, g, a, m in teile if self.haus.ist((g, a)) != an]
        print(f"{nun:%H:%M:%S} Licht {gruppe} {d.get('name', 'alle')} {'an' if an else 'aus'}{f', nicht geschaltet: {falsch}' if falsch else ''}", flush=True)
        if falsch:
            raise Fehler("; ".join(f"{name} bleibt an, weil {grund}" if grund else f"{name} ließ sich nicht schalten" for name, grund in falsch))

    def fahren(self, d):
        """Einen Antrieb (name) oder alle Jalousien fahren oder anhalten."""
        wort = d.get("richtung")
        ziele = [a for a in hs.ANTRIEBE if (a[0] == d["name"] if "name" in d else a[0] in hs.JALOUSIEN)]
        if not ziele or wort != "stopp" and wort not in ziele[0][4]:
            raise Fehler("Das geht hier nicht")
        if self.betrieb == "lesen":
            raise Fehler("Nur Überwachung, schalten geht nicht")
        richtung = None if wort == "stopp" else ziele[0][4].index(wort)
        if richtung == 1 and ziele[0][0] in hs.JALOUSIEN and self.haus.sturm:
            raise Fehler("Sturmschutz: Die Jalousien bleiben oben")
        self._ausgefuehrt(lambda: self.anlage.fahre([(a[0], richtung) for a in ziele]), f"{d.get('name', 'Alle Jalousien')} {wort}")
        falsch = [name for name, g, auf, ab, _ in ziele
                  if [bool(self.haus.ist((g, a))) for a in (auf, ab)] != [richtung == 0, richtung == 1]]
        if falsch:
            raise Fehler(", ".join(falsch) + (" hält nicht an" if richtung is None else " fährt nicht"))

    def fenster_zu(self, d):
        if self.betrieb == "lesen":
            raise Fehler("Nur Überwachung, schalten geht nicht")
        self._ausgefuehrt(self.anlage.fenster_zu, "Fenster zu")
        offen = [name for name, g, a in hs.FENSTER if self.haus.ist((g, a))]
        if offen:
            raise Fehler("Nicht geschlossen: " + ", ".join(offen))

    def _ausgefuehrt(self, befehl, was):
        """Führt einen Schaltbefehl aus und übernimmt die zurückgelesenen Ausgänge."""
        try:
            ist = befehl()
        except (KeineAntwort, GeraeteFehler) as grund:
            print(f"{jetzt():%H:%M:%S} {was}: {grund}", flush=True)
            raise Fehler("Das Steuergerät antwortet nicht wie erwartet") from grund
        nun = jetzt()
        for g, roh in ist.items():
            self.haus.melde(g, nun, {"q": roh["q"], "s": roh["s"]})
        self.lege("haus", self.haus.speicherbar())
        print(f"{nun:%H:%M:%S} {was}", flush=True)

    def einstellen(self, d):
        e = self.einstellungen()
        grenzen = {"vor": (0, 480), "nach": (-120, 240), "bruecke_min": (0, 360)}
        for k, (klein, gross) in grenzen.items():
            if k in d:
                e[k] = max(klein, min(gross, int(d[k])))
        if "bruecke" in d:
            e["bruecke"] = bool(d["bruecke"])
        if "gesperrt" in d:
            e["gesperrt"] = [r for r in lo.RAUM if r in d["gesperrt"]]
        if "raum_vor" in d:
            e["raum_vor"] = {r: max(0, min(480, int(m))) for r, m in d["raum_vor"].items() if r in lo.RAUM}
        if "uhren" in d:
            e["uhren"] = {str(int(g)): (int(m) + 5040) % 10080 - 5040 for g, m in d["uhren"].items() if 3 <= int(g) <= 8}
        if "kalender" in d:
            k, n = e["kalender"], d["kalender"]
            if n.get("art") in ("outlook", "google", "ics"):
                k["art"] = n["art"]
            if "adresse" in n:
                try:
                    k["adresse"] = ka.adresse_pruefen(str(n["adresse"])) if n["adresse"] else ""
                except ka.KalenderFehler as grund:
                    raise Fehler(str(grund)) from None
            if "abgleich" in n:
                k["abgleich"] = max(5, min(1440, int(n["abgleich"])))
            if "vorschau" in n:
                k["vorschau"] = max(1, min(30, int(n["vorschau"])))
            if "auto" in n:
                k["auto"] = bool(n["auto"])
            if "regeln" in n:
                k["regeln"] = [{"text": str(r["text"])[:60], "raeume": [x for x in r["raeume"] if x in lo.RAUM]} for r in n["regeln"]]
        self.lege("einstellungen", e)
        if "adresse" in d.get("kalender", {}):
            self.kal_laeuft = bool(e["kalender"]["adresse"])
            if self.kal_laeuft:
                self.kal_wecker.set()
            else:
                self.kal = {}
                self.lege("kalender_abruf", None)


def handler(z):
    aktionen = {
        "/api/heizzeit": z.speichern, "/api/heizzeit/loeschen": z.loeschen, "/api/vorschlag/uebernehmen": z.uebernehmen,
        "/api/vorschlag/ablehnen": z.ablehnen, "/api/gruppen": z.gruppen, "/api/einstellungen": z.einstellen,
        "/api/licht": z.licht, "/api/fahren": z.fahren, "/api/fenster/zu": z.fenster_zu, "/api/absenkung": z.absenken, "/api/kalender/abrufen": z.kalender_jetzt,
    }

    def ab(u):
        return int(parse_qs(u.query).get("ab", ["0"])[0])

    keks = f"easy_{z.betrieb}"  # Demo und Betrieb laufen auf demselben Rechner

    class Handler(BaseHTTPRequestHandler):
        def erlaubt(self):
            """Ohne gültige Anmeldung gibt es nur die leere Seite und die App zum Herunterladen."""
            teile = (t.strip().partition("=") for t in self.headers.get("Cookie", "").split(";"))
            if z.darf(next((wert for name, _, wert in teile if name == keks), "")):
                return True
            self.sende(401, {"fehler": "PIN nötig"})
            return False

        def anmeldung(self, funktion, inhalt):
            """Führt funktion aus und gibt dem Gerät den neuen Schlüssel mit."""
            try:
                schluessel = funktion()
                self.sende(200, inhalt(), Set_Cookie=f"{keks}={schluessel}; Path=/; Max-Age=34560000; HttpOnly; SameSite=Strict")
            except Fehler as grund:
                self.sende(400, {"fehler": str(grund)})
            except (ValueError, KeyError, TypeError, AttributeError):
                self.sende(400, {"fehler": "Ungültige Eingabe"})

        def sende(self, code, inhalt, typ="application/json; charset=utf-8", **kopf):
            if not isinstance(inhalt, bytes):
                inhalt = json.dumps(inhalt, ensure_ascii=False).encode()
            self.send_response(code)
            self.send_header("Content-Type", typ)
            self.send_header("Content-Length", str(len(inhalt)))
            self.send_header("Cache-Control", "no-cache")
            self.send_header("X-Content-Type-Options", "nosniff")
            for k, v in kopf.items():
                self.send_header(k.replace("_", "-"), v)
            self.end_headers()
            self.wfile.write(inhalt)

        def do_GET(self):
            u = urlparse(self.path)
            if u.path in DATEIEN:
                name, typ = DATEIEN[u.path]
                inhalt = (WEB / name).read_bytes()
                marke = f'"{hashlib.sha256(inhalt).hexdigest()[:16]}"'
                if self.headers.get("If-None-Match") == marke:
                    self.send_response(304)
                    self.send_header("ETag", marke)
                    self.send_header("Cache-Control", "no-cache")
                    self.end_headers()
                    return None
                self.sende(200, inhalt, typ, ETag=marke)
            elif u.path == "/easy-heizung.apk" and APK.exists():
                self.sende(200, APK.read_bytes(), "application/vnd.android.package-archive", Content_Disposition='attachment; filename="easy-Heizung.apk"')
            elif u.path == "/qr.svg":
                # Führt zum Herunterladen, unter der Adresse, mit der die Seite geöffnet wurde.
                rechner = self.headers.get("Host", "")
                if len(rechner) > 80 or not all(z.isalnum() or z in ".:-[]" for z in rechner):
                    return self.sende(400, {"fehler": "Ungültige Anfrage"})
                self.sende(200, qr.svg(f"http://{rechner}/easy-heizung.apk").encode(), "image/svg+xml")
            elif u.path.startswith("/api/") and not self.erlaubt():
                return None
            elif u.path == "/api/stand":
                self.antworte(lambda: z.stand(ab(u)))
            elif u.path == "/api/sicherung":
                self.sende(200, z.sichern(), "application/octet-stream", Content_Disposition=f'attachment; filename="easy-Heizung_{jetzt():%Y-%m-%d}.db"')
            elif u.path == "/api/paket":
                self.antworte(z.paket)
            elif u.path == "/api/verlauf":
                q = parse_qs(u.query)
                self.antworte(lambda: z.verlauf(q.get("raum", [""])[0], int(q.get("stunden", ["24"])[0])))
            else:
                self.sende(404, {"fehler": "Nicht gefunden"})

        def do_POST(self):
            u = urlparse(self.path)
            aktion = aktionen.get(u.path)
            laenge = int(self.headers.get("Content-Length") or 0)
            if u.path == "/api/sicherung" and self.headers.get_content_type() == "application/octet-stream" and laenge <= 100_000_000:
                if not self.erlaubt():
                    return None
                daten = self.rfile.read(laenge)

                def spiele_ein():
                    z.einspielen(daten)
                    return z.stand()

                return self.antworte(spiele_ein)
            # Nur JSON: So kann keine fremde Webseite heimlich Formulare hierher schicken.
            if not (aktion or u.path in ("/api/anmelden", "/api/pin")) or laenge > 100_000 or self.headers.get_content_type() != "application/json":
                return self.sende(400, {"fehler": "Ungültige Anfrage"})
            roh = self.rfile.read(laenge)
            if u.path == "/api/anmelden":
                return self.anmeldung(lambda: z.anmelden(json.loads(roh)), lambda: {})
            if not self.erlaubt():
                return None
            if u.path == "/api/pin":
                return self.anmeldung(lambda: z.pin_setzen(json.loads(roh)), lambda: z.stand(ab(u)))

            def tue():
                with z.sperre:
                    aktion(json.loads(roh))
                return z.stand(ab(u))

            self.antworte(tue)

        def antworte(self, funktion):
            try:
                self.sende(200, funktion())
            except Fehler as grund:
                self.sende(400, {"fehler": str(grund)})
            except (ValueError, KeyError, TypeError, AttributeError):
                self.sende(400, {"fehler": "Ungültige Eingabe"})

        def log_message(self, *a):
            pass

    return Handler


def belegt(dienst):
    """Läuft noch ein anderer Dienst, der das Kabel benutzt?"""
    return subprocess.run(["systemctl", "is-active", "-q", dienst]).returncode == 0


def main():
    p = argparse.ArgumentParser(description="easy-Heizung")
    p.add_argument("--betrieb", choices=("demo", "lesen", "live"), default="demo")
    p.add_argument("--anschluss", default="/dev/ttyS0")
    p.add_argument("--port", type=int, default=8080)
    p.add_argument("--adresse", default="0.0.0.0", help="127.0.0.1 = nur dieser Rechner")
    p.add_argument("--daten", type=Path, default=Path.home() / "easy-heizung-daten")
    p.add_argument("--nur", metavar="RAUM", nargs="+", choices=sorted(lo.RAUM), help="im Live-Betrieb nur diese Räume schalten")
    p.add_argument("--warte-auf", metavar="DIENST", help="das Kabel erst benutzen, wenn dieser Dienst beendet ist")
    p.add_argument("--pin-loeschen", action="store_true", help="PIN vergessen: entfernt sie und beendet sich")
    o = p.parse_args()
    if o.pin_loeschen:
        Zentrale(o.betrieb, None, o.daten).pin_loeschen()
        return print("PIN entfernt")
    if o.betrieb == "live" and BEISPIEL:
        p.error("Zum Schalten wird mein_haus.py gebraucht, das Beispielhaus passt zu keiner echten Anlage")
    anlage = DemoAnlage() if o.betrieb == "demo" else EasyAnlage(o.anschluss, o.betrieb == "live")
    zentrale = Zentrale(o.betrieb, anlage, o.daten, o.nur)

    def hintergrund():
        while o.warte_auf and belegt(o.warte_auf):
            time.sleep(5)
        threading.Thread(target=zentrale.beobachte, daemon=True).start()
        zentrale.laufe()

    threading.Thread(target=hintergrund, daemon=True).start()
    threading.Thread(target=zentrale.kalender_laufe, daemon=True).start()
    server = ThreadingHTTPServer((o.adresse, o.port), handler(zentrale))
    print(f"easy-Heizung läuft auf Port {o.port}, Betriebsart: {o.betrieb}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    sys.exit(main())
