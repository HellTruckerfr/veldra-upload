"""Outils avancés de l'interface bureau : seedbox SFTP, client BitTorrent, NFO.

Ce module ne dépend pas de Qt : le pont (`veldra_desktop`) l'appelle depuis
ses fils de travail. Les chemins distants s'écrivent `sftp:/chemin/absolu`
pour se distinguer des chemins locaux dans toute l'interface.

Les outils Node.js de `preparation/` (envoi aux clients, analyse FFmpeg)
sont lancés avec leurs données sur l'entrée standard, jamais en arguments.
"""
from __future__ import annotations

import base64
import hashlib
import json
import posixpath
import re
import shutil
import stat
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any, Callable, Optional

import veldra_upload as core
import veldra_sftp as sftp
import veldra_rutorrent as rutorrent

PREFIX = "sftp:"
CLIENT_TYPES = {"qbittorrent": "qBittorrent", "transmission": "Transmission", "rutorrent": "ruTorrent"}
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def is_remote(path: str) -> bool:
    return isinstance(path, str) and path.startswith(PREFIX + "/")


def remote_path(path: str) -> Optional[str]:
    return path[len(PREFIX):] if is_remote(path) else None


def creation_inventory(source: str, method: str, each: bool = False, seedbox=None) -> dict:
    """Prévisualise le contenu sans calculer les pièces ni créer de fichier."""
    import veldra_create as creator
    remote = remote_path(source)
    if remote is not None:
        if seedbox is None:
            raise ValueError("Seedbox déconnectée")
        with seedbox.lock:
            session = seedbox.require()
            info = session.client.lstat(remote)
            pack = stat.S_ISDIR(info.st_mode)
            if method == "audiobooks":
                sources = session.audiobook_subfolders(remote)
            elif method == "series" or each:
                sources = session.series_subfolders(remote)
            else:
                sources = [remote]
            entries = []
            for item in sources:
                lib_root = remote if method in {"audiobooks", "series", "ebooks", "movies"} else None
                _, files = session.creation_files(
                    item, pack=pack if len(sources) == 1 else True,
                    include_annexes=method in {"rutorrent", "qbittorrent"},
                    library_root=lib_root,
                )
                for file_tuple in files:
                    # veldra_sftp.creation_files() renvoie des tuples de taille variable :
                    # - si library_root est défini  => (path_parts, torrent_parts, size)
                    # - sinon                       => (path_parts, size)
                    if len(file_tuple) == 3:
                        _, torrent_parts, size = file_tuple
                        parts = torrent_parts
                    elif len(file_tuple) == 2:
                        parts, size = file_tuple
                    else:
                        raise ValueError(f"Réponse inattendue de création_files : {file_tuple!r}")
                    entries.append({"path": "/".join(parts) if parts else posixpath.basename(item), "size": size})
                    if len(entries) > core.MAX_TORRENT_FILES:
                        raise ValueError("Inventaire trop volumineux : choisissez un dossier plus petit.")
        label = posixpath.basename(remote)
        count = len(sources)
    else:
        path = Path(source)
        if not source or not path.is_absolute():
            raise ValueError("Choisissez un dossier ou un fichier absolu.")
        sources = creator.audiobook_folders(path) if method == 'audiobooks' else (
            creator.series_folders(path) if method == 'series' else (
            creator.ebooks_folders(path) if method == 'ebooks' else (
            creator.movies_folders(path) if method == 'movies' else (
                sorted(p for p in path.iterdir() if not p.name.startswith(".") and not p.is_symlink() and not p.name.lower().endswith((".torrent", ".torrent.tmp", ".nfo"))) if each and path.is_dir() else [path]
            ))))
        entries = []
        for member in sources:
            files = creator.list_files(member)
            for _, parts, size in files:
                relative = [path.name, *member.relative_to(path).parts, *parts] if method in {"audiobooks", "series", "ebooks", "movies"} else (
                    [member.name, *parts] if each and member.is_dir() else parts
                )
                entries.append({"path": "/".join(relative), "size": size})
                if len(entries) > core.MAX_TORRENT_FILES:
                    raise ValueError("Inventaire trop volumineux : choisissez un dossier plus petit.")
        label = path.name
        count = len(sources)
    if not entries:
        raise ValueError("Aucun fichier à inclure.")
    return {"name": label, "entries": entries, "count": len(entries), "size": sum(e["size"] for e in entries), "torrents": count, "estimated": method in {"rutorrent", "qbittorrent"}}


def tools_dir(base: Path) -> Path:
    """Dossier des outils Node : embarqué dans l'exécutable, sinon à côté."""
    bundled = Path(getattr(sys, "_MEIPASS", "")) / "preparation"
    if getattr(sys, "_MEIPASS", None) and bundled.is_dir():
        return bundled
    return base / "preparation"


def node_executable(base: Path) -> Optional[str]:
    runtime = tools_dir(base) / "runtime" / "node.exe"
    if sys.platform == "win32" and runtime.is_file():
        return str(runtime)
    return shutil.which("node")


def run_node(base: Path, script: str, payload: dict, timeout: float) -> dict:
    node = node_executable(base)
    script_path = tools_dir(base) / script
    if not node:
        raise ValueError("Node.js 22 ou plus récent est nécessaire pour cet outil (nodejs.org).")
    if not script_path.is_file():
        raise ValueError("Outils de préparation introuvables à côté de Veldra Upload.")
    try:
        result = subprocess.run([node, str(script_path)], input=json.dumps(payload), text=True, encoding="utf-8",
                                capture_output=True, timeout=timeout, creationflags=NO_WINDOW)
        response = json.loads(result.stdout or "{}")
    except subprocess.TimeoutExpired:
        raise ValueError("L'outil n'a pas répondu à temps.") from None
    except (OSError, ValueError):
        raise ValueError("Réponse illisible de l'outil de préparation.") from None
    if not isinstance(response, dict):
        raise ValueError("Réponse illisible de l'outil de préparation.")
    if result.returncode and not response.get("error"):
        response["error"] = "L'outil a échoué."
    return response


def fingerprint_of(session: "sftp.SftpSession") -> str:
    key = session.transport.get_remote_server_key().asbytes()
    return "SHA256:" + base64.b64encode(hashlib.sha256(key).digest()).decode("ascii").rstrip("=")


# ---------------------------------------------------------------------------
# Seedbox
# ---------------------------------------------------------------------------


class Seedbox:
    """Une connexion SFTP partagée par l'explorateur, l'analyse et la création."""

    def __init__(self) -> None:
        self.session: Optional[sftp.SftpSession] = None
        self.profile: dict[str, Any] = {}
        self.password = ""
        self.lock = threading.RLock()
        # Pool de sessions SFTP (un canal par worker) : le scan parallèle ne se
        # bat plus sur un seul canal. Créé à la connexion, nettoyé à la fermeture.
        self._pool: list = []
        self._pool_lock = threading.Lock()

    @property
    def connected(self) -> bool:
        with self.lock:
            return bool(self.session and self.session.transport.is_active())

    def label(self) -> str:
        return f"{self.profile.get('user', '')}@{self.profile.get('host', '')}" if self.profile else ""

    def connect(self, host: str, port: int, user: str, password: str, fingerprint: str) -> str:
        """Ouvre la connexion. Lève `sftp.FingerprintRequired` à la première
        connexion : l'empreinte doit être confirmée par l'utilisateur."""
        session = sftp.connect(host.strip(), int(port), user.strip(), password, fingerprint.strip())
        with self.lock:
            self.close()
            self.session = session
            self.profile = {"host": host.strip(), "port": int(port), "user": user.strip(),
                            "fingerprint": fingerprint.strip()}
            self.password = password
            return session.home

    def close(self) -> None:
        with self.lock:
            if self.session is not None:
                try:
                    self.session.close()
                except Exception:  # noqa: BLE001 - fermeture best effort
                    pass
            self.session = None
            self.password = ""
        with self._pool_lock:
            for s in self._pool:
                try:
                    s.close()
                except Exception:  # noqa: BLE001
                    pass
            self._pool.clear()

    def acquire(self) -> "sftp.SftpSession":
        """Session SFTP dédiée (round-robin sur un pool de canaux du même transport).

        Chaque worker du scan prend sa propre session : plus de contention sur
        un seul canal, le parallélisme devient réel (avant: 8 workers = 8x pire).
        """
        with self.lock:
            if not self.connected or self.session is None:
                raise sftp.SftpError("Seedbox déconnectée : reconnectez-la depuis l'explorateur.")
            transport = self.session.transport
            profile = dict(self.profile)
            password = self.password
        with self._pool_lock:
            for s in self._pool:
                if s.transport.is_active():
                    return s
            # nouveau canal sur le même transport SSH
            import paramiko as _pk
            chan = transport.open_session(timeout=30)
            chan.settimeout(120)
            # le canal doit demander le sous-système "sftp" AVANT SFTPClient(chan)
            chan.invoke_subsystem("sftp")
            client = _pk.SFTPClient(chan)
            client.get_channel().settimeout(120)
            session = sftp.SftpSession(transport, client)
            session.home = self.session.home
            session._entries_cache = {}
            session._client_pack_cache = {}
            self._pool.append(session)
            return session

    def save_nfo(self, target: str, data: bytes) -> str:
        folder, name = posixpath.split(target)
        if not folder or not sftp.valid_segment(name) or not name.lower().endswith(".nfo"):
            raise ValueError("Choisissez un nom de fichier .nfo valide.")
        with self.lock:
            session = self.require()
            target = posixpath.join(session.directory(folder), name)
            with session.client.open(target, "wx") as handle:
                try:
                    handle.write(data)
                    handle.flush()
                except (OSError, EOFError):
                    session.client.remove(target)
                    raise
        return PREFIX + target

    def require(self) -> "sftp.SftpSession":
        if not self.connected:
            raise sftp.SftpError("Seedbox déconnectée : reconnectez-la depuis l'explorateur.")
        assert self.session is not None
        return self.session

    def list_directory(self, path: str, show_hidden: bool = False, limit: int = 3000) -> dict:
        """Même format que `veldra_system.list_directory`, chemins préfixés."""
        folder = remote_path(path) or "/"
        entries: list[dict] = []
        error = ""
        truncated = False
        try:
            with self.lock:
                session = self.require()
                folder = session.directory(folder)
                raw = session.entries(folder)
            for entry in raw:
                name = entry.filename
                if not sftp.valid_segment(name) or (not show_hidden and name.startswith(".")):
                    continue
                if len(entries) >= limit:
                    truncated = True
                    break
                is_dir = stat.S_ISDIR(entry.st_mode or 0)
                if not is_dir and not stat.S_ISREG(entry.st_mode or 0):
                    continue
                from veldra_system import file_kind
                entries.append({
                    "name": name,
                    "path": PREFIX + posixpath.join(folder, name),
                    "dir": is_dir,
                    "size": 0 if is_dir else int(entry.st_size or 0),
                    "modified": int(entry.st_mtime or 0),
                    "kind": file_kind(Path(name), is_dir),
                })
        except (sftp.SftpError, OSError, EOFError) as exc:
            error = str(exc) if isinstance(exc, sftp.SftpError) else f"Lecture distante impossible : {exc.__class__.__name__}"
        entries.sort(key=lambda e: (not e["dir"], e["name"].casefold()))
        parent = posixpath.dirname(folder) if folder != "/" else None
        crumbs = []
        current = folder
        while True:
            crumbs.append({"label": posixpath.basename(current) or self.label() or "/", "path": PREFIX + current})
            if current == "/":
                break
            current = posixpath.dirname(current)
        crumbs.reverse()
        return {
            "path": PREFIX + folder,
            "parent": PREFIX + parent if parent else None,
            "entries": entries,
            "error": error,
            "truncated": truncated,
            "torrents": sum(1 for e in entries if e["kind"] == "torrent"),
            "crumbs": crumbs,
            "remote": True,
        }

    def stage_torrents(self, folder: str, destination: Path, recursive: bool, limit: int, cancel) -> list[Path]:
        import time as _time
        session = self.acquire()  # canal dédié (pool), pas le canal partagé
        t0 = _time.monotonic()
        try:
            return session.stage_torrents(folder, destination, recursive, limit, cancel=cancel)
        finally:
            # log de perf côté appelant via print si VELDRA_PERF=1
            import os as _os
            if _os.environ.get("VELDRA_PERF") == "1":
                print(f"[perf] stage_torrents({folder}, recursive={recursive}) en {_time.monotonic() - t0:.1f}s", flush=True)

    def verifier(self, folder: str, cancel) -> Callable[[Any, str], str]:
        # Chaque appel de verify prend son propre canal (pool) : le scan parallèle
        # ne se sérialise plus sur un seul canal SFTP.
        def verify(meta: Any, mode: str) -> str:
            return self.acquire().verify_data(meta, folder, mode, cancel=cancel)
        return verify

    def create_torrent(self, source: str, destination: str, announce: str, pack: bool,
                       progress: Callable[[int, int], None], cancel=None, library_root: Optional[str] = None) -> str:
        with self.lock:
            session = self.require()
            return session.create_torrent(source, destination, announce, pack=pack, progress=progress, cancel=cancel, library_root=library_root)

    def audiobook_subfolders(self, root: str, cancel=None) -> list[str]:
        with self.lock:
            return self.require().audiobook_subfolders(root, cancel=cancel)

    def series_subfolders(self, root: str, cancel=None) -> list[str]:
        with self.lock:
            return self.require().series_subfolders(root, cancel=cancel)

    def save_torrent(self, destination: str, name: str, data: bytes) -> str:
        with self.lock:
            return self.require().save_created_torrent(destination, name, data)

    def creation_source_size(self, path: str) -> Optional[int]:
        with self.lock:
            try:
                info = self.require().client.lstat(path)
            except FileNotFoundError:
                raise ValueError("Le fichier ou dossier sélectionné est introuvable sur la Seedbox.") from None
        if stat.S_ISDIR(info.st_mode):
            return None
        if stat.S_ISREG(info.st_mode):
            return info.st_size
        raise ValueError("Sélectionnez un fichier ou un dossier ordinaire sur la Seedbox.")

    def node_credentials(self) -> dict:
        """Accès SFTP pour l'analyse FFmpeg à distance (outil Node)."""
        with self.lock:
            session = self.require()
            fingerprint = fingerprint_of(session)
        return {"host": self.profile.get("host"), "port": int(self.profile.get("port", 22)),
                "username": self.profile.get("user"), "password": self.password, "fingerprint": fingerprint}


# ---------------------------------------------------------------------------
# Client BitTorrent
# ---------------------------------------------------------------------------


def client_folder(data_dir: str, profile: dict) -> str:
    """Dossier des données tel que le client le voit (seedbox : chemin distant)."""
    value = (data_dir or "").strip()
    remote = remote_path(value)
    if remote is None:
        return value
    account = str(profile.get("username") or "").strip()
    match = re.fullmatch(r"/home[0-9]+/([^/]+)(/.*)?", remote)
    if profile.get("type") == "rutorrent" and account and match and match[1] == account:
        return f"/home/{account}{match[2] or ''}"
    return remote


def client_folder_candidates(meta, data_dir: str, relative_parent: tuple[str, ...] = ()) -> list[str]:
    """Candidats au chemin parent exact attendu par le protocole BitTorrent."""
    if not data_dir:
        return []
    remote = remote_path(data_dir)
    path = remote if remote is not None else data_dir
    if remote is not None:
        root = posixpath.normpath(path)
        candidates = [posixpath.join(root, *relative_parent), root]
        parent = posixpath.dirname
        basename = posixpath.basename
    else:
        root = str(Path(path))
        candidates = [str(Path(root).joinpath(*relative_parent)), root]
        parent = lambda p: str(Path(p).parent)
        basename = lambda p: Path(p).name
    result = []
    for candidate in candidates:
        for folder in (candidate, parent(candidate)) if meta.multi_file and basename(candidate) == meta.root_name else (candidate,):
            value = PREFIX + folder if remote is not None else folder
            if value not in result:
                result.append(value)
    return result


def _norm_name(text: str) -> str:
    """Nom normalisé (ascii, minuscule, sans ponctuation/espaces) pour comparer un
    root_name en nommage scène (« A.B.C-T01 ») avec un vrai dossier (« A B - T01 »)."""
    import unicodedata
    text = unicodedata.normalize("NFKD", str(text)).encode("ascii", "ignore").decode("ascii")
    return re.sub(r"[^a-z0-9]+", "", text.lower())


def _resolve_pack_dir_local(root: Path, meta) -> Optional[Path]:
    """Dossier du pack sous `root` : exact d'abord, puis par nom normalisé (2 niveaux)."""
    if not meta.multi_file:
        return root if root.is_dir() else None
    exact = root / meta.root_name
    if exact.is_dir():
        return exact
    target = _norm_name(meta.root_name)
    if not target:
        return None
    try:
        # On descend jusqu'à 2 niveaux : root, root/*, root/*/*. Le match se fait
        # sur le PLUS LONG nom normalisé contenu dans le root_name (le pack, pas
        # son dossier auteur).
        level1 = [p for p in root.iterdir() if p.is_dir() and not p.is_symlink()]
        level2 = []
        for d in level1:
            try:
                level2 += [p for p in d.iterdir() if p.is_dir() and not p.is_symlink()]
            except OSError:
                pass
        best = None
        best_len = 0
        for sub in level1 + level2:
            n = _norm_name(sub.name)
            if n and n in target and len(n) > best_len:
                best = sub
                best_len = len(n)
        return best
    except OSError:
        return None


def resolve_client_folder(meta, candidates: list[str], seedbox=None, cancel=None) -> str:
    """Vérifie la disposition et les tailles sans télécharger de données.

    Retourne le dossier PARENT DU PACK (ce que le client BitTorrent veut comme
    save path), pas la racine data_dir : pour un pack multi-fichiers dans
    « data_dir/Auteur/Pack », on renvoie « data_dir/Auteur ».
    """
    for candidate in candidates:
        core.seed.check_cancel(cancel)
        remote = remote_path(candidate)
        try:
            if remote is not None:
                if seedbox is None:
                    continue
                session = seedbox.acquire()  # canal dédié par worker (pool)
                root = session.directory(remote)
                pack_prefix = (meta.root_name,)
                if meta.multi_file:
                    client = getattr(session, "client", None)
                    cache = getattr(session, "_client_pack_cache", None)
                    if cache is None:
                        cache = session._client_pack_cache = {}
                    key = (root, _norm_name(meta.root_name))
                    if key in cache:
                        pack_prefix = cache[key]
                    elif client is not None:
                        try:
                            client.lstat(posixpath.join(root, meta.root_name))
                        except FileNotFoundError:
                            finder = getattr(session, "_find_dir_by_norm", None)
                            found = finder(root, meta.root_name, depth=3) if callable(finder) else ""
                            if not found:
                                raise ValueError("pack introuvable (nom normalisé)")
                            pack_prefix = tuple(found.split("/"))
                            cache[key] = pack_prefix
                    # sans client (mock), on laisse checked_path valider le chemin exact
                for index, (parts, size) in enumerate(meta.files):
                    core.seed.check_cancel(cancel)
                    if index not in getattr(meta, "padding_indexes", ()):
                        session.checked_path(root, pack_prefix + tuple(parts) if meta.multi_file else pack_prefix, expected_size=size)
                # Le client veut le dossier contenant le pack :
                pack_dir = posixpath.join(root, *pack_prefix) if meta.multi_file else root
                parent_dir = posixpath.dirname(pack_dir) if meta.multi_file else root
                return PREFIX + parent_dir if remote is not None else parent_dir
            else:
                root = Path(candidate)
                if not root.is_absolute():
                    continue
                pack_dir = _resolve_pack_dir_local(root, meta)
                if pack_dir is None:
                    raise ValueError("pack introuvable")
                for index, (parts, size) in enumerate(meta.files):
                    core.seed.check_cancel(cancel)
                    if index in getattr(meta, "padding_indexes", ()):
                        continue
                    path = pack_dir.joinpath(*parts) if meta.multi_file else pack_dir / meta.root_name
                    if not path.is_file() or path.stat().st_size != size:
                        raise ValueError("données absentes ou incomplètes")
                return str(pack_dir.parent if meta.multi_file else root)
        except (OSError, ValueError, EOFError):
            continue
    return ""


def sample_pack_nfo(meta, data_dir: str, seedbox=None, cancel=None) -> list[str]:
    """Quelques rapports associés aux épisodes, sans transférer la vidéo."""
    import veldra_attrs as attrs
    videos = sorted(core.pack_videos(meta))
    if not videos or not data_dir:
        return []
    indices = sorted({0, len(videos)//4, len(videos)//2, 3*len(videos)//4, len(videos)-1})
    resolutions = set()
    remote = remote_path(data_dir)
    for index in indices:
        core.seed.check_cancel(cancel)
        parts = videos[index]
        prefix = ((meta.root_name,) + parts[:-1]) if meta.multi_file else ()
        name = parts[-1]
        for annex in (name + ".MediaInfo.nfo", name + ".nfo", Path(name).stem + ".nfo"):
            try:
                if remote is not None:
                    if seedbox is None:
                        continue
                    with seedbox.lock:
                        session = seedbox.require()
                        blob = session.read_bounded(remote, prefix + (annex,), core.MAX_NFO_BYTES)
                    report = blob.decode("utf-8-sig", "replace")
                else:
                    report = attrs.read_nfo_text(Path(data_dir).joinpath(*prefix, annex)) if core.is_safe_sidecar(Path(data_dir).joinpath(*prefix, annex), core.MAX_NFO_BYTES) else ""
                if not report:
                    continue
                found = set(attrs.features_from_nfo(report)) & {"480p", "576p", "720p", "1080p", "1080i", "1440p", "2160p"}
                if len(found) == 1:
                    resolutions.update(found)
                    break
            except (OSError, ValueError, EOFError):
                continue
    return ["variable"] if len(resolutions) > 1 else sorted(resolutions)


def check_client_profile(profile: dict) -> dict:
    kind = str(profile.get("type") or "")
    if kind not in CLIENT_TYPES:
        raise ValueError("Choisissez le client : qBittorrent, Transmission ou ruTorrent.")
    address = str(profile.get("address") or "").strip()
    if not re.match(r"https?://", address):
        raise ValueError("Saisissez l'adresse complète du client (https://…).")
    return {"type": kind, "address": address, "username": str(profile.get("username") or "").strip(),
            "password": str(profile.get("password") or "")}


def send_to_client(base: Path, item: "core.PreviewItem", profile: dict, folder: str) -> str:
    """Ajoute un .torrent au client, à l'arrêt ; retourne un résumé lisible."""
    meta = item.meta
    if meta is None:
        raise ValueError("torrent illisible")
    if not re.match(r"^(/|[A-Za-z]:[\\/]|\\\\)", folder or ""):
        raise ValueError("indiquez le dossier des données tel que le client le voit (chemin absolu)")
    raw = core.read_regular_file(item.path, core.MAX_TORRENT_BYTES)
    if hashlib.sha256(raw).hexdigest() != meta.file_digest:
        raise ValueError("torrent modifié depuis l'analyse : relancez l'analyse")
    response = run_node(base, "send-client.mjs", {
        "profile": check_client_profile(profile), "folder": folder,
        "torrent": base64.b64encode(raw).decode("ascii"), "hash": meta.info_hash, "digest": meta.file_digest,
    }, timeout=720)
    if response.get("error"):
        raise ValueError(str(response["error"]))
    status = "déjà présent" if response.get("duplicate") else "ajouté"
    verification = response.get("verification")
    if verification == "started":
        status += ", vérifié et démarré"
    elif verification:
        status += ", vérification à terminer dans le client"
    elif not response.get("duplicate"):
        status += " à l'arrêt : lancez la vérification puis démarrez-le"
    return status


def create_with_rutorrent(profile: dict, source: str, announce: str, progress: Callable[[], None],
                          *, expected_size: Optional[int] = None, cancel=None) -> bytes:
    return rutorrent.create_pack(check_client_profile(profile), source, announce, progress,
                                 expected_size=expected_size, cancel=cancel)


# ---------------------------------------------------------------------------
# NFO (rapport technique FFmpeg)
# ---------------------------------------------------------------------------


def media_report(base: Path, source: str, seedbox: Optional[Seedbox] = None) -> dict:
    remote = remote_path(source)
    payload: dict[str, Any] = {"file": remote or source, "sftp": None}
    if remote is not None:
        if seedbox is None:
            raise ValueError("Seedbox déconnectée.")
        payload["sftp"] = seedbox.node_credentials()
    response = run_node(base, "media-local.mjs", payload, timeout=120)
    if response.get("error") or not response.get("description"):
        raise ValueError(str(response.get("error") or "Analyse impossible : vérifiez le fichier et FFmpeg (ffprobe)."))
    return response
