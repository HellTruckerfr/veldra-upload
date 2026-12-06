#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Tests de la version 1.8 : attributs automatiques, création de .torrent,
préférences et secrets."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import veldra_attrs as attrs  # noqa: E402
import veldra_create as create  # noqa: E402
import veldra_prefs as prefs  # noqa: E402
import veldra_seed as seed  # noqa: E402
import veldra_upload as core  # noqa: E402


def group(gid, slug, values, multiple=False, required=False):
    return core.AttributeGroup(
        id=gid, slug=slug, name=slug.capitalize(), required=required, multiple=multiple,
        values={vid: (core._slug(name), name) for vid, name in values.items()},
    )


GROUPS = [
    group(1, "qualite", {11: "2160p", 12: "1080p", 13: "720p"}, required=True),
    group(2, "source", {21: "WEB-DL", 22: "WEBRip", 23: "WEB (non précisé)", 24: "BluRay"}),
    group(3, "codec", {31: "x264", 32: "x265"}),
    group(4, "langue", {41: "MULTI", 42: "VFF", 43: "VOSTFR"}, multiple=True),
]


class FeatureTests(unittest.TestCase):
    def test_nfo_resolution_from_video_dimensions(self):
        self.assertIn("480p", attrs.features_from_nfo("Vidéo : AVC · 720 × 480 · 23.976 FPS\nAudio 1 : fra · AAC"))
        self.assertIn("576p", attrs.features_from_nfo("Video\nFormat : AVC\nWidth : 720 pixels\nHeight : 576 pixels\nScan type : Progressive\nAudio\nFormat : AAC"))
        self.assertIn("1080p", attrs.features_from_nfo("Video\nWidth : 1 920 pixels\nHeight : 1 080 pixels\nScan type : Progressive"))
        self.assertNotIn("480p", attrs.features_from_nfo("Audio : 720 × 480\nImage\nWidth : 720\nHeight : 480"))

    def test_mediainfo_real_catalog_and_no_subtitles(self):
        groups = [group(11, "codec-video", {101: "x264 / H.264"}),
                  group(12, "codec-audio", {102: "AC3 / DD", 103: "AAC"}, multiple=True),
                  group(13, "dynamique", {104: "SDR", 105: "HDR10"}, multiple=True),
                  group(14, "langue-audio", {106: "VFF (France)"}, multiple=True),
                  group(15, "sous-titres", {107: "Français", 108: "Aucun"}, multiple=True)]
        features = attrs.features_from_mediainfo_json({"media": {"track": [
            {"@type": "Video", "Format": "AVC", "Height": "1080", "BitDepth": "8"},
            {"@type": "Audio", "Format": "AC-3", "Language": "fr"},
            {"@type": "Audio", "Format": "AAC", "Language": "fr"},
        ]}})
        detection = attrs.match_groups(groups, [("MediaInfo", features), ("nom", ["french", "hdr", "vostfr"])])
        self.assertEqual(detection.by_group, {11: [101], 12: [102, 103], 13: [104], 14: [106], 15: [108]})
        catalog = core.Catalog(has_attribute_info=True)
        catalog.add(core.Category(1, "films", "Films", groups=groups))
        ids, _ = core.resolve_attributes(core.Config(), None, "Film", 1, catalog, auto=detection)
        self.assertEqual(set(ids), {101, 102, 103, 104, 106, 108})

    def test_mediainfo_subtitles_and_hdr10plus_are_separate(self):
        groups = [group(1, "langue-audio", {11: "VO", 12: "VFF (France)", 13: "VOSTFR"}, multiple=True),
                  group(2, "sous-titres", {21: "Français", 22: "Aucun", 23: "Forcés"}, multiple=True),
                  group(3, "dynamique", {31: "HDR10", 32: "HDR10+", 33: "SDR"}, multiple=True)]
        features = attrs.features_from_mediainfo_json({"media": {"track": [
            {"@type": "Video", "Format": "HEVC", "HDR_Format": "HDR10+"},
            {"@type": "Audio", "Format": "AC-3", "Language": "en"},
            {"@type": "Text", "Language": "fr", "Forced": "Yes"},
        ]}})
        detection = attrs.match_groups(groups, [("MediaInfo", features)])
        self.assertEqual(set(detection.by_group[2]), {21, 23})
        self.assertEqual(detection.by_group[3], [32])
        self.assertNotIn(12, detection.by_group[1])

    def test_release_name(self) -> None:
        found = attrs.features_from_text("Un.Film.2025.MULTi.TRUEFRENCH.1080p.WEB-DL.x265-GRP")
        for expected in ("1080p", "webdl", "x265", "multi", "truefrench"):
            self.assertIn(expected, found)
        self.assertNotIn("web", found)  # WEB-DL est plus précis

    def test_generic_web_goes_to_non_precise(self) -> None:
        detection = attrs.match_groups(GROUPS, [("nom", attrs.features_from_text("Film.2024.1080p.WEB.H264"))])
        self.assertEqual(detection.by_group[2], [23])
        self.assertEqual(detection.by_group[3], [31])

    def test_match_groups(self) -> None:
        features = attrs.features_from_text("Film.2024.MULTi.VFF.2160p.WEBRip.HEVC")
        detection = attrs.match_groups(GROUPS, [("nom", features)])
        self.assertEqual(detection.by_group[1], [11])
        self.assertEqual(detection.by_group[2], [22])
        self.assertEqual(detection.by_group[3], [32])
        self.assertEqual(sorted(detection.by_group[4]), [41, 42])

    def test_mediainfo_wins_for_single_choice(self) -> None:
        detection = attrs.match_groups(GROUPS, [("MediaInfo", ["720p"]), ("nom", ["1080p"])])
        self.assertEqual(detection.by_group[1], [13])
        self.assertEqual(detection.sources[13], "MediaInfo")


class ResolveWithAutoTests(unittest.TestCase):
    def catalog(self) -> core.Catalog:
        catalog = core.Catalog(has_attribute_info=True)
        catalog.add(core.Category(id=1, slug="films", name="Films", groups=GROUPS))
        return catalog

    def test_auto_fills_required_group(self) -> None:
        detection = attrs.match_groups(GROUPS, [("nom", attrs.features_from_text("Film.1080p.WEB-DL"))])
        ids, labels = core.resolve_attributes(core.Config(), None, "Film", 1, self.catalog(), auto=detection)
        self.assertIn(12, ids)
        self.assertIn("Qualite : 1080p (auto, nom)", labels)

    def test_manual_choice_wins_over_auto(self) -> None:
        detection = attrs.match_groups(GROUPS, [("nom", ["1080p"])])
        ids, _ = core.resolve_attributes(
            core.Config(), {"attributes": "qualite:720p"}, "Film", 1, self.catalog(), auto=detection
        )
        self.assertIn(13, ids)
        self.assertNotIn(12, ids)


class CreateTests(unittest.TestCase):
    def test_cancel_creation_without_touching_media(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            media = root / "Film.mkv"
            media.write_bytes(b"a" * 200000)
            stop = [False]
            with self.assertRaisesRegex(create.CreateError, "annulée"):
                create.create_torrent(media, root, "", piece_length=65536,
                                      progress=lambda *_: stop.__setitem__(0, True), cancelled=lambda: stop[0])
            self.assertEqual(media.stat().st_size, 200000)
            self.assertFalse((root / "Film.mkv.torrent").exists())
            self.assertFalse((root / "Film.mkv.torrent.tmp").exists())

    def test_created_torrent_is_valid_and_seeds(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            content = root / "donnees" / "Mon.Contenu"
            (content / "sous").mkdir(parents=True)
            (content / "A.mkv").write_bytes(os.urandom(300_000))
            (content / "sous" / "B.srt").write_bytes(os.urandom(5_000))
            (content / ".cache").write_bytes(b"ignore")
            created = create.create_torrent(
                content, root / "torrents", "https://tracker.veldra.cc/announce", private=True,
                piece_length=65536,
            )
            meta = core.read_torrent(created.path)
            self.assertTrue(meta.private)
            self.assertEqual(meta.file_count, 2)
            self.assertEqual(meta.root_name, "Mon.Contenu")
            note = seed.verify_local_data(meta, root / "donnees", "complet")
            self.assertIn("toutes les pièces", note)
            with self.assertRaises(create.CreateError):
                create.create_torrent(content, root / "torrents", "")  # existe déjà

    def test_single_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "Film.mkv").write_bytes(os.urandom(100_000))
            created = create.create_torrent(root / "Film.mkv", root / "out", "", private=False)
            meta = core.read_torrent(created.path)
            self.assertFalse(meta.private)
            self.assertEqual(seed.verify_local_data(meta, root, "complet")[:17], "données vérifiées")

    def test_auto_piece_length(self) -> None:
        self.assertEqual(create.auto_piece_length(10 * 1024 * 1024), 256 * 1024)
        self.assertEqual(create.auto_piece_length(50 * 1024 ** 3), 16 * 1024 * 1024)


class PrefsTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        env = {"APPDATA": tmp.name, "XDG_CONFIG_HOME": tmp.name}
        patcher = patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_preferences_round_trip(self) -> None:
        prefs.save_preferences({"folder": "/x", "auto_connect": True})
        self.assertEqual(prefs.load_preferences()["folder"], "/x")
        if os.name == "posix":
            self.assertEqual(prefs.preferences_path().stat().st_mode & 0o777, 0o600)

    def test_secret_round_trip_and_never_in_preferences(self) -> None:
        with patch.object(prefs, "_secret_tool", return_value=None):
            prefs.store_secret("api_token", "atlas_secret_de_test")
            self.assertEqual(prefs.load_secret("api_token"), "atlas_secret_de_test")
            self.assertNotIn("atlas_secret", prefs.preferences_path().read_text() if prefs.preferences_path().exists() else "")
            if sys.platform.startswith("win"):
                self.assertNotIn("atlas_secret", (prefs.config_dir() / "secrets.json").read_text())
            prefs.delete_secret("api_token")
            self.assertEqual(prefs.load_secret("api_token"), "")


if __name__ == "__main__":
    unittest.main()
