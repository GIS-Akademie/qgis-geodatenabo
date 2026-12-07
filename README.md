# GIS-Akademie Geodatenabo – QGIS-Plugin

Lädt die Daten des [Geodatenabos der GIS-Akademie](https://www.gis-akademie.de/gis/geodatenabo.html)
(ALKIS, ATKIS, Zusatzdaten) direkt in QGIS herunter und hält sie aktuell.

- **Demodaten ohne Konto:** ALKIS und ATKIS für Bremen (mit Bremerhaven), öffentlich abrufbar;
  die Daten werden monatlich erneuert.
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

Das runde **?** oben rechts öffnet die Hilfe.

## Automatische Aktualisierung (optional, nur Windows)

Im Reiter **Geodaten-Abo** legt **Einrichten** eine Aufgabe in der Windows-Aufgabenplanung an, die den
Zielordner täglich, wöchentlich oder monatlich (am 15.) mit der gerade angehakten Auswahl aktualisiert –
auch wenn QGIS geschlossen ist. Administratorrechte sind nicht nötig. Ohne Klick auf **Einrichten**
passiert nichts davon.

Was dabei außerhalb von QGIS angelegt wird:

| Was | Wo |
|---|---|
| Aufgabe „GIS-Akademie Geodatenabo-Download“ | Windows-Aufgabenplanung (läuft unter dem eigenen Benutzerkonto, nur wenn man angemeldet ist) |
| Kopie des Download-Skripts `geodatenabo_download.py`, Aufgabendefinition `aufgabe.xml`, `letztes_ziel.txt`; `aufgabe_fehler.log`, falls die Aufgabe schon vor dem Protokoll im Zielordner scheitert | `%LOCALAPPDATA%\GIS-Akademie\Geodatenabo-Download` |
| Passwort des Abo-Kontos, mit Windows-DPAPI verschlüsselt (nur für das eigene Windows-Konto lesbar) | `%LOCALAPPDATA%\GIS-Akademie\Geodatenabo-Download\zugang_<Benutzer>.bin` |
| Auswahl (`geodatenabo_download.json`, enthält den Benutzernamen, kein Passwort) und Protokoll (`geodatenabo_download.log`) | im Zielordner |

Die Aufgabe startet das Python von QGIS (`pythonw.exe`). Nach einem QGIS-Update in einen anderen
Installationsordner zeigt das Plugin einen Hinweis; dann genügt ein erneuter Klick auf **Einrichten**.

**Entfernen** löscht die Aufgabe und das dafür gespeicherte Passwort. Bitte vor einer Deinstallation
des Plugins ausführen – die Aufgabe liegt außerhalb von QGIS und würde sonst weiterlaufen.

## Datenschutz und Server

Das Plugin verbindet sich nur mit Servern der GIS-Akademie: `download.gis-akademie.de` (Demodaten)
und `gisserver.gis-akademie.de`, Port 5011 (Geodatenabo). Zugangsdaten werden nur gespeichert, wenn
man das ausdrücklich wählt: mit „Zugangsdaten in QGIS speichern“ verschlüsselt in der
QGIS-Authentifizierungsdatenbank, und nur für die automatische Aktualisierung zusätzlich mit
Windows-DPAPI verschlüsselt außerhalb von QGIS (siehe oben). Es werden keine Nutzungsdaten erhoben.

Der Netzwerkzugriff läuft über Pythons `urllib`: Der System-Proxy wird verwendet, die
Proxy-Einstellungen von QGIS nicht. Die Zertifikatsprüfung ist immer eingeschaltet. Ist ein 7-Zip
installiert, wird es zum schnelleren Entpacken benutzt; nötig ist es nicht.

## Lizenz

Plugin: GNU General Public License, Version 2 oder später (siehe [`geodatenabo/LICENSE`](geodatenabo/LICENSE)).
Für die Daten gelten die Lizenzhinweise der Bundesländer und Datenquellen, die jedem Paket beiliegen.

Fehler und Wünsche bitte als [Issue](https://github.com/GIS-Akademie/qgis-geodatenabo/issues) melden.

---

**English:** QGIS plugin to download and keep up to date the German cadastral and topographic data
(ALKIS, ATKIS) and additional datasets of the GIS-Akademie data subscription. Demo data for Bremen is
available without an account; full data requires a paid GIS-Akademie subscription. Licensed under GPL v2+.

**Scheduled update (optional, Windows only):** only after clicking *Einrichten* (set up) in the
subscription tab, the plugin creates a task named "GIS-Akademie Geodatenabo-Download" in the Windows
Task Scheduler (current user, no administrator rights) that updates the chosen folder with the chosen
selection daily, weekly or monthly, also when QGIS is closed. For this it stores outside of QGIS, in
`%LOCALAPPDATA%\GIS-Akademie\Geodatenabo-Download`: a copy of the download script, the task
definition and the account password encrypted with Windows DPAPI (readable only by your Windows
account). The task runs with the Python interpreter shipped with QGIS. *Entfernen* (remove) deletes the
task and the stored password – do this before uninstalling the plugin.

**Privacy and network:** the plugin only connects to `download.gis-akademie.de` (demo data) and
`gisserver.gis-akademie.de:5011` (subscription). Credentials are stored only on request, in the QGIS
authentication database. Network access uses Python's `urllib` (system proxy, not the QGIS proxy
settings); certificate verification is always on. No usage data is collected.
