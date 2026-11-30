"""GIS-Akademie Geodatenabo - QGIS-Plugin zum Laden und Aktualisieren der Daten des Geodatenabos."""


def classFactory(iface):  # noqa: N802 (von QGIS vorgegebener Name)
    from .plugin import GeodatenaboPlugin
    return GeodatenaboPlugin(iface)
