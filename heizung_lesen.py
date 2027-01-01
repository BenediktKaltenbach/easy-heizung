"""Lesetest fuer Heizungssteuerungen mit Moeller/Eaton easy800.

Dieses Programm LIEST nur. Es kennt keinen Schreibbefehl und kann deshalb
weder Heizzeiten noch Ausgaenge oder das Programm der Geraete veraendern.

    python heizung_lesen.py              zeigt die vorhandenen Anschluesse
    python heizung_lesen.py COM3         liest ueber COM3
    python heizung_lesen.py /dev/ttyUSB0 dasselbe auf dem Raspberry Pi

Benoetigt einmalig:  python -m pip install pyserial

Alles Gesendete und Empfangene steht danach in protokoll.txt.

Telegramm:
  Anfrage: 'E' | Laenge | Art<<5 + Geraet | 0 | Objekt | Index (2) | CRC (2)
  Antwort: 'e' | Laenge | Fehler | Folgeteile | Daten ... | CRC (2)
"""

import argparse
import struct
import sys
import time
from datetime import datetime
from pathlib import Path

from haus_daten import daten

LESEN = 0
WEITERLESEN = 4  # holt den Rest einer langen Antwort ab
NUR_LESEN = (LESEN, WEITERLESEN)

OBJ_AUSGAENGE = 0x01
OBJ_BAUSTEIN = 0x10
OBJ_PROGRAMMINFO = 0x18
OBJ_VERZEICHNIS = 0x23
OBJ_GERAETETYP = 0x80

WOCHENUHR = 0x1C  # HW
SKALIERUNG = 0x29  # LS

FEHLER_UNBEKANNTES_OBJEKT = 6
BAUDRATEN = (9600, 19200, 4800, 38400, 57600)
TAGE = ("So", "Mo", "Di", "Mi", "Do", "Fr", "Sa")

# Raum, Geraet, PC-Uhr "Ein", PC-Uhr "Aus", Temperatur-Baustein, feste Uhren
RAEUME = tuple((r["name"], r["geraet"], r["ein"], r["aus"], r["fuehler"], r["fest"]) for r in daten.RAEUME)


class KeineAntwort(Exception):
    pass


class GeraeteFehler(Exception):
    def __init__(self, code):
        super().__init__(f"Gerät meldet Fehler {code}")
        self.code = code


def crc16(daten):
    crc = 0
    for byte in daten:
        crc ^= byte
        for _ in range(8):
            crc = (crc >> 1) ^ 0xA001 if crc & 1 else crc >> 1
    return crc


def anfrage(art, geraet, objekt, index, wiederholung=False):
    if art not in NUR_LESEN:
        raise ValueError("Dieses Programm darf nur lesen")
    if not 0 <= geraet <= 8:
        raise ValueError("Gerätenummer muss 0 bis 8 sein")
    befehl = art << 5 | geraet | (0x10 if wiederholung else 0)
    rumpf = struct.pack("<BBBBH", 7, befehl, 0, objekt, index)
    return b"E" + rumpf + struct.pack("<H", crc16(rumpf))


class Easy:
    def __init__(self, anschluss, protokoll=lambda text: None, versuche=3):
        self.anschluss = anschluss
        self.protokoll = protokoll
        self.versuche = versuche
        self.typen = {}
        self.verzeichnisse = {}

    def _antwort(self):
        kopf = self.anschluss.read(2)
        if len(kopf) < 2:
            self.protokoll(f"  <- {kopf.hex(' ') or '(nichts)'}")
            raise KeineAntwort("keine Antwort")
        if kopf[0] != 0x65 or not 5 <= kopf[1] <= 0x57:
            rest = self.anschluss.read(64)
            self.protokoll(f"  <- unerwartet: {(kopf + rest).hex(' ')}")
            raise KeineAntwort("unverständliche Antwort")
        rest = self.anschluss.read(kopf[1])
        self.protokoll(f"  <- {(kopf + rest).hex(' ')}")
        if len(rest) < kopf[1]:
            raise KeineAntwort("Antwort unvollständig")
        if crc16(kopf[1:] + rest[:-2]) != struct.unpack("<H", rest[-2:])[0]:
            raise KeineAntwort("Prüfsumme falsch")
        return rest[0], rest[1], rest[2:-2]

    def _austausch(self, art, geraet, objekt, index):
        """Sendet eine Leseanfrage und liefert (Folgeteile, Daten)."""
        for versuch in range(self.versuche):
            telegramm = anfrage(art, geraet, objekt, index, versuch > 0)
            self.anschluss.reset_input_buffer()
            self.protokoll(f"  -> {telegramm.hex(' ')}")
            self.anschluss.write(telegramm)
            try:
                fehler, folgeteile, daten = self._antwort()
            except KeineAntwort:
                if versuch + 1 == self.versuche:
                    raise
                time.sleep(0.5)
                continue
            if fehler:
                raise GeraeteFehler(daten[0] if daten else fehler)
            return folgeteile, daten

    def lies(self, geraet, objekt, index=0):
        folgeteile, daten = self._austausch(LESEN, geraet, objekt, index)
        for _ in range(16):
            if not folgeteile:
                return daten
            folgeteile, teil = self._austausch(
                WEITERLESEN, geraet, objekt, index | 0x8000
            )
            daten += teil
        raise KeineAntwort("Antwort endet nicht")

    def geraetetyp(self, geraet):
        """1 = ältere Geräte ohne direkten Zugriff auf Bausteine."""
        if geraet not in self.typen:
            try:
                daten = self.lies(geraet, OBJ_GERAETETYP)
                self.typen[geraet] = struct.unpack_from("<H", daten)[0]
            except GeraeteFehler as fehler:
                if fehler.code != FEHLER_UNBEKANNTES_OBJEKT:
                    raise
                self.typen[geraet] = 1
        return self.typen[geraet]

    def _verzeichnis(self, geraet):
        """Liest bei älteren Geräten alle Bausteine der Reihe nach."""
        if geraet not in self.verzeichnisse:
            info = self.lies(geraet, OBJ_PROGRAMMINFO)
            anzahl = struct.unpack_from("<H", info, 0x34)[0] // 4
            bausteine = {}
            for nummer in range(1, anzahl):
                roh = self.lies(geraet, OBJ_VERZEICHNIS, nummer)
                if len(roh) < 12:
                    continue
                kopf, kopf2 = struct.unpack_from("<II", roh)
                schluessel = (kopf >> 4 & 0x3F, (kopf >> 10 & 0x7F) + 1)
                felder = (kopf >> 23 & 0xF) + (kopf >> 27 & 0xF)
                werte = roh[12 + 4 * felder : 12 + 8 * felder]
                modus = bytes((kopf >> 19 & 0xF, 0, kopf2 & 0x1F, 0))
                bausteine[schluessel] = roh[8:12] + modus + werte
            self.verzeichnisse[geraet] = bausteine
        return self.verzeichnisse[geraet]

    def baustein(self, geraet, art, nummer):
        if self.geraetetyp(geraet) == 1:
            try:
                return self._verzeichnis(geraet)[art, nummer]
            except KeyError:
                raise KeineAntwort("Baustein nicht vorhanden") from None
        return self.lies(geraet, OBJ_BAUSTEIN, art << 8 | nummer)

    def schaltzeit(self, geraet, nummer):
        """Einschaltpunkt von Kanal 1 einer Wochenuhr."""
        daten = self.baustein(geraet, WOCHENUHR, nummer)
        return zeit_text(struct.unpack_from("<H", daten, 8)[0])

    def kanaele(self, geraet, nummer):
        """Belegte Kanäle einer Wochenuhr als (Beginn, Ende)."""
        daten = self.baustein(geraet, WOCHENUHR, nummer)
        paare = (struct.unpack_from("<HH", daten, 8 + 4 * k) for k in range(4))
        return [paar for paar in paare if not ist_leer(*paar)]

    def temperatur(self, geraet, nummer):
        daten = self.baustein(geraet, SKALIERUNG, nummer)
        return struct.unpack_from("<i", daten, 28)[0]


def zeit_text(wert):
    tag, stunde, minute = wert >> 11, wert >> 6 & 0x1F, wert & 0x3F
    if tag > 6 or stunde > 23 or minute > 59:
        return f"? ({wert:04x})"
    return f"{TAGE[tag]} {stunde:02}:{minute:02}"


def ist_leer(beginn, ende):
    """Die Geräte melden unbenutzte Kanäle als ffff.

    Zur Sicherheit gilt auch 00:00 - 00:00 am gleichen Tag als leer.
    """
    return beginn == ende and (beginn == 0xFFFF or beginn & 0x7FF == 0)


def kanal_text(beginn, ende):
    """Üblich ist ein Impuls von einer Minute; alles andere wird gezeigt."""
    text = zeit_text(beginn)
    minuten = [(wert >> 6 & 0x1F) * 60 + (wert & 0x3F) for wert in (beginn, ende)]
    if beginn >> 11 == ende >> 11 and minuten[1] == minuten[0] + 1:
        return text
    return f"{text} (bis {zeit_text(ende)})"


def feste_zeiten(easy, geraet, uhren):
    """Schaltzeiten mehrerer Uhren, von Montag bis Sonntag sortiert."""
    kanaele, fehler = [], []
    for nummer in uhren:
        try:
            kanaele += easy.kanaele(geraet, nummer)
        except (KeineAntwort, GeraeteFehler) as grund:
            fehler.append(f"[HW{nummer:02}: {grund}]")
        except struct.error:
            fehler.append(f"[HW{nummer:02}: Antwort zu kurz]")
    kanaele.sort(key=lambda k: (((k[0] >> 11) - 1) % 7, k[0] & 0x7FF))
    return ", ".join([kanal_text(*k) for k in kanaele] + fehler) or "keine"


def versuche_zu_lesen(funktion, *argumente):
    try:
        return str(funktion(*argumente))
    except (KeineAntwort, GeraeteFehler) as fehler:
        return f"[{fehler}]"
    except struct.error:
        return "[Antwort zu kurz]"


def oeffne(serial, name, baud):
    anschluss = serial.Serial()
    anschluss.port = name
    anschluss.baudrate = baud  # Voreinstellung ist 8N1, wie beim Original
    anschluss.timeout = 1.0
    anschluss.write_timeout = 2.0
    # So stellt es auch der OPC-Server ein, vermutlich wegen der
    # Stromversorgung des Kabels.
    anschluss.rts = True
    anschluss.dtr = False
    anschluss.open()
    time.sleep(0.5)
    return anschluss


def finde_geraet(serial, name, raten, protokoll):
    for baud in raten:
        print(f"Versuche {baud} Baud ... ", end="", flush=True)
        protokoll(f"--- {baud} Baud")
        anschluss = oeffne(serial, name, baud)
        easy = Easy(anschluss, protokoll, versuche=2)
        try:
            typ = easy.geraetetyp(0)
        except KeineAntwort as fehler:
            print(fehler)
        except GeraeteFehler as fehler:
            print(f"Antwort erhalten ({fehler})")
            return easy
        else:
            print(f"Antwort erhalten (Gerätetyp {typ})")
            return easy
        anschluss.close()
    return None


def zeige_werte(easy):
    ausgaenge = versuche_zu_lesen(lambda: easy.lies(0, OBJ_AUSGAENGE).hex(" "))
    print(f"\nAusgänge des angeschlossenen Geräts (roh): {ausgaenge}\n")
    print("Vom PC gesetzte Zeiten und Temperatur:")
    print(f"{'Raum':<20}{'Gerät':<8}{'22 °C ab':<16}{'18 °C ab':<16}Temperatur")
    erreichbar = {}
    for raum, geraet, ein, aus, temp, _ in RAEUME:
        if geraet not in erreichbar:
            erreichbar[geraet] = versuche_zu_lesen(easy.geraetetyp, geraet)
        if erreichbar[geraet].startswith("["):
            print(f"{raum:<20}{geraet:<8}{erreichbar[geraet]}")
            continue
        werte = (
            versuche_zu_lesen(easy.schaltzeit, geraet, ein),
            versuche_zu_lesen(easy.schaltzeit, geraet, aus),
            versuche_zu_lesen(easy.temperatur, geraet, temp),
        )
        print(f"{raum:<20}{geraet:<8}{werte[0]:<16}{werte[1]:<16}{werte[2]}")

    print("\nFeste Heizzeiten in den Geräten:")
    for raum, geraet, _, _, _, (warm, kalt) in RAEUME:
        if erreichbar[geraet].startswith("["):
            print(f"{raum} (Gerät {geraet}): {erreichbar[geraet]}")
            continue
        print(f"{raum} (Gerät {geraet})")
        print(f"  22 °C ab: {feste_zeiten(easy, geraet, warm)}")
        print(f"  18 °C ab: {feste_zeiten(easy, geraet, kalt)}")


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="Liest die Heizungssteuerung aus.")
    parser.add_argument("anschluss", nargs="?", help="z. B. COM3 oder /dev/ttyUSB0")
    parser.add_argument("--baud", type=int, help="nur diese Geschwindigkeit versuchen")
    optionen = parser.parse_args()

    try:
        import serial
        from serial.tools import list_ports
    except ImportError:
        print("Es fehlt pyserial. Bitte einmal ausführen:")
        print("  python -m pip install pyserial")
        return 1

    if not optionen.anschluss:
        ports = list(list_ports.comports())
        print("Gefundene Anschlüsse:" if ports else "Kein serieller Anschluss gefunden.")
        for port in ports:
            print(f"  {port.device}: {port.description}")
        return 0

    pfad = Path(__file__).with_name("protokoll.txt")
    with pfad.open("a", encoding="utf-8") as datei:

        def protokoll(text):
            datei.write(f"{datetime.now():%H:%M:%S.%f} {text}\n")

        protokoll(f"=== {datetime.now():%d.%m.%Y} {optionen.anschluss}")
        raten = (optionen.baud,) if optionen.baud else BAUDRATEN
        try:
            easy = finde_geraet(serial, optionen.anschluss, raten, protokoll)
            if easy is None:
                print("\nKein Gerät hat geantwortet. Kabel und Anschluss prüfen.")
                return 2
            try:
                zeige_werte(easy)
            finally:
                easy.anschluss.close()
        except serial.SerialException as fehler:
            print(f"\nProblem mit dem Anschluss: {fehler}")
            return 1
        finally:
            print(f"\nProtokoll: {pfad}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
