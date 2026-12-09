#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Client d'upload en masse pour Veldra.

Il utilise l'endpoint officiel de l'API v1 :

    POST /api/v1/torrents        (multipart/form-data)

Cet endpoint n'existe que si le serveur l'a activé :

    API_TORRENT_SUBMISSION=true      (dans le .env du site)

et si le porteur du jeton détient la permission `torrent.upload`.

Le jeton personnel se crée dans : Réglages → Accès et API, avec la portée « upload ».
Il commence par `atlas_` et doit être passé en `Authorization: Bearer …`
(l'endpoint refuse volontairement le jeton dans l'URL ou dans X-Api-Token).

Le script, pour chaque fichier `.torrent` :

  1. lit les métadonnées du torrent (bencode) : nom, taille, nombre de fichiers,
     info_hash, torrent privé ou public ;
  2. choisit un titre (métadonnée du torrent, CSV, ou nom de fichier) ;
  3. choisit une catégorie (override CLI, CSV, règles par mot-clé, défaut) ;
  4. construit une description (CSV, fichier `.txt` voisin, ou gabarit) ;
  5. joint le `.nfo` et les captures d'écran voisines s'il y en a ;
  6. envoie le tout à l'API et enregistre le résultat dans un état local pour
     pouvoir reprendre un import interrompu sans redoubler les publications.

Aucune dépendance : bibliothèque standard uniquement (Python 3.9+).

Par défaut, rien n'est envoyé : le client simule. La publication réelle
demande `--envoyer`, puis une confirmation (ou `--oui`).

Exemples :

    python3 veldra_upload.py --dir ./torrents                      # simulation
    python3 veldra_upload.py --dir ./torrents --category films --envoyer
    python3 veldra_upload.py --dir ./torrents --csv uploads.csv --envoyer

    # Vérifier le jeton et lister les catégories connues du site
    python3 veldra_upload.py --list-categories
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import http.client
import json
import mimetypes
import os
import re
import socket
import stat
import sys
import tempfile
import time
import unicodedata
import urllib.error
import urllib.request
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Optional
from urllib.parse import urlparse

import veldra_attrs as attrs
import veldra_seed as seed
import veldra_tmdb as tmdb
import veldra_meta as meta_module

# ---------------------------------------------------------------------------
# Constantes
# ---------------------------------------------------------------------------

__version__ = "2.1.11"

USER_AGENT = f"VeldraUpload/{__version__} (+client API Veldra)"

# Le serveur refuse une description de moins de 20 caractères (et de plus de
# 20 000) : on le vérifie avant l'envoi pour ne pas gaspiller une requête.
DESCRIPTION_MIN_LENGTH = 20
DESCRIPTION_MAX_LENGTH = 20_000

# Seuls ces hôtes peuvent être joints en http simple (développement local) :
# partout ailleurs, le jeton ne voyage qu'en https.
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}
STATE_VERSION = 1

IMAGE_EXTENSIONS = (".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp")

# Statuts de l'API qui justifient une nouvelle tentative.
RETRYABLE_STATUS = {429, 500, 502, 503, 504}

# Catégories connues du dépôt, utilisées uniquement en mode hors-ligne (démo,
# prévisualisation) : les identifiants réels sont toujours relus depuis l'API
# avant un envoi.
OFFLINE_CATEGORY_IDS: dict[str, int] = {
    "films": 1,
    "series": 2,
    "musique": 3,
    "jeux-video": 4,
    "logiciels": 5,
    "livres-bd": 6,
    "xxx": 7,
    "autres": 8,
    "client-atlastorrent": 9,
}

# Filtre de visibilité : un torrent est « privé » quand son bloc `info`
# contient `private: 1`, sinon il est public.
VISIBILITIES = ("all", "private", "public")
VISIBILITY_LABELS = {
    "all": "tous",
    "private": "privés uniquement",
    "public": "publics uniquement",
}


def normalize_visibility(value: str) -> str:
    """Accepte les formes françaises et anglaises, retourne une valeur canonique."""
    cleaned = str(value).strip().lower()
    aliases = {
        "all": "all",
        "tous": "all",
        "tout": "all",
        "private": "private",
        "prive": "private",
        "privé": "private",
        "prives": "private",
        "privés": "private",
        "public": "public",
        "publics": "public",
        "publique": "public",
        "publiques": "public",
    }
    if cleaned not in aliases:
        raise ValueError(
            f"visibilité inconnue : {value!r} (attendu : all, private ou public)"
        )
    return aliases[cleaned]


def matches_visibility(meta: TorrentMeta, visibility: str) -> bool:
    """Indique si un torrent passe le filtre privé/public demandé."""
    if visibility == "private":
        return meta.private
    if visibility == "public":
        return not meta.private
    return True


def configure_stdout() -> None:
    """Force l'UTF-8 quand c'est possible (Windows cp1252, redirections)."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        except (AttributeError, ValueError):
            pass


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------


# Règles par défaut (utilisées aussi quand l'exécutable n'a pas de config.json
# à côté) : l'ordre compte, la première qui correspond l'emporte. Les vidéos
# reconnues à leur qualité vont en « films » après les séries.
DEFAULT_CATEGORY_RULES: list[dict[str, str]] = [
    {
        "pattern": "(?i)\\b(xxx|porn|hentai|adult)\\b",
        "category": "xxx"
    },
    {
        "pattern": "(?i)\\bS\\d{1,2}(E\\d{1,2})?\\b",
        "category": "series"
    },
    {
        "pattern": "(?i)\\b(saison|season|integrale|intégrale)\\b",
        "category": "series"
    },
    {
        "pattern": "(?i)\\b(flac|mp3|album|discographie|discography|ost|bande originale)\\b",
        "category": "musique"
    },
    {
        "pattern": "(?i)\\b(repack|fitgirl|dodi|codex|skidrow|empress|gog|steam|ps[45]|switch)\\b",
        "category": "jeux-video"
    },
    {
        "pattern": "(?i)\\b(epub|pdf|mobi|cbz|cbr|livre|book|roman|audiobook|m4b|mp3|flac|ogg|opus|aac|audio)\\b",
        "category": "livres-bd"
    },
    {
        "pattern": "(?i)\\b(linux|ubuntu|debian|windows|macos|logiciel|software|portable)\\b",
        "category": "logiciels"
    },
    {
        "pattern": "(?i)\\b(2160p|1080p|720p|576p|480p|4k|uhd|bluray|blu-ray|bdrip|brrip|remux|web-?dl|webrip|hdlight|dvdrip|hdtv|x264|x265|h264|h265|hevc)\\b",
        "category": "films"
    }
]


@dataclass
class Config:
    base_url: str = "https://veldra.cc"
    token: str = ""
    default_category: Optional[str] = "autres"
    category_context: Optional[str] = None
    # Le site accepte 10 publications par minute et par jeton : 6,5 s de pause
    # gardent une marge.
    delay_seconds: float = 6.5
    adaptive_upload_rate: bool = True
    timeout_seconds: float = 90.0
    max_retries: int = 3
    recursive: bool = True
    # « all » envoie tout, « private » seulement les torrents privés,
    # « public » seulement les torrents publics.
    visibility: str = "all"
    is_freeleech: bool = False
    is_exclusive: bool = False
    show_uploader: bool = False
    team_id: Optional[int] = None
    max_screenshots: int = 10
    description_template: str = (
        "Publication importée automatiquement.\n"
        "\n"
        "Titre : {title}\n"
        "Taille : {size}\n"
        "Fichiers : {files}\n"
        "Fichier source : {filename}\n"
        "\n"
        "Fiche à compléter par l'équipe si nécessaire."
    )
    category_rules: list[dict[str, str]] = field(default_factory=lambda: [dict(r) for r in DEFAULT_CATEGORY_RULES])
    # Règles d'attributs : {"pattern": regex sur le titre, "attribute":
    # "groupe:valeur"} ajoutent une valeur d'attribut quand le titre correspond.
    attribute_rules: list[dict[str, str]] = field(default_factory=list)
    screenshot_extensions: tuple[str, ...] = IMAGE_EXTENSIONS
    # Recherche d'une nouvelle version au lancement de la fenêtre (GitHub).
    check_updates: bool = True
    # Vérification du seed avant envoi : dossier des données téléchargées et
    # mode (off, fichiers, rapide, complet). Sans dossier, rien n'est vérifié.
    data_dir: Optional[str] = None
    seed_check: str = "rapide"
    # qBittorrent (interface Web), facultatif. Le mot de passe peut venir de
    # VELDRA_QBT_PASSWORD pour ne pas l'écrire dans config.json.
    qbittorrent_url: Optional[str] = None
    qbittorrent_username: str = ""
    qbittorrent_password: str = ""
    # Après l'envoi, demande au site combien de seeders voit le tracker.
    seeders_check_after_upload: bool = True
    require_seed_verification: bool = True
    # Reconnaissance automatique des attributs (nom, NFO, MediaInfo).
    auto_attributes: bool = True
    use_mediainfo: bool = True
    # Fiches TMDB : off, own (clé personnelle) ou site (le site interroge TMDB).
    tmdb_mode: str = "off"
    tmdb_key: str = ""
    tmdb_language: str = "fr-FR"
    tmdb_categories: tuple[str, ...] = tmdb.DEFAULT_TMDB_CATEGORIES
    # Fiches livres/audio/musique (NFO embarqué, BnF, iTunes via ASIN, Open Library).
    meta_mode: str = "auto"  # auto | off
    meta_categories: tuple[str, ...] = ("livres", "musique", "audio", "book", "ebook")
    # Dossiers d'origine mémorisés à la création : {info_hash: [dossier source, ...]}.
    # Jamais écrits dans config.json (préférences GUI uniquement) : sert à retrouver
    # le .nfo quand le .torrent n'est pas à côté de son pack.
    create_origins: dict[str, list[str]] = field(default_factory=dict)
    # Appelable (meta, relative_parent, origin_dirs) -> Optional[Path] : télécharge le
    # .nfo du pack quand data_dir / l'origine est sur la seedbox (préfixe sftp:/).
    # Renseigné par l'interface bureau ; la ligne de commande reste 100 % locale.
    remote_nfo_fetcher: Optional[Any] = None
    # Idem pour la cover distante (sftp:/…/cover.jpg) : téléchargée en temp local.
    remote_cover_fetcher: Optional[Any] = None
    # Résout le chemin distant du pack (data_dir/origines, nom normalisé).
    remote_pack_resolver: Optional[Any] = None


def validate_base_url(url: str) -> str:
    """Impose https : le jeton ne doit jamais circuler en clair.

    Seul un serveur de développement local (localhost) peut être joint en http.
    """
    cleaned = str(url).strip().rstrip("/")
    try:
        parts = urlparse(cleaned)
    except ValueError as exc:
        raise SystemExit(f"Adresse du site invalide : {url!r}") from exc

    scheme = parts.scheme.lower()
    host = (parts.hostname or "").lower()

    if not host:
        raise SystemExit(f"Adresse du site invalide : {url!r} (exemple : https://veldra.cc)")
    if parts.username or parts.password:
        raise SystemExit("L'adresse du site ne doit pas contenir d'identifiants.")
    if parts.query or parts.fragment:
        raise SystemExit("L'adresse du site ne doit pas contenir de paramètres (?…, #…).")
    if scheme == "https":
        return cleaned
    if scheme == "http" and host in LOCAL_HOSTS:
        return cleaned
    raise SystemExit(
        f"Adresse refusée : {cleaned}\n"
        "Le client n'envoie le jeton qu'en https (exemple : https://veldra.cc)."
    )


def load_config(path: Path) -> Config:
    """Charge un fichier JSON de configuration, avec des valeurs par défaut."""
    data: dict[str, Any] = {}

    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise SystemExit(f"Configuration illisible ({path}) : {exc}") from exc
        if not isinstance(data, dict):
            raise SystemExit(f"La configuration {path} doit être un objet JSON.")

    config = Config()

    for key, value in data.items():
        if key == "category_rules":
            if not isinstance(value, list):
                raise SystemExit("category_rules doit être une liste.")
            config.category_rules = [
                {"pattern": str(rule["pattern"]), "category": str(rule["category"])}
                for rule in value
                if isinstance(rule, dict) and "pattern" in rule and "category" in rule
            ]
        elif key == "attribute_rules":
            if not isinstance(value, list):
                raise SystemExit("attribute_rules doit être une liste.")
            config.attribute_rules = [
                {"pattern": str(rule["pattern"]), "attribute": str(rule["attribute"])}
                for rule in value
                if isinstance(rule, dict) and "pattern" in rule and "attribute" in rule
            ]
        elif key == "screenshot_extensions":
            if isinstance(value, list):
                config.screenshot_extensions = tuple(str(v).lower() for v in value)
        elif hasattr(config, key):
            setattr(config, key, value)

    # Les variables d'environnement l'emportent, sans jamais écrire le jeton
    # sur disque ni l'afficher.
    config.base_url = os.environ.get("VELDRA_BASE_URL", config.base_url)
    config.token = os.environ.get("VELDRA_API_TOKEN", config.token)
    if os.environ.get("VELDRA_DEFAULT_CATEGORY"):
        config.default_category = os.environ["VELDRA_DEFAULT_CATEGORY"]
    if os.environ.get("VELDRA_TMDB_KEY"):
        config.tmdb_key = os.environ["VELDRA_TMDB_KEY"]
    if str(config.tmdb_mode) not in tmdb.TMDB_MODES:
        raise SystemExit(f"Configuration : tmdb_mode inconnu ({config.tmdb_mode!r}) : off, own ou site.")
    if isinstance(config.tmdb_categories, list):
        config.tmdb_categories = tuple(str(c).lower() for c in config.tmdb_categories)
    if os.environ.get("VELDRA_QBT_PASSWORD"):
        config.qbittorrent_password = os.environ["VELDRA_QBT_PASSWORD"]
    if os.environ.get("VELDRA_VISIBILITY"):
        config.visibility = os.environ["VELDRA_VISIBILITY"]

    try:
        config.visibility = normalize_visibility(str(config.visibility))
        config.seed_check = seed.normalize_mode(config.seed_check)
    except ValueError as exc:
        raise SystemExit(f"Configuration : {exc}") from exc

    config.base_url = validate_base_url(config.base_url)
    config.description_template = str(config.description_template)
    config.screenshot_extensions = tuple(
        ext if ext.startswith(".") else "." + ext for ext in config.screenshot_extensions
    )

    return config


# ---------------------------------------------------------------------------
# Lecture des fichiers .torrent (bencode minimal)
# ---------------------------------------------------------------------------


class BencodeError(ValueError):
    pass


# Bornes alignées sur le lecteur PHP du site (TorrentFileReader) : un fichier
# qui les dépasse est refusé à la publication, donc autant le signaler avant.
MAX_TORRENT_BYTES = 2_097_152
MAX_TORRENT_FILES = 20_000
MAX_PIECE_BYTES = 64 * 1024 * 1024
MAX_BENCODE_DEPTH = 32
MAX_ANNOUNCERS = 16


def _bdecode(
    data: bytes,
    index: int,
    spans: dict[str, tuple[int, int]],
    depth: int = 0,
) -> tuple[Any, int]:
    """Décode un objet bencode strict et mémorise le bloc `info` brut.

    Le décodeur suit la spécification BitTorrent : entiers canoniques, longueurs
    de chaînes sans zéro initial, clés de dictionnaire triées et uniques, pas de
    données après la fin. C'est ce que le serveur applique aussi.
    """
    if depth > MAX_BENCODE_DEPTH:
        raise BencodeError("Structure trop imbriquée.")

    if index >= len(data):
        raise BencodeError("Fin de fichier inattendue.")

    marker = data[index : index + 1]

    if marker == b"i":
        end = data.find(b"e", index)
        if end < 0:
            raise BencodeError("Entier bencode non terminé.")
        raw = data[index + 1 : end]
        if len(raw) > 20 or re.fullmatch(rb"(?:0|-?[1-9][0-9]*)", raw) is None:
            raise BencodeError("Entier bencode mal formé.")
        return int(raw), end + 1

    if marker == b"l":
        index += 1
        values: list[Any] = []
        while True:
            if index >= len(data):
                raise BencodeError("Liste bencode non terminée.")
            if data[index : index + 1] == b"e":
                return values, index + 1
            value, index = _bdecode(data, index, spans, depth + 1)
            values.append(value)

    if marker == b"d":
        index += 1
        values: dict[bytes, Any] = {}
        previous_key: Optional[bytes] = None
        while True:
            if index >= len(data):
                raise BencodeError("Dictionnaire bencode non terminé.")
            if data[index : index + 1] == b"e":
                return values, index + 1

            key, index = _bdecode(data, index, spans, depth + 1)
            if not isinstance(key, bytes):
                raise BencodeError("Clé de dictionnaire invalide.")
            if previous_key is not None and key <= previous_key:
                raise BencodeError("Clés de dictionnaire non triées ou dupliquées.")
            previous_key = key

            value_start = index
            value, index = _bdecode(data, index, spans, depth + 1)
            if key == b"info" and depth == 0 and "info" not in spans:
                spans["info"] = (value_start, index)
            values[key] = value

    if marker.isdigit():
        colon = data.find(b":", index)
        if colon < 0:
            raise BencodeError("Chaîne bencode sans longueur.")
        raw = data[index:colon]
        if len(raw) > 20 or re.fullmatch(rb"(?:0|[1-9][0-9]*)", raw) is None:
            raise BencodeError("Longueur de chaîne mal formée.")
        length = int(raw)
        start = colon + 1
        end = start + length
        if end > len(data):
            raise BencodeError("Chaîne bencode tronquée.")
        return data[start:end], end

    raise BencodeError(f"Type bencode inconnu : {marker!r}")


def human_size(size: int) -> str:
    units = ("o", "Kio", "Mio", "Gio", "Tio", "Pio")
    value = float(size)
    for unit in units:
        if value < 1024 or unit == units[-1]:
            return f"{value:.2f} {unit}" if unit != "o" else f"{int(value)} o"
        value /= 1024
    return f"{size} o"


@dataclass
class TorrentMeta:
    path: Path
    name: str
    info_hash: str
    size: int
    file_count: int
    private: bool
    announce: Optional[str]
    announce_urls: list[str] = field(default_factory=list)
    piece_length: int = 0
    piece_count: int = 0
    # Fichiers décrits (segments de chemin, taille) et empreintes des pièces :
    # servent à vérifier que les données sont bien présentes (seed).
    files: list[tuple[tuple[str, ...], int]] = field(default_factory=list, repr=False)
    # Indices (dans `files`) des fichiers de remplissage BEP 47 : ils n'existent
    # pas sur le disque, leur contenu est fait de zéros.
    pad_indices: frozenset = field(default_factory=frozenset, repr=False)
    pieces: bytes = field(default=b"", repr=False)
    multi_file: bool = False
    root_name: str = ""
    file_digest: str = field(default="", repr=False)
    padding_indexes: frozenset[int] = field(default_factory=frozenset, repr=False)

    @property
    def is_public(self) -> bool:
        """Même définition que le site : pas privé, mais avec un annonceur."""
        return not self.private and bool(self.announce_urls)

    @property
    def kind(self) -> str:
        if self.private:
            return "privé"
        if self.is_public:
            return "public"
        return "sans tracker"


def _decode_utf8(value: bytes, label: str) -> str:
    try:
        return value.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise BencodeError(f"{label} n'est pas lisible (UTF-8).") from exc


def _read_name(info: dict[bytes, Any]) -> str:
    raw = info.get(b"name")
    if not isinstance(raw, bytes):
        raise BencodeError("Le fichier .torrent ne nomme pas son contenu.")

    name = _decode_utf8(raw, "Le nom du contenu").strip()
    if not name:
        raise BencodeError("Le fichier .torrent ne nomme pas son contenu.")

    return name[:255]


def _safe_path(segments: list[Any]) -> str:
    """Valide les segments de chemin, comme le lecteur PHP du site."""
    clean: list[str] = []

    for segment in segments:
        if not isinstance(segment, bytes) or segment in (b"", b".", b".."):
            raise BencodeError("Un chemin de fichier du .torrent est invalide.")
        if b"\0" in segment or b"/" in segment or b"\\" in segment:
            raise BencodeError("Un chemin de fichier du .torrent est invalide.")
        clean.append(_decode_utf8(segment, "Un chemin de fichier du .torrent"))

    if not clean:
        raise BencodeError("Un chemin de fichier du .torrent est vide.")

    return "/".join(clean)[:190]


def _read_files(info: dict[bytes, Any]) -> tuple[int, int]:
    """Retourne (taille totale, nombre de fichiers) après validation."""
    if b"files" in info and b"length" in info:
        raise BencodeError("Liste de fichiers ambiguë.")
    if b"files" not in info:
        length = info.get(b"length")
        if not isinstance(length, int) or isinstance(length, bool) or length < 0:
            raise BencodeError("Le fichier .torrent ne déclare pas de taille.")
        return length, 1

    files = info.get(b"files")
    if not isinstance(files, list) or not files:
        raise BencodeError("Le fichier .torrent ne décrit aucun fichier.")
    if len(files) > MAX_TORRENT_FILES:
        raise BencodeError("Le fichier .torrent décrit trop de fichiers.")

    total = 0
    for entry in files:
        if not isinstance(entry, dict):
            raise BencodeError("Un fichier décrit dans le .torrent est illisible.")

        attr = entry.get(b"attr", b"")
        if isinstance(attr, bytes) and b"l" in attr:
            raise BencodeError("Lien symbolique déclaré dans le torrent.")
        path = entry.get(b"path")
        if not isinstance(path, list):
            raise BencodeError("Un fichier décrit dans le .torrent est illisible.")
        _safe_path(path)

        length = entry.get(b"length")
        if not isinstance(length, int) or isinstance(length, bool) or length < 0:
            raise BencodeError("Un fichier décrit dans le .torrent n'a pas de taille.")
        total += length

    return total, len(files)


def _read_pieces(info: dict[bytes, Any], total_size: int) -> tuple[int, int]:
    """Valide `piece length` et `pieces`, puis retourne (taille, nombre).

    Ce sont les champs qui rendent un .torrent réellement téléchargeable : sans
    eux, le fichier décrit un contenu mais aucun client ne peut vérifier les
    blocs reçus. Le lecteur PHP du site ne les contrôle pas encore, mais un
    .torrent qui les omet ou les incohérent n'est pas un torrent valide.
    """
    piece_length = info.get(b"piece length")
    if (
        not isinstance(piece_length, int)
        or isinstance(piece_length, bool)
        or not 0 < piece_length <= MAX_PIECE_BYTES
    ):
        raise BencodeError("Le fichier .torrent ne déclare pas de taille de pièce valide.")

    pieces = info.get(b"pieces")
    if not isinstance(pieces, bytes) or not pieces:
        raise BencodeError("Le fichier .torrent ne contient pas d'empreintes de pièces.")

    if len(pieces) % 20 != 0:
        raise BencodeError(
            "La liste des empreintes de pièces est mal formée (longueur non multiple de 20)."
        )

    piece_count = len(pieces) // 20
    expected = (total_size + piece_length - 1) // piece_length if total_size else 0
    if expected != piece_count:
        raise BencodeError(
            f"Le nombre d'empreintes de pièces ({piece_count}) ne correspond pas "
            f"à la taille annoncée ({expected} attendues)."
        )

    return piece_length, piece_count


def mask_announce(url: str) -> str:
    """Masque la clé personnelle d'une adresse d'annonce (passkey, chemin)."""
    masked = re.sub(r"(?i)((?:passkey|pk|key|token|authkey|torrent_pass)=)[^&]+", r"\1…", url)
    return re.sub(r"/[0-9a-fA-F]{24,}(?=/|$)", "/…", masked)


def _is_http_url(url: str) -> bool:
    try:
        parts = urlparse(url)
    except ValueError:
        return False
    return parts.scheme.lower() in ("http", "https") and bool(parts.hostname)


def _read_announce_urls(metainfo: dict[bytes, Any]) -> list[str]:
    """Annonceurs http(s), dédupliqués et bornés, comme le site."""
    raw: list[bytes] = []

    announce = metainfo.get(b"announce")
    if isinstance(announce, bytes) and announce:
        raw.append(announce)

    tiers = metainfo.get(b"announce-list")
    if isinstance(tiers, list):
        for tier in tiers:
            if not isinstance(tier, list):
                continue
            for url in tier:
                if isinstance(url, bytes) and url:
                    raw.append(url)

    urls: list[str] = []
    for raw_url in raw:
        if len(urls) >= MAX_ANNOUNCERS:
            break
        try:
            text = raw_url.decode("utf-8")
        except UnicodeDecodeError:
            continue
        if _is_http_url(text) and text not in urls:
            urls.append(text)

    return urls


def _is_padding(entry: dict[bytes, Any], segments: tuple[str, ...]) -> bool:
    """Fichier de remplissage (BEP 47) : attribut « p » ou dossier `.pad/`.

    Les torrents hybrides v1/v2 en ajoutent entre les fichiers pour aligner
    les pièces ; leur nom est souvent un simple nombre (`.pad/12345`).
    """
    attr = entry.get(b"attr")
    if isinstance(attr, bytes) and b"p" in attr:
        return True
    return len(segments) >= 2 and segments[0] == ".pad"


def torrent_info_hash(data: bytes) -> str:
    """info_hash d'un .torrent déjà en mémoire (création distante, seedbox)."""
    spans: dict[str, tuple[int, int]] = {}
    decoded, position = _bdecode(data, 0, spans)
    if position != len(data) or not isinstance(decoded, dict) or b"info" not in decoded or "info" not in spans:
        raise BencodeError("Ce fichier .torrent ne contient pas de section « info » valide.")
    start, end = spans["info"]
    return hashlib.sha1(data[start:end]).hexdigest()


def read_torrent(path: Path) -> TorrentMeta:
    """Lit et valide un .torrent avec les mêmes règles que le serveur.

    Toute anomalie lève `BencodeError` avec un message lisible ; l'appelant la
    transforme en avertissement rouge plutôt qu'en simple « illisible ».
    """
    if path.is_symlink():
        raise BencodeError("Les liens symboliques .torrent sont refusés.")
    try:
        data = read_regular_file(path, MAX_TORRENT_BYTES)
    except ValueError as exc:
        raise BencodeError(str(exc)) from exc

    if not data:
        raise BencodeError("Le fichier .torrent est vide.")
    if len(data) > MAX_TORRENT_BYTES:
        raise BencodeError("Le fichier .torrent est trop volumineux (maximum 2 Mio).")

    spans: dict[str, tuple[int, int]] = {}
    decoded, position = _bdecode(data, 0, spans)
    if position != len(data):
        raise BencodeError("Données superflues après la fin du contenu.")

    if not isinstance(decoded, dict) or b"info" not in decoded or "info" not in spans:
        raise BencodeError("Ce fichier .torrent ne contient pas de section « info ».")

    info = decoded[b"info"]
    if not isinstance(info, dict):
        raise BencodeError("La section « info » du .torrent est invalide.")

    name = _read_name(info)
    size, file_count = _read_files(info)
    piece_length, piece_count = _read_pieces(info, size)
    announce_urls = _read_announce_urls(decoded)

    private_value = info.get(b"private", 0)
    if isinstance(private_value, bytes):
        try:
            private_value = int(private_value)
        except ValueError:
            private_value = 0
    private = isinstance(private_value, int) and not isinstance(private_value, bool) and private_value == 1

    start, end = spans["info"]
    info_hash = hashlib.sha1(data[start:end]).hexdigest()

    pads: set[int] = set()
    if b"files" in info:
        entries = []
        for index, entry in enumerate(info[b"files"]):
            segments = tuple(segment.decode("utf-8") for segment in entry[b"path"])
            entries.append((segments, int(entry[b"length"])))
            if _is_padding(entry, segments):
                pads.add(index)
    else:
        entries = [((info[b"name"].decode("utf-8"),), size)]

    return TorrentMeta(
        pad_indices=frozenset(pads),
        root_name=info[b"name"].decode("utf-8"),
        files=entries,
        padding_indexes=frozenset(pads),
        pieces=info[b"pieces"],
        multi_file=b"files" in info,
        path=path,
        name=name,
        info_hash=info_hash,
        size=size,
        file_count=file_count - len(pads),
        private=private,
        announce=announce_urls[0] if announce_urls else None,
        announce_urls=announce_urls,
        piece_length=piece_length,
        piece_count=piece_count,
        file_digest=hashlib.sha256(data).hexdigest(),
    )


# ---------------------------------------------------------------------------
# HTTP
# ---------------------------------------------------------------------------


class TransportError(ConnectionError):
    """Échec réseau sans réponse HTTP exploitable.

    `ambiguous` vaut vrai quand la requête a pu partir en entier (délai dépassé
    en attendant la réponse, connexion coupée pendant la lecture) : le serveur
    a peut-être traité l'envoi.
    """

    def __init__(self, message: str, *, ambiguous: bool = False) -> None:
        super().__init__(message)
        self.ambiguous = ambiguous


# Codes d'erreur de l'API, traduits pour l'utilisateur.
ERROR_MESSAGES = {
    "jeton_manquant": "jeton absent : renseignez « token » ou VELDRA_API_TOKEN",
    "jeton_invalide": "jeton inconnu, expiré ou révoqué",
    "portee_insuffisante": "ce jeton n'a pas la portée « upload » : créez un jeton avec cette portée",
    "portee_manquante": "ce jeton n'a pas la portée « upload » : créez un jeton avec cette portée",
    "scope_insuffisant": "ce jeton n'a pas la portée « upload » : créez un jeton avec cette portée",
    "publication_interdite": "le compte n'a pas le droit de publier (permission torrent.upload)",
    "nouveau_membre": "compte « Nouveau membre » : la publication n'est pas encore ouverte",
    "envoi_api_desactive": "l'envoi par l'API n'est pas activé sur ce site (API_TORRENT_SUBMISSION)",
    "trop_de_requetes": "trop de requêtes : le client ralentit",
    "trop_de_publications": "limite de publications par minute atteinte : augmentez delay_seconds",
    "torrent_en_double": "ce torrent existe déjà sur le site",
    "champs_invalides": "champs refusés par le site",
    "envoi_invalide": "envoi refusé par le site",
}


def _error_payload(payload: Any) -> dict[str, Any]:
    if isinstance(payload, dict):
        return payload
    if isinstance(payload, (bytes, str)):
        text = payload.decode("utf-8", "replace") if isinstance(payload, bytes) else payload
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            return {"raw": text[:300]}
        return data if isinstance(data, dict) else {"raw": text[:300]}
    return {}


def explain_error(status: int, payload: Any) -> str:
    """Message lisible pour une réponse d'erreur de l'API."""
    data = _error_payload(payload)
    code = str(data.get("error") or "")
    parts: list[str] = []

    if code:
        parts.append(ERROR_MESSAGES.get(code, code))
    elif status == 403:
        parts.append("accès refusé (portée du jeton ou permission du compte)")

    detail = data.get("message")
    if detail:
        parts.append(str(detail))

    fields = data.get("fields")
    if isinstance(fields, dict):
        for name, errors in fields.items():
            if isinstance(errors, list):
                errors = " ; ".join(map(str, errors))
            parts.append(f"{name} : {errors}")

    if not parts and data.get("raw"):
        parts.append(str(data["raw"])[:200])

    return " — ".join(parts) or f"HTTP {status}"


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Refuse toute redirection : urllib recopierait l'en-tête Authorization
    vers la nouvelle adresse, y compris un autre hôte ou du http en clair."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[override]
        return None


_OPENER = urllib.request.build_opener(_NoRedirect())


def _request(
    method: str,
    url: str,
    token: str,
    timeout: float,
    *,
    body: Optional[bytes] = None,
    content_type: Optional[str] = None,
) -> tuple[int, bytes]:
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/json",
        "User-Agent": USER_AGENT,
    }
    if content_type:
        headers["Content-Type"] = content_type

    request = urllib.request.Request(url, data=body, headers=headers, method=method)

    try:
        with _OPENER.open(request, timeout=timeout) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as exc:
        try:
            payload = exc.read()
        except (OSError, http.client.HTTPException):
            payload = b""
        if 300 <= exc.code < 400:
            location = exc.headers.get("Location", "") if exc.headers else ""
            raise TransportError(
                f"redirection HTTP {exc.code} refusée ({location or 'sans adresse'}) : "
                "vérifiez base_url (https, sans chemin superflu)"
            ) from exc
        if exc.code == 429 and exc.headers:
            retry_after = exc.headers.get("Retry-After", "")
            if retry_after.isascii() and retry_after.isdecimal():
                try:
                    data = json.loads(payload)
                except (ValueError, UnicodeError):
                    data = {}
                if isinstance(data, dict):
                    data["retry_after"] = max(int(retry_after), _int_or_none(data.get("retry_after")) or 0)
                    payload = json.dumps(data).encode("utf-8")
        return exc.code, payload
    except urllib.error.URLError as exc:
        reason = exc.reason
        if isinstance(reason, (socket.timeout, TimeoutError)):
            # Délai expiré à la connexion ou pendant l'envoi : la requête n'est
            # pas arrivée entière, le serveur ne l'a pas traitée.
            raise TransportError(f"délai dépassé ({timeout:g}s) avant la fin de l'envoi") from exc
        raise TransportError(str(reason)) from exc
    except (socket.timeout, TimeoutError) as exc:
        # Le délai expire pendant la lecture de la réponse : l'envoi est parti.
        raise TransportError(f"délai dépassé ({timeout:g}s) en attendant la réponse", ambiguous=True) from exc
    except (http.client.HTTPException, ConnectionError, OSError) as exc:
        raise TransportError(f"connexion interrompue : {exc}", ambiguous=True) from exc


def api_get_json(config: Config, path: str) -> Any:
    try:
        status, payload = _request("GET", config.base_url + path, config.token, config.timeout_seconds)
    except TransportError as exc:
        raise SystemExit(f"GET {path} : {exc}") from exc
    text = payload.decode("utf-8", "replace")

    if status != 200:
        raise SystemExit(f"GET {path} → HTTP {status} : {explain_error(status, text)}")

    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise SystemExit(f"Réponse JSON invalide pour {path} : {exc}") from exc


def _multipart(
    fields: Iterable[tuple[str, str]],
    files: Iterable[tuple[str, str, bytes, str]],
) -> tuple[str, bytes]:
    boundary = "----VeldraUpload" + uuid.uuid4().hex
    chunks: list[bytes] = []

    for name, value in fields:
        chunks.append(f"--{boundary}\r\n".encode())
        chunks.append(f'Content-Disposition: form-data; name="{name}"\r\n\r\n'.encode())
        chunks.append(str(value).encode("utf-8"))
        chunks.append(b"\r\n")

    for name, filename, content, ctype in files:
        safe_name = filename.replace('"', "").replace("\r", "").replace("\n", "")
        chunks.append(f"--{boundary}\r\n".encode())
        chunks.append(
            f'Content-Disposition: form-data; name="{name}"; filename="{safe_name}"\r\n'.encode("utf-8")
        )
        chunks.append(f"Content-Type: {ctype}\r\n\r\n".encode())
        chunks.append(content)
        chunks.append(b"\r\n")

    chunks.append(f"--{boundary}--\r\n".encode())

    return f"multipart/form-data; boundary={boundary}", b"".join(chunks)


def adapt_upload_rate(config: Config, status: int, payload: dict) -> None:
    """Accélération progressive, avec plafond prudent et recul sur quota."""
    if not config.adaptive_upload_rate:
        return
    if status == 429:
        limit = _int_or_none(payload.get("limit_per_minute"))
        # Le quota général peut également inclure les contrôles de seed.
        minimum = 60 / limit * 1.1 if limit and limit > 0 else 1.0
        config._upload_minimum = max(0.75, minimum)
        config.delay_seconds = max(minimum, min(60.0, config.delay_seconds * 2), 1.0)
        config._upload_successes = 0
    elif status == 201:
        successes = getattr(config, "_upload_successes", 0) + 1
        if successes >= 10:
            config.delay_seconds = max(getattr(config, "_upload_minimum", 0.75), config.delay_seconds * 0.8)
            successes = 0
        config._upload_successes = successes


def upload_torrent(
    config: Config,
    meta: TorrentMeta,
    title: str,
    category_id: int,
    description: str,
    extra: dict[str, Any],
    nfo_path: Optional[Path],
    screenshot_paths: list[Path],
    cover_path: Optional[Path] = None,
) -> tuple[int, dict[str, Any]]:
    fields: list[tuple[str, str]] = [
        ("title", title),
        ("category_id", str(category_id)),
        ("description", description),
    ]

    for key in ("team_id", "tmdb_id", "imdb_id", "tvdb_id", "tmdb_type"):
        value = extra.get(key)
        if value not in (None, ""):
            fields.append((key, str(value)))
    if extra.get("tmdb_lookup"):
        # Le site cherche la fiche TMDB avec sa clé et complète ce qui manque.
        fields.append(("tmdb_lookup", "1"))

    for key in ("is_freeleech", "is_exclusive", "show_uploader"):
        if extra.get(key):
            fields.append((key, "1"))

    attributes = extra.get("attributes") or []
    if isinstance(attributes, str):
        attributes = [a.strip() for a in attributes.split(",") if a.strip()]
    for attribute in attributes:
        fields.append(("attributes[]", str(attribute)))

    try:
        torrent_bytes = read_regular_file(meta.path, MAX_TORRENT_BYTES)
        if meta.file_digest and hashlib.sha256(torrent_bytes).hexdigest() != meta.file_digest:
            raise ValueError("Le .torrent a changé depuis l’analyse. Relancez l’analyse.")
        files: list[tuple[str, str, bytes, str]] = [
            ("torrent", meta.path.name, torrent_bytes, "application/x-bittorrent"),
        ]

        if nfo_path is not None and is_safe_sidecar(nfo_path, MAX_NFO_BYTES):
            files.append(("nfo", nfo_path.name, read_regular_file(nfo_path, MAX_NFO_BYTES), "text/plain"))

        elif isinstance(extra.get("_generated_nfo"), str) and extra["_generated_nfo"]:
            data = extra["_generated_nfo"].encode("utf-8", "replace")
            if len(data) > MAX_NFO_BYTES:
                raise ValueError("Le rapport technique dépasse la taille maximale.")
            files.append(("nfo", "rapport-technique.nfo", data, "text/plain"))

        # La cover part en PREMIÈRE position de screenshots[] : c'est elle qui
        # devient preview_filename côté site (ORDER BY position LIMIT 1).
        ordered = list(screenshot_paths)
        if cover_path is not None and is_safe_sidecar(cover_path, MAX_COVER_BYTES):
            ordered = [cover_path] + [p for p in ordered if p != cover_path]
        for screenshot in ordered:
            if not is_safe_sidecar(screenshot, MAX_SCREENSHOT_BYTES):
                continue
            if screenshot.stat().st_size > MAX_COVER_BYTES and screenshot != cover_path:
                continue  # trop grosse pour l'API (8 Mio), on la saute
            guessed = mimetypes.guess_type(screenshot.name)[0] or "application/octet-stream"
            files.append(("screenshots[]", screenshot.name, read_regular_file(screenshot, MAX_SCREENSHOT_BYTES), guessed))
    except ValueError as exc:
        raise OSError(str(exc)) from exc

    content_type, body = _multipart(fields, files)
    url = config.base_url + "/api/v1/torrents"

    # Vrai dès qu'une tentative a pu être traitée par le serveur sans que l'on
    # sache comment (5xx d'un proxy, délai dépassé en attendant la réponse) :
    # un 409 qui suit est alors très probablement notre propre envoi.
    uncertain = False
    attempt = 0
    while True:
        attempt += 1
        try:
            status, payload = _request(
                "POST", url, config.token, config.timeout_seconds, body=body, content_type=content_type
            )
        except TransportError as exc:
            uncertain = uncertain or exc.ambiguous
            if attempt <= config.max_retries:
                wait = min(30, 2 ** attempt)
                print(f"      ↳ {exc}, nouvelle tentative dans {wait}s…")
                time.sleep(wait)
                continue
            if uncertain:
                raise TransportError(
                    f"{exc} — l'envoi a peut-être abouti : vérifiez sur le site avant de relancer",
                    ambiguous=True,
                ) from exc
            raise

        text = payload.decode("utf-8", "replace")

        try:
            data = json.loads(text) if text else {}
        except json.JSONDecodeError:
            data = {"raw": text[:500]}
        if not isinstance(data, dict):
            data = {"raw": data}

        adapt_upload_rate(config, status, data)

        # Une limite de débit n'est pas une panne : on attend davantage de fois.
        allowed = config.max_retries + (5 if status == 429 else 0)
        if status in RETRYABLE_STATUS and attempt <= allowed:
            if status != 429:
                uncertain = True
            if status == 429:
                retry_after = _int_or_none(data.get("retry_after")) or 60
                retry_after = max(1, min(retry_after, 300))
            else:
                retry_after = min(30, 2 ** attempt)
            print(f"      ↳ HTTP {status}, nouvelle tentative dans {retry_after}s…")
            time.sleep(retry_after)
            continue

        if status in RETRYABLE_STATUS and status != 429:
            uncertain = True
        data["_uncertain"] = uncertain

        return status, data


# ---------------------------------------------------------------------------
# Résolution des métadonnées
# ---------------------------------------------------------------------------


def _slug(text: str) -> str:
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")
    text = re.sub(r"[^a-z0-9]+", "-", text.lower())
    return text.strip("-")


def _csv_unescape(value: str) -> str:
    """Retire l'apostrophe ajoutée par `csv_safe` à l'export."""
    if len(value) > 1 and value[0] == "'" and value[1] in "=+-@\t\r":
        return value[1:]
    return value


def load_csv_overrides(path: Optional[Path]) -> dict[str, dict[str, str]]:
    """Charge un CSV facultatif : surcharge titre/catégorie/description par fichier."""
    if path is None:
        return {}

    if not path.exists():
        raise SystemExit(f"CSV introuvable : {path}")

    overrides: dict[str, dict[str, str]] = {}
    if path.suffix.lower() == ".json":
        try:
            manifest = json.loads(read_regular_file(path, 8 * 1024 * 1024).decode("utf-8-sig"))
            if not isinstance(manifest, dict) or manifest.get("version") != 1 or not isinstance(manifest.get("releases"), list):
                raise ValueError("format de lot inconnu")
            for release in manifest["releases"]:
                torrent = release.get("torrent")
                if not torrent:
                    continue
                digest = str(torrent.get("infoHash", "")).lower()
                if not re.fullmatch(r"[a-f0-9]{40}", digest):
                    raise ValueError("info-hash invalide")
                key = "hash:" + digest
                if key in overrides:
                    raise ValueError("info-hash en double")
                attributes = release.get("attributsVeldra") or {}
                tokens = [f"{group}:{value}" for group, values in attributes.items() for value in values]
                overrides[key] = {"title": str(release.get("titre") or ""),
                                  "category": str(release.get("categorie") or ""),
                                  "description": str(release.get("description") or ""),
                                  "tmdb_id": str(release.get("tmdbId") or ""),
                                  "imdb_id": str(release.get("imdbId") or ""),
                                  "attributes": ",".join(tokens)}
            return overrides
        except (OSError, ValueError, TypeError, AttributeError) as exc:
            raise SystemExit("Lot JSON de préparation invalide.") from exc

    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        for row in reader:
            if not isinstance(row, dict):
                continue
            cleaned = {str(k).strip(): _csv_unescape((v or "").strip()) for k, v in row.items() if k}
            filename = cleaned.get("file") or cleaned.get("path") or cleaned.get("fichier") or ""
            if not filename:
                continue
            # Un CSV préparé sous Windows peut utiliser des antislashs : on
            # normalise avant de découper le chemin.
            filename = filename.replace("\\", "/")
            # Indexe par chemin relatif, nom de fichier et radical : le CSV peut
            # désigner un fichier de l'une ou l'autre façon.
            for key in {
                filename,
                Path(filename).as_posix(),
                Path(filename).name,
                Path(filename).stem,
            }:
                overrides[key] = cleaned

    return overrides


def find_override(relative: Path, overrides: dict[str, dict[str, str]]) -> Optional[dict[str, str]]:
    for key in (relative.as_posix(), relative.name, relative.stem):
        if key in overrides:
            return overrides[key]
    return None




# ---------------------------------------------------------------------------
# Catalogue : catégories et attributs publiés par le site
# ---------------------------------------------------------------------------


@dataclass
class AttributeGroup:
    """Groupe d'attributs d'une catégorie (par exemple « Qualité »)."""

    id: Optional[int]
    slug: str
    name: str
    required: bool = False
    multiple: bool = True
    # Valeurs connues : id → (slug, nom). Vide si le site ne les publie pas.
    values: dict[int, tuple[str, str]] = field(default_factory=dict)

    @property
    def label(self) -> str:
        return self.name or self.slug or (str(self.id) if self.id is not None else "?")


@dataclass
class Category:
    id: int
    slug: str
    name: str
    parent: Optional[int] = None
    # Faux quand le site indique que ce jeton ne peut pas publier ici.
    can_upload: bool = True
    groups: list[AttributeGroup] = field(default_factory=list)

    @property
    def required_groups(self) -> list[AttributeGroup]:
        return [group for group in self.groups if group.required]


def _int_or_none(value: Any) -> Optional[int]:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return None


def _parse_group(raw: Any, *, required: Optional[bool] = None) -> Optional[AttributeGroup]:
    if not isinstance(raw, dict):
        return None

    group = AttributeGroup(
        id=_int_or_none(raw.get("id")),
        slug=_slug(str(raw.get("slug") or raw.get("name") or "")),
        name=str(raw.get("name") or raw.get("slug") or ""),
        required=raw.get("required", raw.get("is_required", False)) is not False if required is None else required,
        multiple=raw.get("multiple", raw.get("is_multiple", False)) is True,
    )

    for value in raw.get("values") or raw.get("options") or []:
        if not isinstance(value, dict):
            continue
        value_id = _int_or_none(value.get("id"))
        if value_id is None:
            continue
        group.values[value_id] = (
            _slug(str(value.get("slug") or value.get("name") or "")),
            str(value.get("name") or value.get("slug") or value_id),
        )

    if group.id is None and not group.slug:
        return None
    return group


def _parse_category(raw: Any) -> Optional[Category]:
    """Lit une catégorie de /api/v1/categories, quel que soit le format exact.

    Formats acceptés pour les attributs :
      - `attributes` : liste de groupes portant `required` / `is_required` ;
      - `required_attributes` : liste de groupes, tous obligatoires.
    Chaque groupe peut lister ses valeurs dans `values` ou `options`.
    """
    if not isinstance(raw, dict):
        return None

    category_id = _int_or_none(raw.get("id"))
    if category_id is None:
        return None

    category = Category(
        id=category_id,
        slug=_slug(str(raw.get("slug") or "")),
        name=str(raw.get("name") or raw.get("slug") or category_id),
        parent=_int_or_none(raw.get("parent")),
        can_upload=raw.get("can_upload") is True,
    )

    seen: dict[str, AttributeGroup] = {}

    def add(group: Optional[AttributeGroup]) -> None:
        if group is None:
            return
        key = f"id:{group.id}" if group.id is not None else f"slug:{group.slug}"
        if key in seen:
            existing = seen[key]
            existing.required = existing.required or group.required
            existing.values.update(group.values)
            return
        seen[key] = group
        category.groups.append(group)

    for source in ("attributes", "attribute_groups"):
        for raw_group in raw.get(source) or []:
            add(_parse_group(raw_group))

    for raw_group in raw.get("required_attributes") or []:
        if isinstance(raw_group, dict):
            add(_parse_group(raw_group, required=True))
        elif _int_or_none(raw_group) is not None:
            add(AttributeGroup(id=_int_or_none(raw_group), slug="", name="", required=True))

    return category


@dataclass
class Catalog:
    categories: dict[int, Category] = field(default_factory=dict)
    by_slug: dict[str, int] = field(default_factory=dict)
    by_name: dict[str, int] = field(default_factory=dict)
    # Vrai quand le site publie les attributs des catégories (nouveau format).
    has_attribute_info: bool = False
    offline: bool = False

    @classmethod
    def from_api(cls, items: Any) -> "Catalog":
        catalog = cls()
        if not isinstance(items, list):
            return catalog
        for raw in items:
            category = _parse_category(raw)
            if category is None:
                continue
            catalog.add(category)
            if isinstance(raw, dict) and any(
                key in raw for key in ("attributes", "attribute_groups", "required_attributes")
            ):
                catalog.has_attribute_info = True
        return catalog

    @classmethod
    def offline_catalog(cls) -> "Catalog":
        catalog = cls(offline=True)
        for slug, category_id in OFFLINE_CATEGORY_IDS.items():
            catalog.add(Category(id=category_id, slug=slug, name=slug))
        return catalog

    def add(self, category: Category) -> None:
        self.categories[category.id] = category
        if category.slug:
            self.by_slug[category.slug] = category.id
        if category.name:
            self.by_name[category.name.lower()] = category.id

    def lookup(self, value: str) -> Optional[int]:
        value = str(value).strip()
        if not value:
            return None
        if value.isdigit():
            category_id = int(value)
            return category_id if category_id in self.categories or self.offline else None
        return self.by_slug.get(_slug(value)) or self.by_name.get(value.lower())

    def slug_for(self, category_id: int) -> str:
        category = self.categories.get(category_id)
        return category.slug if category and category.slug else str(category_id)


def resolve_category_id(
    config: Config,
    override: Optional[dict[str, str]],
    cli_category: Optional[str],
    title: str,
    catalog: Catalog,
    meta: Optional[TorrentMeta] = None,
    *, origin_path: Optional[Path] = None,
) -> int:
    if cli_category:
        found = catalog.lookup(cli_category)
        if found is None:
            raise ValueError(f"catégorie inconnue : {cli_category}")
        return found

    if override:
        for key in ("category", "category_id", "categorie", "catégorie"):
            if override.get(key):
                found = catalog.lookup(override[key])
                if found is None:
                    raise ValueError(f"catégorie inconnue : {override[key]}")
                return found

    for rule in config.category_rules:
        try:
            if re.search(rule["pattern"], title):
                found = catalog.lookup(rule["category"])
                if found is not None:
                    return found
        except re.error:
            continue

    parsed = tmdb.parse_release_name(title)
    pack_marker = bool(meta is not None and meta.multi_file and
                       re.search(r"(?i)\b(?:int[eé]grale|complete|série complète)\b", title))
    if parsed.kind == "tv" or pack_marker or (meta is not None and pack_seasons(meta)):
        found = catalog.lookup("series")
        if found is not None:
            return found
    if config.category_context:
        found = catalog.lookup(config.category_context)
        if found is not None:
            return found
    if parsed.year and re.search(
        r"(?i)\b(?:480p|576p|720p|1080[pi]|2160p|4k|blu[._ -]?ray|web[._ -]?(?:dl|rip)|dvd[._ -]?rip)\b",
        title,
    ):
        found = catalog.lookup("films")
        if found is not None:
            return found

    if meta is not None:
        directories = {_slug(part) for part in (origin_path or meta.path).parent.parts}
        for names, slug in (({"tv-shows", "series", "animes", "anime"}, "series"),
                            ({"movies", "films"}, "films")):
            if directories & names:
                found = catalog.lookup(slug)
                if found is not None:
                    return found

    if meta is not None:
        videos = pack_videos(meta)
        if any(tmdb.parse_release_name(parts[-1]).kind == "tv" for parts in videos):
            found = catalog.lookup("series")
            if found is not None:
                return found
        if len(videos) == 1 and (
            parsed.year or tmdb.parse_release_name(videos[0][-1]).year
            or re.search(r"(?i)\b(?:2160p|1080p|720p|bluray|web[._ -]?dl|web[._ -]?rip|h26[45]|x26[45]|hevc)\b", videos[0][-1])
        ):
            found = catalog.lookup("films")
            if found is not None:
                return found
        # Pack audio (livre audio / musique) : un seul média audio dominant.
        audios = [(parts, size) for parts, size in meta.files
                  if parts and Path(parts[-1]).suffix.lower() in AUDIO_EXTENSIONS]
        total = sum(size for _, size in meta.files) or 1
        if audios and sum(size for _, size in audios) >= 0.9 * total:
            found = catalog.lookup("livres-bd") or catalog.lookup("musique")
            if found is not None:
                return found

    if config.default_category:
        found = catalog.lookup(str(config.default_category))
        if found is not None:
            return found

    raise ValueError("aucune catégorie résolue (utilisez --category ou default_category)")


def _split_list(value: str) -> list[str]:
    return [part.strip() for part in re.split(r"[,;|]", value) if part.strip()]


def mask_announce(url: str) -> str:
    try:
        parsed = urlparse(url)
        if parsed.hostname:
            return f"{parsed.scheme}://{parsed.hostname}/…"
    except ValueError:
        pass
    return "Adresse masquée"


BLURAY_SOURCE_PATTERN = r"(?i)\bblu[._ -]?ray\b"
PACK_VIDEO_EXTENSIONS = {".mkv", ".mp4", ".avi", ".m4v", ".ts", ".m2ts", ".mov", ".webm"}


def pack_videos(meta: TorrentMeta) -> list[tuple[str, ...]]:
    return [parts for index, (parts, _) in enumerate(meta.files)
            if index not in meta.padding_indexes and parts
            and Path(parts[-1]).suffix.lower() in PACK_VIDEO_EXTENSIONS
            and not any(re.search(r"(?i)\b(?:sample|samples|trailer|trailers)\b", re.sub(r"[._-]", " ", part)) for part in parts)]


def pack_seasons(meta: TorrentMeta) -> set[int]:
    if not meta.multi_file:
        return set()
    return {
        parsed.season for part in [meta.root_name, *(part for parts in pack_videos(meta) for part in parts)]
        if (parsed := tmdb.parse_release_name(part)).season is not None
    }


def is_integral_candidate(meta: TorrentMeta, folder_name: str, selected_created: bool = False) -> bool:
    if not meta.multi_file or len(pack_videos(meta)) < 2:
        return False
    return (selected_created or meta.root_name.casefold() == folder_name.casefold()
            or len(pack_seasons(meta)) > 1
            or bool(re.search(r"(?i)\b(?:int[eé]grale|s[eé]rie[._ -]+compl[eè]te|complete[._ -]+series)\b", meta.root_name)))


def pack_episode_map(meta: TorrentMeta) -> dict[int, set[int]]:
    episodes: dict[int, set[int]] = {}
    for parts in pack_videos(meta):
        parsed = tmdb.parse_release_name(parts[-1])
        season, episode = parsed.season, parsed.episode
        if episode is None:
            marker = re.search(r"(?i)(?:^|[ ._-])(?:E|EP|Episode|Épisode)[ ._-]*(\d{1,3})(?=$|[ ._-])", parts[-1])
            if marker:
                episode = int(marker[1])
        if season is None:
            for parent in reversed((meta.root_name, *parts[:-1])):
                season = tmdb.parse_release_name(parent).season
                if season is not None:
                    break
        if season is not None and episode is not None:
            episodes.setdefault(season, set()).add(episode)
    return episodes


def infer_series_pack(meta: TorrentMeta, title: str, season_counts=None, *, series_ended: bool = False) -> str:
    """Never claim a complete season from its name or number of files alone."""
    videos = pack_videos(meta)
    if not videos:
        return ""
    if re.search(r"(?i)\b(?:int[eé]grale|s[eé]rie[._ -]+compl[eè]te)\b", title):
        return "Série complète"
    seasons = pack_seasons(meta)
    episodes = pack_episode_map(meta)
    if series_ended and season_counts and all(count > 0 for count in season_counts.values()):
        # Certaines intégrales d'anime numérotent E001…E153 indépendamment
        # du découpage des saisons par TMDB.
        normal = set(episodes) == set(season_counts) and all(episodes.get(season) == set(range(1, count + 1)) for season, count in season_counts.items())
        absolute = set()
        for parts in videos:
            match = re.search(r"(?i)(?:^|[ ._-])E(?:P)?[ ._-]*(\d{1,4})(?=$|[ ._-])", parts[-1])
            if match:
                absolute.add(int(match[1]))
        total = sum(season_counts.values())
        if (normal or absolute == set(range(1, total + 1))) and len(videos) >= total:
            return "Série complète"
    if len(videos) == 1 and sum(map(len, episodes.values())) == 1:
        return "Épisode"
    if season_counts and len(seasons) == 1:
        season = next(iter(seasons))
        count = season_counts.get(season)
        if count and episodes.get(season) == set(range(1, count + 1)) and len(videos) >= count:
            return "Saison complète"
        if count and episodes.get(season):
            return "Pack en cours"
    if len(seasons) > 1:
        return "Plusieurs saisons"
    if re.search(r"(?i)\b(?:saison[._ -]+(?:\d{1,2}[._ -]+)?compl[eè]te|complete[._ -]+season|S\d{1,2}[._ -]+(?:complete|compl[eè]te))\b", title):
        return "Saison complète"
    return "Pack en cours"


def suggest_veldra_title(item: PreviewItem) -> str:
    """Propose un titre affiché au format Actuel à partir des informations connues."""
    if item.category_slug not in {"films", "series"}:
        return ""
    original = re.sub(r"(?i)(?:\.(?:torrent|mkv|mp4|avi|m4v|ts|mov|webm))+$", "", item.title.strip())
    if item.meta is not None and not re.search(r"(?i)\b(?:480p|576p|720p|1080[pi]|1440p|2160p|bluray|web[._ -]?dl|web[._ -]?rip)\b", original):
        videos = pack_videos(item.meta)
        if len(videos) == 1:
            filename = Path(videos[0][-1]).stem
            if re.search(r"(?i)\b(?:480p|576p|720p|1080[pi]|1440p|2160p|bluray|web[._ -]?dl|web[._ -]?rip)\b", filename):
                original = filename
    parsed = tmdb.parse_release_name(original)
    title = unicodedata.normalize("NFKD", parsed.query).encode("ascii", "ignore").decode("ascii")
    title = ".".join(re.findall(r"[A-Za-z0-9]+", title))
    if not title:
        return ""
    attributes = {
        key: re.sub(r"\s*\((?:auto|manuel|csv|règle)(?:\s*,[^()]*)?\)$", "", value, flags=re.I)
        for label in item.attribute_labels if " : " in label
        for key, value in [label.split(" : ", 1)]
    }
    marker = ""
    if item.category_slug == "films" and parsed.year:
        marker = str(parsed.year)
    elif item.category_slug == "series":
        if attributes.get("Découpage") == "Série complète":
            marker = "INTEGRALE"
        elif attributes.get("Découpage") == "Saison complète" and item.meta and len(seasons := pack_seasons(item.meta)) == 1:
            marker = f"S{next(iter(seasons)):02d}"
        elif parsed.season:
            marker = f"S{parsed.season:02d}"
            if parsed.episode:
                marker += f"E{parsed.episode:02d}"

    pack_names = [Path(parts[-1]).stem for parts in pack_videos(item.meta)] if item.meta and item.meta.multi_file else []

    def consensus(values: list[str]) -> str:
        known = [value for value in values if value]
        if not known or len(known) * 5 < len(values) * 4 or len({value.casefold() for value in known}) != 1:
            return ""
        return known[0]

    def token(pattern: str) -> str:
        found = re.search(pattern, original, re.IGNORECASE)
        if found:
            return found[0]
        return consensus([match[0] if (match := re.search(pattern, name, re.I)) else "" for name in pack_names])

    language = token(r"\b(?:MULTi|VF2|FRENCH)[._ -](?:MULTi|VF2|TRUEFRENCH|VFF|VFI|VOF|VFQ)\b|\b(?:MULTi|VF2|TRUEFRENCH|FRENCH|VOSTFR|VFF|VFI|VOF|VFQ|VO)\b")
    if language:
        language = re.sub(r"\bMULTI\b", "MULTi", re.sub(r"[._ -]", ".", language.upper()))
    else:
        language = attributes.get("Langue audio", "").split(" (", 1)[0]
    language = re.sub(r"\bTRUEFRENCH\b", "VFF", language, flags=re.I)
    resolution = token(r"\b(?:480p|576p|720p|1080[pi]|1440p|2160p)\b").lower()
    resolution = resolution or attributes.get("Résolution", "").split(" / ")[-1]
    declared_source = token(r"\b(?:WEB[._ -]?DL|WEB[._ -]?RIP|Blu[._ -]?Ray(?:[._ -]REMUX)?|BDRip|HDTV|DVDRip|WEB)\b")
    source = declared_source or attributes.get("Source", "")
    source_key = re.sub(r"[._ -]", "", source.lower())
    source = {"webdl": "WEB-DL", "webrip": "WEBRip", "web": "WEB", "bluray": "BluRay",
              "blurayremux": "BluRay.REMUX", "bdrip": "BDRip",
              "hdtv": "HDTV", "dvdrip": "DVDRip"}.get(source_key, "")
    codec = token(r"\b(?:x26[45]|h[._ -]?26[45]|AV1|HEVC|AVC)\b")
    codec = re.sub(r"[._ -]", "", codec) or item.detected_video_codec
    quality = re.search(r"\b(?:480p|576p|720p|1080[pi]|1440p|2160p)\b", original, re.I)
    technical = original[quality.end():] if quality else ""
    team = re.search(r"-([A-Za-z0-9][A-Za-z0-9_]*)$", technical)
    if team and team[1].casefold() in {"dl", "rip", "hd", "ac3", "remux"}:
        team = None
    if team:
        technical = technical[:team.start()]
    declared = r"\b(?:HDR10\+?|HDR|DV|SDR|DTS[._ -]HD[._ -]MA|DTS|TRUEHD|THD|ATMOS|E[._ -]?AC3|AC3|DDP|AAC|FLAC)(?:[._ -]?[1257]\.[01])?(?![\w+])"
    technical_tags = list(dict.fromkeys(match[0].upper() for match in re.finditer(declared, technical, re.I)))
    if not technical_tags and pack_names:
        def tags_in_name(name):
            marker = re.search(r"\b(?:E?(?:480p|576p|720p|1080[pi]|1440p|2160p)|BDRip|BluRay|WEB[._ -]?DL|WEBRip|HDTV|DVDRip)\b", name, re.I)
            return ".".join(dict.fromkeys(match[0].upper() for match in re.finditer(declared, name[marker.end():] if marker else "", re.I)))
        common_tags = consensus([tags_in_name(name) for name in pack_names])
        technical_tags = common_tags.split(".") if common_tags else []
    if not team and pack_names:
        common_team = consensus([match[1] if (re.search(r"\b(?:x26[45]|h[._ -]?26[45]|AV1|HEVC|AVC|BDRip|BluRay|WEB[._ -]?DL|WEBRip|HDTV|DVDRip)\b", name, re.I) and (match := re.search(r"-([A-Za-z0-9][A-Za-z0-9_]*)$", name))) else "" for name in pack_names])
        if common_team.casefold() in {"dl", "rip", "hd", "ac3", "remux"}:
            common_team = ""
    else:
        common_team = ""
    edition = [tag for tag in ("IMAX", "CUSTOM", "REPACK", "PROPER") if token(r"\b" + tag + r"\b")]
    platform = token(r"\b(?:AMZN|DSNP|NF|ATVP|HMAX)\b") if source.startswith("WEB") else ""
    remastered = "REMASTERED" if token(r"\bREMASTERED\b") else ""
    parts = [title, marker, *edition, language, resolution, platform, source, remastered, *technical_tags, codec]
    proposed = ".".join(part for part in parts if part)
    release_group = team[1] if team else common_team
    return proposed + (f"-{release_group}" if release_group else "")


def pack_attribute_hints(meta: TorrentMeta, title: str, *, series_pack: bool = True, season_counts=None, series_ended: bool = False) -> dict[str, str]:
    videos = pack_videos(meta)
    if not meta.multi_file or not videos:
        return {}
    hints = {}
    if series_pack:
        hints["decoupage"] = infer_series_pack(meta, title, season_counts, series_ended=series_ended)

    resolution_pattern = r"(?<![a-z0-9])(?:480p|576p|720p|1080[pi]|1440p|2160p)(?![a-z0-9])"
    resolutions = [set(re.findall(resolution_pattern, p[-1].lower())) for p in videos]
    resolution_tags = set.union(*resolutions)
    if all(len(values) == 1 for values in resolutions):
        hints["resolution"] = next(iter(resolution_tags)) if len(resolution_tags) == 1 else "Variable"
    elif len(resolution_tags) == 1 and sum(len(values) == 1 for values in resolutions) >= max(2, (4 * len(resolutions) + 4) // 5):
        # Une annexe vidéo ou un épisode au nom incomplet ne doit pas faire
        # perdre une résolution commune à la grande majorité du pack.
        hints["resolution"] = next(iter(resolution_tags))
    elif len(resolution_tags) > 1 and sum(len(values) == 1 for values in resolutions) >= 2:
        hints["resolution"] = "Variable"
    elif series_pack:
        title_resolution = set(re.findall(resolution_pattern, title.lower()))
        if len(title_resolution) == 1 and resolution_tags <= title_resolution:
            hints["resolution"] = next(iter(title_resolution))

    source_patterns = (
        (r"(?i)\buhd[._ -]+blu[._ -]?ray\b", "UHD BluRay"),
        (r"(?i)\bblu[._ -]?ray[._ -]+remux\b", "BluRay Remux"),
        (BLURAY_SOURCE_PATTERN, "BluRay"),
        (r"(?i)\bweb[._ -]?dl\b", "WEB-DL"),
        (r"(?i)\bweb[._ -]?rip\b", "WEBRip"),
        (r"(?i)\bbdrip\b", "BDRip"),
    )
    sources = {
        next((label for pattern, label in source_patterns if re.search(pattern, parts[-1])), None)
        for parts in videos
    }
    confirmed_sources = sources - {None}
    title_source = next((label for pattern, label in source_patterns if re.search(pattern, title)), None)
    if len(sources) == 1 and confirmed_sources:
        hints["source"] = next(iter(confirmed_sources))
    elif series_pack and title_source and confirmed_sources <= {title_source}:
        hints["source"] = title_source

    if not series_pack:
        return hints
    audio_patterns = (
        (r"(?i)\bMULTI\b", "MULTi"),
        (r"(?i)\b(?:TRUEFRENCH|VFF)\b", "VFF (France)"),
        (r"(?i)\bVOST[._ -]?FR\b", "VOSTFR"),
        (r"(?i)\bVFQ\b", "VFQ (Québec)"),
        (r"(?i)\bVFI\b", "VFI"),
    )
    languages = {
        next((label for pattern, label in audio_patterns if re.search(pattern, parts[-1])), None)
        for parts in videos
    }
    known_languages = languages - {None}
    title_language = next((label for pattern, label in audio_patterns if re.search(pattern, title)), None)
    if len(languages) == 1 and known_languages:
        hints["langue-audio"] = next(iter(known_languages))
    elif title_language and known_languages <= {title_language}:
        hints["langue-audio"] = title_language
    return hints


class MissingAttributes(ValueError):
    def __init__(self, missing: list[str], ids: list[int], labels: list[str]) -> None:
        super().__init__("attribut obligatoire manquant : " + ", ".join(missing)
                         + " (double-cliquez sur la ligne pour le choisir)")
        self.ids = ids
        self.labels = labels


def resolve_attributes(
    config: Config,
    override: Optional[dict[str, str]],
    title: str,
    category_id: int,
    catalog: Catalog,
    meta: Optional[TorrentMeta] = None,
    pack_kind: Optional[str] = None,
    season_counts: Optional[dict[int, int]] = None,
    auto: Optional["attrs.Detection"] = None,
    series_ended: bool = False,
) -> tuple[list[int], list[str]]:
    """Résout les attributs d'un envoi et vérifie les attributs obligatoires.

    Sources, par ordre de priorité : colonne `attributes` du CSV (ou correction
    faite dans la fenêtre), puis règles `attribute_rules`, puis reconnaissance
    automatique (nom, NFO, MediaInfo). Une source moins prioritaire ne remplit
    que les groupes encore vides. Chaque élément est un identifiant de valeur
    (`12`), un couple `groupe:valeur` (`qualite:1080p`) ou un nom de valeur
    seul s'il n'est pas ambigu dans la catégorie.

    Retourne (identifiants, libellés). Lève ValueError si un attribut est
    inconnu ou si un attribut obligatoire manque.
    """
    tokens: list[tuple[str, str]] = []
    if override:
        for key in ("attributes", "attributs"):
            if override.get(key):
                tokens.extend(("manuel", token) for token in _split_list(override[key]))
    for rule in config.attribute_rules:
        try:
            if re.search(rule["pattern"], title):
                tokens.append(("règle", rule["attribute"].strip()))
        except re.error:
            continue

    category = catalog.categories.get(category_id)
    if category is None and not catalog.offline:
        raise ValueError(f"catégorie inconnue : {category_id}")
    groups = category.groups if category else []

    ids: list[int] = []
    labels: list[str] = []
    chosen_by_group: dict[int, list[int]] = {}

    def group_of(value_id: int) -> Optional[AttributeGroup]:
        for group in groups:
            if value_id in group.values:
                return group
        return None

    def add(value_id: int, origin: str, *, same_detection: bool = False) -> None:
        if value_id in ids:
            return
        group = group_of(value_id)
        if origin != "manuel" and group is not None and group.id is not None:
            # Une règle ou la détection ne complète qu'un groupe encore vide.
            if chosen_by_group.get(group.id) and (not group.multiple or (origin != "règle" and not same_detection)):
                return
        ids.append(value_id)
        suffix = "" if origin == "manuel" else f" ({origin})"
        if group is not None and group.id is not None:
            chosen_by_group.setdefault(group.id, []).append(value_id)
            labels.append(f"{group.label} : {group.values[value_id][1]}{suffix}")
        else:
            labels.append(f"#{value_id}{suffix}")

    for origin, token in tokens:
        value_id: Optional[int] = None

        if token.isdigit():
            value_id = int(token)
        elif not catalog.has_attribute_info:
            if catalog.offline:
                labels.append(f"{token} (non vérifié hors-ligne)")
                continue
            raise ValueError(
                f"attribut « {token} » : ce site ne publie pas encore les attributs, "
                "indiquez leur identifiant numérique"
            )
        else:
            if ":" in token:
                group_key, value_key = (part.strip() for part in token.split(":", 1))
                candidates = [g for g in groups if g.slug == _slug(group_key) or g.name.lower() == group_key.lower()]
            else:
                value_key = token
                candidates = list(groups)
            matches = [
                vid
                for group in candidates
                for vid, (slug, name) in group.values.items()
                if slug == _slug(value_key) or name.lower() == value_key.lower()
            ]
            if not matches:
                if origin == "règle":
                    continue  # règle écrite pour une autre catégorie
                raise ValueError(f"attribut inconnu pour cette catégorie : {token}")
            if len(matches) > 1:
                raise ValueError(f"attribut ambigu : {token} (précisez groupe:valeur)")
            value_id = matches[0]

        group = group_of(value_id)
        if catalog.has_attribute_info and group is None:
            raise ValueError(f"attribut inconnu pour cette catégorie : {value_id}")
        if pack_kind and group is not None and group.slug == "decoupage":
            continue  # le découpage d'un pack est fixé par l'analyse du pack
        add(value_id, origin)

    for group in groups:
        if group.id is not None and not group.multiple and len(chosen_by_group.get(group.id, [])) > 1:
            raise ValueError(f"un seul choix possible pour l'attribut « {group.label} »")

    hints = (pack_attribute_hints(meta, title, series_pack=bool(category and category.slug == "series"), season_counts=season_counts, series_ended=series_ended)
             if meta is not None and meta.multi_file else {})
    if pack_kind:
        hints["decoupage"] = pack_kind
    elif category and category.slug == "series" and meta is not None and not meta.multi_file and tmdb.parse_release_name(title).episode is not None:
        hints["decoupage"] = "Épisode"
    if (meta is None or not meta.multi_file) and re.search(BLURAY_SOURCE_PATTERN, title):
        hints["source"] = "BluRay"
    if category and category.slug in {"films", "series"}:
        if meta is None or not meta.multi_file:
            resolutions = set(re.findall(r"(?i)\b(?:480p|576p|720p|1080[pi]|1440p|2160p)\b", title.lower()))
            if len(resolutions) == 1:
                hints.setdefault("resolution", next(iter(resolutions)))
            for pattern, label in ((r"(?i)\bWEB[._ -]?DL\b", "WEB-DL"), (r"(?i)\bWEB[._ -]?RIP\b", "WEBRip")):
                if re.search(pattern, title):
                    hints.setdefault("source", label)
                    break
        if not hints.get("source") and re.search(r"(?i)\bWEB\b(?![._ -]*(?:DL|RIP)\b)", title):
            hints["source"] = "WEB — non précisé"
    if hints:
        for group in groups:
            name_hint = hints.get(group.slug)
            if not name_hint or any(vid in group.values for vid in ids):
                continue
            canonical = _slug(name_hint).replace("-", "")
            aliases = {canonical, "4k2160p"} if canonical == "2160p" else {canonical}
            matches = [
                (vid, name) for vid, (slug, name) in group.values.items()
                if aliases.intersection((slug.replace("-", ""), _slug(name).replace("-", "")))
            ]
            if len(matches) == 1:
                add(matches[0][0], "auto, pack" if meta is not None and meta.multi_file else "auto, nom")

    if auto is not None:
        for group in groups:
            if group.id is None or chosen_by_group.get(group.id):
                continue
            if pack_kind and group.slug == "decoupage":
                continue
            for value_id in auto.by_group.get(group.id, []):
                add(value_id, f"auto, {auto.sources.get(value_id, 'nom')}", same_detection=True)

    missing: list[str] = []
    for group in groups:
        if not group.required:
            continue
        if group.values:
            if not any(vid in group.values for vid in ids):
                missing.append(group.label)
        elif not ids:
            # Valeurs non publiées : on ne peut vérifier que la présence d'au
            # moins un attribut ; le serveur fera le contrôle exact.
            missing.append(group.label)
    if missing:
        raise MissingAttributes(missing, ids, labels)

    return ids, labels


def build_description(
    config: Config,
    override: Optional[dict[str, str]],
    title: str,
    meta: TorrentMeta,
) -> str:
    """Construit la description et vérifie la longueur exigée par le site.

    Lève ValueError si la description retenue est trop courte ou trop longue :
    une description du CSV trop courte n'est jamais remplacée en silence.
    """
    source = "gabarit"
    text = ""

    if override:
        for key in ("description", "desc"):
            if override.get(key, "").strip():
                text = override[key].strip()
                source = "CSV"
                break

    if not text:
        sidecar = meta.path.with_suffix(".txt")
        if is_safe_sidecar(sidecar, MAX_TEXT_SIDECAR_BYTES):
            candidate = read_regular_file(sidecar, MAX_TEXT_SIDECAR_BYTES).decode("utf-8", "replace").strip()
            if len(candidate) >= DESCRIPTION_MIN_LENGTH:
                text = candidate
                source = f"fichier {sidecar.name}"

    if not text:
        try:
            text = config.description_template.format(
                title=title,
                size=human_size(meta.size),
                files=meta.file_count,
                filename=meta.path.name,
            ).strip()
        except (KeyError, IndexError, ValueError) as exc:
            raise ValueError(f"description_template invalide : {exc}") from exc

    if len(text) < DESCRIPTION_MIN_LENGTH:
        raise ValueError(
            f"description trop courte ({source}) : {len(text)} caractère(s), "
            f"{DESCRIPTION_MIN_LENGTH} minimum"
        )
    if len(text) > DESCRIPTION_MAX_LENGTH:
        raise ValueError(
            f"description trop longue ({source}) : {len(text)} caractères, "
            f"{DESCRIPTION_MAX_LENGTH} maximum"
        )

    return text


# Fichiers joints : bornes de taille, et jamais de lien symbolique. Un dossier
# téléchargé pourrait contenir `Film.nfo` pointant vers un fichier privé de la
# machine, qui serait alors publié sur le site.
MAX_TEXT_SIDECAR_BYTES = 256 * 1024
MAX_NFO_BYTES = 1024 * 1024
MAX_SCREENSHOT_BYTES = 16 * 1024 * 1024
# Côté site (config/site.php): screens max_bytes = 8 Mio. On filtre à l'envoi.
MAX_COVER_BYTES = 8 * 1024 * 1024
COVER_NAMES = ("cover", "folder", "poster", "front")


def read_regular_file(path: Path, maximum: int) -> bytes:
    """Lit un fichier borné, en refusant les liens et les remplacements pendant l’ouverture."""
    before = path.lstat()
    if not stat.S_ISREG(before.st_mode):
        raise ValueError("Fichier non ordinaire refusé.")
    if before.st_size > maximum:
        raise ValueError("Fichier trop volumineux (taille maximale dépassée).")
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    with os.fdopen(os.open(path, flags), "rb") as handle:
        current = os.fstat(handle.fileno())
        if (not stat.S_ISREG(current.st_mode) or
                (current.st_dev, current.st_ino) != (before.st_dev, before.st_ino)):
            raise ValueError("Le fichier a changé pendant son ouverture.")
        content = handle.read(maximum + 1)
    if len(content) > maximum:
        raise ValueError("Fichier trop volumineux (taille maximale dépassée).")
    return content


def is_safe_sidecar(path: Path, max_bytes: int) -> bool:
    """Vrai pour un fichier ordinaire (pas un lien), de taille raisonnable."""
    try:
        info = path.lstat()
    except OSError:
        return False
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
        return False
    return info.st_size <= max_bytes


# Un dossier peut contenir des milliers de .torrent : relire le répertoire
# pour chaque fichier serait coûteux. On le met en cache pour la durée du lot.
_DIR_LISTING_CACHE: dict[Path, tuple[Path, ...]] = {}


def find_screenshots(config: Config, meta: TorrentMeta) -> list[Path]:
    """Captures associées à ce torrent exact.

    Sont retenues `Radical.jpg` et les variantes numérotées `Radical-1.png`,
    `Radical_2.webp`, `Radical 3.jpg`, `Radical.4.gif`. Une image d'un autre
    torrent dont le nom commence pareil (`Radical.Extended.jpg`) est exclue.
    """
    base = meta.path.stem
    parent = meta.path.parent
    pattern = re.compile(re.escape(base) + r"(?:[-_. ]\(?\d{1,3}\)?)?", re.IGNORECASE)

    if parent not in _DIR_LISTING_CACHE:
        _DIR_LISTING_CACHE[parent] = tuple(p for p in parent.iterdir() if p.is_file())

    candidates: list[Path] = []
    for candidate in _DIR_LISTING_CACHE[parent]:
        if candidate == meta.path:
            continue
        if candidate.suffix.lower() not in config.screenshot_extensions:
            continue
        if pattern.fullmatch(candidate.stem) and is_safe_sidecar(candidate, MAX_SCREENSHOT_BYTES):
            candidates.append(candidate)

    def order(path: Path) -> tuple[int, str]:
        digits = re.findall(r"\d+", path.stem[len(base):])
        return (int(digits[-1]) if digits else -1, path.name)

    candidates.sort(key=order)
    return candidates[: max(0, int(config.max_screenshots))]


def find_cover_in_dir(directory: Path) -> Optional[Path]:
    """cover.* / folder.* / poster.* / front.* dans un dossier (casse-insensible)."""
    if not directory.is_dir() or directory.is_symlink():
        return None
    try:
        for candidate in sorted(directory.iterdir()):
            if candidate.suffix.lower() not in (".jpg", ".jpeg", ".png", ".webp", ".gif"):
                continue
            if candidate.stem.lower() in COVER_NAMES and is_safe_sidecar(candidate, MAX_COVER_BYTES):
                return candidate
    except OSError:
        return None
    return None


AUDIO_EXTENSIONS = {".m4b", ".mp3", ".m4a", ".flac", ".ogg", ".opus", ".aac", ".wav"}


def nfo_candidates(meta: TorrentMeta) -> list[tuple[str, ...]]:
    """Cherche l’annexe du torrent, puis le rapport du média principal (vidéo
    ou, pour un livre audio, du .m4b/.mp3…), enfin le .nfo nommé comme le pack."""
    candidates = [(meta.path.with_suffix(".nfo").name,)]
    if meta.multi_file and meta.root_name:
        candidates.append((meta.root_name + ".nfo",))
    media = [(parts, size) for parts, size in meta.files
             if parts and Path(parts[-1]).suffix.lower() in attrs.VIDEO_EXTENSIONS | AUDIO_EXTENSIONS]
    videos = [m for m in media if Path(m[0][-1]).suffix.lower() in attrs.VIDEO_EXTENSIONS]
    if videos:
        ordered = sorted(videos)
        representatives = [ordered[0], max(videos, key=lambda member: member[1]), ordered[len(ordered)//2], ordered[-1]]
    else:
        # Livre audio / musique : le plus gros fichier audio tient lieu de « principal ».
        representatives = [max(media, key=lambda member: member[1])] if media else []
    for parts, _ in representatives:
        base, video = parts[:-1], parts[-1]
        for prefix in ((meta.root_name,), ()) if meta.multi_file else ((),):
            candidates.extend(prefix + base + (name,) for name in
                              (video + ".MediaInfo.nfo", video + ".nfo", Path(video).stem + ".nfo"))
    return list(dict.fromkeys(candidates))


def find_nfo(meta: TorrentMeta, origin_dirs: tuple[Path, ...] = (), data_dir: Optional[Path] = None, relative_parent: tuple[str, ...] = ()) -> Optional[Path]:
    """.nfo à côté du .torrent, dans le dossier des données résolu (data_dir +
    chemin relatif + racine du pack), ou dans le dossier d'origine mémorisé à
    la création."""
    bases = [meta.path.parent]
    if data_dir is not None:
        root = Path(data_dir).expanduser()
        if root.is_dir() and not root.is_symlink():
            bases.append(root.joinpath(*relative_parent) / meta.root_name if meta.multi_file else root.joinpath(*relative_parent))
            bases.append(root / meta.root_name if meta.multi_file else root)
    for origin in origin_dirs:
        root = Path(origin).expanduser()
        if root.is_dir() and not root.is_symlink():
            bases.append(root / meta.root_name if meta.multi_file else root)
    for base in bases:
        for parts in nfo_candidates(meta):
            candidate = base.joinpath(*parts)
            if any(parent.is_symlink() for parent in candidate.parents if base in parent.parents):
                continue
            if is_safe_sidecar(candidate, MAX_NFO_BYTES):
                return candidate
    return None


@dataclass
class PreviewItem:
    """Résultat de l'analyse locale d'un .torrent, avant tout envoi."""

    path: Path
    meta: Optional[TorrentMeta] = None
    title: str = ""
    category_slug: str = ""
    category_id: Optional[int] = None
    description: str = ""
    nfo: Optional[Path] = None
    screenshots: list[Path] = field(default_factory=list)
    cover: Optional[Path] = None  # cover trouvée (pack ou choisie à la main) -> envoyée en 1ʳᵉ position de screenshots[]
    attribute_input: str = ""
    detected_video_codec: str = ""
    nfo_text: str = ""  # contenu du .nfo lu une seule fois (mis en cache par build_preview)
    tmdb_season_counts: dict[int, int] = field(default_factory=dict)
    tmdb_series_ended: bool = False
    attribute_ids: list[int] = field(default_factory=list)
    attribute_labels: list[str] = field(default_factory=list)
    extra: dict[str, Any] = field(default_factory=dict)
    seed_note: str = ""
    tmdb_note: str = ""
    error: Optional[str] = None
    invalid_format: bool = False
    category_error: Optional[str] = None
    origin_path: Optional[Path] = None
    client_data_dir: str = ""
    technical_features: list[str] = field(default_factory=list)
    meta_note: str = ""
    meta_match: Optional["meta_module.MetaMatch"] = None  # mis en cache par apply_meta


def detect_attributes(config: Config, item: PreviewItem, catalog: Catalog) -> Optional["attrs.Detection"]:
    """Reconnaît résolution, source, codecs, langues… pour la catégorie choisie."""
    category = catalog.categories.get(item.category_id) if item.category_id is not None else None
    if category is None or not category.groups or item.meta is None:
        return None

    sources: list[tuple[str, list[str]]] = []
    if item.technical_features:
        sources.append(("NFO échantillonné", item.technical_features))
    if config.use_mediainfo and config.data_dir and attrs.mediainfo_available():
        try:
            files = seed._file_paths(item.meta, Path(config.data_dir).expanduser())
            video = attrs.main_video_file(files)
            if video is not None:
                sources.append(("MediaInfo", attrs.features_from_mediainfo(video)))
        except OSError:
            pass
    if item.nfo_text:
        sources.append(("NFO", attrs.features_from_nfo(item.nfo_text)))
    sources.append(("nom", attrs.features_from_text(f"{item.meta.name} {item.path.stem}")))
    return attrs.match_groups(category.groups, sources)


def build_preview(
    config: Config,
    torrent_path: Path,
    relative: Path,
    overrides: dict[str, dict[str, str]],
    forced_category: Optional[str],
    catalog: Catalog,
    *,
    pack_kind: Optional[str] = None,
    origin_path: Optional[Path] = None,
) -> PreviewItem:
    """Analyse un .torrent et résout titre, catégorie, description et annexes.

    Ne fait aucune requête réseau : c'est la brique commune au dry-run, au
    mode hors-ligne, à l'envoi réel et à l'interface graphique.
    """
    item = PreviewItem(path=torrent_path, origin_path=origin_path)

    try:
        item.meta = read_torrent(torrent_path)
    except BencodeError as exc:
        item.error = f"format torrent invalide : {exc}"
        item.invalid_format = True
        return item
    except OSError as exc:
        item.error = f"lecture impossible : {exc}"
        return item

    meta = item.meta
    override = overrides.get("hash:" + meta.info_hash.lower()) or find_override(relative, overrides)
    if override:
        item.attribute_input = ",".join(
            override[key] for key in ("attributes", "attributs") if override.get(key)
        )

    # Titre : CSV > nommage scène (fichier principal du pack, sans extension) >
    # nom interne du torrent > nom de fichier. Le serveur borne à 255 caractères.
    title = ""
    if override:
        title = override.get("title") or override.get("titre") or ""
    scene_name = ""
    principal = attrs.main_media_file([(Path("/".join(parts)) if parts else None, size) for parts, size in meta.files])
    if principal is not None:
        scene_name = principal.stem  # nom du fichier principal sans extension
    elif meta.multi_file and re.search(r"-[a-f0-9]{16}$", torrent_path.stem):
        parents = {parts[:-1] for parts, _ in meta.files if parts and Path(parts[-1]).suffix.lower() in {".m4b", ".mp3", ".m4a", ".flac", ".ogg", ".opus", ".aac", ".wav"}}
        if len(parents) == 1:
            parent = next(iter(parents))
            if parent:
                digest = hashlib.sha256("/".join(parent).encode()).hexdigest()[:16]
                if torrent_path.stem == f"{parent[-1][:50]}-{digest}":
                    scene_name = parent[-1]
    item.title = (title.strip() or scene_name or meta.name or torrent_path.stem)[:255]

    data_dir = Path(config.data_dir).expanduser() if config.data_dir else None
    relative_parent = relative.parent.parts  # () si le .torrent est à la racine du dossier scanné
    origin_dirs = tuple(Path(p) for p in (config.create_origins.get(meta.info_hash.lower()) or ()) if p)
    try:
        item.nfo = find_nfo(meta, origin_dirs, data_dir, relative_parent)
        if item.nfo is None and config.remote_nfo_fetcher is not None:
            # data_dir ou origine sur la seedbox (sftp:) : le .nfo du pack est
            # téléchargé à la demande dans un dossier temporaire local.
            item.nfo = config.remote_nfo_fetcher(meta, relative_parent, origin_dirs)
        item.nfo_text = attrs.read_nfo_text(item.nfo) if item.nfo is not None else ""
        item.screenshots = find_screenshots(config, meta)
        # Cover auto : d'abord à côté du .torrent, puis dans le pack résolu
        # (même logique que le .nfo : data_dir/origine, local ou seedbox).
        item.cover = find_cover_in_dir(meta.path.parent)
        if item.cover is None and config.remote_pack_resolver is not None:
            # Pack sur la seedbox : résolu via l'index data_dir (comme le .nfo),
            # puis cover cherchée dans ce pack distant (chemin sftp:).
            pack_remote = config.remote_pack_resolver(meta)
            if pack_remote:
                import posixpath
                for name in COVER_NAMES:
                    for ext in (".jpg", ".jpeg", ".png", ".webp", ".gif"):
                        candidate = "sftp:" + posixpath.join(pack_remote, name + ext)
                        item.cover = Path(candidate)
                        break
                    if item.cover is not None:
                        break
        elif item.cover is None:
            # Pack local : exact d'abord, puis nom normalisé (nommage scène vs
            # dossier réel avec espaces).
            pack_dirs: list[Path] = []
            for base in ([data_dir] if data_dir else []) + list(origin_dirs):
                pack_dirs.append((base / meta.root_name) if (meta.multi_file and meta.root_name) else base)
                pack_dirs.append(base)
            seen: set = set()
            for pack_dir in pack_dirs:
                if pack_dir in seen:
                    continue
                seen.add(pack_dir)
                found = find_cover_in_dir(pack_dir)
                if found is None and pack_dir.is_dir():
                    target = attrs.norm(meta.root_name)
                    try:
                        for sub in pack_dir.iterdir():
                            if sub.is_dir() and not sub.is_symlink():
                                n = attrs.norm(sub.name)
                                if n and target and (n == target or n in target):
                                    found = find_cover_in_dir(sub)
                                    if found:
                                        break
                    except OSError:
                        pass
                if found is not None:
                    item.cover = found
                    break
        if item.cover is not None and config.remote_cover_fetcher is not None and str(item.cover).startswith("sftp:/"):
            item.cover = config.remote_cover_fetcher(str(item.cover))
    except OSError as exc:
        item.error = f"lecture impossible : {exc}"
        return item

    extra: dict[str, Any] = {
        "team_id": config.team_id,
        "is_freeleech": config.is_freeleech,
        "is_exclusive": config.is_exclusive,
        "show_uploader": config.show_uploader,
    }
    if override:
        for key in ("team_id", "tmdb_id", "imdb_id", "tvdb_id"):
            if override.get(key):
                extra[key] = override[key]
        if override.get("tmdb_type") in {"movie", "tv"}:
            extra["tmdb_type"] = override["tmdb_type"]
        for key in ("is_freeleech", "is_exclusive", "show_uploader"):
            if override.get(key):
                extra[key] = override[key].lower() in ("1", "true", "oui", "yes", "on")
    item.extra = extra

    try:
        item.description = build_description(config, override, item.title, meta)
    except (ValueError, OSError) as exc:
        item.error = str(exc)
        return item

    validate_preview_category(item, config, override, forced_category, catalog, pack_kind=pack_kind)
    return item


def validate_preview_category(item, config, override, forced_category, catalog, *, pack_kind=None) -> None:
    if item.error and item.error != item.category_error:
        return
    item.error = item.category_error = None
    item.category_id = None
    item.category_slug = ""
    item.attribute_ids = []
    item.attribute_labels = []
    item.extra.pop("attributes", None)

    try:
        item.category_id = resolve_category_id(
            config, override, forced_category, item.title, catalog, item.meta,
            origin_path=item.origin_path,
        )
        item.category_slug = catalog.slug_for(item.category_id)
        category = catalog.categories.get(item.category_id)
        if category is not None and not category.can_upload:
            raise ValueError(f"publication interdite dans la catégorie « {category.name} » pour ce compte")
        detection = detect_attributes(config, item, catalog) if config.auto_attributes else None
        item.attribute_ids, item.attribute_labels = resolve_attributes(
            config, override, item.title, item.category_id, catalog, item.meta, auto=detection,
            pack_kind=pack_kind if item.meta and item.meta.multi_file and item.category_slug == "series" else None,
            season_counts=item.tmdb_season_counts,
            series_ended=item.tmdb_series_ended,
        )
    except MissingAttributes as exc:
        item.attribute_ids, item.attribute_labels = exc.ids, exc.labels
        item.error = item.category_error = str(exc)
        return
    except ValueError as exc:
        item.error = item.category_error = str(exc)
        return

    item.extra["attributes"] = item.attribute_ids


# ---------------------------------------------------------------------------
# État local (reprise)
# ---------------------------------------------------------------------------


def scoped_state_path(path: Path, site: str, username: str) -> Path:
    """Do not reuse upload history across sites or accounts."""
    identity = hashlib.sha256((site.rstrip("/") + "\0" + username).encode("utf-8")).hexdigest()[:24]
    return path.with_name(f"{path.stem}-{identity}{path.suffix}")


def load_state(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {"version": STATE_VERSION, "uploads": {}}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as exc:
        raise SystemExit(
            f"État de reprise illisible ({path}) : {exc}\n"
            "Corrigez ou déplacez ce fichier : sans lui, des torrents déjà publiés "
            "seraient renvoyés."
        ) from exc
    if not isinstance(data, dict) or not isinstance(data.get("uploads"), dict):
        raise SystemExit(f"État de reprise invalide ({path}) : clé « uploads » absente.")
    return data


def save_state(path: Path, state: dict[str, Any]) -> None:
    """Écrit l'état de façon atomique : fichier temporaire, fsync, rename.

    Une coupure en plein milieu laisse l'ancien état intact plutôt qu'un JSON
    tronqué qui ferait tout renvoyer.
    """
    path = Path(path)
    directory = path.parent if str(path.parent) else Path(".")
    payload = json.dumps(state, ensure_ascii=False, indent=2).encode("utf-8")

    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=directory)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise

    if hasattr(os, "O_DIRECTORY"):
        try:
            dir_fd = os.open(directory, os.O_DIRECTORY)
        except OSError:
            return
        try:
            os.fsync(dir_fd)
        except OSError:
            pass
        finally:
            os.close(dir_fd)


# ---------------------------------------------------------------------------
# Rapport CSV, écrit au fil de l'eau
# ---------------------------------------------------------------------------

_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def csv_safe(value: Any) -> str:
    """Neutralise une cellule qui serait lue comme une formule par un tableur.

    Les titres et noms de fichiers viennent des .torrent : un nom commençant
    par « = » ne doit pas devenir une formule à l'ouverture du rapport.
    """
    text = "" if value is None else str(value)
    if text.startswith(_FORMULA_PREFIXES):
        return "'" + text
    return text


def csv_safe_row(values: Iterable[Any]) -> list[str]:
    return [csv_safe(value) for value in values]


REPORT_FIELDS = ["file", "info_hash", "title", "category", "status", "http_status", "id", "message"]


class Report:
    """Rapport CSV écrit ligne par ligne et vidé sur disque à chaque ligne.

    Une interruption (Ctrl+C, plantage, coupure) laisse donc un rapport
    complet jusqu'au dernier fichier traité.
    """

    def __init__(self, path: Path) -> None:
        self.path = path
        self.rows = 0
        self._handle = None
        self._writer: Optional[csv.DictWriter] = None

    def add(self, **row: Any) -> None:
        if self._writer is None:
            self._handle = self.path.open("w", encoding="utf-8", newline="")
            self._writer = csv.DictWriter(self._handle, fieldnames=REPORT_FIELDS)
            self._writer.writeheader()
        self._writer.writerow({key: csv_safe(row.get(key, "") or "") for key in REPORT_FIELDS})
        assert self._handle is not None
        self._handle.flush()
        self.rows += 1

    def close(self) -> None:
        if self._handle is not None:
            self._handle.close()
            self._handle = None


# ---------------------------------------------------------------------------
# Programme principal
# ---------------------------------------------------------------------------


def tmdb_client(config: Config, base_dir: Optional[Path] = None) -> Optional[tmdb.TmdbClient]:
    """Client TMDB pour le mode « ma clé », sinon None."""
    if config.tmdb_mode != "own":
        return None
    key = config.tmdb_key or tmdb.load_key(base_dir or app_dir())
    return tmdb.TmdbClient(key, config.tmdb_language)


def app_dir() -> Path:
    """Dossier du programme (à côté de l'exécutable une fois compilé)."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def _is_template_description(item: PreviewItem, config: Config) -> bool:
    if item.meta is None:
        return False
    try:
        template = config.description_template.format(
            title=item.title, size=human_size(item.meta.size),
            files=item.meta.file_count, filename=item.meta.path.name,
        ).strip()
    except (KeyError, IndexError, ValueError):
        return False
    return item.description == template


def _tmdb_release(item: PreviewItem) -> tmdb.ParsedName:
    parsed = tmdb.parse_release_name(item.meta.name)
    if item.category_slug == "series":
        parsed.kind = "tv"
    return parsed


def _can_enrich_tmdb(item: PreviewItem, config: Config) -> bool:
    return (
        item.meta is not None
        and (not item.error or item.error.startswith("attribut obligatoire manquant :"))
        and tmdb.category_wants_tmdb(item.category_slug, config.tmdb_categories)
    )


def _can_enrich_meta(item: PreviewItem, config: Config) -> bool:
    """Toutes les catégories : le NFO embarqué couvre films, séries, livres et musique.

    Pour les catégories TMDB (films/séries), le NFO ne sert que de repli quand
    TMDB n'a rien trouvé (ou est désactivé) : la présentation part alors du .nfo
    au lieu du gabarit automatique. Les fournisseurs réseau complètent pour
    les livres/audio.
    """
    if config.meta_mode != "auto" or item.meta is None:
        return False
    if item.error and not item.error.startswith("attribut obligatoire manquant :"):
        return False
    slug = (item.category_slug or "").lower()
    if tmdb.category_wants_tmdb(slug, config.tmdb_categories):
        # Repli NFO seulement si TMDB n'a rien produit : pas de note, erreur,
        # ou « aucune fiche » (une fiche trouvée ou fournie par le CSV prime).
        tmdb_failed = (not item.tmdb_note) or "aucune fiche" in item.tmdb_note or item.tmdb_note.startswith("TMDB : HTTP") or "injoignable" in item.tmdb_note
        return tmdb_failed and item.nfo is not None
    return True


def apply_meta(item: PreviewItem, config: Config) -> None:
    """Complète avec sa fiche (NFO > ASIN/iTunes > BnF > Open Library).

    Comme pour TMDB, une description écrite par l'utilisateur (CSV ou .txt)
    reste prioritaire : seules les descriptions issues du gabarit sont remplacées.
    """
    if not _can_enrich_meta(item, config):
        return
    release_name = item.meta.name or item.path.stem
    try:
        match, note = meta_module.lookup(release_name, item.nfo_text)
    except meta_module.MetaError as exc:
        item.meta_note = f"métadonnées : {exc}"
        return
    if match is None:
        item.meta_note = f"métadonnées : {note}"
        return
    item.meta_match = match
    main_file = ""
    if item.meta is not None:
        principal = attrs.main_media_file(seed._file_paths(item.meta, item.meta.path.parent))
        main_file = principal.name if principal is not None else ""
    if _is_template_description(item, config):
        # Fiche NFO seule : PAS de gabarit « Publication importée… » ni de taille/fichiers.
        item.description = match.description(release_name, human_size(item.meta.size), item.meta.file_count, main_file)[
            :DESCRIPTION_MAX_LENGTH
        ]
    item.meta_note = note


def apply_site_tmdb(item: PreviewItem, config: Config) -> None:
    """Mode « le site interroge TMDB » : prépare l'envoi de `tmdb_lookup`.

    Une description automatique est retirée pour que le site la remplace par
    celle de TMDB ; elle est gardée en secours si le site ne trouve rien.
    """
    if config.tmdb_mode != "site" or not _can_enrich_tmdb(item, config):
        return
    item.extra["tmdb_lookup"] = True
    if not item.extra.get("tmdb_id"):
        item.extra["tmdb_type"] = _tmdb_release(item).kind
    if _is_template_description(item, config):
        item.extra["_fallback_description"] = item.description
        item.description = ""
    item.tmdb_note = "TMDB : fiche cherchée par le site à l'envoi"


def apply_tmdb(
    item: PreviewItem,
    config: Config,
    client: Optional[tmdb.TmdbClient],
    overrides: Optional[dict[str, dict[str, str]]] = None,
    relative: Optional[Path] = None,
) -> None:
    """Complète un fichier prêt avec sa fiche TMDB (mode « ma clé »).

    Les identifiants déjà fournis par le CSV sont conservés. La description
    n'est remplacée que si elle vient du gabarit automatique : une description
    écrite par l'utilisateur (CSV ou .txt) reste prioritaire.
    """
    if client is None or not _can_enrich_tmdb(item, config):
        return
    override = (overrides.get("hash:" + item.meta.info_hash.lower()) or (find_override(relative, overrides) if relative else None)) if overrides else None
    if override and override.get("tmdb_id"):
        item.extra["tmdb_lookup"] = True
        item.extra.setdefault("tmdb_type", _tmdb_release(item).kind)
        item.tmdb_note = "fiche TMDB fournie par le CSV"
        return

    parsed = _tmdb_release(item)
    try:
        match = client.search(parsed)
    except tmdb.TmdbError as exc:
        item.tmdb_note = f"TMDB : {exc}"
        return
    if match is None:
        item.tmdb_note = f"TMDB : aucune fiche pour « {parsed.query} »"
        return

    item.extra["tmdb_id"] = match.tmdb_id
    if match.kind == "tv":
        item.tmdb_season_counts = match.season_counts
        item.tmdb_series_ended = match.series_ended and attrs.norm(parsed.query) in {attrs.norm(match.title), attrs.norm(match.original_title)}
    if match.imdb_id and not item.extra.get("imdb_id"):
        item.extra["imdb_id"] = match.imdb_id
    if match.tvdb_id and not item.extra.get("tvdb_id"):
        item.extra["tvdb_id"] = match.tvdb_id

    if _is_template_description(item, config):
        item.description = match.description(item.meta.name, human_size(item.meta.size), item.meta.file_count)[
            :DESCRIPTION_MAX_LENGTH
        ]
    # Avec l'identifiant trouvé, le site télécharge l'affiche, l'image de fond
    # et les genres ; il ne remplace jamais ce que le client envoie.
    item.extra["tmdb_lookup"] = True
    item.extra["tmdb_type"] = match.kind
    label = f"{match.title} ({match.year})" if match.year else match.title
    item.tmdb_note = f"TMDB : {label} — {'série' if match.kind == 'tv' else 'film'} #{match.tmdb_id}"


def seed_settings(config: Config) -> seed.SeedSettings:
    """Réglages de vérification du seed tirés de la configuration."""
    client = None
    if config.qbittorrent_url:
        client = seed.QBittorrent(
            config.qbittorrent_url, config.qbittorrent_username, config.qbittorrent_password
        )
    data_dir = Path(config.data_dir).expanduser() if config.data_dir else None
    return seed.SeedSettings(mode=config.seed_check, data_dir=data_dir, client=client)


def apply_seed_check(item: PreviewItem, settings: seed.SeedSettings) -> None:
    """Vérifie le seed d'un fichier prêt à partir ; l'écarte sinon."""
    if item.meta is None or item.error or not settings.enabled:
        return
    try:
        item.seed_note = seed.check_seed(item.meta, settings)
    except seed.SeedError as exc:
        item.error = f"pas en seed : {exc}" if not str(exc).startswith("pas en seed") else str(exc)


def format_wait(seconds: Optional[int]) -> str:
    """171000 → « 47 heures » ; 5400 → « 2 heures » ; 600 → « 10 minutes »."""
    if seconds is None:
        return ""
    seconds = max(0, int(seconds))
    if seconds < 3600:
        minutes = max(1, -(-seconds // 60))
        return f"{minutes} minute{'s' if minutes > 1 else ''}"
    hours = -(-seconds // 3600)  # arrondi au-dessus : on n'annonce jamais trop peu
    return f"{hours} heure{'s' if hours > 1 else ''}"


@dataclass
class AccountStatus:
    """Ce que /api/v1/moi dit du compte et du jeton."""

    username: str = ""
    role: str = ""
    role_label: str = ""
    upload_allowed: Optional[bool] = None  # None : le site ne le précise pas
    reason: str = ""
    message: str = ""
    available_at: str = ""
    wait_seconds: Optional[int] = None
    token_scopes: Optional[list[str]] = None
    token_can_upload: Optional[bool] = None
    staff: bool = False
    # Adresses d'annonce du compte (elles portent la clé personnelle : jamais
    # affichées ni journalisées), utilisées pour créer des .torrent.
    announce_urls: list[str] = field(default_factory=list, repr=False)

    @classmethod
    def from_payload(cls, data: dict[str, Any]) -> "AccountStatus":
        role = data.get("role") if isinstance(data.get("role"), dict) else {}
        upload = data.get("upload") if isinstance(data.get("upload"), dict) else {}
        scopes = data.get("token_scopes")
        allowed = upload.get("allowed") if "allowed" in upload else None
        return cls(
            username=str(data.get("username") or ""),
            role=str(role.get("name") or ""),
            role_label=str(role.get("label") or role.get("name") or ""),
            upload_allowed=allowed if isinstance(allowed, bool) else None,
            reason=str(upload.get("reason") or ""),
            message=str(upload.get("message") or ""),
            available_at=str(upload.get("available_at") or ""),
            wait_seconds=_int_or_none(upload.get("wait_seconds")),
            token_scopes=[str(x) for x in scopes] if isinstance(scopes, list) else None,
            token_can_upload=data.get("token_can_upload") if isinstance(data.get("token_can_upload"), bool) else None,
            staff=role.get("staff") is True,
            announce_urls=[str(u) for u in data.get("announce_urls") or [] if isinstance(u, str)],
        )

    def blocking_reason(self) -> Optional[str]:
        """Message à afficher si ce compte ou ce jeton ne peut pas publier."""
        if self.upload_allowed is False:
            if self.reason == "nouveau_membre":
                wait = format_wait(self.wait_seconds)
                text = "Attention, vous êtes nouveau : l'upload ne peut pas encore se faire."
                if wait:
                    text += f" Il faut attendre encore {wait}."
                if self.message:
                    text += f"\n{self.message}"
                return text
            if self.message:
                return self.message
            if self.reason == "compte_restreint":
                return "Votre compte est restreint : la publication est bloquée."
            return "Votre compte n'a pas le droit de publier."
        if self.token_can_upload is False:
            return (
                "Ce jeton ne permet pas de publier : dans Paramètres > Accès, cliquez sur "
                "« Autoriser la publication » à côté de ce jeton."
            )
        if self.token_can_upload is None and self.token_scopes is not None and "upload" not in self.token_scopes:
            return (
                "Ce jeton n'a pas la portée « upload » : il ne peut pas publier.\n"
                "Créez un jeton avec la portée « Publier des torrents » (Réglages → Accès et API)."
            )
        return None


def fetch_account(config: Config) -> AccountStatus:
    """Lit /api/v1/moi ; une réponse non vérifiable bloque la publication."""
    unavailable = AccountStatus(upload_allowed=False, message="Impossible de vérifier les droits du compte via l’API. Reconnectez-vous.")
    try:
        status, payload = _request("GET", config.base_url + "/api/v1/moi", config.token, config.timeout_seconds)
    except TransportError:
        return unavailable
    if status != 200:
        return unavailable
    account = AccountStatus.from_payload(_error_payload(payload))
    if not account.username or account.upload_allowed is None or account.token_scopes is None:
        return unavailable
    return account


# Refus qui vaudront pour tous les fichiers du lot : inutile de continuer.
FATAL_ERRORS = {"nouveau_membre", "publication_interdite", "portee_insuffisante", "jeton_invalide",
                "jeton_manquant", "envoi_api_desactive"}


def check_seeders_after_upload(config: Config, torrent_ids: list[Any]) -> dict[Any, Optional[int]]:
    """Nombre de seeders vus par le tracker pour chaque torrent publié.

    Le tracker ne voit un seeder qu'une fois que le client BitTorrent annonce
    le torrent publié : un 0 juste après l'envoi n'est pas forcément anormal.
    """
    result: dict[Any, Optional[int]] = {}
    for torrent_id in torrent_ids:
        try:
            status, payload = _request(
                "GET", f"{config.base_url}/api/v1/torrents/{int(torrent_id)}", config.token,
                config.timeout_seconds,
            )
        except (TransportError, ValueError, TypeError):
            result[torrent_id] = None
            continue
        data = _error_payload(payload)
        seeders = _int_or_none(data.get("seeders")) if status == 200 else None
        result[torrent_id] = seeders
    return result


def check_account_seed_batch(config: Config, torrent_ids: list[Any]) -> list[str]:
    """Vérifie au plus trois torrents pour le compte du jeton."""
    ids = list(dict.fromkeys(int(i) for i in torrent_ids))
    if not 1 <= len(ids) <= 3:
        raise ValueError("Un à trois torrents sont requis.")
    query = ",".join(str(i) for i in ids)
    try:
        status, payload = _request(
            "GET", f"{config.base_url}/api/v1/torrents/seed-status?ids={query}",
            config.token, config.timeout_seconds,
        )
        data = _error_payload(payload).get("items", {}) if status == 200 else {}
    except (TransportError, ValueError, TypeError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    labels = {
        "seed": "en seed sur Veldra avec votre compte",
        "no_seed": "ATTENTION : aucune annonce en seed de votre compte ; vérifiez le client. La première annonce peut être différée.",
    }
    return [f"Torrent {i} : {labels.get(str(data.get(str(i))), 'état inconnu : vérification du tracker indisponible')}" for i in ids]


def discover_torrents(directory: Path, recursive: bool, *, cancel=None) -> list[Path]:
    pattern = "**/*.torrent" if recursive else "*.torrent"
    paths = []
    for path in directory.glob(pattern):
        seed.check_cancel(cancel)
        if path.is_file():
            paths.append(path)
    return sorted(paths)


def fetch_catalog(config: Config) -> Catalog:
    data = api_get_json(config, "/api/v1/categories")
    items = data.get("items", []) if isinstance(data, dict) else []
    catalog = Catalog.from_api(items)
    if not catalog.categories:
        if items:
            raise SystemExit(
                "Le site ne publie pas l'identifiant des catégories dans /api/v1/categories.\n"
                "Mettez le site à jour, ou indiquez des identifiants numériques "
                "(--category 3, colonne category du CSV)."
            )
        raise SystemExit("Aucune catégorie reçue du site : vérifiez l'URL et le jeton.")
    if len(catalog.categories) != len(items) or any(category.id <= 0 for category in catalog.categories.values()):
        raise SystemExit("Le catalogue renvoyé par le site contient des identifiants manquants ou en double.")
    return catalog


def print_catalog(catalog: Catalog) -> None:
    print(f"{len(catalog.categories)} catégories :\n")
    print(f"{'slug':<24} {'id':>5}  nom")
    print("-" * 60)
    for category in catalog.categories.values():
        locked = "  (publication interdite pour ce compte)" if not category.can_upload else ""
        print(f"{category.slug:<24} {category.id:>5}  {category.name}{locked}")
        for group in category.groups:
            flag = "obligatoire" if group.required else "facultatif"
            choice = "plusieurs choix" if group.multiple else "un seul choix"
            print(f"{'':<31}↳ {group.label} [{group.slug}] — {flag}, {choice}")
            if group.values:
                values = ", ".join(f"{slug or name} ({vid})" for vid, (slug, name) in group.values.items())
                print(f"{'':<34}{values}")
    if not catalog.has_attribute_info:
        print("\n(Ce site ne publie pas les attributs des catégories.)")


def confirm_upload(count: int, base_url: str) -> bool:
    """Demande une confirmation explicite avant un envoi réel."""
    if not sys.stdin or not sys.stdin.isatty():
        print(
            "Envoi réel refusé : aucune confirmation possible (entrée non interactive).\n"
            "Ajoutez --oui pour confirmer d'avance.",
            file=sys.stderr,
        )
        return False
    print(
        f"\n{count} torrent(s) prêt(s) à être PUBLIÉS sur {base_url}.\n"
        "Tapez « oui » pour lancer l'envoi, autre chose pour annuler : ",
        end="",
        flush=True,
    )
    try:
        answer = input()
    except EOFError:
        return False
    return answer.strip().lower() in ("oui", "o", "yes", "y")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="veldra-upload",
        description=(
            "Upload en masse de fichiers .torrent vers Veldra (API v1).\n\n"
            "Par défaut, rien n'est envoyé : le client affiche ce qu'il publierait.\n"
            "Ajoutez --envoyer pour publier (une confirmation est demandée)."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("--dir", type=Path, help="Dossier contenant les .torrent.")
    parser.add_argument("--file", type=Path, action="append", default=[], help="Fichier .torrent précis (répétable).")
    parser.add_argument("--config", type=Path, default=Path("config.json"), help="Configuration JSON.")
    parser.add_argument("--csv", type=Path, help="CSV de surcharge (titre, catégorie, description…).")
    parser.add_argument("--state", type=Path, default=None, help="État de reprise explicite (par défaut, séparé par compte et site).")
    parser.add_argument("--report", type=Path, help="Rapport CSV (défaut : upload-report-<date>.csv).")
    parser.add_argument("--category", help="Force la catégorie (slug ou id) pour tout l'import.")
    visibility_group = parser.add_mutually_exclusive_group()
    visibility_group.add_argument(
        "--visibility",
        choices=VISIBILITIES,
        help="Filtre : all (tous), private (privés) ou public (publics).",
    )
    visibility_group.add_argument(
        "--private-only", action="store_true", help="Raccourci pour --visibility private."
    )
    visibility_group.add_argument(
        "--public-only", action="store_true", help="Raccourci pour --visibility public."
    )
    parser.add_argument("--delay", type=float, help="Délai entre deux envois (secondes).")
    parser.add_argument("--timeout", type=float, help="Délai d'attente d'une réponse (secondes).")
    parser.add_argument("--limit", type=int, help="N'inspecter que les N premiers fichiers.")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--envoyer", "--send", dest="send", action="store_true",
        help="Publie réellement (sinon : simulation). Demande une confirmation.",
    )
    mode.add_argument(
        "--dry-run", action="store_true",
        help="Simulation explicite (comportement par défaut).",
    )
    parser.add_argument(
        "--oui", "--yes", dest="yes", action="store_true",
        help="Avec --envoyer : confirme d'avance (scripts, tâches planifiées).",
    )
    parser.add_argument("--force", action="store_true", help="Réenvoyer même si déjà dans l'état.")
    parser.add_argument(
        "--donnees", "--data-dir", dest="data_dir", type=Path,
        help="Dossier des données téléchargées : vérifie le seed avant l'envoi.",
    )
    parser.add_argument(
        "--verif-seed", dest="seed_check", choices=seed.SEED_MODES,
        help="Vérification des données : off, fichiers (tailles), rapide (échantillon), complet.",
    )
    parser.add_argument("--qbittorrent", help="Adresse de l'interface Web de qBittorrent (facultatif).")
    parser.add_argument(
        "--tmdb", dest="tmdb_mode", choices=tmdb.TMDB_MODES,
        help="Fiches TMDB : off, own (votre clé, VELDRA_TMDB_KEY) ou site (le site interroge TMDB, plus lent).",
    )
    parser.add_argument("--no-recursive", action="store_true", help="Ne pas descendre dans les sous-dossiers.")
    parser.add_argument("--list-categories", action="store_true", help="Liste les catégories et attributs du site.")
    parser.add_argument("--offline", action="store_true", help="Aucun appel réseau : catégories locales.")
    parser.add_argument("--demo", action="store_true", help="Démo : équivaut à --offline.")
    parser.add_argument("--gui", action="store_true", help="Ouvre l'interface graphique (bureau Veldra).")
    parser.add_argument(
        "--classique", dest="classic", action="store_true",
        help="Avec --gui : ancienne fenêtre Tkinter, sans navigateur intégré.",
    )
    parser.add_argument("--verifier-bureau", dest="self_test", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument(
        "--creer", "--create", dest="create", type=Path, action="append", default=[],
        help="Crée un .torrent pour ce fichier ou dossier (répétable), dans --dir ou le dossier courant.",
    )
    parser.add_argument("--public", action="store_true", help="Avec --creer : torrent public (privé par défaut).")
    parser.add_argument(
        "--verifier-maj", "--check-update", dest="check_update", action="store_true",
        help="Indique si une nouvelle version est publiée sur GitHub.",
    )
    parser.add_argument(
        "--mise-a-jour", "--update", dest="update", action="store_true",
        help="Télécharge et installe la nouvelle version (après confirmation).",
    )
    parser.add_argument("--verbose", "-v", action="store_true", help="Affiche le détail des réponses.")
    return parser


def main(argv: Optional[list[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    configure_stdout()

    if args.self_test:
        from veldra_desktop import self_test

        return self_test()

    if args.gui and not args.classic:
        # Interface « bureau » (Qt WebEngine). Sans PySide6 (lancement depuis
        # les sources sans l'avoir installé), on revient à la fenêtre classique.
        try:
            from veldra_desktop import launch_desktop
        except ImportError as exc:
            print(f"Interface bureau indisponible ({exc.name or exc}) : fenêtre classique.", file=sys.stderr)
        else:
            desktop_visibility: Optional[str] = args.visibility
            if args.private_only:
                desktop_visibility = "private"
            elif args.public_only:
                desktop_visibility = "public"
            return launch_desktop(args.dir, visibility=desktop_visibility)

    if args.gui:
        # Import paresseux : la ligne de commande ne dépend pas de Tkinter.
        from veldra_upload_gui import launch_gui

        gui_visibility: Optional[str] = args.visibility
        if args.private_only:
            gui_visibility = "private"
        elif args.public_only:
            gui_visibility = "public"
        launch_gui(
            initial_dir=args.dir,
            limit=args.limit,
            visibility=gui_visibility,
        )
        return 0

    if args.check_update or args.update:
        return run_update(args.update, args.yes)
    if args.create:
        return run_create(args)

    if args.demo:
        args.offline = True

    # Simulation par défaut : seul --envoyer publie, et jamais hors-ligne.
    if args.offline and args.send:
        print("--offline et --envoyer sont incompatibles : rien ne peut être publié hors-ligne.", file=sys.stderr)
        return 2
    dry_run = not args.send

    config = load_config(args.config)

    if args.private_only:
        args.visibility = "private"
    elif args.public_only:
        args.visibility = "public"
    elif args.visibility is None:
        args.visibility = config.visibility

    args.visibility = normalize_visibility(args.visibility)
    config.visibility = args.visibility

    if args.timeout is not None:
        config.timeout_seconds = max(1.0, args.timeout)
    if args.data_dir is not None:
        config.data_dir = str(args.data_dir)
    if args.seed_check is not None:
        config.seed_check = args.seed_check
    if args.qbittorrent:
        config.qbittorrent_url = args.qbittorrent
    if args.tmdb_mode:
        config.tmdb_mode = args.tmdb_mode
    try:
        tmdb_lookup = None if args.offline else tmdb_client(config)
    except tmdb.TmdbError as exc:
        print(f"TMDB : {exc} (VELDRA_TMDB_KEY ou clé mémorisée)", file=sys.stderr)
        return 2
    try:
        seeding = seed_settings(config)
    except seed.SeedError as exc:
        print(f"qBittorrent : {exc}", file=sys.stderr)
        return 2

    if not config.token and not args.offline:
        print(
            "Jeton manquant.\n"
            "Créez un jeton avec la portée « upload » dans Réglages → Accès et API,\n"
            "puis renseignez « token » dans config.json ou exportez VELDRA_API_TOKEN=atlas_…\n"
            "Pour une démonstration sans réseau : ajoutez --demo.",
            file=sys.stderr,
        )
        return 2

    if args.list_categories:
        print_catalog(Catalog.offline_catalog() if args.offline else fetch_catalog(config))
        return 0

    if args.delay is not None:
        config.delay_seconds = max(0.0, args.delay)
        config.adaptive_upload_rate = False
    config.recursive = not args.no_recursive

    torrents: list[Path] = list(args.file)

    if args.dir:
        if not args.dir.is_dir():
            print(f"Dossier introuvable : {args.dir}", file=sys.stderr)
            return 2
        torrents.extend(discover_torrents(args.dir, config.recursive))

    # Déduplique en conservant l'ordre.
    seen: set[str] = set()
    unique: list[Path] = []
    for torrent in torrents:
        resolved = str(torrent.resolve())
        if resolved not in seen:
            seen.add(resolved)
            unique.append(torrent)

    if args.limit is not None:
        unique = unique[: max(0, args.limit)]

    if not unique:
        print("Aucun fichier .torrent à traiter.", file=sys.stderr)
        return 2

    account = None if args.offline else fetch_account(config)
    if args.state is None:
        args.state = scoped_state_path(Path("state.json"), config.base_url, account.username) if account and account.username else Path("state-offline.json")
    overrides = load_csv_overrides(args.csv)
    state = load_state(args.state)
    uploads: dict[str, Any] = state["uploads"]

    # Catégories et attributs : une seule lecture (ou la table locale hors-ligne).
    catalog = Catalog.offline_catalog() if args.offline else fetch_catalog(config)

    # Analyse locale complète avant le moindre envoi.
    items: list[PreviewItem] = []
    for torrent_path in unique:
        relative = (
            torrent_path.relative_to(args.dir)
            if args.dir and torrent_path.is_relative_to(args.dir)
            else torrent_path
        )
        item = build_preview(config, torrent_path, relative, overrides, args.category, catalog)
        if (
            tmdb_lookup is not None
            and item.meta is not None
            and matches_visibility(item.meta, args.visibility)
            and (args.force or item.meta.info_hash not in uploads)
        ):
            apply_tmdb(item, config, tmdb_lookup, overrides, relative)
            if item.tmdb_season_counts:
                override = overrides.get("hash:" + item.meta.info_hash.lower()) or find_override(relative, overrides)
                validate_preview_category(item, config, override, args.category, catalog)
        apply_site_tmdb(item, config)
        apply_meta(item, config)
        items.append(item)

    if config.tmdb_mode == "site" and not dry_run:
        print("Fiches TMDB : le site interroge TMDB pour chaque torrent, l'envoi sera plus long.")

    if seeding.enabled:
        print("Vérification du seed (données locales"
              + (" et qBittorrent" if seeding.client else "") + ")…")
        for item in items:
            if item.meta is None or item.error or not matches_visibility(item.meta, args.visibility):
                continue
            if not args.force and item.meta.info_hash in uploads:
                continue
            apply_seed_check(item, seeding)
    elif not dry_run:
        print("Attention : aucune vérification du seed (--donnees DOSSIER ou qbittorrent_url).")

    to_send = sum(
        1
        for item in items
        if item.meta is not None
        and item.error is None
        and matches_visibility(item.meta, args.visibility)
        and (args.force or item.meta.info_hash not in uploads)
    )

    print(f"Cible      : {config.base_url}")
    print(f"Fichiers   : {len(unique)}")
    print(f"Délai      : {config.delay_seconds}s entre deux envois")
    print(f"Mode       : {'SIMULATION (aucun envoi)' if dry_run else 'ENVOI RÉEL'}")
    print(f"Filtre     : {VISIBILITY_LABELS[args.visibility]}")
    print(f"Seed       : {_seed_label(seeding)}")
    print("-" * 70)

    if account is not None:
        blocked = account.blocking_reason()
        if account.username:
            label = f" ({account.role_label})" if account.role_label else ""
            print(f"Compte     : {account.username}{label}")
        if blocked:
            print(f"\n⚠ {blocked}\n", file=sys.stderr if not dry_run else sys.stdout)
            if not dry_run:
                print("Envoi annulé : rien n'a été envoyé.", file=sys.stderr)
                return 4

    if not dry_run and to_send and config.require_seed_verification and not seeding.enabled:
        print("Publication bloquée : indiquez les données à vérifier (--donnees DOSSIER ou qbittorrent_url).", file=sys.stderr)
        return 4

    if not dry_run and to_send and not args.yes:
        if not confirm_upload(to_send, config.base_url):
            print("Annulé : rien n'a été envoyé.")
            return 3

    report_path = args.report or Path(f"upload-report-{datetime.now():%Y%m%d-%H%M%S}.csv")
    report = Report(report_path)

    counters = {
        "sent": 0,
        "pending": 0,
        "probable": 0,
        "duplicate": 0,
        "failed": 0,
        "invalid": 0,
        "filtered": 0,
        "skipped": 0,
        "dry": 0,
    }

    interrupted = False
    stopped = False
    published: list[Any] = []
    try:
        for index, item in enumerate(items, start=1):
            torrent_id = _process_item(
                index, len(items), item, args, config, dry_run, uploads, state, report, counters
            )
            if torrent_id not in (None, ""):
                if config.seeders_check_after_upload:
                    published.append(torrent_id)
                    if len(published) == 3:
                        for message in check_account_seed_batch(config, published):
                            print(message, flush=True)
                        published.clear()
    except KeyboardInterrupt:
        interrupted = True
        print("\nInterrompu : le rapport contient les fichiers déjà traités.", file=sys.stderr)
    except _StopBatch as stop:
        stopped = True
        print(f"\nLot arrêté : {stop}", file=sys.stderr)
    finally:
        report.close()

    if report.rows:
        print(f"\nRapport écrit : {report_path}")

    if published and config.seeders_check_after_upload and not interrupted and not stopped:
        for message in check_account_seed_batch(config, published):
            print(message, flush=True)

    print("\nRésumé")
    print("-" * 70)
    print(f"  mises en ligne immédiates : {counters['sent']}")
    print(f"  en attente de validation  : {counters['pending']}")
    print(f"  probablement publiés      : {counters['probable']}  (doublon après erreur serveur)")
    print(f"  doublons                  : {counters['duplicate']}")
    print(f"  filtrés (public/privé)    : {counters['filtered']}")
    print(f"  format torrent invalide   : {counters['invalid']}")
    print(f"  ignorés                   : {counters['skipped']}")
    print(f"  simulation                : {counters['dry']}")
    print(f"  échecs                    : {counters['failed']}")
    if dry_run and counters["dry"]:
        print("\nSimulation : rien n'a été envoyé. Relancez avec --envoyer pour publier.")

    if interrupted:
        return 130
    if stopped:
        return 1
    return 0 if counters["failed"] == 0 and counters["invalid"] == 0 else 1


def _process_item(
    index: int,
    total: int,
    item: PreviewItem,
    args: argparse.Namespace,
    config: Config,
    dry_run: bool,
    uploads: dict[str, Any],
    state: dict[str, Any],
    report: Report,
    counters: dict[str, int],
) -> Any:
    torrent_path = item.path
    print(f"[{index}/{total}] {torrent_path.name}")
    meta = item.meta

    if item.invalid_format:
        print(f"      ⚠ {item.error}")
        counters["invalid"] += 1
        report.add(file=torrent_path, status="invalid", message=item.error)
        return

    if meta is None:
        print(f"      ✗ {item.error}")
        counters["failed"] += 1
        report.add(file=torrent_path, status="failed", message=item.error)
        return

    if not matches_visibility(meta, args.visibility):
        print(f"      ↷ ignoré par le filtre ({meta.kind})")
        counters["filtered"] += 1
        report.add(file=torrent_path, info_hash=meta.info_hash, title=meta.name,
                   status="filtered", message=f"filtré : torrent {meta.kind}")
        return

    if item.error:
        print(f"      ✗ {item.error}")
        counters["skipped"] += 1
        report.add(file=torrent_path, info_hash=meta.info_hash, title=item.title,
                   category=item.category_slug, status="skipped", message=item.error)
        return

    assert item.category_id is not None
    title = item.title

    print(f"      titre      : {title}")
    print(f"      catégorie  : {item.category_slug} (id {item.category_id})")
    print(f"      taille     : {human_size(meta.size)} — {meta.file_count} fichier(s)")
    print(f"      pièces     : {meta.piece_count} × {human_size(meta.piece_length)}")
    print(f"      info_hash  : {meta.info_hash}")
    print(f"      type       : {meta.kind}")
    if item.seed_note:
        print(f"      seed       : {item.seed_note}")
    if item.tmdb_note:
        print(f"      tmdb       : {item.tmdb_note}")
    if item.attribute_labels:
        print(f"      attributs  : {', '.join(item.attribute_labels)}")
    if item.nfo:
        print(f"      nfo        : {item.nfo.name}")
    if item.screenshots:
        print(f"      captures   : {', '.join(s.name for s in item.screenshots)}")

    if not args.force and meta.info_hash in uploads:
        previous = uploads[meta.info_hash]
        print(f"      ↷ déjà traité (id {previous.get('id') or '?'}, {previous.get('status')}) — ignoré")
        counters["skipped"] += 1
        report.add(file=torrent_path, info_hash=meta.info_hash, title=title,
                   category=item.category_slug, status="skipped",
                   id=previous.get("id", ""), message="déjà dans l'état")
        return

    if dry_run:
        counters["dry"] += 1
        report.add(file=torrent_path, info_hash=meta.info_hash, title=title,
                   category=item.category_slug, status="dry-run",
                   message=item.description[:120].replace("\n", " "))
        return

    result = send_item(config, item, uploads, state, args.state)
    counters[result.counter] += 1
    print(f"      {result.label}")
    if args.verbose and result.response and result.report_status in ("failed", "uncertain"):
        print(f"        {json.dumps(result.response, ensure_ascii=False)[:800]}")
    report.add(file=torrent_path, info_hash=meta.info_hash, title=title,
               category=item.category_slug, status=result.report_status,
               http_status=result.http_status, id=result.torrent_id, message=result.message[:300])
    if result.fatal:
        raise _StopBatch(result.message)
    if result.paused:
        _pause(config)
    return result.torrent_id if result.counter in ("sent", "pending") else None



@dataclass
class SendResult:
    """Issue d'un envoi, partagée par la ligne de commande et la fenêtre."""

    counter: str  # clé du compteur : sent, pending, probable, duplicate, failed
    report_status: str  # statut du rapport CSV
    label: str  # ligne lisible pour l'utilisateur
    message: str = ""
    torrent_id: Any = ""
    http_status: Any = ""
    response: dict[str, Any] = field(default_factory=dict)
    paused: bool = True  # faux si rien n'est parti (pas de pause utile)
    fatal: bool = False  # refus valable pour tout le lot : arrêter


def send_item(
    config: Config,
    item: PreviewItem,
    uploads: dict[str, Any],
    state: dict[str, Any],
    state_path: Path,
) -> SendResult:
    """Envoie un fichier déjà analysé et met à jour l'état de reprise."""
    meta = item.meta
    assert meta is not None and item.category_id is not None
    title = item.title

    def remember(status: str, torrent_id: Any = "") -> None:
        uploads[meta.info_hash] = {
            "id": torrent_id,
            "status": status,
            "title": title,
            "file": str(item.path),
            "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }
        save_state(state_path, state)

    try:
        status, response = upload_torrent(
            config, meta, title, item.category_id, item.description, item.extra,
            item.nfo, item.screenshots, cover_path=item.cover,
        )
    except TransportError as exc:
        if exc.ambiguous:
            # Peut-être publié : on le note pour ne pas le renvoyer en aveugle.
            remember("uncertain")
        return SendResult("failed", "uncertain" if exc.ambiguous else "failed", f"✗ {exc}", str(exc))
    except OSError as exc:
        return SendResult("failed", "failed", f"✗ lecture impossible : {exc}", str(exc), paused=False)

    uncertain = bool(response.pop("_uncertain", False))

    fallback = item.extra.get("_fallback_description")
    tmdb_info = response.get("tmdb") if isinstance(response.get("tmdb"), dict) else {}
    if status == 422 and fallback and not item.description and tmdb_info.get("status") == "not_found":
        # Le site n'a pas trouvé de fiche : on renvoie avec la description
        # automatique, sans redemander TMDB.
        item.description = str(fallback)
        item.extra.pop("tmdb_lookup", None)
        item.extra.pop("tmdb_type", None)
        time.sleep(max(config.delay_seconds, 0))
        result = send_item(config, item, uploads, state, state_path)
        result.label += " — TMDB : aucune fiche, description automatique"
        return result

    message = explain_error(status, response) if status >= 400 else ""

    if status == 201:
        torrent_id = response.get("id", "")
        state_status = str(response.get("status", "")) or "active"
        warnings = response.get("warnings") or []
        remember(state_status, torrent_id)
        if state_status == "pending":
            counter, label = "pending", f"en attente de validation (id {torrent_id})"
        else:
            counter, label = "sent", f"en ligne (id {torrent_id})"
        suffix = f" — avertissements : {', '.join(map(str, warnings))}" if warnings else ""
        suffix += _tmdb_summary(tmdb_info)
        return SendResult(counter, state_status, f"✓ {label}{suffix}", ", ".join(map(str, warnings)),
                          torrent_id, status, response)

    if status == 409 and _existing_is_own(response):
        # Le site reconnaît un envoi précédent du même compte : réussi.
        existing = response.get("existing") or {}
        torrent_id = existing.get("id", "")
        state_status = str(existing.get("status") or "active")
        remember(state_status, torrent_id)
        return SendResult("pending" if state_status == "pending" else "sent", state_status,
                          f"✓ déjà publié par ce compte (id {torrent_id}, {state_status})",
                          "déjà publié par ce compte", torrent_id, status, response)

    if status == 409 and uncertain:
        # Une tentative précédente a reçu une erreur serveur ou n'a pas eu de
        # réponse : le serveur l'a très probablement enregistrée, et c'est notre
        # propre envoi qu'il signale en doublon. Ce n'est pas un doublon préexistant.
        remember("probable")
        return SendResult("probable", "probable",
                          "✓? probablement publié : doublon signalé après une erreur serveur — vérifiez sur le site",
                          "doublon après erreur serveur : probablement publié par cet envoi",
                          "", status, response)

    if status == 409:
        remember("duplicate")
        return SendResult("duplicate", "duplicate", "= doublon : ce torrent existe déjà (info_hash identique)",
                          message, "", status, response)

    if uncertain and status in RETRYABLE_STATUS:
        message += " — l'envoi a peut-être abouti : vérifiez sur le site"
        remember("uncertain")
        report_status = "uncertain"
    else:
        report_status = "failed"
    code = str(response.get("error") or "")
    if code == "nouveau_membre":
        account = AccountStatus.from_payload({"upload": {"allowed": False, **response}})
        message = account.blocking_reason() or message
    return SendResult("failed", report_status, f"✗ HTTP {status} — {message[:300]}", message,
                      response.get("id", ""), status, response,
                      fatal=status == 429 or (status in (401, 403, 404) and code in FATAL_ERRORS))


def _tmdb_summary(info: dict[str, Any]) -> str:
    status = str(info.get("status") or "")
    if not status:
        return ""
    if status == "applied":
        title = info.get("title") or "?"
        year = f" ({info['year']})" if info.get("year") else ""
        images = info.get("images")
        return f" — TMDB : {title}{year}" + (f", {images} image(s)" if images else "")
    labels = {
        "not_found": "aucune fiche trouvée",
        "not_applicable": "sans objet pour cette catégorie",
        "quota": "quota horaire atteint (300 fiches)",
        "unavailable": "TMDB indisponible côté site",
    }
    return f" — TMDB : {labels.get(status, status)}"


def _existing_is_own(response: dict[str, Any]) -> bool:
    existing = response.get("existing")
    return isinstance(existing, dict) and existing.get("is_own") is True


class _StopBatch(Exception):
    """Refus du site valable pour tout le lot (compte, jeton, API désactivée)."""


def _seed_label(settings: seed.SeedSettings) -> str:
    parts: list[str] = []
    if settings.mode != "off" and settings.remote_verify is not None:
        parts.append(f"vérification {settings.mode} via SFTP")
    elif settings.mode != "off" and settings.data_dir is not None:
        parts.append(f"données {settings.mode} dans {settings.data_dir}")
    if settings.client is not None:
        parts.append(f"qBittorrent {settings.client.url}")
    return ", ".join(parts) or "non vérifié"


def _pause(config: Config) -> None:
    if config.delay_seconds > 0:
        time.sleep(config.delay_seconds)


def run_create(args: argparse.Namespace) -> int:
    """Crée les .torrent demandés avec l'adresse d'annonce du compte."""
    import veldra_create as creator

    config = load_config(args.config)
    announce = ""
    if config.token and not args.offline:
        account = fetch_account(config)
        announce = account.announce_urls[0] if account.announce_urls else ""
    if not announce:
        print("Attention : aucune adresse d'annonce (jeton absent ou site injoignable).", file=sys.stderr)
    output = args.dir or Path(".")
    failures = 0
    for source in args.create:
        try:
            created = creator.create_torrent(source, output, announce, private=not args.public)
        except (creator.CreateError, OSError) as exc:
            failures += 1
            print(f"✗ {source} : {exc}", file=sys.stderr)
            continue
        print(f"✓ {created.path} — {human_size(created.size)}, {created.files} fichier(s), "
              f"{created.pieces} pièces de {human_size(created.piece_length)}")
    return 1 if failures else 0


def run_update(install: bool, assume_yes: bool) -> int:
    """Vérifie (et installe si demandé) la dernière version publiée."""
    import veldra_update as updater

    try:
        release = updater.check_for_update(__version__)
    except updater.UpdateError as exc:
        print(f"Vérification impossible : {exc}", file=sys.stderr)
        return 2
    if release is None:
        print(f"Veldra Upload {__version__} est à jour.")
        return 0

    print(f"Nouvelle version disponible : {release.version} (installée : {__version__})")
    print(f"Notes : {release.page_url}")
    if not install:
        print("Pour l'installer : veldra-upload --mise-a-jour")
        return 0
    if not updater.is_frozen():
        print(f"Depuis les sources, téléchargez la nouvelle version sur {release.page_url}")
        return 0

    if not assume_yes:
        if not sys.stdin or not sys.stdin.isatty():
            print("Mise à jour refusée sans confirmation : ajoutez --oui.", file=sys.stderr)
            return 3
        answer = input(f"Installer la version {release.version} ? Tapez « oui » : ").strip().lower()
        if answer not in ("oui", "o", "yes", "y"):
            print("Mise à jour annulée.")
            return 3

    try:
        target = updater.update_executable(release)
    except (updater.UpdateError, OSError) as exc:
        print(f"Mise à jour impossible : {exc}", file=sys.stderr)
        return 1
    print(f"Version {release.version} installée (empreinte SHA-256 vérifiée) : {target}")
    return 0


def entrypoint() -> None:
    """Point d'entrée des exécutables : sans argument, ouvre l'interface."""
    argv = sys.argv[1:]
    if argv == ["--fusion-bridge"]:
        from fusion_engine import main as fusion_main
        sys.exit(fusion_main())
    if getattr(sys, "frozen", False):
        try:
            import veldra_update

            veldra_update.cleanup_old_binary()
        except Exception:  # noqa: BLE001 - jamais bloquant
            pass
    if not argv and getattr(sys, "frozen", False):
        argv = ["--gui"]
    try:
        sys.exit(main(argv))
    except KeyboardInterrupt:
        print("\nInterrompu.", file=sys.stderr)
        sys.exit(130)


if __name__ == "__main__":
    entrypoint()
