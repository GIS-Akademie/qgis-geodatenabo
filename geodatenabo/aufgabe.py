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


class GeodatenaboAufgabe(QgsTask):
    """modus 'pruefen': nur plane(); modus 'laden': plane() und fuehre_aus().
    Ergebnis nach dem Ende in .plan, .ergebnis, .fehler (Text) bzw. .abgebrochen."""

    meldung = pyqtSignal(str, str)
    paketbeginn = pyqtSignal(int, int, str)
    fortschritt = pyqtSignal(str, float, float, float)
    paketende = pyqtSignal(str, str)
    fertig = pyqtSignal(object)                        # die Aufgabe selbst

    def __init__(self, modus: str, server, ziel: Path, auswahl, reserve_gb: float = 5.0):
        super().__init__("Geodatenabo: " + ("Daten prüfen" if modus == "pruefen" else "Daten laden"))
        self.modus, self.server, self.ziel, self.auswahl = modus, server, Path(ziel), auswahl
        self.reserve_gb = reserve_gb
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
