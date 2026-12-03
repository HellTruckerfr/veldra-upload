#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Ce qui change d'un système à l'autre, au même endroit.

Veldra Upload tourne sous Windows et sous Linux (et macOS depuis les
sources). L'interface est la même partout ; ce module lui donne ce qui
diffère :

* les **emplacements** proposés par l'explorateur (dossier personnel,
  Bureau, Téléchargements, lecteurs C:\\ D:\\… sous Windows, disques montés
  dans /mnt, /media, /run/media sous Linux) ;
* les **clients BitTorrent installés** (qBittorrent, Transmission, Deluge…)
  et leur dossier de téléchargement, pour préremplir le dossier des données ;
* l'**ouverture d'un dossier** dans l'explorateur du système ;
* le **nom de l'appareil** donné au jeton créé par la connexion automatique,
  volontairement vague (« PC Linux ») : rien qui identifie la machine.

Aucune fonction ne lance de réseau ; toutes tolèrent un système inattendu.
"""

from __future__ import annotations

import configparser
import json
import os
import shutil
import string
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional


def is_windows() -> bool:
    return sys.platform.startswith("win")


def is_macos() -> bool:
    return sys.platform == "darwin"


def system_name() -> str:
    if is_windows():
        return "Windows"
    if is_macos():
        return "macOS"
    if sys.platform.startswith("linux"):
        return "Linux"
    return sys.platform


def device_label() -> str:
    """Nom donné au jeton : le système seulement, jamais le nom de la machine."""
    return f"PC {system_name()}"


# ---------------------------------------------------------------------------
# Emplacements
# ---------------------------------------------------------------------------


@dataclass
class Place:
    label: str
    path: str
    kind: str  # home, desktop, downloads, documents, videos, drive, mount, client
    detail: str = ""

    def as_dict(self) -> dict:
        return {"label": self.label, "path": self.path, "kind": self.kind, "detail": self.detail}


def _xdg_user_dir(name: str) -> Optional[Path]:
    """Dossiers « Bureau », « Téléchargements »… localisés de Linux."""
    config = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "user-dirs.dirs"
    try:
        for line in config.read_text(encoding="utf-8").splitlines():
            if line.startswith(f"XDG_{name}_DIR="):
                value = line.split("=", 1)[1].strip().strip('"')
                return Path(value.replace("$HOME", str(Path.home())))
    except OSError:
        pass
    return None


def _windows_drives() -> list[Path]:
    drives: list[Path] = []
    try:
        import ctypes

        bitmask = ctypes.windll.kernel32.GetLogicalDrives()  # type: ignore[attr-defined]
        for index, letter in enumerate(string.ascii_uppercase):
            if bitmask & (1 << index):
                drives.append(Path(f"{letter}:\\"))
    except Exception:  # noqa: BLE001 - jamais bloquant
        for letter in "CDEFGH":
            if Path(f"{letter}:\\").exists():
                drives.append(Path(f"{letter}:\\"))
    return drives


def _linux_mounts() -> list[tuple[Path, str]]:
    """Disques montés par l'utilisateur (pas /proc, /sys, ni les montages système)."""
    found: list[tuple[Path, str]] = []
    seen: set[str] = set()
    try:
        lines = Path("/proc/mounts").read_text(encoding="utf-8").splitlines()
    except OSError:
        lines = []
    for line in lines:
        parts = line.split()
        if len(parts) < 3:
            continue
        mount = parts[1].replace("\\040", " ")
        fstype = parts[2]
        if not mount.startswith(("/mnt/", "/media/", "/run/media/", "/srv/", str(Path.home()) + "/")):
            continue
        if mount.startswith(str(Path.home()) + "/.") or fstype in ("tmpfs", "proc", "sysfs", "autofs"):
            continue
        if mount in seen:
            continue
        seen.add(mount)
        detail = "réseau" if fstype.startswith(("fuse.sshfs", "nfs", "cifs", "smb")) else fstype
        found.append((Path(mount), detail))
    return found


def places() -> list[Place]:
    home = Path.home()
    result: list[Place] = [Place("Dossier personnel", str(home), "home")]

    if is_windows():
        candidates = [
            ("Bureau", home / "Desktop", "desktop"),
            ("Téléchargements", home / "Downloads", "downloads"),
            ("Documents", home / "Documents", "documents"),
            ("Vidéos", home / "Videos", "videos"),
        ]
    else:
        candidates = [
            ("Bureau", _xdg_user_dir("DESKTOP") or home / "Bureau", "desktop"),
            ("Téléchargements", _xdg_user_dir("DOWNLOAD") or home / "Téléchargements", "downloads"),
            ("Documents", _xdg_user_dir("DOCUMENTS") or home / "Documents", "documents"),
            ("Vidéos", _xdg_user_dir("VIDEOS") or home / "Vidéos", "videos"),
        ]
    for label, path, kind in candidates:
        if path.is_dir() and path != home:
            result.append(Place(label, str(path), kind))

    for client in torrent_clients():
        if client.download_dir and Path(client.download_dir).is_dir():
            result.append(Place(client.name, client.download_dir, "client", "téléchargements"))

    if is_windows():
        for drive in _windows_drives():
            result.append(Place(f"Disque {str(drive)[:2]}", str(drive), "drive"))
    else:
        for mount, detail in _linux_mounts():
            result.append(Place(mount.name or str(mount), str(mount), "mount", detail))
        if not is_macos():
            result.append(Place("Racine du système", "/", "drive"))

    # Pas de doublon : un client qui télécharge dans ~/Téléchargements reste
    # utile (son nom renseigne), mais le même chemin n'apparaît qu'une fois
    # par libellé.
    unique: list[Place] = []
    seen: set[tuple[str, str]] = set()
    for place in result:
        key = (place.label, place.path)
        if key not in seen:
            seen.add(key)
            unique.append(place)
    return unique


# ---------------------------------------------------------------------------
# Clients BitTorrent
# ---------------------------------------------------------------------------


@dataclass
class TorrentClient:
    name: str
    installed: bool
    download_dir: str = ""
    webui: str = ""
    notes: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {
            "name": self.name, "installed": self.installed, "download_dir": self.download_dir,
            "webui": self.webui,
        }


def _appdata() -> Path:
    return Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming")


def _config_home() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")


def _qbittorrent() -> Optional[TorrentClient]:
    if is_windows():
        conf = _appdata() / "qBittorrent" / "qBittorrent.ini"
        exe_candidates = [
            Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "qBittorrent" / "qbittorrent.exe",
            Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "qBittorrent" / "qbittorrent.exe",
        ]
        installed = any(p.exists() for p in exe_candidates) or conf.exists()
    else:
        conf = _config_home() / "qBittorrent" / "qBittorrent.conf"
        flatpak = Path.home() / ".var/app/org.qbittorrent.qBittorrent/config/qBittorrent/qBittorrent.conf"
        if not conf.exists() and flatpak.exists():
            conf = flatpak
        installed = bool(shutil.which("qbittorrent") or shutil.which("qbittorrent-nox")) or conf.exists()
    if not installed:
        return None

    client = TorrentClient("qBittorrent", True)
    parser = configparser.RawConfigParser(strict=False)
    try:
        parser.read(conf, encoding="utf-8")
    except (configparser.Error, OSError, UnicodeDecodeError):
        return client
    for section, key in (("BitTorrent", "Session\\DefaultSavePath"), ("Preferences", "Downloads\\SavePath")):
        try:
            value = parser.get(section, key)
        except (configparser.Error, KeyError):
            continue
        if value:
            client.download_dir = os.path.expanduser(value.replace("/", os.sep) if is_windows() else value)
            break
    try:
        if parser.get("Preferences", "WebUI\\Enabled").lower() == "true":
            port = parser.get("Preferences", "WebUI\\Port", fallback="8080")
            client.webui = f"http://127.0.0.1:{port}"
    except (configparser.Error, KeyError):
        pass
    if not client.download_dir:
        default = Path.home() / ("Downloads" if is_windows() else "Téléchargements")
        if default.is_dir():
            client.download_dir = str(default)
    return client


def _transmission() -> Optional[TorrentClient]:
    if is_windows():
        conf_dirs = [Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "transmission"]
        installed = Path(os.environ.get("ProgramFiles", r"C:\Program Files"), "Transmission").exists()
    else:
        conf_dirs = [_config_home() / "transmission", _config_home() / "transmission-daemon"]
        installed = bool(shutil.which("transmission-gtk") or shutil.which("transmission-qt")
                         or shutil.which("transmission-daemon"))
    installed = installed or any((d / "settings.json").exists() for d in conf_dirs)
    if not installed:
        return None
    client = TorrentClient("Transmission", True)
    for directory in conf_dirs:
        try:
            data = json.loads((directory / "settings.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(data, dict) and data.get("download-dir"):
            client.download_dir = str(data["download-dir"])
            break
    return client


def _deluge() -> Optional[TorrentClient]:
    conf = (_appdata() / "deluge" / "core.conf") if is_windows() else (_config_home() / "deluge" / "core.conf")
    installed = conf.exists() or bool(shutil.which("deluge") or shutil.which("deluged"))
    if not installed:
        return None
    client = TorrentClient("Deluge", True)
    try:
        text = conf.read_text(encoding="utf-8")
        # core.conf : deux objets JSON à la suite (version, puis réglages).
        second = text[text.index("}") + 1:]
        data = json.loads(second)
        if isinstance(data, dict) and data.get("download_location"):
            client.download_dir = str(data["download_location"])
    except (OSError, ValueError):
        pass
    return client


def _simple(name: str, linux_bins: tuple[str, ...], windows_dirs: tuple[str, ...]) -> Optional[TorrentClient]:
    if is_windows():
        bases = [os.environ.get("ProgramFiles", r"C:\Program Files"), os.environ.get("APPDATA", "")]
        installed = any(base and Path(base, sub).exists() for base in bases for sub in windows_dirs)
    else:
        installed = any(shutil.which(binary) for binary in linux_bins)
    return TorrentClient(name, True) if installed else None


def torrent_clients() -> list[TorrentClient]:
    found: list[TorrentClient] = []
    for probe in (
        _qbittorrent,
        _transmission,
        _deluge,
        lambda: _simple("µTorrent", (), ("uTorrent",)),
        lambda: _simple("BiglyBT", ("biglybt",), ("BiglyBT",)),
        lambda: _simple("rTorrent", ("rtorrent",), ()),
        lambda: _simple("KTorrent", ("ktorrent",), ()),
    ):
        try:
            client = probe()
        except Exception:  # noqa: BLE001 - un client mal configuré ne bloque rien
            client = None
        if client is not None:
            found.append(client)
    return found


def suggested_data_dir() -> str:
    """Dossier des données le plus probable : celui du premier client trouvé."""
    for client in torrent_clients():
        if client.download_dir and Path(client.download_dir).is_dir():
            return client.download_dir
    return ""


# ---------------------------------------------------------------------------
# Explorateur
# ---------------------------------------------------------------------------

VIDEO = {".mkv", ".mp4", ".avi", ".m4v", ".mov", ".wmv", ".ts", ".m2ts", ".webm"}
AUDIO = {".mp3", ".flac", ".ogg", ".m4a", ".wav", ".opus", ".aac"}
IMAGE = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp"}
ARCHIVE = {".zip", ".rar", ".7z", ".tar", ".gz", ".xz", ".iso"}
TEXT = {".nfo", ".txt", ".md", ".srt", ".sub", ".ass", ".csv", ".json"}


def file_kind(path: Path, is_dir: bool) -> str:
    if is_dir:
        return "folder"
    suffix = path.suffix.lower()
    if suffix == ".torrent":
        return "torrent"
    if suffix in VIDEO:
        return "video"
    if suffix in AUDIO:
        return "audio"
    if suffix in IMAGE:
        return "image"
    if suffix in ARCHIVE:
        return "archive"
    if suffix in TEXT:
        return "text"
    if suffix in (".exe", ".msi", ".appimage", ".deb", ".rpm", ".sh"):
        return "program"
    return "file"


def list_directory(path: str, show_hidden: bool = False, limit: int = 3000) -> dict:
    """Contenu d'un dossier pour l'explorateur : dossiers d'abord, puis fichiers."""
    folder = Path(path).expanduser()
    try:
        folder = folder.resolve()
    except OSError:
        pass
    if not folder.is_dir():
        return {"path": str(folder), "error": "Dossier introuvable.", "entries": [], "parent": None}
    entries: list[dict] = []
    error = ""
    truncated = False
    try:
        with os.scandir(folder) as iterator:
            for entry in iterator:
                if not show_hidden and (entry.name.startswith(".") or entry.name in ("desktop.ini", "Thumbs.db")):
                    continue
                if len(entries) >= limit:
                    truncated = True
                    break
                try:
                    is_dir = entry.is_dir()
                    stat = entry.stat()
                    size = 0 if is_dir else stat.st_size
                    modified = stat.st_mtime
                except OSError:
                    is_dir, size, modified = False, 0, 0
                entries.append({
                    "name": entry.name,
                    "path": entry.path,
                    "dir": is_dir,
                    "size": size,
                    "modified": modified,
                    "kind": file_kind(Path(entry.name), is_dir),
                })
    except PermissionError:
        error = "Accès refusé à ce dossier."
    except OSError as exc:
        error = f"Lecture impossible : {exc.__class__.__name__}"
    entries.sort(key=lambda e: (not e["dir"], e["name"].casefold()))
    parent = str(folder.parent) if folder.parent != folder else None
    return {
        "path": str(folder),
        "parent": parent,
        "entries": entries,
        "error": error,
        "truncated": truncated,
        "torrents": sum(1 for e in entries if e["kind"] == "torrent"),
        "crumbs": _crumbs(folder),
    }


def _crumbs(folder: Path) -> list[dict]:
    parts = []
    current = folder
    while True:
        label = current.name or str(current)
        parts.append({"label": label, "path": str(current)})
        if current.parent == current:
            break
        current = current.parent
    return list(reversed(parts))


def open_in_file_manager(path: str) -> bool:
    """Ouvre le dossier (ou montre le fichier) dans l'explorateur du système."""
    target = Path(path)
    try:
        if is_windows():
            if target.is_file():
                subprocess.Popen(["explorer", "/select,", str(target)])  # noqa: S603,S607
            else:
                os.startfile(str(target))  # type: ignore[attr-defined]  # noqa: S606
            return True
        folder = target if target.is_dir() else target.parent
        opener = "open" if is_macos() else shutil.which("xdg-open")
        if opener:
            subprocess.Popen([opener, str(folder)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)  # noqa: S603
            return True
    except OSError:
        pass
    return False
