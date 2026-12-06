"""Outils avancés du bureau : chemins de la seedbox et profils de client."""
import unittest
import tempfile
import threading
from pathlib import Path
from types import SimpleNamespace

import veldra_outils as outils


class RemotePathTests(unittest.TestCase):
    def test_remote_folder_uses_exact_bitTorrent_root(self):
        meta = SimpleNamespace(root_name="Film", multi_file=True, files=[(("video.mkv",), 10)])
        class Session:
            def directory(self, path):
                return path
            def checked_path(self, root, parts, *, expected_size):
                if (root, parts, expected_size) != ("/films", ("Film", "video.mkv"), 10):
                    raise FileNotFoundError()
        box = SimpleNamespace(lock=threading.RLock(), require=lambda: Session())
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
