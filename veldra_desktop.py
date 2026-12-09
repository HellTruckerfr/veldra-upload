#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Veldra Upload — interface « bureau ».

Une fenêtre sans cadre qui se comporte comme un petit système : écran de
démarrage animé, écran de connexion (jeton à gauche, site Veldra dans un
navigateur intégré à droite), puis un bureau avec le logiciel d'upload à
gauche et l'explorateur de fichiers à droite.

Architecture :

* l'interface est une page HTML locale (`veldra_ui/`) affichée par Qt
  WebEngine ; elle parle à Python par QWebChannel (objet `Backend`) ;
* le site est affiché dans une **seconde vue, isolée** : profil privé
  (rien n'est écrit sur le disque), aucun pont vers Python, navigation
  limitée au site, téléchargements et permissions refusés. L'application
  ne lit ni les champs, ni les cookies, ni le contenu des pages du site :
  seulement l'adresse de la page et la balise publique
  `<meta name="veldra-session">` ;
* toute la logique (analyse, publication, création, mises à jour) est celle
  de `veldra_upload` et des modules de la version 1.8, inchangée.

Sans PySide6 (lancement depuis les sources sans l'avoir installé),
`launch_desktop` revient à l'interface classique Tkinter.
"""

from __future__ import annotations

import csv
import io
import json
import os
import stat as stat_mod
import queue
import tempfile
import re
import sys
import threading
import time
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

sys.path.insert(0, str(Path(__file__).resolve().parent))

import veldra_upload as core  # noqa: E402
import veldra_update as updater  # noqa: E402
import veldra_prefs as prefs_store  # noqa: E402
import veldra_create as creator  # noqa: E402
import veldra_system as system  # noqa: E402
import veldra_applogin as applogin  # noqa: E402
import veldra_outils as outils  # noqa: E402
import veldra_sftp as sftp  # noqa: E402

from PySide6.QtCore import (  # noqa: E402
    QFile, QIODevice, QObject, QPoint, QRect, QTimer, QUrl, Qt, Signal, Slot,
)
from PySide6.QtCore import QEvent, QEventLoop
from PySide6.QtGui import QColor, QDesktopServices, QGuiApplication, QIcon, QKeySequence, QShortcut  # noqa: E402
from PySide6.QtWebChannel import QWebChannel, QWebChannelAbstractTransport  # noqa: E402
from PySide6.QtWebEngineCore import (  # noqa: E402
    QWebEngineHttpRequest, QWebEnginePage, QWebEngineProfile, QWebEngineScript, QWebEngineSettings,
)
from PySide6.QtWebEngineWidgets import QWebEngineView  # noqa: E402
from PySide6.QtWidgets import QApplication, QFileDialog, QMainWindow, QWidget  # noqa: E402

APP_TITLE = "Veldra Upload"
MIN_WIDTH, MIN_HEIGHT = 1100, 700

# Fiche TMDB par défaut : le site la cherche lui-même (affiche, résumé), pour
# qu'aucun torrent n'arrive sur le site sans fiche. « Pas de fiche » reste
# possible dans les réglages de l'analyse.
DEFAULT_TMDB_MODE = "site"

PACK_KINDS = {"": "Automatique", "Épisode": "Épisode", "Saison complète": "Saison complète",
              "Série complète": "Série complète"}

VISIBILITY_LABELS = {"all": "Tous", "private": "Privés uniquement", "public": "Publics uniquement"}
SEED_MODES = {"rapide": "Rapide (échantillon)", "complet": "Complète (toutes les pièces)",
              "fichiers": "Tailles seulement", "off": "Aucune"}


def ui_dir() -> Path:
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
    return base / "veldra_ui"


def base_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def load_config() -> core.Config:
    for name in ("config.json", "config.example.json"):
        candidate = base_dir() / name
        if candidate.exists():
            try:
                return core.load_config(candidate)
            except SystemExit:
                continue
    return core.Config()


# ---------------------------------------------------------------------------
# Pages web
# ---------------------------------------------------------------------------


class ShellPage(QWebEnginePage):
    """Page de l'interface : ne quitte jamais ses fichiers locaux."""

    def __init__(self, profile: QWebEngineProfile, home: QUrl, parent: QObject) -> None:
        super().__init__(profile, parent)
        self.home = home

    def acceptNavigationRequest(self, url: QUrl, nav_type, is_main_frame: bool) -> bool:  # noqa: N802
        if url.scheme() == "file" and url.toLocalFile() == self.home.toLocalFile():
            return True
        if url.scheme() == "https" and nav_type == QWebEnginePage.NavigationType.NavigationTypeLinkClicked:
            QDesktopServices.openUrl(url)
        return False

    def createWindow(self, _type):  # noqa: N802
        return None

    def javaScriptConsoleMessage(self, level, message, line, source) -> None:  # noqa: N802
        if os.environ.get("VELDRA_UI_DEBUG"):
            print(f"[ui] {message} ({line})", file=sys.stderr, flush=True)


class SitePage(QWebEnginePage):
    """Le site Veldra, isolé : rien d'autre que le site n'y est chargé."""

    def __init__(self, profile: QWebEngineProfile, parent: QObject, window: "DesktopWindow") -> None:
        super().__init__(profile, parent)
        self.window = window

    def acceptNavigationRequest(self, url: QUrl, nav_type, is_main_frame: bool) -> bool:  # noqa: N802
        if not is_main_frame:
            return True
        target = url.toString()
        if url.scheme() in ("about", "data") or applogin.same_site(self.window.site_base, target):
            return True
        # Un lien vers un autre site s'ouvre dans le navigateur habituel.
        if url.scheme() in ("http", "https") and nav_type == QWebEnginePage.NavigationType.NavigationTypeLinkClicked:
            QDesktopServices.openUrl(url)
        return False

    def createWindow(self, _type):  # noqa: N802
        # target="_blank" : on reste dans la même vue.
        return self

    def javaScriptConsoleMessage(self, *args) -> None:  # noqa: N802 - silence
        return


# ---------------------------------------------------------------------------
# Pont Python ↔ interface
# ---------------------------------------------------------------------------


class Backend(QObject):
    """Objet exposé à la page `veldra_ui` sous le nom `backend`."""

    event = Signal(str)

    def __init__(self, window: "DesktopWindow") -> None:
        super().__init__(window)
        self.win = window
        self.config = load_config()
        self.queue: "queue.Queue[tuple[str, Any]]" = queue.Queue()
        self.prefs = prefs_store.load_preferences()
        self._migrate_prefs()
        self.manual: dict[str, dict[str, str]] = dict(self.prefs.get("manual") or {})
        self._migrate_client_prefs()
        learned = [r for r in self.prefs.get("attribute_rules") or [] if isinstance(r, dict)]
        self.config.attribute_rules = learned + list(self.config.attribute_rules)
        if isinstance(self.prefs.get("check_updates"), bool):
            self.config.check_updates = self.prefs["check_updates"]
        # Mémoire des dossiers d'origine à la création des .torrent (info_hash → dossiers).
        origins = self.prefs.get("create_origins")
        if isinstance(origins, dict):
            self.config.create_origins = {
                str(k).lower(): [str(v) for v in vals if isinstance(v, str)]
                for k, vals in origins.items() if isinstance(vals, list)
            }

        self.catalog = core.Catalog.offline_catalog()
        self.connected = False
        self.connecting = False
        self.username = ""
        self.account: Optional[core.AccountStatus] = None
        self.upload_blocked: Optional[str] = None

        self.items: dict[int, core.PreviewItem] = {}
        self.order: list[int] = []
        self.next_id = 1
        self.folder: Optional[Path] = None
        self.scan_options: dict = {}
        self.scanning = False
        self.publishing = False
        self.stop_requested = threading.Event()
        self.create_cancel = threading.Event()
        self.creating = False
        self.updating = False
        self.pending_release: Optional[updater.ReleaseInfo] = None
        self.seeding = core.seed.SeedSettings()
        self.state_path = base_dir() / "state.json"
        self.pkce: Optional[applogin.Pkce] = None
        # État de la session du site intégré (balise publique veldra-session)
        # et ouverture automatique de cette session à partir du jeton.
        self.site_session = ""
        self.site_open_tried = False
        # Outils avancés : seedbox, analyse annulable, client BitTorrent, NFO.
        self.seedbox = outils.Seedbox()
        self.seedbox_connecting = False
        self.directory_slots = threading.BoundedSemaphore(4)
        self.scan_cancel = threading.Event()
        self.stage: Optional[tempfile.TemporaryDirectory] = None
        self.tool_busy = ""
        self.scan_remote: Optional[str] = None
        self._nfo_stages: list = []  # TemporaryDirectory des .nfo téléchargés (seedbox)

        self.timer = QTimer(self)
        self.timer.timeout.connect(self._pump)
        self.timer.start(60)
        # Surveillance de la session SFTP : après un temps d'inactivité le serveur
        # la ferme ; on émet l'état pour afficher le bouton « Reconnecter ».
        self._seedbox_was_connected = False
        self.watch_timer = QTimer(self)
        self.watch_timer.timeout.connect(self._watch_seedbox)
        self.watch_timer.start(15000)

    # ------------------------------------------------------------ utilitaires

    def _migrate_prefs(self) -> None:
        """Préférences de la 1.x : libellés affichés → codes."""
        p = self.prefs
        if "seed_mode" not in p and p.get("seed_label"):
            p["seed_mode"] = next((k for k, v in SEED_MODES.items() if v == p["seed_label"]), "rapide")
        if "tmdb_mode" not in p and p.get("tmdb_label"):
            mode = next((k for k, v in core.tmdb.MODE_LABELS.items() if v == p["tmdb_label"]), "off")
            # « Pas de fiche » était le réglage par défaut de la 1.x, pas un
            # choix : la 2.0 demande la fiche au site (voir DEFAULT_TMDB_MODE).
            p["tmdb_mode"] = DEFAULT_TMDB_MODE if mode == "off" else mode
        if "visibility" not in p and p.get("visibility_label"):
            p["visibility"] = next((k for k, v in VISIBILITY_LABELS.items() if v == p["visibility_label"]), "all")

    def emit(self, kind: str, **data: Any) -> None:
        self.event.emit(json.dumps({"type": kind, **data}, ensure_ascii=False, default=str))

    def log(self, message: str, level: str = "info") -> None:
        self.emit("log", message=message, level=level, time=datetime.now().strftime("%H:%M:%S"))

    def toast(self, message: str, level: str = "info") -> None:
        self.emit("toast", message=message, level=level)

    def save_prefs(self) -> None:
        self.prefs["manual"] = self.manual
        self.prefs["create_origins"] = self.config.create_origins
        try:
            prefs_store.save_preferences(self.prefs)
        except OSError as exc:
            self.log(f"Préférences non enregistrées : {exc.__class__.__name__}", "warn")

    def _site(self) -> str:
        return str(self.prefs.get("site") or self.config.base_url)

    # ---------------------------------------------------------- état initial

    @Slot(result=str)
    def initialState(self) -> str:  # noqa: N802
        p = self.prefs
        seed_mode = p.get("seed_mode") or self.config.seed_check or "rapide"
        data_dir = p.get("data_dir") or self.config.data_dir or ""
        suggested = system.suggested_data_dir()
        state = {
            "version": core.__version__,
            "system": system.system_name(),
            "frozen": updater.is_frozen(),
            "site": self._site(),
            "storage": prefs_store.storage_label(),
            "remember_token": bool(p.get("remember_token")),
            "auto_connect": bool(p.get("auto_connect")),
            "has_saved_token": bool(p.get("remember_token")) and bool(prefs_store.load_secret("api_token")),
            "fullscreen_on_start": bool(p.get("fullscreen_on_start")),
            "first_run": not p.get("launched_before"),
            "check_updates": bool(self.config.check_updates),
            "show_hidden": bool(p.get("show_hidden")),
            "folder": p.get("folder") or "",
            "data_dir": data_dir,
            "data_dir_manual": bool(p.get("data_dir_manual", False)),
            "suggested_data_dir": suggested,
            "csv": p.get("csv") or "",
            "seed_mode": seed_mode if seed_mode in SEED_MODES else "rapide",
            "seed_modes": SEED_MODES,
            "tmdb_mode": p.get("tmdb_mode") or ("own" if self.config.tmdb_mode == "own" else DEFAULT_TMDB_MODE),
            "tmdb_modes": core.tmdb.MODE_LABELS,
            "tmdb_remember": bool(p.get("remember_tmdb")),
            "has_tmdb_key": bool(prefs_store.load_secret("tmdb_key")) if p.get("remember_tmdb") else False,
            "visibility": p.get("visibility") or self.config.visibility or "all",
            "visibilities": VISIBILITY_LABELS,
            "recursive": p.get("recursive", True) is not False,
            "limit": int(p.get("limit") or 0),
            "scan_workers": max(1, min(32, int(p.get("scan_workers") or 1))),  # défaut 1: le canal SFTP unique rend le multi-worker contre-productif
            "explorer_path": p.get("explorer_path") or p.get("folder") or str(Path.home()),
            "split": p.get("split") or 0.5,
            "places": [place.as_dict() for place in system.places()],
            "clients": [client.as_dict() for client in system.torrent_clients()],
            "categories": self._category_choices(),
            "theme": p.get("theme") if p.get("theme") in ("dark", "light") else "dark",
            "pack_kind": p.get("pack_kind") if p.get("pack_kind") in PACK_KINDS else "",
            "create_output": p.get("create_output") or "",
            "pack_kinds": PACK_KINDS,
            "seedbox": self._seedbox_state(),
            "client_send": self._client_state("send"),
            "client_create": self._client_state("create"),
            "has_node": bool(outils.node_executable(base_dir())),
        }
        if not self.win.self_test:
            p["launched_before"] = True
            self.save_prefs()
        self.win.ui_ready = True
        if os.environ.get("VELDRA_UPLOAD_WEBVIEW2_SMOKE") == "1" and getattr(self.win, "webview2", None) and not self.win.webview2.fallback:
            print("Interface WebView2 : OK", flush=True)
            QTimer.singleShot(100, self.win.close)
        return json.dumps(state, ensure_ascii=False)

    def _category_choices(self) -> list[dict]:
        if self.connected:
            cats = [c for c in self.catalog.categories.values() if c.slug and c.can_upload]
            return sorted(({"slug": c.slug, "label": c.name or c.slug} for c in cats), key=lambda c: c["label"].casefold())
        return [{"slug": slug, "label": slug} for slug in sorted(core.OFFLINE_CATEGORY_IDS)]

    @Slot(str, str)
    def setPref(self, key: str, value_json: str) -> None:  # noqa: N802
        allowed = {
            "fullscreen_on_start", "show_hidden", "folder", "data_dir", "data_dir_manual", "csv", "seed_mode", "tmdb_mode",
            "visibility", "recursive", "limit", "explorer_path", "split", "auto_connect", "check_updates",
            "theme", "pack_kind", "create_output", "scan_workers",
        }
        if key not in allowed:
            return
        try:
            value = json.loads(value_json)
        except ValueError:
            return
        self.prefs[key] = value
        if key == "check_updates":
            self.config.check_updates = bool(value)
        if key == "auto_connect" and value and not self.prefs.get("remember_token"):
            self.prefs["auto_connect"] = False
        self.save_prefs()

    # ----------------------------------------------------------------- fenêtre

    @Slot()
    def minimize(self) -> None:
        self.win.showMinimized()

    @Slot()
    def toggleMaximize(self) -> None:  # noqa: N802
        if self.win.isFullScreen():
            self.win.showNormal()
        elif self.win.isMaximized():
            self.win.showNormal()
        else:
            self.win.showMaximized()

    @Slot()
    def toggleFullscreen(self) -> None:  # noqa: N802
        self.win.toggle_fullscreen()

    @Slot()
    def close(self) -> None:
        self.win.close()

    @Slot()
    def forceQuit(self) -> None:  # noqa: N802
        self.create_cancel.set()
        self.scan_cancel.set()
        self.stop_requested.set()
        self.win.force_close()

    @Slot()
    def startMove(self) -> None:  # noqa: N802
        if self.win.isMaximized() or self.win.isFullScreen():
            return
        handle = self.win.windowHandle()
        if handle is not None:
            handle.startSystemMove()

    @Slot(str)
    def startResize(self, edges: str) -> None:  # noqa: N802
        if self.win.isMaximized() or self.win.isFullScreen():
            return
        flags = Qt.Edge(0)
        for letter, edge in (("t", Qt.Edge.TopEdge), ("b", Qt.Edge.BottomEdge),
                             ("l", Qt.Edge.LeftEdge), ("r", Qt.Edge.RightEdge)):
            if letter in edges:
                flags |= edge
        handle = self.win.windowHandle()
        if handle is not None and flags:
            handle.startSystemResize(flags)

    # ------------------------------------------------------------ site intégré

    @Slot(int, int, int, int, bool)
    def setSiteRect(self, x: int, y: int, w: int, h: int, visible: bool) -> None:  # noqa: N802
        self.win.place_site(QRect(x, y, w, h), visible)

    @Slot(str)
    def siteCommand(self, command: str) -> None:  # noqa: N802
        self.win.site_command(command)

    @Slot(bool, bool)
    def autoLoginStart(self, remember: bool, auto_connect: bool) -> None:  # noqa: N802
        """« Oui » : ouvre la page de consentement du site."""
        self.prefs["remember_token"] = bool(remember)
        self.prefs["auto_connect"] = bool(auto_connect and remember)
        self.save_prefs()
        try:
            site = core.validate_base_url(self._site())
        except SystemExit as exc:
            self.emit("autologin", state="error", message=str(exc))
            return
        self.pkce = applogin.new_pkce()
        self.win.site_load(applogin.authorize_url(site, self.pkce))
        self.emit("autologin", state="consent")

    @Slot()
    def autoLoginCancel(self) -> None:  # noqa: N802
        self.pkce = None
        self.emit("autologin", state="idle")

    def on_site_url(self, url: str) -> None:
        """Adresse de la page du site (jamais son contenu)."""
        site = self._site()
        self.emit("site_url", url=url)
        if self.pkce is None:
            return
        if applogin.is_denied_page(site, url):
            self.pkce = None
            self.emit("autologin", state="denied")
            return
        code = applogin.callback_code(site, url)
        if code is None:
            return
        pkce, self.pkce = self.pkce, None
        self.emit("autologin", state="exchanging")
        threading.Thread(target=self._exchange_worker, args=(site, code, pkce.verifier), daemon=True).start()

    def _exchange_worker(self, site: str, code: str, verifier: str) -> None:
        try:
            token, username = applogin.exchange(site, code, verifier, system.device_label(), self.config.timeout_seconds)
        except applogin.AppLoginError as exc:
            self.queue.put(("autologin_failed", str(exc)))
            return
        self.queue.put(("autologin_token", (token, username)))

    def on_site_session(self, state: str) -> None:
        self.site_session = state
        self.emit("site_session", state=state)
        if state == "invite":
            self._open_site_session()

    def _open_site_session(self) -> None:
        """Connecté par jeton : ouvre aussi la session du site intégré.

        Une seule tentative par connexion : un refus (portée absente, site
        pas encore à jour) ne doit pas boucler à chaque page.
        """
        if not self.connected or not self.config.token or self.site_open_tried or self.site_session == "connecte":
            return
        self.site_open_tried = True
        threading.Thread(
            target=self._site_code_worker, args=(self.config.base_url, self.config.token), daemon=True,
        ).start()

    @Slot()
    def retrySiteSession(self) -> None:  # noqa: N802
        """Ouverture de la fenêtre « Site » : nouvelle tentative si besoin.

        Utile quand le droit « ouvrir le site » a été accordé au jeton après
        la connexion du logiciel : pas besoin de se reconnecter.
        """
        if not self.connected or self.site_session == "connecte":
            return
        if time.monotonic() - getattr(self, "_site_retry_at", 0.0) < 5:
            return
        self._site_retry_at = time.monotonic()
        self.site_open_tried = False
        self._open_site_session()

    def _site_code_worker(self, site: str, token: str) -> None:
        try:
            code = applogin.site_session_code(site, token, self.config.timeout_seconds)
        except applogin.ScopeMissing as exc:
            self.queue.put(("site_open_failed", ("scope", str(exc))))
            return
        except applogin.AppLoginError as exc:
            self.queue.put(("site_open_failed", ("other", str(exc))))
            return
        self.queue.put(("site_code", (site, code)))

    # -------------------------------------------------------------- connexion

    @Slot(str, bool, bool)
    def connectToken(self, token: str, remember: bool, auto_connect: bool) -> None:  # noqa: N802
        self.prefs["remember_token"] = bool(remember)
        self.prefs["auto_connect"] = bool(auto_connect and remember)
        self.save_prefs()
        if not remember:
            prefs_store.delete_secret("api_token")
        self._connect(token.strip())

    @Slot(result=bool)
    def connectSaved(self) -> bool:  # noqa: N802
        token = prefs_store.load_secret("api_token") if self.prefs.get("remember_token") else ""
        if not token:
            return False
        self._connect(token)
        return True

    @Slot(str)
    def setSite(self, site: str) -> None:  # noqa: N802
        try:
            cleaned = core.validate_base_url(site)
        except SystemExit as exc:
            self.toast(str(exc), "error")
            return
        self.prefs["site"] = cleaned
        self.save_prefs()
        self.win.site_base = cleaned
        self.win.site_load(cleaned + "/")
        self.emit("site_changed", site=cleaned)

    def _connect(self, token: str) -> None:
        if self.connecting or self.connected or self.scanning or self.publishing:
            return
        if not token:
            self.emit("connect_failed", message="Collez votre jeton API (Paramètres › Accès, portée « Publier des torrents »).")
            return
        try:
            site = core.validate_base_url(self._site())
        except SystemExit as exc:
            self.emit("connect_failed", message=str(exc))
            return
        self.connecting = True
        self.emit("connecting")
        threading.Thread(target=self._connect_worker, args=(site, token), daemon=True).start()

    def _connect_worker(self, site: str, token: str) -> None:
        config = core.Config(**{**self.config.__dict__})
        config.base_url = site
        config.token = token
        try:
            catalog = core.fetch_catalog(config)
        except SystemExit as exc:
            self.queue.put(("connect_failed", str(exc)))
            return
        except Exception as exc:  # noqa: BLE001
            self.queue.put(("connect_failed", f"Erreur inattendue : {exc.__class__.__name__}"))
            return
        account = core.fetch_account(config)
        self.queue.put(("connected", (site, token, catalog, account)))

    def _on_connected(self, site: str, token: str, catalog: core.Catalog, account: core.AccountStatus) -> None:
        self.connecting = False
        self.account = account
        self.upload_blocked = account.blocking_reason()
        self.config.base_url = site
        self.config.token = token
        self.catalog = catalog
        self.connected = True
        self.username = account.username
        if self.upload_blocked and account.reason == "nouveau_membre":
            wait = core.format_wait(account.wait_seconds)
            status = f"Publication possible dans {wait}." if wait else "Publication pas encore ouverte."
        elif self.upload_blocked:
            status = "Publication impossible."
        else:
            status = f"{len(catalog.categories)} catégorie(s) disponibles."
        try:
            if self.prefs.get("remember_token"):
                prefs_store.store_secret("api_token", token)
            else:
                prefs_store.delete_secret("api_token")
        except (OSError, ValueError) as exc:
            self.log(f"Jeton non mémorisé : {exc.__class__.__name__}", "warn")
        self.save_prefs()
        who = f" ({self.username})" if self.username else ""
        self.log(f"Connecté à {site}{who}{' — ' + account.role_label if account.role_label else ''}.", "ok")
        self.site_open_tried = False
        self._open_site_session()
        self.emit(
            "connected", site=site, username=self.username, role=account.role_label, status=status,
            blocked=self.upload_blocked or "", categories=self._category_choices(),
            can_create_with_announce=bool(account.announce_urls),
        )
        if self.upload_blocked:
            self.log("⚠ " + self.upload_blocked.replace("\n", " "), "warn")
        if self.order and self.folder:
            self.log("Nouvelle analyse avec les catégories et attributs du site…")
            self._start_scan(self.scan_options)
        self._refresh()

    @Slot()
    def disconnect(self) -> None:
        if self.publishing or self.scanning:
            self.toast("Attendez la fin de l'opération en cours.", "warn")
            return
        self.connected = False
        self.username = ""
        self.upload_blocked = None
        self.account = None
        self.config.token = ""
        self.catalog = core.Catalog.offline_catalog()
        self.site_open_tried = False
        # Le site intégré se déconnecte avec le logiciel : sa session privée
        # est simplement oubliée (aucun cookie n'est lu, ils sont effacés).
        self.win.site_forget_session()
        self.log("Déconnecté. Le jeton a été effacé de la mémoire de la fenêtre.")
        self.emit("disconnected", categories=self._category_choices())
        self._refresh()

    @Slot()
    def forgetToken(self) -> None:  # noqa: N802
        prefs_store.delete_secret("api_token")
        self.prefs["remember_token"] = False
        self.prefs["auto_connect"] = False
        self.save_prefs()
        self.toast("Jeton oublié sur cet ordinateur.", "ok")
        self.emit("token_forgotten")

    # --------------------------------------------------------------- fichiers

    @Slot(int, str)
    def listDirectory(self, request_id: int, path: str) -> None:  # noqa: N802
        if not self.directory_slots.acquire(blocking=False):
            self.emit("directory_result", request_id=request_id, data=self._directory_error(path))
            return
        show_hidden = bool(self.prefs.get("show_hidden"))

        def worker() -> None:
            try:
                if outils.is_remote(path):
                    data = self.seedbox.list_directory(path, show_hidden)
                else:
                    data = system.list_directory(path or str(Path.home()), show_hidden)
            except Exception:
                data = self._directory_error(path)
            finally:
                self.directory_slots.release()
            self.queue.put(("directory_result", (request_id, data)))

        threading.Thread(target=worker, daemon=True).start()

    @staticmethod
    def _directory_error(path: str) -> dict:
        return {"path": path, "entries": [], "crumbs": [], "parent": None,
                "torrents": 0, "error": "Lecture du dossier indisponible. Réessayez."}

    @Slot(int, str, str, bool)
    def previewContent(self, request_id: int, source: str, method: str, each: bool) -> None:  # noqa: N802
        if not self.directory_slots.acquire(blocking=False):
            self.emit("content_result", request_id=request_id, data={"error": "Attendez la fin des lectures en cours."})
            return
        def worker():
            try:
                data = outils.creation_inventory(source, method, each, self.seedbox)
            except (OSError, ValueError, EOFError, creator.CreateError) as exc:
                data = {"error": str(exc)}
            except Exception as exc:
                data = {"error": f"Lecture impossible ({type(exc).__name__})."}
            finally:
                self.directory_slots.release()
            self.queue.put(("content_result", (request_id, data)))
        threading.Thread(target=worker, daemon=True).start()

    @Slot(int, result=str)
    def torrentContent(self, item_id: int) -> str:  # noqa: N802
        item = self.items.get(item_id)
        if item is None or item.meta is None:
            return json.dumps({"error": "Torrent introuvable."})
        meta = item.meta
        entries = [{"path": "/".join(parts) if meta.multi_file else meta.root_name, "size": size,
                    "padding": index in meta.padding_indexes}
                   for index, (parts, size) in enumerate(meta.files)]
        return json.dumps({"name": meta.root_name, "entries": entries, "count": len(entries), "size": meta.size, "torrents": 1}, ensure_ascii=False)

    @Slot(result=str)
    def places(self) -> str:
        return json.dumps([place.as_dict() for place in system.places()], ensure_ascii=False)

    def _pick_path(self, kind: str, title: str, start: str = "", filters: str = "") -> str:
        host = getattr(self.win, "webview2", None)
        if host and not host.fallback:
            return host.pick_path(kind, title, start or str(Path.home()), filters)
        if kind == "folder":
            return QFileDialog.getExistingDirectory(self.win, title, start or str(Path.home())) or ""
        picker = QFileDialog.getSaveFileName if kind == "save" else QFileDialog.getOpenFileName
        return picker(self.win, title, start or str(Path.home()), filters or "Tous les fichiers (*)")[0] or ""

    @Slot(str, str, result=str)
    def pickFolder(self, title: str, start: str) -> str:  # noqa: N802
        return self._pick_path("folder", title, start)

    @Slot(str, str, result=str)
    def pickFile(self, title: str, filters: str) -> str:  # noqa: N802
        return self._pick_path("open", title, filters=filters)

    @Slot(str)
    def openInSystem(self, path: str) -> None:  # noqa: N802
        if not system.open_in_file_manager(path):
            self.toast("Impossible d'ouvrir l'explorateur du système.", "warn")

    @Slot(str)
    def openUrl(self, url: str) -> None:  # noqa: N802
        if url.startswith("https://"):
            QDesktopServices.openUrl(QUrl(url))

    # ------------------------------------------------------------ outils avancés

    def _seedbox_state(self) -> dict:
        saved = self.prefs.get("seedbox") if isinstance(self.prefs.get("seedbox"), dict) else {}
        # La lecture SFTP peut garder le verrou réseau plusieurs secondes.
        session = self.seedbox.session
        connected = bool(session and session.transport.is_active())
        return {
            "connected": connected,
            "label": self.seedbox.label(),
            "home": (outils.PREFIX + session.home) if connected else "",
            "host": saved.get("host", ""), "port": int(saved.get("port") or 22), "user": saved.get("user", ""),
            "fingerprint": saved.get("fingerprint", ""), "remember": bool(saved.get("remember")),
            "auto_connect": bool(saved.get("auto_connect", saved.get("remember"))),
            "has_password": bool(saved.get("remember")) and bool(prefs_store.load_secret("seedbox_password")),
        }

    CLIENT_ROLES = ("send", "create")

    def _migrate_client_prefs(self) -> None:
        """Ancien profil unique `client` -> deux rôles `client_send` / `client_create`."""
        old = self.prefs.get("client")
        if isinstance(old, dict) and old.get("type"):
            for role in self.CLIENT_ROLES:
                key = f"client_{role}"
                if not isinstance(self.prefs.get(key), dict) or not self.prefs[key].get("type"):
                    self.prefs[key] = {k: old.get(k) for k in ("type", "address", "username", "remember")}
            self.prefs.pop("client", None)
            legacy = prefs_store.load_secret("client_password")
            if legacy:
                for role in self.CLIENT_ROLES:
                    if not prefs_store.load_secret(f"client_password_{role}"):
                        try:
                            prefs_store.store_secret(f"client_password_{role}", legacy)
                        except OSError:
                            pass
                prefs_store.delete_secret("client_password")
            self.save_prefs()

    def _client_state(self, role: str = "send") -> dict:
        if role not in self.CLIENT_ROLES:
            role = "send"
        saved = self.prefs.get(f"client_{role}")
        saved = saved if isinstance(saved, dict) else {}
        return {
            "role": role,
            "type": saved.get("type", ""), "address": saved.get("address", ""), "username": saved.get("username", ""),
            "folder": "", "remember": bool(saved.get("remember")),
            "has_password": bool(saved.get("remember")) and bool(prefs_store.load_secret(f"client_password_{role}")),
            "types": outils.CLIENT_TYPES,
        }

    def _busy(self) -> bool:
        if self.scanning or self.publishing or self.creating or self.tool_busy:
            self.toast(f"Une opération est déjà en cours (scanning={self.scanning}, publishing={self.publishing}, creating={self.creating}, tool={self.tool_busy!r}) : attendez sa fin.", "warn")
            self.log(f"_busy() -> True (scanning={self.scanning} publishing={self.publishing} creating={self.creating} tool={self.tool_busy!r})", "warn")
            return True
        return False

    @Slot(str, str, result=bool)
    def renameLocalMedia(self, start: str, tmdb_key: str) -> bool:  # noqa: N802
        if self._busy():
            return False
        if sys.platform != "win32":
            self.toast("Le renommage n'est disponible que sous Windows.", "warn")
            return False
        try:
            import veldra_rename as renamer
        except ImportError as exc:
            self.toast(f"Renommage indisponible : {exc}", "warn")
            return False
        folder = self._pick_path("folder", "Dossier des médias à renommer", start)
        if not folder:
            return False
        # Sans ce filet, la moindre erreur refermait la fenêtre sans un mot et
        # le renommage passait pour un bouton mort.
        try:
            root = renamer.resolved(Path(folder))
            key = tmdb_key.strip()
            if not key and self.prefs.get("remember_tmdb"):
                key = prefs_store.load_secret("tmdb_key") or ""
            if not key:
                key = core.tmdb.load_key(base_dir())
        except Exception as exc:
            self.toast(f"Dossier illisible : {exc.__class__.__name__} — {exc}", "warn")
            return False
        self.rename_tmdb_key = key
        self.emit("rename_event", event={"type":"tmdb_status","text":"TMDB : clé disponible" if key else "TMDB : aucune clé disponible"})
        self.rename_root = root
        self.rename_entries = {}
        saved_sources = self.prefs.get("rename_sources", {})
        saved_sources = dict(saved_sources) if isinstance(saved_sources, dict) else {}
        self.rename_cancel = threading.Event()
        self.rename_phase = "working"
        self.tool_busy = "rename"
        self._refresh()

        def analyze() -> None:
            try:
                client = core.tmdb.TmdbClient(key, self.config.tmdb_language) if key else None
                paths = sorted(p for p in root.iterdir() if p.suffix.lower() in renamer.VIDEO | renamer.BOOKS | renamer.COMICS | renamer.AUDIO)
                if not paths:
                    self.queue.put(("rename_event", {"type": "empty", "text":
                        "Aucun média directement dans « " + root.name + " ». Seuls les fichiers du dossier choisi "
                        "sont examinés, pas ceux de ses sous-dossiers : choisissez le dossier qui contient les vidéos."}))
                for index, path in enumerate(paths):
                    if self.rename_cancel.is_set():
                        break
                    try:
                        before = renamer.snapshot(renamer.ordinary(path))
                    except (ValueError, OSError):
                        continue
                    fields, note = renamer.describe(path, lambda p: outils.media_report(base_dir(), str(p)), client, saved_sources.get(renamer.source_identity(path, before), ""))
                    item_id = str(index)
                    self.rename_entries[item_id] = (path, before)
                    self.queue.put(("rename_event", {"type": "row", "row": {"id": item_id, "original": path.name, "extension": path.suffix, "fields": fields, "proposed": renamer.propose(fields,path.suffix), "note": note}, "done": index + 1, "total": len(paths)}))
                self.queue.put(("rename_event", {"type": "ready"}))
            except Exception as exc:
                self.queue.put(("rename_event", {"type": "error", "text": str(exc)}))

        threading.Thread(target=analyze, daemon=True).start()
        return True

    @Slot(str, str, result=bool)
    def renameRememberSource(self, item_id: str, source: str) -> bool:  # noqa: N802
        if self.tool_busy != "rename" or self.rename_phase != "ready":
            return False
        import veldra_rename as renamer
        if item_id not in self.rename_entries or not renamer.normalize_source(source):
            return False
        path, before = self.rename_entries[item_id]
        try:
            if path.suffix.lower() not in renamer.VIDEO or renamer.snapshot(renamer.ordinary(path)) != before:
                return False
            previous = self.prefs.get("rename_sources", {})
            saved = dict(previous) if isinstance(previous, dict) else {}
            key = renamer.source_identity(path, before)
            saved.pop(key, None)
            saved[key] = renamer.normalize_source(source)
            self.prefs["rename_sources"] = dict(list(saved.items())[-5000:])
            prefs_store.save_preferences(self.prefs)
            return True
        except (OSError, ValueError):
            return False

    @Slot(str, str, str, str, result=bool)
    def renameSearch(self, item_id: str, title: str, kind: str, key: str) -> bool:  # noqa: N802
        if self.tool_busy != "rename" or self.rename_phase != "ready" or kind not in ("movie","tv"):
            return False
        if item_id not in self.rename_entries or not title.strip() or len(title)>255:
            return False
        import veldra_rename as renamer
        key=key.strip() or self.rename_tmdb_key
        if not key:
            self.emit("rename_event", event={"type":"tmdb_results","id":item_id,"error":"Renseignez votre clé TMDB."})
            return True
        self.rename_tmdb_key=key
        self.rename_phase="searching"

        def search() -> None:
            try:
                client=core.tmdb.TmdbClient(key,self.config.tmdb_language)
                results=renamer.tmdb_candidates(client,title.strip(),kind)
                self.queue.put(("rename_event",{"type":"tmdb_results","id":item_id,"results":results}))
            except core.tmdb.TmdbError as exc:
                self.queue.put(("rename_event",{"type":"tmdb_results","id":item_id,"error":str(exc)}))

        threading.Thread(target=search,daemon=True).start()
        return True

    @Slot(str, result=bool)
    def renameReply(self, answer: str) -> bool:  # noqa: N802
        if self.tool_busy != "rename" or self.rename_phase != "ready":
            return False
        import veldra_rename as renamer
        try:
            edits = json.loads(answer)
        except ValueError:
            return False
        self.rename_phase = "applying"

        def apply() -> None:
            try:
                count = renamer.apply_plan(self.rename_root, self.rename_entries, edits)
                self.queue.put(("rename_event", {"type": "complete", "text": f"{count} fichier(s) renommé(s)."}))
                self.queue.put(("rename_done", 0))
            except (OSError, ValueError) as exc:
                self.queue.put(("rename_event", {"type": "error", "text": str(exc)}))

        threading.Thread(target=apply, daemon=True).start()
        return True

    @Slot()
    def renameAbort(self) -> None:  # noqa: N802
        if self.tool_busy == "rename" and self.rename_phase != "applying":
            self.rename_cancel.set()
            self.rename_phase = "cancelled"
            # Toujours rendre la main : fermer la fenêtre pendant l'analyse
            # laissait l'application occupée, et tout outil ouvert ensuite se
            # refermait aussitôt sur « une opération est déjà en cours ».
            self.queue.put(("rename_done", 0))

    @Slot()
    def seedboxConnectSaved(self) -> None:  # noqa: N802
        saved = self._seedbox_state()
        if self.win.self_test or saved["connected"] or not all(
            saved[key] for key in ("auto_connect", "has_password", "host", "user", "fingerprint")
        ):
            return
        self.seedboxConnect(json.dumps({**saved, "automatic": True}))

    @Slot(str)
    def seedboxConnect(self, options_json: str) -> None:  # noqa: N802
        if self.seedbox_connecting:
            return
        try:
            o = json.loads(options_json)
            port = int(o.get("port") or 22)
        except (ValueError, TypeError):
            self.emit("seedbox", state="error", message="Port invalide.")
            return
        saved = self._seedbox_state()
        password = str(o.get("password") or "")
        if not password and saved["has_password"] and o.get("host") == saved["host"] and o.get("user") == saved["user"]:
            password = prefs_store.load_secret("seedbox_password")
        values = {"host": str(o.get("host") or "").strip(), "port": port, "user": str(o.get("user") or "").strip(),
                  "fingerprint": str(o.get("fingerprint") or "").strip(), "remember": bool(o.get("remember"))}
        values["auto_connect"] = values["remember"] and bool(o.get("auto_connect"))
        values["automatic"] = bool(o.get("automatic"))
        if values["automatic"] and (not password or not values["fingerprint"]):
            return
        self.seedbox_connecting = True
        self.emit("seedbox", state="connecting")
        threading.Thread(target=self._seedbox_worker, args=(values, password), daemon=True).start()

    def _seedbox_worker(self, values: dict, password: str) -> None:
        try:
            self.seedbox.connect(values["host"], values["port"], values["user"], password, values["fingerprint"])
        except sftp.FingerprintRequired as exc:
            self.queue.put(("seedbox_fingerprint", (values, exc.fingerprint)))
            return
        except (sftp.SftpError, OSError, ValueError) as exc:
            self.queue.put(("seedbox_failed", (str(exc), values["automatic"])))
            return
        self.queue.put(("seedbox_connected", (values, password)))

    @Slot()
    def seedboxDisconnect(self) -> None:  # noqa: N802
        if self.scanning or self.tool_busy:
            self.toast("Attendez la fin de l'opération en cours.", "warn")
            return
        self.seedbox.close()
        self.log("Seedbox déconnectée.")
        self.emit("seedbox", state="disconnected", seedbox=self._seedbox_state())

    @Slot()
    def seedboxForget(self) -> None:  # noqa: N802
        self.prefs.pop("seedbox", None)
        prefs_store.delete_secret("seedbox_password")
        self.save_prefs()
        self.emit("seedbox", state="forgotten", seedbox=self._seedbox_state())

    @Slot(str, str, result=str)
    def pickSave(self, title: str, suggested: str) -> str:  # noqa: N802
        return self._pick_path("save", title, suggested, "NFO (*.nfo);;Tous les fichiers (*)")

    @Slot(str)
    def clientSend(self, options_json: str) -> None:  # noqa: N802
        if self._busy():
            return
        try:
            o = json.loads(options_json)
        except ValueError:
            return
        ids = [int(i) for i in o.get("ids") or [] if int(i) in self.items]
        items = [(i, self.items[i]) for i in ids if self.items[i].meta is not None and not self.items[i].invalid_format]
        if not items:
            self.emit("alert", title="Rien à envoyer", message="Aucun torrent lisible dans la sélection.")
            return
        role = str(o.get("role") or "send")
        profile, folder = self._prepare_client(o, role)
        if profile is None:
            return
        automatic = o.get("automatic", True) is not False
        if not automatic and not folder:
            self.emit("alert", title="Dossier des données", message="Choisissez un dossier pour l'envoi manuel.")
            return
        self.tool_busy = "client"
        self._refresh()
        name = outils.CLIENT_TYPES.get(str(profile["type"]), "client")
        self.log(f"Envoi de {len(items)} torrent(s) à {name} ({folder or 'dossiers automatiques'})…")
        self.emit("tool_started", tool="client", count=len(items))
        threading.Thread(target=self._client_worker, args=(items, profile, folder, name), daemon=True).start()

    def _prepare_client(self, o: dict, role: str) -> tuple[Optional[dict], str]:
        """Valide et mémorise un profil client pour un rôle ; renvoie (profil, dossier) ou (None, "")."""
        if role not in self.CLIENT_ROLES:
            role = "send"
        password = str(o.get("password") or "")
        saved = self._client_state(role)
        if not password and saved["has_password"] and o.get("address") == saved["address"]:
            password = prefs_store.load_secret(f"client_password_{role}")
        profile = {"type": o.get("type"), "address": str(o.get("address") or "").strip(),
                   "username": str(o.get("username") or "").strip(), "password": password}
        automatic = o.get("automatic", True) is not False
        folder = "" if automatic else outils.client_folder(str(o.get("folder") or ""), profile)
        try:
            outils.check_client_profile(profile)
        except ValueError as exc:
            self.emit("alert", title="Client BitTorrent", message=str(exc))
            return None, ""
        if o.get("remember"):
            self.prefs[f"client_{role}"] = {"type": profile["type"], "address": profile["address"],
                                            "username": profile["username"], "remember": True}
            try:
                if password:
                    prefs_store.store_secret(f"client_password_{role}", password)
            except OSError as exc:
                self.log(f"Mot de passe du client non mémorisé : {exc.__class__.__name__}", "warn")
        else:
            self.prefs[f"client_{role}"] = {"type": profile["type"], "address": profile["address"],
                                            "username": profile["username"]}
            prefs_store.delete_secret(f"client_password_{role}")
        self.save_prefs()
        self.emit("client_state", role=role, client=self._client_state(role))
        return profile, folder

    @Slot(str, str)
    def clientSave(self, role_json: str, options_json: str) -> None:  # noqa: N802
        """Enregistre un profil client (Paramètres) sans rien envoyer."""
        if self._busy():
            return
        try:
            role = json.loads(role_json)
            o = json.loads(options_json)
        except ValueError:
            return
        o = {**o, "automatic": True}
        profile, _ = self._prepare_client(o, str(role))
        if profile is None:
            return
        self.toast(f"Connexion {outils.CLIENT_TYPES.get(str(profile['type']), 'client')} enregistrée.", "ok")

    def _client_worker(self, items: list, profile: dict, folder: str, name: str) -> None:
        done = 0
        reason = ""
        for index, (item_id, item) in enumerate(items, start=1):
            self.queue.put(("tool_progress", ("client", index, len(items), item.path.name)))
            try:
                destination = folder
                if not destination:
                    detected = outils.resolve_client_folder(item.meta, self._client_candidates(item), self.seedbox)
                    if not detected:
                        raise ValueError("dossier automatique introuvable : vérifiez les données ou choisissez un dossier manuel")
                    destination = outils.client_folder(detected, profile)
                status = outils.send_to_client(base_dir(), item, profile, destination)
                done += 1
                self.queue.put(("log", (f"  {item.path.name} : {status}", "ok")))
            except (ValueError, OSError) as exc:
                reason = str(exc)
                self.queue.put(("log", (f"  {item.path.name} : {exc} — envoi arrêté, vérifiez le client.", "error")))
                break
        summary = f"{name} : {done}/{len(items)} torrent(s) ajouté(s)."
        if reason:
            summary += f" {reason}"
        self.queue.put(("tool_done", ("client", summary, done == len(items))))

    @Slot(str)
    def clientForget(self, role: str = "send") -> None:  # noqa: N802
        if role not in self.CLIENT_ROLES:
            role = "send"
        self.prefs.pop(f"client_{role}", None)
        prefs_store.delete_secret(f"client_password_{role}")
        self.save_prefs()
        self.emit("client_state", role=role, client=self._client_state(role))

    @Slot(str)
    def nfoCreate(self, options_json: str) -> None:  # noqa: N802
        if self._busy():
            return
        try:
            o = json.loads(options_json)
        except ValueError:
            return
        source = str(o.get("source") or "").strip()
        target = str(o.get("target") or "").strip()
        remote_target = outils.remote_path(target)
        if not source or not target or (remote_target is None and not Path(target).is_absolute()):
            self.emit("alert", title="NFO", message="Choisissez la vidéo et un emplacement complet pour le NFO.")
            return
        if (outils.is_remote(source) or remote_target is not None) and not self.seedbox.connected:
            self.emit("alert", title="Seedbox déconnectée", message="Reconnectez la seedbox pour accéder à la vidéo ou à la destination.")
            return
        if not outils.is_remote(source) and not Path(source).is_file():
            self.emit("alert", title="Vidéo introuvable", message=source)
            return
        self.tool_busy = "nfo"
        self._refresh()
        self.emit("tool_started", tool="nfo", count=1)
        self.log(f"Analyse technique de {source.rsplit('/', 1)[-1]} (FFmpeg)…")
        threading.Thread(target=self._nfo_worker, args=(source, target), daemon=True).start()

    def _nfo_worker(self, source: str, target: str) -> None:
        try:
            report = outils.media_report(base_dir(), source, self.seedbox)
            data = str(report["description"]).encode("utf-8")
            if len(data) > core.MAX_NFO_BYTES:
                raise ValueError("Le rapport dépasse la taille maximale d’un NFO.")
            remote_target = outils.remote_path(target)
            if remote_target is not None:
                target = self.seedbox.save_nfo(remote_target, data)
            else:
                Path(target).write_bytes(data)
            self.queue.put(("tool_done", ("nfo", f"NFO enregistré : {target}", True)))
        except (ValueError, OSError, EOFError) as exc:
            self.queue.put(("tool_done", ("nfo", f"NFO non créé : {exc}", False)))

    def _remote_create(self, options: dict, announce: str) -> None:
        source = outils.remote_path(str(options.get("source") or "")) or ""
        destination = outils.remote_path(str(options.get("output") or "")) or ""
        method = str(options.get("method") or "seedbox")
        if not self.seedbox.connected:
            self.emit("alert", title="Seedbox déconnectée", message="Reconnectez la seedbox pour créer ce torrent.")
            return
        if not source or not destination:
            self.emit("alert", title="Création sur la seedbox",
                      message="Le contenu et le dossier des .torrent doivent être sur la seedbox.")
            return
        profile = {}
        if method in {"rutorrent", "qbittorrent"}:
            saved = self._client_state("create")
            if saved["type"] != method or not saved["has_password"]:
                self.emit("alert", title="Connexion au client BitTorrent",
                          message="Mémorisez d'abord la connexion au client choisi dans Paramètres → Clients BitTorrent (rôle « Création »).")
                return
            profile = {"type": method, "address": saved["address"], "username": saved["username"],
                       "password": prefs_store.load_secret("client_password_create"),
                       "source_path": str(options.get("client_source") or "").strip()}

        library_root = None
        if method == "audiobooks" or options.get("audiobooks"):
            try:
                sources = self.seedbox.audiobook_subfolders(source, cancel=self.create_cancel.is_set)
            except Exception as exc:
                self.emit("alert", title="Livres audio", message=str(exc))
                return
            library_root = source
        elif method == "series" or options.get("each"):
            try:
                sources = self.seedbox.series_subfolders(source, cancel=self.create_cancel.is_set)
            except Exception as exc:
                self.emit("alert", title="Séries / Saisons", message=str(exc))
                return
            library_root = source
        else:
            sources = [source]

        self.create_cancel.clear()
        self.creating = True
        self.tool_busy = "create"
        self._refresh()
        self.emit("create_started", count=len(sources))
        threading.Thread(target=self._remote_create_worker,
                         args=(method, sources, destination, announce, profile, library_root), daemon=True).start()

    def _remote_create_worker(self, method: str, sources: list[str], destination: str, announce: str,
                              profile: dict, library_root: Optional[str] = None) -> None:
        import posixpath
        import tempfile
        made, errors = [], []
        cancelled = False
        try:
            for index, src in enumerate(sources, start=1):
                core.seed.check_cancel(self.create_cancel.is_set)
                name = posixpath.basename(src)
                size = self.seedbox.creation_source_size(src)
                pack = size is None or library_root is not None
                if method == "qbittorrent":
                    self.queue.put(("create_progress", (index, len(sources), name + " (calcul par qBittorrent)", 0, 0)))
                    client = core.seed.QBittorrent(profile["address"], profile["username"], profile["password"])
                    if profile.get("source_path"):
                        rel = posixpath.relpath(src, library_root) if library_root else ""
                        qb_source = posixpath.join(profile["source_path"], rel) if rel and rel != "." else profile["source_path"]
                    else:
                        qb_source = src
                    data = client.create_torrent(qb_source, announce, cancel=self.create_cancel.is_set)
                    core.seed.check_cancel(self.create_cancel.is_set)
                    with tempfile.TemporaryDirectory() as folder:
                        candidate = Path(folder) / "result.torrent"
                        candidate.write_bytes(data)
                        meta = core.read_torrent(candidate)
                        if not meta.private or announce not in meta.announce_urls:
                            raise ValueError("Le torrent renvoyé par qBittorrent ne correspond pas à la demande.")
                    if library_root:
                        rel = posixpath.relpath(src, library_root)
                        rel_parts = [p for p in rel.split("/") if p and p != "."]
                        raw_meta = core.bdecode(data)
                        raw_info = raw_meta.get(b"info") or raw_meta.get("info")
                        if isinstance(raw_info, dict):
                            raw_info[b"name"] = posixpath.basename(library_root).encode("utf-8")
                            if b"files" in raw_info:
                                for f in raw_info[b"files"]:
                                    existing = [p.decode("utf-8") if isinstance(p, bytes) else str(p) for p in f.get(b"path", [])]
                                    f[b"path"] = [p.encode("utf-8") for p in rel_parts + existing]
                            elif b"length" in raw_info:
                                length = raw_info.pop(b"length")
                                raw_info[b"files"] = [{b"length": length, b"path": [p.encode("utf-8") for p in rel_parts + [name]]}]
                            data = core.bencode(raw_meta)
                        digest_str = hashlib.sha256(rel.encode()).hexdigest()[:16]
                        out_name = f"{name[:50]}-{digest_str}"
                    else:
                        out_name = name
                    target = self.seedbox.save_torrent(destination, out_name, data)
                elif method == "rutorrent":
                    self.queue.put(("create_progress", (index, len(sources), name + " (calcul sur la seedbox par ruTorrent)", 0, 0)))
                    data = outils.create_with_rutorrent(
                        {**profile, "address": profile["address"]}, outils.client_folder(outils.PREFIX + src, profile),
                        announce, lambda: None, expected_size=size, cancel=self.create_cancel.is_set)
                    core.seed.check_cancel(self.create_cancel.is_set)
                    target = self.seedbox.save_torrent(destination, name, data)
                else:
                    last = [0.0]

                    def progress(done: int, total: int, idx=index, n=name) -> None:
                        now = time.monotonic()
                        if now - last[0] > 0.2 or done == total:
                            last[0] = now
                            self.queue.put(("create_progress", (idx, len(sources), n, done, total)))
                    target = self.seedbox.create_torrent(src, destination, announce, pack, progress, self.create_cancel.is_set, library_root=library_root)
                made.append(posixpath.basename(target))
                # Mémoire : dossier source distant (préfixe seedbox://) pour le scan.
                try:
                    with self.seedbox.lock:
                        session = self.seedbox.require()
                        data = session.read_bounded(target.rsplit("/", 1)[0], (target.rsplit("/", 1)[-1],), 8 * 1024 * 1024)
                    info_hash = core.torrent_info_hash(data).lower()
                    origin = outils.PREFIX + (str(library_root) if library_root else posixpath.dirname(src))
                    known = self.config.create_origins.setdefault(info_hash, [])
                    if origin not in known:
                        known.append(origin)
                        self.save_prefs()
                except (ValueError, OSError, EOFError):
                    pass
        except core.seed.ScanCancelled:
            cancelled = True
        except (ValueError, OSError, EOFError) as exc:
            errors.append(f"{name} : {exc}")
        except Exception as exc:  # always release the creation state
            errors.append(f"{name} : erreur de création ({type(exc).__name__})")
        parent_dir = outils.PREFIX + (library_root or (posixpath.dirname(sources[0]) if sources else ""))
        self.queue.put(("remote_create_done", (made, errors, outils.PREFIX + destination, parent_dir, cancelled)))

    # ---------------------------------------------------------------- analyse

    @Slot(str)
    def startScan(self, options_json: str) -> None:  # noqa: N802
        try:
            options = json.loads(options_json)
        except ValueError:
            return
        self._start_scan(options)

    def _start_scan(self, options: dict) -> None:
        if self._busy():
            return
        folder_text = str(options.get("folder") or "").strip()
        remote_folder = outils.remote_path(folder_text)
        data_text = str(options.get("data_dir") or "").strip()
        remote_data = outils.remote_path(data_text)
        if (remote_folder or remote_data) and not self.seedbox.connected:
            self.emit("alert", title="Seedbox déconnectée",
                      message="Connectez la seedbox depuis l'explorateur (à droite, « Seedbox ») puis relancez l'analyse.")
            return
        folder = Path(folder_text) if not remote_folder else None
        if folder is not None and (not folder_text or not folder.is_dir()):
            self.emit("alert", title="Dossier introuvable", message="Choisissez le dossier qui contient vos .torrent.")
            return
        csv_text = str(options.get("csv") or "").strip()
        overrides: dict = {}
        if csv_text:
            try:
                overrides = core.load_csv_overrides(Path(csv_text))
            except (SystemExit, OSError, UnicodeDecodeError) as exc:
                self.emit("alert", title="CSV illisible", message=str(exc))
                return
        if data_text and not remote_data and not Path(data_text).is_dir():
            self.emit("alert", title="Dossier des données introuvable", message=data_text)
            return
        seed_config = core.Config(**{**self.config.__dict__})
        seed_config.data_dir = None if remote_data else data_text or None
        seed_config.seed_check = str(options.get("seed_mode") or "rapide")
        try:
            seeding = core.seed_settings(seed_config)
        except core.seed.SeedError as exc:
            self.emit("alert", title="Vérification du seed", message=str(exc))
            return
        self.scan_cancel.clear()
        seeding.cancel = self.scan_cancel.is_set
        if remote_data:
            seeding.remote_verify = self.seedbox.verifier(remote_data, self.scan_cancel.is_set)
        # .nfo et cover du pack sur la seedbox : téléchargés à la demande pendant l'analyse.
        remote_src = remote_data or any(outils.is_remote(o) for o in self.config.create_origins.values() for o in o)
        self.config.remote_nfo_fetcher = self._fetch_remote_nfo if remote_src else None
        self.config.remote_cover_fetcher = self._fetch_remote_cover if remote_src else None
        self.config.remote_pack_resolver = self._resolve_remote_pack if remote_src else None
        mode = str(options.get("tmdb_mode") or DEFAULT_TMDB_MODE)
        self.config.tmdb_mode = mode if mode in core.tmdb.MODE_LABELS else DEFAULT_TMDB_MODE
        tmdb_client = None
        if self.config.tmdb_mode == "own":
            key = str(options.get("tmdb_key") or "").strip()
            remember = bool(options.get("tmdb_remember"))
            if not key and self.prefs.get("remember_tmdb"):
                key = prefs_store.load_secret("tmdb_key")
            if not key:
                self.emit("alert", title="Clé TMDB manquante", message="Collez votre clé TMDB, ou choisissez un autre mode.")
                return
            try:
                core.tmdb.forget_key(base_dir())
                if remember:
                    prefs_store.store_secret("tmdb_key", key)
                elif options.get("tmdb_key"):
                    prefs_store.delete_secret("tmdb_key")
                self.prefs["remember_tmdb"] = remember
            except OSError as exc:
                self.log(f"Clé TMDB non mémorisée : {exc.__class__.__name__}", "warn")
            tmdb_client = core.tmdb.TmdbClient(key, self.config.tmdb_language)
        elif self.config.tmdb_mode == "site" and self.prefs.get("remember_tmdb"):
            key = prefs_store.load_secret("tmdb_key")
            if key:
                tmdb_client = core.tmdb.TmdbClient(key, self.config.tmdb_language)

        visibility = str(options.get("visibility") or "all")
        if visibility not in VISIBILITY_LABELS:
            visibility = "all"
        forced = str(options.get("category") or "") or None
        try:
            limit = max(0, int(options.get("limit") or 0))
        except (TypeError, ValueError):
            limit = 0
        recursive = options.get("recursive", True) is not False
        pack_kind = str(options.get("pack_kind") or "")
        pack_kind = pack_kind if pack_kind in PACK_KINDS and pack_kind else None
        if pack_kind == "Série complète":
            recursive = not bool(options.get("created_files"))
            forced = forced or "series"

        self._clear_stage()
        if remote_folder:
            self.stage = tempfile.TemporaryDirectory(prefix="veldra-seedbox-")
            folder = Path(self.stage.name)
        assert folder is not None
        self.scan_remote = remote_folder
        self.folder = folder
        self.seeding = seeding
        self.config.data_dir = None if remote_data else data_text or None
        self.scan_options = {**options, "tmdb_key": ""}
        self.prefs.update({
            "folder": folder_text, "data_dir": data_text, "pack_kind": pack_kind or "", "csv": csv_text, "seed_mode": seed_config.seed_check,
            "tmdb_mode": self.config.tmdb_mode, "visibility": visibility, "recursive": recursive, "limit": limit,
        })
        self.save_prefs()
        self.items.clear()
        self.order.clear()
        # Watchdog : un scan qui tourne depuis plus de 10 min sans émettre de
        # progression est un scan fantôme (worker mort sans finally) : on le tue.
        self.scanning = True
        self._scan_started_at = time.monotonic()
        self.tool_busy = ""  # un scan ne doit pas hériter d'un flag outil resté posé
        self._last_scan_progress = time.monotonic()
        self.emit("scan_started", folder=folder_text, data_dir=data_text, pack_kind=pack_kind or "")
        self.log(f"Analyse de {folder_text} …")
        self._refresh()
        threading.Thread(
            target=self._scan_worker,
            args=(folder, recursive, limit, forced, visibility, overrides, seeding, tmdb_client, remote_folder, pack_kind),
            daemon=True,
        ).start()

    def _display_path(self, path: Path) -> str:
        """Chemin réel d'un .torrent : sur la seedbox s'il y a été copié pour l'analyse."""
        if self.stage is not None and self.scan_remote and self.folder is not None:
            try:
                relative = path.relative_to(self.folder).as_posix()
            except ValueError:
                return str(path)
            return outils.PREFIX + self.scan_remote.rstrip("/") + "/" + relative
        return str(path)

    def _clear_stage(self) -> None:
        for nfo_stage in self._nfo_stages:
            try:
                nfo_stage.cleanup()
            except OSError:
                pass
        self._nfo_stages.clear()
        if self.stage is not None:
            core._DIR_LISTING_CACHE.clear()
            self.stage.cleanup()
            self.stage = None

    @Slot()
    @Slot()
    def forceResetBusy(self) -> None:  # noqa: N802
        """Débloque tous les flags d'opération (scan/create/publish/outil).

        Appelé par le JS si l'UI croit qu'une opération tourne encore (état
        désynchronisé après création d'un nouveau lot, par ex.)."""
        self.scanning = False
        self.creating = False
        self.publishing = False
        self.tool_busy = ""
        self.scan_cancel.clear()
        self.create_cancel.clear()
        self.log("État des opérations réinitialisé.", "ok")
        self._refresh()

    def scanCancel(self) -> None:  # noqa: N802
        if self.scanning:
            self.scan_cancel.set()
            self.log("Arrêt de l'analyse demandé…", "warn")

    _pack_dir_cache: dict = {}  # root_name (norm) -> chemin distant du pack
    _data_dir_index: Optional[dict] = None  # nom normalisé -> chemin distant, construit UNE fois par data_dir

    def _index_remote_data_dir(self, root: str) -> dict:
        """Indexe root sur 2 niveaux (auteur/pack) en UNE passe SFTP.
        Retourne {norm(nom dossier): chemin complet}."""
        import posixpath
        from veldra_sftp import valid_segment
        if self._data_dir_index is not None and getattr(self, "_data_dir_index_root", None) == root:
            return self._data_dir_index
        index: dict = {}
        session = self.seedbox.acquire()  # canal dédié (pool), pas le lock partagé

        def walk(folder: str, depth: int) -> None:
            if depth > 2:
                return
            try:
                entries = session.entries(folder)
            except (OSError, ValueError, EOFError):
                return
            for entry in entries:
                if not stat_mod.S_ISDIR(entry.st_mode) or not valid_segment(entry.filename):
                    continue
                sub = posixpath.join(folder, entry.filename)
                n = core.attrs.norm(entry.filename)
                if n:
                    index.setdefault(n, sub)
                    index[n + "|" + entry.filename] = sub  # clé exacte aussi
                if depth < 2:
                    walk(sub, depth + 1)

        walk(root, 0)
        self._data_dir_index = index
        self._data_dir_index_root = root
        return index

    def _resolve_remote_pack(self, meta) -> str:
        """Chemin distant du pack résolu (cache + index data_dir + origines), ou "" ."""
        import posixpath
        target_norm = core.attrs.norm(meta.root_name)
        cached = self._pack_dir_cache.get(target_norm)
        if cached:
            return cached
        # Cherche via l'index de data_dir (et son parent) comme pour le NFO.
        data_text = str(self.scan_options.get("data_dir") or "")
        remote_data = outils.remote_path(data_text)
        roots = [posixpath.normpath(remote_data)] if remote_data else []
        if remote_data:
            roots.append(posixpath.dirname(posixpath.normpath(remote_data).rstrip("/")) or "/")
        pref_data = str(self.prefs.get("data_dir") or "")
        pr = outils.remote_path(pref_data)
        if pr and pr not in roots:
            roots.append(posixpath.normpath(pr))
            roots.append(posixpath.dirname(posixpath.normpath(pr).rstrip("/")) or "/")
        for root in roots:
            try:
                index = self._index_remote_data_dir(root)
            except (OSError, ValueError, EOFError):
                continue
            if target_norm in index:
                self._pack_dir_cache[target_norm] = index[target_norm]
                return index[target_norm]
            best, best_len = "", 0
            for n, path in index.items():
                if "|" in n:
                    continue
                if n and n in target_norm and len(n) > best_len:
                    best, best_len = path, len(n)
            if best and best_len >= max(4, len(target_norm) // 3):
                self._pack_dir_cache[target_norm] = best
                return best
        return ""

    def _fetch_remote_cover(self, remote_path_str: str) -> Optional[Path]:
        """Télécharge la cover distante (sftp:/…/cover.jpg) en temp local."""
        import posixpath
        from veldra_sftp import valid_segment
        remote = outils.remote_path(remote_path_str)
        if not remote:
            return None
        folder, name = posixpath.split(remote)
        if not valid_segment(name):
            return None
        nfo_stage = tempfile.TemporaryDirectory(prefix="veldra-cover-")
        self._nfo_stages.append(nfo_stage)
        if len(self._nfo_stages) > 64:
            self._nfo_stages.pop(0).cleanup()
        session = self.seedbox.acquire()
        data = session.read_bounded(folder, (name,), core.MAX_COVER_BYTES)
        target = Path(nfo_stage.name) / name
        target.write_bytes(data)
        return target

    def _fetch_remote_nfo(self, meta, relative_parent: tuple[str, ...], origin_dirs) -> Optional[Path]:
        """Télécharge le .nfo du pack depuis la seedbox (data_dir ou origine sftp:)."""
        import posixpath
        from veldra_sftp import valid_segment
        bases: list[str] = []
        data_text = str(self.scan_options.get("data_dir") or "")
        remote_data = outils.remote_path(data_text)
        if remote_data:
            root = posixpath.normpath(remote_data)
            pack = posixpath.join(root, *relative_parent)
            bases.append(posixpath.join(pack, meta.root_name) if meta.multi_file else pack)
            bases.append(posixpath.join(root, meta.root_name) if meta.multi_file else root)
            # data_dir mémorisé peut viser un AUTEUR (…/Audiobooks/Fédor Dostoïevski)
            # alors que le pack est chez un autre : on ajoute le parent (…/Audiobooks)
            # et le data_dir enregistré dans les prefs comme racines de recherche.
            parent_root = posixpath.dirname(root.rstrip("/")) or "/"
            if parent_root not in bases:
                bases.append(parent_root)
                if meta.multi_file:
                    bases.append(posixpath.join(parent_root, meta.root_name))
            pref_data = str(self.prefs.get("data_dir") or "")
            pref_remote = outils.remote_path(pref_data)
            if pref_remote and pref_remote != remote_data:
                bases.append(posixpath.normpath(pref_remote))
                bases.append(posixpath.dirname(posixpath.normpath(pref_remote).rstrip("/")) or "/")
        for origin in origin_dirs:
            text = str(origin)
            remote = outils.remote_path(text)
            if remote:
                norm = posixpath.normpath(remote)
                # L'origine peut désigner le pack lui-même OU son parent (selon la
                # méthode de création) : on essaie les deux.
                bases.append(posixpath.join(norm, meta.root_name) if meta.multi_file else norm)
                if meta.multi_file:
                    bases.append(norm)
        # data_dir peut désigner la racine média (…/media/Audiobooks) avec le pack
        # dans un sous-dossier auteur : on descend de DEUX niveaux en comparant les
        # noms NORMALISÉS (le root_name est en nommage scène « A.B.C », le dossier
        # réel a des espaces/tirets « A B - C » : norm() enlève toute ponctuation).
        if remote_data:
            root = posixpath.normpath(remote_data)
            target_norm = core.attrs.norm(meta.root_name)
            cached_pack = self._pack_dir_cache.get(target_norm)
            if cached_pack:
                bases.insert(0, cached_pack)
            else:
                # Index de data_dir construit UNE SEULE FOIS (2 niveaux), puis
                # lookup en mémoire : plus de re-scan SFTP par torrent.
                try:
                    # Indexe data_dir ET son parent (les packs sont souvent 1 niveau
                    # plus bas, ex. …/Audiobooks/Auteur/Pack quand data_dir = …/Auteur).
                    index = self._index_remote_data_dir(root)
                    parent = posixpath.dirname(root.rstrip("/")) or "/"
                    if parent != root:
                        for n, p in self._index_remote_data_dir(parent).items():
                            index.setdefault(n, p)
                except (OSError, ValueError, EOFError):
                    index = {}
                # match exact d'abord, puis le plus long préfixe normalisé contenu
                if target_norm in index:
                    bases.insert(0, index[target_norm])
                    self._pack_dir_cache[target_norm] = index[target_norm]
                else:
                    best, best_len = "", 0
                    for n, path in index.items():
                        if "|" in n:
                            continue
                        if n and n in target_norm and len(n) > best_len:
                            best, best_len = path, len(n)
                    if best and best_len >= max(4, len(target_norm) // 3):
                        bases.insert(0, best)
                        self._pack_dir_cache[target_norm] = best
        # Répertoire temporaire dédié (PAS self.stage : il contient les .torrent
        # stagés quand on scanne un dossier distant).
        nfo_stage = tempfile.TemporaryDirectory(prefix="veldra-nfo-")
        self._nfo_stages.append(nfo_stage)
        if len(self._nfo_stages) > 64:  # borne : les vieux stages sont nettoyés à la fin du scan
            old = self._nfo_stages.pop(0)
            old.cleanup()
        # Le pack réel est peut-être directement sous data_dir (pas de sous-dossier
        # intermédiaire) : on essaie aussi root/<root_name> et root lui-même.
        if remote_data:
            root = posixpath.normpath(remote_data)
            extra = [posixpath.join(root, meta.root_name)] if meta.multi_file else []
            extra.append(root)
            for e in extra:
                if e not in bases:
                    bases.append(e)
        # Ordre des bases = priorité : pack résolu en cache/index d'abord, puis
        # chemins exacts, puis racines larges. read_bounded a retries=2 : on ne
        # réessaie PAS les bases suivantes si la 1re répond (avant: chaque base
        # × chaque candidat = N×M requêtes SFTP en série).
        session = None
        for base in bases:
            if not valid_segment(posixpath.basename(base)) and base != "/":
                continue
            if session is None:
                session = self.seedbox.acquire()
            for parts in core.nfo_candidates(meta):
                if not all(valid_segment(part, portable=True) for part in parts):
                    continue
                try:
                    data = session.read_bounded(base, parts, core.MAX_NFO_BYTES, retries=1)
                except (OSError, EOFError, ValueError):
                    continue
                target = Path(nfo_stage.name).joinpath(*parts)
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data)
                return target
        return None

    def _scan_worker(self, folder: Path, recursive: bool, limit: int, forced: Optional[str], visibility: str,
                     overrides: dict, seeding: "core.seed.SeedSettings", tmdb_client,
                     remote_folder: Optional[str] = None, pack_kind: Optional[str] = None) -> None:
        cancel = self.scan_cancel.is_set
        try:
            if remote_folder:
                self.queue.put(("info", "Seedbox : copie des .torrent (et de leurs NFO et images) pour l'analyse…"))
                files = self.seedbox.stage_torrents(remote_folder, folder, recursive, limit, cancel)
            else:
                files = core.discover_torrents(folder, recursive, cancel=cancel)
            selected_names = self.scan_options.get("created_files")
            selected_names = {name for name in selected_names if isinstance(name, str) and Path(name).name == name and name.lower().endswith(".torrent")} if isinstance(selected_names, list) else set()
            if selected_names:
                files = [path for path in files if path.parent == folder and path.name in selected_names]
            total = len(files)
            if limit > 0:
                files = files[:limit]
            self.queue.put(("info", f"{total} fichier(s) .torrent trouvé(s) ; analyse de {len(files)}."))
            self.queue.put(("info", f"Filtre : {core.VISIBILITY_LABELS[visibility]}. Seed : {core._seed_label(seeding)}."))
            filtered = 0

            def analyze_one(torrent_path: Path, index: int) -> tuple[int, Optional[core.PreviewItem], int]:
                """Analyse un .torrent (pool de workers) : renvoie (index, item, filtré)."""
                core.seed.check_cancel(cancel)
                try:
                    relative = torrent_path.relative_to(folder)
                except ValueError:
                    relative = torrent_path
                origin_path = Path(self._display_path(torrent_path)) if remote_folder else None
                if pack_kind == "Série complète":
                    try:
                        meta = core.read_torrent(torrent_path)
                        folder_name = (remote_folder or str(folder)).replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]
                        if not core.is_integral_candidate(meta, folder_name, bool(selected_names)):
                            return index, None, 1
                    except (ValueError, OSError):
                        pass
                item = timed("build_preview", core.build_preview, self.config, torrent_path, relative, overrides, forced, self.catalog,
                             pack_kind=pack_kind, origin_path=origin_path)
                manual = self.manual.get(item.meta.info_hash) if item.meta is not None else None
                if manual:
                    merged = dict(overrides)
                    merged[relative.as_posix()] = {**(core.find_override(relative, overrides) or {}), **manual}
                    item = core.build_preview(self.config, torrent_path, relative, merged, None, self.catalog,
                                              pack_kind=pack_kind, origin_path=origin_path)
                if item.meta is not None and not core.matches_visibility(item.meta, visibility):
                    return index, None, 1
                if self.config.tmdb_mode != "site" or item.category_slug == "series":
                    core.apply_tmdb(item, self.config, tmdb_client, overrides, relative)
                if item.tmdb_season_counts and not manual:
                    override = core.find_override(relative, overrides)
                    core.validate_preview_category(item, self.config, override, forced, self.catalog,
                                                   pack_kind=pack_kind)
                core.apply_site_tmdb(item, self.config)
                timed("apply_meta", core.apply_meta, item, self.config)
                current_seeding = seeding
                if item.meta is not None:
                    item.client_data_dir = timed("resolve_client_folder", outils.resolve_client_folder, item.meta, self._client_candidates(item), self.seedbox, cancel)
                    if item.client_data_dir:
                        if (item.category_slug in {"series", "films"} and item.meta.multi_file
                                and item.category_error and "Résolution" in item.category_error and not manual):
                            item.technical_features = outils.sample_pack_nfo(item.meta, item.client_data_dir, self.seedbox, cancel)
                            if item.technical_features:
                                override = overrides.get("hash:" + item.meta.info_hash.lower()) or core.find_override(relative, overrides)
                                core.validate_preview_category(item, self.config, override, forced, self.catalog, pack_kind=pack_kind)
                        remote = outils.remote_path(item.client_data_dir)
                        current_seeding = replace(seeding, data_dir=None if remote else Path(item.client_data_dir),
                                                  remote_verify=self.seedbox.verifier(remote, cancel) if remote else None)
                timed("seed_check", core.apply_seed_check, item, current_seeding)
                return index, item, 0

            # Analyse en parallèle (4 workers) : les appels réseau (TMDB, iTunes,
            # BnF) et SFTP ne bloquent plus les uns les autres. Les lignes sont
            # réordonnées par index AVANT d'être émises (pas de clignotement).
            from concurrent.futures import ThreadPoolExecutor
            results: dict[int, tuple] = {}
            # Worker count configurable pour les tests de perf : réglage GUI
            # « Workers d'analyse » prioritaire, sinon env VELDRA_SCAN_WORKERS, sinon 8.
            import os as _os
            raw_workers = self.scan_options.get("scan_workers") or _os.environ.get("VELDRA_SCAN_WORKERS") or 1
            max_workers = max(1, min(32, int(raw_workers)))
            self.queue.put(("info", f"Analyse en parallèle : {max_workers} worker(s)."))
            phase_times: dict[str, float] = {}
            import time as _time

            def timed(phase: str, fn, *a, **k):
                t0 = _time.monotonic()
                try:
                    return fn(*a, **k)
                finally:
                    phase_times[phase] = phase_times.get(phase, 0.0) + (_time.monotonic() - t0)

            with ThreadPoolExecutor(max_workers=max_workers) as pool:
                futures = [pool.submit(analyze_one, path, i) for i, path in enumerate(files, start=1)]
                for future in futures:
                    try:
                        index, item, was_filtered = future.result()
                    except Exception as exc:  # noqa: BLE001 - un torrent ne doit pas tuer tout le scan
                        self.queue.put(("info", f"⚠ analyse ignorée : {exc.__class__.__name__} : {exc}"))
                        continue
                    results[index] = (item, was_filtered)
            self.queue.put(("info", "Temps par phase : " + ", ".join(f"{k}={v:.1f}s" for k, v in sorted(phase_times.items()))))
            for index in sorted(results):
                core.seed.check_cancel(cancel)
                item, was_filtered = results[index]
                filtered += was_filtered
                if item is not None:
                    self.queue.put(("row", item))
                if index % 10 == 0 or index == len(files):
                    self.queue.put(("progress", (index, len(files))))
            self.queue.put(("scan_done", (len(files), total, filtered)))
        except core.seed.ScanCancelled:
            self.queue.put(("scan_cancelled", None))
        except Exception as exc:  # noqa: BLE001
            import traceback
            tb = traceback.format_exc()
            self.log(f"Erreur scan : {exc!r}\n{tb}", "error")
            self.queue.put(("scan_cancelled", None) if self.scan_cancel.is_set() else ("scan_fatal", (f"{exc.__class__.__name__} : {exc}", tb)))

    def _client_candidates(self, item) -> list[str]:
        data_dir = str(self.scan_options.get("data_dir") or "")
        try:
            relative = item.path.relative_to(self.folder).parent.parts if self.folder else ()
        except ValueError:
            relative = ()
        candidates = outils.client_folder_candidates(item.meta, data_dir, relative)
        if item.client_data_dir and item.client_data_dir not in candidates:
            candidates.insert(0, item.client_data_dir)
        return candidates

    # ------------------------------------------------------------------ lignes

    def _row(self, item_id: int) -> dict:
        item = self.items[item_id]
        meta = item.meta
        attrs = ", ".join(label.split(" : ", 1)[-1] for label in item.attribute_labels)
        manual = bool(meta and meta.info_hash in self.manual)
        if item.invalid_format:
            status, warning = "invalid", item.error or "Format torrent invalide"
        elif item.error or meta is None:
            status, warning = "error", item.error or "Fichier illisible"
        else:
            status, warning = "ok", ""
        # Les messages du moteur parlent du tableau de l'ancienne fenêtre.
        warning = re.sub(r"\s*\(double-cliquez[^)]*\)", " : à choisir avec « Corriger »", warning)
        result = getattr(item, "_desktop_result", None)
        if result:
            status, warning = result
        return {
            "id": item_id,
            "file": item.path.name,
            "title": item.title or item.path.name,
            "category": item.category_slug or "",
            "attrs": attrs,
            "size": core.human_size(meta.size) if meta else "",
            "files": meta.file_count if meta else 0,
            "kind": meta.kind if meta else "",
            "private": bool(meta.private) if meta else True,
            "hash": meta.info_hash if meta else "",
            "status": status,
            "warning": warning,
            "manual": manual,
            "seed": item.seed_note or "",
            "client_data_dir": item.client_data_dir,
            "editable": meta is not None,
        }

    @Slot(int, result=str)
    def detail(self, item_id: int) -> str:
        item = self.items.get(item_id)
        if item is None:
            return "{}"
        meta = item.meta
        lines: list[str] = []
        if meta is not None:
            lines.append(f"{core.human_size(meta.size)} · {meta.file_count} fichier(s) · {meta.kind}")
            lines.append(f"{meta.piece_count} pièce(s) de {core.human_size(meta.piece_length)}")
            lines.append(f"NFO : {item.nfo.name}" if item.nfo else "NFO : aucun")
            lines.append(f"Captures : {', '.join(p.name for p in item.screenshots)}" if item.screenshots else "Captures : aucune")
            if item.tmdb_note:
                lines.append(item.tmdb_note)
            if item.meta_note:
                lines.append(item.meta_note)
            if item.seed_note:
                lines.append(f"Seed : {item.seed_note}")
            if item.attribute_labels:
                lines.append("Attributs : " + ", ".join(item.attribute_labels))
            if meta.announce:
                # La clé personnelle (passkey) de l'annonce n'est jamais affichée.
                lines.append(f"Annonce : {core.mask_announce(meta.announce)}")
        if not item.description and item.extra.get("tmdb_lookup"):
            description = "(remplie par le site à partir de la fiche TMDB)"
        else:
            description = item.description or "(aucune description)"
        return json.dumps({
            "row": self._row(item_id),
            "lines": lines,
            "path": self._display_path(item.path),
            "description": description,
            "info_hash": meta.info_hash if meta else "",
            "error": re.sub(r"\s*\(double-cliquez[^)]*\)", " : à choisir avec « Corriger »", item.error or ""),
        }, ensure_ascii=False)

    # ------------------------------------------------------------- correction

    @Slot(int, result=str)
    def editor(self, item_id: int) -> str:
        item = self.items.get(item_id)
        if item is None or item.meta is None:
            return json.dumps({"error": "Ce fichier n'est pas un .torrent valide."}, ensure_ascii=False)
        categories = []
        for c in sorted(self.catalog.categories.values(), key=lambda c: (c.name or c.slug or "").casefold()):
            if not c.slug or not c.can_upload:
                continue
            categories.append({
                "id": c.id, "slug": c.slug, "label": f"{c.name} ({c.slug})" if c.name else c.slug,
                "groups": [{
                    "slug": g.slug, "label": g.label, "required": bool(g.required), "multiple": bool(g.multiple),
                    "values": [{"id": vid, "slug": slug, "name": name} for vid, (slug, name) in g.values.items()],
                } for g in c.groups],
            })
        meta_info = None
        if item.meta is not None and (item.meta_match is not None or item.nfo is not None):
            # Pas d'appel réseau ici (thread GUI) : on réutilise la fiche trouvée
            # pendant le scan, ou on construit une fiche locale depuis le .nfo.
            release_name = item.meta.name or item.path.stem
            match = item.meta_match
            note = item.meta_note or ""
            if match is None and item.nfo_text:
                match = core.meta_module.parse_nfo_kodi(item.nfo_text)
                if match is not None:
                    note = "NFO (local)"
            if match is not None:
                meta_info = {
                    "source": match.source,
                    "title": match.title,
                    "authors": match.authors,
                    "narrators": match.narrators,
                    "publisher": match.publisher,
                    "year": match.year,
                    "isbn": match.isbn,
                    "asin": match.asin,
                    "language": match.language,
                    "genres": match.genres,
                    "duration_seconds": match.duration_seconds,
                    "overview": match.overview,
                    "note": note,
                    "description": match.description(
                        release_name, core.human_size(item.meta.size), item.meta.file_count,
                        main_file=(core.attrs.main_media_file(core.seed._file_paths(item.meta, item.meta.path.parent)) or Path("")).name,
                    )[: core.DESCRIPTION_MAX_LENGTH],
                }
        cover_info = None
        if item.cover is not None:
            try:
                cover_info = {
                    "name": item.cover.name,
                    "size": item.cover.stat().st_size,
                    "path": str(item.cover),
                    "remote": outils.is_remote(str(item.cover)),
                }
            except OSError:
                cover_info = {"name": item.cover.name, "size": 0, "path": str(item.cover), "remote": outils.is_remote(str(item.cover))}
        return json.dumps({
            "id": item_id,
            "file": item.path.name,
            "title": item.title,
            "category_id": item.category_id,
            "cover": cover_info,
            "chosen":list(item.attribute_ids),
            "description": item.description,
            "meta": meta_info,
            "categories": categories,
            "connected": self.connected,
            "has_manual": item.meta.info_hash in self.manual,
            "min_description": core.DESCRIPTION_MIN_LENGTH,
        }, ensure_ascii=False)

    @Slot(int, str, result=str)
    def applyEdit(self, item_id: int, payload_json: str) -> str:  # noqa: N802
        item = self.items.get(item_id)
        if item is None or item.meta is None or self.scanning or self.publishing:
            return "Correction impossible pour le moment."
        try:
            payload = json.loads(payload_json)
        except ValueError:
            return "Données invalides."
        override: dict[str, str] = {}
        title = str(payload.get("title") or "").strip()
        if title and title != item.title:
            override["title"] = title
        category = str(payload.get("category") or "")
        if category:
            override["category"] = category
        tokens = [str(t) for t in payload.get("tokens") or []]
        if tokens:
            override["attributes"] = ",".join(tokens)
        description = str(payload.get("description") or "").strip()
        if description and description != (item.description or "").strip():
            if len(description) < core.DESCRIPTION_MIN_LENGTH:
                return f"Description trop courte : au moins {core.DESCRIPTION_MIN_LENGTH} caractères."
            override["description"] = description
        rule_text = str(payload.get("rule") or "").strip()
        # Cover choisie à la main : prime sur la cover du pack, envoyée en 1ʳᵉ position.
        cover = str(payload.get("cover") or "").strip()
        if cover and Path(cover).is_file():
            item.cover = Path(cover)
            item.screenshots = [p for p in item.screenshots if p != item.cover]
        elif cover == "":
            item.cover = None
        self._apply_manual(item_id, override, rule_text, tokens)
        return ""

    @Slot(int)
    def resetEdit(self, item_id: int) -> None:  # noqa: N802
        item = self.items.get(item_id)
        if item is None or item.meta is None:
            return
        self.manual.pop(item.meta.info_hash, None)
        self._apply_manual(item_id, {}, "", [])
        self.manual.pop(item.meta.info_hash, None)
        self.save_prefs()
        self.emit("row_updated", row=self._row(item_id))

    def _apply_manual(self, item_id: int, override: dict, rule_text: str, rule_values: list[str]) -> None:
        item = self.items[item_id]
        assert item.meta is not None
        self.manual[item.meta.info_hash] = override
        if rule_text and rule_values:
            pattern = "(?i)" + re.escape(rule_text)
            learned = self.prefs.setdefault("attribute_rules", [])
            for value in rule_values:
                rule = {"pattern": pattern, "attribute": value}
                if rule not in learned:
                    learned.append(rule)
                    self.config.attribute_rules.insert(0, dict(rule))
            self.log(f"Règle mémorisée : titres contenant « {rule_text} » → {', '.join(rule_values)}", "ok")
        self.save_prefs()
        folder = self.folder or item.path.parent
        try:
            relative = item.path.relative_to(folder)
        except ValueError:
            relative = item.path
        base: dict = {}
        csv_text = str(self.prefs.get("csv") or "").strip()
        if csv_text:
            try:
                base = core.load_csv_overrides(Path(csv_text))
            except (SystemExit, OSError, UnicodeDecodeError):
                base = {}
        merged = dict(base)
        merged[relative.as_posix()] = {**(core.find_override(relative, base) or {}), **override}
        new = core.build_preview(self.config, item.path, relative, merged, None, self.catalog,
                                 origin_path=item.origin_path)
        core.apply_site_tmdb(new, self.config)
        core.apply_meta(new, self.config)  # la fiche NFO remplace le gabarit aussi après correction manuelle
        if item.seed_note and not new.error:
            new.seed_note = item.seed_note
        # La cover choisie à la main (ou retirée) survit au rebuild de l'item.
        if "cover" in getattr(item, "__dict__", {}) and item.cover is not None and str(item.cover) != str(new.cover):
            new.cover = item.cover
        self.items[item_id] = new
        self.log(f"Corrigé : {item.path.name}" + (f" — {new.error}" if new.error else ""), "ok" if not new.error else "warn")
        self.emit("row_updated", row=self._row(item_id))
        self._refresh()

    # ------------------------------------------------------------- publication

    def _sendable(self, item: core.PreviewItem) -> bool:
        return item.meta is not None and item.error is None and item.category_id is not None

    def _refresh(self) -> None:
        sendable = sum(1 for i in self.order if self._sendable(self.items[i]))
        errors = sum(1 for i in self.order if not self._sendable(self.items[i]))
        self.emit(
            "status", connected=self.connected, scanning=self.scanning, publishing=self.publishing,
            creating=self.creating, tool=self.tool_busy, sendable=sendable, errors=errors, total=len(self.order),
            can_publish=self.connected and not self.scanning and not self.publishing and not self.upload_blocked and sendable > 0,
            blocked=self.upload_blocked or "",
        )

    @Slot(result=str)
    def publishPrepare(self) -> str:  # noqa: N802
        if not self.connected:
            return json.dumps({"error": "Connectez-vous pour publier."}, ensure_ascii=False)
        if self.upload_blocked:
            return json.dumps({"error": self.upload_blocked}, ensure_ascii=False)
        if self.config.require_seed_verification and not self.seeding.enabled:
            return json.dumps({"error": "Indiquez le dossier des données et activez leur vérification avant publication."}, ensure_ascii=False)
        try:
            state = core.load_state(self.state_path)
        except SystemExit as exc:
            return json.dumps({"error": f"État de reprise illisible : {exc}"}, ensure_ascii=False)
        uploads = state["uploads"]
        candidates = [i for i in self.order if self._sendable(self.items[i])]
        already = [i for i in candidates if self.items[i].meta.info_hash in uploads]  # type: ignore[union-attr]
        to_send = [i for i in candidates if self.items[i].meta.info_hash not in uploads]  # type: ignore[union-attr]
        return json.dumps({
            "to_send": len(to_send),
            "drafts": [self._publish_draft(i) for i in to_send],
            "description_max": core.DESCRIPTION_MAX_LENGTH,
            "already": len(already),
            "blocked": len(self.order) - len(candidates),
            "site": self.config.base_url,
            "username": self.username,
            "seed_checked": bool(self.seeding.enabled),
            "tmdb_site": self.config.tmdb_mode == "site",
            "minutes": round(len(to_send) * max(self.config.delay_seconds, 0) / 60),
        }, ensure_ascii=False)

    def _publish_draft(self, item_id: int) -> dict:
        item = self.items[item_id]
        suggested = core.suggest_veldra_title(item)[:255]
        default = item.title
        if item.meta and default in (item.meta.name, item.path.stem):
            default = suggested or default
        description = item.description
        report_inserted = False
        report_warning = ""
        # Le bloc « ## Données techniques » (NFO brut) n'est ajouté que quand il
        # n'y a PAS de fiche structurée : avec une fiche NFO/TMDB, la description
        # envoyée reste la fiche seule. Un meta_note non vide = une fiche a été
        # trouvée (même « aucune fiche trouvée » compte : le NFO a été lu).
        has_fiche = item.meta_match is not None or bool(item.meta_note) or (
            item.tmdb_note and "aucune fiche" not in item.tmdb_note and "erreur" not in item.tmdb_note.lower()
        )
        if item.nfo is not None and not has_fiche:
            result = self._technical_report(item, item.nfo)
            report = result.get("report", "")
            if report:
                heading = "## Données techniques"
                block = report if report.startswith(heading) else heading + "\n" + report
                intro = description.strip() or result["intro"]
                proposed = intro if block in intro else "\n\n".join(filter(None, (intro, block)))
                if len(proposed.encode("utf-16-le")) // 2 <= core.DESCRIPTION_MAX_LENGTH:
                    description = proposed
                    report_inserted = True
                else:
                    report_warning = "Le rapport détecté dépasse la longueur disponible dans cette description."
            else:
                report_warning = result.get("error", "")
        return {
            "id": item_id, "file": item.path.name, "title": default, "suggested": suggested,
            "description": description, "has_nfo": item.nfo is not None,
            "report_inserted": report_inserted, "report_warning": report_warning,
        }

    @Slot(int, result=str)
    def publishTechnicalReport(self, item_id: int) -> str:  # noqa: N802
        item = self.items.get(item_id)
        if item is None or not self._sendable(item):
            return json.dumps({"error": "Ce torrent ne fait plus partie de l’aperçu."})
        path = item.nfo
        if path is None:
            chosen = self._pick_path("open", "Ouvrir un rapport technique", filters="Rapports techniques (*.nfo *.txt)")
            if not chosen:
                return "{}"
            path = Path(chosen)
        return json.dumps(self._technical_report(item, path), ensure_ascii=False)

    @Slot(int, int)
    def generateTechnicalReport(self, request_id: int, item_id: int) -> None:  # noqa: N802
        item = self.items.get(item_id)
        if item is None or item.meta is None or not item.client_data_dir:
            self.emit("content_result", request_id=request_id, data={"error": "Renseignez le dossier des données puis relancez l’analyse."})
            return
        if not self.directory_slots.acquire(blocking=False):
            self.emit("content_result", request_id=request_id, data={"error": "Attendez la fin des lectures en cours."})
            return

        def worker():
            try:
                meta = item.meta
                candidates = set(core.pack_videos(meta))
                videos = [(parts, size) for parts, size in meta.files if parts in candidates]
                if not videos:
                    raise ValueError("Aucune vidéo exploitable dans ce torrent.")
                parts, size = max(videos, key=lambda video: video[1])
                segments = (meta.root_name, *parts) if meta.multi_file else (meta.root_name,)
                remote = outils.remote_path(item.client_data_dir)
                if remote is not None:
                    with self.seedbox.lock:
                        session = self.seedbox.require()
                        path = session.checked_path(session.directory(remote), segments, expected_size=size)
                    source = outils.PREFIX + path
                else:
                    root = Path(item.client_data_dir).resolve()
                    path = root.joinpath(*segments).resolve()
                    if not path.is_relative_to(root) or not path.is_file() or path.stat().st_size != size:
                        raise ValueError("La vidéo ne correspond pas au torrent.")
                    source = str(path)
                report = str(outils.media_report(base_dir(), source, self.seedbox)["description"]).strip()
                if not report or len(report.encode("utf-8")) > core.MAX_NFO_BYTES:
                    raise ValueError("Rapport technique vide ou trop volumineux.")
                data = {"report": report}
            except (OSError, ValueError, EOFError) as exc:
                data = {"error": str(exc)}
            except Exception:
                data = {"error": "Impossible d’analyser la vidéo."}
            finally:
                self.directory_slots.release()
            self.queue.put(("content_result", (request_id, data)))

        threading.Thread(target=worker, daemon=True).start()

    @staticmethod
    def _technical_report(item: core.PreviewItem, path: Path) -> dict[str, str]:
        try:
            data = core.read_regular_file(path, core.MAX_NFO_BYTES)
            try:
                report = data.decode("utf-8-sig").strip()
            except UnicodeDecodeError:
                report = data.decode("cp437").strip()
        except (OSError, ValueError):
            return {"error": "Impossible de lire ce rapport technique."}
        if not report:
            return {"error": "Le rapport technique est vide."}
        source = next((label.removeprefix("Source : ") for label in item.attribute_labels
                       if label.startswith("Source : ")), "")
        source = re.sub(r" \(auto[^)]*\)$", "", source)
        if source:
            report = re.sub(r"(?m)^(Source[ \t]*:[ \t]*)à renseigner[ \t]*(?=\r?$)",
                            lambda match: match[1] + source, report)
        return {"report": report, "intro": item.extra.get("_fallback_description", "")}

    @Slot(str, result=str)
    def publishStart(self, drafts_json: str) -> str:  # noqa: N802
        if not self.connected or self.publishing or self.scanning or self.tool_busy or self.upload_blocked:
            return "La publication est indisponible pour le moment."
        if self.config.require_seed_verification and not self.seeding.enabled:
            return "Indiquez le dossier des données et activez leur vérification avant publication."
        try:
            state = core.load_state(self.state_path)
        except SystemExit as exc:
            return f"État de reprise illisible : {exc}"
        uploads = state["uploads"]
        to_send = [i for i in self.order if self._sendable(self.items[i])
                   and self.items[i].meta.info_hash not in uploads]  # type: ignore[union-attr]
        if not to_send:
            return "Aucun fichier valide à publier."
        try:
            drafts = json.loads(drafts_json)
        except ValueError:
            return "Aperçu de publication invalide."
        if not isinstance(drafts, dict) or set(drafts) != {str(i) for i in to_send}:
            return "La liste des torrents a changé. Fermez cet aperçu et ouvrez-le à nouveau."
        validated = {}
        for i in to_send:
            draft = drafts[str(i)]
            if not isinstance(draft, dict):
                return "Aperçu de publication invalide."
            title = draft.get("title")
            description = draft.get("description")
            item = self.items[i]
            if not isinstance(title, str) or not 1 <= len(title.strip()) <= 255 or any(ord(char) < 32 for char in title):
                return f"Titre invalide pour {item.path.name}. Saisissez entre 1 et 255 caractères sur une ligne."
            if not isinstance(description, str):
                return "Description invalide."
            description = description.strip()
            if description != item.description.strip() and (
                (description and not core.DESCRIPTION_MIN_LENGTH <= len(description) <= core.DESCRIPTION_MAX_LENGTH)
                or (not description and not item.extra.get("tmdb_lookup"))
            ):
                return f"Description invalide pour {item.path.name}. Vérifiez sa longueur."
            generated = draft.get("generated_report", "")
            if not isinstance(generated, str) or len(generated.encode("utf-8", "replace")) > core.MAX_NFO_BYTES:
                return "Rapport technique invalide."
            validated[i] = (title.strip(), description, generated)
        for i, (title, description, generated) in validated.items():
            item = self.items[i]
            item.extra["_generated_nfo"] = generated
            if title != item.title or description != item.description:
                item.title = title
                item.description = description
                self.emit("row_updated", row=self._row(i))
        report_path = base_dir() / f"upload-report-{datetime.now():%Y%m%d-%H%M%S}.csv"
        self.publishing = True
        self.stop_requested.clear()
        self._refresh()
        self.log(f"Publication de {len(to_send)} fichier(s)… rapport : {report_path}")
        self.emit("publish_started", total=len(to_send))
        threading.Thread(target=self._publish_worker, args=(to_send, state, report_path), daemon=True).start()
        return ""

    @Slot()
    def publishStop(self) -> None:  # noqa: N802
        if self.publishing:
            self.stop_requested.set()
            self.log("Arrêt demandé : le fichier en cours se termine, puis la publication s'arrête.", "warn")

    def _publish_worker(self, ids: list[int], state: dict, report_path: Path) -> None:
        counters: dict[str, int] = {}
        published: list = []
        report = core.Report(report_path)
        try:
            for index, item_id in enumerate(ids, start=1):
                if self.stop_requested.is_set():
                    break
                item = self.items[item_id]
                self.queue.put(("publish_progress", (index, len(ids), item.path.name)))
                core.apply_seed_check(item, self.seeding)
                if item.error:
                    self.queue.put(("log", (f"{item.path.name} : {item.error}", "warn")))
                    self.queue.put(("row_updated_seed", item_id))
                    counters["failed"] = counters.get("failed", 0) + 1
                    report.add(file=item.path, info_hash=item.meta.info_hash, title=item.title,
                               category=item.category_slug, status="failed", message=item.error)
                    continue
                result = core.send_item(self.config, item, state["uploads"], state, self.state_path)
                counters[result.counter] = counters.get(result.counter, 0) + 1
                if result.counter in ("sent", "pending") and result.torrent_id not in (None, ""):
                    if self.config.seeders_check_after_upload:
                        published.append(result.torrent_id)
                meta = item.meta
                report.add(file=item.path, info_hash=meta.info_hash if meta else "", title=item.title,
                           category=item.category_slug, status=result.report_status,
                           http_status=result.http_status, id=result.torrent_id, message=result.message[:300])
                self.queue.put(("published", (item_id, result)))
                if len(published) == 3:
                    self.queue.put(("tracker_seed", core.check_account_seed_batch(self.config, published)))
                    published.clear()
                if result.fatal:
                    self.queue.put(("publish_blocked", result.message))
                    self.stop_requested.set()
                    break
                if result.paused and index < len(ids):
                    deadline = time.monotonic() + self.config.delay_seconds
                    while time.monotonic() < deadline and not self.stop_requested.is_set():
                        time.sleep(0.2)
            if published and self.config.seeders_check_after_upload and not self.stop_requested.is_set():
                self.queue.put(("tracker_seed", core.check_account_seed_batch(self.config, published)))
        except Exception as exc:  # noqa: BLE001
            self.queue.put(("info", f"Erreur pendant la publication : {exc.__class__.__name__} : {exc}"))
        finally:
            report.close()
            self.queue.put(("publish_done", (counters, report_path, self.stop_requested.is_set())))

    # -------------------------------------------------------------- export CSV

    @Slot()
    def exportCsv(self) -> None:  # noqa: N802
        if not self.order:
            self.emit("alert", title="Rien à exporter", message="Lancez d'abord une analyse.")
            return
        suggested = str(Path.home() / f"apercu-veldra-{datetime.now():%Y%m%d-%H%M%S}.csv")
        chosen = self._pick_path("save", "Exporter l'aperçu en CSV", suggested, "CSV (*.csv)")
        if not chosen:
            return
        try:
            with open(chosen, "w", encoding="utf-8-sig", newline="") as handle:
                writer = csv.writer(handle)
                writer.writerow(["file", "status", "title", "category", "description", "size_bytes", "files",
                                 "private", "info_hash", "error", "attributes"])
                for item_id in self.order:
                    item = self.items[item_id]
                    meta = item.meta
                    try:
                        relative = item.path.relative_to(self.folder) if self.folder else item.path
                    except ValueError:
                        relative = item.path
                    status = "invalid" if item.invalid_format else ("erreur" if item.error or meta is None else "valide")
                    writer.writerow(core.csv_safe_row([
                        relative.as_posix(), status, item.title, item.category_slug, item.description,
                        meta.size if meta else "", meta.file_count if meta else "",
                        "oui" if meta and meta.private else "non", meta.info_hash if meta else "",
                        item.error or "", ",".join(self._attribute_tokens(item)),
                    ]))
        except OSError as exc:
            self.emit("alert", title="Export impossible", message=str(exc))
            return
        self.log(f"CSV exporté : {chosen}", "ok")
        self.toast("CSV exporté.", "ok")

    def _attribute_tokens(self, item: core.PreviewItem) -> list[str]:
        category = self.catalog.categories.get(item.category_id) if item.category_id is not None else None
        tokens: list[str] = []
        for value_id in item.attribute_ids:
            for group in (category.groups if category else []):
                if value_id in group.values:
                    tokens.append(f"{group.slug}:{group.values[value_id][0]}")
                    break
            else:
                tokens.append(str(value_id))
        return tokens

    # --------------------------------------------------------- création .torrent

    @Slot(str)
    def createStart(self, options_json: str) -> None:  # noqa: N802
        # Ces refus étaient muets : la création semblait sans effet.
        if self.creating:
            self.toast("Une création est déjà en cours : attendez sa fin ou annulez-la.", "warn")
            return
        if self.publishing:
            self.toast("Publication en cours : attendez sa fin avant de créer un torrent.", "warn")
            return
        try:
            options = json.loads(options_json)
        except ValueError:
            self.toast("Demande de création illisible. Rouvrez la fenêtre de création.", "warn")
            return
        if self.tool_busy or self.scanning:
            self.toast("Une opération est déjà en cours : attendez sa fin.", "warn")
            return
        if outils.is_remote(str(options.get("source") or "")) or outils.is_remote(str(options.get("output") or "")):
            announce = str(options.get("announce") or "").strip()
            if not announce and self.account and self.account.announce_urls:
                announce = self.account.announce_urls[0]
            if not announce:
                self.emit("alert", title="Adresse d'annonce", message="Connectez-vous à Veldra (ou collez votre adresse d'annonce) pour créer un torrent privé sur la seedbox.")
                return
            self._remote_create(options, announce)
            return
        source = Path(str(options.get("source") or "").strip())
        output_text = str(options.get("output") or "").strip()
        if not str(source) or not source.exists():
            self.emit("alert", title="Contenu introuvable", message=str(source))
            return
        if not output_text:
            self.emit("alert", title="Dossier manquant", message="Choisissez où enregistrer les .torrent.")
            return
        output = Path(output_text)
        library_root = None
        method = options.get("method")
        if method == "audiobooks":
            try:
                sources = creator.audiobook_folders(source)
            except (creator.CreateError, OSError) as exc:
                self.emit("alert", title="Livres audio", message=str(exc))
                return
            library_root = source
        elif method == "series":
            try:
                sources = creator.series_folders(source)
            except (creator.CreateError, OSError) as exc:
                self.emit("alert", title="Séries / Saisons", message=str(exc))
                return
            library_root = source
        elif options.get("each"):
            if not source.is_dir():
                self.emit("alert", title="Dossier attendu", message="Cette option demande un dossier.")
                return
            sources = sorted(p for p in source.iterdir() if not p.name.startswith(".") and not p.is_symlink() and not p.name.lower().endswith((".torrent", ".torrent.tmp", ".nfo")))
        else:
            sources = [source]
        announce = self.account.announce_urls[0] if self.account and self.account.announce_urls else ""
        if not announce and not options.get("without_announce"):
            self.emit("create_needs_confirm")
            return
        self.creating = True
        self.create_cancel.clear()
        self._refresh()
        self.emit("create_started", count=len(sources))
        threading.Thread(
            target=self._create_worker, args=(sources, output, bool(options.get("private", True)), announce, library_root),
            daemon=True,
        ).start()

    @Slot()
    def createCancel(self) -> None:  # noqa: N802
        if self.creating:
            self.create_cancel.set()
            self.emit("create_cancelling")

    def _create_worker(self, sources: list[Path], output: Path, private: bool, announce: str, library_root=None) -> None:
        made, errors = [], []
        last = [0.0]
        for index, source in enumerate(sources, start=1):
            if self.create_cancel.is_set():
                break

            def progress(done: int, total: int, index=index, name=source.name) -> None:
                now = time.monotonic()
                if now - last[0] > 0.2 or done == total:
                    last[0] = now
                    self.queue.put(("create_progress", (index, len(sources), name, done, total)))

            try:
                created = creator.create_torrent(source, output, announce, private=private,
                                                 progress=progress, cancelled=self.create_cancel.is_set, library_root=library_root)
                made.append(created)
                # Mémoire : à partir de quel dossier ce .torrent a été créé, pour
                # retrouver metadata.json / .nfo au scan même sans « Données ».
                try:
                    info_hash = core.read_torrent(created.path).info_hash.lower()
                    origin = str(source if source.is_dir() else source.parent)
                    known = self.config.create_origins.setdefault(info_hash, [])
                    if origin not in known:
                        known.append(origin)
                        self.save_prefs()
                except (ValueError, OSError):
                    pass
            except (creator.CreateError, OSError) as exc:
                if not self.create_cancel.is_set():
                    errors.append(f"{source.name} : {exc}")
        self.queue.put(("create_done", (made, errors, output, sources, library_root)))

    # ------------------------------------------------------------ mises à jour

    @Slot(bool)
    def checkUpdate(self, manual: bool) -> None:  # noqa: N802
        if self.updating:
            return
        threading.Thread(target=self._check_update_worker, args=(manual,), daemon=True).start()

    def _check_update_worker(self, manual: bool) -> None:
        try:
            release = updater.check_for_update(core.__version__)
        except Exception as exc:  # noqa: BLE001
            if manual:
                message = str(exc) if isinstance(exc, updater.UpdateError) else exc.__class__.__name__
                self.queue.put(("update_error", f"Vérification impossible : {message}"))
            return
        self.queue.put(("update_result", (release, manual)))

    @Slot()
    def installUpdate(self) -> None:  # noqa: N802
        release = self.pending_release
        if release is None or self.updating:
            return
        if self.publishing:
            self.toast("Mise à jour reportée : une publication est en cours.", "warn")
            return
        self.updating = True
        threading.Thread(target=self._update_worker, args=(release,), daemon=True).start()

    def _update_worker(self, release: updater.ReleaseInfo) -> None:
        def progress(received: int, total: int) -> None:
            if total:
                self.queue.put(("update_progress", received * 100 // total))

        try:
            target = updater.update_executable(release, progress)
        except (updater.UpdateError, OSError) as exc:
            self.queue.put(("update_error", f"Mise à jour impossible : {exc}"))
            return
        self.queue.put(("update_installed", (release, target)))

    @Slot()
    def restartApp(self) -> None:  # noqa: N802
        target = getattr(self, "_installed_target", None)
        if target is None:
            return
        self.win.allow_close = True
        self.win.close()
        updater.restart(target, [])

    # ------------------------------------------------------------ boucle d'événements

    def _pump(self) -> None:
        handled = 0
        rows: list[dict] = []
        try:
            while handled < 400:
                kind, payload = self.queue.get_nowait()
                handled += 1
                if kind == "row":
                    item_id = self.next_id
                    self.next_id += 1
                    self.items[item_id] = payload
                    self.order.append(item_id)
                    rows.append(self._row(item_id))
                    if payload.invalid_format:
                        self.log(f"⚠ {payload.path.name} : {payload.error}", "warn")
                    elif payload.error:
                        self.log(f"✗ {payload.path.name} : {payload.error}", "warn")
                    continue
                if rows:
                    self.emit("rows", rows=rows)
                    rows = []
                self._handle(kind, payload)
        except queue.Empty:
            pass
        if rows:
            self.emit("rows", rows=rows)

    def _watch_seedbox(self) -> None:
        """Détecte la chute de la session SFTP (inactivité) pour proposer la reconnexion,
        et tue les scans fantômes (bloqués > 10 min sans progression)."""
        connected = bool(self.seedbox.session and self.seedbox.session.transport.is_active())
        if connected and not self._seedbox_was_connected:
            self.emit("seedbox", state="connected", seedbox=self._seedbox_state(), automatic=False)
        elif not connected and self._seedbox_was_connected and self.prefs.get("seedbox"):
            self.emit("seedbox", state="disconnected", seedbox=self._seedbox_state())
        self._seedbox_was_connected = connected
        # Scan fantôme : scanning=True depuis > 10 min sans aucun "progress".
        if self.scanning and time.monotonic() - getattr(self, "_last_scan_progress", 0) > 600:
            self.log("Scan bloqué depuis plus de 10 min sans progression : annulation forcée.", "warn")
            self.scan_cancel.set()
            self.scanning = False
            self._refresh()

    def _handle(self, kind: str, payload: Any) -> None:
        if kind == "info":
            self.log(str(payload))
        elif kind == "rename_event":
            if self.rename_phase == "cancelled":
                if payload.get("type") in ("ready", "error", "tmdb_results"):
                    self._handle("rename_done", 0)
                return
            if payload.get("type") in ("ready", "error", "tmdb_results"):
                self.rename_phase = "ready"
            self.emit("rename_event", event=payload)
        elif kind == "rename_done":
            self.rename_phase = "done"
            self.emit("rename_event", event={"type": "done", "code": payload})
            self.tool_busy = ""
            self._refresh()
            self.toast("Session de renommage terminée." if payload == 0 else "Le renommage a été interrompu.", "info" if payload == 0 else "warn")
        elif kind == "tracker_seed":
            warnings = 0
            for message in payload:
                warning = "ATTENTION" in message or "état inconnu" in message
                self.log(message, "warn" if warning else "ok")
                warnings += int(warning)
            if warnings:
                self.toast(f"Tracker Veldra : {warnings}/{len(payload)} torrent(s) sans seed confirmé. Consultez le journal.", "warn")
        elif kind == "row_updated_seed":
            self.emit("row_updated", row=self._row(payload))
        elif kind == "progress":
            done, total = payload
            self._last_scan_progress = time.monotonic()
            self.emit("scan_progress", done=done, total=total)
        elif kind == "scan_done":
            done, total, filtered = payload
            invalid = sum(1 for i in self.order if self.items[i].invalid_format)
            errors = sum(1 for i in self.order if self.items[i].error and not self.items[i].invalid_format)
            ready = sum(1 for i in self.order if self._sendable(self.items[i]))
            self.scanning = False
            self.log(f"Terminé : {done} inspecté(s), {filtered} filtré(s), {invalid} format(s) invalide(s), "
                     f"{errors} erreur(s).", "ok")
            self.emit("scan_done", done=done, total=total, filtered=filtered, invalid=invalid, errors=errors, ready=ready)
            self._refresh()
        elif kind == "log":
            message, level = payload
            self.log(message, level)
        elif kind == "directory_result":
            request_id, data = payload
            self.emit("directory_result", request_id=request_id, data=data)
        elif kind == "content_result":
            request_id, data = payload
            self.emit("content_result", request_id=request_id, data=data)
        elif kind == "seedbox_fingerprint":
            self.seedbox_connecting = False
            values, fingerprint = payload
            self.emit("seedbox", state="fingerprint", fingerprint=fingerprint, values=values)
        elif kind == "seedbox_failed":
            self.seedbox_connecting = False
            message, automatic = payload
            self.log(f"Seedbox : {message}", "error")
            self.emit("seedbox", state="error", message=message, automatic=automatic)
        elif kind == "seedbox_connected":
            self.seedbox_connecting = False
            values, password = payload
            remember = bool(values.get("remember"))
            self.prefs["seedbox"] = {k: values[k] for k in ("host", "port", "user", "fingerprint")} | {"remember": remember, "auto_connect": values["auto_connect"]}
            try:
                if remember and password:
                    prefs_store.store_secret("seedbox_password", password)
                elif not remember:
                    prefs_store.delete_secret("seedbox_password")
            except OSError as exc:
                self.log(f"Mot de passe de la seedbox non mémorisé : {exc.__class__.__name__}", "warn")
            self.save_prefs()
            self.log(f"Seedbox connectée : {self.seedbox.label()}.", "ok")
            self.emit("seedbox", state="connected", seedbox=self._seedbox_state(), automatic=values["automatic"])
        elif kind == "tool_progress":
            tool, index, total, name = payload
            self.emit("tool_progress", tool=tool, index=index, total=total, name=name)
        elif kind == "tool_done":
            tool, message, ok = payload
            self.tool_busy = ""
            self.log(message, "ok" if ok else "warn")
            self.emit("tool_done", tool=tool, message=message, ok=ok)
            self._refresh()
        elif kind == "remote_create_done":
            made, errors, output, parent, cancelled = payload
            self.creating = False
            self.tool_busy = ""  # idem : ne laisse jamais le flag bloqué après une création seedbox
            for name in made:
                self.log(f"Créé sur la seedbox : {name}", "ok")
            for error in errors:
                self.log(f"Non créé : {error}", "warn")
            self.emit("create_done", made=len(made), files=made, errors=errors, output=output, data_parent=parent, cancelled=cancelled)
            self._refresh()
        elif kind == "scan_cancelled":
            self.scanning = False
            self.log("Analyse arrêtée.", "warn")
            self.emit("scan_done", done=len(self.order), total=len(self.order), filtered=0, invalid=0, errors=0,
                      ready=sum(1 for i in self.order if self._sendable(self.items[i])), cancelled=True)
            self._refresh()
        elif kind == "scan_fatal":
            self.scanning = False
            # payload = (message, traceback_text) depuis le worker ; fallback si ancien format
            if isinstance(payload, tuple) and len(payload) == 2:
                message, tb = payload
            else:
                message, tb = str(payload), ""
            self.log(f"Erreur : {message}", "error")
            if tb:
                self.log("Traceback :\n" + tb, "error")
            self.emit("alert", title="Erreur pendant l'analyse",
                      message=f"{message}\n\nDétail dans le Journal (onglet en bas à droite).")
            self._refresh()
        elif kind == "connected":
            self._on_connected(*payload)
        elif kind == "connect_failed":
            self.connecting = False
            self.log(f"Connexion refusée : {payload}", "error")
            self.emit("connect_failed", message=str(payload))
        elif kind == "autologin_token":
            token, username = payload
            self.emit("autologin", state="connected", username=username)
            # Jeton obtenu sans copier-coller : il est mémorisé de façon
            # sécurisée comme un jeton collé, si l'utilisateur l'a choisi.
            self._connect(token)
        elif kind == "site_code":
            site, code = payload
            if self.connected and applogin.same_site(self.win.site_base, site):
                self.win.site_open_session(site, code)
                self.log("Site Veldra : session ouverte dans la fenêtre.", "ok")
        elif kind == "site_open_failed":
            reason, message = payload
            self.log(f"Site non connecté automatiquement : {message}", "warn")
            if reason == "scope":
                self.emit("site_scope_missing", message=message)
            else:
                self.emit("toast", message=f"Le site n'a pas pu être connecté : {message}", level="warn")
        elif kind == "autologin_failed":
            self.emit("autologin", state="error", message=str(payload))
        elif kind == "publish_progress":
            index, total, name = payload
            self.emit("publish_progress", index=index, total=total, name=name)
        elif kind == "published":
            item_id, result = payload
            item = self.items[item_id]
            ok = result.counter in ("sent", "pending", "probable")
            item._desktop_result = ("sent" if ok else "failed", result.label)  # type: ignore[attr-defined]
            self.log(f"  {item.path.name} : {result.label}", "ok" if ok else "warn")
            self.emit("row_updated", row=self._row(item_id))
        elif kind == "publish_blocked":
            self.upload_blocked = str(payload)
            self.log(f"Lot arrêté : {payload}", "error")
            self.emit("alert", title="Publication refusée par le site", message=str(payload))
        elif kind == "publish_done":
            counters, report_path, stopped = payload
            labels = {"sent": "en ligne", "pending": "en attente de validation", "probable": "probablement publiés",
                      "duplicate": "doublons", "failed": "échecs"}
            summary = ", ".join(f"{labels.get(k, k)} : {v}" for k, v in sorted(counters.items())) or "aucun envoi"
            self.publishing = False
            self.log(("Publication arrêtée" if stopped else "Publication terminée") + f" — {summary}.", "ok")
            self.log(f"Rapport : {report_path}")
            self.emit("publish_done", summary=summary, stopped=stopped, report=str(report_path))
            self._refresh()
        elif kind == "create_progress":
            index, count, name, done, total = payload
            self.emit("create_progress", index=index, count=count, name=name,
                      percent=int(1000 * done / total) / 10 if total else 0,
                      text=f"{core.human_size(done)} / {core.human_size(total)}")
        elif kind == "create_done":
            made, errors, output, sources, library_root = payload
            self.creating = False
            self.tool_busy = ""  # libère le bouton Créer même si un autre outil était en cours
            for created in made:
                self.log(f"Créé : {created.path.name} ({core.human_size(created.size)}, {created.pieces} pièces)", "ok")
            for error in errors:
                self.log(f"Non créé : {error}", "warn")
            parent = str(library_root.parent if library_root else sources[0].parent) if sources else ""
            self.emit("create_done", made=len(made), files=[created.path.name for created in made], errors=errors, output=str(output), data_parent=parent, cancelled=self.create_cancel.is_set())
            self._refresh()
        elif kind == "update_result":
            release, manual = payload
            if release is None:
                if manual:
                    self.emit("update_none", version=core.__version__)
                return
            self.pending_release = release
            self.log(f"Nouvelle version disponible : {release.version}", "ok")
            self.emit("update_available", version=release.version, current=core.__version__,
                      notes=(release.notes or "")[:2000], page=release.page_url,
                      installable=updater.is_frozen() and bool(release.asset_url),
                      system=system.system_name(), asset=release.asset_name or "")
        elif kind == "update_progress":
            self.emit("update_progress", percent=payload)
        elif kind == "update_error":
            self.updating = False
            self.log(str(payload), "error")
            self.emit("update_error", message=str(payload))
        elif kind == "update_installed":
            release, target = payload
            self.updating = False
            self._installed_target = target
            self.log(f"Version {release.version} installée (empreinte vérifiée).", "ok")
            self.emit("update_installed", version=release.version)


# ---------------------------------------------------------------------------
# Fenêtre
# ---------------------------------------------------------------------------


class WebView2Transport(QWebChannelAbstractTransport):
    def __init__(self, window, executable: str) -> None:
        super().__init__(window)
        self.window = window
        self.executable = executable
        self.process = None
        self.outgoing = queue.Queue()
        self.closing = False
        self.fallback = False

        self.received.connect(self._receive)
        self.exited.connect(self._finished)

    received = Signal(bytes)
    exited = Signal()

    def start(self) -> None:
        from base64 import b64encode
        import subprocess

        resource = QFile(":/qtwebchannel/qwebchannel.js")
        if not resource.open(QIODevice.OpenModeFlag.ReadOnly):
            self._finished()
            return
        script = bytes(resource.readAll())
        resource.close()
        script += b"""
        const transport = {
            send: message => chrome.webview.postMessage(JSON.parse(message))
        };
        chrome.webview.addEventListener("message", event => {
            if (transport.onmessage) transport.onmessage({data: event.data});
        });
        window.qt = {webChannelTransport: transport};
        document.addEventListener("DOMContentLoaded", () => {
            document.documentElement.classList.add("native-webview");
        });
        """
        try:
            self.process = subprocess.Popen(
                [self.executable, str(ui_dir())],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
        except OSError:
            self._finished()
            return

        self.outgoing.put(b64encode(script) + b"\n")
        threading.Thread(target=self._write, daemon=True).start()
        threading.Thread(target=self._read, daemon=True).start()
        QTimer.singleShot(20000, self._check_startup)

    def _write(self) -> None:
        with self.process.stdin as pipe:
            try:
                while (payload := self.outgoing.get()) is not None:
                    pipe.write(payload)
                    pipe.flush()
            except OSError:
                pass

    def _read(self) -> None:
        with self.process.stdout as pipe:
            for line in pipe:
                self.received.emit(line.rstrip())
        self.process.wait()
        self.exited.emit()

    def _check_startup(self) -> None:
        if not self.closing and not self.window.ui_ready:
            self.process.kill()

    def sendMessage(self, message: dict) -> None:  # noqa: N802
        if not self.closing:
            self.outgoing.put(json.dumps(message, ensure_ascii=True).encode("ascii") + b"\n")

    def pick_path(self, kind: str, title: str, start: str, filters: str) -> str:
        from base64 import b64encode
        if getattr(self, "_dialog_loop", None) is not None or self.closing:
            return ""
        native_filters = []
        for group in (filters or "Tous les fichiers (*)").split(";;"):
            label, sep, patterns = group.rpartition("(")
            native_filters.extend([label.strip() if sep else group, ";".join(patterns.rstrip(")").split()) if sep else "*.*"])
        values = [title, start, "|".join(native_filters)]
        self._dialog_loop = QEventLoop()
        self._dialog_result = ""
        self._dialog_id = getattr(self, "_dialog_id", 0) + 1
        message = f"dialog:{self._dialog_id}:{kind}:" + ":".join(b64encode(value.encode("utf-8")).decode("ascii") for value in values)
        self.outgoing.put(message.encode("ascii") + b"\n")
        self._dialog_loop.exec()
        self._dialog_loop = None
        return self._dialog_result

    @Slot(bytes)
    def _receive(self, line: bytes) -> None:
        if line.startswith(b"dialog-result:"):
            from base64 import b64decode
            _, identifier, value = line.split(b":", 2)
            if getattr(self, "_dialog_loop", None) is not None and identifier == str(self._dialog_id).encode("ascii"):
                try:
                    self._dialog_result = b64decode(value, validate=True).decode("utf-8")
                except (ValueError, UnicodeError):
                    self._dialog_result = ""
                self._dialog_loop.quit()
            return
        if line == b"close":
            self.window.close()
            return
        try:
            message = json.loads(line)
        except ValueError:
            return
        if isinstance(message, dict):
            self.messageReceived.emit(message, self)

    def shutdown(self) -> None:
        self.closing = True
        self.outgoing.put(None)
        QTimer.singleShot(2000, self._terminate)

    def _terminate(self) -> None:
        if self.process.poll() is None:
            self.process.kill()

    @Slot()
    def _finished(self) -> None:
        if getattr(self, "_dialog_loop", None) is not None:
            self._dialog_loop.quit()
        if self.closing:
            QApplication.instance().quit()
            return
        if self.fallback:
            return
        self.outgoing.put(None)
        self.fallback = True
        self.window.channel.disconnectFrom(self)
        self.window.shell.page().setWebChannel(self.window.channel)
        self.window.setWindowTitle(APP_TITLE + " — moteur classique (WebView2 indisponible)")
        self.window.shell.load(QUrl.fromLocalFile(str(ui_dir() / "index.html")))
        self.window.show()


class DesktopWindow(QMainWindow):
    def __init__(self, self_test: bool = False) -> None:
        super().__init__()
        self.allow_close = False
        self.self_test = self_test
        self.ui_ready = False
        self.setWindowTitle(APP_TITLE)
        self.setWindowFlag(Qt.WindowType.FramelessWindowHint, True)
        self.setMinimumSize(MIN_WIDTH, MIN_HEIGHT)
        icon = ui_dir() / "icone.png"
        if icon.exists():
            self.setWindowIcon(QIcon(str(icon)))

        self.container = QWidget(self)
        self.container.setStyleSheet("background:#07090e;")
        self.setCentralWidget(self.container)

        self.backend = Backend(self)
        self.site_base = core.validate_base_url(self.backend._site()) if self._site_ok() else core.Config().base_url

        # Interface : profil privé, aucune donnée sur le disque.
        self.shell_profile = QWebEngineProfile(self)
        self.shell = QWebEngineView(self.container)
        home = QUrl.fromLocalFile(str(ui_dir() / "index.html"))
        self.shell.setPage(ShellPage(self.shell_profile, home, self.shell))
        self.shell.page().setBackgroundColor(Qt.GlobalColor.transparent)
        self.shell.setContextMenuPolicy(Qt.ContextMenuPolicy.NoContextMenu)
        settings = self.shell.settings()
        settings.setAttribute(QWebEngineSettings.WebAttribute.LocalContentCanAccessRemoteUrls, False)
        settings.setAttribute(QWebEngineSettings.WebAttribute.LocalContentCanAccessFileUrls, True)
        self.channel = QWebChannel(self)
        self.channel.registerObject("backend", self.backend)
        self._inject_webchannel(self.shell.page())
        host = os.environ.get("VELDRA_UPLOAD_WEBVIEW2_HOST")
        self.webview2 = WebView2Transport(self, host) if host else None
        if self.webview2:
            self.channel.connectTo(self.webview2)
        else:
            self.shell.page().setWebChannel(self.channel)
            self.shell.load(home)

        # Site : second profil privé, sans pont vers Python.
        self.site_profile = QWebEngineProfile(self)
        self.site_profile.setHttpUserAgent(self.site_profile.httpUserAgent() + " VeldraUpload/" + core.__version__)
        self.site_profile.downloadRequested.connect(self._refuse_download)
        self.site = QWebEngineView(self.container)
        self.site.setPage(SitePage(self.site_profile, self.site, self))
        site_settings = self.site.settings()
        for attribute in (
            QWebEngineSettings.WebAttribute.JavascriptCanAccessClipboard,
            QWebEngineSettings.WebAttribute.LocalContentCanAccessFileUrls,
            QWebEngineSettings.WebAttribute.ScreenCaptureEnabled,
            QWebEngineSettings.WebAttribute.PluginsEnabled,
        ):
            site_settings.setAttribute(attribute, False)
        self.site.urlChanged.connect(lambda url: self.backend.on_site_url(url.toString()))
        self.site.loadFinished.connect(self._site_loaded)
        self.site.page().loadStarted.connect(lambda: self.backend.emit("site_loading", loading=True))
        self.site.hide()
        self.site_rect = QRect()
        self.site_started = False

        for keys, action in (
            ("F11", self.toggle_fullscreen),
            ("Escape", self._escape),
            ("Ctrl+Q", self.close),
        ):
            QShortcut(QKeySequence(keys), self, activated=action)

    def _site_ok(self) -> bool:
        try:
            core.validate_base_url(self.backend._site())
            return True
        except SystemExit:
            return False

    @staticmethod
    def _inject_webchannel(page: QWebEnginePage) -> None:
        resource = QFile(":/qtwebchannel/qwebchannel.js")
        if not resource.open(QIODevice.OpenModeFlag.ReadOnly):
            return
        source = bytes(resource.readAll()).decode("utf-8")
        resource.close()
        script = QWebEngineScript()
        script.setName("qwebchannel")
        script.setSourceCode(source)
        script.setInjectionPoint(QWebEngineScript.InjectionPoint.DocumentCreation)
        script.setWorldId(QWebEngineScript.ScriptWorldId.MainWorld)
        script.setRunsOnSubFrames(False)
        page.scripts().insert(script)

    def _refuse_download(self, download) -> None:
        download.cancel()
        self.backend.toast("Les téléchargements se font depuis votre navigateur habituel.", "warn")

    def _site_loaded(self, ok: bool) -> None:
        self.backend.emit("site_loading", loading=False, ok=ok)
        # Seule la balise publique <meta name="veldra-session"> est lue, dans
        # un monde JavaScript isolé de celui du site.
        self.site.page().runJavaScript(
            "(document.querySelector('meta[name=\"veldra-session\"]')||{}).content||''",
            QWebEngineScript.ScriptWorldId.ApplicationWorld,
            lambda value: self.backend.on_site_session(str(value or "")),
        )

    # ------------------------------------------------------------- géométrie

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self.shell.setGeometry(self.container.rect())
        self.backend.emit("window_state", maximized=self.isMaximized(), fullscreen=self.isFullScreen())

    def changeEvent(self, event) -> None:  # noqa: N802
        super().changeEvent(event)
        if hasattr(self, "backend"):
            self.backend.emit("window_state", maximized=self.isMaximized(), fullscreen=self.isFullScreen())

    def place_site(self, rect: QRect, visible: bool) -> None:
        self.site_rect = rect
        if not visible or rect.width() < 50 or rect.height() < 50:
            self.site.hide()
            return
        if not self.site_started:
            self.site_started = True
            self.site.load(QUrl(self.site_base + "/"))
        self.site.setGeometry(rect)
        self.site.show()
        self.site.raise_()

    def site_load(self, url: str) -> None:
        self.site_started = True
        self.site.load(QUrl(url))

    def site_open_session(self, site: str, code: str) -> None:
        """Ouvre la session du site par POST, avec l'en-tête de l'application."""
        from urllib.parse import urlencode

        request = QWebEngineHttpRequest(QUrl(site.rstrip("/") + applogin.OPEN_SESSION_PATH),
                                        QWebEngineHttpRequest.Method.Post)
        request.setHeader(applogin.OPEN_SESSION_HEADER.encode("ascii"), b"session")
        request.setHeader(b"Content-Type", b"application/x-www-form-urlencoded")
        request.setPostData(urlencode({"code": code}).encode("ascii"))
        self.site_started = True
        self.site.load(request)

    def site_forget_session(self) -> None:
        self.site_profile.cookieStore().deleteAllCookies()
        if self.site_started:
            self.site_load(self.site_base + "/connexion")

    def site_command(self, command: str) -> None:
        if command == "back":
            self.site.back()
        elif command == "forward":
            self.site.forward()
        elif command == "reload":
            self.site.reload()
        elif command == "home":
            self.site_load(self.site_base + "/")
        elif command == "login":
            self.site_load(self.site_base + "/connexion")
        elif command == "external":
            QDesktopServices.openUrl(self.site.url())

    def toggle_fullscreen(self) -> None:
        if self.isFullScreen():
            self.showMaximized() if getattr(self, "_was_maximized", False) else self.showNormal()
        else:
            self._was_maximized = self.isMaximized()
            self.showFullScreen()

    def _escape(self) -> None:
        if self.isFullScreen():
            self.toggle_fullscreen()
        else:
            self.backend.emit("escape")

    def closeEvent(self, event) -> None:  # noqa: N802
        if self.backend.publishing or self.backend.creating or self.backend.scanning or self.backend.tool_busy:
            event.ignore()
            if not self.allow_close:
                self.backend.emit("confirm_quit")
            return
        self.backend.save_prefs()
        self.backend.scan_cancel.set()
        self.backend.seedbox.close()
        self.backend._clear_stage()
        self.site.setPage(None)
        self.shell.setPage(None)
        super().closeEvent(event)
        if event.isAccepted() and self.webview2 and not self.webview2.fallback:
            self.webview2.shutdown()

    @Slot()
    def force_close(self) -> None:
        if self.allow_close:
            return
        self.allow_close = True
        self.backend.emit("quit_waiting")
        self._finish_close()

    def _finish_close(self) -> None:
        if self.backend.creating or self.backend.publishing or self.backend.scanning or self.backend.tool_busy:
            QTimer.singleShot(150, self._finish_close)
        else:
            self.close()


def _place_first_window(window: DesktopWindow, fullscreen: bool) -> None:
    screen = QGuiApplication.primaryScreen()
    if fullscreen:
        window.showFullScreen()
        return
    if screen is not None:
        area = screen.availableGeometry()
        width = max(MIN_WIDTH, int(area.width() * 0.88))
        height = max(MIN_HEIGHT, int(area.height() * 0.88))
        width, height = min(width, area.width()), min(height, area.height())
        window.resize(width, height)
        window.move(area.center() - QPoint(width // 2, height // 2))
    window.show()


def _hide_own_console() -> None:
    """Windows : cache la console ouverte par l'exécutable lui-même.

    L'exécutable reste une application console pour que la ligne de commande
    fonctionne depuis un terminal. Lancé d'un double-clic, Windows lui ouvre
    une console vide : on la cache. Lancé depuis un terminal (la console
    est partagée avec d'autres processus), on n'y touche pas.
    """
    if not system.is_windows():
        return
    try:
        import ctypes

        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        processes = (ctypes.c_uint32 * 4)()
        if kernel32.GetConsoleProcessList(processes, 4) == 1:
            window = kernel32.GetConsoleWindow()
            if window:
                ctypes.windll.user32.ShowWindow(window, 0)  # type: ignore[attr-defined]
    except Exception:  # noqa: BLE001 - jamais bloquant
        pass


def self_test(timeout: float = 45.0) -> int:
    """Vérifie que l'interface s'ouvre et que la page parle à Python (CI)."""
    os.environ.setdefault("QTWEBENGINE_CHROMIUM_FLAGS", "--disable-gpu")
    app = QApplication.instance() or QApplication(sys.argv[:1])
    window = DesktopWindow(self_test=True)
    window.resize(MIN_WIDTH, MIN_HEIGHT)
    window.show()
    started = time.monotonic()
    result = {"code": 1}

    def poll() -> None:
        if window.ui_ready:
            result["code"] = 0
            print("Interface bureau : OK", flush=True)
        elif time.monotonic() - started < timeout:
            QTimer.singleShot(200, poll)
            return
        else:
            print("Interface bureau : la page ne répond pas", file=sys.stderr, flush=True)
        window.allow_close = True
        window.close()
        app.quit()

    QTimer.singleShot(200, poll)
    app.exec()
    return result["code"]


def launch_desktop(initial_dir: Optional[Path] = None, visibility: Optional[str] = None) -> int:
    core.configure_stdout()
    _hide_own_console()
    # Chromium : pas de bac à sable GPU capricieux sur les vieux pilotes, et
    # une échelle correcte sur les écrans haute densité.
    os.environ.setdefault("QTWEBENGINE_CHROMIUM_FLAGS", "--disable-logging")
    if sys.platform == "win32" and getattr(sys, "frozen", False):
        webview_host = Path(sys._MEIPASS) / "webview2" / "UploadHost.exe"
        if webview_host.is_file():
            os.environ.setdefault("VELDRA_UPLOAD_WEBVIEW2_HOST", str(webview_host))
            os.environ.setdefault("VELDRA_UPLOAD_WEBVIEW2_SITE", "1")
    QApplication.setApplicationName(APP_TITLE)
    QApplication.setOrganizationName("Veldra")
    app = QApplication.instance() or QApplication(sys.argv)
    window = DesktopWindow()
    if initial_dir and Path(initial_dir).is_dir():
        window.backend.prefs["folder"] = str(initial_dir)
        window.backend.prefs["explorer_path"] = str(initial_dir)
    if visibility in VISIBILITY_LABELS:
        window.backend.prefs["visibility"] = visibility
    prefs = window.backend.prefs
    first_run = not prefs.get("launched_before")
    if window.webview2:
        window.webview2.start()
    else:
        _place_first_window(window, bool(prefs.get("fullscreen_on_start")) and not first_run)
    return app.exec()


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Veldra Upload — interface bureau.")
    parser.add_argument("folder", nargs="?", type=Path, help="Dossier de .torrent à préremplir.")
    ns = parser.parse_args()
    sys.exit(launch_desktop(ns.folder))
