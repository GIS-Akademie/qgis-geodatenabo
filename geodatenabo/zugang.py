"""Zugangsdaten in der Authentifizierungs-Datenbank von QGIS (verschlüsselt mit dem QGIS-Hauptpasswort).

Benutzername und Passwort liegen als Konfiguration vom Typ "Basic" unter dem Namen NAME. QGIS fragt beim ersten
Zugriff nach seinem Hauptpasswort bzw. legt es an. (Nur für die automatische Aktualisierung über die
Windows-Aufgabenplanung legt der Kern zusätzlich eine mit Windows-DPAPI verschlüsselte Kopie des Passworts ab - die
Aufgabe läuft außerhalb von QGIS und kommt an diese Datenbank nicht heran.)
"""

from __future__ import annotations

from qgis.core import QgsApplication, QgsAuthMethodConfig

NAME = "GIS-Akademie Geodatenabo"


def _manager():
    return QgsApplication.authManager()


def _konfig_id() -> str | None:
    for kid, konfig in _manager().availableAuthMethodConfigs().items():
        if konfig.name() == NAME:
            return kid
    return None


def laden() -> tuple[str, str] | None:
    """(Benutzer, Passwort) oder None, wenn nichts gespeichert ist bzw. die Datenbank gesperrt bleibt."""
    kid = _konfig_id()
    if not kid:
        return None
    konfig = QgsAuthMethodConfig()
    ergebnis = _manager().loadAuthenticationConfig(kid, konfig, True)
    ok = ergebnis[0] if isinstance(ergebnis, tuple) else ergebnis
    if not ok:
        return None
    benutzer, passwort = konfig.config("username"), konfig.config("password")
    return (benutzer, passwort) if benutzer and passwort else None


def speichern(benutzer: str, passwort: str) -> bool:
    manager = _manager()
    if not manager.setMasterPassword(True):           # verlangt bzw. legt das QGIS-Hauptpasswort an
        return False
    konfig = QgsAuthMethodConfig("Basic")
    kid = _konfig_id()
    if kid:
        konfig.setId(kid)
    konfig.setName(NAME)
    konfig.setConfig("username", benutzer)
    konfig.setConfig("password", passwort)
    if kid:
        ergebnis = manager.updateAuthenticationConfig(konfig)
    else:
        ergebnis = manager.storeAuthenticationConfig(konfig)
    return bool(ergebnis[0] if isinstance(ergebnis, tuple) else ergebnis)


def vergessen() -> bool:
    kid = _konfig_id()
    return bool(kid) and bool(_manager().removeAuthenticationConfig(kid))
