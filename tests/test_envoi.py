#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Tests de l'envoi réel, simulé sans réseau public.

Le serveur est remplacé soit par une fonction factice (`_request`), soit par un
petit serveur HTTP local lancé sur 127.0.0.1 pour les cas de délai dépassé et
de redirection.
"""

from __future__ import annotations

import csv
import http.server
import io
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import veldra_upload as core  # noqa: E402
from test_veldra_upload import TorrentFixtureMixin  # noqa: E402


# Format de /api/v1/categories retenu par le site (attributs dans `attributes`,
# valeurs dans `options`, `can_upload` par catégorie).
CATEGORIES_V2 = {
    "items": [
        {
            "id": 1,
            "slug": "films",
            "name": "Films",
            "parent": None,
            "is_adult": False,
            "can_upload": True,
            "attributes": [
                {
                    "id": 10,
                    "slug": "qualite",
                    "name": "Qualité",
                    "multiple": False,
                    "required": True,
                    "field": "attributes[qualite][]",
                    "options": [
                        {"id": 101, "slug": "1080p", "name": "1080p"},
                        {"id": 102, "slug": "2160p", "name": "2160p"},
                    ],
                },
                {
                    "id": 11,
                    "slug": "langue",
                    "name": "Langue",
                    "multiple": True,
                    "required": False,
                    "field": "attributes[langue][]",
                    "options": [
                        {"id": 111, "slug": "vf", "name": "VF"},
                        {"id": 112, "slug": "vostfr", "name": "VOSTFR"},
                    ],
                },
            ],
        },
        {"id": 8, "slug": "autres", "name": "Autres", "parent": None, "is_adult": False,
         "can_upload": True, "attributes": []},
        {"id": 9, "slug": "reservee", "name": "Réservée", "parent": None, "is_adult": False,
         "can_upload": False, "attributes": []},
    ]
}

# Format actuel du site (sans identifiant) : le client doit le signaler.
CATEGORIES_V1 = {"items": [{"slug": "films", "name": "Films", "parent": None, "is_adult": False}]}


MEMBER = {
    "username": "testeur",
    "role": {"name": "member", "label": "Membre"},
    "upload": {"allowed": True, "reason": None, "message": None, "available_at": None, "wait_seconds": None},
    "token_scopes": ["upload"],
}
NEWCOMER = {
    "username": "nouveau",
    "role": {"name": "newcomer", "label": "Nouveau membre"},
    "upload": {
        "allowed": False, "reason": "nouveau_membre",
        "message": "Votre compte est encore « Nouveau membre » : vous pourrez publier dans 1 j 23 h.",
        "available_at": "2026-12-04T20:15:00+01:00", "wait_seconds": 171000,
    },
    "token_scopes": ["upload"],
}


class FakeServer:
    """Remplace `_request` : catégories en GET, réponses programmées en POST."""

    def __init__(self, posts: list, categories: dict = CATEGORIES_V2) -> None:
        self.posts = list(posts)
        self.categories = categories
        self.account = MEMBER
        self.post_calls = 0

    def __call__(self, method, url, token, timeout, *, body=None, content_type=None):
        if method == "GET" and url.endswith("/api/v1/categories"):
            return 200, json.dumps(self.categories).encode()
        if method == "GET" and url.endswith("/api/v1/moi"):
            return 200, json.dumps(self.account).encode()
        if method == "GET" and "/api/v1/torrents/seed-status?ids=" in url:
            self.seeder_checks = getattr(self, "seeder_checks", 0) + 1
            ids = url.split("ids=", 1)[1].split(",")
            return 200, json.dumps({"items": {i: "seed" for i in ids}}).encode()
        if method == "GET" and "/api/v1/torrents/" in url:
            self.seeder_checks = getattr(self, "seeder_checks", 0) + 1
            return 200, json.dumps({"id": int(url.rsplit("/", 1)[1]), "seeders": 1}).encode()
        if method == "POST" and url.endswith("/api/v1/torrents"):
            self.post_calls += 1
            outcome = self.posts.pop(0)
            if isinstance(outcome, Exception):
                raise outcome
            status, payload = outcome
            return status, json.dumps(payload).encode()
        raise AssertionError(f"requête inattendue : {method} {url}")


class CliEnvoiTests(TorrentFixtureMixin, unittest.TestCase):
    def setUp(self) -> None:
        super().setUp()
        sleeper = patch.object(core.time, "sleep", lambda *_: None)
        sleeper.start()
        self.addCleanup(sleeper.stop)
        env = patch.dict(os.environ, {"VELDRA_API_TOKEN": "atlas_test", "VELDRA_BASE_URL": ""})
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("VELDRA_BASE_URL", None)
        (self.folder / "config.json").write_text(
            json.dumps({"base_url": "https://veldra.cc", "default_category": "autres", "require_seed_verification": False}),
            encoding="utf-8",
        )

    def run_cli(self, server: FakeServer, *args: str) -> tuple[int, str, str]:
        stdout, stderr = io.StringIO(), io.StringIO()
        with patch.object(core, "_request", server), redirect_stdout(stdout), redirect_stderr(stderr):
            code = core.main(list(args))
        return code, stdout.getvalue(), stderr.getvalue()

    def args(self, *extra: str) -> list[str]:
        return [
            "--dir", str(self.folder),
            "--config", str(self.folder / "config.json"),
            "--state", str(self.folder / "state.json"),
            "--report", str(self.folder / "report.csv"),
            *extra,
        ]

    def report(self) -> list[dict[str, str]]:
        with (self.folder / "report.csv").open(encoding="utf-8", newline="") as handle:
            return list(csv.DictReader(handle))

    def state(self) -> dict:
        return json.loads((self.folder / "state.json").read_text(encoding="utf-8"))

    # -- simulation par défaut et confirmation ------------------------------

    def test_default_is_simulation(self) -> None:
        self.write_torrent("a.torrent", self.valid_info())
        server = FakeServer([])
        code, output, _ = self.run_cli(server, *self.args())
        self.assertEqual(code, 0)
        self.assertEqual(server.post_calls, 0)
        self.assertIn("SIMULATION", output)
        self.assertEqual(self.report()[0]["status"], "dry-run")

    def test_send_requires_confirmation_without_tty(self) -> None:
        self.write_torrent("a.torrent", self.valid_info())
        server = FakeServer([])
        with patch.object(sys, "stdin", io.StringIO("oui\n")):
            code, _, err = self.run_cli(server, *self.args("--envoyer"))
        self.assertEqual(code, 3)
        self.assertEqual(server.post_calls, 0)
        self.assertIn("--oui", err)

    def test_send_with_interactive_no_cancels(self) -> None:
        self.write_torrent("a.torrent", self.valid_info())
        server = FakeServer([])
        fake_stdin = io.StringIO("non\n")
        fake_stdin.isatty = lambda: True  # type: ignore[method-assign]
        with patch.object(sys, "stdin", fake_stdin):
            code, output, _ = self.run_cli(server, *self.args("--envoyer"))
        self.assertEqual(code, 3)
        self.assertEqual(server.post_calls, 0)
        self.assertIn("Annulé", output)

    def test_send_with_yes_publishes_and_saves_state(self) -> None:
        self.write_torrent("a.torrent", self.valid_info())
        server = FakeServer([(201, {"id": 42, "status": "active", "warnings": []})])
        code, output, _ = self.run_cli(server, *self.args("--envoyer", "--oui"))
        self.assertEqual(code, 0, output)
        self.assertEqual(server.post_calls, 1)
        self.assertEqual(self.report()[0]["status"], "active")
        self.assertEqual(list(self.state()["uploads"].values())[0]["id"], 42)
        self.assertIn("Torrent 42 : en seed sur Veldra avec votre compte", output)

    def test_offline_and_send_are_incompatible(self) -> None:
        self.write_torrent("a.torrent", self.valid_info())
        code, _, _ = self.run_cli(FakeServer([]), *self.args("--offline", "--envoyer"))
        self.assertEqual(code, 2)

    # -- délais et erreurs serveur ------------------------------------------

    def test_timeout_does_not_crash_and_keeps_report(self) -> None:
        self.write_torrent("a.torrent", self.valid_info(name=b"Film.A"))
        self.write_torrent("b.torrent", self.valid_info(name=b"Film.B"))
        timeout = core.TransportError("délai dépassé (90s) en attendant la réponse", ambiguous=True)
        server = FakeServer([timeout] * 4 + [(201, {"id": 7, "status": "pending", "warnings": []})])
        code, output, _ = self.run_cli(server, *self.args("--envoyer", "--oui"))
        self.assertEqual(code, 1)
        rows = {Path(row["file"]).name: row for row in self.report()}
        self.assertEqual(rows["a.torrent"]["status"], "uncertain")
        self.assertIn("peut-être abouti", rows["a.torrent"]["message"])
        self.assertEqual(rows["b.torrent"]["status"], "pending")
        # L'envoi incertain est mémorisé : il ne sera pas renvoyé en aveugle.
        statuses = sorted(entry["status"] for entry in self.state()["uploads"].values())
        self.assertEqual(statuses, ["pending", "uncertain"])

    def test_duplicate_after_502_is_not_counted_as_duplicate(self) -> None:
        self.write_torrent("a.torrent", self.valid_info())
        server = FakeServer([(502, {"raw": "Bad Gateway"}), (409, {"error": "torrent_en_double"})])
        code, output, _ = self.run_cli(server, *self.args("--envoyer", "--oui"))
        self.assertEqual(code, 0)
        self.assertIn("doublons                  : 0", output)
        self.assertIn("probablement publiés      : 1", output)
        self.assertEqual(self.report()[0]["status"], "probable")

    def test_plain_duplicate_is_a_duplicate(self) -> None:
        self.write_torrent("a.torrent", self.valid_info())
        server = FakeServer([(409, {"error": "torrent_en_double"})])
        code, output, _ = self.run_cli(server, *self.args("--envoyer", "--oui"))
        self.assertEqual(code, 0)
        self.assertIn("doublons                  : 1", output)
        self.assertEqual(self.report()[0]["status"], "duplicate")

    def test_own_duplicate_counts_as_success(self) -> None:
        self.write_torrent("a.torrent", self.valid_info())
        server = FakeServer([(409, {"error": "torrent_en_double", "info_hash": "x",
                                    "existing": {"id": 5, "title": "t", "status": "active", "is_own": True}})])
        code, output, _ = self.run_cli(server, *self.args("--envoyer", "--oui"))
        self.assertEqual(code, 0)
        self.assertIn("mises en ligne immédiates : 1", output)
        self.assertIn("doublons                  : 0", output)
        self.assertEqual(self.report()[0]["status"], "active")
        self.assertEqual(list(self.state()["uploads"].values())[0]["id"], 5)

    def test_other_account_duplicate_is_a_duplicate(self) -> None:
        self.write_torrent("a.torrent", self.valid_info())
        server = FakeServer([(409, {"error": "torrent_en_double",
                                    "existing": {"id": 5, "status": "active", "is_own": False}})])
        code, output, _ = self.run_cli(server, *self.args("--envoyer", "--oui"))
        self.assertIn("doublons                  : 1", output)

    def test_publication_rate_limit_waits_retry_after(self) -> None:
        self.write_torrent("a.torrent", self.valid_info())
        waits: list = []
        server = FakeServer([
            (429, {"error": "trop_de_publications", "limit_per_minute": 10, "retry_after": 42}),
            (201, {"id": 3, "status": "active", "warnings": []}),
        ])
        with patch.object(core.time, "sleep", lambda s: waits.append(s)):
            code, output, _ = self.run_cli(server, *self.args("--envoyer", "--oui", "--delay", "0"))
        self.assertEqual(code, 0, output)
        self.assertIn(42, waits)
        # Une limite de débit suivie d'un doublon n'est pas une erreur serveur.
        self.assertEqual(self.report()[0]["status"], "active")

    def test_category_without_upload_right_is_skipped(self) -> None:
        self.write_torrent("a.torrent", self.valid_info())
        server = FakeServer([])
        code, output, _ = self.run_cli(server, *self.args("--category", "reservee", "--envoyer", "--oui"))
        self.assertEqual(server.post_calls, 0)
        self.assertIn("publication interdite dans la catégorie", output)

    def test_newcomer_is_blocked_before_sending(self) -> None:
        self.write_torrent("a.torrent", self.valid_info())
        server = FakeServer([])
        server.account = NEWCOMER
        code, _, err = self.run_cli(server, *self.args("--envoyer", "--oui"))
        self.assertEqual(code, 4)
        self.assertEqual(server.post_calls, 0)
        self.assertIn("vous êtes nouveau", err)
        self.assertIn("attendre encore 48 heures", err)

    def test_newcomer_only_warned_in_simulation(self) -> None:
        self.write_torrent("a.torrent", self.valid_info())
        server = FakeServer([])
        server.account = NEWCOMER
        code, output, _ = self.run_cli(server, *self.args())
        self.assertEqual(code, 0)
        self.assertIn("vous êtes nouveau", output)

    def test_token_without_upload_scope_is_blocked(self) -> None:
        self.write_torrent("a.torrent", self.valid_info())
        server = FakeServer([])
        server.account = {**MEMBER, "token_scopes": ["read"]}
        code, _, err = self.run_cli(server, *self.args("--envoyer", "--oui"))
        self.assertEqual(code, 4)
        self.assertIn("portée « upload »", err)

    def test_token_without_publication_right_is_blocked(self) -> None:
        self.write_torrent("a.torrent", self.valid_info())
        server = FakeServer([])
        server.account = {**MEMBER, "token_can_upload": False,
                          "role": {"name": "admin", "label": "Admin", "staff": True}}
        code, _, err = self.run_cli(server, *self.args("--envoyer", "--oui"))
        self.assertEqual(code, 4)
        self.assertIn("« Autoriser la publication »", err)

    def test_newcomer_refusal_stops_the_batch(self) -> None:
        self.write_torrent("a.torrent", self.valid_info(name=b"A"))
        self.write_torrent("b.torrent", self.valid_info(name=b"B"))
        server = FakeServer([(403, {"error": "nouveau_membre", "reason": "nouveau_membre",
                                    "message": "Pas encore.", "wait_seconds": 3600})])
        server.account = MEMBER  # compte autorisé au départ, refus lors de la publication
        code, _, err = self.run_cli(server, *self.args("--envoyer", "--oui"))
        self.assertEqual(server.post_calls, 1)
        self.assertIn("Lot arrêté", err)
        self.assertIn("attendre encore 1 heure", err)

    def test_format_wait(self) -> None:
        self.assertEqual(core.format_wait(171000), "48 heures")
        self.assertEqual(core.format_wait(3600), "1 heure")
        self.assertEqual(core.format_wait(600), "10 minutes")

    def test_scope_error_is_explained(self) -> None:
        self.write_torrent("a.torrent", self.valid_info())
        server = FakeServer([(403, {"error": "portee_insuffisante", "scope": "upload", "message": "Portée upload requise."})])
        code, output, _ = self.run_cli(server, *self.args("--envoyer", "--oui"))
        self.assertEqual(code, 1)
        self.assertIn("portée « upload »", output)

    # -- catégories et attributs --------------------------------------------

    def write_csv(self, rows: list[dict[str, str]]) -> Path:
        path = self.folder / "lot.csv"
        with path.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=["file", "category", "description", "attributes"])
            writer.writeheader()
            writer.writerows(rows)
        return path

    def test_required_attribute_missing_is_skipped(self) -> None:
        self.write_torrent("a.torrent", self.valid_info())
        csv_path = self.write_csv([{"file": "a.torrent", "category": "films", "description": "", "attributes": "vf"}])
        server = FakeServer([])
        code, output, _ = self.run_cli(server, *self.args("--csv", str(csv_path), "--envoyer", "--oui"))
        self.assertEqual(server.post_calls, 0)
        self.assertIn("attribut obligatoire manquant : Qualité", output)
        self.assertEqual(self.report()[0]["status"], "skipped")

    def test_attributes_resolved_by_slug_are_sent_as_ids(self) -> None:
        self.write_torrent("a.torrent", self.valid_info())
        csv_path = self.write_csv(
            [{"file": "a.torrent", "category": "films", "description": "", "attributes": "qualite:1080p, VF"}]
        )
        sent: list[bytes] = []
        server = FakeServer([(201, {"id": 1, "status": "active", "warnings": []})])
        original = server.__call__

        def spy(method, url, token, timeout, *, body=None, content_type=None):
            if body:
                sent.append(body)
            return original(method, url, token, timeout, body=body, content_type=content_type)

        code, output, _ = self.run_cli(spy, *self.args("--csv", str(csv_path), "--envoyer", "--oui"))  # type: ignore[arg-type]
        self.assertEqual(code, 0, output)
        body = sent[0].decode("utf-8", "replace")
        self.assertIn('name="attributes[]"\r\n\r\n101', body)
        self.assertIn('name="attributes[]"\r\n\r\n111', body)
        self.assertIn('name="category_id"\r\n\r\n1\r\n', body)

    def test_old_categories_format_is_reported(self) -> None:
        self.write_torrent("a.torrent", self.valid_info())
        with self.assertRaises(SystemExit) as caught:
            self.run_cli(FakeServer([], categories=CATEGORIES_V1), *self.args())
        self.assertIn("identifiant des catégories", str(caught.exception))

    def test_list_categories_shows_required_attributes(self) -> None:
        code, output, _ = self.run_cli(FakeServer([]), *self.args("--list-categories"))
        self.assertEqual(code, 0)
        self.assertIn("Qualité [qualite] — obligatoire, un seul choix", output)

    # -- description --------------------------------------------------------

    def test_short_csv_description_is_refused(self) -> None:
        self.write_torrent("a.torrent", self.valid_info())
        csv_path = self.write_csv([{"file": "a.torrent", "category": "autres", "description": "Trop court", "attributes": ""}])
        server = FakeServer([])
        code, output, _ = self.run_cli(server, *self.args("--csv", str(csv_path), "--envoyer", "--oui"))
        self.assertEqual(server.post_calls, 0)
        self.assertIn("description trop courte (CSV) : 10 caractère(s), 20 minimum", output)
        self.assertEqual(self.report()[0]["status"], "skipped")


class ScreenshotTests(TorrentFixtureMixin, unittest.TestCase):
    def test_only_exact_screenshots_are_attached(self) -> None:
        path = self.write_torrent("Film.2024.torrent", self.valid_info())
        self.write_torrent("Film.2024.Extended.torrent", self.valid_info(name=b"Film.Extended"))
        for name in (
            "Film.2024.jpg",
            "Film.2024-1.png",
            "Film.2024_2.webp",
            "Film.2024 (3).jpg",
            "Film.2024.Extended.jpg",
            "Film.2024.Extended-1.png",
            "Film.20245.jpg",
            "Film.2024.txt",
        ):
            (self.folder / name).write_bytes(b"x")
        core._DIR_LISTING_CACHE.clear()
        meta = core.read_torrent(path)
        found = [p.name for p in core.find_screenshots(core.Config(), meta)]
        self.assertEqual(found, ["Film.2024.jpg", "Film.2024-1.png", "Film.2024_2.webp", "Film.2024 (3).jpg"])


class DefaultRulesTests(unittest.TestCase):
    def test_default_categories(self) -> None:
        catalog = core.Catalog.offline_catalog()
        config = core.Config()
        cases = {
            "Un.Film.2025.FRENCH.1080p.WEBrip.x265-GROUPE.mkv": "films",
            "Une.Serie.S01E01.1080p.WEB": "series",
            "Album.Libre.FLAC": "musique",
        }
        for title, expected in cases.items():
            found = core.resolve_category_id(config, None, None, title, catalog)
            self.assertEqual(catalog.slug_for(found), expected, title)

    def test_passkey_is_masked(self) -> None:
        self.assertNotIn("abc123", core.mask_announce("https://tracker.veldra.cc/announce?passkey=abc123"))


class BaseUrlTests(unittest.TestCase):
    def test_https_is_required(self) -> None:
        self.assertEqual(core.validate_base_url("https://veldra.cc/"), "https://veldra.cc")
        with self.assertRaises(SystemExit):
            core.validate_base_url("http://veldra.cc")
        with self.assertRaises(SystemExit):
            core.validate_base_url("veldra.cc")
        with self.assertRaises(SystemExit):
            core.validate_base_url("https://user:pass@veldra.cc")

    def test_localhost_may_use_http(self) -> None:
        self.assertEqual(core.validate_base_url("http://localhost:8080"), "http://localhost:8080")
        self.assertEqual(core.validate_base_url("http://127.0.0.1:8080"), "http://127.0.0.1:8080")

    def test_config_rejects_http(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            path.write_text('{"base_url": "http://veldra.cc"}', encoding="utf-8")
            with patch.dict(os.environ, {}, clear=False):
                os.environ.pop("VELDRA_BASE_URL", None)
                with self.assertRaises(SystemExit):
                    core.load_config(path)


class StateTests(unittest.TestCase):
    def test_atomic_write_keeps_previous_state_on_failure(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "state.json"
            core.save_state(path, {"version": 1, "uploads": {"a": {"id": 1}}})
            with patch.object(core.os, "replace", side_effect=OSError("disque plein")):
                with self.assertRaises(OSError):
                    core.save_state(path, {"version": 1, "uploads": {"b": {"id": 2}}})
            self.assertEqual(json.loads(path.read_text())["uploads"], {"a": {"id": 1}})
            self.assertEqual(sorted(p.name for p in Path(tmp).iterdir()), ["state.json"])

    def test_corrupted_state_stops_the_run(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "state.json"
            path.write_text('{"version": 1, "uploads": {', encoding="utf-8")
            with self.assertRaises(SystemExit):
                core.load_state(path)


class _SlowHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args) -> None:  # silence
        pass

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", 0))
        self.rfile.read(length)
        if self.path == "/redirect":
            self.send_response(302)
            self.send_header("Location", "http://ailleurs.veldra.cc/")
            self.end_headers()
            return
        time.sleep(1.0)
        try:
            self.send_response(201)
            self.end_headers()
            self.wfile.write(b"{}")
        except OSError:
            pass


class RealHttpTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _SlowHandler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()

    def test_read_timeout_is_an_ambiguous_transport_error(self) -> None:
        with self.assertRaises(core.TransportError) as caught:
            core._request("POST", self.base + "/lent", "atlas_test", 0.3, body=b"x", content_type="text/plain")
        self.assertTrue(caught.exception.ambiguous)

    def test_redirect_is_refused(self) -> None:
        with self.assertRaises(core.TransportError) as caught:
            core._request("POST", self.base + "/redirect", "atlas_test", 5, body=b"x", content_type="text/plain")
        self.assertIn("redirection", str(caught.exception))


if __name__ == "__main__":
    unittest.main()


class SidecarSafetyTests(TorrentFixtureMixin, unittest.TestCase):
    @unittest.skipUnless(hasattr(os, "symlink"), "liens symboliques indisponibles")
    def test_symlinked_sidecars_are_ignored(self) -> None:
        path = self.write_torrent("Film.torrent", self.valid_info())
        secret = self.folder / "secret.txt"
        secret.write_text("contenu privé qui ne doit jamais partir", encoding="utf-8")
        try:
            os.symlink(secret, self.folder / "Film.nfo")
            os.symlink(secret, self.folder / "Film.jpg")
            os.symlink(secret, self.folder / "Film.txt")
        except OSError:
            self.skipTest("création de lien symbolique refusée")
        core._DIR_LISTING_CACHE.clear()
        meta = core.read_torrent(path)
        self.assertIsNone(core.find_nfo(meta))
        self.assertEqual(core.find_screenshots(core.Config(), meta), [])
        description = core.build_description(core.Config(), None, "Film", meta)
        self.assertNotIn("contenu privé", description)


class CsvSafetyTests(unittest.TestCase):
    def test_formulas_are_neutralised_and_restored_on_import(self) -> None:
        self.assertEqual(core.csv_safe("=HYPERLINK(1)"), "'=HYPERLINK(1)")
        self.assertEqual(core.csv_safe("Film normal"), "Film normal")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "lot.csv"
            with path.open("w", encoding="utf-8", newline="") as handle:
                writer = csv.writer(handle)
                writer.writerow(["file", "title"])
                writer.writerow(core.csv_safe_row(["a.torrent", "=Titre"]))
            overrides = core.load_csv_overrides(path)
        self.assertEqual(overrides["a.torrent"]["title"], "=Titre")

class SecurityRegressionTests(unittest.TestCase):
    def test_category_permission_requires_explicit_true(self):
        for value in (False, 0, "false", None, 1, "true"):
            self.assertFalse(core._parse_category({"id": 1, "can_upload": value}).can_upload)
        self.assertFalse(core._parse_category({"id": 1}).can_upload)
        self.assertTrue(core._parse_category({"id": 1, "can_upload": True}).can_upload)

    def test_malformed_multiple_does_not_grant_extra_choices(self):
        for value in ("false", 0, None, False):
            self.assertFalse(core._parse_group({"id": 1, "multiple": value}).multiple)

    def test_account_and_site_history_isolation(self):
        p = Path("state.json")
        a = core.scoped_state_path(p, "https://veldra.cc", "alice")
        self.assertEqual(a, core.scoped_state_path(p, "https://veldra.cc/", "alice"))
        self.assertNotEqual(a, core.scoped_state_path(p, "https://veldra.cc", "bob"))
        self.assertNotEqual(a, core.scoped_state_path(p, "https://other.example", "alice"))
