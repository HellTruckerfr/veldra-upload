"""Outils avancés du bureau : chemins de la seedbox et profils de client."""
import unittest
import tempfile
import threading
import io
import json
from unittest.mock import patch
from urllib.parse import parse_qs
from pathlib import Path
from types import SimpleNamespace

import veldra_outils as outils


class RemotePathTests(unittest.TestCase):
    def test_integral_nfo_sample_inside_content_root(self):
        with tempfile.TemporaryDirectory() as tmp:
            season = Path(tmp) / "Dragon Ball" / "Season 01"
            season.mkdir(parents=True)
            names = [f"Dragon.Ball.E{i:03d}.MULTi.BDRip.mkv" for i in range(1, 154)]
            meta = SimpleNamespace(root_name="Dragon Ball", multi_file=True, padding_indexes=[], files=[((season.name, name), 100) for name in names])
            (season / (names[0] + ".nfo")).write_text("Vidéo : AVC · 720 × 480", encoding="utf-8")
            self.assertEqual(outils.sample_pack_nfo(meta, tmp), ["480p"])
            (season / (names[-1] + ".nfo")).write_text("Vidéo : AVC · 1280 × 720", encoding="utf-8")
            self.assertEqual(outils.sample_pack_nfo(meta, tmp), ["variable"])

    def test_creation_inventory_includes_nested_seasons_without_metadata(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for season in ("S01", "S02"):
                folder = root / season
                folder.mkdir()
                (folder / "episode.mkv").write_bytes(b"abc")
                (folder / "episode.nfo").write_text("report")
            data = outils.creation_inventory(tmp, "local")
            self.assertEqual(data["count"], 2)
            self.assertEqual(data["size"], 6)
            self.assertEqual(data["torrents"], 1)
            self.assertEqual({e["path"] for e in data["entries"]}, {"S01/episode.mkv", "S02/episode.mkv"})
            self.assertEqual(outils.creation_inventory(tmp, "local", True)["torrents"], 2)

    def test_remote_folder_uses_exact_bitTorrent_root(self):
        meta = SimpleNamespace(root_name="Film", multi_file=True, files=[(("video.mkv",), 10)])
        class Session:
            def directory(self, path):
                return path
            def checked_path(self, root, parts, *, expected_size):
                if (root, parts, expected_size) != ("/films", ("Film", "video.mkv"), 10):
                    raise FileNotFoundError()
        box = SimpleNamespace(lock=threading.RLock(), require=lambda: Session(), acquire=lambda: Session())
        self.assertEqual(outils.resolve_client_folder(meta, outils.client_folder_candidates(meta, "sftp:/films/Film"), box), "sftp:/films")

    def test_client_folder_distinguishes_single_file_and_folder_torrent(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "Solo.mkv").write_bytes(b"abc")
            nested = root / "Anaconda (2025)"
            nested.mkdir()
            (nested / "Release.mkv").write_bytes(b"abc")
            single = SimpleNamespace(root_name="Solo.mkv", multi_file=False, files=[(("Solo.mkv",), 3)])
            inside = SimpleNamespace(root_name="Release.mkv", multi_file=False, files=[(("Release.mkv",), 3)])
            pack = SimpleNamespace(root_name=nested.name, multi_file=True, files=[(("Release.mkv",), 3)])
            self.assertEqual(outils.resolve_client_folder(single, outils.client_folder_candidates(single, tmp)), tmp)
            self.assertEqual(outils.resolve_client_folder(inside, outils.client_folder_candidates(inside, tmp, (nested.name,))), str(nested))
            self.assertEqual(outils.resolve_client_folder(pack, outils.client_folder_candidates(pack, str(nested))), tmp)
            self.assertEqual(outils.resolve_client_folder(inside, outils.client_folder_candidates(inside, tmp)), "")
            self.assertEqual(outils.client_folder_candidates(pack, "sftp:/films/Anaconda (2025)"),
                             ["sftp:/films/Anaconda (2025)", "sftp:/films"])

    def test_prefix(self) -> None:
        self.assertTrue(outils.is_remote("sftp:/home/user/data"))
        self.assertFalse(outils.is_remote("/home/user/data"))
        self.assertFalse(outils.is_remote("sftp:relative"))
        self.assertEqual(outils.remote_path("sftp:/data"), "/data")
        self.assertIsNone(outils.remote_path("C:\\data"))

    def test_client_folder_rutorrent_home(self) -> None:
        profile = {"type": "rutorrent", "username": "bob"}
        self.assertEqual(outils.client_folder("sftp:/home12/bob/films", profile), "/home/bob/films")
        self.assertEqual(outils.client_folder("sftp:/srv/films", profile), "/srv/films")
        self.assertEqual(outils.client_folder("/local/films", profile), "/local/films")
        self.assertEqual(outils.client_folder("sftp:/home12/bob/films", {"type": "qbittorrent", "username": "bob"}),
                         "/home12/bob/films")


class ClientProfileTests(unittest.TestCase):
    def test_rutorrent_cancel_only_own_task(self):
        import veldra_rutorrent as ru
        calls = []
        def response(request, timeout):
            fields = parse_qs(request.data.decode())
            command = fields["cmd"][0]
            calls.append((command, fields.get("no")))
            payload = {"no": "123", "status": -1} if command == "create" else ({"pid": 0, "status": -1} if command == "check" else True)
            return io.BytesIO(json.dumps(payload).encode())
        stop = [False]
        with patch.object(ru.core._OPENER, "open", side_effect=response):
            with self.assertRaises(ru.core.seed.ScanCancelled):
                ru.create_pack({"type": "rutorrent", "address": "https://example.invalid/rutorrent"}, "/Series", "https://tracker.example.invalid/announce", lambda: stop.__setitem__(0, True), cancel=lambda: stop[0])
        self.assertEqual(calls, [("create", None), ("kill", ["123"]), ("check", ["123"])])

    def test_requires_known_client_and_address(self) -> None:
        with self.assertRaises(ValueError):
            outils.check_client_profile({"type": "utorrent", "address": "http://x"})
        with self.assertRaises(ValueError):
            outils.check_client_profile({"type": "qbittorrent", "address": "localhost:8080"})
        profile = outils.check_client_profile({"type": "qbittorrent", "address": " http://localhost:8080 ", "username": "a"})
        self.assertEqual(profile["address"], "http://localhost:8080")
        self.assertEqual(profile["password"], "")

    def test_send_refuses_relative_folder(self) -> None:
        class Item:
            meta = object()
        with self.assertRaises(ValueError):
            outils.send_to_client(None, Item(), {"type": "qbittorrent", "address": "http://x"}, "films")


if __name__ == "__main__":
    unittest.main()
