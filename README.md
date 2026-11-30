# GIS-Akademie Geodatenabo – QGIS-Plugin

Lädt die Daten des [Geodatenabos der GIS-Akademie](https://www.gis-akademie.de/gis/geodatenabo.html)
(ALKIS, ATKIS, Zusatzdaten) direkt in QGIS herunter und hält sie aktuell.

- **Demodaten ohne Konto:** ALKIS und ATKIS für Bremen (mit Bremerhaven), öffentlich abrufbar,
  monatlich auf Aktualisierungen geprüft.
- **Geodatenabo:** alle Bundesländer und – im Abo Plus – die Zusatzdaten. Dafür ist ein
  kostenpflichtiges Benutzerkonto der GIS-Akademie nötig.
- Formate: GeoPackage mit Layerdefinition (`.qlr`) für QGIS, File-Geodatabase mit Layerdatei (`.lyrx`)
  für ArcGIS Pro.
- Es werden nur neue und geänderte Daten geladen (Vergleich über Größe und MD5-Prüfsumme),
  abgebrochene Downloads werden fortgesetzt.
- Keine weiteren Programme nötig, QGIS 3.22 bis 4.x.

## Installation

In QGIS: **Erweiterungen → Erweiterungen verwalten und installieren**, nach „Geodatenabo“ suchen.
Das Plugin ist als *experimentell* markiert. Damit es in der Liste erscheint, muss unter **Einstellungen**
„Auch experimentelle Erweiterungen anzeigen“ aktiviert sein.

Ohne Plugin-Verzeichnis: den Ordner `geodatenabo` als Zip packen und über
**Erweiterungen → Aus ZIP installieren** einspielen.

## Bedienung

Menü **Erweiterungen → GIS-Akademie Geodatenabo** oder das Symbol in der Werkzeugleiste.

1. Reiter **Demodaten** oder **Geodaten-Abo** (Anmeldung mit den Zugangsdaten des Abos) wählen.
2. Bereiche, Format, Bundesländer bzw. Themen und den Zielordner auswählen.
3. **Auf neue Daten prüfen** zeigt, was neu ist. **Neue Daten herunterladen** lädt und entpackt.
4. Zum Anzeigen die `.qlr`-Datei eines Pakets aus dem Zielordner in die QGIS-Karte ziehen.

## Datenschutz und Server

Das Plugin verbindet sich nur mit Servern der GIS-Akademie: `download.gis-akademie.de` (Demodaten)
und `gisserver.gis-akademie.de` (Geodatenabo). Zugangsdaten werden nur gespeichert, wenn man das
ausdrücklich wählt, und dann verschlüsselt in der QGIS-Authentifizierungsdatenbank. Es werden keine
Nutzungsdaten erhoben.

## Lizenz

Plugin: GNU General Public License, Version 2 oder später (siehe [`geodatenabo/LICENSE`](geodatenabo/LICENSE)).
Für die Daten gelten die Lizenzhinweise der Bundesländer und Datenquellen, die jedem Paket beiliegen.

Fehler und Wünsche bitte als [Issue](https://github.com/GIS-Akademie/qgis-geodatenabo/issues) melden.

---

**English:** QGIS plugin to download and keep up to date the German cadastral and topographic data
(ALKIS, ATKIS) and additional datasets of the GIS-Akademie data subscription. Demo data for Bremen is
available without an account; full data requires a paid GIS-Akademie subscription. Licensed under GPL v2+.
