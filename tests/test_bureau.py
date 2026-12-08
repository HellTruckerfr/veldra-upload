#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Tests de la version 2.0 : interface « bureau ».

* connexion automatique (PKCE, lecture du code dans l'adresse) ;
* adaptation au système (emplacements, clients torrent, explorateur) ;
* pont Python de l'interface (analyse, correction, publication refusée hors
  connexion), sans fenêtre : ignorés si PySide6 n'est pas installé.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import veldra_upload as core  # noqa: E402
import veldra_applogin as applogin  # noqa: E402
import veldra_create as create  # noqa: E402
import veldra_system as system  # noqa: E402

try:
    from PySide6.QtCore import QCoreApplication, QObject

    HAVE_QT = True
except ImportError:  # pragma: no cover - dépend de l'installation
    HAVE_QT = False


@unittest.skipUnless(HAVE_QT, "PySide6 non installé")
class SafeCloseTests(unittest.TestCase):
    def test_close_waits_for_active_creation(self):
        from veldra_desktop import DesktopWindow, QTimer
        backend = SimpleNamespace(creating=True, publishing=False, scanning=False, tool_busy="create")
        window = SimpleNamespace(backend=backend, close=Mock(), _finish_close=Mock())
        with patch.object(QTimer, "singleShot") as timer:
            DesktopWindow._finish_close(window)
            timer.assert_called_once_with(150, window._finish_close)
            window.close.assert_not_called()
        backend.creating = False
        backend.tool_busy = ""
        DesktopWindow._finish_close(window)
        window.close.assert_called_once()


class AppLoginTests(unittest.TestCase):
    def test_challenge_matches_site(self) -> None:
        # Même valeur que tests/Unit/AppAuthorizationTest.php côté site.
        verifier = "veldra-upload-test-verifier-0123456789-abcdefghijklmnop"
        self.assertEqual(applogin.challenge_for(verifier), "_ij6Y1a9i69xiCHUP2SgRB6qWO4q0qY8bTB0kGMh3zA")

    def test_new_pkce_is_rfc_compliant(self) -> None:
        pkce = applogin.new_pkce()
        self.assertTrue(43 <= len(pkce.verifier) <= 128)
        self.assertRegex(pkce.verifier, r"^[A-Za-z0-9_-]+$")
        digest = base64.urlsafe_b64encode(hashlib.sha256(pkce.verifier.encode()).digest()).rstrip(b"=").decode()
        self.assertEqual(pkce.challenge, digest)
        self.assertEqual(len(pkce.challenge), 43)
        self.assertNotEqual(pkce.verifier, applogin.new_pkce().verifier)

    def test_authorize_url(self) -> None:
        pkce = applogin.Pkce("v" * 50, "c" * 43)
        self.assertEqual(
            applogin.authorize_url("https://veldra.cc/", pkce),
            "https://veldra.cc/application/veldra-upload/autoriser/" + "c" * 43,
        )

    def test_callback_code_only_on_the_site_page(self) -> None:
        site = "https://veldra.cc"
        code = "veldra-app:" + "a" * 43
        self.assertEqual(applogin.callback_code(site, f"{site}/application/autorisee?code={code}"), code)
        # Autre hôte, autre schéma, autre chemin, code étranger : refusés.
        self.assertIsNone(applogin.callback_code(site, f"https://evil.example/application/autorisee?code={code}"))
        self.assertIsNone(applogin.callback_code(site, f"http://veldra.cc/application/autorisee?code={code}"))
        self.assertIsNone(applogin.callback_code(site, f"{site}/autre?code={code}"))
        self.assertIsNone(applogin.callback_code(site, f"{site}/application/autorisee?code=abc"))
        self.assertIsNone(applogin.callback_code(site, f"{site}/application/autorisee"))

    def test_denied_page(self) -> None:
        self.assertTrue(applogin.is_denied_page("https://veldra.cc", "https://veldra.cc/application/refusee"))
        self.assertFalse(applogin.is_denied_page("https://veldra.cc", "https://veldra.cc/"))

    def test_exchange_sends_verifier_and_reads_token(self) -> None:
        seen = {}

        class Response:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self, _n):
                return json.dumps({"token": "atlas_x", "username": "Demo", "scopes": ["upload"]}).encode()

        def fake_urlopen(request, timeout):
            seen["url"] = request.full_url
            seen["body"] = request.data.decode()
            return Response()

        with patch("urllib.request.urlopen", fake_urlopen):
            token, username = applogin.exchange("https://veldra.cc", "veldra-app:abc", "secret-verifier", "PC Linux")
        self.assertEqual((token, username), ("atlas_x", "Demo"))
        self.assertEqual(seen["url"], "https://veldra.cc/api/v1/application/jeton")
        self.assertIn("code_verifier=secret-verifier", seen["body"])
        self.assertIn("device=PC+Linux", seen["body"])


class SiteSessionTests(unittest.TestCase):
    def _http_error(self, code: int, body: dict):
        import io
        import urllib.error

        return urllib.error.HTTPError("https://veldra.cc/x", code, "refus", {}, io.BytesIO(json.dumps(body).encode()))

    def test_code_requested_with_bearer_token(self) -> None:
        seen = {}

        class Response:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self, _n):
                return json.dumps({"code": "veldra-site:abc", "path": "/application/ouvrir-session"}).encode()

        def fake_urlopen(request, timeout):
            seen["url"] = request.full_url
            seen["auth"] = request.get_header("Authorization")
            return Response()

        with patch("urllib.request.urlopen", fake_urlopen):
            self.assertEqual(applogin.site_session_code("https://veldra.cc", "atlas_x"), "veldra-site:abc")
        self.assertEqual(seen["url"], "https://veldra.cc/api/v1/application/session-site")
        self.assertEqual(seen["auth"], "Bearer atlas_x")
        self.assertNotIn("atlas_x", seen["url"])

    def test_missing_scope_is_reported(self) -> None:
        error = self._http_error(403, {"error": "portee_insuffisante", "message": "Autorisez-le."})
        with patch("urllib.request.urlopen", side_effect=error):
            with self.assertRaises(applogin.ScopeMissing):
                applogin.site_session_code("https://veldra.cc", "atlas_x")

    def test_old_site_is_not_an_error_of_scope(self) -> None:
        with patch("urllib.request.urlopen", side_effect=self._http_error(404, {})):
            with self.assertRaises(applogin.AppLoginError) as raised:
                applogin.site_session_code("https://veldra.cc", "atlas_x")
        self.assertNotIsInstance(raised.exception, applogin.ScopeMissing)


class SystemTests(unittest.TestCase):
    def test_device_label_is_vague(self) -> None:
        self.assertRegex(system.device_label(), r"^PC (Windows|Linux|macOS|\w+)$")

    def test_places_start_with_home(self) -> None:
        places = system.places()
        self.assertEqual(places[0].kind, "home")
        self.assertEqual(places[0].path, str(Path.home()))

    def test_list_directory(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "Film").mkdir()
            (root / "a.torrent").write_bytes(b"d4:infod4:name1:aee")
            (root / "b.mkv").write_bytes(b"x" * 10)
            (root / ".cache").mkdir()
            listing = system.list_directory(tmp)
            names = [e["name"] for e in listing["entries"]]
            self.assertEqual(names, ["Film", "a.torrent", "b.mkv"])  # dossiers d'abord, cachés exclus
            self.assertEqual(listing["torrents"], 1)
            self.assertEqual([e["kind"] for e in listing["entries"]], ["folder", "torrent", "video"])
            self.assertEqual(listing["crumbs"][-1]["path"], str(root.resolve()))
            self.assertIn(".cache", [e["name"] for e in system.list_directory(tmp, show_hidden=True)["entries"]])
            self.assertTrue(system.list_directory(str(root / "absent"))["error"])

    def test_qbittorrent_linux_config(self) -> None:
        if system.is_windows():
            self.skipTest("configuration Linux")
        with tempfile.TemporaryDirectory() as tmp:
            conf = Path(tmp) / "qBittorrent"
            conf.mkdir()
            data = Path(tmp) / "Telechargements"
            data.mkdir()
            (conf / "qBittorrent.conf").write_text(
                f"[BitTorrent]\nSession\\DefaultSavePath={data}\n\n[Preferences]\nWebUI\\Enabled=true\nWebUI\\Port=8081\n",
                encoding="utf-8",
            )
            with patch.dict(os.environ, {"XDG_CONFIG_HOME": tmp}):
                client = system._qbittorrent()
            self.assertIsNotNone(client)
            self.assertEqual(client.download_dir, str(data))
            self.assertEqual(client.webui, "http://127.0.0.1:8081")

    def test_transmission_config(self) -> None:
        if system.is_windows():
            self.skipTest("configuration Linux")
        with tempfile.TemporaryDirectory() as tmp:
            conf = Path(tmp) / "transmission"
            conf.mkdir()
            (conf / "settings.json").write_text(json.dumps({"download-dir": "/srv/films"}), encoding="utf-8")
            with patch.dict(os.environ, {"XDG_CONFIG_HOME": tmp}):
                client = system._transmission()
            self.assertEqual(client.download_dir, "/srv/films")


class _FakeWindow(QObject if HAVE_QT else object):  # type: ignore[misc]
    self_test = True
    ui_ready = False
    site_base = "https://veldra.cc"


@unittest.skipUnless(HAVE_QT, "PySide6 absent : interface bureau non testée")
class BackendTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QCoreApplication.instance() or QCoreApplication([])
        cls.tmp = tempfile.TemporaryDirectory()
        cls.env = patch.dict(os.environ, {"XDG_CONFIG_HOME": cls.tmp.name, "APPDATA": cls.tmp.name})
        cls.env.start()
        import veldra_desktop

        cls.desktop = veldra_desktop
        root = Path(cls.tmp.name)
        cls.torrents = root / "torrents"
        cls.torrents.mkdir()
        content = root / "Les.Gardiens.du.Phare.2023.MULTi.1080p.WEB.x264-VLD"
        content.mkdir()
        (content / "film.mkv").write_bytes(os.urandom(300_000))
        create.create_torrent(content, cls.torrents, "", private=True)
        (cls.torrents / "casse.torrent").write_bytes(b"pas un torrent")

    @classmethod
    def tearDownClass(cls) -> None:
        cls.env.stop()
        cls.tmp.cleanup()

    def make_backend(self):
        backend = self.desktop.Backend(_FakeWindow())
        backend.timer.stop()
        events: list[dict] = []
        backend.event.connect(lambda text: events.append(json.loads(text)))
        return backend, events

    def pump_until(self, backend, events, kind: str, timeout: float = 20.0) -> dict:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            backend._pump()
            for event in events:
                if event["type"] == kind:
                    return event
            time.sleep(0.05)
        self.fail(f"événement {kind} non reçu")

    def test_initial_state(self) -> None:
        backend, _ = self.make_backend()
        state = json.loads(backend.initialState())
        self.assertIn(state["system"], ("Linux", "Windows", "macOS", sys.platform))
        self.assertTrue(state["places"])
        self.assertIn("rapide", state["seed_modes"])
        self.assertFalse(state["has_saved_token"])
        self.assertEqual(state["tmdb_mode"], "site")

    def test_scan_edit_and_publish_refused_offline(self) -> None:
        backend, events = self.make_backend()
        backend.startScan(json.dumps({"folder": str(self.torrents), "seed_mode": "off", "visibility": "all"}))
        done = self.pump_until(backend, events, "scan_done")
        self.assertEqual(done["done"], 2)
        rows = [row for event in events if event["type"] == "rows" for row in event["rows"]]
        self.assertEqual(len(rows), 2)
        broken = next(r for r in rows if r["file"] == "casse.torrent")
        self.assertEqual(broken["status"], "invalid")
        film = next(r for r in rows if r["file"] != "casse.torrent")
        self.assertTrue(film["editable"])
        self.assertNotIn("double-cliquez", film["warning"])

        detail = json.loads(backend.detail(film["id"]))
        self.assertEqual(detail["row"]["id"], film["id"])
        editor = json.loads(backend.editor(film["id"]))
        self.assertTrue(editor["categories"])

        error = backend.applyEdit(film["id"], json.dumps({"title": "Les Gardiens du Phare (2023)", "description": "court"}))
        self.assertIn("trop courte", error)
        self.assertEqual(backend.applyEdit(film["id"], json.dumps({"title": "Les Gardiens du Phare (2023)"})), "")
        updated = [e for e in events if e["type"] == "row_updated"][-1]["row"]
        self.assertEqual(updated["title"], "Les Gardiens du Phare (2023)")
        self.assertTrue(updated["manual"])

        self.assertIn("error", json.loads(backend.publishPrepare()))

    def test_audiobook_nfo_found_via_data_dir_and_shown_in_editor(self) -> None:
        """Scénario réel : .torrent dans Downloads, pack + .nfo (nommé d'après le
        .m4b) dans Bibliotheque ; data_dir = Bibliotheque. La fiche NFO doit
        apparaître dans « Corriger » et la catégorie doit être livres-bd."""
        root = Path(self.tmp.name)
        downloads = root / "dl-torrents"
        downloads.mkdir(exist_ok=True)
        lib = root / "Biblio-test"
        pack_name = "A.F.Tognoni.Gamma.212.T01.Separation.2024.FRENCH.M4B.128kbps-HellTrucker"
        pack = lib / pack_name
        pack.mkdir(parents=True, exist_ok=True)
        (pack / (pack_name + ".m4b")).write_bytes(b"\x00" * 200_000)
        (pack / (pack_name + ".nfo")).write_text(
            "<movie><title>Séparation</title><plot>Résumé NFO.</plot><year>2024</year></movie>",
            encoding="utf-8",
        )
        create.create_torrent(pack, downloads, "", private=True)

        backend, events = self.make_backend()
        backend.startScan(json.dumps({
            "folder": str(downloads), "data_dir": str(lib), "seed_mode": "off",
            "visibility": "all",
        }))
        done = self.pump_until(backend, events, "scan_done")
        self.assertEqual(done["done"], 1)
        rows = [row for event in events if event["type"] == "rows" for row in event["rows"]]
        row = rows[0]
        self.assertEqual(row["category"], "livres-bd")
        editor = json.loads(backend.editor(row["id"]))
        self.assertIsNotNone(editor["meta"], f"fiche NFO absente de l'éditeur : {editor}")
        self.assertEqual(editor["meta"]["source"], "NFO")
        self.assertEqual(editor["meta"]["title"], "Séparation")
        self.assertIn("Résumé NFO.", editor["meta"]["description"])
        self.assertIn("Titre : Séparation", editor["meta"]["description"])
        self.assertNotIn("Publication importée", editor["meta"]["description"])  # fiche seule

        self.assertIn("error", json.loads(backend.publishPrepare()))

    def test_drafts_receive_their_own_reports(self) -> None:
        backend, _ = self.make_backend()
        for item_id, title in ((1, "Avatar"), (2, "Avatar The Way of Water")):
            path = Path(self.tmp.name) / f"{title}.nfo"
            path.write_text(f"Codec : {title}", encoding="utf-8")
            backend.items[item_id] = core.PreviewItem(path.with_suffix(".torrent"), title=title, nfo=path)
        backend.items[3] = core.PreviewItem(Path("sans-rapport.torrent"), title="Sans rapport")
        first, second, missing = (backend._publish_draft(i) for i in (1, 2, 3))
        self.assertEqual(first["description"], "## Données techniques\nCodec : Avatar")
        self.assertEqual(second["description"], "## Données techniques\nCodec : Avatar The Way of Water")
        self.assertTrue(first["report_inserted"] and second["report_inserted"])
        self.assertFalse(missing["report_inserted"])

    def test_preferences_of_version_1_are_migrated(self) -> None:
        import veldra_prefs

        veldra_prefs.save_preferences({"seed_label": "Tailles seulement", "tmdb_label": "Pas de fiche TMDB",
                                       "visibility_label": "Privés uniquement"})
        try:
            backend, _ = self.make_backend()
            state = json.loads(backend.initialState())
            # « Pas de fiche » était le défaut de la 1.x : la 2.0 passe à « le site interroge TMDB ».
            self.assertEqual((state["seed_mode"], state["tmdb_mode"], state["visibility"]), ("fichiers", "site", "private"))
        finally:
            veldra_prefs.save_preferences({})

    def test_pref_whitelist(self) -> None:
        backend, _ = self.make_backend()
        backend.setPref("fullscreen_on_start", "true")
        backend.setPref("api_token", json.dumps("fuite"))
        self.assertTrue(backend.prefs["fullscreen_on_start"])
        self.assertNotIn("api_token", backend.prefs)

    def test_autologin_ignores_foreign_pages(self) -> None:
        backend, events = self.make_backend()
        backend.pkce = applogin.new_pkce()
        backend.on_site_url("https://evil.example/application/autorisee?code=veldra-app:" + "a" * 43)
        self.assertIsNotNone(backend.pkce)
        backend.on_site_url("https://veldra.cc/application/refusee")
        self.assertIsNone(backend.pkce)
        self.assertEqual(events[-1], {"type": "autologin", "state": "denied"})


if __name__ == "__main__":
    unittest.main()
