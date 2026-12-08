#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Création de fichiers .torrent (BitTorrent v1) à partir d'un fichier ou d'un
dossier, sans outil externe.

* taille de pièce choisie automatiquement (environ 1 500 pièces, de 256 Kio à
  16 Mio), ou imposée ;
* torrent privé par défaut (`private: 1`), comme l'exige un tracker privé ;
* adresse d'annonce du compte (lue sur le site), jamais affichée en clair.
"""

from __future__ import annotations

import hashlib
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

MIN_PIECE = 256 * 1024
MAX_PIECE = 16 * 1024 * 1024
TARGET_PIECES = 1500
CREATED_BY = "Veldra Upload"


class CreateError(RuntimeError):
    pass


def bencode(value) -> bytes:
    if isinstance(value, bool):
        raise TypeError("booléen non encodable")
    if isinstance(value, int):
        return b"i%de" % value
    if isinstance(value, str):
        value = value.encode("utf-8")
    if isinstance(value, bytes):
        return b"%d:%s" % (len(value), value)
    if isinstance(value, list):
        return b"l" + b"".join(bencode(item) for item in value) + b"e"
    if isinstance(value, dict):
        items = sorted((k.encode("utf-8") if isinstance(k, str) else k, v) for k, v in value.items())
        return b"d" + b"".join(bencode(k) + bencode(v) for k, v in items) + b"e"
    raise TypeError(f"type non encodable : {type(value)!r}")


def auto_piece_length(total_size: int) -> int:
    piece = MIN_PIECE
    while piece < MAX_PIECE and total_size / piece > TARGET_PIECES:
        piece *= 2
    return piece


def list_files(source: Path, cancelled=None) -> list[tuple[Path, list[str], int]]:
    """Fichiers à inclure : (chemin, segments relatifs, taille), triés.

    Les liens symboliques et les fichiers cachés (`.xxx`) sont ignorés.
    """
    if source.is_symlink():
        raise CreateError(f"lien symbolique refusé : {source.name}")
    if source.is_file():
        if source.name.lower().endswith((".torrent", ".torrent.tmp", ".nfo")):
            raise CreateError("Choisissez le média, pas un torrent ni un NFO.")
        return [(source, [source.name], source.stat().st_size)]
    if not source.is_dir():
        raise CreateError(f"introuvable : {source}")

    entries: list[tuple[Path, list[str], int]] = []
    for root, dirs, files in os.walk(source):
        if cancelled and cancelled():
            raise CreateError("création annulée")
        dirs[:] = sorted(d for d in dirs if not d.startswith(".") and not (Path(root) / d).is_symlink())
        for name in sorted(files):
            if name.startswith(".") or name.lower().endswith((".torrent", ".torrent.tmp", ".nfo")):
                continue
            path = Path(root) / name
            if path.is_symlink() or not path.is_file():
                continue
            entries.append((path, list(path.relative_to(source).parts), path.stat().st_size))
            if len(entries) > 20000:
                raise CreateError("Trop de fichiers dans ce dossier.")
    if not entries:
        raise CreateError(f"dossier vide : {source.name}")
    return entries


@dataclass
class CreatedTorrent:
    path: Path
    name: str
    size: int
    files: int
    pieces: int
    piece_length: int


def audiobook_folders(root: Path) -> list[Path]:
    if not root.is_dir() or root.is_symlink():
        raise CreateError("Choisissez le dossier racine des livres audio.")
    folders = []
    for current, dirs, names in os.walk(root):
        path = Path(current)
        dirs[:] = sorted(d for d in dirs if not d.startswith(".") and not (path / d).is_symlink())
        if path != root and any(
            not name.startswith(".") and not (path / name).is_symlink()
            and Path(name).suffix.lower() in {".m4b", ".mp3", ".m4a", ".flac", ".ogg", ".opus", ".aac", ".wav"}
            for name in names
        ):
            folders.append(path)
            dirs.clear()
    if not folders:
        raise CreateError("Aucun sous-dossier de livre audio détecté.")
    return folders


def series_folders(root: Path) -> list[Path]:
    if not root.is_dir() or root.is_symlink():
        raise CreateError("Choisissez le dossier de la série.")
    folders = []
    for current, dirs, names in os.walk(root):
        path = Path(current)
        dirs[:] = sorted(d for d in dirs if not d.startswith(".") and not (path / d).is_symlink())
        if path != root and any(
            not name.startswith(".") and not (path / name).is_symlink()
            and Path(name).suffix.lower() in {".mkv", ".mp4", ".avi", ".m4v", ".mov", ".ts", ".m4b", ".mp3"}
            for name in names
        ):
            folders.append(path)
            dirs.clear()
    if not folders:
        for child in sorted(root.iterdir()):
            if child.is_dir() and not child.name.startswith(".") and not child.is_symlink():
                folders.append(child)
    if not folders:
        raise CreateError("Aucun sous-dossier de saison ou d'épisode détecté.")
    return folders


def ebooks_folders(root: Path) -> list[Path]:
    if not root.is_dir() or root.is_symlink():
        raise CreateError("Choisissez le dossier racine des ebooks.")
    folders = []
    for current, dirs, names in os.walk(root):
        path = Path(current)
        dirs[:] = sorted(d for d in dirs if not d.startswith(".") and not (path / d).is_symlink())
        if path != root and any(
            not name.startswith(".") and not (path / name).is_symlink()
            and Path(name).suffix.lower() in {".epub", ".pdf", ".mobi", ".azw", ".azw3", ".cbz", ".cbr"}
            for name in names
        ):
            folders.append(path)
            dirs.clear()
    if not folders:
        for child in sorted(root.iterdir()):
            if child.is_dir() and not child.name.startswith(".") and not child.is_symlink():
                folders.append(child)
    if not folders:
        raise CreateError("Aucun sous-dossier d'ebook détecté.")
    return folders


def movies_folders(root: Path) -> list[Path]:
    if not root.is_dir() or root.is_symlink():
        raise CreateError("Choisissez le dossier racine des films.")
    folders = []
    for current, dirs, names in os.walk(root):
        path = Path(current)
        dirs[:] = sorted(d for d in dirs if not d.startswith(".") and not (path / d).is_symlink())
        if path != root and any(
            not name.startswith(".") and not (path / name).is_symlink()
            and Path(name).suffix.lower() in {".mkv", ".mp4", ".avi", ".m4v", ".mov", ".ts"}
            for name in names
        ):
            folders.append(path)
            dirs.clear()
    if not folders:
        for child in sorted(root.iterdir()):
            if child.is_dir() and not child.name.startswith(".") and not child.is_symlink():
                folders.append(child)
    if not folders:
        raise CreateError("Aucun sous-dossier de film détecté.")
    return folders


def create_torrent(
    source: Path,
    destination_dir: Path,
    announce: str,
    *,
    private: bool = True,
    piece_length: Optional[int] = None,
    comment: str = "",
    progress: Optional[Callable[[int, int], None]] = None,
    cancelled: Optional[Callable[[], bool]] = None,
    overwrite: bool = False,
    library_root: Optional[Path] = None,
) -> CreatedTorrent:
    """Crée `<destination_dir>/<nom>.torrent` et le retourne."""
    source = Path(source)
    files = list_files(source, cancelled)
    if library_root is not None:
        relative = source.relative_to(library_root)
        files = [(path, [*relative.parts, *segments], size) for path, segments, size in files]

    total = sum(size for _, _, size in files)
    if total == 0:
        raise CreateError(f"contenu vide : {source.name}")
    piece = piece_length or auto_piece_length(total)

    destination_dir.mkdir(parents=True, exist_ok=True)
    name = source.name
    if library_root is not None:
        digest = hashlib.sha256(relative.as_posix().encode()).hexdigest()[:16]
        name = f"{source.name[:50]}-{digest}"
    target = destination_dir / f"{name}.torrent"
    if target.exists() and not overwrite:
        raise CreateError(f"existe déjà : {target.name}")

    hashes = bytearray()
    buffer = bytearray()
    done = 0
    for path, _, _ in files:
        with path.open("rb") as handle:
            while True:
                if cancelled and cancelled():
                    raise CreateError("création annulée")
                chunk = handle.read(max(piece - len(buffer), 1 << 16))
                if not chunk:
                    break
                buffer.extend(chunk)
                done += len(chunk)
                while len(buffer) >= piece:
                    hashes.extend(hashlib.sha1(bytes(buffer[:piece])).digest())
                    del buffer[:piece]
                if progress:
                    progress(done, total)
    if buffer:
        hashes.extend(hashlib.sha1(bytes(buffer)).digest())

    info: dict = {"name": library_root.name if library_root else source.name, "piece length": piece, "pieces": bytes(hashes)}
    if source.is_file():
        info["length"] = total
    else:
        info["files"] = [{"length": size, "path": segments} for _, segments, size in files]
    if private:
        info["private"] = 1

    metainfo: dict = {"info": info, "created by": CREATED_BY, "creation date": int(time.time())}
    if announce:
        metainfo["announce"] = announce
    if comment:
        metainfo["comment"] = comment

    if cancelled and cancelled():
        raise CreateError("création annulée")
    tmp = target.with_name(target.name + ".tmp")
    with tmp.open("xb") as handle:
        try:
            handle.write(bencode(metainfo))
            handle.flush()
        except BaseException:
            handle.close()
            tmp.unlink(missing_ok=True)
            raise
    try:
        if cancelled and cancelled():
            raise CreateError("création annulée")
        os.replace(tmp, target)
    finally:
        tmp.unlink(missing_ok=True)
    return CreatedTorrent(target, source.name, total, len(files), len(hashes) // 20, piece)
