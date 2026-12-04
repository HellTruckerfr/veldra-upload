#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Tests de la mise à jour (aucun accès réseau)."""

from __future__ import annotations

import hashlib
import io
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import veldra_update as updater  # noqa: E402


class FakeResponse(io.BytesIO):
    def __init__(self, data: bytes) -> None:
        super().__init__(data)
        self.headers = {"Content-Length": str(len(data))}

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


def release(asset: str = "veldra-upload-linux-x86_64") -> updater.ReleaseInfo:
    return updater.ReleaseInfo(
        version="9.0.0", tag="v9.0.0", page_url="https://github.com/Veldra-opensource/veldra-upload/releases", notes="",
        asset_name=asset,
        asset_url=f"https://github.com/Veldra-opensource/veldra-upload/releases/download/v9.0.0/{asset}",
        checksums_url="https://github.com/Veldra-opensource/veldra-upload/releases/download/v9.0.0/SHA256SUMS.txt",
    )


class VersionTests(unittest.TestCase):
    def test_compare(self) -> None:
        self.assertTrue(updater.is_newer("v1.3.0", "1.2.0"))
        self.assertTrue(updater.is_newer("1.10.0", "1.9.9"))
        self.assertFalse(updater.is_newer("v1.2.0", "1.2.0"))
        self.assertFalse(updater.is_newer("1.1", "1.2.0"))
        self.assertFalse(updater.is_newer("nimporte", "1.2.0"))

    def test_asset_names(self) -> None:
        self.assertEqual(updater.asset_name_for_platform("win32"), "veldra-upload-windows-x86_64.exe")
        self.assertEqual(updater.asset_name_for_platform("linux"), "veldra-upload-linux-x86_64")
        self.assertIsNone(updater.asset_name_for_platform("darwin"))


class UrlTests(unittest.TestCase):
    def test_only_https_github_hosts(self) -> None:
        updater._check_url("https://github.com/a")
        updater._check_url("https://objects.githubusercontent.com/a")
        for url in ("http://github.com/a", "https://ailleurs.veldra.cc/a", "https://github.com.veldra.cc/a"):
            with self.assertRaises(updater.UpdateError):
                updater._check_url(url)


class DownloadTests(unittest.TestCase):
    def test_wrong_repository_is_rejected(self):
        item = release()
        item.asset_url = item.asset_url.replace(updater.REPOSITORY, "other/repo")
        with tempfile.TemporaryDirectory() as tmp, patch.object(updater, "_open") as opener:
            with self.assertRaises(updater.UpdateError):
                updater.download_and_verify(item, Path(tmp))
            opener.assert_not_called()



    def run_download(self, payload: bytes, sums: str):
        def fake_open(url: str, accept: str):
            return FakeResponse(sums.encode() if url.endswith("SHA256SUMS.txt") else payload)

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        with patch.object(updater, "_open", fake_open):
            return updater.download_and_verify(release(), Path(tmp.name)), Path(tmp.name)

    def test_good_checksum_is_accepted(self) -> None:
        payload = b"nouvel executable"
        sums = f"{hashlib.sha256(payload).hexdigest()}  veldra-upload-linux-x86_64\n"
        path, _ = self.run_download(payload, sums)
        self.assertEqual(path.read_bytes(), payload)

    def test_bad_checksum_is_rejected_and_cleaned(self) -> None:
        sums = f"{'0' * 64}  veldra-upload-linux-x86_64\n"
        with self.assertRaises(updater.UpdateError):
            self.run_download(b"pirate", sums)

    def test_missing_checksum_is_rejected(self) -> None:
        with self.assertRaises(updater.UpdateError):
            self.run_download(b"x", f"{'0' * 64}  autre-fichier\n")

    def test_bad_checksum_leaves_no_file(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        sums = f"{'0' * 64}  veldra-upload-linux-x86_64\n"

        def fake_open(url: str, accept: str):
            return FakeResponse(sums.encode() if url.endswith("SHA256SUMS.txt") else b"pirate")

        with patch.object(updater, "_open", fake_open), self.assertRaises(updater.UpdateError):
            updater.download_and_verify(release(), Path(tmp.name))
        self.assertEqual(list(Path(tmp.name).iterdir()), [])


class InstallTests(unittest.TestCase):
    def test_install_replaces_and_keeps_backup(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "veldra-upload"
            target.write_bytes(b"ancien")
            new = Path(tmp) / "nouveau"
            new.write_bytes(b"nouveau")
            updater.install(new, target)
            self.assertEqual(target.read_bytes(), b"nouveau")
            self.assertEqual((Path(tmp) / "veldra-upload.old").read_bytes(), b"ancien")

    def test_source_install_is_refused(self) -> None:
        with patch.object(updater, "is_frozen", return_value=False):
            with self.assertRaises(updater.UpdateError):
                updater.update_executable(release())


if __name__ == "__main__":
    unittest.main()
