"""Preferences encrypted for the current Windows user with DPAPI."""
import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path
import tempfile


class Blob(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("data", ctypes.c_void_p)]


def transform(data: bytes, decrypt: bool) -> bytes:
    buf = ctypes.create_string_buffer(data)
    source = Blob(len(data), ctypes.addressof(buf))
    result = Blob()
    dpapi = ctypes.windll.crypt32
    operation = dpapi.CryptUnprotectData if decrypt else dpapi.CryptProtectData
    operation.argtypes = [ctypes.POINTER(Blob), ctypes.c_void_p, ctypes.c_void_p,
                          ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(Blob)]
    if not operation(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(result)):
        raise ctypes.WinError()
    free = ctypes.windll.kernel32.LocalFree
    free.argtypes = [ctypes.c_void_p]
    free.restype = ctypes.c_void_p
    try:
        return ctypes.string_at(result.data, result.size)
    finally:
        free(result.data)


def profile_path(name: str):
    directory = os.environ.get("LOCALAPPDATA")
    if os.name == "nt" and directory:
        return Path(directory) / "Veldra Upload" / (name + ".dpapi")
    return None


def load(name: str) -> dict:
    path = profile_path(name)
    if path is None:
        return {}
    try:
        data = json.loads(transform(path.read_bytes(), decrypt=True))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save(name: str, values: dict) -> None:
    path = profile_path(name)
    if path is None:
        raise OSError("Mémorisation chiffrée indisponible sur ce système.")
    if not values:
        path.unlink(missing_ok=True)
        return
    encrypted = transform(json.dumps(values).encode("utf-8"), decrypt=False)
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as handle:
        temporary = Path(handle.name)
        try:
            handle.write(encrypted)
            handle.close()
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)
