#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Préférences et secrets de Veldra Upload.

* Les **préférences** (derniers dossiers, modes choisis, règles apprises dans
  la fenêtre) sont un fichier JSON dans le dossier de configuration de
  l'utilisateur :
    - Windows : %APPDATA%\\VeldraUpload\\preferences.json
    - Linux   : ~/.config/veldra-upload/preferences.json
* Les **secrets** (jeton API, clé TMDB) ne sont jamais écrits en clair dans
  les préférences :
    - Windows : chiffrés par DPAPI, liés à la session Windows de l'utilisateur ;
    - Linux et macOS : trousseau du système via `secret-tool` (libsecret)
      s'il est installé, sinon un fichier lisible par le seul utilisateur
      (droits 600), ce que la fenêtre indique.
"""

from __future__ import annotations

import base64
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Optional

SERVICE = "veldra-upload"


def config_dir() -> Path:
    if sys.platform.startswith("win"):
        base = Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming")
        return base / "VeldraUpload"
    base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return base / "veldra-upload"


def _private_dir() -> Path:
    directory = config_dir()
    directory.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(directory, 0o700)
    except OSError:
        pass
    return directory


def _write_private(path: Path, data: bytes) -> None:
    """Écriture atomique d'un fichier lisible par le seul utilisateur."""
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        os.chmod(tmp, 0o600)
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


# ---------------------------------------------------------------------------
# Préférences
# ---------------------------------------------------------------------------


def preferences_path() -> Path:
    return config_dir() / "preferences.json"


def load_preferences() -> dict[str, Any]:
    try:
        data = json.loads(preferences_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def save_preferences(prefs: dict[str, Any]) -> None:
    payload = json.dumps(prefs, ensure_ascii=False, indent=2).encode("utf-8")
    _write_private(_private_dir() / "preferences.json", payload)


# ---------------------------------------------------------------------------
# Secrets
# ---------------------------------------------------------------------------


def _dpapi(data: bytes, protect: bool) -> bytes:
    import ctypes
    from ctypes import wintypes

    class DataBlob(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    buffer = ctypes.create_string_buffer(data, len(data))
    blob_in = DataBlob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_char)))
    blob_out = DataBlob()
    crypt32 = ctypes.windll.crypt32  # type: ignore[attr-defined]
    kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
    function = crypt32.CryptProtectData if protect else crypt32.CryptUnprotectData
    ok = function(ctypes.byref(blob_in), None, None, None, None, 0, ctypes.byref(blob_out))
    if not ok:
        raise OSError("DPAPI a refusé l'opération")
    try:
        return ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        kernel32.LocalFree(blob_out.pbData)


def _secret_tool() -> Optional[str]:
    return shutil.which("secret-tool")


def _secrets_file() -> Path:
    return config_dir() / "secrets.json"


def _load_secret_file() -> dict[str, str]:
    try:
        data = json.loads(_secrets_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _save_secret_file(data: dict[str, str]) -> None:
    _write_private(_private_dir() / "secrets.json", json.dumps(data).encode("utf-8"))


def storage_label() -> str:
    """Où les secrets sont gardés, pour l'expliquer à l'utilisateur."""
    if sys.platform.startswith("win"):
        return "chiffré par Windows (DPAPI)"
    if _secret_tool():
        return "trousseau du système"
    return "fichier protégé (lisible par vous seul)"


def store_secret(name: str, value: str) -> None:
    value = value.strip()
    if not value:
        delete_secret(name)
        return
    if sys.platform.startswith("win"):
        data = _load_secret_file()
        data[name] = "dpapi:" + base64.b64encode(_dpapi(value.encode("utf-8"), True)).decode("ascii")
        _save_secret_file(data)
        return
    tool = _secret_tool()
    if tool:
        result = subprocess.run(
            [tool, "store", f"--label=Veldra Upload ({name})", "service", SERVICE, "key", name],
            input=value.encode("utf-8"), capture_output=True, timeout=20,
        )
        if result.returncode == 0:
            return
    data = _load_secret_file()
    data[name] = "plain:" + value
    _save_secret_file(data)


def load_secret(name: str) -> str:
    if not sys.platform.startswith("win"):
        tool = _secret_tool()
        if tool:
            try:
                result = subprocess.run(
                    [tool, "lookup", "service", SERVICE, "key", name], capture_output=True, timeout=20
                )
                if result.returncode == 0 and result.stdout.strip():
                    return result.stdout.decode("utf-8").strip()
            except (OSError, subprocess.SubprocessError):
                pass
    stored = _load_secret_file().get(name, "")
    if stored.startswith("dpapi:") and sys.platform.startswith("win"):
        try:
            return _dpapi(base64.b64decode(stored[6:]), False).decode("utf-8")
        except (OSError, ValueError):
            return ""
    if stored.startswith("plain:"):
        return stored[6:]
    return ""


def delete_secret(name: str) -> None:
    tool = None if sys.platform.startswith("win") else _secret_tool()
    if tool:
        try:
            subprocess.run([tool, "clear", "service", SERVICE, "key", name], capture_output=True, timeout=20)
        except (OSError, subprocess.SubprocessError):
            pass
    data = _load_secret_file()
    if name in data:
        del data[name]
        _save_secret_file(data)
