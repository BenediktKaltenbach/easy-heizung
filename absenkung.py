"""Zieltemperatur im abgesenkten Zustand ansehen oder ändern.

    python3 absenkung.py cafe          nur ansehen
    python3 absenkung.py cafe 17       auf 17 Grad stellen und zurücklesen

Vorher die App anhalten, das Kabel verträgt nur ein Programm.
"""

import struct
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent / "serial"))
import heizung_lesen as hl
from logik import RAUM

FELD_Y1 = 4  # unterer Wert der Skalierung
KLEIN, GROSS = 12, 20  # Grad, mehr lässt die App nicht zu
STANDARD = 396  # 19,4 Grad, so stand es ursprünglich im Gerät


def telegramm(geraet, baustein, wert):
    """'E' | Länge | 1<<5 + Gerät | 0 | 0x10 | Baustein, 0x29 | 1, Feld | Wert (4) | CRC"""
    if not (3 <= geraet <= 8 and baustein in (3, 7) and 240 <= wert <= STANDARD + 14):
        raise ValueError("Nicht erlaubt")
    rumpf = struct.pack("<BBBBHBBi", 13, 1 << 5 | geraet, 0, hl.OBJ_BAUSTEIN, hl.SKALIERUNG << 8 | baustein, 1, FELD_Y1, wert)
    return b"E" + rumpf + struct.pack("<H", hl.crc16(rumpf))


def lies(easy, geraet, nummer):
    return struct.unpack_from("<6i", easy.baustein(geraet, hl.SKALIERUNG, nummer), 8)


def abgesenkt(easy, raum):
    """Im Gerät eingestellte Absenktemperatur in Grad. Liest nur."""
    r = RAUM[raum]
    _, x1, y1, x2, y2, _ = lies(easy, r["geraet"], r["fuehler"])
    return round(y1 + (lies(easy, r["geraet"], r["fuehler"] + 1)[2] - x1) * (y2 - y1) / (x2 - x1), 1)


def stelle(easy, raum, grad=None, sag=print):
    r = RAUM[raum]
    g, ist = r["geraet"], r["fuehler"]
    soll = ist + 1  # LS03 gehört zu LS02, LS07 zu LS06
    _, x1, y1, x2, y2, _ = lies(easy, g, ist)
    in_grad = lambda roh: round(y1 + (roh - x1) * (y2 - y1) / (x2 - x1), 1)
    vorher = lies(easy, g, soll)
    sag(f"{r['name']}: abgesenkt {in_grad(vorher[2])} °C, gerade eingestellt {in_grad(vorher[5])} °C {vorher}")
    if grad is None:
        return vorher
    if not KLEIN <= grad <= GROSS:
        raise ValueError(f"Nur {KLEIN} bis {GROSS} Grad")
    wert = round(x1 + (grad - y1) * (x2 - x1) / (y2 - y1))
    easy.anschluss.reset_input_buffer()
    easy.anschluss.write(telegramm(g, soll, wert))
    try:
        fehler, _, daten = easy._antwort()
        sag("Gerät antwortet:", f"Fehler {daten.hex(' ')}" if fehler else "angenommen")
    except hl.KeineAntwort as grund:
        sag("Antwort unklar:", grund)
    time.sleep(1)
    nachher = lies(easy, g, soll)
    gut = nachher[2] == wert and nachher[1] == vorher[1] and nachher[3:5] == vorher[3:5]
    sag(f"Zurückgelesen: abgesenkt {in_grad(nachher[2])} °C, gerade eingestellt {in_grad(nachher[5])} °C {nachher}")
    sag("GEÄNDERT" if gut else "NICHT WIE GEWOLLT")
    return nachher


if __name__ == "__main__":
    import serial

    stelle(hl.Easy(hl.oeffne(serial, "/dev/ttyS0", 9600)), sys.argv[1], float(sys.argv[2]) if len(sys.argv) > 2 else None)
