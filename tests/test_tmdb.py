#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Tests des fiches TMDB (aucun accès réseau)."""

from __future__ import annotations

import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import veldra_tmdb as tmdb  # noqa: E402
import veldra_upload as core  # noqa: E402
from test_veldra_upload import TorrentFixtureMixin  # noqa: E402


class ParseTests(unittest.TestCase):
    def test_movie(self) -> None:
        parsed = tmdb.parse_release_name("Avatar.2009.MULTi.1080p.BluRay.x264-GROUPE.mkv")
        self.assertEqual((parsed.query, parsed.year, parsed.kind), ("Avatar", 2009, "movie"))

    def test_series(self) -> None:
        parsed = tmdb.parse_release_name("The.Office.S03E07.FRENCH.720p.WEB.x264")
        self.assertEqual((parsed.query, parsed.kind, parsed.season, parsed.episode), ("The Office", "tv", 3, 7))

    def test_year_as_title(self) -> None:
        parsed = tmdb.parse_release_name("1917.2019.1080p.WEB-DL")
        self.assertEqual((parsed.query, parsed.year), ("1917", 2019))

    def test_category_filter(self) -> None:
        self.assertTrue(tmdb.category_wants_tmdb("films"))
        self.assertTrue(tmdb.category_wants_tmdb("series"))
        self.assertFalse(tmdb.category_wants_tmdb("musique"))


class KeyTests(unittest.TestCase):
    def test_saved_key_is_private(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"VELDRA_TMDB_KEY": ""}):
            base = Path(tmp)
            stored = {}
            def save(name, values):
                stored.clear()
                stored.update(values)
            with patch.object(tmdb.profiles, "save", side_effect=save), patch.object(tmdb.profiles, "load", side_effect=lambda name: stored.copy()), patch.object(tmdb.profiles, "profile_path", return_value=base / "tmdb.dpapi"):
                legacy = tmdb.key_file(base)
                legacy.write_text("abc123", encoding="utf8")
                self.assertEqual(tmdb.load_key(base), "abc123")
                self.assertFalse(legacy.exists())
                self.assertTrue(tmdb.has_saved_key(base))
                tmdb.forget_key(base)
                self.assertEqual(tmdb.load_key(base), "")

    def test_no_plaintext_fallback(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(tmdb.profiles, "save", side_effect=OSError):
            with self.assertRaises(OSError):
                tmdb.save_key(Path(tmp), "abc123")
            self.assertFalse(tmdb.key_file(Path(tmp)).exists())

    def test_empty_key_is_refused(self) -> None:
        with self.assertRaises(tmdb.TmdbError):
            tmdb.TmdbClient("")


FAKE = {
    "/search/movie": {"results": [{"id": 19995, "title": "Avatar", "release_date": "2009-12-15"}]},
    "/movie/19995": {
        "id": 19995, "title": "Avatar", "original_title": "Avatar", "release_date": "2009-12-15",
        "overview": "Malgré sa paralysie, Jake Sully est recruté pour une mission sur Pandora.",
        "genres": [{"name": "Science-Fiction"}], "vote_average": 7.6, "imdb_id": "tt0499549",
        "poster_path": "/affiche.jpg", "external_ids": {},
    },
}


class ApplyTests(TorrentFixtureMixin, unittest.TestCase):
    def item(self, name: bytes = b"Avatar.2009.1080p.BluRay.x264.mkv") -> core.PreviewItem:
        path = self.write_torrent("a.torrent", self.valid_info(name=name))
        config = core.Config()
        catalog = core.Catalog.offline_catalog()
        item = core.build_preview(config, path, Path("a.torrent"), {}, "films", catalog)
        self.assertIsNone(item.error)
        return item

    def test_fills_ids_and_description(self) -> None:
        item = self.item()
        client = tmdb.TmdbClient("cle-de-test")
        calls: list[str] = []

        def fake_get(path, params):
            calls.append(path)
            return FAKE.get(path, {"results": []})

        with patch.object(client, "_get", fake_get):
            core.apply_tmdb(item, core.Config(), client)
            core.apply_tmdb(self.item(), core.Config(), client)  # même titre : cache
        self.assertEqual(item.extra["tmdb_id"], 19995)
        self.assertEqual(item.extra["imdb_id"], "tt0499549")
        self.assertIn("Jake Sully", item.description)
        self.assertIn("Avatar (2009)", item.tmdb_note)
        self.assertEqual(calls.count("/search/movie"), 1)

    def test_exact_series_match(self):
        client = tmdb.TmdbClient("cle-de-test")
        results = {"results": [
            {"id": 12971, "name": "Dragon Ball Z", "first_air_date": "1989-04-26"},
            {"id": 12609, "name": "Dragon Ball", "first_air_date": "1986-02-26"},
        ]}
        with patch.object(client, "_get", return_value=results), patch.object(client, "details") as details:
            client.search(tmdb.ParsedName("Dragon Ball", 1986, "tv"))
            details.assert_called_once_with("tv", 12609)

    def test_user_description_is_kept(self) -> None:
        item = self.item()
        item.description = "Description écrite par l'uploader, à garder."
        client = tmdb.TmdbClient("cle-de-test")
        with patch.object(client, "_get", lambda p, q: FAKE.get(p, {"results": []})):
            core.apply_tmdb(item, core.Config(), client)
        self.assertEqual(item.description, "Description écrite par l'uploader, à garder.")
        self.assertEqual(item.extra["tmdb_id"], 19995)

    def test_no_match_keeps_item_sendable(self) -> None:
        item = self.item(b"Inconnu.Total.2024.1080p.mkv")
        client = tmdb.TmdbClient("cle-de-test")
        with patch.object(client, "_get", lambda p, q: {"results": []}):
            core.apply_tmdb(item, core.Config(), client)
        self.assertIsNone(item.error)
        self.assertIn("aucune fiche", item.tmdb_note)

    def test_poster_url_is_restricted(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, self.assertRaises(tmdb.TmdbError):
            tmdb.download_poster("https://ailleurs.veldra.cc/x.jpg", Path(tmp) / "x.jpg")


if __name__ == "__main__":
    unittest.main()


class SiteModeTests(TorrentFixtureMixin, unittest.TestCase):
    def test_site_mode_sends_lookup_and_falls_back(self) -> None:
        import json as _json

        path = self.write_torrent("a.torrent", self.valid_info(name=b"Matrix.1999.1080p.mkv"))
        config = core.Config()
        config.tmdb_mode = "site"
        config.delay_seconds = 0
        item = core.build_preview(config, path, Path("a.torrent"), {}, "films", core.Catalog.offline_catalog())
        core.apply_site_tmdb(item, config)
        self.assertEqual(item.description, "")
        self.assertTrue(item.extra["tmdb_lookup"])
        self.assertEqual(item.extra["tmdb_type"], "movie")

        bodies: list[str] = []
        answers = [
            (422, {"error": "champs_invalides", "fields": {"description": ["vide"]}, "tmdb": {"status": "not_found"}}),
            (201, {"id": 9, "status": "active", "warnings": []}),
        ]

        def fake(method, url, token, timeout, *, body=None, content_type=None):
            bodies.append(body.decode("utf-8", "replace"))
            status, payload = answers.pop(0)
            return status, _json.dumps(payload).encode()

        with tempfile.TemporaryDirectory() as tmp, patch.object(core, "_request", fake), \
                patch.object(core.time, "sleep", lambda *_: None):
            state = {"version": 1, "uploads": {}}
            result = core.send_item(config, item, state["uploads"], state, Path(tmp) / "state.json")
        self.assertEqual(result.counter, "sent")
        self.assertIn('name="tmdb_lookup"', bodies[0])
        self.assertNotIn('name="tmdb_lookup"', bodies[1])
        self.assertIn("Publication importée automatiquement", bodies[1])
        self.assertIn("aucune fiche", result.label)

    def test_applied_summary(self) -> None:
        text = core._tmdb_summary({"status": "applied", "title": "Matrix", "year": 1999, "images": 2})
        self.assertEqual(text, " — TMDB : Matrix (1999), 2 image(s)")
