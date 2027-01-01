"""Hintergrundaufgabe: Prüfen (plane) bzw. Laden (plane + fuehre_aus) als QgsTask, damit QGIS bedienbar bleibt.

Der Kern meldet sich über eine Rueckmeldung; die leitet alles als Qt-Signal weiter. Die Signale kommen aus dem
Arbeits-Thread und werden von Qt automatisch im Haupt-Thread zugestellt (der Dialog ändert die Oberfläche nur dort).
"""

from __future__ import annotations

import time
import traceback
from pathlib import Path

from qgis.core import QgsTask
from qgis.PyQt.QtCore import pyqtSignal

from . import geodatenabo_download as G


class _Weiterleitung(G.Rueckmeldung):
    """Rueckmeldung des Kerns -> Signale der Aufgabe; Abbruch über den Abbrechen-Knopf von QGIS."""

    def __init__(self, aufgabe: "GeodatenaboAufgabe"):
        self.a = aufgabe
        self._letzte = 0.0

    def meldung(self, stufe, text):
        self.a.meldung.emit(stufe, text)

    def paket(self, nr, anzahl, paket):
        self.a.paketbeginn.emit(nr, anzahl, paket.kurz)

    def fortschritt(self, schritt, fertig, gesamt, rate):
        if time.time() - self._letzte < 0.3 and fertig < gesamt:
            return                                    # Oberfläche nicht mit Signalen fluten
        self._letzte = time.time()
        self.a.fortschritt.emit(schritt, float(fertig), float(gesamt), float(rate))
        if schritt == "pruefe" and gesamt:
            self.a.setProgress(100.0 * fertig / gesamt)

    def paket_fertig(self, paket):
        self.a.paketende.emit(paket.kurz, paket.status)

    def abbrechen(self):
        return self.a.isCanceled()


class AnmeldeAufgabe(QgsTask):
    """Anmeldung im Hintergrund: Server erreichbar?, anmelden, Bereiche/Themen/Formate des Zugangs lesen. Bei
    gesperrtem Port wartet das bis zur Zeitüberschreitung - QGIS bleibt dabei bedienbar.
    Ergebnis nach dem Ende: .fehler (Text) oder .server, .zugaenge, .themen, .formate."""

    fertig = pyqtSignal(object)                        # die Aufgabe selbst

    def __init__(self, benutzer: str, passwort: str, alte_sitzung=None):
        super().__init__("Geodatenabo: Anmelden")
        self.benutzer, self.passwort, self.alte_sitzung = benutzer, passwort, alte_sitzung
        self.server = None
        self.zugaenge: dict = {}
        self.themen: list = []
        self.formate: list = []
        self.fehler = None

    def run(self):
        if self.alte_sitzung is not None:              # nicht bis zum Zeitablauf offen lassen
            try:
                self.alte_sitzung.abmelden()
            except Exception:  # nosec B110 - Abmelden ist nur Höflichkeit
                pass
        try:
            server = G.Server(G.SERVER_URL, G.SERVER_PFAD, self.benutzer, self.passwort)
            if not server.erreichbar():
                raise G.ServerFehler(G.nicht_erreichbar_text(server))
            server.anmelden()
            self.zugaenge = {b: G.bereich_zugang(server, b) for b in G.BEREICHE}
            self.themen = G.themen_auf_server(server) if self.zugaenge.get("zusatz") else []
            self.formate = G.format_zugang(server, [b for b, z in self.zugaenge.items() if z])
            self.server = server
            return True
        except Exception as e:                         # auch Netzwerkfehler (Zeitüberschreitung, Abbruch, Proxy)
            self.fehler = G.verbindungsfehler_text(e)
            return False

    def finished(self, ok):
        self.fertig.emit(self)


class GeodatenaboAufgabe(QgsTask):
    """modus 'pruefen': nur plane(); modus 'laden': plane() und fuehre_aus().
    Ergebnis nach dem Ende in .plan, .ergebnis, .fehler (Text) bzw. .abgebrochen."""

    meldung = pyqtSignal(str, str)
    paketbeginn = pyqtSignal(int, int, str)
    fortschritt = pyqtSignal(str, float, float, float)
    paketende = pyqtSignal(str, str)
    fertig = pyqtSignal(object)                        # die Aufgabe selbst

    def __init__(self, modus: str, server, ziel: Path, auswahl, reserve_gb: float | None = None):
        super().__init__("Geodatenabo: " + ("Daten prüfen" if modus == "pruefen" else "Daten laden"))
        self.modus, self.server, self.ziel, self.auswahl = modus, server, Path(ziel), auswahl
        self.reserve_gb = reserve_gb                   # None: Vorgabe des Kerns (Geodatenabo bzw. Demodaten)
        self.plan = None
        self.ergebnis = None
        self.fehler = None
        self.abgebrochen = False

    def run(self):
        rm = _Weiterleitung(self)
        try:
            self.ziel.mkdir(parents=True, exist_ok=True)
            G.protokoll_einrichten(self.ziel, "INFO", rm)
            with G.Sperre(self.ziel):
                self.plan = G.plane(self.server, self.ziel, self.auswahl, reserve_gb=self.reserve_gb, rm=rm)
                if self.modus == "laden" and self.plan.pakete:
                    self.ergebnis = G.fuehre_aus(self.plan, self.server, sevenzip=G.finde_7zip(None), rm=rm)
                    self.abgebrochen = self.ergebnis.abgebrochen
            return True
        except G.Abgebrochen:
            self.abgebrochen = True
            return True
        except (G.ServerFehler, G.PlatzFehler, OSError, RuntimeError) as e:
            self.fehler = str(e) or repr(e)
            return False
        except Exception:                              # unerwartet: vollständig ins Protokoll
            self.fehler = traceback.format_exc()
            return False
        finally:
            G.protokoll_einrichten(None)

    def finished(self, ok):
        # Abbruch schon in der Warteschlange: run() lief nie, es gibt weder Plan noch Ergebnis
        self.abgebrochen = self.abgebrochen or self.isCanceled()
        self.fertig.emit(self)
