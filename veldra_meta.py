#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Métadonnées de présentation à partir du .nfo embarqué (Veldra Upload).

Sources 100 % sans clé, orientées français :

* **NFO Kodi** (à côté du .torrent, ou dans le pack résolu via le dossier des
  données / l'origine mémorisée à la création) : title, plot, year, genre,
  credits, studio, runtime… Valable pour films, séries, livres, musique.
  C'est la BASE de la présentation : le résumé du NFO n'est jamais remplacé.
* **iTunes Search API** : `lookup?id=<ASIN>&entity=audiobook&country=FR`
  pour un ASIN Audible (lu dans le nom de release ou le NFO), ou recherche
  texte `entity=audiobook|album|book`. Complète les champs vides.
* **BnF (data.bnf.fr, SRU)** : recherche FR par titre/auteur ou ISBN.
* **Open Library** : fallback par ISBN.

Priorité : CSV (géré ailleurs) > NFO > ASIN/iTunes > BnF > Open Library.
La description fournie par l'utilisateur (CSV, .txt) n'est jamais remplacée.
"""

from __future__ import annotations

import html
import json
import re
import stat
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

TIMEOUT = 20
MAX_BODY_BYTES = 2 * 1024 * 1024

ITUNES = "https://itunes.apple.com"
BNF_SRU = "https://catalogue.bnf.fr/api/SRU?version=1.2&operation=searchRetrieve&query="
OPENLIBRARY = "https://openlibrary.org"

ALLOWED_HOSTS = {"itunes.apple.com", "catalogue.bnf.fr", "openlibrary.org"}

# B0 suivi de 9 caractères alphanumériques (ASIN Audible). Pas d'ancre \b à
# droite : le caractère suivant est souvent un séparateur ou la fin.
ASIN_RE = re.compile(r"B0[A-Z0-9]{8}(?![A-Z0-9])", re.IGNORECASE)
ISBN_RE = re.compile(r"\b(97[89][- ]?\d{1,5}[- ]?\d{1,7}[- ]?\d{1,7}[- ]?[\dXx])\b")


class MetaError(RuntimeError):
    pass



# ---------------------------------------------------------------------------
# NFO Kodi / MediaInfo (films, séries, livres, musique)
# ---------------------------------------------------------------------------


def strip_html(text: str) -> str:
    """Convertit une description HTML (NFO/Audible) en texte brut lisible."""
    text = re.sub(r"(?is)<!\[CDATA\[(.*?)\]\]>", r"\1", text)  # CDATA d'abord
    text = re.sub(r"(?is)<\s*br\s*/?>", "\n", text)
    text = re.sub(r"(?is)</\s*(p|div|li|h[1-6])\s*>", "\n\n", text)
    text = re.sub(r"(?s)<[^>]+>", "", text)
    text = html.unescape(text)
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in text.splitlines()]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def _nfo_tag_value(block: str, tag: str) -> str:
    # Pas d'ancre ^ : les NFO Kodi réels indentent ou collent les balises.
    m = re.search(rf"(?is)<{tag}\s*>(.*?)</{tag}\s*>", block)
    return m.group(1).strip() if m else ""


def _split_list(raw: str) -> list[str]:
    """Splitte une liste NFO sur / , et « ; » suivi d'une espace (les entités
    HTML comme &eacute; contiennent un ';' collé à une lettre : jamais splitté)."""
    parts = re.split(r"/|,|;(?=\s|$)", raw)
    return [html.unescape(part).strip() for part in parts if part.strip()]


def parse_nfo_kodi(nfo_text: str) -> Optional[MetaMatch]:
    """Extrait une fiche d'un NFO Kodi (XML) ou d'un rapport MediaInfo texte.

    Retourne None si rien d'exploitable (pas de titre). Le NFO sert de source
    intermédiaire avant les appels réseau, pour toutes les catégories.
    """
    text = (nfo_text or "").strip()
    if not text:
        return None
    narrators: list[str] = []
    asin_text = ""
    if text.startswith("<"):
        block = text
        title = html.unescape(_nfo_tag_value(block, "title") or _nfo_tag_value(block, "originaltitle"))
        plot = html.unescape(_nfo_tag_value(block, "plot") or _nfo_tag_value(block, "outline"))
        year_raw = _nfo_tag_value(block, "year") or _nfo_tag_value(block, "premiered")[:4]
        genres = _split_list(_nfo_tag_value(block, "genre"))[:10]
        credits = _split_list(_nfo_tag_value(block, "credits") or _nfo_tag_value(block, "writer"))[:10]
        studio = html.unescape(_nfo_tag_value(block, "studio") or _nfo_tag_value(block, "publisher"))
        runtime_raw = _nfo_tag_value(block, "runtime")
        language = html.unescape(_nfo_tag_value(block, "language"))
        isbn = _nfo_tag_value(block, "isbn")
        artist = html.unescape(_nfo_tag_value(block, "artist"))
        album = html.unescape(_nfo_tag_value(block, "album"))
        if artist and album and not title:
            title = f"{album} — {artist}"
        elif artist and not title:
            title = artist
    else:
        # Rapport MediaInfo texte, ou NFO « scène » (livre audio HellTrucker/m4b) :
        # « Auteur .... : X », « Titre du livre .... : Y », « Résumé » en section, etc.
        def line(key: str) -> str:
            # « Auteur .... : X » (points de suspension variables) ou « Title : X ».
            m = re.search(rf"(?im)^\s*{re.escape(key)}\s*[.:]*\s*:\s*(.+?)\s*$", text)
            return m.group(1).strip() if m else ""
        title = line("Title") or line("Movie") or line("Titre du livre") or line("Titre")
        if not title:
            # NFO scène : le titre centré entre deux lignes de « ─ » (ligne 15 du dump).
            centered = re.search(r"(?m)^\s*-{5,}\s*$\n^\s{10,}(\S.*?)\s*$\n^\s*-{5,}\s*$", text)
            if centered:
                title = centered.group(1).strip()
        if not title:
            complete = line("Complete name") or line("File name")
            if complete:
                title = Path(complete.replace("\\", "/")).stem  # nom de fichier sans extension
        plot = line("Plot") or line("Commentaire") or line("Comment") or line("Résumé") or line("Synopsis")
        recorded = line("Recorded_Date")
        year_raw = line("Year") or line("Année") or (recorded[:4] if recorded else "")
        genres = _split_list(line("Genre") or line("Genres"))[:10]
        credits = _split_list(line("Written by") or line("Director") or line("Auteur") or line("Auteurs"))[:10]
        narrators = _split_list(line("Narrateur") or line("Narrateurs") or line("Voix"))[:10]
        studio = line("Publisher") or line("Producer") or line("Éditeur") or line("Editeur")
        runtime_raw = line("Duration") or line("Durée")
        language = line("Language") or line("Langue")
        isbn = line("ISBN")
        asin_text = line("ASIN")
        artist = line("Performer") or line("Artist")
        album = line("Album")
        if artist and album and not title:
            title = f"{album} — {artist}"
        # Durée des NFO scène : dernière colonne [hh:mm] des lignes de chapitres.
        if not runtime_raw:
            times = re.findall(r"\[(\d{1,2}):(\d{2})(?::(\d{2}))?\]", text)
            if times:
                h, mnt, sec = times[-1]
                runtime_raw = f"{int(h)}:{mnt}:{sec or '00'}"
    if not title:
        return None
    year: Optional[int] = None
    m = re.search(r"(19|20)\d{2}", year_raw)
    if m:
        year = int(m.group(0))
    duration = 0.0
    if runtime_raw:
        # Kodi : minutes ; MediaInfo : « 2 h 14 min » ou « 2:14:00 ».
        if re.fullmatch(r"\d+", runtime_raw.strip()):
            duration = float(runtime_raw) * 60
        else:
            h = re.search(r"(\d+)\s*h", runtime_raw, re.I)
            mins = re.search(r"(\d+)\s*min", runtime_raw, re.I)
            parts = re.search(r"(\d+):(\d+):(\d+)", runtime_raw)
            if parts:
                duration = int(parts[1]) * 3600 + int(parts[2]) * 60 + int(parts[3])
            elif h or mins:
                duration = (int(h.group(1)) * 3600 if h else 0) + (int(mins.group(1)) * 60 if mins else 0)
    asin = ""
    if text.startswith("<"):
        asin = _nfo_tag_value(text, "asin").upper()
    else:
        asin = (asin_text or detect_asin(text)).upper()
    if not re.fullmatch(r"B0[A-Z0-9]{8}", asin):
        asin = ""
    if not isbn:
        m = ISBN_RE.search(title + " " + plot)
        isbn = m.group(0).replace("-", "").replace(" ", "") if m else ""
    return MetaMatch(
        source="NFO",
        title=title[:500],
        authors=credits,
        narrators=narrators,
        publisher=studio[:200],
        year=year,
        isbn=isbn[:20],
        asin=asin,
        language=language[:20],
        genres=genres,
        overview=strip_html(plot)[:4000],
        duration_seconds=duration,
    )


# ---------------------------------------------------------------------------
# HTTP borné (https uniquement, hôte whitelist — mêmes principes que veldra_tmdb)
# ---------------------------------------------------------------------------


def _get_json(url: str, *, timeout: int = TIMEOUT) -> Any:
    parts = urllib.parse.urlparse(url)
    if parts.scheme != "https" or parts.hostname not in ALLOWED_HOSTS:
        raise MetaError("adresse refusée (https + hôte connu uniquement)")
    request = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "VeldraUpload"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = response.read(MAX_BODY_BYTES + 1)
    except urllib.error.HTTPError as exc:
        raise MetaError(f"HTTP {exc.code}") from None
    except (urllib.error.URLError, OSError) as exc:
        raise MetaError(f"injoignable ({exc.__class__.__name__})") from None
    if len(body) > MAX_BODY_BYTES:
        raise MetaError("réponse trop lourde")
    try:
        return json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise MetaError("réponse illisible") from exc


# ---------------------------------------------------------------------------
# Fiche résultat
# ---------------------------------------------------------------------------


@dataclass
class MetaMatch:
    """Fiche trouvée (fournisseur quelconque), prête à produire une description."""

    source: str  # "NFO", "iTunes", "BnF", "Open Library"
    title: str = ""
    authors: list[str] = field(default_factory=list)
    narrators: list[str] = field(default_factory=list)
    publisher: str = ""
    year: Optional[int] = None
    isbn: str = ""
    asin: str = ""
    language: str = ""
    genres: list[str] = field(default_factory=list)
    overview: str = ""
    cover_url: str = ""
    duration_seconds: float = 0.0
    track_count: Optional[int] = None

    def description(self, release_name: str = "", size: str = "", files: int = 0, main_file: str = "") -> str:
        """Description en texte brut : la fiche structurée seule, rien d'autre.

        Pas de gabarit « Publication importée… », pas de taille/fichiers/source :
        Veldra affiche déjà le titre (nommage scène) et les caractéristiques du
        torrent. Le résumé du NFO/réseau est ajouté en dernier paragraphe.
        """
        lines: list[str] = []
        if self.title:
            lines.append(f"Titre : {self.title}")
        if self.year:
            lines.append(f"Année : {self.year}")
        if self.authors:
            lines.append(f"Auteur(s) : {', '.join(self.authors)}")
        if self.narrators:
            lines.append(f"Narrateur(s) : {', '.join(self.narrators)}")
        if self.publisher:
            lines.append(f"Éditeur : {self.publisher}")
        if self.isbn:
            lines.append(f"ISBN : {self.isbn}")
        if self.asin:
            lines.append(f"ASIN : {self.asin}")
        if self.language:
            lines.append(f"Langue : {self.language}")
        if self.genres:
            lines.append(f"Genres : {', '.join(self.genres[:6])}")
        if self.duration_seconds:
            hours = int(self.duration_seconds // 3600)
            minutes = int((self.duration_seconds % 3600) // 60)
            lines.append(f"Durée : {hours}h{minutes:02d}" if hours else f"Durée : {minutes} min")
        if self.track_count:
            lines.append(f"{self.track_count} piste(s)")
        if self.overview:
            if lines:
                lines.append("")
            lines.append(self.overview)
        return "\n".join(lines).strip()


# ---------------------------------------------------------------------------
# iTunes Search (ASIN Audible ou recherche texte)
# ---------------------------------------------------------------------------


def _itunes_match(item: dict[str, Any]) -> Optional[MetaMatch]:
    kind = str(item.get("kind") or item.get("wrapperType") or "")
    title = str(item.get("trackName") or item.get("collectionName") or "").strip()
    if not title:
        return None
    artist = str(item.get("artistName") or "").strip()
    duration_ms = item.get("trackTimeMillis") or item.get("duration")
    duration = float(duration_ms) / 1000.0 if isinstance(duration_ms, (int, float)) else 0.0
    cover = str(item.get("artworkUrl100") or item.get("artworkUrl600") or "").replace("100x100", "600x600")
    track_id = str(item.get("trackId") or "")
    asin = track_id.upper() if re.fullmatch(r"B0[A-Z0-9]{8}", track_id.upper()) else ""
    release = str(item.get("releaseDate") or "")
    return MetaMatch(
        source="iTunes",
        title=title,
        authors=[artist] if artist else [],
        narrators=[artist] if (kind == "audiobook" and artist) else [],
        publisher=artist if kind == "musicAlbum" else "",
        year=int(release[:4]) if release[:4].isdigit() else None,
        asin=asin,
        overview=strip_html(str(item.get("description") or ""))[:4000],
        cover_url=cover if cover.startswith("https://") else "",
        duration_seconds=duration,
        track_count=item.get("trackCount") if isinstance(item.get("trackCount"), int) else None,
    )


def itunes_lookup_asin(asin: str) -> Optional[MetaMatch]:
    """Fiche Audible via l'ASIN, lue chez iTunes (pas de scraping Amazon).

    `lookup?id=<ASIN>` renvoie HTTP 400 pour de nombreux ASIN Audible : on
    retombe alors sur `search?term=<ASIN>&entity=audiobook`, que iTunes accepte
    et qui renvoie la fiche avec son trackId = l'ASIN.
    """
    if not re.fullmatch(r"B0[A-Z0-9]{8}", asin.upper()):
        return None
    asin = asin.upper()
    for url in (
        f"{ITUNES}/lookup?id={urllib.parse.quote(asin)}&entity=audiobook&country=FR",
        f"{ITUNES}/search?term={urllib.parse.quote(asin)}&entity=audiobook&country=FR&limit=5",
    ):
        try:
            data = _get_json(url)
        except MetaError:
            continue  # ex. HTTP 400 sur lookup : on essaie la recherche par terme
        results = data.get("results") if isinstance(data, dict) else None
        if not isinstance(results, list):
            continue
        for item in results:
            if isinstance(item, dict) and str(item.get("kind") or "") == "audiobook":
                match = _itunes_match(item)
                if match:
                    match.asin = asin
                    return match
        for item in results:
            if isinstance(item, dict):
                match = _itunes_match(item)
                if match and str(item.get("trackId") or "").upper() == asin:
                    match.asin = asin
                    return match
    return None


def itunes_search_audiobook(query: str, year: Optional[int] = None) -> Optional[MetaMatch]:
    params = {"term": query, "entity": "audiobook", "country": "FR", "lang": "fr_FR", "limit": 20}
    url = f"{ITUNES}/search?{urllib.parse.urlencode(params)}"
    data = _get_json(url)
    results = data.get("results") if isinstance(data, dict) else None
    if not isinstance(results, list):
        return None
    target = re.sub(r"[^\w]+", " ", query.casefold()).strip()
    target_words = set(target.split())

    def score(item: dict[str, Any]) -> tuple[int, int]:
        name = re.sub(r"[^\w]+", " ", str(item.get("trackName") or item.get("collectionName") or "").casefold()).strip()
        name_words = set(name.split())
        # Exige un recouvrement réel : ≥ la moitié des mots du titre demandé
        # (évite « La Main gauche de la nuit » pour « Les Néduleuses… »).
        common = len(target_words & name_words)
        if name == target:
            bonus = 10
        elif target_words and common >= max(2, len(target_words) // 2):
            bonus = 1 + common
        else:
            bonus = 0
        date = str(item.get("releaseDate") or "")
        if year and date[:4] == str(year):
            bonus += 1
        return (bonus, common)

    candidates = [item for item in results if isinstance(item, dict)]
    candidates.sort(key=score, reverse=True)
    # On ne retient que le meilleur candidat SI son score est positif :
    # un score 0 = aucun mot commun = probablement un homonyme.
    if not candidates or score(candidates[0])[0] <= 0:
        return None
    for item in candidates[:3]:
        if score(item)[0] <= 0:
            break
        match = _itunes_match(item)
        if match and match.title:
            return match
    return None


# ---------------------------------------------------------------------------
# BnF SRU (français) et Open Library (fallback ISBN)
# ---------------------------------------------------------------------------


def _bnf_query_isbn(isbn: str) -> str:
    return f'bib.isbn all "{isbn}"'


def _bnf_query_text(title: str, author: str = "") -> str:
    escaped = title.replace('"', " ")[:200]
    query = f'bib.title all "{escaped}"'
    if author:
        query += f' and bib.author all "{author.replace(chr(34), " ")[:100]}"'
    return query


def _bnf_records(xml_text: str) -> list[dict[str, str]]:
    """Extrait les champs Dublin Core d'une réponse SRU (regex, pas de parser XML lourd)."""
    records = []
    for record in re.findall(r"(?s)<(?:srw:)?recordData>.*?</(?:srw:)?recordData>", xml_text):
        fields: dict[str, str] = {}
        for tag in ("title", "creator", "publisher", "date", "identifier", "language", "description", "subject"):
            for m in re.findall(rf"(?s)<dc:{tag}[^>]*>(.*?)</dc:{tag}>", record):
                fields.setdefault(tag, strip_html(m)[:2000])
        if fields:
            records.append(fields)
    return records


def bnf_lookup(title: str, author: str = "", isbn: str = "") -> Optional[MetaMatch]:
    query = _bnf_query_isbn(isbn) if isbn else _bnf_query_text(title, author)
    url = BNF_SRU + urllib.parse.quote(query) + "&maximumRecords=5&recordSchema=unimarcxchange"
    parts = urllib.parse.urlparse(url)
    if parts.scheme != "https" or parts.hostname not in ALLOWED_HOSTS:
        raise MetaError("adresse refusée")
    request = urllib.request.Request(url, headers={"Accept": "application/xml", "User-Agent": "VeldraUpload"})
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
            body = response.read(MAX_BODY_BYTES + 1)
    except urllib.error.HTTPError as exc:
        raise MetaError(f"BnF HTTP {exc.code}") from None
    except (urllib.error.URLError, OSError) as exc:
        raise MetaError(f"BnF injoignable ({exc.__class__.__name__})") from None
    if len(body) > MAX_BODY_BYTES:
        raise MetaError("BnF : réponse trop lourde")
    records = _bnf_records(body.decode("utf-8", "replace"))
    if not records:
        return None
    first = records[0]
    year = None
    m = re.search(r"(19|20)\d{2}", first.get("date", ""))
    if m:
        year = int(m.group(0))
    isbn_found = ""
    for ident in re.findall(r"97[89][\d-]{10,16}|\d{9}[\dXx]", first.get("identifier", "")):
        cleaned = ident.replace("-", "")
        if re.fullmatch(r"97[89]\d{10}", cleaned):
            isbn_found = cleaned
            break
    subjects = [s.strip() for s in re.split(r"[;.]", first.get("subject", "")) if s.strip()]
    return MetaMatch(
        source="BnF",
        title=first.get("title", title),
        authors=[first["creator"]] if first.get("creator") else [],
        publisher=first.get("publisher", ""),
        year=year,
        isbn=isbn_found or isbn,
        language=first.get("language", ""),
        genres=subjects[:6],
        overview=first.get("description", "")[:4000],
    )


def openlibrary_lookup_isbn(isbn: str) -> Optional[MetaMatch]:
    if not re.fullmatch(r"97[89]\d{10}|\d{9}[\dXx]", isbn):
        return None
    url = f"{OPENLIBRARY}/isbn/{urllib.parse.quote(isbn)}.json"
    data = _get_json(url)
    if not isinstance(data, dict) or not data.get("title"):
        return None
    authors = []
    for a in data.get("authors") or []:
        if isinstance(a, dict) and a.get("key"):
            author_data = _get_json(f"{OPENLIBRARY}{a['key']}.json")
            if isinstance(author_data, dict) and author_data.get("name"):
                authors.append(str(author_data["name"]))
    year = None
    m = re.search(r"(19|20)\d{2}", str(data.get("publish_date") or ""))
    if m:
        year = int(m.group(0))
    cover = ""
    if isinstance(data.get("covers"), list) and data["covers"]:
        cover = f"https://covers.openlibrary.org/b/id/{data['covers'][0]}-L.jpg"
    desc = data.get("description")
    return MetaMatch(
        source="Open Library",
        title=str(data.get("title") or ""),
        authors=authors[:5],
        publisher=", ".join(str(p) for p in (data.get("publishers") or [])[:3]),
        year=year,
        isbn=isbn,
        overview=strip_html(desc)[:4000] if isinstance(desc, str) else "",
        cover_url=cover,
    )


# ---------------------------------------------------------------------------
# Orchestration
# ---------------------------------------------------------------------------


def detect_asin(*texts: str) -> str:
    for text in texts:
        m = ASIN_RE.search(text or "")
        if m:
            return m.group(0).upper()
    return ""


def _norm_title(t: str) -> str:
    """Titre normalisé pour comparer des homonymes (accents, casse, ponctuation)."""
    import unicodedata
    t = unicodedata.normalize("NFKD", t.casefold())
    return re.sub(r"[^a-z0-9]+", " ", t).strip()


def lookup(release_name: str = "", nfo_text: str = "") -> tuple[Optional[MetaMatch], str]:
    """Retourne (fiche, note) selon la priorité NFO > ASIN/iTunes > BnF > Open Library.

    Le NFO est la BASE de la présentation : il décrit exactement le pack
    (résumé, année, genres, crédits). Les fournisseurs réseau (iTunes via
    ASIN, BnF, Open Library — et TMDB côté appelant pour films/séries) ne
    servent qu'à compléter les champs manquants (couverture, identifiants,
    résumé si le NFO n'en a pas) ou à chercher quand le NFO est absent.
    """
    asin = detect_asin(release_name)
    isbn_match = ISBN_RE.search(release_name or "")
    isbn = isbn_match.group(0).replace("-", "").replace(" ", "") if isbn_match else ""
    title = release_name

    nfo_match = parse_nfo_kodi(nfo_text) if nfo_text else None
    if nfo_match is not None:
        if not asin:
            asin = nfo_match.asin or detect_asin(nfo_text)
        if not isbn:
            isbn = nfo_match.isbn
        if nfo_match.title and nfo_match.title != title:
            title = nfo_match.title

    match: Optional[MetaMatch] = None
    network_match: Optional[MetaMatch] = None
    # Le NFO local est la base : une recherche réseau peut viser un homonyme.
    if nfo_match is not None:
        match = nfo_match
    nfo_asin = asin  # ASIN du NFO (ou du nom de release) : tout résultat réseau doit le partager.
    # Avec un NFO qui a DÉJÀ un résumé, le réseau ne sert plus à rien (sauf ASIN
    # identique pour la couverture) : on saute tous les appels réseau.
    nfo_complete = nfo_match is not None and bool(nfo_match.overview)
    if asin and not nfo_complete:
        try:
            network_match = itunes_lookup_asin(asin)
        except MetaError:
            network_match = None  # lookup ASIN KO (ex. HTTP 400) → recherche texte
        if network_match:
            network_match.asin = asin
    if network_match is None and not nfo_complete and (title or asin):
        # Recherche texte iTunes (audiobook FR) : récupère le résumé quand le
        # lookup par ASIN a échoué ou que le NFO n'avait pas d'ASIN.
        # AVEC un ASIN connu (NFO) : on n'accepte le résultat que s'il a le même
        # ASIN — sinon c'est un homonyme (ex. « L'Odyssée » d'Homère).
        query = title if title != release_name else release_name
        try:
            candidate = itunes_search_audiobook(query, year=None)
        except MetaError:
            candidate = None
        if candidate is not None:
            if nfo_asin and (candidate.asin or "").upper() != nfo_asin:
                candidate = None  # homonyme : ASIN différent du NFO
            else:
                network_match = candidate
    if network_match is None and not nfo_complete and (title or isbn):
        # BnF/Open Library : même garde-fou — avec un ASIN de NFO, on ne prend
        # une fiche réseau que si son titre ressemble à celui du NFO.
        try:
            candidate = bnf_lookup(title, isbn=isbn)
        except MetaError as exc:
            candidate = None
            if match is None:
                return None, f"BnF : {exc}"
        if candidate is not None and nfo_match is not None and nfo_asin:
            a, b = _norm_title(nfo_match.title), _norm_title(candidate.title)
            words_a = set(a.split())
            if not (a == b or (words_a and len(words_a & set(b.split())) >= max(1, len(words_a) // 2))):
                candidate = None  # titres sans rapport : probablement un homonyme
        network_match = candidate
    if network_match is None and not nfo_complete and isbn:
        try:
            network_match = openlibrary_lookup_isbn(isbn)
        except MetaError:
            network_match = None
    if network_match is not None and match is None:
        match = network_match

    # Le réseau ne remplit que les champs encore vides du NFO — jamais le résumé.
    if network_match is not None and match is not None and network_match is not match:
        for attr in ("overview", "cover_url", "duration_seconds", "track_count"):
            if not getattr(match, attr) and getattr(network_match, attr):
                setattr(match, attr, getattr(network_match, attr))
        for attr in ("title", "authors", "narrators", "publisher", "year", "isbn", "asin", "language", "genres"):
            if not getattr(match, attr) and getattr(network_match, attr):
                setattr(match, attr, getattr(network_match, attr))

    if match is None:
        return None, "aucune fiche trouvée"
    return match, f"{match.source} : {match.title}"
