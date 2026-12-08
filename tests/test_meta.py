import unittest
from unittest.mock import patch

import veldra_meta as meta


NFO_SAMPLE = (
    "<movie><title>Séparation</title><plot><![CDATA[Résumé <b>du</b> livre.]]></plot>"
    "<year>2024</year><genre>Science-fiction / Thriller</genre>"
    "<credits>A. F. Tognoni</credits><studio>Audible Studios</studio>"
    "<runtime>526</runtime><language>fre</language><asin>B0DBJ42BPP</asin></movie>"
)


class NfoParseTests(unittest.TestCase):
    def test_parse_kodi(self):
        m = meta.parse_nfo_kodi(NFO_SAMPLE)
        self.assertIsNotNone(m)
        self.assertEqual(m.source, "NFO")
        self.assertEqual(m.title, "Séparation")
        self.assertEqual(m.year, 2024)
        self.assertEqual(m.authors, ["A. F. Tognoni"])
        self.assertEqual(m.publisher, "Audible Studios")
        self.assertEqual(m.genres, ["Science-fiction", "Thriller"])
        self.assertEqual(m.overview, "Résumé du livre.")
        self.assertEqual(m.duration_seconds, 526 * 60)
        self.assertEqual(m.asin, "B0DBJ42BPP")
        self.assertEqual(m.language, "fre")

    def test_parse_mediainfo_text(self):
        mi = ("General\n  Complete name : Film.Demo.2026.1080p.WEB-DL.mkv\n"
              "  Title : Film Demo\n  Plot : Un résumé.\n  Year : 2026\n"
              "  Genre : Action, Aventure\n  Duration : 2 h 14 min\n")
        m = meta.parse_nfo_kodi(mi)
        self.assertIsNotNone(m)
        self.assertEqual(m.title, "Film Demo")
        self.assertEqual(m.year, 2026)
        self.assertEqual(m.genres, ["Action", "Aventure"])
        self.assertEqual(m.duration_seconds, 2 * 3600 + 14 * 60)

    def test_no_title_returns_none(self):
        self.assertIsNone(meta.parse_nfo_kodi("rien d'exploitable"))
        self.assertIsNone(meta.parse_nfo_kodi(""))

    def test_strip_html(self):
        self.assertEqual(meta.strip_html("<p>a</p><p>b<br>c</p>"), "a\n\nb\nc")  # <br> = simple saut
        self.assertEqual(meta.strip_html("&amp; &lt;"), "& <")


class HttpTests(unittest.TestCase):
    def test_host_whitelist(self):
        with self.assertRaises(meta.MetaError):
            meta._get_json("http://itunes.apple.com/search?term=x")
        with self.assertRaises(meta.MetaError):
            meta._get_json("https://evil.example.com/x.json")

    def test_asin_lookup(self):
        payload = {"results": [{"kind": "audiobook", "trackName": "Séparation", "artistName": "A. F. Tognoni",
                                "releaseDate": "2024-01-01T00:00:00Z", "trackId": "B0DBJ42BPP",
                                "trackTimeMillis": 31651313, "artworkUrl100": "https://is1-ssl.mzstatic.com/image/thumb/x/100x100.jpg",
                                "description": "<p>Résumé</p>"}]}
        with patch.object(meta, "_get_json", return_value=payload) as get:
            match = meta.itunes_lookup_asin("B0DBJ42BPP")
        self.assertIsNotNone(match)
        self.assertEqual(match.title, "Séparation")
        self.assertEqual(match.narrators, ["A. F. Tognoni"])
        self.assertAlmostEqual(match.duration_seconds, 31651.313)
        self.assertIn("lookup?id=B0DBJ42BPP", get.call_args[0][0])
        self.assertIn("entity=audiobook", get.call_args[0][0])
        self.assertEqual(match.cover_url, "https://is1-ssl.mzstatic.com/image/thumb/x/600x600.jpg")
        self.assertEqual(match.overview, "Résumé")

    def test_asin_invalid(self):
        self.assertIsNone(meta.itunes_lookup_asin("not-an-asin"))


class LookupTests(unittest.TestCase):
    def test_nfo_complete_skips_network(self):
        """NFO avec résumé = fiche complète : aucun appel réseau (perf)."""
        with patch.object(meta, "itunes_lookup_asin", side_effect=AssertionError("réseau appelé")), \
             patch.object(meta, "itunes_search_audiobook", side_effect=AssertionError("réseau appelé")), \
             patch.object(meta, "bnf_lookup", side_effect=AssertionError("réseau appelé")), \
             patch.object(meta, "openlibrary_lookup_isbn", side_effect=AssertionError("réseau appelé")):
            match, note = meta.lookup("Gamma.212.T01-B0DBJ42BPP", NFO_SAMPLE)
        self.assertEqual(match.source, "NFO")
        self.assertEqual(match.overview, "Résumé du livre.")
        self.assertIn("NFO", note)

    def test_nfo_without_overview_calls_network_once(self):
        """NFO sans résumé : un seul appel réseau (ASIN), complété si même ASIN."""
        nfo_no_plot = NFO_SAMPLE.replace("<plot><![CDATA[Résumé <b>du</b> livre.]]></plot>", "")
        with patch.object(meta, "itunes_lookup_asin", return_value=meta.MetaMatch(
                source="iTunes", title="Séparation", asin="B0DBJ42BPP", overview="Résumé iTunes", cover_url="https://x/c.jpg")) as asin_fn, \
             patch.object(meta, "itunes_search_audiobook", side_effect=AssertionError("pas de 2e appel")), \
             patch.object(meta, "bnf_lookup", side_effect=AssertionError("pas de BnF")), \
             patch.object(meta, "openlibrary_lookup_isbn", side_effect=AssertionError("pas d'OL")):
            match, note = meta.lookup("Gamma.212.T01-B0DBJ42BPP", nfo_no_plot)
        asin_fn.assert_called_once_with("B0DBJ42BPP")
        self.assertEqual(match.source, "NFO")  # le NFO reste la base
        self.assertEqual(match.overview, "Résumé iTunes")  # champ vide rempli
        self.assertEqual(match.cover_url, "https://x/c.jpg")

    def test_network_only_when_no_nfo(self):
        # Sans NFO et sans ASIN : la recherche texte iTunes prime sur BnF.
        with patch.object(meta, "itunes_lookup_asin", return_value=None), \
             patch.object(meta, "itunes_search_audiobook", return_value=meta.MetaMatch(source="iTunes", title="Séparation", overview="Résumé iTunes")), \
             patch.object(meta, "bnf_lookup", return_value=meta.MetaMatch(source="BnF", title="Séparation", overview="Résumé BnF")), \
             patch.object(meta, "openlibrary_lookup_isbn", return_value=None):
            match, note = meta.lookup("Séparation", "")
        self.assertEqual(match.source, "iTunes")
        self.assertEqual(match.overview, "Résumé iTunes")

    def test_detect_asin(self):
        self.assertEqual(meta.detect_asin("titre-B0DBJ42BPP"), "B0DBJ42BPP")
        self.assertEqual(meta.detect_asin("rien"), "")


class DescriptionTests(unittest.TestCase):
    def test_text_description(self):
        # Fiche structurée seule : pas de gabarit, pas de taille/fichiers/source.
        m = meta.MetaMatch(source="NFO", title="Conspiration", authors=["A. F. Tognoni"],
                           narrators=["Matthieu Dahan"], year=2024, asin="B0DBQBLDPZ",
                           language="Français", genres=["Science-fiction", "space-opera"],
                           duration_seconds=10 * 3600 + 43 * 60, overview="Résumé")
        text = m.description("x", "596 Mio", 4, main_file="....m4b")
        self.assertEqual(text, (
            "Titre : Conspiration\n"
            "Année : 2024\n"
            "Auteur(s) : A. F. Tognoni\n"
            "Narrateur(s) : Matthieu Dahan\n"
            "ASIN : B0DBQBLDPZ\n"
            "Langue : Français\n"
            "Genres : Science-fiction, space-opera\n"
            "Durée : 10h43\n"
            "\n"
            "Résumé"
        ))
        self.assertNotIn("Publication importée", text)
        self.assertNotIn("Taille", text)
        self.assertNotIn("Fichier principal", text)
        self.assertNotIn("Source :", text)
        self.assertNotIn("<p>", text)


if __name__ == "__main__":
    unittest.main()
