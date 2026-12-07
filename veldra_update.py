#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Mise à jour de Veldra Upload depuis les Releases GitHub.

Principe :

  1. lecture de la dernière Release publiée du dépôt (API GitHub, https) ;
  2. si sa version est plus récente, l'utilisateur est prévenu : **rien n'est
     téléchargé ni remplacé sans son accord** ;
  3. téléchargement de l'exécutable du système et de `SHA256SUMS.txt`, en
     https uniquement et seulement depuis les hôtes de GitHub ;
  4. vérification de l'empreinte SHA-256 : un fichier qui ne correspond pas
     est supprimé et rien n'est remplacé ;
  5. remplacement de l'exécutable en cours (l'ancien est conservé à côté,
     avec l'extension `.old`, jusqu'au prochain lancement).

Depuis les sources (Python), le client ne se remplace pas lui-même : il
indique la nouvelle version et l'adresse de la Release.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import sys
import tempfile
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional
from urllib.parse import urlparse

REPOSITORY = "veldra-opensource/veldra-upload"
LATEST_RELEASE_API = f"https://api.github.com/repos/{REPOSITORY}/releases/latest"
RELEASES_PAGE = f"https://github.com/{REPOSITORY}/releases/latest"
CHECKSUMS_NAME = "SHA256SUMS.txt"

# Hôtes autorisés pour l'API, les pages et les téléchargements (y compris
# après redirection vers le stockage des fichiers de GitHub).
ALLOWED_HOSTS = {
    "api.github.com",
    "github.com",
    "objects.githubusercontent.com",
    "release-assets.githubusercontent.com",
    "github-releases.githubusercontent.com",
}

# L'exécutable embarque Qt WebEngine (2.0) : environ 170 Mo.
MAX_DOWNLOAD_BYTES = 400 * 1024 * 1024
TIMEOUT = 60


class UpdateError(RuntimeError):
    pass


@dataclass
class ReleaseInfo:
    version: str
    tag: str
    page_url: str
    notes: str
    asset_name: Optional[str]
    asset_url: Optional[str]
    checksums_url: Optional[str]


def parse_version(text: str) -> tuple[int, ...]:
    """« v1.2.10 » → (1, 2, 10). Les suffixes (-beta…) sont ignorés."""
    match = re.match(r"^v?(\d+(?:\.\d+)*)", str(text).strip())
    if not match:
        return ()
    return tuple(int(part) for part in match.group(1).split("."))


def is_newer(candidate: str, current: str) -> bool:
    a, b = parse_version(candidate), parse_version(current)
    if not a or not b:
        return False
    width = max(len(a), len(b))
    return a + (0,) * (width - len(a)) > b + (0,) * (width - len(b))


def asset_name_for_platform(platform: Optional[str] = None) -> Optional[str]:
    platform = platform or sys.platform
    if platform.startswith("win"):
        return "veldra-upload-windows-x86_64.exe"
    if platform.startswith("linux"):
        return "veldra-upload-linux-x86_64"
    return None


def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def _check_url(url: str) -> None:
    parts = urlparse(url)
    if (parts.scheme != "https" or (parts.hostname or "").lower() not in ALLOWED_HOSTS
            or parts.username or parts.password or parts.port not in (None, 443) or parts.fragment):
        raise UpdateError(f"adresse de téléchargement refusée : {parts.scheme}://{parts.hostname}")


class _SafeRedirect(urllib.request.HTTPRedirectHandler):
    """Suit les redirections uniquement vers des adresses https de GitHub."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[override]
        _check_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_OPENER = urllib.request.build_opener(_SafeRedirect())


def _open(url: str, accept: str):
    _check_url(url)
    from veldra_upload import USER_AGENT  # import tardif : pas de cycle au chargement

    request = urllib.request.Request(url, headers={"Accept": accept, "User-Agent": USER_AGENT})
    try:
        return _OPENER.open(request, timeout=TIMEOUT)
    except urllib.error.HTTPError as exc:
        raise UpdateError(f"GitHub a répondu HTTP {exc.code}") from exc
    except (urllib.error.URLError, OSError) as exc:
        reason = getattr(exc, "reason", exc)
        raise UpdateError(f"connexion à GitHub impossible : {reason}") from exc


def fetch_latest_release() -> ReleaseInfo:
    with _open(LATEST_RELEASE_API, "application/vnd.github+json") as response:
        try:
            data = json.loads(response.read(2 * 1024 * 1024).decode("utf-8"))
        except (ValueError, UnicodeDecodeError) as exc:
            raise UpdateError("réponse de GitHub illisible") from exc

    if not isinstance(data, dict) or not data.get("tag_name"):
        raise UpdateError("aucune version publiée")

    wanted = asset_name_for_platform()
    asset_url = checksums_url = None
    for asset in data.get("assets") or []:
        if not isinstance(asset, dict):
            continue
        if asset.get("name") == wanted:
            asset_url = str(asset.get("browser_download_url") or "")
        elif asset.get("name") == CHECKSUMS_NAME:
            checksums_url = str(asset.get("browser_download_url") or "")

    tag = str(data["tag_name"])
    if not re.fullmatch(r"v[0-9]+(?:\.[0-9]+){1,3}", tag):
        raise UpdateError("Tag de version non conforme.")
    page = f"https://github.com/{REPOSITORY}/releases/tag/{tag}"
    for url, name in ((asset_url, wanted), (checksums_url, CHECKSUMS_NAME)):
        if url:
            _check_release_asset(url, tag, name)
    return ReleaseInfo(
        version=tag.lstrip("v"),
        tag=tag,
        page_url=page,
        notes=str(data.get("body") or "")[:2000],
        asset_name=wanted,
        asset_url=asset_url or None,
        checksums_url=checksums_url or None,
    )


def _check_release_asset(url: str, tag: str, name: str) -> None:
    repository = re.escape(REPOSITORY)
    asset_path = re.escape(f"/releases/download/{tag}/{name}")
    if not re.fullmatch(rf"https://github\.com/(?ai:{repository}){asset_path}", url):
        raise UpdateError("Fichier de mise à jour hors du dépôt autorisé.")


def check_for_update(current: str) -> Optional[ReleaseInfo]:
    """Retourne la Release si elle est plus récente que `current`, sinon None."""
    release = fetch_latest_release()
    return release if is_newer(release.version, current) else None


def _download(url: str, destination: Path, progress: Optional[Callable[[int, int], None]] = None) -> str:
    """Télécharge vers `destination` et retourne le SHA-256 du contenu."""
    digest = hashlib.sha256()
    received = 0
    with _open(url, "application/octet-stream") as response, destination.open("wb") as handle:
        total = int(response.headers.get("Content-Length") or 0)
        if total > MAX_DOWNLOAD_BYTES:
            raise UpdateError("fichier de mise à jour anormalement gros")
        while True:
            chunk = response.read(256 * 1024)
            if not chunk:
                break
            received += len(chunk)
            if received > MAX_DOWNLOAD_BYTES:
                raise UpdateError("fichier de mise à jour anormalement gros")
            digest.update(chunk)
            handle.write(chunk)
            if progress:
                progress(received, total)
        handle.flush()
        os.fsync(handle.fileno())
    return digest.hexdigest()


def expected_checksum(checksums_text: str, asset_name: str) -> Optional[str]:
    for line in checksums_text.splitlines():
        match = re.match(r"^([0-9a-fA-F]{64})\s+\*?(.+?)\s*$", line)
        if match and match.group(2) == asset_name:
            return match.group(1).lower()
    return None


def download_and_verify(
    release: ReleaseInfo,
    directory: Path,
    progress: Optional[Callable[[int, int], None]] = None,
) -> Path:
    """Télécharge l'exécutable de la Release et vérifie son empreinte.

    Retourne le chemin du fichier vérifié (dans `directory`). En cas d'échec,
    rien n'est laissé sur le disque.
    """
    if not release.asset_name or not release.asset_url:
        raise UpdateError("aucun exécutable pour ce système dans cette version")
    if not release.checksums_url:
        raise UpdateError(f"{CHECKSUMS_NAME} absent de la Release : mise à jour refusée")

    _check_release_asset(release.asset_url, release.tag, release.asset_name)
    _check_release_asset(release.checksums_url, release.tag, CHECKSUMS_NAME)
    with _open(release.checksums_url, "text/plain") as response:
        checksums = response.read(64 * 1024).decode("utf-8", "replace")
    expected = expected_checksum(checksums, release.asset_name)
    if not expected:
        raise UpdateError(f"empreinte de {release.asset_name} absente de {CHECKSUMS_NAME}")

    fd, tmp_name = tempfile.mkstemp(prefix=".veldra-upload-maj-", dir=directory)
    os.close(fd)
    tmp = Path(tmp_name)
    try:
        actual = _download(release.asset_url, tmp, progress)
        if actual != expected:
            raise UpdateError("empreinte SHA-256 incorrecte : fichier rejeté, rien n'a été remplacé")
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return tmp


def install(downloaded: Path, target: Optional[Path] = None) -> Path:
    """Remplace l'exécutable `target` (par défaut celui en cours) par `downloaded`.

    L'ancien est renommé en `<nom>.old` : Windows interdit d'écraser un
    exécutable en cours, mais autorise de le renommer.
    """
    target = Path(target or sys.executable).resolve()
    backup = target.with_name(target.name + ".old")

    mode = target.stat().st_mode if target.exists() else 0o755
    os.chmod(downloaded, stat.S_IMODE(mode) | stat.S_IXUSR | stat.S_IRUSR | stat.S_IWUSR)

    if backup.exists():
        backup.unlink()
    os.replace(target, backup)
    try:
        os.replace(downloaded, target)
    except BaseException:
        os.replace(backup, target)
        raise
    return target


def cleanup_old_binary() -> None:
    """Supprime l'ancien exécutable laissé par une mise à jour précédente."""
    if not is_frozen():
        return
    backup = Path(sys.executable).resolve()
    backup = backup.with_name(backup.name + ".old")
    try:
        backup.unlink(missing_ok=True)
    except OSError:
        pass


def restart(target: Path, argv: list[str]) -> None:
    """Relance le programme mis à jour."""
    if sys.platform.startswith("win"):
        import subprocess

        subprocess.Popen([str(target), *argv], close_fds=True)
        os._exit(0)
    os.execv(str(target), [str(target), *argv])


def update_executable(release: ReleaseInfo, progress: Optional[Callable[[int, int], None]] = None) -> Path:
    """Télécharge, vérifie et installe : à n'appeler qu'après accord de l'utilisateur."""
    if not is_frozen():
        raise UpdateError(
            f"mise à jour automatique réservée aux exécutables ; téléchargez la version "
            f"{release.version} sur {release.page_url}"
        )
    target = Path(sys.executable).resolve()
    downloaded = download_and_verify(release, target.parent, progress)
    return install(downloaded, target)

