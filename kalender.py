"""Liest einen Kalender über seinen ICS-Link (Outlook, Google und andere)."""

import calendar
import hashlib
import re
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

BERLIN = ZoneInfo("Europe/Berlin")
TAG = timedelta(days=1)
GROESSTE = 20_000_000  # Bytes
WOCHENTAGE = ("MO", "TU", "WE", "TH", "FR", "SA", "SU")
# Outlook nennt Zeitzonen anders als der Rest der Welt.
ZONEN = {
    "GMT Standard Time": "Europe/London", "Greenwich Standard Time": "UTC", "Eastern Standard Time": "America/New_York",
    "FLE Standard Time": "Europe/Helsinki", "GTB Standard Time": "Europe/Athens", "Turkey Standard Time": "Europe/Istanbul",
}
NUR_BELEGT = {"gebucht", "beschäftigt", "frei", "mit vorbehalt", "abwesend", "busy", "free", "tentative", "away"}


class KalenderFehler(Exception):
    """Der Text wird dem Benutzer gezeigt."""


# --- Abruf
def adresse_pruefen(text):
    """Macht aus dem eingefügten Text eine brauchbare Adresse."""
    a = text.strip().strip("<>")
    if a.lower().startswith("webcal://"):
        a = "https" + a[6:]
    try:
        u = urlparse(a)
        gut = u.scheme == "https" and u.hostname and "." in u.hostname and not re.search(r"\s", a) and a.isascii()
    except ValueError:
        gut = False
    if not gut:
        raise KalenderFehler("Das ist kein gültiger Link. Er beginnt mit https://")
    if len(a) > 2000:
        raise KalenderFehler("Der Link ist zu lang")
    # Outlook bietet zwei Links an; aus dem für den Browser lässt sich der andere ableiten.
    if u.path.endswith("/calendar.html") and "/calendar/" in u.path:
        a = a.replace("/calendar.html", "/calendar.ics")
    return a


def marke(adresse):
    return hashlib.sha256(adresse.encode()).hexdigest()[:8]


def abrufen(adresse):
    """Die Meldungen nennen den Link nie, denn wer ihn kennt, kann den Kalender lesen."""
    frage = urllib.request.Request(adresse, headers={"User-Agent": "Mozilla/5.0 (compatible; Kalenderabruf)", "Accept": "text/calendar, */*", "Cache-Control": "no-cache"})
    try:
        with urllib.request.urlopen(frage, timeout=30) as antwort:
            roh = antwort.read(GROESSTE + 1)
    except urllib.error.HTTPError as grund:
        if grund.code in (400, 401, 403, 404, 410):
            raise KalenderFehler("Der Link ist ungültig oder abgeschaltet") from None
        raise KalenderFehler(f"Der Kalender-Anbieter meldet einen Fehler ({grund.code})") from None
    except Exception:
        raise KalenderFehler("Kalender nicht erreichbar. Hat der Heizungs-Rechner Internet?") from None
    if len(roh) > GROESSTE:
        raise KalenderFehler("Der Kalender ist zu groß")
    text = roh.decode("utf-8-sig", "replace")
    if "BEGIN:VCALENDAR" not in text[:2000].upper():
        raise KalenderFehler("Hinter dem Link steckt kein Kalender. Bitte den ICS-Link nehmen.")
    if "END:VCALENDAR" not in text[-2000:].upper():
        raise KalenderFehler("Der Kalender kam unvollständig an")
    return text


# --- Lesen
def _eintraege(text):
    """Alle Termine als Wörterbuch: Name -> [(Zusätze, Wert)]"""
    ergebnis, stapel = [], []
    for zeile in re.sub(r"\r?\n[ \t]", "", text).splitlines():
        m = re.match(r'([A-Za-z0-9-]+)((?:;[^=;:]+=(?:"[^"]*"|[^";:])*)*):(.*)$', zeile)
        if not m:
            continue
        name, zusatz, wert = m[1].upper(), m[2], m[3]
        if name == "BEGIN":
            stapel.append(wert.strip().upper())
            if stapel[-1] == "VEVENT":
                ergebnis.append({})
        elif name == "END":
            if stapel:
                stapel.pop()
        elif stapel and stapel[-1] == "VEVENT":  # nicht die Erinnerungen darin
            p = {k.upper(): w.strip('"') for k, w in re.findall(r';([^=;:]+)=("[^"]*"|[^;]*)', zusatz)}
            ergebnis[-1].setdefault(name, []).append((p, wert))
    return ergebnis


def _klartext(t, name):
    wert = t.get(name, [({}, "")])[0][1]
    wert = re.sub(r"\\(.)", lambda m: " " if m[1] in "nN" else m[1], wert)
    return re.sub(r"\s+", " ", wert).strip()


def _zone(p):
    name = p.get("TZID", "")
    try:
        return ZoneInfo(ZONEN.get(name, name)) if name else BERLIN
    except Exception:  # Outlooks Namen für unsere Zeit und selbst gemachte Zonen
        return BERLIN


def _zeit(p, wert):
    """(Zeit ohne Zone, Zone, ganztägig)"""
    wert = wert.strip()
    if len(wert) == 8:
        return datetime.strptime(wert, "%Y%m%d"), BERLIN, True
    if wert.endswith("Z"):
        return datetime.strptime(wert, "%Y%m%dT%H%M%SZ"), timezone.utc, False
    return datetime.strptime(wert, "%Y%m%dT%H%M%S"), _zone(p), False


def _hier(z, zone):
    return z.replace(tzinfo=zone).astimezone(BERLIN).replace(tzinfo=None)


def _dauer(wert):
    m = re.fullmatch(r"\+?P(?:(\d+)W)?(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?", wert.strip())
    if not m:
        raise ValueError(wert)
    w, d, h, mi, s = (int(x or 0) for x in m.groups())
    return timedelta(weeks=w, days=d, hours=h, minutes=mi, seconds=s)


def _im_monat(jahr, monat, start, r):
    """Tage eines Monats, die zur Regel passen."""
    letzter = calendar.monthrange(jahr, monat)[1]
    tage = set(range(1, letzter + 1))
    if "BYMONTHDAY" in r:
        tage &= {n if n > 0 else letzter + 1 + n for n in map(int, r["BYMONTHDAY"].split(","))}
    if "BYDAY" in r:
        passt = set()
        for teil in r["BYDAY"].split(","):
            wt = [t for t in range(1, letzter + 1) if datetime(jahr, monat, t).weekday() == WOCHENTAGE.index(teil[-2:])]
            nr = int(teil[:-2] or 0)
            passt |= set(wt if not nr else wt[nr - 1:nr] if nr > 0 else wt[nr:][:1] if -nr <= len(wt) else [])
        tage &= passt
    if "BYMONTHDAY" not in r and "BYDAY" not in r:
        tage &= {start.day}
    tage = sorted(tage)
    if "BYSETPOS" in r:
        tage = sorted({tage[n - 1 if n > 0 else n] for n in map(int, r["BYSETPOS"].split(",")) if n and abs(n) <= len(tage)})
    return tage


def _alle(start, r):
    """Alle Wiederholungen ab dem ersten Termin, der Reihe nach, ohne Ende."""
    art, schritt = r["FREQ"], max(1, int(r.get("INTERVAL", 1)))
    monate = {int(m) for m in r["BYMONTH"].split(",")} if "BYMONTH" in r else None
    wochentage = sorted(WOCHENTAGE.index(t[-2:]) for t in r["BYDAY"].split(",")) if "BYDAY" in r else None
    uhrzeit = start.time()
    if art in ("DAILY", "WEEKLY"):
        montag = start - ((start.weekday() - WOCHENTAGE.index(r.get("WKST", "MO"))) % 7) * TAG
        n = 0
        while True:
            if art == "DAILY":
                tage = [start + n * schritt * TAG]
                if wochentage:
                    tage = [t for t in tage if t.weekday() in wochentage]
            else:
                woche = [montag + (7 * n * schritt + i) * TAG for i in range(7)]
                tage = [t for t in woche if t.weekday() in (wochentage or [start.weekday()])]
            yield [t for t in tage if t >= start and (not monate or t.month in monate)]
            n += 1
    elif art in ("MONTHLY", "YEARLY"):
        n = start.year * 12 + start.month - 1 if art == "MONTHLY" else start.year
        while True:
            paare = [divmod(n, 12)] if art == "MONTHLY" else [(n, m - 1) for m in sorted(monate or {start.month})]
            tage = [datetime.combine(datetime(j, m + 1, t), uhrzeit) for j, m in paare for t in _im_monat(j, m + 1, start, r)]
            yield [t for t in tage if t >= start and (not monate or t.month in monate)]
            n += schritt
    else:
        yield [start]


def _wiederholungen(start, zone, regel, ende):
    """Anfänge in der Zeit des Termins, bis zum Zeitpunkt ende."""
    r = {k.strip().upper(): w.strip().upper() for k, w in (teil.split("=", 1) for teil in regel.split(";") if "=" in teil)}
    anzahl = int(r.get("COUNT", 0))
    if "UNTIL" in r:
        u, uzone, ganz = _zeit({}, r["UNTIL"])
        if ganz:
            u += TAG - timedelta(seconds=1)
        elif uzone is timezone.utc:
            u = u.replace(tzinfo=uzone).astimezone(zone).replace(tzinfo=None)
        ende = min(ende, u)
    gezaehlt = 0
    for runde, gruppe in enumerate(_alle(start, r)):
        for t in gruppe:
            if t > ende or anzahl and gezaehlt >= anzahl:
                return
            gezaehlt += 1
            yield t
        # Auch ohne passenden Tag (etwa 30. Februar) muss einmal Schluss sein.
        if not gruppe and runde and start + runde * (TAG if r["FREQ"] in ("DAILY", "WEEKLY") else 28 * TAG) > ende:
            return


def termine(text, quelle, von, bis):
    """Alle Termine mit Uhrzeit, die zwischen von und bis beginnen, in unserer Zeit.

    Ganztägige und mehrtägige Einträge und abgesagte Termine fehlen. Die Kennung
    bleibt gleich, wenn sich Uhrzeit oder Titel ändern.
    """
    eintraege, ergebnis = _eintraege(text), {}
    einzeln = {}  # Termin einer Serie, der einzeln geändert wurde: (UID, Tag)
    for t in eintraege:
        if "RECURRENCE-ID" in t:
            try:
                z, zone, _ = _zeit(*t["RECURRENCE-ID"][0])
                einzeln[id(t)] = (t["UID"][0][1], _hier(z, zone).date())
            except (KeyError, ValueError):
                pass
    ersetzt = set(einzeln.values())

    def nimm(t, uid, tag, a, dauer):
        a = a.replace(second=0)
        if von <= a < bis and timedelta(0) < dauer <= TAG:
            kennung = f"kal-{quelle}-{hashlib.sha256(f'{uid}|{tag}'.encode()).hexdigest()[:12]}"
            titel = _klartext(t, "SUMMARY")[:80] or "Ohne Titel"
            ergebnis[kennung] = {"id": kennung, "titel": titel, "ort": _klartext(t, "LOCATION")[:120],
                                 "von": a.strftime("%Y-%m-%dT%H:%M"), "bis": (a + dauer).strftime("%Y-%m-%dT%H:%M")}

    for t in eintraege:
        try:
            if _klartext(t, "STATUS").upper() == "CANCELLED" or re.match(r"(abgesagt|cancell?ed)\s*:", _klartext(t, "SUMMARY"), re.I):
                continue
            start, zone, ganztags = _zeit(*t["DTSTART"][0])
            if ganztags:
                continue
            if "DTEND" in t:
                ende, ezone, _ = _zeit(*t["DTEND"][0])
                dauer = _hier(ende, ezone) - _hier(start, zone)
            else:
                dauer = _dauer(t["DURATION"][0][1])
            uid = t["UID"][0][1] if "UID" in t else f"{_klartext(t, 'SUMMARY')}|{start}"
            if "RECURRENCE-ID" in t:
                if id(t) in einzeln:
                    nimm(t, uid, einzeln[id(t)][1], _hier(start, zone), dauer)
                continue
            if "RRULE" not in t and "RDATE" not in t:
                nimm(t, uid, "", _hier(start, zone), dauer)
                continue
            anfaenge = {_hier(a, zone) for a in _wiederholungen(start, zone, t["RRULE"][0][1], bis + TAG)} if "RRULE" in t else {_hier(start, zone)}
            for p, werte in t.get("RDATE", []):
                if p.get("VALUE", "") != "PERIOD":
                    anfaenge |= {_hier(z, zo) for z, zo, ganz in (_zeit(p, w) for w in werte.split(",")) if not ganz}
            aus = {_hier(z, zo).date() for p, werte in t.get("EXDATE", []) for z, zo, _ in (_zeit(p, w) for w in werte.split(",") if w)}
            for a in anfaenge:
                if a.date() not in aus and (uid, a.date()) not in ersetzt:
                    nimm(t, uid, a.date(), a, dauer)
        except (KeyError, ValueError, IndexError, OverflowError):
            continue  # ein kaputter Eintrag soll die anderen nicht verhindern
    return sorted(ergebnis.values(), key=lambda t: (t["von"], t["titel"])), len(eintraege)


def nur_belegt(liste):
    """Zeigt der Link nur frei/gebucht statt Titel und Ort?"""
    return bool(liste) and all(t["titel"].lower() in NUR_BELEGT and not t["ort"] for t in liste)
