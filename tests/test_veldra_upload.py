#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Tests autonomes du client Veldra Upload.

Lancement :

    python3 -m unittest discover -s tests -v

Aucun réseau, aucun jeton, aucun fichier hors du dossier temporaire.
"""

from __future__ import annotations

import csv
import io
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

# Le module est à la racine du projet, pas dans tests/.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import veldra_upload as core  # noqa: E402


def benc(value):
    """Encode en bencode canonique (clés triées) pour les fixtures."""
    if isinstance(value, int):
        return b"i%de" % value
    if isinstance(value, bytes):
        return b"%d:%s" % (len(value), value)
    if isinstance(value, list):
        return b"l" + b"".join(benc(item) for item in value) + b"e"
    if isinstance(value, dict):
        return (
            b"d"
            + b"".join(benc(key) + benc(value[key]) for key in sorted(value))
            + b"e"
        )
    raise TypeError(type(value))


class TorrentFixtureMixin:
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.folder = Path(self._tmp.name)

    def write_torrent(
        self,
        name: str,
        info: dict,
        announce: bytes | None = b"https://tracker.veldra.cc/announce",
    ) -> Path:
        path = self.folder / name
        payload = {}
        if announce is not None:
            payload[b"announce"] = announce
        payload[b"info"] = info
        path.write_bytes(benc(payload))
        return path

    def valid_info(
        self,
        name: bytes = b"Film.Valide.2024",
        length: int = 1000,
        private: bool = False,
    ) -> dict:
        info = {
            b"name": name,
            b"piece length": 262144,
            b"pieces": b"\0" * 20,
            b"length": length,
        }
        if private:
            info[b"private"] = 1
        return info


class VisibilityTests(unittest.TestCase):
    def test_normalize_accepts_french_aliases(self) -> None:
        self.assertEqual(core.normalize_visibility("all"), "all")
        self.assertEqual(core.normalize_visibility("tous"), "all")
        self.assertEqual(core.normalize_visibility("privé"), "private")
        self.assertEqual(core.normalize_visibility("privés"), "private")
        self.assertEqual(core.normalize_visibility("publics"), "public")

    def test_normalize_rejects_unknown(self) -> None:
        with self.assertRaises(ValueError):
            core.normalize_visibility("autre")

    def test_matches_visibility(self) -> None:
        private = core.TorrentMeta(Path("p.torrent"), "p", "a", 1, 1, True, None)
        public = core.TorrentMeta(
            Path("u.torrent"), "u", "b", 1, 1, False, "https://tracker.veldra.cc"
        )
        trackerless = core.TorrentMeta(Path("s.torrent"), "s", "c", 1, 1, False, None)

        self.assertTrue(core.matches_visibility(private, "private"))
        self.assertFalse(core.matches_visibility(public, "private"))
        self.assertTrue(core.matches_visibility(public, "public"))
        # Un torrent sans annonceur n'est pas privé : il passe le filtre public.
        self.assertTrue(core.matches_visibility(trackerless, "public"))
        self.assertTrue(core.matches_visibility(trackerless, "all"))


class ReadTorrentTests(TorrentFixtureMixin, unittest.TestCase):
    def test_valid_private_torrent(self) -> None:
        path = self.write_torrent("prive.torrent", self.valid_info(private=True))
        meta = core.read_torrent(path)

        self.assertTrue(meta.private)
        self.assertFalse(meta.is_public)
        self.assertEqual(meta.kind, "privé")
        self.assertEqual(meta.size, 1000)
        self.assertEqual(meta.file_count, 1)
        self.assertEqual(meta.piece_length, 262144)
        self.assertEqual(meta.piece_count, 1)
        self.assertEqual(meta.info_hash, core.hashlib.sha1(benc(self.valid_info(private=True))).hexdigest())

    def test_valid_public_torrent_and_announce_dedup(self) -> None:
        info = self.valid_info(name=b"Film.Public.2024")
        path = self.folder / "public.torrent"
        path.write_bytes(
            benc(
                {
                    b"announce": b"https://tracker.veldra.cc/announce",
                    b"announce-list": [
                        [b"https://tracker.veldra.cc/announce"],
                        [b"udp://tracker.veldra.cc:80/announce"],
                    ],
                    b"info": info,
                }
            )
        )
        meta = core.read_torrent(path)

        self.assertFalse(meta.private)
        self.assertTrue(meta.is_public)
        self.assertEqual(meta.announce_urls, ["https://tracker.veldra.cc/announce"])

    def test_trackerless_torrent(self) -> None:
        path = self.write_torrent(
            "sans-tracker.torrent", self.valid_info(name=b"Sans.Tracker"), announce=None
        )
        meta = core.read_torrent(path)

        self.assertFalse(meta.private)
        self.assertFalse(meta.is_public)
        self.assertEqual(meta.kind, "sans tracker")

    def test_empty_file_is_invalid(self) -> None:
        path = self.folder / "vide.torrent"
        path.write_bytes(b"")
        with self.assertRaises(core.BencodeError) as ctx:
            core.read_torrent(path)
        self.assertIn("vide", str(ctx.exception))

    def test_missing_info_is_invalid(self) -> None:
        path = self.folder / "sans-info.torrent"
        path.write_bytes(benc({b"announce": b"https://tracker.veldra.cc/announce"}))
        with self.assertRaises(core.BencodeError):
            core.read_torrent(path)

    def test_unsorted_dict_is_invalid(self) -> None:
        # « name » avant « length » : le décodeur strict doit refuser.
        path = self.folder / "non-trie.torrent"
        path.write_bytes(
            b"d4:infod4:name3:foo6:lengthi1e12:piece lengthi1e6:pieces20:"
            + b"\0" * 20
            + b"ee"
        )
        with self.assertRaises(core.BencodeError) as ctx:
            core.read_torrent(path)
        self.assertIn("triées", str(ctx.exception))

    def test_trailing_data_is_invalid(self) -> None:
        path = self.folder / "superflu.torrent"
        path.write_bytes(benc({b"info": self.valid_info()}) + b"x")
        with self.assertRaises(core.BencodeError) as ctx:
            core.read_torrent(path)
        self.assertIn("superflues", str(ctx.exception))

    def test_missing_pieces_is_invalid(self) -> None:
        info = self.valid_info()
        del info[b"pieces"]
        path = self.write_torrent("sans-pieces.torrent", info)
        with self.assertRaises(core.BencodeError) as ctx:
            core.read_torrent(path)
        self.assertIn("empreintes", str(ctx.exception))

    def test_empty_pieces_is_invalid(self) -> None:
        info = self.valid_info()
        info[b"pieces"] = b""
        path = self.write_torrent("pieces-vides.torrent", info)
        with self.assertRaises(core.BencodeError):
            core.read_torrent(path)

    def test_pieces_not_multiple_of_20_is_invalid(self) -> None:
        info = self.valid_info()
        info[b"pieces"] = b"x" * 10
        path = self.write_torrent("pieces-cassees.torrent", info)
        with self.assertRaises(core.BencodeError) as ctx:
            core.read_torrent(path)
        self.assertIn("multiple de 20", str(ctx.exception))

    def test_pieces_count_mismatch_is_invalid(self) -> None:
        info = self.valid_info(length=1000)
        info[b"piece length"] = 100
        path = self.write_torrent("pieces-incoherentes.torrent", info)
        with self.assertRaises(core.BencodeError) as ctx:
            core.read_torrent(path)
        self.assertIn("ne correspond pas", str(ctx.exception))

    def test_invalid_piece_length_is_invalid(self) -> None:
        info = self.valid_info()
        info[b"piece length"] = 0
        path = self.write_torrent("piece-length-zero.torrent", info)
        with self.assertRaises(core.BencodeError):
            core.read_torrent(path)

    def test_negative_length_is_invalid(self) -> None:
        info = self.valid_info()
        info[b"length"] = -1
        path = self.write_torrent("taille-negative.torrent", info)
        with self.assertRaises(core.BencodeError):
            core.read_torrent(path)

    def test_path_traversal_is_invalid(self) -> None:
        info = {
            b"name": b"Dossier",
            b"piece length": 262144,
            b"pieces": b"\0" * 20,
            b"files": [{b"length": 1, b"path": [b"..", b"evil.bin"]}],
        }
        path = self.write_torrent("traversee.torrent", info)
        with self.assertRaises(core.BencodeError):
            core.read_torrent(path)

    def test_invalid_utf8_name_is_invalid(self) -> None:
        info = self.valid_info(name=b"\xff")
        path = self.write_torrent("nom-invalide.torrent", info)
        with self.assertRaises(core.BencodeError) as ctx:
            core.read_torrent(path)
        self.assertIn("UTF-8", str(ctx.exception))


class BuildPreviewTests(TorrentFixtureMixin, unittest.TestCase):
    def test_invalid_format_is_flagged(self) -> None:
        path = self.folder / "vide.torrent"
        path.write_bytes(b"")
        item = core.build_preview(
            core.Config(),
            path,
            Path("vide.torrent"),
            {},
            None,
            core.Catalog.offline_catalog(),
        )
        self.assertTrue(item.invalid_format)
        self.assertIn("format torrent invalide", item.error or "")
        self.assertIsNone(item.meta)

    def test_valid_format_is_resolved(self) -> None:
        path = self.write_torrent("valide.torrent", self.valid_info())
        item = core.build_preview(
            core.Config(),
            path,
            Path("valide.torrent"),
            {},
            None,
            core.Catalog.offline_catalog(),
        )
        self.assertFalse(item.invalid_format)
        self.assertIsNotNone(item.meta)
        self.assertEqual(item.title, "Film.Valide.2024")
        self.assertEqual(item.category_slug, "autres")


class ConfigTests(unittest.TestCase):
    def test_visibility_from_config_and_env(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            config_path = Path(tmp) / "config.json"
            config_path.write_text('{"visibility": "privés"}', encoding="utf-8")

            with patch.dict(os.environ, {"VELDRA_VISIBILITY": ""}):
                self.assertEqual(core.load_config(config_path).visibility, "private")

            with patch.dict(os.environ, {"VELDRA_VISIBILITY": "public"}):
                self.assertEqual(core.load_config(config_path).visibility, "public")


class CliTests(TorrentFixtureMixin, unittest.TestCase):
    def run_cli(self, *args: str) -> tuple[int, str, str]:
        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            code = core.main(list(args))
        return code, stdout.getvalue(), stderr.getvalue()

    def base_args(self) -> list[str]:
        return [
            "--demo",
            "--dir",
            str(self.folder),
            "--config",
            str(self.folder / "config.json"),
            "--state",
            str(self.folder / "state.json"),
            "--report",
            str(self.folder / "report.csv"),
        ]

    def seed_three_torrents(self) -> None:
        self.write_torrent("prive.torrent", self.valid_info(private=True))
        self.write_torrent("public.torrent", self.valid_info(name=b"Film.Public"))
        self.write_torrent(
            "sans-tracker.torrent",
            self.valid_info(name=b"Film.SansTracker"),
            announce=None,
        )

    def read_report(self) -> list[dict[str, str]]:
        with (self.folder / "report.csv").open(encoding="utf-8", newline="") as handle:
            return list(csv.DictReader(handle))

    def test_demo_never_uses_network(self) -> None:
        self.write_torrent("prive.torrent", self.valid_info(private=True))
        with patch.object(core._OPENER, "open", side_effect=AssertionError("réseau interdit")):
            code, output, _ = self.run_cli(*self.base_args())
        self.assertEqual(code, 0)
        self.assertIn("SIMULATION", output)
        self.assertIn("aucun envoi", output.lower())

    def test_private_filter(self) -> None:
        self.seed_three_torrents()
        code, output, _ = self.run_cli(*self.base_args(), "--visibility", "private")
        self.assertEqual(code, 0)
        self.assertIn("filtrés (public/privé)    : 2", output)
        statuses = {row["file"]: row["status"] for row in self.read_report()}
        self.assertEqual(statuses[str(self.folder / "prive.torrent")], "dry-run")
        self.assertEqual(statuses[str(self.folder / "public.torrent")], "filtered")
        self.assertEqual(statuses[str(self.folder / "sans-tracker.torrent")], "filtered")

    def test_public_filter_includes_trackerless(self) -> None:
        self.seed_three_torrents()
        code, output, _ = self.run_cli(*self.base_args(), "--public-only")
        self.assertEqual(code, 0)
        self.assertIn("filtrés (public/privé)    : 1", output)
        statuses = {row["file"]: row["status"] for row in self.read_report()}
        self.assertEqual(statuses[str(self.folder / "prive.torrent")], "filtered")
        self.assertEqual(statuses[str(self.folder / "public.torrent")], "dry-run")
        self.assertEqual(statuses[str(self.folder / "sans-tracker.torrent")], "dry-run")

    def test_all_filter(self) -> None:
        self.seed_three_torrents()
        code, output, _ = self.run_cli(*self.base_args(), "--visibility", "all")
        self.assertEqual(code, 0)
        self.assertIn("filtrés (public/privé)    : 0", output)
        self.assertEqual([row["status"] for row in self.read_report()], ["dry-run"] * 3)

    def test_invalid_file_fails_the_run_and_is_reported(self) -> None:
        self.write_torrent("prive.torrent", self.valid_info(private=True))
        (self.folder / "vide.torrent").write_bytes(b"")
        code, output, _ = self.run_cli(*self.base_args())
        self.assertEqual(code, 1)
        self.assertIn("format torrent invalide", output)
        statuses = {row["file"]: row["status"] for row in self.read_report()}
        self.assertEqual(statuses[str(self.folder / "vide.torrent")], "invalid")
        self.assertEqual(statuses[str(self.folder / "prive.torrent")], "dry-run")

    def test_visibility_and_shortcut_are_mutually_exclusive(self) -> None:
        with self.assertRaises(SystemExit):
            self.run_cli(*self.base_args(), "--visibility", "private", "--public-only")

    def test_classic_gui_receives_folder_limit_and_visibility(self) -> None:
        with patch("veldra_upload_gui.launch_gui") as launched:
            code, _, _ = self.run_cli(
                "--gui", "--classique", "--dir", str(self.folder), "--limit", "5", "--private-only"
            )
        self.assertEqual(code, 0)
        launched.assert_called_once_with(
            initial_dir=self.folder,
            limit=5,
            visibility="private",
        )

    def test_gui_opens_desktop_or_falls_back_to_classic(self) -> None:
        import types

        desktop = types.ModuleType("veldra_desktop")
        desktop.launch_desktop = lambda folder, visibility=None: 0  # type: ignore[attr-defined]
        with patch.dict(sys.modules, {"veldra_desktop": desktop}), patch("veldra_upload_gui.launch_gui") as classic:
            code, _, _ = self.run_cli("--gui", "--dir", str(self.folder))
        self.assertEqual(code, 0)
        classic.assert_not_called()

        # Sans PySide6 : retour à la fenêtre classique.
        with patch.dict(sys.modules, {"veldra_desktop": None}), patch("veldra_upload_gui.launch_gui") as classic:
            code, _, _ = self.run_cli("--gui", "--dir", str(self.folder))
        self.assertEqual(code, 0)
        classic.assert_called_once()


if __name__ == "__main__":
    unittest.main()

class AutoPackTests(TorrentFixtureMixin, unittest.TestCase):
    def test_integral_resolution_with_one_name_without_resolution(self):
        files = [f"Season 01/Dragon.Ball.E{i:03d}.MULTi.BDRip.REMASTERED.1080p.x264.DTS-LILAS.mkv" for i in range(1, 153)]
        files.append("Season 01/Dragon.Ball.E153.MULTi.BDRip.mkv")
        meta = self.make_pack(files, "Dragon Ball")
        self.assertEqual(core.pack_attribute_hints(meta, meta.name)["resolution"], "1080p")
        self.assertEqual(core.infer_series_pack(meta, meta.name, {1: 31, 2: 50, 3: 72}, series_ended=True), "Série complète")
        self.assertNotEqual(core.infer_series_pack(meta, meta.name, {1: 31, 2: 50, 3: 72}, series_ended=False), "Série complète")
        item = core.PreviewItem(meta.path, meta=meta, title="Dragon Ball", category_slug="series", attribute_labels=["Découpage : Série complète (auto, pack)"])
        self.assertEqual(core.suggest_veldra_title(item), "Dragon.Ball.INTEGRALE.MULTi.1080p.BDRip.REMASTERED.DTS.x264-LILAS")

    def test_group_and_audio_independent_of_typo_in_resolution(self):
        files = [f"Season 01/Dragon.Ball.E{i:03d}.MULTI.BDRip.REMASTERED.{('E' if i > 20 else '')}1080p.x264.DTS-LILAS.mkv" for i in range(1, 154)]
        meta = self.make_pack(files, "Dragon Ball")
        item = core.PreviewItem(meta.path, meta=meta, title="Dragon Ball", category_slug="series", attribute_labels=["Découpage : Série complète (manuel)", "Résolution : 1080p (auto, NFO)"])
        self.assertEqual(core.suggest_veldra_title(item), "Dragon.Ball.INTEGRALE.MULTi.1080p.BDRip.REMASTERED.DTS.x264-LILAS")

    def make_pack(self, names, title="Malcolm.Life's.Still.Unfair.S01.MULTi.1080p.WEB.H264"):
        info = self.valid_info(name=title.encode(), private=True)
        del info[b"length"]
        info[b"files"] = [{b"path": [part.encode() for part in name.split("/")], b"length": 100} for name in names]
        return core.read_torrent(self.write_torrent("pack.torrent", info))

    def test_four_episode_pack_with_and_without_tmdb(self):
        meta = self.make_pack([f"Malcolm.S01E{i:02d}.mkv" for i in range(1, 5)])
        self.assertEqual(core.pack_seasons(meta), {1})
        self.assertEqual(core.infer_series_pack(meta, meta.name), "Pack en cours")
        self.assertEqual(core.infer_series_pack(meta, meta.name, {1: 4}), "Saison complète")
        self.assertEqual(core.infer_series_pack(meta, meta.name, {1: 8}), "Pack en cours")

    def test_thirteen_episode_season_requires_confirmation(self):
        meta = self.make_pack([f"Test.S01E{i:02d}.mkv" for i in range(1, 14)], "Test.S01")
        self.assertEqual(core.infer_series_pack(meta, meta.name, {1: 13}), "Saison complète")
        self.assertEqual(core.infer_series_pack(meta, meta.name, {1: 14}), "Pack en cours")
        self.assertEqual(core.infer_series_pack(meta, "Test.S01.COMPLETE"), "Saison complète")

    def test_integral_excludes_individual_seasons_and_episodes(self):
        whole = self.make_pack(["S01/S01E01.mkv", "S02/S02E01.mkv"], "Test")
        season = self.make_pack(["S01E01.mkv", "S01E02.mkv"], "Test.S01")
        single = self.make_pack(["S01E01.mkv"], "Test.S01E01")
        self.assertTrue(core.is_integral_candidate(whole, "Test"))
        self.assertFalse(core.is_integral_candidate(season, "Test"))
        self.assertFalse(core.is_integral_candidate(single, "Test", True))
        self.assertTrue(core.is_integral_candidate(season, "exports", True))

    def test_parent_season_and_episode_only(self):
        meta = self.make_pack(["Episode 1.mkv", "Episode 2.mkv", "sample.mkv"])
        self.assertEqual(core.pack_episode_map(meta), {1: {1, 2}})
        self.assertEqual(core.infer_series_pack(meta, meta.name, {1: 2}), "Saison complète")

    def test_auto_keeps_manual_override(self):
        meta = self.make_pack(["S01E01.mkv", "S01E02.mkv"])
        names = ["Épisode", "Saison complète", "Plusieurs saisons", "Série complète", "Pack en cours"]
        group = core.AttributeGroup(id=1, slug="decoupage", name="Découpage", required=True,
                                    values={i: (core._slug(n), n) for i,n in enumerate(names,1)})
        catalog = core.Catalog(categories={1: core.Category(1,"series","Séries",groups=[group])}, has_attribute_info=True)
        args = (core.Config(), None, meta.name, 1, catalog, meta)
        self.assertEqual(core.resolve_attributes(*args)[0], [5])
        self.assertEqual(core.resolve_attributes(*args, season_counts={1: 2})[0], [2])
        self.assertEqual(core.resolve_attributes(*args, pack_kind="Série complète", season_counts={1: 2})[0], [4])
        manual = (core.Config(), {"attributes": "decoupage:Série complète"}, meta.name, 1, catalog, meta)
        self.assertEqual(core.resolve_attributes(*manual, season_counts={1: 2})[0], [4])

    def test_multiple_seasons_and_explicit_integrale(self):
        meta = self.make_pack(["S01/S01E01.mkv","S02/S02E01.mkv"], "Test")
        self.assertEqual(core.infer_series_pack(meta, meta.name), "Plusieurs saisons")
        self.assertEqual(core.infer_series_pack(meta, "Test.Integrale"), "Série complète")


class SuggestedTitleTests(unittest.TestCase):
    def test_published_title_keeps_declared_release_tags(self):
        item = core.PreviewItem(Path("aquaman.torrent"), category_slug="films", title=(
            "AQUAMAN.2018.IMAX.2160P.CUSTOM.VF2.MULTi.BLURAY.REMUX.HEVC."
            "HDR10.DV.THD.ATMOS.DTS-HD.MA.AC3-KENOBi3838.mkv.torrent"
        ), attribute_labels=["Source : BluRay (auto, nom)"])
        self.assertEqual(core.suggest_veldra_title(item),
            "AQUAMAN.2018.IMAX.CUSTOM.VF2.MULTi.2160p.BluRay.REMUX.HDR10.DV."
            "THD.ATMOS.DTS-HD.MA.AC3.HEVC-KENOBi3838")

    def test_fallback_source_ignores_analysis_label_suffix(self):
        item = core.PreviewItem(Path("film.torrent"), category_slug="films",
            title="Film.2018.1080p", attribute_labels=["Source : BluRay (auto, nom)"])
        self.assertEqual(core.suggest_veldra_title(item), "Film.2018.1080p.BluRay")

    def test_short_folder_with_video_release(self):
        meta = core.TorrentMeta(Path("Anaconda (2025).torrent"), "Anaconda (2025)", "hash", 100, 1, True, None,
            files=[(("Anaconda.2025.MULTi.TRUEFRENCH.2160p.HDR.DV.WEB-DL.H265-Slay3R.mkv",), 100)],
            multi_file=True)
        catalog = core.Catalog()
        catalog.add(core.Category(1,"films","Films"))
        catalog.add(core.Category(2,"autres","Autres"))
        self.assertEqual(core.resolve_category_id(core.Config(), None, None, meta.name, catalog, meta), 1)
        item = core.PreviewItem(meta.path, meta=meta, title=meta.name, category_slug="films")
        self.assertEqual(core.suggest_veldra_title(item), "Anaconda.2025.MULTi.VFF.2160p.WEB-DL.HDR.DV.H265-Slay3R")
