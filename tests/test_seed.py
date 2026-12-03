#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Tests de la vérification du seed (données locales et qBittorrent)."""

from __future__ import annotations

import hashlib
import http.server
import io
import json
import os
import sys
import tempfile
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import veldra_seed as seed  # noqa: E402
import veldra_upload as core  # noqa: E402
from test_veldra_upload import benc  # noqa: E402

PIECE = 16384


def pieces_for(data: bytes) -> bytes:
    return b"".join(hashlib.sha1(data[i:i + PIECE]).digest() for i in range(0, len(data), PIECE))


class SeedFixture(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.torrents = self.root / "torrents"
        self.data = self.root / "donnees"
        self.torrents.mkdir()
        self.data.mkdir()

    def single(self, content: bytes, name: str = "Film.mkv") -> Path:
        (self.data / name).write_bytes(content)
        info = {b"name": name.encode(), b"piece length": PIECE, b"pieces": pieces_for(content), b"length": len(content)}
        path = self.torrents / f"{name}.torrent"
        path.write_bytes(benc({b"announce": b"https://tracker.veldra.cc/announce", b"info": info}))
        return path

    def multi(self, files: dict[str, bytes], name: str = "Serie.S01") -> Path:
        folder = self.data / name
        blob = b""
        entries = []
        for rel, content in files.items():
            target = folder / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content)
            blob += content
            entries.append({b"length": len(content), b"path": [part.encode() for part in rel.split("/")]})
        info = {b"name": name.encode(), b"piece length": PIECE, b"pieces": pieces_for(blob), b"files": entries}
        path = self.torrents / f"{name}.torrent"
        path.write_bytes(benc({b"announce": b"https://tracker.veldra.cc/announce", b"info": info}))
        return path


class LocalDataTests(SeedFixture):
    def test_complete_single_file_passes(self) -> None:
        meta = core.read_torrent(self.single(os.urandom(PIECE * 20 + 123)))
        self.assertIn("données vérifiées", seed.verify_local_data(meta, self.data, "rapide"))
        self.assertIn("toutes les pièces", seed.verify_local_data(meta, self.data, "complet"))

    def test_multi_file_across_piece_boundaries(self) -> None:
        path = self.multi({"E01.mkv": os.urandom(PIECE * 3 + 7), "sous/E02.mkv": os.urandom(PIECE + 5), "vide.txt": b""})
        meta = core.read_torrent(path)
        self.assertIn("toutes les pièces", seed.verify_local_data(meta, self.data, "complet"))
        # Le dossier du contenu lui-même est aussi accepté.
        self.assertTrue(seed.verify_local_data(meta, self.data / "Serie.S01", "complet"))

    def test_hybrid_padding_files_are_zeros_not_missing(self) -> None:
        first = os.urandom(PIECE + 100)
        pad = PIECE - 100  # aligne le fichier suivant sur une pièce
        second = os.urandom(PIECE * 2 + 7)
        folder = self.data / "Hybride"
        folder.mkdir()
        (folder / "A.mkv").write_bytes(first)
        (folder / "B.mkv").write_bytes(second)
        blob = first + bytes(pad) + second
        entries = [
            {b"length": len(first), b"path": [b"A.mkv"]},
            {b"attr": b"p", b"length": pad, b"path": [b".pad", str(pad).encode()]},
            {b"length": len(second), b"path": [b"B.mkv"]},
        ]
        info = {b"name": b"Hybride", b"piece length": PIECE, b"pieces": pieces_for(blob), b"files": entries,
                b"meta version": 2}
        path = self.torrents / "Hybride.torrent"
        path.write_bytes(benc({b"announce": b"https://tracker.veldra.cc/announce", b"info": info}))
        meta = core.read_torrent(path)
        self.assertEqual(meta.file_count, 2)
        self.assertIn("toutes les pièces", seed.verify_local_data(meta, self.data, "complet"))

    def test_missing_file_is_refused(self) -> None:
        meta = core.read_torrent(self.single(b"x" * 1000))
        (self.data / "Film.mkv").unlink()
        with self.assertRaisesRegex(seed.SeedError, "données absentes"):
            seed.verify_local_data(meta, self.data, "fichiers")

    def test_incomplete_file_is_refused(self) -> None:
        meta = core.read_torrent(self.single(b"x" * 1000))
        (self.data / "Film.mkv").write_bytes(b"x" * 10)
        with self.assertRaisesRegex(seed.SeedError, "données incomplètes"):
            seed.verify_local_data(meta, self.data, "fichiers")

    def test_corrupted_piece_is_refused(self) -> None:
        content = bytearray(os.urandom(PIECE * 4))
        meta = core.read_torrent(self.single(bytes(content)))
        content[PIECE * 3 + 10] ^= 0xFF
        (self.data / "Film.mkv").write_bytes(bytes(content))
        with self.assertRaisesRegex(seed.SeedError, "pièce 4/4"):
            seed.verify_local_data(meta, self.data, "complet")

    def test_sample_indices(self) -> None:
        self.assertEqual(seed._piece_indices(5, "rapide"), [0, 1, 2, 3, 4])
        sample = seed._piece_indices(1000, "rapide")
        self.assertEqual((sample[0], sample[-1], len(sample)), (0, 999, 8))


class CliSeedTests(SeedFixture):
    def run_cli(self, *args: str) -> tuple[int, str]:
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(io.StringIO()):
            code = core.main([
                "--demo", "--dir", str(self.torrents), "--config", str(self.root / "aucun.json"),
                "--state", str(self.root / "state.json"), "--report", str(self.root / "r.csv"), *args,
            ])
        return code, out.getvalue()

    def test_unseeded_torrent_is_not_sent(self) -> None:
        self.single(b"a" * 5000, "Present.mkv")
        self.single(b"b" * 5000, "Absent.mkv")
        (self.data / "Absent.mkv").unlink()
        code, output = self.run_cli("--donnees", str(self.data))
        self.assertIn("pas en seed : données absentes : Absent.mkv", output)
        self.assertIn("seed       : données vérifiées", output)
        self.assertIn("simulation                : 1", output)
        self.assertIn("ignorés                   : 1", output)


class _QbtHandler(http.server.BaseHTTPRequestHandler):
    torrents: dict = {}

    def log_message(self, *args) -> None:
        pass

    def _send(self, code: int, body: bytes, cookie: bool = False) -> None:
        self.send_response(code)
        if cookie:
            self.send_header("Set-Cookie", "SID=abc; HttpOnly; path=/")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self) -> None:
        body = self.rfile.read(int(self.headers.get("Content-Length", 0))).decode()
        if self.path == "/api/v2/auth/login":
            ok = "username=admin" in body and "password=secret" in body
            return self._send(200, b"Ok." if ok else b"Fails.", cookie=ok)
        self._send(404, b"")

    def do_GET(self) -> None:
        if "SID=abc" not in (self.headers.get("Cookie") or ""):
            return self._send(403, b"Forbidden")
        info_hash = self.path.split("hashes=")[-1]
        item = self.torrents.get(info_hash)
        self._send(200, json.dumps([item] if item else []).encode())


class QBittorrentTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _QbtHandler)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.url = f"http://127.0.0.1:{cls.server.server_address[1]}"
        _QbtHandler.torrents = {
            "a" * 40: {"progress": 1, "state": "stalledUP"},
            "b" * 40: {"progress": 0.5, "state": "downloading"},
            "c" * 40: {"progress": 1, "state": "pausedUP"},
        }

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()

    def client(self, password: str = "secret") -> seed.QBittorrent:
        return seed.QBittorrent(self.url, "admin", password)

    def test_seeding_torrent_passes(self) -> None:
        self.assertEqual(self.client().check_seeding("a" * 40), "en seed dans qBittorrent")

    def test_incomplete_paused_and_missing_are_refused(self) -> None:
        for info_hash, pattern in (("b" * 40, "50.0 %"), ("c" * 40, "pausedUP"), ("d" * 40, "absent")):
            with self.assertRaisesRegex(seed.SeedError, pattern):
                self.client().check_seeding(info_hash)

    def test_bad_password(self) -> None:
        with self.assertRaisesRegex(seed.SeedError, "refusé"):
            self.client("mauvais").check_seeding("a" * 40)

    def test_remote_http_is_refused(self) -> None:
        with self.assertRaises(seed.SeedError):
            seed.validate_client_url("http://qbittorrent.veldra.cc:8080")
        self.assertEqual(seed.validate_client_url("http://10.0.0.2:8080"), "http://10.0.0.2:8080")


if __name__ == "__main__":
    unittest.main()
