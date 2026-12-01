"""Einbindung in QGIS: Menüeintrag unter Erweiterungen und Knopf in der Werkzeugleiste."""

from __future__ import annotations

import os

from qgis.PyQt.QtGui import QIcon
from qgis.PyQt.QtWidgets import QAction

TITEL = "GIS-Akademie Geodatenabo"


class GeodatenaboPlugin:
    def __init__(self, iface):
        self.iface = iface
        self.aktion = None
        self.dialog = None

    def initGui(self):  # noqa: N802
        icon = QIcon(os.path.join(os.path.dirname(__file__), "icon.svg"))
        self.aktion = QAction(icon, "Geodatenabo laden / aktualisieren …", self.iface.mainWindow())
        self.aktion.triggered.connect(self.zeigen)
        self.iface.addPluginToMenu(TITEL, self.aktion)
        self.iface.addToolBarIcon(self.aktion)

    def unload(self):
        if self.dialog is not None:
            self.dialog.abbrechen()                    # ein laufender Download soll nicht unsichtbar weiterlaufen
            self.dialog.close()
            self.dialog.deleteLater()
            self.dialog = None
        self.iface.removePluginMenu(TITEL, self.aktion)
        self.iface.removeToolBarIcon(self.aktion)

    def zeigen(self):
        from .dialog import GeodatenaboDialog
        if self.dialog is None:
            self.dialog = GeodatenaboDialog(self.iface, self.iface.mainWindow())
        self.dialog.show()
        self.dialog.raise_()
        self.dialog.activateWindow()
