#!/usr/bin/env python
"""geodatenabo_download.py - Geodaten-Abo der GIS-Akademie herunterladen und aktuell halten.

Laedt die Daten des Geodaten-Abos (ALKIS, ATKIS und - im Abo Plus - die Zusatzdaten) vom Server der
GIS-Akademie (Synology, https://gisserver.gis-akademie.de:5011), entpackt sie und haelt sie aktuell.
Welche Bereiche geladen werden koennen, ergibt sich allein aus dem Login. Es wird nur Python (ab 3.9)
ohne Zusatzpakete benoetigt; der Starter Geodaten_laden.cmd findet es selbst (mitgeliefertes Python,
ArcGIS Pro oder QGIS).

Einfachster Start - Doppelklick auf Geodaten_laden.cmd oder ohne Angaben, alles wird abgefragt:

    python geodatenabo_download.py

Mit Angaben:

    python geodatenabo_download.py D:\\Daten --benutzer meinkonto --bereich atkis --format fgdb --laender NW HB
    python geodatenabo_download.py D:\\Daten --nur-pruefen
    python geodatenabo_download.py D:\\Daten --aufgabe-einrichten monatlich
    python geodatenabo_download.py D:\\Daten --automatisch          (so startet die geplante Aufgabe)

Aktualisieren: Jede Lieferung traegt den Monat im Namen, auch wenn sich der Inhalt nicht geaendert hat.
Ob sich etwas geaendert hat, wird deshalb ueber Groesse und MD5-Pruefsumme entschieden - nur wirklich
geaenderte Pakete werden neu geladen und ersetzen die alten Daten an Ort und Stelle. Ergebnis
(Ordnernamen ohne Monat, damit Projekte in ArcGIS/QGIS ihre Pfade behalten):

    <Ziel>\\ALKIS_DATEN\\FGDB\\Nordrhein_Westfalen\\<Kreis>\\nas_<kreis>.gdb (+ .lyrx)
    <Ziel>\\ATKIS_DATEN\\GPKG\\Bremen\\nas_atkis_bremen.gpkg (+ .qlr)
    <Ziel>\\ZUSATZDATEN\\FGDB\\Energie\\Offshore_BSH_FGDB\\...
"""

from __future__ import annotations

import argparse
import datetime as dt
import getpass
import glob
import hashlib
import io
import json
import logging
import os
import re
import shutil
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from xml.sax.saxutils import escape

VERSION = "2.7.0"
SERVER_URL = "https://gisserver.gis-akademie.de:5011"
SERVER_PFAD = "/extern"
# Oeffentliche Demodaten (ALKIS/ATKIS Bremen) ohne Login, Port 443: manifest.json + Dateien in derselben Gliederung
DEMO_URL = "https://download.gis-akademie.de/demodaten"
# Kurzname -> (Ordner auf dem Server, Anzeigename). ALKIS/ATKIS sind nach Bundesland gegliedert, Zusatzdaten nach Thema.
BEREICHE = {"alkis": ("ALKIS_DATEN", "ALKIS"), "atkis": ("ATKIS_DATEN", "ATKIS"),
            "zusatz": ("ZUSATZDATEN", "Zusatzdaten")}
NACH_LAND = ("alkis", "atkis")
FORMATE = {"fgdb": "FGDB", "gpkg": "GPKG"}
ISO = {"BW": "Baden_Wuerttemberg", "BY": "Bayern", "BE": "Berlin", "BB": "Brandenburg", "HB": "Bremen",
       "HH": "Hamburg", "HE": "Hessen", "MV": "Mecklenburg_Vorpommern", "NI": "Niedersachsen",
       "NW": "Nordrhein_Westfalen", "RP": "Rheinland_Pfalz", "SL": "Saarland", "SN": "Sachsen",
       "ST": "Sachsen_Anhalt", "SH": "Schleswig_Holstein", "TH": "Thueringen"}
ZIP_RE = re.compile(r"^(?P<stamm>.+?)_(?P<fmt>FGDB|GPKG)_(?P<jahr>\d{4})_(?P<monat>\d{2})\.zip$", re.IGNORECASE)
# Sonderablagen: Ordner eines Bereichs, die nicht nach <FORMAT>/<Thema>/ gegliedert sind, sondern nach
# <Ordner>/<Gruppe>/ mit eigenen Formatkuerzeln - z. B. der Geocoder (SQLITE-Datenbank fuer das QGIS-Plugin,
# LOCATOR fuer ArcGIS Pro, das Plugin selbst als Zip mit Versionsnummer). Der Ordnername ist zugleich das Thema.
SONDERABLAGEN = {"zusatz": ("Geocoder",)}
SONDER_ZIP_RE = re.compile(r"^(?P<stamm>.+?)_(?P<fmt>[A-Za-z0-9]+)_(?P<jahr>\d{4})_(?P<monat>\d{2})\.zip$")
VERSION_ZIP_RE = re.compile(r"^(?P<stamm>.+?)[_-](?P<version>\d+(?:\.\d+)+)\.zip$")
# Formatkuerzel einer Sonderablage -> Formatwahl des Kunden (FGDB = ArcGIS, GPKG = QGIS); unbekannte immer laden
SONDERFORMATE = {"FGDB": "FGDB", "GPKG": "GPKG", "SQLITE": "GPKG", "LOCATOR": "FGDB"}
MD5_RE = re.compile(r"\b[0-9a-fA-F]{32}\b")
SIEBENZIP = [r"C:\Program Files\7-Zip\7z.exe", r"C:\Program Files (x86)\7-Zip\7z.exe"]
EINSTELLUNGEN = "geodatenabo_download.json"
LOGDATEI = "geodatenabo_download.log"
AUFGABE = "GIS-Akademie Geodatenabo-Download"
APPDIR = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "GIS-Akademie" / "Geodatenabo-Download"
KEIN_ZUGRIFF = {105, 407}            # 402 = FileStation ausgelastet: ein Fehler, kein fehlendes Abo
# Die geplante Aufgabe sendet das gespeicherte Passwort nur an diese Server (nicht an eine Adresse aus der
# Einstellungsdatei im Zielordner - der kann auf einem gemeinsamen Laufwerk liegen)
ERLAUBTE_SERVER = {SERVER_URL}
BLOCK = 8 * 1024 * 1024
GB = 1e9
TIMEOUT = 120

log = logging.getLogger("geodaten")


# ---------------------------------------------------------------------------
# Hilfsfunktionen
# ---------------------------------------------------------------------------

def gb(n: int | float) -> str:
    if n < 0:
        return "?"
    if n >= GB:
        return f"{n / GB:,.1f} GB".replace(",", ".")
    return f"{n / 1e6:,.0f} MB".replace(",", ".")


def dauer(sek: float) -> str:
    sek = int(sek)
    h, r = divmod(sek, 3600)
    m, s = divmod(r, 60)
    return f"{h}h {m:02d}min" if h else (f"{m}min {s:02d}s" if m else f"{s}s")


def freier_platz(pfad: Path) -> int:
    p = Path(pfad)
    while not p.exists() and p.parent != p:
        p = p.parent
    return shutil.disk_usage(p).free


def finde_7zip(vorgabe: str | None) -> Path | None:
    for k in ([vorgabe] if vorgabe else []) + SIEBENZIP:
        if k and Path(k).is_file():
            return Path(k)
    w = shutil.which("7z")
    return Path(w) if w else None


def ist_gesamt(stamm: str) -> bool:
    """Landesweit zusammengefuehrtes ALKIS/ATKIS-Paket: Namensteil GESAMT (exakt, wie in den Lieferungen)."""
    return "GESAMT" in stamm.upper().replace("-", "_").split("_")


def _normiert(text: str) -> str:
    t = text.strip().lower()
    for alt, neu in (("ä", "ae"), ("ö", "oe"), ("ü", "ue"), ("ß", "ss"), ("-", "_"), (" ", "_")):
        t = t.replace(alt, neu)
    return t


LAND_ALIAS = {"NRW": "NW"}


def land_passt(land: str, muster: list[str]) -> bool:
    """Exakter Vergleich mit dem Ordnernamen: Kuerzel (NW, BY ...) oder ausgeschriebener Name (Bremen,
    Sachsen_Anhalt, 'Sachsen-Anhalt'). Kein Teilstring - 'SN' darf nicht Sachsen-Anhalt und Niedersachsen treffen."""
    if not muster:
        return True
    land_n = _normiert(land)
    for m in muster:
        if not m.strip():
            continue
        kz = LAND_ALIAS.get(m.strip().upper(), m.strip().upper())
        if kz in ISO and _normiert(ISO[kz]) == land_n:
            return True
        if _normiert(m) == land_n:
            return True
    return False


def verbindungsfehler_text(e: BaseException) -> str:
    """Grund eines Verbindungsfehlers fuer den Nutzer: ein Zertifikatsproblem (Firmennetz mit TLS-Pruefung) ist
    etwas anderes als ein gesperrter Port."""
    grund = getattr(e, "reason", e)
    if isinstance(grund, ssl.SSLError) or "CERTIFICATE" in str(grund).upper():
        return ("Das Sicherheitszertifikat des Servers wurde nicht akzeptiert - im Firmennetz prüft vermutlich eine "
                "Firewall die verschlüsselte Verbindung (bitte an Ihre IT wenden)")
    return str(grund) or type(e).__name__


def thema_passt(thema: str, muster: list[str]) -> bool:
    """Genau dieses Thema (Schreibweise egal: Gross/Klein, Leerzeichen/Unterstrich, Umlaute) - nicht "enthaelt",
    sonst kaeme mit "Energie" auch "Erneuerbare_Energien" mit."""
    return not muster or any(m.strip() and _normiert(m) == _normiert(thema) for m in muster)


def interaktive_konsole() -> bool:
    try:
        return sys.stdout.isatty()
    except Exception:
        return False


# ---------------------------------------------------------------------------
# Schnittstelle zur Oberflaeche: Rueckmeldung, Abbruch, Fehlerarten, Protokoll
# ---------------------------------------------------------------------------

class Abgebrochen(Exception):
    """Vom Benutzer abgebrochen. Alles bleibt in einem Zustand, in dem der naechste Lauf weitermacht."""

    def __init__(self, text: str = "Abgebrochen - beim naechsten Start wird weitergemacht."):
        super().__init__(text)


class PlatzFehler(RuntimeError):
    """Nicht genug Platz auf dem Ziellaufwerk."""


class Rueckmeldung:
    """Was der Kern einer Oberflaeche mitteilt - und woher er erfaehrt, dass abgebrochen werden soll.

    Eine Oberflaeche leitet ab und ueberschreibt, was sie braucht. Alle Methoden werden aus dem Thread aufgerufen,
    in dem der Kern laeuft (bei einer Oberflaeche meist ein Hintergrund-Thread): Fenster nicht direkt aendern,
    sondern z. B. ueber ein Qt-Signal. Meldungen (Info, Warnung, Fehler) kommen ueber das Protokoll, siehe
    protokoll_einrichten().
    """

    def meldung(self, stufe: str, text: str) -> None:
        """Eine Protokollzeile; stufe = DEBUG, INFO, WARNING oder ERROR."""

    def paket(self, nr: int, anzahl: int, paket: "Paket") -> None:
        """Ein Paket wird jetzt geladen (nr von anzahl)."""

    def fortschritt(self, schritt: str, fertig: int, gesamt: int, rate: float) -> None:
        """schritt = pruefe (Pakete, Stueckzahl), lade, entpacke (Bytes); rate in Bytes/s (0 = unbekannt).
        gesamt 0 = Umfang unbekannt. Wird oft aufgerufen (je 8 MB bzw. je Datei) - selbst drosseln."""

    def fortschritt_ende(self, schritt: str) -> None:
        """Der Schritt ist fertig (oder abgebrochen)."""

    def paket_fertig(self, paket: "Paket") -> None:
        """Paket abgeschlossen; Ergebnis in paket.status."""

    def abbrechen(self) -> bool:
        """True, sobald der Benutzer abbrechen will. Wird an sicheren Stellen abgefragt."""
        return False


KEINE_RUECKMELDUNG = Rueckmeldung()


def _pruefe_abbruch(rm: Rueckmeldung) -> None:
    if rm.abbrechen():
        raise Abgebrochen()


class KonsolenRueckmeldung(Rueckmeldung):
    """Die Kommandozeile: Protokollzeilen auf stdout, Fortschritt als ueberschriebene Zeile (nur in einer Konsole);
    abgebrochen wird mit Strg+C."""

    def __init__(self):
        self._letzte = 0.0
        self._offen = False

    def meldung(self, stufe: str, text: str) -> None:
        sys.stdout.write(f"{dt.datetime.now():%Y-%m-%d %H:%M:%S} {stufe:<7s} {text}\n")
        sys.stdout.flush()

    def fortschritt(self, schritt: str, fertig: int, gesamt: int, rate: float) -> None:
        if schritt == "pruefe" or not interaktive_konsole():
            return
        if time.time() - self._letzte < 2 and fertig < gesamt:
            return
        self._letzte, self._offen = time.time(), True
        rest = (gesamt - fertig) / rate if rate and gesamt else 0
        sys.stdout.write(f"\r    {schritt} {fertig / max(gesamt, 1) * 100:5.1f}%  {gb(fertig)} / {gb(gesamt)}"
                         + (f"  {rate / 1e6:6.1f} MB/s  Rest {dauer(rest)}   " if rate else "   "))
        sys.stdout.flush()

    def fortschritt_ende(self, schritt: str) -> None:
        if self._offen and interaktive_konsole():
            sys.stdout.write("\n")
        self._letzte, self._offen = 0.0, False


class _MeldungsHandler(logging.Handler):
    def __init__(self, rm: Rueckmeldung):
        super().__init__()
        self.rm = rm

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self.rm.meldung(record.levelname, record.getMessage())
        except Exception:
            self.handleError(record)


def protokoll_einrichten(ziel: Path | None, stufe: str = "INFO", rm: Rueckmeldung | None = None) -> None:
    """Protokoll des Kerns: Datei <ziel>/geodatenabo_download.log und Meldungen an die Rueckmeldung.
    Nur der eigene Logger wird eingerichtet - das Logging des Programms, in dem der Kern laeuft (QGIS, ArcGIS Pro),
    bleibt unberuehrt. Mehrfach aufrufbar; ersetzt die eigenen Handler."""
    for h in [h for h in log.handlers if getattr(h, "_geodaten", False)]:
        log.removeHandler(h)
        h.close()
    log.setLevel(getattr(logging, stufe))
    log.propagate = False
    handler: list[logging.Handler] = []
    if ziel is not None:
        datei = ziel / LOGDATEI
        try:
            if datei.exists() and datei.stat().st_size > 5_000_000:
                os.replace(datei, datei.with_suffix(".log.1"))
        except OSError:
            pass
        fh = logging.FileHandler(datei, encoding="utf-8")
        fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)-7s %(message)s", "%Y-%m-%d %H:%M:%S"))
        handler.append(fh)
    if rm is not None:
        handler.append(_MeldungsHandler(rm))
    for h in handler:
        h._geodaten = True
        log.addHandler(h)


def lies_json(pfad: Path) -> dict | None:
    try:
        return json.loads(pfad.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None


def schreibe_json(pfad: Path, daten: dict) -> None:
    pfad.parent.mkdir(parents=True, exist_ok=True)
    tmp = pfad.with_name(pfad.name + ".tmp")
    tmp.write_text(json.dumps(daten, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, pfad)


def _ohne_zertifikatspruefung() -> ssl.SSLContext:
    """Nur fuer die Kommandozeilen-Option --unsicher (ausdruecklich vom Nutzer gewaehlt, z. B. hinter einem
    Proxy mit eigenem Zertifikat): TLS ohne Pruefung des Server-Zertifikats. Das QGIS-Plugin nutzt das nie."""
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    return ctx


def md5_datei(pfad: Path) -> str:
    h = hashlib.md5(usedforsecurity=False)          # Pruefsumme fuer den Vergleich, keine Sicherheit
    with open(pfad, "rb") as f:
        for block in iter(lambda: f.read(BLOCK), b""):
            h.update(block)
    return h.hexdigest()


# ---------------------------------------------------------------------------
# Zugangsdaten (Windows-DPAPI: nur dieser Windows-Benutzer auf diesem Rechner kann sie entschluesseln)
# ---------------------------------------------------------------------------

def _dpapi(daten: bytes, schuetzen: bool) -> bytes:
    import ctypes
    from ctypes import wintypes

    class BLOB(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    def blob(b: bytes):
        puffer = ctypes.create_string_buffer(b, len(b))
        return BLOB(len(b), ctypes.cast(puffer, ctypes.POINTER(ctypes.c_char))), puffer

    crypt32, kernel32 = ctypes.windll.crypt32, ctypes.windll.kernel32
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    ein, _p1 = blob(daten)
    entropie, _p2 = blob(b"GIS-Akademie Geodatenabo-Download")
    aus = BLOB()
    fn = crypt32.CryptProtectData if schuetzen else crypt32.CryptUnprotectData
    if not fn(ctypes.byref(ein), None, ctypes.byref(entropie), None, None, 0x01, ctypes.byref(aus)):
        raise OSError(ctypes.WinError())
    try:
        return ctypes.string_at(aus.pbData, aus.cbData)
    finally:
        kernel32.LocalFree(ctypes.cast(aus.pbData, ctypes.c_void_p))


def _zugang_datei(benutzer: str) -> Path:
    return APPDIR / ("zugang_%s.bin" % re.sub(r"[^A-Za-z0-9_.-]", "_", benutzer.lower()))


def passwort_speichern(benutzer: str, passwort: str) -> None:
    if os.name != "nt":
        raise OSError("Passwort speichern geht nur unter Windows")
    APPDIR.mkdir(parents=True, exist_ok=True)
    _zugang_datei(benutzer).write_bytes(_dpapi(passwort.encode("utf-8"), True))


def passwort_laden(benutzer: str) -> str | None:
    p = _zugang_datei(benutzer)
    if os.name != "nt" or not p.is_file():
        return None
    try:
        return _dpapi(p.read_bytes(), False).decode("utf-8")
    except OSError:
        return None


def passwort_vergessen(benutzer: str) -> bool:
    p = _zugang_datei(benutzer)
    if p.is_file():
        p.unlink()
        return True
    return False


# ---------------------------------------------------------------------------
# Synology File-Station-API (nur Standardbibliothek)
# ---------------------------------------------------------------------------

class ServerFehler(RuntimeError):
    def __init__(self, text: str, code: int | None = None):
        super().__init__(text)
        self.code = code


_DSM_FEHLER = {400: "Benutzername oder Passwort falsch", 401: "Konto gesperrt", 402: "Keine Berechtigung",
               403: "2-Faktor-Code erforderlich (--otp)", 404: "2-Faktor-Code falsch",
               406: "2-Faktor-Code erforderlich (--otp)", 407: "Keine Berechtigung", 408: "Ordner nicht gefunden",
               119: "Sitzung abgelaufen", 105: "Keine Berechtigung fuer diesen Ordner"}


@dataclass
class Eintrag:
    name: str
    pfad: str
    ist_ordner: bool
    groesse: int = 0
    mtime: int = 0


class Server:
    """Anmelden, Ordner auflisten, Pruefsummen, Dateien herunterladen - ueber SYNO.API.Auth / SYNO.FileStation."""

    def __init__(self, url: str, wurzel: str, benutzer: str, passwort: str, otp: str | None = None,
                 verify: bool = True):
        self.url = url.rstrip("/")
        self.wurzel = "/" + wurzel.strip("/")
        self.benutzer, self.passwort, self.otp = benutzer, passwort, otp
        self.ctx = None if verify else _ohne_zertifikatspruefung()
        self.sid: str | None = None
        self.range_ok: bool | None = None
        self.md5_ok = True
        self.umfang = "Ihrem Abo"           # fuer Meldungen "<Bereich>: nicht in <umfang> enthalten"
        self.md5_guenstig = False           # True: Pruefsumme ohne Aufwand bekannt -> jeden Download pruefen

    # --- Grundlagen ---------------------------------------------------------
    def _oeffne(self, params: dict, headers: dict | None = None, cgi: str = "entry.cgi", post: bool = False):
        daten = urllib.parse.urlencode(params)
        if post:
            req = urllib.request.Request(f"{self.url}/webapi/{cgi}", data=daten.encode("utf-8"), headers=headers or {})
        else:
            req = urllib.request.Request(f"{self.url}/webapi/{cgi}?{daten}", headers=headers or {})
        return urllib.request.urlopen(req, timeout=TIMEOUT, context=self.ctx)

    def _api(self, api: str, version: int, method: str, _post: bool = False, _neu: bool = True, **params):
        p = dict(params, api=api, version=version, method=method)
        if self.sid:
            p["_sid"] = self.sid
        with self._oeffne(p, post=_post) as r:
            antwort = json.loads(r.read().decode("utf-8"))
        if not antwort.get("success"):
            code = (antwort.get("error") or {}).get("code")
            if code in (106, 107, 119) and _neu and api != "SYNO.API.Auth":
                log.info("Sitzung abgelaufen - melde neu an")
                self.anmelden()
                return self._api(api, version, method, _post, False, **params)
            raise ServerFehler(f"{_DSM_FEHLER.get(code, 'Serverfehler')} (Code {code}, {api}.{method})", code)
        return antwort.get("data", {})

    def erreichbar(self) -> bool:
        try:
            with self._oeffne({"api": "SYNO.API.Info", "version": 1, "method": "query",
                               "query": "SYNO.FileStation.List"}, cgi="query.cgi") as r:
                self.fehlergrund = ""
                return bool(json.loads(r.read().decode("utf-8")).get("success"))
        except Exception as e:
            self.fehlergrund = verbindungsfehler_text(e)
            return False

    def anmelden(self) -> None:
        self.sid = None
        params = {"account": self.benutzer, "passwd": self.passwort, "session": "FileStation", "format": "sid"}
        if self.otp:
            params["otp_code"] = self.otp
        self.sid = self._api("SYNO.API.Auth", 6, "login", _post=True, **params).get("sid")
        if not self.sid:
            raise ServerFehler("Anmeldung fehlgeschlagen (keine Sitzung)")
        log.info(f"Angemeldet am Server als {self.benutzer}")

    def abmelden(self) -> None:
        if self.sid:
            try:
                self._api("SYNO.API.Auth", 6, "logout", session="FileStation")
            except Exception:
                pass
            self.sid = None

    # --- Dateien ------------------------------------------------------------
    def liste(self, *teile: str) -> list[Eintrag]:
        ordner = str(PurePosixPath(self.wurzel).joinpath(*teile))
        erg: list[Eintrag] = []
        offset = 0
        while True:
            daten = self._api("SYNO.FileStation.List", 2, "list", folder_path=ordner, offset=offset, limit=1000,
                              additional=json.dumps(["size", "time"]), sort_by="name")
            dateien = daten.get("files", [])
            for f in dateien:
                a = f.get("additional") or {}
                erg.append(Eintrag(f["name"], f["path"], bool(f.get("isdir")), int(a.get("size") or 0),
                                   int((a.get("time") or {}).get("mtime") or 0)))
            offset += len(dateien)
            if not dateien or offset >= int(daten.get("total", 0)):
                break
        return erg

    def md5(self, pfad: str, max_min: int = 60, rm: Rueckmeldung = KEINE_RUECKMELDUNG) -> str:
        """MD5 rechnet die Synology selbst (ca. 100 MB/s) - es wird nichts uebertragen."""
        taskid = self._api("SYNO.FileStation.MD5", 2, "start", file_path=pfad)["taskid"]
        t0 = time.time()
        while True:
            d = self._api("SYNO.FileStation.MD5", 2, "status", taskid=json.dumps(taskid))
            if d.get("finished"):
                if not d.get("md5"):
                    raise ServerFehler("MD5: keine Pruefsumme erhalten")
                return d["md5"].lower()
            if time.time() - t0 > max_min * 60:
                raise ServerFehler(f"MD5-Berechnung fuer {pfad} dauert zu lange")
            warte_bis = time.time() + (1 if time.time() - t0 < 10 else 5)
            while time.time() < warte_bis:
                _pruefe_abbruch(rm)
                time.sleep(0.2)

    def _download_params(self, pfad: str) -> dict:
        return {"api": "SYNO.FileStation.Download", "version": 2, "method": "download",
                "path": json.dumps([pfad]), "mode": "download", "_sid": self.sid}

    def _download(self, pfad: str, headers: dict | None = None):
        """Antwort eines Downloads; bei abgelaufener Sitzung einmal neu anmelden."""
        for versuch in (1, 2):
            r = self._oeffne(self._download_params(pfad), headers)
            if not r.headers.get("Content-Type", "").startswith("application/json"):
                return r
            with r:
                text = r.read(2000).decode("utf-8", "replace")
            try:
                code = (json.loads(text).get("error") or {}).get("code")
            except ValueError:
                code = None
            if code in (106, 107, 119) and versuch == 1:
                self.anmelden()
                continue
            raise ServerFehler(f"Download verweigert: {_DSM_FEHLER.get(code, text[:200])} (Code {code})", code)

    def lies_text(self, pfad: str, max_bytes: int = 64 * 1024) -> str:
        with self._download(pfad) as r:
            return r.read(max_bytes).decode("utf-8", "replace")

    def _bereich(self, pfad: str, von: int, bis: int) -> bytes:
        try:
            r = self._download(pfad, {"Range": f"bytes={von}-{bis - 1}"})
        except urllib.error.HTTPError as e:
            raise ServerFehler(f"Range-Request abgelehnt ({e.code})")
        with r:
            if r.status != 206:
                self.range_ok = False
                raise ServerFehler("Server unterstuetzt keine Range-Requests")
            self.range_ok = True
            return r.read()

    def zipinfo(self, pfad: str, groesse: int) -> tuple[int, int]:
        """(entpackte Groesse, Anzahl Dateien) aus dem Zip-Verzeichnis - nur das Dateiende wird gelesen."""
        with zipfile.ZipFile(_FernDatei(self, pfad, groesse)) as zf:
            infos = zf.infolist()
            return sum(i.file_size for i in infos), len(infos)

    def hole(self, pfad: str, ziel: Path, groesse: int = 0, mtime: int = 0,
             rm: Rueckmeldung = KEINE_RUECKMELDUNG) -> str:
        """Download mit Fortschritt; eine vorhandene Teildatei wird fortgesetzt, aber nur, wenn sie von derselben
        Serverdatei stammt (Groesse und Aenderungszeit stehen in <teil>.info). Rueckgabe: MD5 der Datei.
        Abbruch (rm.abbrechen) nach jedem Block: die Teildatei bleibt und wird beim naechsten Mal fortgesetzt."""
        ziel.parent.mkdir(parents=True, exist_ok=True)
        teil = ziel.with_name(ziel.name + ".teil")
        info = teil.with_name(teil.name + ".info")
        herkunft = {"pfad": pfad, "groesse": groesse, "mtime": mtime}
        vorhanden = teil.stat().st_size if teil.exists() else 0
        if vorhanden and (lies_json(info) != herkunft or (groesse and vorhanden > groesse)):
            log.info("    Teildatei stammt von einem anderen Stand der Serverdatei - Download beginnt von vorn")
            vorhanden = 0
        if groesse and vorhanden == groesse:
            # Abbruch zwischen letztem Block und Umbenennen: Datei ist schon vollstaendig (Range waere 416)
            log.info("    Teildatei ist bereits vollstaendig")
            return self._fertig(teil, ziel, info, md5_datei(teil))
        schreibe_json(info, herkunft)
        headers = {"Range": f"bytes={vorhanden}-"} if vorhanden and self.range_ok is not False else {}
        try:
            r = self._download(pfad, headers)
        except urllib.error.HTTPError as e:
            if e.code != 416 or not headers:
                raise
            log.info("    Fortsetzen abgelehnt (416) - Download beginnt von vorn")
            vorhanden = 0
            r = self._download(pfad)
        h = hashlib.md5(usedforsecurity=False)
        with r:
            fortsetzen = r.status == 206 and vorhanden > 0
            if vorhanden and not fortsetzen:
                log.info("    Fortsetzen nicht moeglich - Download beginnt von vorn")
                vorhanden = 0
            elif vorhanden:
                log.info(f"    setze Download bei {gb(vorhanden)} fort")
                with open(teil, "rb") as alt:
                    for block in iter(lambda: alt.read(BLOCK), b""):
                        h.update(block)
            gesamt = groesse or (vorhanden + int(r.headers.get("Content-Length") or 0))
            fertig, start = vorhanden, time.time()
            try:
                with open(teil, "ab" if fortsetzen else "wb") as z:
                    while True:
                        _pruefe_abbruch(rm)
                        block = r.read(BLOCK)
                        if not block:
                            break
                        z.write(block)
                        h.update(block)
                        fertig += len(block)
                        rm.fortschritt("lade", fertig, gesamt, (fertig - vorhanden) / max(time.time() - start, 0.001))
            finally:
                rm.fortschritt_ende("lade")
        if groesse and teil.stat().st_size != groesse:
            raise IOError(f"Download unvollstaendig ({gb(teil.stat().st_size)} von {gb(groesse)}) "
                          "- einfach erneut starten, es wird fortgesetzt")
        return self._fertig(teil, ziel, info, h.hexdigest())

    @staticmethod
    def _fertig(teil: Path, ziel: Path, info: Path, md5: str) -> str:
        if ziel.exists():
            ziel.unlink()
        teil.rename(ziel)
        if info.exists():
            info.unlink()
        return md5


class ManifestQuelle(Server):
    """Oeffentliche Ablage ohne Login (Demodaten): <url>/manifest.json listet alle Dateien mit Groesse und MD5, die
    Dateien liegen darunter in derselben Gliederung wie /extern. Fuer plane()/fuehre_aus() verhaelt sie sich wie die
    Synology (Ordner auflisten, Pruefsumme, Download mit Fortsetzen ueber HTTP-Range) - nur ohne Anmeldung."""

    def __init__(self, url: str = DEMO_URL, verify: bool = True):
        super().__init__(url, "/", "", "", verify=verify)
        self.basis = url.rstrip("/")
        self.umfang = "den Demodaten"
        self.md5_guenstig = True
        self.manifest: dict = {}
        self._dateien: dict[str, dict] = {}

    def _url(self, rel: str) -> str:
        return f"{self.basis}/{urllib.parse.quote(rel.strip('/'))}"

    def _lade_manifest(self) -> None:
        try:
            # Zeitstempel in der Adresse: kein Zwischenspeicher liefert ein altes Manifest
            with urllib.request.urlopen(f"{self._url('manifest.json')}?t={int(time.time())}", timeout=TIMEOUT,
                                        context=self.ctx) as r:
                self.manifest = json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            raise ServerFehler(f"Demodaten nicht verfuegbar ({self.basis}: HTTP {e.code})", e.code)
        except (urllib.error.URLError, ValueError) as e:
            raise ServerFehler(f"Demodaten nicht erreichbar ({self.basis}: {e})")
        self._dateien = {d["pfad"].strip("/"): d for d in self.manifest.get("dateien", [])}

    def erreichbar(self) -> bool:
        try:
            self._lade_manifest()
            self.fehlergrund = ""
            return True
        except ServerFehler as e:
            self.fehlergrund = str(e)
            return False

    def anmelden(self) -> None:
        self._lade_manifest()
        log.info(f"Demodaten: {len(self._dateien)} Dateien, Stand {self.manifest.get('erstellt', '?')}")

    def abmelden(self) -> None:
        pass

    def liste(self, *teile: str) -> list[Eintrag]:
        if not self._dateien:
            self._lade_manifest()
        ordner = "/".join(t.strip("/") for t in teile if t.strip("/"))
        praefix = ordner + "/" if ordner else ""
        dateien: dict[str, Eintrag] = {}
        unterordner: dict[str, Eintrag] = {}
        for rel, d in self._dateien.items():
            if not rel.startswith(praefix):
                continue
            rest = rel[len(praefix):]
            name = rest.split("/", 1)[0]
            if "/" in rest:
                unterordner.setdefault(name, Eintrag(name, f"/{praefix}{name}", True))
            else:
                dateien[name] = Eintrag(name, f"/{rel}", False, int(d.get("groesse") or 0), 0)
        if ordner and not dateien and not unterordner:
            raise ServerFehler(f"Ordner nicht gefunden: {ordner}", 408)
        return sorted(unterordner.values(), key=lambda e: e.name) + sorted(dateien.values(), key=lambda e: e.name)

    def md5(self, pfad: str, max_min: int = 60, rm: Rueckmeldung = KEINE_RUECKMELDUNG) -> str:
        d = self._dateien.get(pfad.strip("/"))
        if not d or not d.get("md5"):
            raise ServerFehler(f"Keine Pruefsumme im Manifest: {pfad}")
        return d["md5"].lower()

    def _download(self, pfad: str, headers: dict | None = None):
        req = urllib.request.Request(self._url(pfad), headers=headers or {})
        return urllib.request.urlopen(req, timeout=TIMEOUT, context=self.ctx)


class _FernDatei(io.RawIOBase):
    """Seek-faehiges Lese-Dateiobjekt ueber HTTP-Range-Requests (fuer zipfile)."""

    def __init__(self, server: Server, pfad: str, groesse: int, puffer: int = 256 * 1024):
        self.s, self.pfad, self.groesse, self.puffer = server, pfad, groesse, puffer
        self.pos, self._cache_von, self._cache = 0, 0, b""

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self.pos

    def seek(self, offset: int, whence: int = 0) -> int:
        basis = {0: 0, 1: self.pos, 2: self.groesse}[whence]
        self.pos = max(0, min(basis + offset, self.groesse))
        return self.pos

    def read(self, n: int = -1) -> bytes:
        if n < 0 or self.pos + n > self.groesse:
            n = self.groesse - self.pos
        if n <= 0:
            return b""
        von, bis = self.pos, self.pos + n
        if not (self._cache_von <= von and bis <= self._cache_von + len(self._cache)):
            self._cache = self.s._bereich(self.pfad, von, min(self.groesse, max(bis, von + self.puffer)))
            self._cache_von = von
        daten = self._cache[von - self._cache_von: bis - self._cache_von]
        self.pos += len(daten)
        return daten

    def readinto(self, b) -> int:
        daten = self.read(len(b))
        b[: len(daten)] = daten
        return len(daten)


# ---------------------------------------------------------------------------
# Pakete finden und entscheiden, was zu tun ist
# ---------------------------------------------------------------------------

@dataclass
class Paket:
    bereich: str          # alkis / atkis / zusatz
    fmt: str              # FGDB / GPKG (Sonderablagen: SQLITE, LOCATOR ... bzw. leer bei Versions-Zips)
    gruppe: str           # Bundesland bzw. Thema (Ordner auf dem Server; Sonderablage: <Ordner>/<Gruppe>)
    name: str             # Zipname mit Monat bzw. Version
    pfad: str             # Serverpfad des Zips
    groesse: int
    mtime: int
    stand: str            # JJJJ_MM bzw. Versionsnummer
    schluessel: str       # Zipname ohne Monat/Version = lokaler Ordnername
    ordner: Path          # lokaler Zielordner (ohne Monat)
    md5_pfad: str | None = None   # <zip>.md5 auf dem Server, falls vorhanden
    begleit: list[Eintrag] = field(default_factory=list)
    entpacken: bool = True        # False: Zip unveraendert ablegen (z. B. QGIS-Plugin zum Installieren aus Zip)
    aktion: str = ""      # laden / aktuell / umdatieren / wartet
    grund: str = ""
    md5_server: str | None = None
    entpackt: int = -1
    eintraege: int = -1
    status: str = ""

    @property
    def status_datei(self) -> Path:
        return self.ordner.with_name(self.ordner.name + ".stand.json")

    @property
    def neu_ordner(self) -> Path:
        return self.ordner.with_name(self.ordner.name + ".neu")

    @property
    def alt_ordner(self) -> Path:
        return self.ordner.with_name(self.ordner.name + ".alt")

    @property
    def kurz(self) -> str:
        return "/".join(t for t in (BEREICHE[self.bereich][1], self.fmt, self.gruppe, self.name) if t)


def zip_schluessel(name: str) -> str | None:
    """Paketschluessel eines Zipnamens ohne Monat bzw. Version (fuer Teildownloads frueherer Staende)."""
    m = SONDER_ZIP_RE.match(name)
    if m:
        return f"{m.group('stamm')}_{m.group('fmt').upper()}"
    m = VERSION_ZIP_RE.match(name)
    return m.group("stamm") if m else None


def _version(text: str) -> tuple[int, ...]:
    return tuple(int(t) for t in text.split("."))


def finde_sonderablage(server: Server, ziel: Path, bereich: str, ordner: str, formate: list[str]) -> list[Paket]:
    """Pakete einer Sonderablage <Bereich>/<Ordner>/<Gruppe>/ (siehe SONDERABLAGEN). Je Gruppe und Paketschluessel
    wird der neueste Stand genommen: bei Monatszips der juengste Monat (nicht in der Zukunft), bei Versionszips
    (QGIS-Plugin) die hoechste Version - diese werden nicht entpackt."""
    wurzel, titel = BEREICHE[bereich]
    heute = dt.date.today().strftime("%Y_%m")
    try:
        gruppen = server.liste(wurzel, ordner)
    except ServerFehler as e:
        if e.code not in KEIN_ZUGRIFF and e.code != 408:
            log.warning(f"{titel}/{ordner}: {e}")
        return []
    pakete: list[Paket] = []
    for g in gruppen:
        if not g.ist_ordner:
            continue
        try:
            dateien = server.liste(wurzel, ordner, g.name)
        except ServerFehler as e:
            if e.code not in KEIN_ZUGRIFF:
                log.warning(f"{titel}/{ordner}/{g.name}: {e}")
            continue
        namen = {d.name.lower(): d for d in dateien if not d.ist_ordner}
        begleit = [d for d in dateien if not d.ist_ordner
                   and not d.name.lower().endswith((".zip", ".md5", ".teil", ".part"))]
        kandidaten: dict[str, list[tuple[tuple, str, str, str, bool, Eintrag]]] = {}
        for d in dateien:
            if d.ist_ordner:
                continue
            m, v = SONDER_ZIP_RE.match(d.name), VERSION_ZIP_RE.match(d.name)
            if m:
                fmt = m.group("fmt").upper()
                wahl = SONDERFORMATE.get(fmt)
                stand = f"{m.group('jahr')}_{m.group('monat')}"
                if wahl and wahl not in formate:
                    continue
                if stand > heute:
                    log.warning(f"{d.pfad}: Datum {stand} liegt in der Zukunft - ausgelassen")
                    continue
                kandidaten.setdefault(f"{m.group('stamm')}_{fmt}".upper(), []).append(
                    ((0,) + tuple(int(x) for x in stand.split("_")), stand, f"{m.group('stamm')}_{fmt}", fmt, True, d))
            elif v:
                # Programm-Zip mit Versionsnummer: QGIS-Ordner gehoert zur QGIS-Wahl, ArcGIS-Ordner zur ArcGIS-Wahl
                gl = g.name.lower()
                wahl = "GPKG" if "qgis" in gl else "FGDB" if "arcgis" in gl else None
                if wahl and wahl not in formate:
                    continue
                kandidaten.setdefault(v.group("stamm").upper(), []).append(
                    ((1,) + _version(v.group("version")), v.group("version"), v.group("stamm"), "", False, d))
        for liste in kandidaten.values():
            _, stand, schluessel, fmt, entpacken, d = max(liste, key=lambda x: x[0])
            md5 = namen.get(d.name.lower() + ".md5")
            pakete.append(Paket(bereich, fmt, f"{ordner}/{g.name}", d.name, d.pfad, d.groesse, d.mtime, stand,
                                schluessel, ziel / wurzel / ordner / g.name / schluessel,
                                md5.pfad if md5 else None, begleit, entpacken=entpacken))
    return pakete


def bereich_zugang(server: Server, bereich: str) -> bool | None:
    """True = im Abo, False = keine Berechtigung, None = Bereich gibt es (noch) nicht."""
    try:
        server.liste(BEREICHE[bereich][0])
        return True
    except ServerFehler as e:
        if e.code in KEIN_ZUGRIFF:
            return False
        if e.code == 408:
            return None
        raise


def format_zugang(server: Server, bereiche: list[str] | None = None) -> list[str]:
    """Formate (fgdb, gpkg), die das Login in mindestens einem der Bereiche sehen darf. Manche Zugaenge sind auf
    ein Format beschraenkt (DSM-Rechte auf den Formatordnern) - eine Oberflaeche bietet dann nur dieses an."""
    erlaubt = []
    for wert, ordner in FORMATE.items():
        for b in bereiche or list(BEREICHE):
            try:
                server.liste(BEREICHE[b][0], ordner)
                erlaubt.append(wert)
                break
            except ServerFehler:
                continue
    return erlaubt


def landesordner(gruppe: Path, schluessel: str) -> Path:
    """Zielordner eines ALKIS/ATKIS-Pakets: der Landesordner selbst (z. B. ALKIS_DATEN/GPKG/Bremen), ein
    GESAMT-Paket daneben in <Land>_GESAMT."""
    return gruppe.with_name(gruppe.name + "_GESAMT") if ist_gesamt(schluessel) else gruppe


def landesablage_umstellen(gruppe: Path, fmt: str) -> bool:
    """Ablage bis Version 2.3 (<Land>/<Paket>/, z. B. Bremen/ALKIS_BREMEN_GPKG/) in die neue Ablage (<Land>/)
    verschieben, ohne neu zu laden. False: Umstellung gerade nicht moeglich (Daten in Benutzung) - dann bleibt es in
    diesem Lauf bei der alten Ablage."""
    umzug = gruppe.with_name(gruppe.name + ".umzug")
    if not umzug.is_dir():
        if not gruppe.is_dir() or not any(gruppe.glob(f"*_{fmt}.stand.json")):
            return True
        try:
            os.rename(gruppe, umzug)
        except OSError as e:
            log.warning(f"{gruppe}: Umstellung auf die neue Ordnerstruktur gerade nicht moeglich ({e.strerror or e})"
                        " - ArcGIS/QGIS schliessen; bis dahin bleibt die bisherige Ablage")
            return False
        log.info(f"{gruppe}: vorhandene Daten werden in die neue Ordnerstruktur verschoben (ohne neu zu laden)")
    try:
        schluessel = [s.name[: -len(".stand.json")] for s in umzug.glob("*.stand.json")]
        for schl in schluessel:
            neu = landesordner(gruppe, schl)
            for endung in ("", ".stand.json", ".neu", ".alt"):
                alt = umzug / (schl + endung)
                if alt.exists() and not neu.with_name(neu.name + endung).exists():
                    os.rename(alt, neu.with_name(neu.name + endung))
        # Rest: Zip-Reste eines Pakets gehoeren jetzt neben den Landesordner, alles andere (eigene Dateien) hinein
        gruppe.mkdir(exist_ok=True)
        for e in sorted(umzug.iterdir()):
            ziel = (gruppe.parent if any(e.name.lower().startswith(s.lower()) for s in schluessel) else gruppe) / e.name
            if not ziel.exists():
                os.rename(e, ziel)
        umzug.rmdir()
    except OSError as e:
        log.warning(f"{umzug}: nicht alles verschoben ({e.strerror or e}) - Reste bitte von Hand pruefen")
    return True


def themen_auf_server(server: Server) -> list[str]:
    """Themen der Zusatzdaten, die das Login sieht (Ordner unter FGDB/GPKG und vorhandene Sonderablagen) - fuer
    die Auswahl in einer Oberflaeche."""
    wurzel = BEREICHE["zusatz"][0]
    themen: set[str] = set()
    for fmt in FORMATE.values():
        try:
            themen |= {e.name for e in server.liste(wurzel, fmt) if e.ist_ordner}
        except ServerFehler:
            pass
    try:
        vorhanden = {e.name for e in server.liste(wurzel) if e.ist_ordner}
        themen |= {o for o in SONDERABLAGEN.get("zusatz", ()) if o in vorhanden}
    except ServerFehler:
        pass
    return sorted(themen)


def finde_pakete(server: Server, ziel: Path, bereiche: list[str], formate: list[str], laender: list[str],
                 themen: list[str], mit_gesamt: bool, mit_bund: bool) -> list[Paket]:
    heute = dt.date.today().strftime("%Y_%m")
    pakete: list[Paket] = []
    for bereich in bereiche:
        wurzel, titel = BEREICHE[bereich]
        # Abo-Stufe am Bereichsordner entscheiden (DSM-Rechte); ein fehlender Formatordner heisst nur "nichts da"
        if not bereich_zugang(server, bereich):
            log.info(f"{titel}: nicht in {server.umfang} enthalten")
            continue
        for fmt in formate:
            try:
                gruppen = server.liste(wurzel, fmt)
            except ServerFehler as e:
                if e.code == 408:
                    log.debug(f"{titel}/{fmt}: nicht vorhanden")
                elif e.code in KEIN_ZUGRIFF:
                    log.warning(f"{titel} im Format {fmt}: nicht in Ihrem Zugang enthalten (keine Berechtigung) - "
                                "anderes Format waehlen")
                else:
                    log.warning(f"{titel}/{fmt}: {e}")
                continue
            for g in gruppen:
                if not g.ist_ordner:
                    continue
                if bereich in NACH_LAND:
                    bund = "brd" in g.name.lower().split("_")
                    if (bund and not mit_bund) or (not bund and not land_passt(g.name, laender)):
                        continue
                elif not thema_passt(g.name, themen):
                    continue
                try:
                    dateien = server.liste(wurzel, fmt, g.name)
                except ServerFehler as e:
                    if e.code in KEIN_ZUGRIFF:
                        log.debug(f"{titel}/{fmt}/{g.name}: keine Berechtigung")
                    else:
                        log.warning(f"{titel}/{fmt}/{g.name}: {e}")
                    continue
                namen = {d.name.lower(): d for d in dateien if not d.ist_ordner}
                begleit = [d for d in dateien if not d.ist_ordner
                           and not d.name.lower().endswith((".zip", ".md5", ".teil", ".part"))]
                # je Paket (Zipname ohne Monat) alle Staende: (JJJJ_MM, Schluessel, Eintrag)
                kandidaten: dict[str, list[tuple[str, str, Eintrag]]] = {}
                for d in dateien:
                    m = ZIP_RE.match(d.name)
                    if d.ist_ordner or not m:
                        continue
                    if m.group("fmt").upper() != fmt:
                        log.debug(f"{d.pfad}: Format passt nicht zum Ordner - ausgelassen")
                        continue
                    if bereich in NACH_LAND and ist_gesamt(m.group("stamm")) and not mit_gesamt:
                        continue
                    schluessel = f"{m.group('stamm')}_{fmt}"
                    kandidaten.setdefault(schluessel.upper(), []).append(
                        (f"{m.group('jahr')}_{m.group('monat')}", schluessel, d))
                gruppe = ziel / wurzel / fmt / g.name
                # ALKIS/ATKIS: ein Paket je Land (plus optional GESAMT) - direkt in den Landesordner entpacken;
                # Zusatzdaten: mehrere Pakete je Thema - je Paket ein Unterordner
                nach_land = bereich in NACH_LAND and (not kandidaten or landesablage_umstellen(gruppe, fmt))
                for liste in kandidaten.values():
                    liste.sort(key=lambda x: x[0])
                    gueltig = [x for x in liste if x[0] <= heute]
                    for stand, _, d in liste:
                        if stand > heute:
                            log.warning(f"{d.pfad}: Datum {stand} liegt in der Zukunft - "
                                        + ("ausgelassen" if gueltig else "trotzdem verwendet"))
                    stand, schluessel, d = (gueltig or liste)[-1]
                    md5 = namen.get(d.name.lower() + ".md5")
                    ordner = landesordner(gruppe, schluessel) if nach_land else gruppe / schluessel
                    pakete.append(Paket(bereich, fmt, g.name, d.name, d.pfad, d.groesse, d.mtime, stand, schluessel,
                                        ordner, md5.pfad if md5 else None, begleit))
        for ordner in SONDERABLAGEN.get(bereich, ()):
            if thema_passt(ordner, themen):
                pakete += finde_sonderablage(server, ziel, bereich, ordner, formate)
    return pakete


def server_md5(p: Paket, server: Server, rm: Rueckmeldung = KEINE_RUECKMELDUNG) -> str | None:
    """Pruefsumme des Server-Zips: aus <zip>.md5, sonst von der Synology berechnet; None, wenn nicht moeglich."""
    if p.md5_server:
        return p.md5_server
    if p.md5_pfad:
        try:
            m = MD5_RE.search(server.lies_text(p.md5_pfad))
            if m:
                p.md5_server = m.group(0).lower()
                return p.md5_server
        except (ServerFehler, OSError) as e:
            log.debug(f"{p.md5_pfad}: {e}")
    if not server.md5_ok:
        return None
    try:
        log.info(f"    Pruefsumme von {p.name} wird auf dem Server berechnet ...")
        p.md5_server = server.md5(p.pfad, rm=rm)
        return p.md5_server
    except (ServerFehler, OSError) as e:
        # Nur fehlende Berechtigung bzw. fehlende API gilt fuer den ganzen Lauf; Zeitueberschreitung oder
        # Netzaussetzer betreffen nur dieses Paket
        if isinstance(e, ServerFehler) and e.code in KEIN_ZUGRIFF | {102, 103, 104}:
            server.md5_ok = False
            log.warning(f"Pruefsummen-Berechnung auf dem Server nicht erlaubt ({e}) - Vergleich nur ueber die Groesse")
        else:
            log.warning(f"    Pruefsumme von {p.name} nicht ermittelt ({e}) - Vergleich nur ueber die Groesse")
        return None


def neu_uebernehmen(p: Paket, status: dict) -> bool:
    """Fertig entpackte Daten (<Ordner>.neu) gegen die alten tauschen. False, wenn die alten Daten in Benutzung sind."""
    if not p.neu_ordner.is_dir():
        return False
    try:
        if p.alt_ordner.exists():
            shutil.rmtree(p.alt_ordner)
        if p.ordner.exists():
            os.rename(p.ordner, p.alt_ordner)
        os.rename(p.neu_ordner, p.ordner)
    except OSError as e:
        if not p.ordner.exists() and p.alt_ordner.exists():
            try:
                os.rename(p.alt_ordner, p.ordner)
            except OSError:
                pass
        log.warning(f"    {p.ordner} ist in Benutzung ({e.strerror or e}) - ArcGIS/QGIS schliessen; "
                    "die neuen Daten liegen bereit und werden beim naechsten Start uebernommen")
        return False
    eigene_uebernehmen(p, status.pop("inhalt_alt", None))
    status["zustand"] = "fertig"
    schreibe_json(p.status_datei, status)
    if p.alt_ordner.exists():
        shutil.rmtree(p.alt_ordner, ignore_errors=True)
    return True


def eigene_uebernehmen(p: Paket, alt_inhalt: list[str] | None) -> None:
    """Eintraege im alten Ordner, die nicht aus dem Paket stammen (eigene Projekte, Notizen), in den neuen Ordner
    verschieben. Ohne Inhaltsliste des alten Pakets ist nichts sicher zuzuordnen - dann bleibt es beim Ersetzen."""
    if alt_inhalt is None or not p.alt_ordner.is_dir():
        return
    bekannt = {n.lower() for n in alt_inhalt}
    for e in sorted(p.alt_ordner.iterdir()):
        if e.name.lower() in bekannt:
            continue
        ziel = p.ordner / e.name
        if ziel.exists():
            ziel = p.ordner / f"{e.stem}_eigen{e.suffix}"
        try:
            shutil.move(str(e), str(ziel))
            log.info(f"    eigene Datei uebernommen: {ziel.name}")
        except OSError as x:
            sicher = p.ordner.with_name(f"{p.ordner.name}.alt_{dt.datetime.now():%Y%m%d_%H%M%S}")
            os.rename(p.alt_ordner, sicher)
            log.warning(f"    eigene Datei {e.name} nicht uebernommen ({x}) - die alten Daten liegen "
                        f"unveraendert in {sicher}")
            return


def entscheide(p: Paket, server: Server, force: bool, rm: Rueckmeldung = KEINE_RUECKMELDUNG) -> None:
    st = lies_json(p.status_datei)
    if st and st.get("zustand") == "wartet":
        if neu_uebernehmen(p, st):
            log.info(f"{p.kurz}: bereitliegende Daten uebernommen")
        elif st.get("name") == p.name and p.neu_ordner.is_dir():
            p.aktion, p.grund = "wartet", "neue Daten liegen bereit, alte in Benutzung"
            return
        st = lies_json(p.status_datei)
    if force:
        p.aktion, p.grund = "laden", "erneut (--force)"
        return
    if not st or st.get("zustand") != "fertig" or not p.ordner.is_dir():
        p.aktion, p.grund = "laden", "neu"
        return
    if st.get("name") == p.name and st.get("groesse") == p.groesse and st.get("mtime") == p.mtime:
        p.aktion, p.grund = "aktuell", "unveraendert"
        return
    if st.get("groesse") != p.groesse:
        p.aktion, p.grund = "laden", "geaendert"
        return
    md5 = server_md5(p, server, rm)
    if md5 is None:
        p.aktion, p.grund = "umdatieren", "gleiche Groesse (Pruefsumme nicht verfuegbar)"
    elif md5 == (st.get("md5") or "").lower():
        p.aktion, p.grund = "umdatieren", "unveraendert (Pruefsumme gleich)"
    else:
        p.aktion, p.grund = "laden", "geaendert (Pruefsumme)"


def _status(p: Paket, md5: str | None, zustand: str, alt: dict | None = None) -> dict:
    st = dict(alt or {})
    st.update({"name": p.name, "pfad": p.pfad, "groesse": p.groesse, "mtime": p.mtime, "stand": p.stand,
               "md5": md5 or (alt or {}).get("md5"), "zustand": zustand,
               "geprueft": dt.datetime.now().strftime("%Y-%m-%d %H:%M")})
    return st


def umdatieren(p: Paket) -> None:
    alt = lies_json(p.status_datei) or {}
    schreibe_json(p.status_datei, _status(p, p.md5_server, "fertig", alt))


# ---------------------------------------------------------------------------
# Laden und entpacken
# ---------------------------------------------------------------------------

def _ordner_groesse(ordner: Path) -> int:
    summe = 0
    for wurzel, _, dateien in os.walk(ordner):
        for d in dateien:
            try:
                summe += os.path.getsize(os.path.join(wurzel, d))
            except OSError:
                pass
    return summe


def _entpacke_7zip(sevenzip: Path, zip_pfad: Path, ordner: Path, gesamt: int, rm: Rueckmeldung) -> str | None:
    """7-Zip als Kindprozess; Fortschritt aus der Groesse des Zielordners, Abbruch beendet 7-Zip.
    Rueckgabe: None = erfolgreich, sonst der Grund des Scheiterns (dann entpackt Python)."""
    befehl = [str(sevenzip), "x", "-y", "-bso0", "-bsp0", f"-o{ordner}", str(zip_pfad)]
    # Fehlerausgabe in eine Datei statt eine Pipe: eine volle Pipe wuerde 7-Zip blockieren, waehrend hier gewartet wird
    with tempfile.TemporaryFile(mode="w+", encoding="utf-8", errors="replace") as fehler:
        try:
            p = subprocess.Popen(befehl, stdout=subprocess.DEVNULL, stderr=fehler,
                                 creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except (OSError, subprocess.SubprocessError) as e:
            return f"7-Zip nicht ausfuehrbar: {e}"
        start, letzte = time.time(), 0.0
        try:
            while p.poll() is None:
                if rm.abbrechen():
                    p.terminate()
                    p.wait(timeout=30)
                    raise Abgebrochen()
                if time.time() - letzte >= 1:
                    letzte = time.time()
                    fertig = min(_ordner_groesse(ordner), gesamt) if gesamt else 0
                    rm.fortschritt("entpacke", fertig, gesamt, fertig / max(time.time() - start, 0.001))
                time.sleep(0.2)
        finally:
            if p.poll() is None:
                p.kill()
        fehler.seek(0)
        fehlertext = fehler.read()
    if p.returncode == 0:
        rm.fortschritt("entpacke", gesamt, gesamt, 0)
        return None
    return f"7-Zip Fehler {p.returncode}: {fehlertext.strip()[-300:]}"


def entpacke(zip_pfad: Path, ordner: Path, sevenzip: Path | None, rm: Rueckmeldung = KEINE_RUECKMELDUNG) -> None:
    """Zip nach ordner entpacken (7-Zip, sonst Python). Abbruch je Datei bzw. jede Sekunde (7-Zip); der halb
    gefuellte Ordner wird beim naechsten Lauf verworfen."""
    ordner.mkdir(parents=True, exist_ok=True)
    try:
        with zipfile.ZipFile(zip_pfad) as zf:
            infos = zf.infolist()
            gesamt = sum(i.file_size for i in infos)
            if sevenzip is not None:
                grund = _entpacke_7zip(sevenzip, zip_pfad, ordner, gesamt, rm)
                if grund is None:
                    return
                log.warning(f"    {grund} - es wird mit Python entpackt")
                shutil.rmtree(ordner, ignore_errors=True)
                ordner.mkdir(parents=True, exist_ok=True)
            fertig, start = 0, time.time()
            for i in infos:
                _pruefe_abbruch(rm)
                zf.extract(i, ordner)
                fertig += i.file_size
                rm.fortschritt("entpacke", fertig, gesamt, fertig / max(time.time() - start, 0.001))
    finally:
        rm.fortschritt_ende("entpacke")


def verarbeite(p: Paket, server: Server, behalte_zip: bool, sevenzip: Path | None, reserve: int,
               rm: Rueckmeldung = KEINE_RUECKMELDUNG) -> bool:
    """Laden, pruefen, entpacken, tauschen. False = fertig, aber alte Daten noch in Benutzung.
    Abbruch nur beim Laden und Entpacken; danach (Begleitdateien, Tausch) laeuft es immer zu Ende."""
    start = time.time()
    # Teildownloads frueherer Monatsstaende dieses Pakets (Abbruch, danach neuer Name) wegraeumen
    for alt in list(p.ordner.parent.glob(glob.escape(p.schluessel) + "*.zip.teil*")):
        if zip_schluessel(alt.name.split(".teil")[0]) == p.schluessel and not alt.name.startswith(p.name + ".teil"):
            log.info(f"    alter Teildownload entfernt: {alt.name}")
            alt.unlink()
    bedarf = max(p.entpackt, 0) + reserve + p.groesse
    frei = freier_platz(p.ordner)
    if frei < bedarf:
        raise PlatzFehler(f"Speicherplatz reicht nicht: frei {gb(frei)}, benoetigt {gb(bedarf)}")
    if p.neu_ordner.exists():
        shutil.rmtree(p.neu_ordner)
    zip_datei = p.ordner.parent / p.name
    if p.md5_server is None and server.md5_guenstig:
        p.md5_server = server.md5(p.pfad)
    log.info(f"    lade {gb(p.groesse)} -> {zip_datei}")
    md5 = server.hole(p.pfad, zip_datei, p.groesse, p.mtime, rm)
    if p.md5_server and md5 != p.md5_server:
        zip_datei.unlink()
        raise IOError(f"Pruefsumme stimmt nicht (Server {p.md5_server}, geladen {md5}) - bitte erneut starten")
    if not p.entpacken:
        # z. B. QGIS-Plugin: bleibt Zip (Erweiterungen -> Aus ZIP installieren), liegt im Paketordner
        p.neu_ordner.mkdir(parents=True)
        os.replace(zip_datei, p.neu_ordner / p.name)
    else:
        log.info(f"    entpacke nach {p.ordner}" + ("" if sevenzip else " (Python)"))
        entpacke(zip_datei, p.neu_ordner, sevenzip, rm)
        if behalte_zip:
            for alt in p.ordner.parent.glob(f"{glob.escape(p.schluessel)}_*.zip"):
                if alt.name != p.name:
                    alt.unlink()
        else:
            zip_datei.unlink()
    aus_zip = {_normiert(e.name) for e in p.neu_ordner.iterdir()}
    for b in p.begleit:
        # Liegt dieselbe Datei schon im Zip (auch in anderer Schreibweise: Thüringen/Thueringen), nicht doppelt
        if _normiert(b.name) in aus_zip:
            log.debug(f"    Begleitdatei {b.name} steckt schon im Zip - uebersprungen")
            continue
        try:
            server.hole(b.pfad, p.neu_ordner / b.name, b.groesse)
        except Exception as e:
            log.warning(f"    Begleitdatei nicht geladen: {b.name} ({e})")
    alt_status = lies_json(p.status_datei) or {}
    status = _status(p, md5, "wartet")
    status.update({"entpackt": p.entpackt, "eintraege": p.eintraege,
                   "geladen": dt.datetime.now().strftime("%Y-%m-%d %H:%M"),
                   # oberste Ebene des Pakets: alles andere im Ordner gehoert dem Kunden und wird uebernommen
                   "inhalt": sorted(e.name for e in p.neu_ordner.iterdir()),
                   "inhalt_alt": alt_status.get("inhalt_alt", alt_status.get("inhalt"))
                   if alt_status.get("zustand") == "wartet" else alt_status.get("inhalt")})
    schreibe_json(p.status_datei, status)
    ok = neu_uebernehmen(p, status)
    log.info(f"    fertig in {dauer(time.time() - start)}")
    return ok


# ---------------------------------------------------------------------------
# Ablauf fuer alle Oberflaechen: plane() zeigt, was zu tun ist; fuehre_aus() tut es
# ---------------------------------------------------------------------------

@dataclass
class Auswahl:
    """Was geladen werden soll. bereiche None = alles, was das Login sieht (Abo-Stufe)."""
    bereiche: list[str] | None = None          # alkis, atkis, zusatz
    format: str = "beide"                      # fgdb, gpkg, beide
    laender: list[str] = field(default_factory=list)
    themen: list[str] = field(default_factory=list)
    mit_gesamt: bool = False
    mit_bund: bool = False

    @property
    def formate(self) -> list[str]:
        return list(FORMATE.values()) if self.format == "beide" else [FORMATE[self.format]]


@dataclass
class Plan:
    ziel: Path
    pakete: list[Paket]
    reserve: int                               # Bytes
    frei: int                                  # Bytes frei auf dem Ziellaufwerk
    geschaetzt: int = 0                        # entpackte Groessen geschaetzt (Server ohne Range)

    @property
    def laden(self) -> list[Paket]:
        return [p for p in self.pakete if p.aktion == "laden"]

    @property
    def unveraendert(self) -> list[Paket]:
        return [p for p in self.pakete if p.aktion in ("aktuell", "umdatieren")]

    @property
    def zip_summe(self) -> int:
        return sum(p.groesse for p in self.laden)

    @property
    def entpackt_summe(self) -> int:
        return sum(max(p.entpackt, 0) for p in self.laden)

    @property
    def groesste(self) -> int:
        return max((p.groesse for p in self.laden), default=0)

    @property
    def bedarf(self) -> int:
        """Entpackte Daten + groesste Zip als Zwischenspeicher + Reserve; 0, wenn nichts zu laden ist."""
        return self.entpackt_summe + self.reserve + self.groesste if self.laden else 0

    @property
    def platz_ok(self) -> bool:
        return self.frei >= self.bedarf


@dataclass
class Ergebnis:
    geladen: int = 0
    unveraendert: int = 0
    fehler: int = 0
    wartend: int = 0
    abgebrochen: bool = False
    dauer: float = 0.0


def plane(server: Server, ziel: Path, auswahl: Auswahl, force: bool = False, reserve_gb: float = 20.0,
          rm: Rueckmeldung = KEINE_RUECKMELDUNG) -> Plan:
    """Pakete auf dem Server finden, je Paket entscheiden (neu, geaendert, unveraendert) und den Platzbedarf
    ermitteln. Laedt keine Daten. Bereitliegende Daten aus einem frueheren Lauf werden dabei uebernommen.
    Abbruch zwischen den Paketen (Abgebrochen)."""
    pakete = finde_pakete(server, ziel, bereiche_aus(auswahl.bereiche), auswahl.formate, auswahl.laender or [],
                          auswahl.themen or [], auswahl.mit_gesamt, auswahl.mit_bund)
    if pakete:
        log.info(f"{len(pakete)} Paket(e) auf dem Server - pruefe auf Aenderungen ...")
    try:
        for nr, p in enumerate(pakete, 1):
            _pruefe_abbruch(rm)
            entscheide(p, server, force, rm)
            rm.fortschritt("pruefe", nr, len(pakete), 0)
    finally:
        rm.fortschritt_ende("pruefe")
    geschaetzt = 0
    for p in pakete:
        if p.aktion != "laden":
            continue
        _pruefe_abbruch(rm)
        if not p.entpacken:
            p.entpackt, p.eintraege = 0, 1             # bleibt als Zip liegen
            continue
        try:
            p.entpackt, p.eintraege = server.zipinfo(p.pfad, p.groesse)
        except (ServerFehler, urllib.error.URLError, zipfile.BadZipFile) as e:
            p.entpackt, p.eintraege = p.groesse * 3, -1
            geschaetzt += 1
            log.debug(f"{p.kurz}: Groesse geschaetzt ({e})")
    if geschaetzt:
        log.info(f"{geschaetzt} entpackte Groesse(n) geschaetzt (Faktor 3)")
    return Plan(ziel, pakete, int(reserve_gb * GB), freier_platz(ziel), geschaetzt)


def fuehre_aus(plan: Plan, server: Server, behalte_zip: bool = False, sevenzip: Path | None = None,
               rm: Rueckmeldung = KEINE_RUECKMELDUNG) -> Ergebnis:
    """Unveraenderte Pakete auf den neuen Stand setzen, dann die zu ladenden Pakete laden, pruefen, entpacken und
    gegen die alten tauschen. Ergebnis je Paket in paket.status. Ein Abbruch beendet den Lauf sauber
    (ergebnis.abgebrochen): fertige Pakete bleiben fertig, das angefangene wird beim naechsten Mal fortgesetzt."""
    if not plan.platz_ok:
        raise PlatzFehler(f"Speicherplatz reicht nicht - es fehlen {gb(plan.bedarf - plan.frei)}")
    erg = Ergebnis()
    for p in plan.pakete:
        if p.aktion == "umdatieren":
            umdatieren(p)
            p.status = f"unveraendert, Stand {p.stand}"
        elif p.aktion == "aktuell":
            p.status = "unveraendert"
        elif p.aktion == "wartet":
            p.status = "WARTET: alte Daten in Benutzung"
            erg.wartend += 1
    erg.unveraendert = len(plan.unveraendert)
    start = time.time()
    laden = plan.laden
    for nr, p in enumerate(laden, 1):
        log.info("")
        log.info(f"[{nr}/{len(laden)}] {p.kurz}  ({p.grund}; Zip {gb(p.groesse)}, entpackt {gb(p.entpackt)})")
        rm.paket(nr, len(laden), p)
        try:
            _pruefe_abbruch(rm)
            if verarbeite(p, server, behalte_zip, sevenzip, plan.reserve, rm):
                p.status = "geladen" if p.grund == "neu" else "aktualisiert"
                erg.geladen += 1
            else:
                erg.wartend += 1
                p.status = "WARTET: alte Daten in Benutzung"
        except Abgebrochen as e:
            p.status = "ABGEBROCHEN"
            erg.abgebrochen = True
            log.warning(f"    {e}")
            rm.paket_fertig(p)
            break
        except Exception as e:
            erg.fehler += 1
            p.status = f"FEHLER: {e}"
            log.error(f"    {p.status}")
            rm.paket_fertig(p)
            if isinstance(e, PlatzFehler):
                break
            continue
        rm.paket_fertig(p)
    erg.dauer = time.time() - start
    return erg


# ---------------------------------------------------------------------------
# Geplante Aufgabe (Windows-Aufgabenplanung, ohne Administratorrechte)
# ---------------------------------------------------------------------------

def _aufgabe_xml(befehl: str, argumente: str, arbeitsordner: str, intervall: str, uhrzeit: str) -> str:
    start = f"{(dt.date.today() + dt.timedelta(days=1)).isoformat()}T{uhrzeit}:00"
    zeitplan = {
        "taeglich": "<ScheduleByDay><DaysInterval>1</DaysInterval></ScheduleByDay>",
        "woechentlich": "<ScheduleByWeek><DaysOfWeek><Monday /></DaysOfWeek><WeeksInterval>1</WeeksInterval>"
                        "</ScheduleByWeek>",
        "monatlich": "<ScheduleByMonth><DaysOfMonth><Day>15</Day></DaysOfMonth><Months><January /><February />"
                     "<March /><April /><May /><June /><July /><August /><September /><October /><November />"
                     "<December /></Months></ScheduleByMonth>",
    }[intervall]
    return f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>
    <Description>Laedt geaenderte Daten des Geodaten-Abos der GIS-Akademie
      (geodatenabo_download.py {VERSION}).</Description>
  </RegistrationInfo>
  <Triggers>
    <CalendarTrigger>
      <StartBoundary>{start}</StartBoundary>
      <Enabled>true</Enabled>
      {zeitplan}
    </CalendarTrigger>
  </Triggers>
  <Principals>
    <Principal id="Author">
      <LogonType>InteractiveToken</LogonType>
      <RunLevel>LeastPrivilege</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <StartWhenAvailable>true</StartWhenAvailable>
    <RunOnlyIfNetworkAvailable>true</RunOnlyIfNetworkAvailable>
    <ExecutionTimeLimit>PT72H</ExecutionTimeLimit>
    <Enabled>true</Enabled>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>{escape(befehl)}</Command>
      <Arguments>{escape(argumente)}</Arguments>
      <WorkingDirectory>{escape(arbeitsordner)}</WorkingDirectory>
    </Exec>
  </Actions>
</Task>
"""


def _arg(text) -> str:
    """Argument in Anfuehrungszeichen nach den Windows-Regeln: Backslashes direkt vor dem schliessenden
    Anfuehrungszeichen verdoppeln, sonst wird aus "D:\\" beim Zerlegen D:" (Laufwerkswurzel als Ziel)."""
    s = str(text)
    return '"' + s + "\\" * (len(s) - len(s.rstrip("\\"))) + '"'


def kern_bereitstellen() -> Path:
    """Dieses Skript an einem festen Ort (APPDIR) fuer die geplante Aufgabe: der Ordner eines QGIS-Plugins oder
    Add-ins wechselt bzw. verschwindet bei Aktualisierungen. Eine neuere Kopie dort bleibt erhalten."""
    quelle = Path(__file__).resolve()
    ziel = APPDIR / "geodatenabo_download.py"
    if quelle == ziel:
        return ziel

    def stand(datei: Path) -> tuple[int, ...]:
        try:
            m = re.search(r'^VERSION = "([0-9.]+)"', datei.read_text(encoding="utf-8"), re.M)
            return tuple(int(x) for x in m.group(1).split(".")) if m else ()
        except (OSError, ValueError):
            return ()

    APPDIR.mkdir(parents=True, exist_ok=True)
    if stand(ziel) <= stand(quelle):
        shutil.copyfile(quelle, ziel)
    return ziel


_OHNE_FENSTER = getattr(subprocess, "CREATE_NO_WINDOW", 0)     # kein Konsolenfenster aus QGIS/ArcGIS Pro heraus


def _schtasks(*argumente: str) -> subprocess.CompletedProcess:
    """schtasks.exe aus dem Windows-Ordner (nicht ueber den Suchpfad), mit Zeitlimit und ohne Konsolenfenster."""
    exe = Path(os.environ.get("SystemRoot") or os.environ.get("WINDIR") or r"C:\Windows") / "System32" / "schtasks.exe"
    try:
        return subprocess.run([str(exe), *argumente], capture_output=True, text=True, errors="replace", timeout=30,
                              creationflags=_OHNE_FENSTER)
    except (OSError, subprocess.SubprocessError) as e:
        return subprocess.CompletedProcess([str(exe), *argumente], 1, "", str(e))


def aufgabe_befehl(ziel: Path, starter: str | Path | None = None, python: str | Path | None = None,
                   skript: str | Path | None = None) -> tuple[str, str, str]:
    """(Programm, Argumente, Arbeitsordner) fuer die Aufgabe: ueber den Starter Geodaten_laden.cmd, wenn er
    angegeben ist oder das Skript so gestartet wurde, sonst dieses Skript mit Python. In QGIS/ArcGIS Pro ist
    sys.executable das GIS-Programm - dort den Starter oder das Python (python=...) angeben."""
    starter = starter or os.environ.get("GEODATEN_START")
    if starter and Path(starter).is_file():
        return (os.environ.get("ComSpec", "cmd.exe"), f'/c "{_arg(starter)} --automatisch {_arg(ziel)}"',
                str(Path(starter).parent))
    exe = Path(python or sys.executable)
    pyw = exe.with_name("pythonw.exe")
    skript = Path(skript or __file__).resolve()
    return str(pyw if pyw.is_file() else exe), f"{_arg(skript)} --automatisch {_arg(ziel)}", str(skript.parent)


def aufgabe_einrichten(ziel: Path, intervall: str, uhrzeit: str, starter: str | Path | None = None,
                       python: str | Path | None = None, skript: str | Path | None = None) -> None:
    if os.name != "nt":
        raise OSError("Die geplante Aufgabe gibt es nur unter Windows")
    befehl, argumente, ordner = aufgabe_befehl(ziel, starter, python, skript)
    APPDIR.mkdir(parents=True, exist_ok=True)
    xml = APPDIR / "aufgabe.xml"
    xml.write_text(_aufgabe_xml(befehl, argumente, ordner, intervall, uhrzeit), encoding="utf-16")
    p = _schtasks("/Create", "/TN", AUFGABE, "/XML", str(xml), "/F")
    if p.returncode != 0:
        raise OSError(f"Aufgabe konnte nicht angelegt werden: {(p.stderr or p.stdout).strip()}")
    log.info(f"Geplante Aufgabe '{AUFGABE}' angelegt: {intervall} um {uhrzeit} Uhr "
             "(nur wenn Sie angemeldet sind; verpasste Termine werden nachgeholt)")


def aufgabe_entfernen() -> bool:
    if os.name != "nt":
        return False
    entfernt = _schtasks("/Delete", "/TN", AUFGABE, "/F").returncode == 0
    try:
        (APPDIR / "aufgabe.xml").unlink()
    except OSError:
        pass
    return entfernt


# ---------------------------------------------------------------------------
# Einstellungen, Abfragen, Sperre
# ---------------------------------------------------------------------------

AUSWAHL = ("benutzer", "bereich", "format", "laender", "themen", "mit_gesamt", "mit_bund", "behalte_zip",
           "reserve", "server", "server_pfad")
VORGABEN = {"bereich": None, "format": "beide", "laender": [], "themen": [], "mit_gesamt": False,
            "mit_bund": False, "behalte_zip": False, "reserve": 20.0, "server": SERVER_URL,
            "server_pfad": SERVER_PFAD}


def letztes_ziel() -> str | None:
    try:
        return (APPDIR / "letztes_ziel.txt").read_text(encoding="utf-8").strip() or None
    except OSError:
        return None


def merke_ziel(ziel: Path) -> None:
    try:
        APPDIR.mkdir(parents=True, exist_ok=True)
        (APPDIR / "letztes_ziel.txt").write_text(str(ziel), encoding="utf-8")
    except OSError:
        pass


def einstellungen_speichern(ziel: Path, args) -> None:
    daten = {k: getattr(args, k) for k in AUSWAHL}
    daten["version"] = VERSION
    schreibe_json(ziel / EINSTELLUNGEN, daten)


def bereiche_aus(werte: list[str] | None) -> list[str]:
    if not werte:
        return list(BEREICHE)
    erg: list[str] = []
    for w in werte:
        w = w.lower()
        neu = {"alle": list(BEREICHE), "beide": list(NACH_LAND)}.get(w, [w])
        erg += [x for x in neu if x not in erg]
    return erg


def _eingabe(text: str) -> str:
    try:
        return input(text)
    except EOFError:
        raise RuntimeError("Keine Eingabe moeglich - mit Angaben auf der Kommandozeile oder --automatisch starten")


def _frage(text: str, vorgabe: str | None = None, auswahl: dict | None = None) -> str:
    while True:
        hinweis = f" [{vorgabe}]" if vorgabe else ""
        antwort = _eingabe(f"{text}{hinweis}: ").strip()
        if not antwort and vorgabe:
            return vorgabe
        if auswahl:
            if antwort in auswahl:
                return auswahl[antwort]
            if antwort.lower() in auswahl.values():
                return antwort.lower()
            print("  Bitte eine der Ziffern eingeben.")
            continue
        if antwort:
            return antwort


def _ja(text: str, vorgabe: bool) -> bool:
    antwort = _eingabe(f"{text} [{'J/n' if vorgabe else 'j/N'}]: ").strip().lower()
    return vorgabe if not antwort else antwort in ("j", "ja", "y", "yes")


def zusammenfassung(args) -> str:
    teile = [", ".join(BEREICHE[b][1] for b in bereiche_aus(args.bereich)) if args.bereich else "alles im Abo",
             {"beide": "FGDB + GPKG"}.get(args.format, args.format.upper())]
    if args.laender:
        teile.append("Laender: " + " ".join(args.laender))
    if args.themen:
        teile.append("Themen: " + " ".join(args.themen))
    return f"{args.benutzer} - " + " / ".join(teile)


def auswahl_abfragen(args, server: Server) -> None:
    """Bereiche (nur die im Abo enthaltenen), Format, Laender, Themen abfragen."""
    zugang = {b: bereich_zugang(server, b) for b in BEREICHE}
    im_abo = [b for b, z in zugang.items() if z]
    if not im_abo:
        raise ServerFehler("Ihr Zugang enthaelt keine Daten - bitte an die GIS-Akademie wenden")
    print("Ihr Abo enthaelt: " + ", ".join(BEREICHE[b][1] for b in im_abo))
    # "alle" wird als None gespeichert = alles, was das Login sieht; nach einem Wechsel ins Plus-Abo kommen die
    # Zusatzdaten dann ohne neue Auswahl dazu
    args.bereich = None
    if len(im_abo) > 1:
        nummern = {str(i): b for i, b in enumerate(im_abo, 1)}
        print("Was soll geladen werden?  " + "   ".join(f"{n} = {BEREICHE[b][1]}" for n, b in nummern.items())
              + "   (mehrere mit Leerzeichen)")
        while True:
            eingabe = _eingabe("Auswahl [alle]: ").strip()
            gewaehlt = [nummern.get(x) for x in eingabe.split()]
            if all(gewaehlt):
                if gewaehlt and set(gewaehlt) != set(im_abo):
                    args.bereich = list(dict.fromkeys(gewaehlt))
                break
            print("  Bitte die Ziffern eingeben, z.B. 1 2")
    gewaehlt = args.bereich or im_abo
    print("Welches Format?  1 = File-Geodatabase (ArcGIS)   2 = GeoPackage (QGIS)   3 = beides")
    args.format = _frage("Auswahl", "3", {"1": "fgdb", "2": "gpkg", "3": "beide"})
    if any(b in NACH_LAND for b in gewaehlt):
        eingabe = _eingabe("ALKIS/ATKIS nur fuer bestimmte Bundeslaender? Kuerzel mit Leerzeichen (z.B. NW BY), "
                           "leer = alle: ").strip()
        args.laender = eingabe.split()
    if "zusatz" in gewaehlt:
        try:
            themen = [e.name for e in server.liste(BEREICHE["zusatz"][0], "FGDB") if e.ist_ordner]
            vorhanden = {e.name for e in server.liste(BEREICHE["zusatz"][0]) if e.ist_ordner}
            themen += [o for o in SONDERABLAGEN["zusatz"] if o in vorhanden]
            print("Themen der Zusatzdaten: " + ", ".join(themen))
        except ServerFehler:
            pass
        eingabe = _eingabe("Nur bestimmte Themen? Namen oder Teile davon mit Leerzeichen, leer = alle: ").strip()
        args.themen = eingabe.split()


class Sperre:
    """Verhindert zwei gleichzeitige Laeufe auf denselben Zielordner (Aufgabe + Handstart)."""

    def __init__(self, ziel: Path):
        self.pfad = ziel / ".geodatenabo_download.sperre"
        self.f = None

    def __enter__(self):
        self.f = open(self.pfad, "a+")
        try:
            if os.name == "nt":
                import msvcrt
                self.f.seek(0)
                msvcrt.locking(self.f.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self.f.close()
            raise RuntimeError(f"Fuer {self.pfad.parent} laeuft bereits ein Download")
        return self

    def __exit__(self, *a):
        try:
            self.f.close()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Hauptprogramm
# ---------------------------------------------------------------------------

def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("ziel", nargs="?", help="Zielordner (wird angelegt); ohne Angabe wird gefragt")
    p.add_argument("--benutzer", help="Benutzername (sonst Abfrage oder Umgebungsvariable GEODATEN_BENUTZER)")
    p.add_argument("--passwort", help="Passwort (besser: Abfrage, gespeichertes Passwort oder GEODATEN_PASSWORT)")
    p.add_argument("--otp", help="2-Faktor-Code, falls fuer das Konto aktiv")
    p.add_argument("--bereich", "--produkt", nargs="+", metavar="BEREICH",
                   choices=("alkis", "atkis", "zusatz", "beide", "alle"),
                   help="alkis, atkis, zusatz (mehrere moeglich) oder alle; Standard: alles im Abo")
    p.add_argument("--format", choices=("fgdb", "gpkg", "beide"), help="File-Geodatabase, GeoPackage oder beide")
    p.add_argument("--laender", nargs="+", metavar="LAND",
                   help="ALKIS/ATKIS nur fuer diese Laender (Kuerzel NW BY ... oder ganzer Name, z.B. Sachsen-Anhalt)")
    p.add_argument("--themen", nargs="+", metavar="THEMA", help="Zusatzdaten nur fuer diese Themen (Teil des Namens)")
    p.add_argument("--alle-laender", action="store_true", help="gespeicherte Laender-/Themenauswahl aufheben")
    p.add_argument("--mit-gesamt", action="store_true", default=None,
                   help="auch die *_GESAMT_*-Zips (landesweit zusammengefuehrt)")
    p.add_argument("--mit-bund", action="store_true", default=None, help="auch die bundesweiten Datensaetze (BRD)")
    p.add_argument("--nur-pruefen", action="store_true", help="nur anzeigen, was zu tun ist, nichts laden")
    p.add_argument("--behalte-zip", action="store_true", default=None, help="Zip nach dem Entpacken behalten")
    p.add_argument("--force", action="store_true", help="alle Pakete neu laden, auch unveraenderte")
    p.add_argument("--reserve", type=float, metavar="GB", help="Sicherheitsreserve auf dem Laufwerk (Standard 20)")
    p.add_argument("--automatisch", action="store_true",
                   help="ohne Rueckfragen mit den gespeicherten Einstellungen (fuer die geplante Aufgabe)")
    p.add_argument("--aufgabe-einrichten", nargs="?", const="monatlich", metavar="INTERVALL",
                   choices=("taeglich", "woechentlich", "monatlich"),
                   help="geplante Aufgabe anlegen: taeglich, woechentlich oder monatlich (am 15., Standard)")
    p.add_argument("--uhrzeit", default="02:00", help="Uhrzeit der Aufgabe (Standard 02:00)")
    p.add_argument("--aufgabe-entfernen", action="store_true", help="geplante Aufgabe loeschen")
    p.add_argument("--passwort-vergessen", action="store_true", help="gespeichertes Passwort loeschen")
    p.add_argument("--demo", action="store_true",
                   help=f"Demodaten (ALKIS/ATKIS Bremen) ohne Abo und ohne Anmeldung laden ({DEMO_URL})")
    p.add_argument("--server", help=f"Serveradresse (Standard: {SERVER_URL})")
    p.add_argument("--server-pfad", help=f"Ordner auf dem Server (Standard: {SERVER_PFAD})")
    p.add_argument("--unsicher", action="store_true", help="TLS-Zertifikat nicht pruefen (nur im Notfall)")
    p.add_argument("--7zip", dest="sevenzip", metavar="EXE", help="Pfad zu 7z.exe (Standard: automatisch)")
    p.add_argument("--ohne-7zip", action="store_true", help="immer mit Python entpacken")
    p.add_argument("--log-stufe", default="INFO", choices=("DEBUG", "INFO", "WARNING"))
    p.add_argument("--version", action="version", version=VERSION)
    return p


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    args = parser().parse_args(argv)
    if sys.stdout is None:                                  # pythonw (geplante Aufgabe)
        sys.stdout = open(os.devnull, "w")
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    try:
        return _main(args, argv)
    except RuntimeError as e:
        print(f"\nFEHLER: {e}")
        _notprotokoll(args, e)
        return 2
    except Exception as e:                                   # unter pythonw gaebe es sonst keinerlei Spur
        if not args.automatisch:
            raise
        log.exception("Unerwarteter Fehler")
        _notprotokoll(args, e)
        return 1
    except KeyboardInterrupt:
        print("\nAbgebrochen.")
        return 130


def _notprotokoll(args, fehler: BaseException) -> None:
    """Geplante Aufgabe: Fehler zusaetzlich in APPDIR festhalten - das Protokoll im Zielordner gibt es nicht, wenn
    z. B. das Laufwerk fehlt."""
    if not getattr(args, "automatisch", False):
        return
    try:
        APPDIR.mkdir(parents=True, exist_ok=True)
        with open(APPDIR / "aufgabe_fehler.log", "a", encoding="utf-8") as f:
            f.write(f"{dt.datetime.now():%Y-%m-%d %H:%M:%S}  {args.ziel}  {type(fehler).__name__}: {fehler}\n")
    except OSError:
        pass


def _main(args, argv: list[str]) -> int:
    if args.aufgabe_entfernen:
        print("Aufgabe entfernt." if aufgabe_entfernen() else "Keine Aufgabe gefunden.")
        return 0
    if args.uhrzeit and not re.fullmatch(r"\d{2}:\d{2}", args.uhrzeit):
        print("--uhrzeit bitte als HH:MM angeben")
        return 2
    if args.demo and (args.aufgabe_einrichten or args.automatisch):
        print("--demo ist fuer einen einmaligen Probelauf gedacht, nicht fuer die geplante Aufgabe")
        return 2

    dialog = not args.automatisch
    if dialog:
        print("")
        print(f"Geodaten-Abo der GIS-Akademie - Download und Aktualisierung (Version {VERSION})")
        print("=" * 72)
    ziel_text = args.ziel or (letztes_ziel() if args.automatisch else None)
    if not ziel_text:
        if not dialog:
            print("Kein Zielordner angegeben")
            return 2
        ziel_text = _frage("Zielordner (wird angelegt)", letztes_ziel() or str(Path.home() / "Downloads" / "GEODATEN"))
    ziel = Path(ziel_text).expanduser().resolve()
    ziel.mkdir(parents=True, exist_ok=True)

    # Auswahl: Kommandozeile > gespeicherte Einstellungen > Abfrage/Vorgabe
    gespeichert = lies_json(ziel / EINSTELLUNGEN) or {}
    if args.alle_laender:
        gespeichert.pop("laender", None)
        gespeichert.pop("themen", None)
    auswahl_gegeben = any(getattr(args, k) is not None for k in ("bereich", "format", "laender", "themen"))
    neu_fragen = dialog and not auswahl_gegeben
    if neu_fragen and gespeichert.get("benutzer"):
        tmp = argparse.Namespace(**{k: gespeichert.get(k, VORGABEN.get(k)) for k in AUSWAHL})
        print(f"Gespeicherte Auswahl: {zusammenfassung(tmp)}")
        neu_fragen = not _ja("Mit dieser Auswahl aktualisieren?", True)
    for k in AUSWAHL:
        if getattr(args, k) is None:
            setattr(args, k, VORGABEN.get(k) if neu_fragen and k not in ("benutzer", "server", "server_pfad")
                    else gespeichert.get(k, VORGABEN.get(k)))
    rm = KonsolenRueckmeldung()
    protokoll_einrichten(ziel, args.log_stufe, rm)
    if args.automatisch and "--server" not in argv and args.server not in ERLAUBTE_SERVER:
        log.error(f"Die Serveradresse in {ziel / EINSTELLUNGEN} ist nicht die des Geodatenabos ({args.server}) - "
                  "es wird nichts gesendet. Bitte die automatische Aktualisierung neu einrichten.")
        return 2

    if args.demo:
        # oeffentliche Demodaten: kein Benutzer, kein Passwort, nichts wird gespeichert
        args.benutzer, passwort, gespeichertes_pw = "Demodaten", None, None
        server = ManifestQuelle(DEMO_URL, verify=not args.unsicher)
    else:
        args.benutzer = args.benutzer or os.environ.get("GEODATEN_BENUTZER") or os.environ.get("SYNO_BENUTZER")
        if neu_fragen and "--benutzer" not in argv:
            args.benutzer = _frage("Benutzername", args.benutzer)
        elif not args.benutzer:
            if not dialog:
                log.error("Kein Benutzer gespeichert - einmal von Hand starten")
                return 2
            args.benutzer = _eingabe("Benutzername: ").strip()
        if args.passwort_vergessen:
            print("Gespeichertes Passwort geloescht." if passwort_vergessen(args.benutzer)
                  else "Kein Passwort gespeichert.")
            return 0
        gespeichertes_pw = passwort_laden(args.benutzer)
        passwort = (args.passwort or os.environ.get("GEODATEN_PASSWORT") or os.environ.get("SYNO_PASSWORT")
                    or gespeichertes_pw)
        if not passwort:
            if not dialog:
                log.error(f"Kein gespeichertes Passwort fuer {args.benutzer} - einmal von Hand starten "
                          "und die automatische Aktualisierung einrichten")
                return 2
            passwort = getpass.getpass(f"Passwort fuer {args.benutzer}: ")

        server = Server(args.server, args.server_pfad, args.benutzer, passwort, args.otp, verify=not args.unsicher)
        if not server.erreichbar():
            log.error(f"Server nicht erreichbar: {args.server} - Internetverbindung pruefen")
            return 2
    try:
        try:
            server.anmelden()
        except ServerFehler as e:
            # gespeichertes Passwort veraltet (Passwort wurde geaendert): im Dialog neu fragen und spaeter neu speichern
            if not (e.code == 400 and dialog and passwort == gespeichertes_pw):
                raise
            log.warning("Das gespeicherte Passwort passt nicht mehr")
            passwort = server.passwort = getpass.getpass(f"Neues Passwort fuer {args.benutzer}: ")
            server.anmelden()
            passwort_speichern(args.benutzer, passwort)
            log.info("Neues Passwort verschluesselt gespeichert")
            gespeichertes_pw = passwort
        if neu_fragen:
            auswahl_abfragen(args, server)
        einrichten = args.aufgabe_einrichten
        if dialog and not einrichten and neu_fragen and os.name == "nt" and not args.demo:
            if _ja("Daten kuenftig automatisch aktualisieren (Windows-Aufgabe, monatlich am 15.)?", False):
                einrichten = "monatlich"
        if not args.nur_pruefen and not args.demo:
            einstellungen_speichern(ziel, args)
            merke_ziel(ziel)
        if einrichten:
            if passwort != gespeichertes_pw:
                passwort_speichern(args.benutzer, passwort)
                log.info("Passwort verschluesselt gespeichert (nur fuer Ihr Windows-Konto lesbar)")
            einstellungen_speichern(ziel, args)
            aufgabe_einrichten(ziel, einrichten, args.uhrzeit)
        with Sperre(ziel):
            return _lauf(args, server, ziel, rm)
    except ServerFehler as e:
        log.error(str(e))
        return 2
    except PlatzFehler as e:
        log.error(str(e))
        return 3
    except (OSError, RuntimeError) as e:
        log.error(str(e))
        return 2
    except (KeyboardInterrupt, Abgebrochen):
        log.error("Abgebrochen - beim naechsten Start wird weitergemacht.")
        return 130
    finally:
        server.abmelden()


def _lauf(args, server: Server, ziel: Path, rm: Rueckmeldung) -> int:
    """Kommandozeile: Plan zeigen, Platz pruefen, ausfuehren, Zusammenfassung - ueber plane() und fuehre_aus()."""
    auswahl = Auswahl(bereiche_aus(args.bereich), args.format, args.laender or [], args.themen or [],
                      bool(args.mit_gesamt), bool(args.mit_bund))
    sevenzip = None if args.ohne_7zip else finde_7zip(args.sevenzip)

    log.info(f"Server: {args.server}   Ziel: {ziel}   Entpacken: {sevenzip or 'Python'}")
    log.info(f"Auswahl: {zusammenfassung(args)}")
    plan = plane(server, ziel, auswahl, args.force, args.reserve, rm)
    if not plan.pakete:
        log.error("Keine Daten gefunden - Auswahl pruefen (Bereich, Format, Laender, Themen).")
        return 2

    log.info("")
    log.info(f"{'Paket':72s} {'Zip':>9s}  Status")
    for p in plan.pakete:
        log.info(f"{p.kurz:72s} {gb(p.groesse):>9s}  {p.grund}")
    log.info("")
    log.info(f"Zu laden: {len(plan.laden)} Paket(e), {gb(plan.zip_summe)} Download, {gb(plan.entpackt_summe)} "
             f"entpackt; {len(plan.unveraendert)} unveraendert")
    if plan.laden:
        log.info(f"Speicherbedarf auf {ziel.drive or ziel}: {gb(plan.bedarf)} (entpackte Daten "
                 f"{gb(plan.entpackt_summe)} + groesste Zip als Zwischenspeicher {gb(plan.groesste)} + "
                 f"Sicherheitsreserve {gb(plan.reserve)}) - frei: {gb(plan.frei)}")
    if not plan.platz_ok:
        log.error(f"Speicherplatz reicht nicht - es fehlen {gb(plan.bedarf - plan.frei)}. "
                  "Anderes Laufwerk waehlen oder weniger laden (--bereich, --format, --laender, --themen).")
        return 3
    if args.nur_pruefen:
        log.info("Nur Pruefung - nichts geladen.")
        return 0

    erg = fuehre_aus(plan, server, bool(args.behalte_zip), sevenzip, rm)
    log.info("")
    log.info("=" * 78)
    for p in plan.pakete:
        log.info(f"{p.kurz:72s} {p.status or 'nicht bearbeitet'}")
    log.info(f"{erg.geladen} geladen/aktualisiert, {erg.unveraendert} unveraendert, {erg.fehler} Fehler, "
             f"{dauer(erg.dauer)}  -  Daten liegen in: {ziel}")
    if erg.wartend:
        log.info(f"{erg.wartend} Paket(e) warten: Daten in ArcGIS/QGIS geoeffnet. Programme schliessen und erneut "
                 "starten - es wird nichts neu geladen.")
    if erg.abgebrochen:
        log.info("Abgebrochen - beim naechsten Start wird weitergemacht.")
        return 130
    if erg.fehler:
        log.info("Bei Fehlern einfach erneut starten - fertige Teile werden uebersprungen.")
    return 1 if erg.fehler else 0


# ---------------------------------------------------------------------------
# Schnittstelle fuer Oberflaechen in anderen Programmen (ArcGIS-Pro-Add-in)
# ---------------------------------------------------------------------------
#
# Aufruf: python geodatenabo_download.py --schnittstelle
# stdin, erste Zeile: Auftrag als JSON, z. B. {"aktion": "laden", "quelle": "abo", "benutzer": ..., "passwort": ...}
# stdin, danach: eine Zeile "abbrechen" bricht an der naechsten sicheren Stelle ab (ebenso das Ende von stdin,
#        z. B. wenn das aufrufende Programm beendet wird)
# stdout: je Zeile ein JSON-Objekt mit "typ": meldung, plan, paket, fortschritt, paket_fertig, anmeldung,
#         einstellungen, ende (immer zuletzt; "ok", "fehler" und je nach Aktion weitere Angaben)
# Das Passwort steht nur im Auftrag auf stdin - nie auf der Kommandozeile (dort waere es fuer andere sichtbar).

def nicht_erreichbar_text(server, demo: bool = False) -> str:
    """Meldung der Oberflaechen, wenn der Server nicht antwortet - mit dem Grund, soweit bekannt."""
    grund = getattr(server, "fehlergrund", "")
    if "Zertifikat" in grund:
        return f"Server nicht erreichbar: {grund}."
    hinweis = "" if demo else " In Firmennetzen kann der Port 5011 gesperrt sein."
    return f"Server nicht erreichbar. Internetverbindung prüfen.{hinweis}" + (f" (Grund: {grund})" if grund else "")


def aufgabe_vorhanden() -> bool:
    if os.name != "nt":
        return False
    return _schtasks("/Query", "/TN", AUFGABE).returncode == 0


INTERVALL_TEXT = {"taeglich": "täglich", "woechentlich": "wöchentlich (montags)", "monatlich": "monatlich (am 15.)"}
FORMAT_TEXT = {"gpkg": "GeoPackage", "fgdb": "File-Geodatabase", "beide": "GeoPackage und File-Geodatabase"}


def auswahl_text(gesp: dict) -> str:
    """Gespeicherte Auswahl eines Zielordners in einer Zeile, z. B. fuer die Anzeige der geplanten Aufgabe."""
    bereiche = [b for b in bereiche_aus(gesp.get("bereich")) if b in BEREICHE]
    teile = [", ".join(BEREICHE[b][1] for b in bereiche), FORMAT_TEXT.get(gesp.get("format") or "beide", "")]
    if any(b in NACH_LAND for b in bereiche):
        teile.append(", ".join(gesp.get("laender") or []) or "alle Bundesländer")
    if "zusatz" in bereiche:
        themen = gesp.get("themen") or []
        teile.append("alle Themen" if not themen else ", ".join(t.replace("_", " ") for t in themen)
                     if len(themen) <= 3 else f"{len(themen)} Themen")
    if gesp.get("mit_gesamt"):
        teile.append("mit GESAMT-Paketen")
    if gesp.get("mit_bund"):
        teile.append("mit Bundesdaten")
    return " · ".join(t for t in teile if t)


def aufgabe_stand() -> dict | None:
    """Was die eingerichtete Aufgabe tut: Intervall, Uhrzeit und Zielordner (aus der zuletzt angelegten
    aufgabe.xml) und die Auswahl, die im Zielordner gespeichert ist. None, wenn es keine Aufgabe gibt."""
    if not aufgabe_vorhanden():
        return None
    stand: dict = {"intervall": None, "uhrzeit": None, "ziel": None, "auswahl": None, "fehlt": None}
    try:
        from xml.sax.saxutils import unescape
        xml = unescape((APPDIR / "aufgabe.xml").read_text(encoding="utf-16"))
        for marke, intervall in (("ScheduleByDay", "taeglich"), ("ScheduleByWeek", "woechentlich"),
                                 ("ScheduleByMonth", "monatlich")):
            if f"<{marke}>" in xml:
                stand["intervall"] = intervall
        m = re.search(r"<StartBoundary>[^<]*T(\d\d:\d\d)", xml)
        stand["uhrzeit"] = m.group(1) if m else None
        m = re.search(r"<Command>([^<]+)</Command>", xml)
        if m and not Path(m.group(1)).is_file():       # z. B. nach einem QGIS-Update in einen neuen Ordner
            stand["fehlt"] = m.group(1)
        m = re.search(r'--automatisch "([^"]+)"', xml)
        if m:
            text = m.group(1)
            if text.endswith(chr(92) * 2):             # _arg verdoppelt einen Backslash am Ende (D:\\)
                text = text[:-1]
            ziel = Path(text)
            stand["ziel"] = str(ziel)
            gesp = lies_json(ziel / EINSTELLUNGEN)
            stand["auswahl"] = auswahl_text(gesp) if gesp else None
    except (OSError, UnicodeError):
        pass
    teile = []
    if stand["intervall"] and stand["uhrzeit"]:
        teile.append(f"{INTERVALL_TEXT[stand['intervall']]} um {stand['uhrzeit']} Uhr")
    if stand["ziel"]:
        teile.append(f"für {stand['ziel']}")
    stand["text"] = "Eingerichtet" + (": " + " ".join(teile) if teile else "") + "." \
        + (f" Auswahl: {stand['auswahl']}." if stand["auswahl"] else "")
    if stand["fehlt"]:
        stand["text"] = (f"ACHTUNG: Die Aufgabe kann nicht laufen - ihr Programm fehlt ({stand['fehlt']}). Bitte "
                         "erneut „Einrichten“ klicken. " + stand["text"])
    return stand


def hilfe(programm: str = "") -> list[tuple[str, str]]:
    """Hilfetext der Oberflaechen als (Ueberschrift, Text); programm = "qgis" oder "pro"."""
    qgis = programm == "qgis"
    name = "QGIS" if qgis else "ArcGIS Pro"
    laden_in_karte = f"die {'.qlr' if qgis else '.lyrx'}-Datei eines Pakets in die Karte ziehen"
    passwort = ("„Zugangsdaten in QGIS speichern“ legt Benutzer und Passwort verschlüsselt in der "
                "Authentifizierungs-Datenbank von QGIS ab (QGIS fragt dafür nach seinem Hauptpasswort)."
                if qgis else
                "„Passwort speichern“ legt das Passwort verschlüsselt ab; es ist nur für Ihr Windows-Konto lesbar.")
    if qgis:
        welche = ("• Zielordner und Auswahl werden in dem Moment festgehalten, in dem Sie „Einrichten“ klicken: der "
                  "Ordner im Feld „Zielordner“ und alles, was im Reiter „Geodaten-Abo“ angehakt ist (Bereiche, "
                  "Format, Bundesländer, Themen).\n"
                  "• Spätere Änderungen an den Haken und spätere Downloads ändern die Aufgabe nicht. Soll sie "
                  "andere Daten aktualisieren: Auswahl anpassen und erneut „Einrichten“ klicken.")
    else:
        welche = ("• Der Zielordner ist der Ordner, der beim Klick auf „Einrichten“ im Feld „Zielordner“ steht.\n"
                  "• Die Auswahl ist die, mit der Sie zuletzt im Reiter „Geodaten-Abo“ in diesen Ordner "
                  "heruntergeladen haben (Bereiche, Format, Bundesländer, Themen, GESAMT-Pakete). Deshalb muss vor "
                  "dem Einrichten einmal mit gespeichertem Passwort heruntergeladen werden.\n"
                  "• Jeder weitere Download in diesen Ordner mit anderer Auswahl ändert auch die Auswahl der "
                  "Aufgabe.")
    return [
        ("Wozu dient das Werkzeug?",
         "Es lädt die Daten des Geodatenabos der GIS-Akademie (ALKIS, ATKIS und Zusatzdaten) in einen Ordner Ihrer "
         "Wahl und hält sie aktuell. Geladen wird nur, was neu ist oder sich geändert hat. Es muss nichts "
         "installiert werden und es sind keine Administratorrechte nötig."),
        ("Demodaten",
         "Zum Ausprobieren ohne Konto: ALKIS und ATKIS für Bremen. Bereich und Format anhaken, Zielordner wählen "
         "und „Neue Daten herunterladen“ klicken. Die Demodaten werden jeden Monat aktualisiert."),
        ("Geodaten-Abo: anmelden",
         "Benutzer und Passwort Ihres Geodatenabos eingeben und „Anmelden“ klicken. Danach zeigt das Fenster, "
         "welche Bereiche und Formate Ihr Abo enthält – nur diese lassen sich auswählen.\n" + passwort),
        ("Auswahl",
         "• Bereiche: ALKIS, ATKIS, Zusatzdaten\n"
         "• Format: GeoPackage (für QGIS), File-Geodatabase (für ArcGIS Pro) oder beides\n"
         "• Bundesländer für ALKIS und ATKIS, Themen für die Zusatzdaten\n"
         "Geladen wird nur, was angehakt ist. „Alle auswählen“ hakt die ganze Liste an; dann kommen auch Themen "
         "mit, die später neu hinzukommen."),
        ("Prüfen und herunterladen",
         "• „Auf neue Daten prüfen“ vergleicht den Server mit dem Zielordner und zeigt, was zu laden wäre. Es "
         "wird nichts geladen.\n"
         "• „Neue Daten herunterladen“ lädt alle neuen und geänderten Pakete und entpackt sie. Vorher prüfen ist "
         "nicht nötig.\n"
         "• „Abbrechen“ hält an. Beim nächsten Herunterladen geht es an derselben Stelle weiter."),
        ("Wo liegen die Daten?",
         "Im Zielordner, nach Bereich, Format und Land bzw. Thema geordnet, zum Beispiel "
         "ALKIS_DATEN\\GPKG\\Bremen oder ZUSATZDATEN\\GPKG\\Energie\\<Paket>. Jedes Paket bringt eine fertige "
         f"Symbolisierung mit. Zum Anzeigen in {name} {laden_in_karte}. Die Daten werden nicht automatisch in die "
         "Karte geladen."),
        ("Automatische Aktualisierung",
         "„Einrichten“ legt eine Aufgabe in der Windows-Aufgabenplanung an, die Ihre Daten täglich, wöchentlich "
         "(montags) oder monatlich (am 15.) aktualisiert. Empfohlen ist monatlich am 15., dann sind alle "
         "Aktualisierungen des Monats auf dem Server.\n"
         f"• Die Aufgabe läuft auch, wenn {name} geschlossen ist, und braucht keine Administratorrechte.\n"
         "• Sie läuft nur, wenn Sie an Windows angemeldet sind (ein gesperrter Bildschirm genügt). Verpasste "
         "Termine werden nachgeholt.\n"
         "• Das Passwort wird dafür verschlüsselt gespeichert und ist nur für Ihr Windows-Konto lesbar.\n"
         + ("• „Entfernen“ löscht die Aufgabe und das dafür gespeicherte Passwort; die Daten bleiben erhalten. "
            "Bitte vor einer Deinstallation des Plugins ausführen, sonst läuft die Aufgabe weiter.\n" if qgis else
            "• „Entfernen“ löscht die Aufgabe; die Daten bleiben erhalten.\n") +
         "Was die Aufgabe getan hat, steht in der Datei geodatenabo_download.log im Zielordner."),
        ("Welche Daten aktualisiert die Aufgabe?",
         "Die Aufgabe aktualisiert genau einen Zielordner mit genau einer Auswahl. Beides steht in der Zeile unter "
         "den Knöpfen „Einrichten“ und „Entfernen“, zum Beispiel: „Eingerichtet: monatlich (am 15.) um 07:00 Uhr "
         "für D:\\Geodaten. Auswahl: ALKIS, ATKIS · GeoPackage · BE, TH“.\n"
         + welche + "\n"
         "• Aktualisiert werden nur die Pakete dieser Auswahl. Im Beispiel also ALKIS und ATKIS für Berlin und "
         "Thüringen als GeoPackage – keine anderen Bundesländer, keine Zusatzdaten, keine File-Geodatabase.\n"
         "• Von diesen Paketen wird geladen, was neu ist oder sich auf dem Server geändert hat. Unveränderte Pakete "
         "bleiben, wie sie sind. Es wird nichts gelöscht.\n"
         "• Steht in der Zeile „alle Themen“ oder „alle Bundesländer“, kommen auch Themen bzw. Länder mit, die "
         "später neu ins Abo aufgenommen werden. Sind einzelne genannt, bleibt es bei diesen.\n"
         "• Nicht aktualisiert werden: die Demodaten, weitere Zielordner und alles, was nicht in der Auswahl "
         "steht. Es gibt nur eine Aufgabe; erneutes „Einrichten“ ersetzt die bisherige."),
        ("Wenn etwas nicht klappt",
         "• Server nicht erreichbar: Internetverbindung prüfen. In Firmennetzen kann der Port 5011 gesperrt sein – "
         "bitte Ihre IT um Freigabe von gisserver.gis-akademie.de, Port 5011.\n"
         "• Anmeldung fehlgeschlagen: Benutzer und Passwort prüfen (Groß- und Kleinschreibung).\n"
         f"• Pakete „warten“: Die alten Daten sind noch in {name} geöffnet. Layer entfernen bzw. Projekt "
         "schließen und erneut herunterladen – es wird nichts doppelt geladen.\n"
         "• Speicherplatz reicht nicht: anderen Zielordner wählen oder weniger auswählen.\n"
         "• Ein Format ist nicht wählbar: Es ist in Ihrem Zugang nicht enthalten."),
        ("Kontakt",
         "GIS-Akademie – https://www.gis-akademie.de/gis/geodatenabo.html\n"
         f"Version des Download-Kerns: {VERSION}"),
    ]


def abo_auswahl_speichern(ziel: Path, benutzer: str, auswahl: Auswahl, passwort: str | None,
                          merken: bool) -> str | None:
    """Nach einem erfolgreichen Abo-Lauf aus einer Oberflaeche: Auswahl wie die Kommandozeile im Ziel speichern (die
    geplante Aufgabe liest sie), Ziel merken, Passwort speichern oder vergessen. Rueckgabe: Hinweis fuer den Nutzer."""
    alt = lies_json(ziel / EINSTELLUNGEN) or {}
    werte = {k: alt.get(k, VORGABEN.get(k)) for k in AUSWAHL}
    werte.update(benutzer=benutzer, bereich=auswahl.bereiche, format=auswahl.format, laender=auswahl.laender,
                 themen=auswahl.themen, mit_gesamt=auswahl.mit_gesamt, mit_bund=auswahl.mit_bund,
                 server=SERVER_URL, server_pfad=SERVER_PFAD)
    einstellungen_speichern(ziel, argparse.Namespace(**werte))
    merke_ziel(ziel)
    if merken and passwort:
        passwort_speichern(benutzer, passwort)
        return "Passwort verschluesselt gespeichert (nur fuer Ihr Windows-Konto lesbar)"
    if not merken and passwort_laden(benutzer) is not None:
        if aufgabe_vorhanden():
            return ("Das gespeicherte Passwort bleibt erhalten, weil die automatische Aktualisierung es braucht - "
                    "zum Loeschen zuerst die automatische Aktualisierung entfernen")
        passwort_vergessen(benutzer)
        return "Gespeichertes Passwort geloescht"
    return None


class _SchnittstellenRueckmeldung(Rueckmeldung):
    def __init__(self, aus):
        self.aus = aus
        self.abbruch = threading.Event()
        self._letzte: dict[str, float] = {}

    def meldung(self, stufe: str, text: str) -> None:
        if stufe != "DEBUG":
            self.aus({"typ": "meldung", "stufe": stufe, "text": text})

    def paket(self, nr: int, anzahl: int, paket: Paket) -> None:
        self.aus({"typ": "paket", "nr": nr, "anzahl": anzahl, "kurz": paket.kurz})

    def fortschritt(self, schritt: str, fertig: int, gesamt: int, rate: float) -> None:
        jetzt = time.time()
        if fertig < gesamt and jetzt - self._letzte.get(schritt, 0) < 0.25:
            return
        self._letzte[schritt] = jetzt
        self.aus({"typ": "fortschritt", "schritt": schritt, "fertig": fertig, "gesamt": gesamt, "rate": rate})

    def fortschritt_ende(self, schritt: str) -> None:
        self._letzte.pop(schritt, None)
        self.aus({"typ": "fortschritt_ende", "schritt": schritt})

    def paket_fertig(self, paket: Paket) -> None:
        self.aus({"typ": "paket_fertig", "kurz": paket.kurz, "status": paket.status})

    def abbrechen(self) -> bool:
        return self.abbruch.is_set()


def _paket_json(p: Paket) -> dict:
    return {"kurz": p.kurz, "bereich": p.bereich, "format": p.fmt, "gruppe": p.gruppe, "groesse": p.groesse,
            "aktion": p.aktion, "grund": p.grund, "ordner": str(p.ordner)}


def _schnittstelle_auftrag(auftrag: dict, aus, rm: _SchnittstellenRueckmeldung) -> dict:
    """Fuehrt einen Auftrag aus; Rueckgabe = Inhalt der Ende-Zeile."""
    aktion = auftrag.get("aktion")
    benutzer = (auftrag.get("benutzer") or "").strip()
    if aktion == "einstellungen":
        ziel = letztes_ziel()
        gesp = (lies_json(Path(ziel) / EINSTELLUNGEN) or {}) if ziel else {}
        return {"ok": True, "version": VERSION, "ziel": ziel, "auswahl": gesp,
                "passwort_gespeichert": bool(gesp.get("benutzer") and passwort_laden(gesp["benutzer"])),
                "aufgabe": aufgabe_vorhanden(), "aufgabe_text": (aufgabe_stand() or {}).get("text")}
    if aktion == "hilfe":
        return {"ok": True, "abschnitte": [{"titel": t, "text": x} for t, x in hilfe(auftrag.get("programm", ""))]}
    if aktion == "passwort_vergessen":
        return {"ok": True, "geloescht": bool(benutzer and passwort_vergessen(benutzer))}
    if aktion == "aufgabe_entfernen":
        return {"ok": True, "entfernt": aufgabe_entfernen()}
    if aktion == "aufgabe_einrichten":
        ziel = Path(auftrag["ziel"])
        gesp = lies_json(ziel / EINSTELLUNGEN) or {}
        if not gesp.get("benutzer"):
            return {"ok": False, "fehler": "In diesem Zielordner gibt es noch keine Auswahl - zuerst einmal "
                                           "herunterladen."}
        if not passwort_laden(gesp["benutzer"]):
            return {"ok": False, "fehler": "Kein gespeichertes Passwort - einmal mit 'Passwort speichern' "
                                           "herunterladen."}
        intervall, uhrzeit = auftrag.get("intervall") or "monatlich", auftrag.get("uhrzeit") or "07:00"
        if intervall not in INTERVALL_TEXT or not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", uhrzeit):
            return {"ok": False, "fehler": "Intervall oder Uhrzeit ungueltig (Uhrzeit als HH:MM)."}
        aufgabe_einrichten(ziel, intervall, uhrzeit)
        merke_ziel(ziel)
        return {"ok": True, "aufgabe_text": (aufgabe_stand() or {}).get("text")}

    # Ab hier mit Server: anmelden, pruefen, laden
    if auftrag.get("quelle") == "demo":
        server: Server = ManifestQuelle(auftrag.get("demo_url") or DEMO_URL)
        passwort = None
    else:
        passwort = auftrag.get("passwort") or (passwort_laden(benutzer) if benutzer else None)
        if not (benutzer and passwort):
            return {"ok": False, "fehler": "Bitte Benutzer und Passwort eingeben."}
        server = Server(auftrag.get("server") or SERVER_URL, auftrag.get("server_pfad") or SERVER_PFAD, benutzer,
                        passwort)
    if not server.erreichbar():
        return {"ok": False, "fehler": nicht_erreichbar_text(server, auftrag.get("quelle") == "demo")}
    try:
        try:
            server.anmelden()
        except ServerFehler as e:
            if e.code == 400:
                return {"ok": False, "fehler": "Anmeldung fehlgeschlagen: Benutzer oder Passwort falsch."}
            raise
        if aktion == "anmelden":
            if auftrag.get("passwort_merken") and auftrag.get("passwort"):
                passwort_speichern(benutzer, auftrag["passwort"])
            zugaenge = {b: bereich_zugang(server, b) for b in BEREICHE}
            themen = themen_auf_server(server) if zugaenge.get("zusatz") else []
            return {"ok": True, "zugaenge": zugaenge, "themen": themen,
                    "formate": format_zugang(server, [b for b, z in zugaenge.items() if z]),
                    "passwort_gespeichert": passwort_laden(benutzer) is not None}
        if aktion not in ("pruefen", "laden"):
            return {"ok": False, "fehler": f"Unbekannte Aktion: {aktion}"}
        ziel = Path(auftrag["ziel"]).expanduser()
        ziel.mkdir(parents=True, exist_ok=True)
        auswahl = Auswahl(auftrag.get("bereiche") or None, auftrag.get("format", "beide"),
                          auftrag.get("laender") or [], auftrag.get("themen") or [],
                          mit_gesamt=bool(auftrag.get("mit_gesamt")))
        protokoll_einrichten(ziel, "INFO", rm)
        with Sperre(ziel):
            plan = plane(server, ziel, auswahl, reserve_gb=float(auftrag.get("reserve_gb", 20.0)), rm=rm)
            aus({"typ": "plan", "pakete": [_paket_json(p) for p in plan.pakete], "zu_laden": len(plan.laden),
                 "unveraendert": len(plan.unveraendert), "zip_summe": plan.zip_summe,
                 "entpackt_summe": plan.entpackt_summe, "bedarf": plan.bedarf, "frei": plan.frei,
                 "platz_ok": plan.platz_ok})
            if aktion == "pruefen" or not plan.pakete:
                return {"ok": True, "pakete": len(plan.pakete)}
            if not plan.platz_ok:
                return {"ok": False, "fehler": f"Speicherplatz reicht nicht: noetig {gb(plan.bedarf)}, frei "
                                               f"{gb(plan.frei)}. Anderes Laufwerk waehlen oder weniger auswaehlen."}
            erg = fuehre_aus(plan, server, sevenzip=finde_7zip(None), rm=rm)
        hinweis = None
        if auftrag.get("quelle") != "demo" and not erg.fehler and not erg.abgebrochen:
            hinweis = abo_auswahl_speichern(ziel, benutzer, auswahl, auftrag.get("passwort"),
                                            bool(auftrag.get("passwort_merken")))
        return {"ok": not erg.fehler, "geladen": erg.geladen, "unveraendert": erg.unveraendert,
                "fehler_anzahl": erg.fehler, "wartend": erg.wartend, "abgebrochen": erg.abgebrochen,
                "dauer": erg.dauer, "pakete": [{"kurz": p.kurz, "status": p.status} for p in plan.pakete],
                "hinweis": hinweis, "fehler": f"{erg.fehler} Paket(e) mit Fehler - siehe Protokoll"
                if erg.fehler else None}
    finally:
        try:
            server.abmelden()
        except Exception:
            pass
        protokoll_einrichten(None)


def schnittstelle(ein=None, aus_strom=None) -> int:
    ein = ein or sys.stdin
    aus_strom = aus_strom or sys.stdout
    sperre = threading.Lock()

    def aus(obj: dict) -> None:
        with sperre:
            aus_strom.write(json.dumps(obj, ensure_ascii=True) + "\n")
            aus_strom.flush()

    rm = _SchnittstellenRueckmeldung(aus)
    try:
        auftrag = json.loads(ein.readline() or "{}")
    except ValueError as e:
        aus({"typ": "ende", "ok": False, "fehler": f"Auftrag nicht lesbar: {e}"})
        return 2

    def lauscher():
        for zeile in ein:
            if zeile.strip().lower() == "abbrechen":
                break
        rm.abbruch.set()                                    # "abbrechen" oder stdin geschlossen

    threading.Thread(target=lauscher, daemon=True).start()
    try:
        ende = _schnittstelle_auftrag(auftrag, aus, rm)
    except Abgebrochen:
        ende = {"ok": True, "abgebrochen": True}
    except (ServerFehler, PlatzFehler, OSError, RuntimeError, KeyError) as e:
        ende = {"ok": False, "fehler": str(e)}
    except Exception as e:                                  # nichts darf ohne Ende-Zeile enden
        ende = {"ok": False, "fehler": f"{type(e).__name__}: {e}"}
    aus({"typ": "ende", **ende})
    return 0 if ende.get("ok") else 1


if __name__ == "__main__":
    if sys.argv[1:2] == ["--schnittstelle"]:
        try:
            sys.stdin.reconfigure(encoding="utf-8", errors="replace")
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
        sys.exit(schnittstelle())
    sys.exit(main())
