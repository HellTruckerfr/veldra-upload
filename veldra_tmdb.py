#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Fiches TMDB pour Veldra Upload.

Deux modes, au choix de l'utilisateur :

* **Ma clé TMDB** : le client interroge lui-même TMDB avec la clé de
  l'utilisateur (clé API v3 ou jeton de lecture v4). Il en tire un titre propre,
  une description (résumé, genres, date, note), les identifiants TMDB et IMDb,
  et l'affiche.
* **Le site interroge TMDB** : le client demande au site de faire la recherche
  avec sa propre clé, que l'utilisateur ne voit jamais. Chaque torrent est
  alors interrogé un par un côté site, ce qui rend l'envoi plus long.

La clé personnelle n'est jamais affichée ni journalisée. Elle peut venir de
VELDRA_TMDB_KEY, de la fenêtre, ou du profil chiffré du compte Windows si l'utilisateur demande à la mémoriser.
"""

from __future__ import annotations

import json
import os
import re
import veldra_profiles as profiles
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

API = "https://api.themoviedb.org/3"
IMAGE_BASE = "https://image.tmdb.org/t/p/w500"
ALLOWED_HOSTS = {"api.themoviedb.org", "image.tmdb.org"}
TIMEOUT = 20
MAX_POSTER_BYTES = 8 * 1024 * 1024

TMDB_MODES = ("off", "own", "site")
MODE_LABELS = {
    "off": "Pas de fiche TMDB",
    "own": "Ma clé TMDB",
    "site": "Le site interroge TMDB",
}

# Catégories du site pour lesquelles une fiche TMDB a un sens (sous-chaînes du slug).
DEFAULT_TMDB_CATEGORIES = ("film", "serie", "anim", "docu", "emission", "spectacle")

_QUALITY_TOKENS = re.compile(
    r"\b(2160p|1080p|1080i|720p|576p|480p|4k|uhd|hdr|hdr10|dv|bluray|blu-ray|bdrip|brrip|remux|"
    r"web|web-?dl|webrip|hdtv|dvdrip|dvd|x264|x265|h264|h265|hevc|avc|aac|ac3|dts|truehd|atmos|"
    r"multi|vff|vfq|vfi|vf2|vf|vostfr|vo|french|truefrench|subfrench|fastsub|proper|repack|"
    r"extended|unrated|directors|cut|imax|complete|integrale|intégrale)\b",
    re.IGNORECASE,
)
_TV_MARKER = re.compile(r"\b(?:S(\d{1,2})(?:E(\d{1,3}))?|saison\s*(\d{1,2})|season\s*(\d{1,2})|(\d{1,2})x(\d{1,3}))\b", re.IGNORECASE)
_YEAR = re.compile(r"\b(19[2-9]\d|20[0-4]\d)\b")
_EXTENSIONS = re.compile(r"\.(mkv|mp4|avi|m4v|ts|iso|torrent)$", re.IGNORECASE)


class TmdbError(RuntimeError):
    pass


@dataclass
class ParsedName:
    query: str
    year: Optional[int]
    kind: str  # movie ou tv
    season: Optional[int] = None
    episode: Optional[int] = None


def parse_release_name(name: str) -> ParsedName:
    """« Avatar.2009.1080p.BluRay.x264 » → titre « Avatar », année 2009, film."""
    text = _EXTENSIONS.sub("", name.strip())
    text = re.sub(r"\[[^\]]*\]|\([^)]*\b(?:web|rip|1080p|720p)\b[^)]*\)", " ", text, flags=re.IGNORECASE)
    text = re.sub(r"[._]+", " ", text)
    text = re.sub(r"\s+-\s*\w+$", "", text)  # « - GROUPE » final

    cut = len(text)
    kind = "movie"
    season = episode = None

    tv = _TV_MARKER.search(text)
    if tv:
        kind = "tv"
        cut = min(cut, tv.start())
        season = int(next(g for g in (tv.group(1), tv.group(3), tv.group(4), tv.group(5)) if g) or 0) or None
        episode = int(tv.group(2) or tv.group(6)) if (tv.group(2) or tv.group(6)) else None

    year = None
    for match in _YEAR.finditer(text):
        if match.start() == 0:
            continue  # « 1917 » ou « 2012 » peuvent être le titre lui-même
        year = int(match.group(1))
        cut = min(cut, match.start())
        break

    quality = _QUALITY_TOKENS.search(text)
    if quality and quality.start() > 0:
        cut = min(cut, quality.start())

    query = re.sub(r"\s+", " ", text[:cut]).strip(" -([")
    return ParsedName(query=query or text.strip(), year=year, kind=kind, season=season, episode=episode)


def category_wants_tmdb(category_slug: str, patterns: tuple[str, ...] = DEFAULT_TMDB_CATEGORIES) -> bool:
    slug = (category_slug or "").lower()
    return any(part in slug for part in patterns)


# ---------------------------------------------------------------------------
# Clé personnelle
# ---------------------------------------------------------------------------


def key_file(base_dir: Path) -> Path:
    return base_dir / "tmdb.key"


def load_key(base_dir: Path) -> str:
    env = os.environ.get("VELDRA_TMDB_KEY", "").strip()
    if env:
        return env
    saved = profiles.load("tmdb").get("key", "")
    if isinstance(saved, str) and saved:
        return saved
    # Migration sur Windows uniquement, sans écriture en clair.
    try:
        legacy = key_file(base_dir)
        if legacy.is_symlink() or not legacy.is_file() or legacy.stat().st_size > 4096:
            return ""
        key = legacy.read_text(encoding="utf-8").strip()
        if key:
            save_key(base_dir, key)
        return key
    except (OSError, ValueError):
        return ""


def has_saved_key(base_dir: Path) -> bool:
    return bool(profiles.load("tmdb").get("key"))


def save_key(base_dir: Path, key: str) -> Path:
    """Mémorise via DPAPI ; refuse l'écriture en clair si indisponible."""
    profiles.save("tmdb", {"key": key.strip()})
    key_file(base_dir).unlink(missing_ok=True)
    return profiles.profile_path("tmdb")


def forget_key(base_dir: Path) -> None:
    if profiles.profile_path("tmdb") is not None:
        profiles.save("tmdb", {})
    key_file(base_dir).unlink(missing_ok=True)


# ---------------------------------------------------------------------------
# Client TMDB
# ---------------------------------------------------------------------------


@dataclass
class TmdbMatch:
    kind: str
    tmdb_id: int
    title: str
    original_title: str = ""
    year: Optional[int] = None
    overview: str = ""
    genres: list[str] = field(default_factory=list)
    release_date: str = ""
    vote: Optional[float] = None
    imdb_id: str = ""
    tvdb_id: Optional[int] = None
    poster_url: str = ""
    season_counts: dict[int, int] = field(default_factory=dict)
    series_ended: bool = False

    def description(self, release_name: str, size: str, files: int) -> str:
        head = f"{self.title} ({self.year})" if self.year else self.title
        lines = [head]
        if self.original_title and self.original_title != self.title:
            lines.append(f"Titre original : {self.original_title}")
        lines.append("")
        lines.append(self.overview or "Résumé non disponible sur TMDB.")
        lines.append("")
        if self.genres:
            lines.append(f"Genres : {', '.join(self.genres)}")
        if self.release_date:
            lines.append(f"{'Première diffusion' if self.kind == 'tv' else 'Sortie'} : {self.release_date}")
        if self.vote:
            lines.append(f"Note TMDB : {self.vote:.1f}/10")
        lines.append("")
        lines.append(f"Release : {release_name}")
        lines.append(f"Taille : {size} — {files} fichier(s)")
        return "\n".join(lines).strip()


class TmdbClient:
    def __init__(self, key: str, language: str = "fr-FR") -> None:
        key = key.strip()
        if not key:
            raise TmdbError("clé TMDB manquante")
        self._key = key
        self.language = language
        # Jeton de lecture v4 (JWT) en en-tête, clé v3 en paramètre.
        self._bearer = key.startswith("eyJ") and len(key) > 60
        self._cache: dict[tuple, Optional[TmdbMatch]] = {}

    def _get(self, path: str, params: dict[str, Any]) -> dict[str, Any]:
        query = dict(params)
        headers = {"Accept": "application/json", "User-Agent": "VeldraUpload"}
        if self._bearer:
            headers["Authorization"] = f"Bearer {self._key}"
        else:
            query["api_key"] = self._key
        url = f"{API}{path}?{urllib.parse.urlencode(query)}"
        request = urllib.request.Request(url, headers=headers)
        try:
            with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
                return json.loads(response.read(2 * 1024 * 1024).decode("utf-8"))
        except urllib.error.HTTPError as exc:
            if exc.code == 401:
                raise TmdbError("clé TMDB refusée") from None
            if exc.code == 429:
                raise TmdbError("TMDB limite les requêtes : réessayez plus tard") from None
            raise TmdbError(f"TMDB a répondu HTTP {exc.code}") from None
        except (urllib.error.URLError, OSError, ValueError) as exc:
            # Le message ne contient jamais l'adresse complète (qui porte la clé).
            raise TmdbError(f"TMDB injoignable ({exc.__class__.__name__})") from None

    def check_key(self) -> None:
        self._get("/configuration", {})

    def search(self, parsed: ParsedName) -> Optional[TmdbMatch]:
        cache_key = (parsed.kind, parsed.query.lower(), parsed.year)
        if cache_key in self._cache:
            return self._cache[cache_key]

        match = self._search_kind(parsed.kind, parsed.query, parsed.year)
        self._cache[cache_key] = match
        return match

    def _search_kind(self, kind: str, query: str, year: Optional[int]) -> Optional[TmdbMatch]:
        params: dict[str, Any] = {"query": query, "language": self.language, "include_adult": "false"}
        if year:
            params["year" if kind == "movie" else "first_air_date_year"] = year
        data = self._get(f"/search/{kind}", params)
        results = data.get("results") or []
        def key(value):
            return re.sub(r"[^\w]+", " ", str(value).casefold()).strip()

        target = key(query)
        matches = {}
        for result in results:
            if not isinstance(result, dict) or not result.get("id"):
                continue
            if target not in {key(result.get(field, "")) for field in ("title", "original_title", "name", "original_name")}:
                continue
            date = str(result.get("release_date") or result.get("first_air_date") or "")
            if year is not None and date[:4] != str(year):
                continue
            matches[int(result["id"])] = result
        if len(matches) != 1:
            return None
        return self.details(kind, next(iter(matches)))

    def details(self, kind: str, tmdb_id: int) -> TmdbMatch:
        data = self._get(f"/{kind}/{tmdb_id}", {"language": self.language, "append_to_response": "external_ids"})
        date = str(data.get("release_date") or data.get("first_air_date") or "")
        external = data.get("external_ids") or {}
        poster = str(data.get("poster_path") or "")
        tvdb = external.get("tvdb_id")
        return TmdbMatch(
            kind=kind,
            tmdb_id=int(data.get("id") or tmdb_id),
            title=str(data.get("title") or data.get("name") or ""),
            original_title=str(data.get("original_title") or data.get("original_name") or ""),
            year=int(date[:4]) if date[:4].isdigit() else None,
            overview=str(data.get("overview") or "").strip(),
            genres=[str(g.get("name")) for g in data.get("genres") or [] if isinstance(g, dict) and g.get("name")],
            release_date=date,
            vote=float(data["vote_average"]) if data.get("vote_average") else None,
            imdb_id=str(data.get("imdb_id") or external.get("imdb_id") or ""),
            tvdb_id=int(tvdb) if isinstance(tvdb, int) else None,
            poster_url=f"{IMAGE_BASE}{poster}" if poster.startswith("/") else "",
            season_counts={
                season["season_number"]: season["episode_count"]
                for season in data.get("seasons") or []
                if isinstance(season, dict)
                and type(season.get("season_number")) is int
                and type(season.get("episode_count")) is int
                and 0 < season["season_number"] <= 999 and 0 < season["episode_count"] <= 2000
            } if kind == "tv" else {},
            series_ended=kind == "tv" and str(data.get("status") or "").casefold() in {"ended", "canceled", "cancelled"},
        )


def download_poster(url: str, destination: Path) -> Path:
    """Télécharge une affiche TMDB (https, hôte TMDB uniquement, taille bornée)."""
    parts = urllib.parse.urlparse(url)
    if parts.scheme != "https" or parts.hostname not in ALLOWED_HOSTS:
        raise TmdbError("adresse d'affiche refusée")
    request = urllib.request.Request(url, headers={"User-Agent": "VeldraUpload"})
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
            data = response.read(MAX_POSTER_BYTES + 1)
    except (urllib.error.URLError, OSError) as exc:
        raise TmdbError(f"affiche indisponible ({exc.__class__.__name__})") from None
    if len(data) > MAX_POSTER_BYTES:
        raise TmdbError("affiche trop lourde")
    destination.write_bytes(data)
    return destination
