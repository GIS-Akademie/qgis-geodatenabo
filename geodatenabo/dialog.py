"""Dialog des Plugins: zwei Reiter (Demodaten ohne Anmeldung, Geodaten-Abo mit Anmeldung), darunter Zielordner,
Prüfen, Herunterladen, Abbrechen, Paketliste und Protokoll.

Alles Netzwerk und Dateien läuft im Kern (geodatenabo_download.py); hier nur Oberfläche. Lange Arbeiten laufen als
GeodatenaboAufgabe im Hintergrund.
"""

from __future__ import annotations

import html
import os
import sys
from pathlib import Path

from qgis.core import QgsApplication, QgsSettings
from qgis.PyQt.QtCore import Qt, QTime, QUrl
from qgis.PyQt.QtGui import QDesktopServices
from qgis.PyQt.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QDialog, QFileDialog,
                                 QFormLayout, QGridLayout, QGroupBox, QHBoxLayout, QHeaderView, QLabel, QLineEdit,
                                 QListWidget, QListWidgetItem, QMessageBox, QPlainTextEdit, QProgressBar,
                                 QPushButton, QSplitter, QStyle, QTableWidget, QTableWidgetItem, QTabWidget,
                                 QTextBrowser, QTimeEdit, QVBoxLayout, QWidget)

from . import geodatenabo_download as G
from . import zugang
from .aufgabe import AnmeldeAufgabe, GeodatenaboAufgabe

SETTINGS = "geodatenabo/"
HOMEPAGE = "https://www.gis-akademie.de/gis/geodatenabo.html"
DEMO, ABO = 0, 1
MODI = {DEMO: "demo", ABO: "abo"}
FORMATE = [("GeoPackage (für QGIS)", "gpkg"), ("File-Geodatabase (für ArcGIS Pro)", "fgdb"),
           ("beides", "beide")]
LAENDER_NAMEN = {"BW": "Baden-Württemberg", "BY": "Bayern", "BE": "Berlin", "BB": "Brandenburg", "HB": "Bremen",
                 "HH": "Hamburg", "HE": "Hessen", "MV": "Mecklenburg-Vorpommern", "NI": "Niedersachsen",
                 "NW": "Nordrhein-Westfalen", "RP": "Rheinland-Pfalz", "SL": "Saarland", "SN": "Sachsen",
                 "ST": "Sachsen-Anhalt", "SH": "Schleswig-Holstein", "TH": "Thüringen"}
KEINE = "-"
INTERVALLE = [("täglich", "taeglich"), ("wöchentlich (montags)", "woechentlich"),
              ("monatlich (am 15.)", "monatlich")]
SCHRITTE = {"pruefe": "Prüfe", "lade": "Lade", "entpacke": "Entpacke"}
GEPRUEFT = Qt.CheckState.Checked
OFFEN = Qt.CheckState.Unchecked


def _liste(wert) -> list[str]:
    """Liste aus QgsSettings: Qt liefert eine einelementige Liste als Text zurück (sonst würde "HB" zu H, B)."""
    if not wert:
        return []
    return [wert] if isinstance(wert, str) else [str(w) for w in wert]


def _wahr(wert) -> bool:
    """Wahrheitswert aus QgsSettings: je nach Ablage kommt er als bool oder als Text "true"/"false" zurück."""
    return wert if isinstance(wert, bool) else str(wert).strip().lower() in ("true", "1")


def _checkliste(eintraege: list[tuple[str, str]]) -> QListWidget:
    liste = QListWidget()
    liste.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
    liste.setMaximumHeight(130)
    for anzeige, wert in eintraege:
        _eintrag(liste, anzeige, wert)
    return liste


def _eintrag(liste: QListWidget, anzeige: str, wert: str) -> None:
    item = QListWidgetItem(anzeige)
    item.setData(Qt.ItemDataRole.UserRole, wert)
    item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
    item.setCheckState(OFFEN)
    liste.addItem(item)


def _angehakt(liste: QListWidget) -> list[str]:
    return [liste.item(i).data(Qt.ItemDataRole.UserRole) for i in range(liste.count())
            if liste.item(i).checkState() == GEPRUEFT]


def _anhaken(liste: QListWidget, werte) -> None:
    werte = set(werte or [])
    for i in range(liste.count()):
        item = liste.item(i)
        item.setCheckState(GEPRUEFT if item.data(Qt.ItemDataRole.UserRole) in werte else OFFEN)


ALLE = "*"


def _auswahl_lesen(s, name: str) -> list[str]:
    """Gespeicherte Länder/Themen. "*" = alle (auch künftig neue Themen). Bis Plugin 0.3 hieß eine leere Liste
    "alle" (Schlüssel ohne _v2) - das wird beim ersten Lesen so übernommen."""
    if not s.contains(SETTINGS + name + "_v2"):
        return _liste(s.value(SETTINGS + name, [])) or [ALLE]
    return [w for w in _liste(s.value(SETTINGS + name + "_v2", [])) if w != KEINE]


def _auswahl_wiederherstellen(liste: QListWidget, werte: list[str]) -> None:
    if ALLE in werte:
        for i in range(liste.count()):
            liste.item(i).setCheckState(GEPRUEFT)
    else:
        _anhaken(liste, werte)


def _auswahl_merken(liste: QListWidget) -> list[str]:
    """Für QgsSettings: "*" = alle, "-" = bewusst nichts. Eine leere Liste käme nach einem QGIS-Neustart als
    "nichts gespeichert" zurück und würde dann als "alle" gelesen."""
    angehakt = _angehakt(liste)
    return [ALLE] if liste.count() and len(angehakt) == liste.count() else angehakt or [KEINE]


def _qgis_python() -> Path | None:
    """python.exe von QGIS für die geplante Aufgabe (sys.executable ist in QGIS das Programm qgis-bin.exe)."""
    for ordner in (sys.exec_prefix, sys.base_exec_prefix, str(Path(sys.executable).parent)):
        exe = Path(ordner) / "python.exe"
        if exe.is_file():
            return exe
    return None


def _formatwahl() -> QComboBox:
    box = QComboBox()
    for anzeige, wert in FORMATE:
        box.addItem(anzeige, wert)
    return box


class GeodatenaboDialog(QDialog):
    def __init__(self, iface=None, parent=None):
        super().__init__(parent)
        self.iface = iface
        self.server_abo = None
        self.aufgabe = None
        self.anmeldung = None
        self.plan = None
        self.zeilen: dict[str, int] = {}
        self._paket_text = ""
        self._ziele = {DEMO: "", ABO: ""}
        self._stellt_wieder_her = False
        self.setWindowTitle("GIS-Akademie Geodatenabo")
        self.resize(900, 900)
        self._aufbauen()
        self._einstellungen_laden()
        self._reiterhoehe()
        self._zustand()

    # ------------------------------------------------------------------ Aufbau
    def _aufbauen(self):
        haupt = QVBoxLayout(self)
        self.reiter = QTabWidget()
        self.reiter.addTab(self._reiter_demo(), "Demodaten")
        self.reiter.addTab(self._reiter_abo(), "Geodaten-Abo")
        # Hilfe: rundes Fragezeichen oben rechts in der Reiterleiste
        self.bt_hilfe = QPushButton("?")
        self.bt_hilfe.setToolTip("Hilfe")
        # Die Ecke ist nur so hoch wie die Reiterleiste (je nach Schrift und Bildschirmskalierung verschieden):
        # der Kreis richtet sich danach, sonst wird er unten abgeschnitten
        leiste = self.reiter.tabBar().sizeHint().height()
        kreis = max(16, min(24, leiste - 8))
        kreis -= kreis % 2
        self.bt_hilfe.setFixedSize(kreis, kreis)
        self.bt_hilfe.setCursor(Qt.CursorShape.PointingHandCursor)
        self.bt_hilfe.setStyleSheet(
            "QPushButton { background-color: #1976d2; color: white; font-weight: bold; border: none;"
            f" border-radius: {kreis // 2}px; padding: 0; }}"
            "QPushButton:hover { background-color: #1e88e5; }"
            "QPushButton:pressed { background-color: #0d47a1; }")
        self.bt_hilfe.clicked.connect(self.hilfe_zeigen)
        ecke = QWidget()
        ecke.setFixedHeight(leiste)
        ecke_lay = QHBoxLayout(ecke)
        ecke_lay.setContentsMargins(0, 0, 2, max(4, leiste - kreis - 2))
        ecke_lay.addWidget(self.bt_hilfe, 0, Qt.AlignmentFlag.AlignBottom)
        self.reiter.setCornerWidget(ecke, Qt.Corner.TopRightCorner)
        haupt.addWidget(self.reiter, 0)

        # Zielordner (je Reiter ein eigener)
        zeile = QHBoxLayout()
        self.ziel = QLineEdit()
        bt_ziel = QPushButton("…")
        bt_ziel.setMaximumWidth(40)
        bt_ziel.clicked.connect(self._ziel_waehlen)
        self.bt_ordner = QPushButton("Ordner öffnen")
        zeile.addWidget(QLabel("Zielordner"))
        zeile.addWidget(self.ziel)
        zeile.addWidget(bt_ziel)
        zeile.addWidget(self.bt_ordner)
        haupt.addLayout(zeile)

        # Schritte
        zeile = QHBoxLayout()
        self.bt_pruefen = QPushButton("Auf neue Daten prüfen")
        self.bt_pruefen.setToolTip("Vergleicht die Daten auf dem Server mit dem Zielordner. Es wird nichts geladen.")
        self.bt_laden = QPushButton("Neue Daten herunterladen")
        self.bt_laden.setToolTip("Lädt alle neuen und geänderten Pakete und entpackt sie in den Zielordner. "
                                 "Unveränderte Daten werden übersprungen – vorher prüfen ist nicht nötig.")
        self.bt_abbrechen = QPushButton("Abbrechen")
        stil = self.style()
        self.bt_pruefen.setIcon(stil.standardIcon(QStyle.StandardPixmap.SP_BrowserReload))
        self.bt_laden.setIcon(stil.standardIcon(QStyle.StandardPixmap.SP_ArrowDown))
        # Hauptschritt farbig hervorgehoben, Prüfen als umrandeter Nebenschritt (feste Farben: lesbar in hellem
        # und dunklem QGIS-Design)
        self.bt_laden.setStyleSheet(
            "QPushButton { background-color: #2e7d32; color: white; font-weight: bold; border: none;"
            " border-radius: 4px; padding: 6px 18px; }"
            "QPushButton:hover { background-color: #388e3c; }"
            "QPushButton:pressed { background-color: #1b5e20; }"
            "QPushButton:disabled { background-color: #a5a5a5; color: #eeeeee; }")
        self.bt_pruefen.setStyleSheet(
            "QPushButton { color: #2e7d32; font-weight: bold; border: 2px solid #2e7d32; border-radius: 4px;"
            " padding: 4px 16px; background-color: transparent; }"
            "QPushButton:hover { background-color: rgba(46, 125, 50, 0.12); }"
            "QPushButton:disabled { color: #a5a5a5; border-color: #a5a5a5; }")
        # Abbrechen: schlicht umrandet wie Prüfen, rot nur solange etwas läuft (nur dann ist er aktiv)
        self.bt_abbrechen.setStyleSheet(
            "QPushButton { color: #c62828; font-weight: bold; border: 2px solid #c62828; border-radius: 4px;"
            " padding: 4px 16px; background-color: transparent; }"
            "QPushButton:hover { background-color: rgba(198, 40, 40, 0.10); }"
            "QPushButton:disabled { color: #a5a5a5; border-color: #c8c8c8; font-weight: normal; }")
        for b in (self.bt_pruefen, self.bt_laden, self.bt_abbrechen):
            b.setMinimumHeight(38)
        zeile.setContentsMargins(0, 6, 0, 6)
        zeile.addWidget(self.bt_pruefen)
        zeile.addWidget(self.bt_laden)
        zeile.addStretch()
        zeile.addWidget(self.bt_abbrechen)
        haupt.addLayout(zeile)

        # Fortschritt
        self.lb_summe = QLabel("")
        self.lb_summe.setWordWrap(True)
        self.balken = QProgressBar()
        self.balken.setRange(0, 1000)
        self.lb_fortschritt = QLabel("")
        haupt.addWidget(self.lb_summe)
        haupt.addWidget(self.balken)
        haupt.addWidget(self.lb_fortschritt)

        # Paketliste und Protokoll: verschiebbar, nehmen den restlichen Platz ein
        self.tabelle = QTableWidget(0, 3)
        self.tabelle.setHorizontalHeaderLabels(["Paket", "Größe", "Status"])
        kopf = self.tabelle.horizontalHeader()
        kopf.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        kopf.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        kopf.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.tabelle.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.tabelle.verticalHeader().setVisible(False)
        self.tabelle.setAlternatingRowColors(True)
        self.protokoll = QPlainTextEdit()
        self.protokoll.setReadOnly(True)
        self.protokoll.setMaximumBlockCount(5000)
        self.protokoll.setPlaceholderText("Protokoll")
        teiler = QSplitter(Qt.Orientation.Vertical)
        teiler.addWidget(self.tabelle)
        teiler.addWidget(self.protokoll)
        teiler.setStretchFactor(0, 3)
        teiler.setStretchFactor(1, 2)
        teiler.setChildrenCollapsible(False)
        haupt.addWidget(teiler, 1)

        # Kein Standardknopf: sonst löst Enter in einem Eingabefeld (z. B. nach dem Passwort) den Download aus
        for knopf in self.findChildren(QPushButton):
            knopf.setAutoDefault(False)
            knopf.setDefault(False)
        self.bt_ziel = bt_ziel
        self.reiter.currentChanged.connect(self._reiter_gewechselt)
        self.bt_pruefen.clicked.connect(lambda: self.starten("pruefen"))
        self.bt_laden.clicked.connect(lambda: self.starten("laden"))
        self.bt_abbrechen.clicked.connect(self.abbrechen)
        self.bt_ordner.clicked.connect(self._ordner_oeffnen)

    def _reiter_demo(self) -> QWidget:
        seite = QWidget()
        lay = QVBoxLayout(seite)
        info = QLabel("Kostenlose Demodaten zum Ausprobieren: <b>ALKIS, ATKIS und Zusatzdaten für einen Ausschnitt "
                      "von Hamburg</b> (6 × 6 km: Innenstadt, Hafen und der Norden von Wilhelmsburg).<br>"
                      "Aufbau und Symbolisierung sind wie im Abo.<br>"
                      f'Alle Bundesländer und die bundesweiten Zusatzdaten gibt es im <a href="{HOMEPAGE}">'
                      "Geodatenabo der GIS-Akademie</a>.")
        info.setWordWrap(True)
        info.setOpenExternalLinks(True)
        lay.addWidget(info)
        zeile = QHBoxLayout()
        self.cb_demo = {"alkis": QCheckBox("ALKIS"), "atkis": QCheckBox("ATKIS"),
                        "zusatz": QCheckBox("Zusatzdaten (alle Themen)")}
        for cb in self.cb_demo.values():
            zeile.addWidget(cb)
        zeile.addStretch()
        lay.addLayout(zeile)
        form = QFormLayout()
        self.format_demo = _formatwahl()
        form.addRow("Format", self.format_demo)
        lay.addLayout(form)
        return seite

    def hilfe_zeigen(self):
        """Hilfe in einem eigenen Fenster (bleibt neben dem Dialog offen)."""
        if getattr(self, "_hilfe", None) is None:
            self._hilfe = QDialog(self)
            self._hilfe.setWindowTitle("GIS-Akademie Geodatenabo – Hilfe")
            self._hilfe.resize(640, 720)
            lay = QVBoxLayout(self._hilfe)
            self._hilfe_text = QTextBrowser()
            self._hilfe_text.setOpenExternalLinks(True)
            teile = []
            for titel, text in G.hilfe("qgis"):
                teile.append(f'<h3 style="margin-top:18px; margin-bottom:2px">{html.escape(titel)}'
                             '</h3><hr>')
                punkte = []
                for zeile in text.split("\n"):
                    if zeile.startswith("• "):
                        punkte.append(f"<li>{html.escape(zeile[2:])}</li>")
                        continue
                    if punkte:
                        teile.append("<ul>" + "".join(punkte) + "</ul>")
                        punkte = []
                    teile.append(f"<p>{html.escape(zeile)}</p>")
                if punkte:
                    teile.append("<ul>" + "".join(punkte) + "</ul>")
            seite = "".join(teile).replace(HOMEPAGE, f'<a href="{HOMEPAGE}">{HOMEPAGE}</a>')
            self._hilfe_text.setHtml(seite)
            lay.addWidget(self._hilfe_text)
            zu = QPushButton("Schließen")
            zu.clicked.connect(self._hilfe.close)
            lay.addWidget(zu, 0, Qt.AlignmentFlag.AlignRight)
        self._hilfe.show()
        self._hilfe.raise_()
        self._hilfe.activateWindow()

    def _reiterhoehe(self):
        """Der Reiterbereich so hoch wie der sichtbare Reiter (sonst bekommt der kurze Demo-Reiter die Höhe des
        Abo-Reiters) - der Platz bleibt für Paketliste und Protokoll."""
        # QTabWidget nimmt sonst das Maximum aller Reiter als Wunschhoehe - daher die Hoehe direkt setzen
        seite = self.reiter.currentWidget()
        rahmen = self.reiter.style().pixelMetric(QStyle.PixelMetric.PM_DefaultFrameWidth)
        rand = self.reiter.tabBar().sizeHint().height() + 2 * rahmen + 8
        # Umbrechende Texte: Höhe für die tatsächliche Breite (sizeHint rechnet mit einer schmalen Breite und ist
        # dann zu hoch)
        breite = self.width() - 2 * rahmen - 30
        hoehe = seite.heightForWidth(breite) if seite.hasHeightForWidth() else -1
        self.reiter.setFixedHeight((hoehe if hoehe > 0 else seite.sizeHint().height()) + rand)

    def resizeEvent(self, ereignis):
        super().resizeEvent(ereignis)
        if hasattr(self, "reiter"):
            self._reiterhoehe()

    def _reiter_abo(self) -> QWidget:
        seite = QWidget()
        lay = QVBoxLayout(seite)
        raster = QGridLayout()
        self.benutzer = QLineEdit()
        self.passwort = QLineEdit()
        self.passwort.setEchoMode(QLineEdit.EchoMode.Password)
        self.merken = QCheckBox("Zugangsdaten in QGIS speichern (verschlüsselt)")
        self.bt_verbinden = QPushButton("Anmelden")
        self.lb_zugang = QLabel("Nicht angemeldet")
        self.lb_zugang.setWordWrap(True)
        raster.addWidget(QLabel("Benutzer"), 0, 0)
        raster.addWidget(self.benutzer, 0, 1)
        raster.addWidget(QLabel("Passwort"), 1, 0)
        raster.addWidget(self.passwort, 1, 1)
        raster.addWidget(self.bt_verbinden, 1, 2)                # in der Zeile des Passworts
        raster.addWidget(self.merken, 2, 1)
        raster.addWidget(self.lb_zugang, 3, 0, 1, 3)
        lay.addLayout(raster)

        box = QGroupBox("Auswahl")
        raster = QGridLayout(box)
        self.cb_bereich = {k: QCheckBox(t) for k, (_, t) in G.BEREICHE.items()}
        zeile = QHBoxLayout()
        for cb in self.cb_bereich.values():
            zeile.addWidget(cb)
        zeile.addStretch()
        self.format_abo = _formatwahl()
        self.laender = _checkliste([(f"{n} ({k})", k) for k, n in LAENDER_NAMEN.items()])
        self.themen = _checkliste([])
        raster.addLayout(zeile, 0, 0, 1, 2)
        form = QFormLayout()
        form.addRow("Format", self.format_abo)
        raster.addLayout(form, 1, 0, 1, 2)
        self.bt_alle_laender = QPushButton("Alle auswählen")
        self.bt_alle_themen = QPushButton("Alle auswählen")
        listen = (("Bundesländer (ALKIS/ATKIS)", self.laender, self.bt_alle_laender),
                  ("Themen (Zusatzdaten)", self.themen, self.bt_alle_themen))
        for spalte, (titel, liste, knopf) in enumerate(listen):
            kopf = QHBoxLayout()
            kopf.addWidget(QLabel(titel))
            kopf.addStretch()
            kopf.addWidget(knopf)
            raster.addLayout(kopf, 2, spalte)
            raster.addWidget(liste, 3, spalte)
            knopf.clicked.connect(lambda _=False, li=liste: self._alle_umschalten(li))
            liste.itemChanged.connect(lambda _=None, li=liste, bt=knopf: self._alle_knopf(li, bt))
        self.cb_gesamt = QCheckBox("Auch landesweit zusammengeführte ALKIS-Pakete (GESAMT) laden")
        self.cb_gesamt.setToolTip(
            "Einige Länder liefern ALKIS in mehreren Teilgebieten, zum Beispiel je Kreis. Mit diesem Haken kommt für "
            "diese Länder zusätzlich ein Paket, in dem das ganze Land zusammengeführt ist.")
        self.cb_bund = QCheckBox("Auch die bundesweiten Pakete (ALKIS/ATKIS für ganz Deutschland) laden")
        self.cb_bund.setToolTip(
            "ALKIS und ATKIS jeweils für ganz Deutschland in einem Paket. Diese Pakete sind sehr groß – „Auf neue "
            "Daten prüfen“ zeigt die Größe vor dem Laden. Sie kommen zusätzlich zu den angehakten Bundesländern; "
            "ist kein Bundesland angehakt, werden nur die bundesweiten Pakete geladen.")
        raster.addWidget(self.cb_gesamt, 4, 0, 1, 2)
        raster.addWidget(self.cb_bund, 5, 0, 1, 2)
        lay.addWidget(box)
        lay.addWidget(self._box_automatik())
        # Wer ein Thema bzw. Land anhakt, will diesen Bereich: Bereich automatisch mit anhaken (sonst würde die
        # Auswahl stillschweigend ignoriert)
        self.themen.itemChanged.connect(lambda item: self._bereich_mitnehmen(item, ["zusatz"]))
        self.laender.itemChanged.connect(lambda item: self._bereich_mitnehmen(item, list(G.NACH_LAND)))
        for cb in (self.cb_gesamt, self.cb_bund):       # beide gehören zu ALKIS/ATKIS
            cb.toggled.connect(lambda an: self._bereiche_anhaken(list(G.NACH_LAND)) if an else None)
        self.bt_verbinden.clicked.connect(self.verbinden)
        self.passwort.returnPressed.connect(self.verbinden)
        return seite

    def _box_automatik(self) -> QGroupBox:
        """Geplante Windows-Aufgabe: aktualisiert den Zielordner auch, wenn QGIS geschlossen ist."""
        box = QGroupBox("Automatische Aktualisierung")
        lay = QVBoxLayout(box)
        zeile = QHBoxLayout()
        self.intervall = QComboBox()
        for text, wert in INTERVALLE:
            self.intervall.addItem(text, wert)
        self.intervall.setCurrentIndex(self.intervall.findData("monatlich"))
        self.uhrzeit = QTimeEdit(QTime(7, 0))
        self.uhrzeit.setDisplayFormat("HH:mm")
        self.bt_auto_ein = QPushButton("Einrichten")
        self.bt_auto_aus = QPushButton("Entfernen")
        self.bt_auto_ein.setToolTip(
            "Legt eine Windows-Aufgabe an, die den Zielordner regelmäßig mit der jetzt angehakten Auswahl "
            "aktualisiert – auch wenn QGIS geschlossen ist. Administratorrechte sind nicht nötig. Dafür wird das "
            "Passwort verschlüsselt gespeichert (nur für Ihr Windows-Konto lesbar).")
        zeile.addWidget(self.intervall)
        zeile.addWidget(QLabel("um"))
        zeile.addWidget(self.uhrzeit)
        zeile.addWidget(QLabel("Uhr"))
        zeile.addWidget(self.bt_auto_ein)
        zeile.addWidget(self.bt_auto_aus)
        zeile.addStretch()
        lay.addLayout(zeile)
        self.lb_auto = QLabel("")
        self.lb_auto.setWordWrap(True)
        lay.addWidget(self.lb_auto)
        self.bt_auto_ein.clicked.connect(self.automatik_einrichten)
        self.bt_auto_aus.clicked.connect(self.automatik_entfernen)
        box.setVisible(os.name == "nt")                # die Aufgabenplanung gibt es nur unter Windows
        return box

    def _automatik_anzeigen(self):
        """Statuszeile: wann die Aufgabe läuft, für welchen Ordner und mit welcher Auswahl."""
        if os.name != "nt":
            return
        stand = G.aufgabe_stand()
        self.bt_auto_aus.setEnabled(stand is not None)
        self.lb_auto.setText(stand["text"] if stand
                             else "Nicht eingerichtet. Zuerst anmelden und die Auswahl anhaken.")

    def automatik_einrichten(self):
        if self.server_abo is None:
            QMessageBox.warning(self, "Geodatenabo", "Bitte zuerst anmelden.")
            return
        server, auswahl = self._server_und_auswahl()
        ziel = self.ziel.text().strip()
        if auswahl is None:
            return
        if not ziel:
            QMessageBox.warning(self, "Geodatenabo", "Bitte einen Zielordner wählen.")
            return
        python = _qgis_python()
        if python is None:
            QMessageBox.warning(self, "Geodatenabo", "Das Python von QGIS wurde nicht gefunden.")
            return
        intervall, uhrzeit = self.intervall.currentData(), self.uhrzeit.time().toString("HH:mm")
        try:
            ordner = Path(ziel)
            ordner.mkdir(parents=True, exist_ok=True)
            G.abo_auswahl_speichern(ordner, server.benutzer, auswahl, None, True)
            G.aufgabe_einrichten(ordner, intervall, uhrzeit, python=python, skript=G.kern_bereitstellen())
            G.passwort_speichern(server.benutzer, server.passwort)       # erst wenn es die Aufgabe gibt
        except (OSError, G.ServerFehler) as e:
            self._melde("ERROR", f"Automatische Aktualisierung nicht eingerichtet: {e}")
            self._automatik_anzeigen()
            QMessageBox.warning(self, "Geodatenabo", f"Die Aufgabe konnte nicht angelegt werden: {e}")
            return
        self._einstellungen_speichern()
        self._automatik_anzeigen()
        self._melde("INFO", "Automatische Aktualisierung: " + self.lb_auto.text() + " Sie läuft auch, wenn QGIS "
                            "geschlossen ist (nur wenn Sie an Windows angemeldet sind; verpasste Termine werden "
                            "nachgeholt). Das Passwort wurde dafür verschlüsselt gespeichert (nur für Ihr "
                            "Windows-Konto lesbar).")

    def automatik_entfernen(self):
        entfernt = G.aufgabe_entfernen()
        benutzer = self.benutzer.text().strip()
        vergessen = bool(benutzer) and G.passwort_vergessen(benutzer)
        self._automatik_anzeigen()
        self._melde("INFO", ("Automatische Aktualisierung entfernt" if entfernt
                             else "Es war keine automatische Aktualisierung eingerichtet")
                    + ("; das dafür gespeicherte Passwort wurde gelöscht." if vergessen else "."))

    @staticmethod
    def _alle_angehakt(liste: QListWidget) -> bool:
        return liste.count() > 0 and len(_angehakt(liste)) == liste.count()

    def _alle_umschalten(self, liste: QListWidget):
        stand = OFFEN if self._alle_angehakt(liste) else GEPRUEFT
        for i in range(liste.count()):
            liste.item(i).setCheckState(stand)

    def _alle_knopf(self, liste: QListWidget, knopf: QPushButton):
        knopf.setText("Alle abwählen" if self._alle_angehakt(liste) else "Alle auswählen")

    def _bereich_mitnehmen(self, item, bereiche: list[str]):
        if item.checkState() == GEPRUEFT:
            self._bereiche_anhaken(bereiche)

    def _bereiche_anhaken(self, bereiche: list[str]):
        """Hakt die Bereiche an, wenn von ihnen noch keiner angehakt ist (nicht beim Wiederherstellen)."""
        if self._stellt_wieder_her:
            return
        boxen = [self.cb_bereich[b] for b in bereiche if b in self.cb_bereich]
        if boxen and not any(cb.isChecked() and cb.isEnabled() for cb in boxen):
            for cb in boxen:
                if cb.isEnabled():
                    cb.setChecked(True)

    # ------------------------------------------------------------------ Einstellungen
    def _einstellungen_laden(self):
        s = QgsSettings()
        dokumente = Path.home() / "Documents"
        self._ziele = {DEMO: s.value(SETTINGS + "ziel_demo", str(dokumente / "Geodatenabo_Demo")),
                       ABO: s.value(SETTINGS + "ziel_abo", str(dokumente / "Geodatenabo"))}
        for k, cb in self.cb_demo.items():
            # eigener Schlüssel seit den Demodaten Hamburg (1.0): Vorgabe ist jetzt alles
            cb.setChecked(k in _liste(s.value(SETTINGS + "bereiche_demo_v2", list(self.cb_demo))))
        for box, schluessel in ((self.format_demo, "format_demo"), (self.format_abo, "format_abo")):
            box.setCurrentIndex(max(box.findData(s.value(SETTINGS + schluessel, "gpkg")), 0))
        self._stellt_wieder_her = True
        _auswahl_wiederherstellen(self.laender, _auswahl_lesen(s, "laender"))
        self.cb_gesamt.setChecked(_wahr(s.value(SETTINGS + "mit_gesamt", False)))
        self.cb_bund.setChecked(_wahr(s.value(SETTINGS + "mit_bund", False)))
        self._stellt_wieder_her = False
        self.benutzer.setText(s.value(SETTINGS + "benutzer", ""))
        self.intervall.setCurrentIndex(max(self.intervall.findData(s.value(SETTINGS + "intervall", "monatlich")), 0))
        zeit = QTime.fromString(str(s.value(SETTINGS + "uhrzeit", "07:00")), "HH:mm")
        self.uhrzeit.setTime(zeit if zeit.isValid() else QTime(7, 0))
        self._automatik_anzeigen()
        self._zugang_geladen = False
        reiter = ABO if s.value(SETTINGS + "modus", "demo") == "abo" else DEMO
        self.reiter.setCurrentIndex(reiter)
        self.ziel.setText(self._ziele[reiter])
        if reiter == ABO:
            self._zugang_laden()

    def _zugang_laden(self):
        """Gespeicherte Zugangsdaten erst holen, wenn der Abo-Reiter gebraucht wird: QGIS fragt dafür ggf. nach
        seinem Hauptpasswort - das soll bei den Demodaten nicht passieren."""
        if self._zugang_geladen:
            return
        self._zugang_geladen = True
        try:
            gespeichert = zugang.laden()
        except Exception:                              # Authentifizierungs-Datenbank nicht verfügbar
            gespeichert = None
        if gespeichert:
            self.benutzer.setText(gespeichert[0])
            self.passwort.setText(gespeichert[1])
            self.merken.setChecked(True)

    def _einstellungen_speichern(self):
        s = QgsSettings()
        self._ziele[self.reiter.currentIndex()] = self.ziel.text().strip()
        s.setValue(SETTINGS + "modus", MODI[self.reiter.currentIndex()])
        s.setValue(SETTINGS + "ziel_demo", self._ziele[DEMO])
        s.setValue(SETTINGS + "ziel_abo", self._ziele[ABO])
        s.setValue(SETTINGS + "bereiche_demo_v2", [k for k, cb in self.cb_demo.items() if cb.isChecked()])
        s.setValue(SETTINGS + "format_demo", self.format_demo.currentData())
        s.setValue(SETTINGS + "format_abo", self.format_abo.currentData())
        s.setValue(SETTINGS + "benutzer", self.benutzer.text().strip())
        s.setValue(SETTINGS + "intervall", self.intervall.currentData())
        s.setValue(SETTINGS + "uhrzeit", self.uhrzeit.time().toString("HH:mm"))
        s.setValue(SETTINGS + "laender_v2", _auswahl_merken(self.laender))
        s.setValue(SETTINGS + "mit_gesamt", self.cb_gesamt.isChecked())
        s.setValue(SETTINGS + "mit_bund", self.cb_bund.isChecked())
        if self.themen.count():                        # Themen gibt es erst nach der Anmeldung
            s.setValue(SETTINGS + "themen_v2", _auswahl_merken(self.themen))
        if self.server_abo is not None:
            s.setValue(SETTINGS + "bereiche", [k for k, cb in self.cb_bereich.items() if cb.isChecked()])

    # ------------------------------------------------------------------ Zustand
    def _laeuft(self) -> bool:
        return self.aufgabe is not None or self.anmeldung is not None

    def _zustand(self):
        laeuft = self._laeuft()
        bereit = self.reiter.currentIndex() == DEMO or self.server_abo is not None
        self.reiter.tabBar().setEnabled(not laeuft)    # nicht das ganze QTabWidget: die Hilfe bleibt erreichbar
        for i in range(self.reiter.count()):
            self.reiter.widget(i).setEnabled(not laeuft)
        self.ziel.setEnabled(not laeuft)
        self.bt_ziel.setEnabled(not laeuft)
        for w in (self.bt_pruefen, self.bt_laden):
            w.setEnabled(bereit and not laeuft)
        self.bt_auto_ein.setEnabled(self.server_abo is not None and not laeuft)
        self.bt_abbrechen.setEnabled(laeuft)

    def _reiter_gewechselt(self, neu: int):
        alt = ABO if neu == DEMO else DEMO
        if self.ziel.text().strip():                   # beim ersten Laden ist das Feld noch leer
            self._ziele[alt] = self.ziel.text().strip()
        self.ziel.setText(self._ziele[neu])
        self.tabelle.setRowCount(0)
        self.zeilen = {}
        self.plan = None
        self.lb_summe.setText("")
        self.lb_fortschritt.setText("")
        self.balken.setValue(0)
        if neu == ABO:
            self._zugang_laden()
        self._reiterhoehe()
        self._zustand()

    def _ziel_waehlen(self):
        ordner = QFileDialog.getExistingDirectory(self, "Zielordner wählen", self.ziel.text())
        if ordner:
            self.ziel.setText(ordner)

    def _ordner_oeffnen(self):
        ordner = self.ziel.text().strip()
        if not ordner:
            return
        try:
            Path(ordner).mkdir(parents=True, exist_ok=True)
        except OSError as e:
            QMessageBox.warning(self, "Geodatenabo", f"Der Ordner lässt sich nicht anlegen: {e}")
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(ordner))

    def _melde(self, stufe: str, text: str):
        if stufe != "DEBUG":
            self.protokoll.appendPlainText((f"{stufe}: " if stufe in ("WARNING", "ERROR") else "") + text)

    # ------------------------------------------------------------------ Anmelden (Abo)
    def verbinden(self):
        if self._laeuft():
            return
        if not (self.benutzer.text().strip() and self.passwort.text()):
            QMessageBox.warning(self, "Geodatenabo", "Bitte Benutzer und Passwort eingeben.")
            return
        # Im Hintergrund: bei gesperrtem Port oder langsamem Netz bliebe QGIS sonst bis zur Zeitüberschreitung stehen
        self.lb_zugang.setText("Anmeldung läuft …")
        self.anmeldung = AnmeldeAufgabe(self.benutzer.text().strip(), self.passwort.text(), self.server_abo)
        self.server_abo = None
        self.anmeldung.fertig.connect(self._angemeldet)
        QgsApplication.taskManager().addTask(self.anmeldung)
        self._zustand()

    def _angemeldet(self, anmeldung: AnmeldeAufgabe):
        if anmeldung is not self.anmeldung:
            return                                     # abgebrochen und inzwischen neu gestartet
        self.anmeldung = None
        if anmeldung.isCanceled() or anmeldung.server is None:
            self.lb_zugang.setText("Anmeldung abgebrochen" if anmeldung.isCanceled()
                                   else f"Anmeldung fehlgeschlagen: {anmeldung.fehler}")
            self._zustand()
            return
        server, zugaenge, themen = anmeldung.server, anmeldung.zugaenge, anmeldung.themen
        self.server_abo = server
        self._formate_begrenzen(anmeldung.formate)
        # Die geplante Aufgabe hat eine eigene, mit DPAPI verschlüsselte Kopie des Passworts - nach einer
        # Passwortänderung mitziehen, sonst scheitert die Aufgabe bei jedem Lauf
        if os.name == "nt" and G.passwort_laden(server.benutzer) is not None:
            G.passwort_speichern(server.benutzer, server.passwort)
        if self.merken.isChecked():
            if not zugang.speichern(server.benutzer, server.passwort):
                self._melde("WARNING", "Zugangsdaten konnten nicht in QGIS gespeichert werden")
        else:
            try:
                zugang.vergessen()
            except Exception:  # nosec B110 - nichts gespeichert oder Datenbank gesperrt
                pass
        s = QgsSettings()
        gespeichert = set(_liste(s.value(SETTINGS + "bereiche", [])))
        im_abo = [b for b, z in zugaenge.items() if z]
        for b, cb in self.cb_bereich.items():
            cb.setEnabled(bool(zugaenge.get(b)))
            cb.setChecked(bool(zugaenge.get(b)) and (not gespeichert or b in gespeichert))
        self.themen.clear()
        for t in themen:
            _eintrag(self.themen, t.replace("_", " "), t)
        self._stellt_wieder_her = True                 # gespeicherte Themen sollen den Bereich nicht anhaken
        _auswahl_wiederherstellen(self.themen, _auswahl_lesen(s, "themen"))
        self._stellt_wieder_her = False
        self._alle_knopf(self.themen, self.bt_alle_themen)
        text = ", ".join(G.BEREICHE[b][1] for b in im_abo) or "keine Daten"
        self.lb_zugang.setText(f"Angemeldet als {server.benutzer}. Ihr Abo: {text}")
        self._zustand()

    def _formate_begrenzen(self, erlaubt: list[str]):
        """Manche Zugänge enthalten nur ein Format: nur diese sind wählbar ("beides" nur mit beiden)."""
        box = self.format_abo
        for i in range(box.count()):
            wert = box.itemData(i)
            ok = not erlaubt or (wert in erlaubt if wert != "beide" else len(erlaubt) > 1)
            eintrag = box.model().item(i)
            if eintrag is not None:
                eintrag.setEnabled(ok)
            if not ok and box.currentIndex() == i:
                box.setCurrentIndex(max(box.findData(erlaubt[0]), 0))

    # ------------------------------------------------------------------ Prüfen / Herunterladen
    def _server_und_auswahl(self):
        if self.reiter.currentIndex() == DEMO:
            bereiche = [b for b, cb in self.cb_demo.items() if cb.isChecked()]
            if not bereiche:
                QMessageBox.warning(self, "Geodatenabo", "Bitte ALKIS, ATKIS oder Zusatzdaten anhaken.")
                return None, None
            return G.ManifestQuelle(G.DEMO_URL), G.Auswahl(bereiche, self.format_demo.currentData())
        bereiche = [b for b, cb in self.cb_bereich.items() if cb.isChecked()]
        if not bereiche:
            QMessageBox.warning(self, "Geodatenabo", "Bitte mindestens einen Bereich anhaken.")
            return None, None
        # Nichts angehakt heißt nichts (nicht "alle") - dafür gibt es "Alle auswählen". Ohne Bundesland bleiben für
        # ALKIS/ATKIS nur die bundesweiten Pakete, wenn sie angehakt sind.
        fehlt = []
        mit_bund = self.cb_bund.isChecked()
        if any(b in bereiche for b in G.NACH_LAND) and not _angehakt(self.laender) and not mit_bund:
            fehlt.append("ALKIS/ATKIS ist angehakt, aber kein Bundesland und auch nicht die bundesweiten Pakete.")
        if "zusatz" in bereiche and self.themen.count() and not _angehakt(self.themen):
            fehlt.append("Zusatzdaten sind angehakt, aber kein Thema.")
        if fehlt:
            QMessageBox.warning(self, "Geodatenabo", "\n".join(fehlt) + "\n\nBitte anhaken oder „Alle auswählen“.")
            return None, None
        # alle angehakt -> leere Liste an den Kern = alle (auch Themen, die später dazukommen)
        laender = [] if self._alle_angehakt(self.laender) else _angehakt(self.laender) or [G.KEIN_LAND]
        themen = [] if self._alle_angehakt(self.themen) else _angehakt(self.themen)
        return self.server_abo, G.Auswahl(bereiche, self.format_abo.currentData(), laender, themen,
                                          self.cb_gesamt.isChecked(), mit_bund)

    def starten(self, modus: str):
        server, auswahl = self._server_und_auswahl()
        ziel = self.ziel.text().strip()
        if auswahl is None:
            return
        if not ziel:
            QMessageBox.warning(self, "Geodatenabo", "Bitte einen Zielordner wählen.")
            return
        self._einstellungen_speichern()
        if modus == "pruefen":
            self.tabelle.setRowCount(0)
            self.zeilen = {}
            self.lb_summe.setText("")
        self.balken.setValue(0)
        self.lb_fortschritt.setText("Prüfe …")
        self.protokoll.appendPlainText(f"--- {'Prüfen' if modus == 'pruefen' else 'Herunterladen'} "
                                       f"({self.reiter.tabText(self.reiter.currentIndex())}) ---")
        self.aufgabe = GeodatenaboAufgabe(modus, server, Path(ziel), auswahl)
        self.aufgabe.meldung.connect(self._melde)
        self.aufgabe.fortschritt.connect(self._fortschritt)
        self.aufgabe.paketbeginn.connect(self._paketbeginn)
        self.aufgabe.paketende.connect(self._paketende)
        self.aufgabe.fertig.connect(self._fertig)
        QgsApplication.taskManager().addTask(self.aufgabe)
        self._zustand()

    def abbrechen(self):
        if self.anmeldung is not None:                 # das Ergebnis wird dann verworfen
            self.anmeldung.cancel()
        if self.aufgabe is not None:
            self.lb_fortschritt.setText("Wird abgebrochen … (die bereits geladenen Teile bleiben erhalten)")
            self.aufgabe.cancel()

    def _fortschritt(self, schritt: str, fertig: float, gesamt: float, rate: float):
        if gesamt:
            self.balken.setValue(int(1000 * fertig / gesamt))
        if schritt == "pruefe":
            self.lb_fortschritt.setText(f"Prüfe Paket {int(fertig)} von {int(gesamt)} …")
        else:
            teil = f"{SCHRITTE.get(schritt, schritt)}: {G.gb(fertig)} von {G.gb(gesamt)}"
            if rate:
                teil += f"  ({rate / 1e6:.1f} MB/s, noch {G.dauer((gesamt - fertig) / rate)})"
            self.lb_fortschritt.setText(self._paket_text + "   " + teil)

    def _paketbeginn(self, nr: int, anzahl: int, kurz: str):
        self._paket_text = f"Paket {nr} von {anzahl}"
        self._status(kurz, "wird geladen …")

    def _paketende(self, kurz: str, status: str):
        self._status(kurz, status)

    def _status(self, kurz: str, text: str):
        zeile = self.zeilen.get(kurz)
        if zeile is not None:
            self.tabelle.setItem(zeile, 2, QTableWidgetItem(text))

    def _tabelle_fuellen(self, plan):
        self.tabelle.setRowCount(len(plan.pakete))
        self.zeilen = {}
        for i, p in enumerate(plan.pakete):
            self.zeilen[p.kurz] = i
            self.tabelle.setItem(i, 0, QTableWidgetItem(p.kurz))
            groesse = QTableWidgetItem(G.gb(p.groesse))
            groesse.setTextAlignment(int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter))
            self.tabelle.setItem(i, 1, groesse)
            self.tabelle.setItem(i, 2, QTableWidgetItem(p.status or p.grund))
        self.lb_summe.setText(
            f"{len(plan.pakete)} Paket(e): {len(plan.laden)} zu laden ({G.gb(plan.zip_summe)} Download, "
            f"{G.gb(plan.entpackt_summe)} entpackt), {len(plan.unveraendert)} unverändert. "
            + (f"Platzbedarf {G.gb(plan.bedarf)}, frei {G.gb(plan.frei)}." if plan.laden else "")
            + ("" if plan.platz_ok else "  ACHTUNG: Der Platz reicht nicht – anderen Zielordner wählen "
                                        "oder weniger auswählen."))

    def _fertig(self, aufgabe: GeodatenaboAufgabe):
        self.aufgabe = None
        self.balken.setValue(1000 if not aufgabe.fehler and not aufgabe.abgebrochen else self.balken.value())
        self._zustand()
        if aufgabe.plan is not None:
            self.plan = aufgabe.plan
            self._tabelle_fuellen(aufgabe.plan)
        if aufgabe.fehler:
            self.lb_fortschritt.setText("Fehler – Einzelheiten im Protokoll")
            self._melde("ERROR", aufgabe.fehler)
            self._meldeleiste("Geodatenabo: Fehler", aufgabe.fehler.splitlines()[-1], "Critical")
            return
        if aufgabe.abgebrochen or aufgabe.plan is None or (aufgabe.modus == "laden" and aufgabe.plan.pakete
                                                           and aufgabe.ergebnis is None):
            self.lb_fortschritt.setText("Abgebrochen – beim nächsten Herunterladen wird an derselben Stelle "
                                        "weitergemacht.")
            return
        if aufgabe.plan is not None and not aufgabe.plan.pakete:
            self.lb_fortschritt.setText("Keine Daten für diese Auswahl gefunden.")
            return
        if aufgabe.modus == "pruefen":
            self.lb_fortschritt.setText("Prüfung fertig – mit „Neue Daten herunterladen“ geht es weiter.")
            self._melde("INFO", "Prüfung fertig: " + self.lb_summe.text())
            return
        e = aufgabe.ergebnis
        text = (f"Fertig: {e.geladen} geladen/aktualisiert, {e.unveraendert} unverändert, {e.fehler} Fehler"
                + (f", {e.wartend} warten (Daten in Benutzung)" if e.wartend else "") + f" – {G.dauer(e.dauer)}")
        self.lb_fortschritt.setText(text)
        self._melde("INFO", text + f". Die Daten liegen in {self.ziel.text().strip()}; zum Laden in die Karte die "
                                   ".qlr-Datei eines Pakets in QGIS ziehen.")
        self._meldeleiste("Geodatenabo", text, "Warning" if e.fehler else "Success")

    def _meldeleiste(self, titel: str, text: str, stufe: str):
        if self.iface is None:
            return
        from qgis.core import Qgis
        ebene = getattr(getattr(Qgis, "MessageLevel", Qgis), stufe, None)
        if ebene is None:
            ebene = getattr(Qgis, stufe)
        self.iface.messageBar().pushMessage(titel, text, ebene, 10)
