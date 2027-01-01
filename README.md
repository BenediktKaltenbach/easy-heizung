# easy-Heizung

Heizung, Licht und Jalousien eines Gebäudes mit **Moeller/Eaton easy800** vom Handy oder PC aus
steuern. Ein kleiner Rechner hängt am seriellen Kabel der Steuergeräte und stellt eine Web-App im
eigenen Netz bereit. Das Programm in den Steuergeräten bleibt unverändert.

Entstanden ist das für ein Gemeindehaus, dessen Steuerung noch gut lief, die alte Bediensoftware aber
nicht mehr. Räume, Lichter und Antriebe stehen in **einer einzigen Datei** und lassen sich so an ein
anderes Haus anpassen.

![Wochenübersicht mit Heizzeiten je Raum](docs/uebersicht.jpg)

*Alle Bilder zeigen ein erfundenes Beispielhaus.*

## Was es kann

- **Heizzeiten** je Raum, einmalig oder wöchentlich, mit Vorheizen und „Jetzt heizen“
- **Kalender** (ICS, z. B. Outlook oder Google): Termine werden zu Heiz-Vorschlägen
- **Temperaturen** aufzeichnen und als Verlauf zeigen, Absenktemperatur je Raum einstellen
- **Licht, Jalousien, Leinwand, Vorhang** schalten, alle Fenster schließen
- **Feste Zeiten im Gerät** und falsch gehende Geräteuhren werden erkannt und ausgeglichen
- **Warnungen**, z. B. Raum zu kalt, Licht noch an, Gerät antwortet nicht
- **PIN**, Sicherung als Datei, einfache Android-App

![Lichter, Fenster und Jalousien](docs/haus.jpg)

## Ausprobieren

Nötig ist nur Python 3, keine Steuerung:

```
python server.py
```

Dann <http://localhost:8080> öffnen. Die Demo zeigt das erfundene **Beispielhaus** und schaltet nichts.

## Am eigenen Haus einsetzen

> **Achtung:** Im Betrieb `live` schaltet das Programm echte Geräte. Falsche Nummern können den
> falschen Ausgang schalten. Arbeiten im Schaltschrank gehören in die Hand einer Elektrofachkraft.

1. Den Rechner mit dem easy-Programmierkabel verbinden (RS232 oder USB-RS232-Adapter).
2. `python -m pip install -r requirements.txt`
3. Verbindung testen, das liest nur: `python heizung_lesen.py COM3` (Linux: `/dev/ttyUSB0`)
4. `beispielhaus.py` nach `mein_haus.py` kopieren und Räume, Ausgänge und Merker eintragen. Was wozu
   gehört, steht im easySoft-Programm des Hauses.
5. Nur mitlesen und vergleichen: `python server.py --betrieb lesen --anschluss COM3`
6. Mit einem Raum anfangen: `python server.py --betrieb live --anschluss COM3 --nur cafe`
7. Ohne `--nur` schaltet die App alle Räume. Mit dem Beispielhaus startet `live` nicht.

Es darf immer nur ein Programm den Anschluss benutzen. Für den Dauerbetrieb unter Linux liegt eine
Vorlage in [rechner/easy-heizung.service](rechner/easy-heizung.service).

`mein_haus.py` wird von Git übergangen und landet damit nicht versehentlich im Netz.

## Was übertragbar ist und was nicht

| Teil | Anpassen |
|---|---|
| Räume, Lichter, Fenster, Antriebe, Gruppen | `mein_haus.py` |
| Vorheizen, Kalender, Regeln, Absenktemperatur, PIN | in der App |
| Uhren und Fühler der Räume | `mein_haus.py` |
| Aufbau des Steuerprogramms | siehe unten |

Das Programm erwartet, dass das easy-Programm ähnlich aufgebaut ist:

- Jeder Raum hat **zwei freie Wochenuhren** (HW11/12 oder HW13/14), die Ein und Aus auslösen. Die App
  stellt nur deren Kanal 1.
- Lichter und Antriebe reagieren auf **Merker**.
- Raumregler liegen auf den Geräten 3 bis 8. Wind und Außenfühler werden an Gerät 2, weitere Fühler
  an Gerät 5 gelesen. Wer es anders hat, ändert `anlage.py` und `haus.py`.
- Die Umrechnung der Fühler (0 bis 1023 = 0 bis 50 °C, außen −50 bis +50 °C) passt zu den
  Messumformern eines Hauses und muss geprüft werden.

Erprobt ist es an **einer** Anlage mit acht Geräten der Reihe easy800.

## Sicherheit

- Nur im eigenen Netz betreiben. **Keine Portfreigabe im Router**: Die Verbindung ist
  unverschlüsselt (http), die PIN hat nur vier Ziffern.
- Die App stellt nur freigegebene Uhren, Merker und die Absenktemperatur. Alles andere lehnt sie ab.
- Die Sicherungsdatei enthält den geheimen Kalender-Link.

## Android-App

Sie zeigt nur die Web-App. Die Adresse des Rechners lässt sich in der App ändern.
Bauen ohne Android Studio: siehe [android/baue_apk.py](android/baue_apk.py).

## Aufbau

| Datei | Aufgabe |
|---|---|
| `server.py` | Web-Server, Datenbank, Zeitplan |
| `logik.py` | Heizblöcke, Vorheizen, Raumerkennung |
| `anlage.py` | Lesen und Schalten der Geräte, Demo |
| `heizung_lesen.py` | Protokoll, Lesetest |
| `haus.py` | Zustand von Licht, Fenstern, Antrieben, Warnungen |
| `absenkung.py` | Absenktemperatur |
| `kalender.py` | ICS-Kalender |
| `beispielhaus.py` | erfundenes Haus, Vorlage für `mein_haus.py` |

Tests: `python -m unittest` (braucht `pyserial`)

## Lizenz

[MIT](LICENSE), ohne Gewähr. Dieses Projekt steht in keiner Verbindung zu Moeller oder Eaton.
Genannte Marken gehören ihren Inhabern.
