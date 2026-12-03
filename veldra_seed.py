#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Vérification du seed avant publication.

Le site refuse (ou laisse en attente) un torrent que personne ne partage. Avant
l'envoi, le tracker ne connaît pas encore le torrent : la vérification se fait
donc en local, de deux façons complémentaires.

1. **Données présentes** : les fichiers décrits par le .torrent existent dans
   le dossier des données, avec la bonne taille, et les pièces correspondent à
   leurs empreintes SHA-1 (contrôle d'un échantillon en mode « rapide », de
   toutes les pièces en mode « complet »).
2. **Client BitTorrent** (facultatif) : qBittorrent, par son interface Web,
   confirme que le torrent est chargé, complet et en partage.

Après l'envoi, le client peut aussi demander au site combien de seeders le
tracker voit (voir `veldra_upload.check_seeders_after_upload`).
"""

from __future__ import annotations

import hashlib
import http.cookiejar
import ipaddress
import json
import os
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

SEED_MODES = ("off", "fichiers", "rapide", "complet")
SAMPLE_PIECES = 8

# États qBittorrent où le torrent est complet et proposé aux autres.
QBT_SEEDING_STATES = {"uploading", "stalledUP", "forcedUP", "queuedUP", "checkingUP"}


class SeedError(ValueError):
    """Le torrent n'est pas en état d'être partagé : il ne faut pas l'envoyer."""


def normalize_mode(value: Any) -> str:
    text = str(value or "off").strip().lower()
    aliases = {
        "": "off", "off": "off", "non": "off", "aucune": "off", "false": "off",
        "fichiers": "fichiers", "files": "fichiers", "tailles": "fichiers",
        "rapide": "rapide", "quick": "rapide", "on": "rapide", "true": "rapide",
        "complet": "complet", "full": "complet", "complete": "complet",
    }
    if text not in aliases:
        raise ValueError(f"mode de vérification du seed inconnu : {value!r} (off, fichiers, rapide, complet)")
    return aliases[text]


# ---------------------------------------------------------------------------
# Données sur le disque
# ---------------------------------------------------------------------------


def _content_root(meta: Any, data_dir: Path) -> Path:
    """Dossier (ou fichier) des données de ce torrent dans `data_dir`.

    Accepte le dossier de téléchargement (qui contient `Nom/` ou `Nom.mkv`) et,
    pour un torrent multi-fichiers, le dossier du contenu lui-même.
    """
    candidate = data_dir / meta.root_name
    if candidate.exists():
        return candidate
    if meta.multi_file and data_dir.name == meta.root_name:
        return data_dir
    return candidate


def _file_paths(meta: Any, data_dir: Path) -> list[tuple[Optional[Path], int]]:
    """Chemins sur le disque ; None pour un fichier de remplissage (zéros)."""
    root = _content_root(meta, data_dir)
    if not meta.multi_file:
        return [(root, meta.files[0][1])]
    pads = getattr(meta, "pad_indices", frozenset())
    return [
        (None if index in pads else root.joinpath(*segments), length)
        for index, (segments, length) in enumerate(meta.files)
    ]


def _check_sizes(files: list[tuple[Optional[Path], int]]) -> None:
    missing: list[str] = []
    wrong: list[str] = []
    for path, length in files:
        if path is None:
            continue
        try:
            info = path.stat()
        except OSError:
            missing.append(path.name)
            continue
        if not path.is_file():
            missing.append(path.name)
        elif info.st_size != length:
            wrong.append(f"{path.name} ({info.st_size} o au lieu de {length})")
    if missing:
        more = f" (+{len(missing) - 3} autres)" if len(missing) > 3 else ""
        raise SeedError(f"données absentes : {', '.join(missing[:3])}{more}")
    if wrong:
        more = f" (+{len(wrong) - 3} autres)" if len(wrong) > 3 else ""
        raise SeedError(f"données incomplètes : {', '.join(wrong[:3])}{more}")


def _piece_indices(count: int, mode: str) -> list[int]:
    if mode == "complet" or count <= SAMPLE_PIECES:
        return list(range(count))
    step = (count - 1) / (SAMPLE_PIECES - 1)
    return sorted({round(i * step) for i in range(SAMPLE_PIECES)})


def _read_span(files: list[tuple[Optional[Path], int]], offset: int, length: int, handles: dict) -> bytes:
    """Lit `length` octets à la position `offset` du contenu concaténé."""
    chunks: list[bytes] = []
    position = 0
    for path, size in files:
        end = position + size
        if length <= 0:
            break
        if offset < end and size > 0:
            start_in_file = max(0, offset - position)
            take = min(size - start_in_file, length)
            if path is None:
                data = bytes(take)  # remplissage BEP 47 : des zéros
            else:
                handle = handles.get(path)
                if handle is None:
                    handle = handles[path] = path.open("rb")
                handle.seek(start_in_file)
                data = handle.read(take)
            chunks.append(data)
            offset += take
            length -= take
        position = end
    return b"".join(chunks)


def verify_local_data(meta: Any, data_dir: Path, mode: str) -> str:
    """Vérifie les données ; retourne un résumé ou lève SeedError."""
    if mode == "off":
        return ""
    if not data_dir.is_dir():
        raise SeedError(f"dossier des données introuvable : {data_dir}")

    files = _file_paths(meta, data_dir)
    _check_sizes(files)
    if mode == "fichiers":
        return "données présentes (tailles conformes)"

    indices = _piece_indices(meta.piece_count, mode)
    handles: dict = {}
    try:
        for index in indices:
            offset = index * meta.piece_length
            length = min(meta.piece_length, meta.size - offset)
            data = _read_span(files, offset, length, handles)
            expected = meta.pieces[index * 20:(index + 1) * 20]
            if len(data) != length or hashlib.sha1(data).digest() != expected:
                raise SeedError(
                    f"données différentes du .torrent (pièce {index + 1}/{meta.piece_count} incorrecte)"
                )
    except OSError as exc:
        raise SeedError(f"lecture des données impossible : {exc}") from exc
    finally:
        for handle in handles.values():
            handle.close()

    scope = "toutes les pièces" if len(indices) == meta.piece_count else f"{len(indices)} pièces contrôlées"
    return f"données vérifiées ({scope})"


# ---------------------------------------------------------------------------
# qBittorrent (interface Web), facultatif
# ---------------------------------------------------------------------------


def validate_client_url(url: str) -> str:
    """https partout ; http seulement sur la machine locale ou le réseau privé."""
    cleaned = str(url).strip().rstrip("/")
    parts = urllib.parse.urlparse(cleaned)
    host = (parts.hostname or "").lower()
    if not host:
        raise SeedError(f"adresse qBittorrent invalide : {url!r}")
    if parts.scheme == "https":
        return cleaned
    if parts.scheme == "http":
        if host == "localhost":
            return cleaned
        try:
            address = ipaddress.ip_address(host)
        except ValueError:
            address = None
        if address is not None and (address.is_loopback or address.is_private):
            return cleaned
    raise SeedError("adresse qBittorrent refusée : https, ou http sur la machine ou le réseau local uniquement")


class QBittorrent:
    """Accès minimal en lecture à l'interface Web de qBittorrent."""

    def __init__(self, url: str, username: str = "", password: str = "", timeout: float = 15) -> None:
        self.url = validate_client_url(url)
        self.username = username
        self.password = password
        self.timeout = timeout
        self._jar = http.cookiejar.CookieJar()
        self._opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self._jar))
        self._logged_in = False

    def _call(self, path: str, data: Optional[dict] = None) -> tuple[int, bytes]:
        body = urllib.parse.urlencode(data).encode() if data is not None else None
        request = urllib.request.Request(
            self.url + path, data=body,
            # qBittorrent exige un Referer/Origin cohérent pour ses protections CSRF.
            headers={"Referer": self.url, "Origin": self.url},
        )
        try:
            with self._opener.open(request, timeout=self.timeout) as response:
                return response.status, response.read()
        except urllib.error.HTTPError as exc:
            return exc.code, b""
        except (urllib.error.URLError, OSError) as exc:
            raise SeedError(f"qBittorrent injoignable : {getattr(exc, 'reason', exc)}") from exc

    def login(self) -> None:
        if self._logged_in:
            return
        if self.username or self.password:
            status, payload = self._call(
                "/api/v2/auth/login", {"username": self.username, "password": self.password}
            )
            if status != 200 or payload.strip() != b"Ok.":
                raise SeedError("qBittorrent : identifiant ou mot de passe refusé")
        self._logged_in = True

    def torrent(self, info_hash: str) -> Optional[dict]:
        self.login()
        status, payload = self._call("/api/v2/torrents/info?" + urllib.parse.urlencode({"hashes": info_hash}))
        if status == 403:
            raise SeedError("qBittorrent refuse l'accès : renseignez l'identifiant et le mot de passe")
        if status != 200:
            raise SeedError(f"qBittorrent a répondu HTTP {status}")
        try:
            items = json.loads(payload.decode("utf-8"))
        except (ValueError, UnicodeDecodeError) as exc:
            raise SeedError("réponse de qBittorrent illisible") from exc
        return items[0] if isinstance(items, list) and items else None

    def check_seeding(self, info_hash: str) -> str:
        item = self.torrent(info_hash)
        if item is None:
            raise SeedError("pas en seed : torrent absent de qBittorrent")
        progress = float(item.get("progress") or 0)
        state = str(item.get("state") or "")
        if progress < 1:
            raise SeedError(f"pas en seed : téléchargé à {progress * 100:.1f} % dans qBittorrent")
        if state not in QBT_SEEDING_STATES:
            raise SeedError(f"pas en seed : torrent « {state} » dans qBittorrent (en pause ou en erreur ?)")
        return "en seed dans qBittorrent"


@dataclass
class SeedSettings:
    mode: str = "off"
    data_dir: Optional[Path] = None
    client: Optional[QBittorrent] = None

    @property
    def enabled(self) -> bool:
        return (self.mode != "off" and self.data_dir is not None) or self.client is not None


def check_seed(meta: Any, settings: SeedSettings) -> str:
    """Toutes les vérifications demandées ; lève SeedError au premier échec."""
    notes: list[str] = []
    if settings.mode != "off" and settings.data_dir is not None:
        notes.append(verify_local_data(meta, settings.data_dir, settings.mode))
    if settings.client is not None:
        notes.append(settings.client.check_seeding(meta.info_hash))
    return " ; ".join(note for note in notes if note)
