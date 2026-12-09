"""Accès SFTP vérifié et création de métadonnées torrent."""
from __future__ import annotations

import base64
import hashlib
import hmac
import posixpath
import re
import socket
import stat
from urllib.parse import urlsplit
from pathlib import Path, PureWindowsPath
from typing import Any

import veldra_seed as seed

# Import paramiko au niveau module pour PyInstaller
try:
    import paramiko
    PARAMIKO_AVAILABLE = True
except ImportError:
    paramiko = None  # type: ignore
    PARAMIKO_AVAILABLE = False

MAX_ENTRIES = 20_000
MAX_STAGE_BYTES = 256 * 1024 * 1024
MAX_DEPTH = 32


class SftpError(ValueError):
    pass


class FingerprintRequired(SftpError):
    def __init__(self, fingerprint: str) -> None:
        self.fingerprint = fingerprint
        super().__init__("Vérifiez cette empreinte auprès de votre hébergeur avant de vous connecter.")


def connect(host: str, port: int, username: str, password: str, fingerprint: str) -> "SftpSession":
    if (not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.-]*", host) or
            not isinstance(port, int) or not 1 <= port <= 65535 or not username or not password):
        raise SftpError("Renseignez le serveur, le port, l’identifiant et le mot de passe SFTP.")
    if fingerprint and not re.fullmatch(r"SHA256:[A-Za-z0-9+/]{43}", fingerprint):
        raise SftpError("Empreinte attendue au format SHA256: suivi de 43 caractères.")
    if paramiko is None:
        raise SftpError("Installez la dépendance SFTP : python -m pip install -r requirements-sftp.txt")

    sock = None
    transport = None
    succeeded = False
    phase = "réseau"
    try:
        sock = socket.create_connection((host, port), timeout=15)
        phase = "négociation SSH"
        transport = paramiko.Transport(sock)
        transport.banner_timeout = 15
        transport.auth_timeout = 15
        # channel_timeout s'applique à CHAQUE recv du canal : avec le scan en
        # parallèle (8 workers sur la même session), 20 s déclenche des
        # TimeoutError. 120 s laisse le pipelining respirer sans session morte.
        transport.channel_timeout = 120
        transport.start_client(timeout=15)
        # Keepalive : détecte une session morte côté serveur (inactivité) avant
        # le prochain appel, au lieu d'un timeout aveugle.
        transport.set_keepalive(30)
        observed = "SHA256:" + base64.b64encode(
            hashlib.sha256(transport.get_remote_server_key().asbytes()).digest()
        ).decode("ascii").rstrip("=")
        if not fingerprint:
            raise FingerprintRequired(observed)
        if not hmac.compare_digest(observed, fingerprint):
            raise SftpError("L’empreinte du serveur ne correspond pas. Connexion refusée avant authentification.")
        phase = "authentification"
        try:
            transport.auth_password(username, password, fallback=False)
        except paramiko.BadAuthenticationType as exc:
            if "keyboard-interactive" not in exc.allowed_types:
                raise SftpError("Le serveur ne propose pas la connexion par mot de passe.") from exc
            answered = False
            def password_prompt(_title, _instructions, prompts):
                nonlocal answered
                if not prompts:
                    return []
                if answered or len(prompts) != 1 or prompts[0][1]:
                    raise SftpError("Authentification interactive supplémentaire non prise en charge.")
                answered = True
                return [password]
            transport.auth_interactive(username, password_prompt)
        if not transport.is_authenticated():
            raise SftpError("Authentification supplémentaire requise par le serveur.")
        phase = "ouverture SFTP"
        client = paramiko.SFTPClient.from_transport(transport)
        # settimeout sur le CANAL (pas seulement transport.channel_timeout) :
        # c'est lui que lit channel.recv. 120 s pour laisser respirer le
        # pipelining quand le scan partage la session entre 8 workers.
        client.get_channel().settimeout(120)
        phase = "lecture du dossier distant"
        session = SftpSession(transport, client)
        succeeded = True
        return session
    except SftpError:
        raise
    except (OSError, EOFError, paramiko.SSHException) as exc:
        if isinstance(exc, (TimeoutError, socket.timeout)) or "timeout" in str(exc).lower():
            message = f"Délai dépassé : {phase}."
        elif phase == "authentification" and isinstance(exc, paramiko.AuthenticationException):
            message = "Le serveur SSH a refusé l’authentification FTP/SSH."
        elif phase == "réseau":
            message = "Serveur inaccessible : vérifiez l’adresse et le port SSH."
        elif phase == "ouverture SFTP":
            message = "Authentification réussie, mais le serveur refuse le service SFTP."
        elif phase == "lecture du dossier distant":
            message = "SFTP connecté, mais le dossier de départ est inaccessible."
        else:
            message = f"Connexion interrompue : {phase}."
        raise SftpError(message) from exc
    finally:
        if not succeeded:
            if transport is not None:
                transport.close()
            elif sock is not None:
                sock.close()


RESERVED_NAMES = {"CON", "PRN", "AUX", "NUL", "COM1", "COM2", "COM3", "COM4", "COM5", "COM6", "COM7", "COM8", "COM9", "LPT1", "LPT2", "LPT3", "LPT4", "LPT5", "LPT6", "LPT7", "LPT8", "LPT9"}


def valid_segment(name: str, *, portable: bool = False) -> bool:
    if not name or name in (".", "..") or any(ord(char) < 32 or char in "/\\" for char in name):
        return False
    if portable and (any(char in '<>:"|?*' for char in name) or name.endswith((" ", ".")) or
                     name.upper().split(".")[0] in RESERVED_NAMES):
        return False
    return True


def _bencode(value: Any) -> bytes:
    if isinstance(value, int):
        return f"i{value}e".encode()
    if isinstance(value, str):
        value = value.encode("utf-8")
    if isinstance(value, bytes):
        return str(len(value)).encode() + b":" + value
    if isinstance(value, list):
        return b"l" + b"".join(map(_bencode, value)) + b"e"
    return b"d" + b"".join(_bencode(key) + _bencode(value[key]) for key in sorted(value)) + b"e"


def _read_sftp_batches(handle, size: int, offset: int = 0):
    """Read bounded batches of pipelined SFTP requests, in file order."""
    block_size = 32 * 1024
    requests = 64
    batch_size = block_size * requests
    stop = offset + size
    for start in range(offset, stop, batch_size):
        end = min(start + batch_size, stop)
        blocks = [(offset, min(block_size, end - offset))
                  for offset in range(start, end, block_size)]
        received = 0
        for data in handle.readv(blocks, max_concurrent_prefetch_requests=requests):
            if received >= len(blocks) or len(data) != blocks[received][1]:
                raise SftpError("Un fichier a été raccourci pendant la lecture.")
            received += 1
            yield data
        if received != len(blocks):
            raise SftpError("Un fichier a été raccourci pendant la lecture.")


class SftpSession:
    def __init__(self, transport: Any, client: Any) -> None:
        self.transport = transport
        self.client = client
        self.home = client.normalize(".")

    def close(self) -> None:
        try:
            self.client.close()
        finally:
            self.transport.close()

    def directory(self, path: str) -> str:
        if not path.startswith("/") or any(ord(char) < 32 for char in path):
            raise SftpError("Choisissez un chemin distant absolu.")
        canonical = self.client.normalize(path)
        if not stat.S_ISDIR(self.client.lstat(canonical).st_mode):
            raise SftpError("Le dossier distant est introuvable.")
        return canonical

    _entries_cache: dict = {}

    def entries(self, folder: str, *, cache: bool = True) -> list[Any]:
        # Cache des listings (TTL court) : le scan analyse des dizaines de packs
        # dans les mêmes dossiers ; sans cache, chaque torrent refait un
        # listdir SFTP par niveau exploré. `cache=False` pour les parcours qui
        # modifient le contenu (stage_torrents écrit dans la destination locale,
        # pas sur le distant, mais on reste prudent sur les lectures métier).
        import time as _time
        if cache:
            cached = self._entries_cache.get(folder)
            if cached is not None and _time.monotonic() - cached[0] < 60:
                return cached[1]
        entries = []
        for entry in self.client.listdir_iter(folder, read_aheads=4):
            if len(entries) >= MAX_ENTRIES:
                raise SftpError("Le dossier distant contient trop d’entrées.")
            entries.append(entry)
        result = sorted(entries, key=lambda entry: entry.filename.casefold())
        if cache:
            if len(self._entries_cache) > 512:
                self._entries_cache.clear()
            self._entries_cache[folder] = (_time.monotonic(), result)
        return result

    def folders(self, folder: str) -> tuple[str, list[str]]:
        canonical = self.directory(folder)
        names = [entry.filename for entry in self.entries(canonical)
                 if valid_segment(entry.filename) and stat.S_ISDIR(entry.st_mode)]
        return canonical, names

    def checked_path(self, root: str, segments: tuple[str, ...], *, directory: bool = False,
                     expected_size: int | None = None) -> str:
        path = root
        for index, part in enumerate(segments):
            if not valid_segment(part):
                raise SftpError("Un chemin du torrent est invalide.")
            path = posixpath.join(path, part)
            info = self.client.lstat(path)
            expected_dir = directory or index < len(segments) - 1
            if not (stat.S_ISDIR(info.st_mode) if expected_dir else stat.S_ISREG(info.st_mode)):
                raise SftpError("Un chemin du torrent n’est pas un fichier ou dossier ordinaire.")
            if not expected_dir and expected_size is not None and info.st_size != expected_size:
                raise seed.SeedError("données incomplètes sur la seedbox : " + posixpath.basename(path))
        return path

    def creation_files(self, source: str, *, pack: bool, cancel=None, include_annexes: bool = False, library_root: str | None = None):
        """Inventaire des fichiers avant le calcul, sans lire les médias."""
        seed.check_cancel(cancel)
        parent = self.directory(posixpath.dirname(source))
        name = posixpath.basename(source)
        if not valid_segment(name, portable=True):
            raise SftpError("Le nom sélectionné ne peut pas être utilisé dans un torrent.")
        root = self.checked_path(parent, (name,), directory=pack)
        files = []
        visited = 0
        relative_parts = ()
        if library_root:
            rel = posixpath.relpath(source, library_root)
            if rel and rel != ".":
                relative_parts = tuple(rel.split("/"))

        def collect(parts):
            nonlocal visited
            seed.check_cancel(cancel)
            if len(parts) > MAX_DEPTH:
                raise SftpError("Le dossier est trop profond.")
            current = self.checked_path(root, parts, directory=True)
            for entry in self.entries(current):
                seed.check_cancel(cancel)
                visited += 1
                if visited > MAX_ENTRIES:
                    raise SftpError("Le lot contient trop d’entrées.")
                part = entry.filename
                if not include_annexes and (part == ".veldra-torrents" or part.lower().endswith((".torrent", ".torrent.tmp", ".nfo"))):
                    continue
                if not valid_segment(part, portable=True):
                    raise SftpError("Nom de fichier incompatible avec le torrent.")
                path = parts + (part,)
                if stat.S_ISDIR(entry.st_mode):
                    collect(path)
                elif stat.S_ISREG(entry.st_mode):
                    if library_root:
                        files.append((path, relative_parts + path, entry.st_size))
                    else:
                        files.append((path, entry.st_size))

        if pack:
            collect(())
        else:
            if name.lower().endswith((".torrent", ".nfo")):
                raise SftpError("Choisissez le média, pas son torrent ni son NFO.")
            size = self.client.lstat(root).st_size
            if library_root:
                files.append(((), relative_parts, size))
            else:
                files.append(((), size))
        return root, files

    def create_torrent(self, source: str, destination: str, announce: str, *, pack: bool, progress=None, cancel=None, library_root: str | None = None) -> str:
        seed.check_cancel(cancel)
        url = urlsplit(announce)
        if url.scheme not in {"http", "https", "udp"} or not url.hostname or url.fragment:
            raise SftpError("Saisissez une URL d’annonce HTTP, HTTPS ou UDP sans fragment.")
        name = posixpath.basename(source)
        folder = self.directory(destination)
        root, files = self.creation_files(source, pack=pack, cancel=cancel, library_root=library_root)
        total = sum(item[2] if library_root else item[1] for item in files)
        if not total:
            raise SftpError("Aucune donnée à inclure dans le torrent.")
        length = 262144
        while (total + length - 1) // length > 2048 and length < 16777216:
            length *= 2
        if (total + length - 1) // length * 20 > 2 * 1024 * 1024:
            raise SftpError("Ce lot dépasse la taille maximale des métadonnées.")
        pieces = bytearray()
        digest = hashlib.sha1()
        space = length
        done = 0
        torrent_files = []
        for item in files:
            seed.check_cancel(cancel)
            if library_root:
                disk_parts, torrent_parts, size = item
            else:
                disk_parts, size = item
                torrent_parts = disk_parts
            torrent_files.append((torrent_parts, size))
            path = self.checked_path(root, disk_parts) if pack else root
            before = self.client.lstat(path)
            if before.st_size != size:
                raise SftpError("Les données ont changé pendant la préparation.")
            with self.client.open(path, "rb") as handle:
                for data in _read_sftp_batches(handle, size):
                    seed.check_cancel(cancel)
                    block = memoryview(data)
                    while block:
                        count = min(len(block), space)
                        digest.update(block[:count])
                        block = block[count:]
                        space -= count
                        done += count
                        if not space:
                            pieces.extend(digest.digest())
                            digest = hashlib.sha1()
                            space = length
                            if progress:
                                progress(done, total)
            after = self.client.lstat(path)
            if after.st_size != size or after.st_mtime != before.st_mtime:
                raise SftpError("Les données ont changé pendant la lecture.")
        if space != length:
            pieces.extend(digest.digest())
        torrent_root_name = posixpath.basename(library_root) if library_root else name
        info = {"name": torrent_root_name, "piece length": length, "pieces": bytes(pieces), "private": 1}
        if pack or library_root:
            info["files"] = [{"length": size, "path": list(torrent_parts)} for torrent_parts, size in torrent_files]
        else:
            info["length"] = total
        data = _bencode({"announce": announce, "info": info})
        seed.check_cancel(cancel)
        if library_root:
            rel = posixpath.relpath(source, library_root)
            digest_str = hashlib.sha256(rel.encode()).hexdigest()[:16]
            out_name = f"{name[:50]}-{digest_str}"
        else:
            out_name = name
        return self.save_created_torrent(folder, out_name, data)

    def audiobook_subfolders(self, root: str, cancel=None) -> list[str]:
        seed.check_cancel(cancel)
        root = self.directory(root)
        folders = []

        def scan_dir(current: str):
            seed.check_cancel(cancel)
            entries = self.entries(current)
            audio_found = False
            subdirs = []
            for entry in entries:
                if entry.filename.startswith("."):
                    continue
                if stat.S_ISDIR(entry.st_mode):
                    subdirs.append(posixpath.join(current, entry.filename))
                elif stat.S_ISREG(entry.st_mode):
                    ext = posixpath.splitext(entry.filename)[1].lower()
                    if ext in {".m4b", ".mp3", ".m4a", ".flac", ".ogg", ".opus", ".aac", ".wav"}:
                        audio_found = True
            if current != root and audio_found:
                folders.append(current)
            else:
                for sub in subdirs:
                    scan_dir(sub)

        scan_dir(root)
        if not folders:
            raise SftpError("Aucun sous-dossier de livre audio détecté sur la seedbox.")
        return sorted(folders)

    def series_subfolders(self, root: str, cancel=None) -> list[str]:
        seed.check_cancel(cancel)
        root = self.directory(root)
        folders = []

        def scan_dir(current: str):
            seed.check_cancel(cancel)
            entries = self.entries(current)
            media_found = False
            subdirs = []
            for entry in entries:
                if entry.filename.startswith("."):
                    continue
                if stat.S_ISDIR(entry.st_mode):
                    subdirs.append(posixpath.join(current, entry.filename))
                elif stat.S_ISREG(entry.st_mode):
                    ext = posixpath.splitext(entry.filename)[1].lower()
                    if ext in {".mkv", ".mp4", ".avi", ".m4v", ".mov", ".ts", ".m4b", ".mp3"}:
                        media_found = True
            if current != root and media_found:
                folders.append(current)
            else:
                for sub in subdirs:
                    scan_dir(sub)

        scan_dir(root)
        if not folders:
            for entry in self.entries(root):
                if not entry.filename.startswith(".") and stat.S_ISDIR(entry.st_mode):
                    folders.append(posixpath.join(root, entry.filename))
        if not folders:
            raise SftpError("Aucun sous-dossier de saison ou d'épisode détecté sur la seedbox.")
        return sorted(folders)
        seed.check_cancel(cancel)
        return self.save_created_torrent(folder, name, data)

    def save_created_torrent(self, destination: str, name: str, data: bytes) -> str:
        if not valid_segment(name, portable=True):
            raise SftpError("Le nom sélectionné ne peut pas être utilisé dans un torrent.")
        if len(data) > 2 * 1024 * 1024:
            raise SftpError("Le torrent dépasse 2 Mio.")
        folder = self.directory(destination)
        for index in range(1000):
            suffix = f" ({index})" if index else ""
            target = posixpath.join(folder, name + suffix + ".torrent")
            try:
                handle = self.client.open(target, "wx")
            except OSError:
                try:
                    self.client.lstat(target)
                except FileNotFoundError:
                    raise SftpError("Impossible d’écrire le torrent dans le dossier choisi.") from None
                continue
            try:
                with handle:
                    handle.write(data)
            except OSError:
                self.client.remove(target)
                raise
            return target
        raise SftpError("Trop de fichiers portent déjà ce nom.")

    def read_bounded(self, root: str, segments: tuple[str, ...], maximum: int, *, retries: int = 2) -> bytes:
        path = self.checked_path(root, segments)
        if self.client.lstat(path).st_size > maximum:
            raise SftpError("Un fichier joint dépasse la taille autorisée.")
        last_exc: Optional[Exception] = None
        for attempt in range(retries + 1):
            try:
                with self.client.open(path, "rb") as handle:
                    data = handle.read(maximum + 1)
                if len(data) > maximum:
                    raise SftpError("Un fichier joint dépasse la taille autorisée.")
                return data
            except (TimeoutError, socket.timeout) as exc:
                # Canal partagé entre workers : un recv peut expirer ponctuellement.
                # On rouvre le fichier et on retente (idempotent, lecture seule).
                last_exc = exc
                continue
        raise SftpError(f"lecture SFTP interrompue après {retries + 1} tentatives : {last_exc}") from last_exc

    def stage_torrents(self, folder: str, destination: Path, recursive: bool, limit: int = 0, *, cancel=None) -> list[Path]:
        """Copie uniquement les métadonnées .torrent et leurs annexes associées."""
        root = self.directory(folder)
        self._entries_cache.pop(root, None)  # ce parcours lit ET le contenu change côté local
        staged: list[Path] = []
        visited = 0
        total = 0

        def copy(parts: tuple[str, ...], maximum: int, *, local_parts: tuple[str, ...] | None = None) -> Path:
            nonlocal total
            seed.check_cancel(cancel)
            if not all(valid_segment(part, portable=True) for part in parts):
                raise SftpError("Un nom distant est incompatible avec les chemins Windows.")
            if maximum > MAX_STAGE_BYTES - total:
                maximum = MAX_STAGE_BYTES - total
            contents = self.read_bounded(root, parts, maximum)
            target = destination.joinpath(*(local_parts or parts))
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("xb") as handle:
                handle.write(contents)
            total += len(contents)
            return target

        def walk(parts: tuple[str, ...]) -> None:
            nonlocal visited
            seed.check_cancel(cancel)
            if len(parts) > MAX_DEPTH:
                raise SftpError("L’arborescence distante est trop profonde.")
            path = self.checked_path(root, parts, directory=True)
            entries = self.entries(path)
            visited += len(entries)
            if visited > MAX_ENTRIES:
                raise SftpError("Le lot distant contient trop de fichiers.")
            regular = [entry for entry in entries if valid_segment(entry.filename) and stat.S_ISREG(entry.st_mode)]
            copied = set()
            for entry in regular:
                if limit and len(staged) >= limit:
                    return
                if not entry.filename.lower().endswith(".torrent"):
                    continue
                target = copy(parts + (entry.filename,), 2 * 1024 * 1024)
                staged.append(target)
                from veldra_upload import MAX_NFO_BYTES, nfo_candidates, read_torrent

                try:
                    candidates = nfo_candidates(read_torrent(target))
                except (OSError, ValueError):
                    candidates = [(entry.filename[:-8] + ".nfo",)]
                for annex_path in candidates:
                    if not all(valid_segment(part, portable=True) for part in annex_path):
                        continue
                    parent = parts + annex_path[:-1]
                    name = annex_path[-1]
                    if parent == parts:
                        matches = [annex.filename for annex in regular
                                   if annex.filename.casefold() == name.casefold() and annex.st_size <= MAX_NFO_BYTES]
                        actual_name = name if name in matches else matches[0] if len(matches) == 1 else None
                        if actual_name is None:
                            continue
                        if actual_name in copied:
                            break
                    else:
                        actual_name = name
                    try:
                        self.checked_path(root, parent + (actual_name,))
                    except (FileNotFoundError, SftpError):
                        continue
                    local_parts = parts + annex_path
                    if not destination.joinpath(*local_parts).exists():
                        try:
                            copy(parent + (actual_name,), MAX_NFO_BYTES, local_parts=local_parts)
                        except (FileNotFoundError, SftpError):
                            continue
                    if parent == parts:
                        copied.add(actual_name)
                    break
                stem = entry.filename[:-8]
                image_pattern = re.compile(re.escape(stem) + r"(?:[-_. ]\(?\d{1,3}\)?)?\.(?:jpg|jpeg|png|gif|webp)", re.I)
                for annex in regular:
                    name = annex.filename
                    if name in copied:
                        continue
                    if name == stem + ".nfo":
                        maximum = 1024 * 1024
                    elif name == stem + ".txt":
                        maximum = 256 * 1024
                    elif image_pattern.fullmatch(name):
                        maximum = 16 * 1024 * 1024
                    else:
                        continue
                    if annex.st_size <= maximum:
                        copy(parts + (name,), maximum)
                        copied.add(name)
            if recursive:
                for entry in entries:
                    if limit and len(staged) >= limit:
                        return
                    if valid_segment(entry.filename) and stat.S_ISDIR(entry.st_mode):
                        walk(parts + (entry.filename,))

        walk(())
        return staged

    def list_media(self, folder: str, extensions: set[str], limit: int, *, cancel=None) -> list[tuple[str, int]]:
        root = self.directory(folder)
        pending = [(root, "")]
        media = []
        inspected = 0
        while pending and len(media) < limit and inspected < MAX_ENTRIES:
            seed.check_cancel(cancel)
            path, relative = pending.pop()
            for entry in self.entries(path):
                inspected += 1
                if inspected > MAX_ENTRIES:
                    break
                name = entry.filename
                if not valid_segment(name) or name.startswith("."):
                    continue
                member = posixpath.join(relative, name)
                if stat.S_ISDIR(entry.st_mode) and member.count("/") < MAX_DEPTH:
                    pending.append((posixpath.join(path, name), member))
                elif stat.S_ISREG(entry.st_mode) and Path(name).suffix.lower() in extensions:
                    media.append((member, entry.st_size))
                    if len(media) >= limit:
                        break
        return sorted(media, key=lambda item: item[0].casefold())

    def data_root(self, meta: Any, folder: str) -> tuple[str, tuple[str, ...]]:
        root = self.directory(folder)
        if not valid_segment(meta.root_name):
            raise SftpError("Le nom du contenu du torrent est invalide.")
        prefix: tuple[str, ...] = (meta.root_name,)
        if meta.multi_file and posixpath.basename(root) == meta.root_name:
            try:
                self.client.lstat(posixpath.join(root, meta.root_name))
            except FileNotFoundError:
                prefix = ()
        # Le root_name est en nommage scène (« A.B.C-T01 »), le dossier réel peut
        # avoir des espaces/tirets (« A B - T01 »). Si le chemin exact n'existe pas,
        # on cherche dans root (et 2 niveaux en dessous) un dossier dont le nom
        # normalisé correspond.
        if meta.multi_file and prefix:
            exact = posixpath.join(root, prefix[0])
            try:
                self.client.lstat(exact)
            except FileNotFoundError:
                found = self._find_dir_by_norm(root, meta.root_name, depth=3)
                if found:
                    return root, tuple(found.split("/"))
                # Le pack peut être root lui-même (data_dir = dossier du pack)
                if self._norm_eq(posixpath.basename(root.rstrip("/")), meta.root_name):
                    return root, ()
        return root, prefix

    @staticmethod
    def _norm(text: str) -> str:
        import re as _re
        import unicodedata
        text = unicodedata.normalize("NFKD", str(text)).encode("ascii", "ignore").decode("ascii")
        return _re.sub(r"[^a-z0-9]+", "", text.lower())

    def _norm_eq(self, a: str, b: str) -> bool:
        na, nb = self._norm(a), self._norm(b)
        return bool(na) and bool(nb) and (na == nb or na in nb or nb in na)

    def _find_dir_by_norm(self, folder: str, root_name: str, depth: int = 2) -> str:
        """Premier sous-dossier de `folder` (profondeur max) dont le nom normalisé
        (sans ponctuation/espaces, casse) est contenu dans celui du root_name."""
        _norm = self._norm
        target = _norm(root_name)
        if not target:
            return ""
        try:
            entries = self.entries(folder)
        except (OSError, SftpError):
            return ""
        dirs = [e for e in entries if stat.S_ISDIR(e.st_mode) and valid_segment(e.filename)]
        # D'abord on descend (le pack est souvent 1 niveau plus bas que l'auteur) :
        # on préfère toujours un match trouvé plus profond.
        if depth > 1:
            for e in dirs:
                found = self._find_dir_by_norm(posixpath.join(folder, e.filename), root_name, depth - 1)
                if found:
                    return posixpath.join(e.filename, found)
        # Sinon match à ce niveau : le PLUS LONG nom normalisé contenu dans le
        # root_name (évite de prendre le dossier auteur au lieu du pack).
        best, best_len = "", 0
        for e in dirs:
            n = _norm(e.filename)
            if n and n in target and len(n) > best_len:
                best, best_len = e.filename, len(n)
        return best

    def verify_data(self, meta: Any, folder: str, mode: str, *, cancel=None) -> str:
        if mode == "off":
            return ""
        try:
            root, prefix = self.data_root(meta, folder)
            files = []
            for index, (segments, length) in enumerate(meta.files):
                seed.check_cancel(cancel)
                if index in getattr(meta, "padding_indexes", ()):
                    files.append((None, length))
                    continue
                parts = prefix + segments if meta.multi_file else prefix
                path = self.checked_path(root, parts, expected_size=length)
                files.append((path, length))
            if mode == "fichiers":
                return "données SFTP présentes (tailles conformes)"
            def read_range(handle, offset, length):
                if length <= 32 * 1024:
                    handle.seek(offset)
                    return handle.read(length)
                return b"".join(_read_sftp_batches(handle, length, offset))

            return seed.verify_pieces(
                meta, files, mode, opener=lambda path: self.client.open(path, "rb"), read_range=read_range, cancel=cancel,
                head_only=True,  # SFTP : mode rapide = en-tête de 64 Ko par pièce, pas la pièce entière
            ) + " via SFTP"
        except seed.SeedError:
            raise
        except (OSError, SftpError, EOFError) as exc:
            expected = posixpath.join(folder, *prefix) if prefix else folder
            if meta.multi_file and posixpath.basename(folder.rstrip("/")) == meta.root_name:
                expected = folder
            raise seed.SeedError(
                f"Données SFTP introuvables ou lecture impossible. Dans « Données à seeder », "
                f"choisissez le dossier contenant {meta.root_name} "
                f"(chemin recherché : {expected}). Détail : {exc}"
            ) from exc
