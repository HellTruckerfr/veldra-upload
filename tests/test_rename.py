import unittest
from pathlib import Path
import veldra_rename as rename

class FakeTMDB:
    language = "fr-FR"
    def __init__(self, years): self.years = years
    def _get(self, path, params):
        assert path == "/search/movie"
        return {"results":[{"title":"Baghead","original_title":"Baghead","release_date": y+"-01-01"} for y in self.years]}

class RenameTests(unittest.TestCase):
    def test_existing_tags_kept(self):
        name="Baghead.2023.MULTi.VFF.1080p.WEB.DDP5.1.H264-TEAM.mkv"
        probe=lambda p: {"detected":{"resolution":["1080p"],"codec-video":["x264 / H.264"],"langue-audio":["MULTi"],"codec-audio":["E-AC3 / DD+"]}}
        f,n=rename.describe(Path(name),probe,FakeTMDB(["2008","2023"]))
        self.assertEqual(rename.propose(f,".mkv"),name)
    def test_ambiguous(self):
        f,n=rename.describe(Path("Baghead.mkv"),client=FakeTMDB(["2008","2023"]))
        self.assertEqual(f["year"],"")
        self.assertIn("plusieurs",n)
    def test_unique(self):
        f,n=rename.describe(Path("Baghead.mkv"),client=FakeTMDB(["2023"]))
        self.assertEqual(f["year"],"2023")
        self.assertIn("confirm",n)
    def test_no_key(self):
        f,n=rename.describe(Path("Baghead.mkv"))
        self.assertIn("clé",n)

    def test_audio_layout(self):
        for codec, layout, channels, expected in [
            ("eac3", "5.1(side)", 6, "DDP5.1"),
            ("eac3", "stereo", 2, "DDP2.0"),
            ("aac", "stereo", 2, "AAC2.0"),
            ("truehd", "7.1", 8, "TrueHD7.1"),
            ("eac3", "", 6, "DDP"),
        ]:
            probe=lambda p: {"audioTracks":[{"codec":codec,"layout":layout,"channels":channels}]}
            f,_=rename.describe(Path("Baghead.mkv"),probe)
            self.assertEqual(f["audio"],expected)
    def test_mixed_audio_not_invented(self):
        self.assertEqual(rename.audio_naming([
            {"codec":"eac3","layout":"5.1","channels":6},
            {"codec":"aac","layout":"stereo","channels":2}
        ]),"")

    def test_source_from_folder(self):
        f,_=rename.describe(Path("Movie.WEB-DL")/"Movie.mkv")
        self.assertEqual(f["source"],"WEB-DL")
        self.assertIn("dossier",f["source_status"])
    def test_nfo_and_conflict(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/"Movie.mkv"
            path.with_suffix(".nfo").write_text("Source : WEB-DL",encoding="utf-8")
            f,_=rename.describe(path)
            self.assertEqual(f["source"],"WEB-DL")
            f,_=rename.describe(path,lambda p:{"sourceTags":["BluRay"]})
            self.assertEqual(f["source"],"")
            self.assertIn("contradictoires",f["source_status"])
            f,_=rename.describe(path,confirmed_source="WEB-DL")
            self.assertEqual(f["source"],"WEB-DL")
            self.assertIn("confirm",f["source_status"])
    def test_metadata_and_unknown(self):
        f,_=rename.describe(Path("Movie.mkv"),lambda p:{"sourceTags":["WEB"]})
        self.assertEqual(f["source"],"WEB")
        self.assertEqual(rename.describe(Path("Movie.mkv"))[0]["source"],"")
    def test_identity(self):
        a=rename.source_identity(Path("Movie.mkv"),(1,2,3,4))
        self.assertEqual(a,rename.source_identity(Path("Other.mkv"),(1,2,3,4)))
        self.assertNotEqual(a,rename.source_identity(Path("Movie.mkv"),(1,2,3,5)))

    def test_alternate_title_and_missing_search_date(self):
        class TMDB:
            language="fr-FR"
            def _get(self,path,params):
                if path=="/search/movie":
                    return {"results":[{"id":42,"title":"Titre officiel","original_title":"Original"}]}
                self_path=path
                assert self_path=="/movie/42"
                return {"release_date":"2024-01-01","alternative_titles":{"titles":[{"title":"Baroque"}]}}
        f,n=rename.describe(Path("Baroque.mkv"),client=TMDB())
        self.assertEqual(f["year"],"2024")
        self.assertEqual(f["title"],"Titre officiel")
        self.assertIn("confirm",n)
    def test_punctuation(self):
        self.assertEqual(rename.title_key("L’Été"),rename.title_key("L Ete"))
    def test_candidates_available_when_ambiguous(self):
        f,_=rename.describe(Path("Baghead.mkv"),client=FakeTMDB(["2008","2023"]))
        self.assertEqual([m["year"] for m in f["tmdb_candidates"]],["2008","2023"])
    def test_resolved_tolerates_unresolvable_volume(self):
        """Un lecteur reseau peut refuser la resolution (WinError 1005)."""
        class Reseau(type(Path("."))):
            def resolve(self, strict=False):
                raise OSError(1005, "Le volume ne contient pas de systeme de fichiers connu")
        chemin = Reseau("Z:/media/Films/Film.mkv")
        self.assertEqual(rename.resolved(chemin), chemin.absolute())

    def test_source_identity_sans_numero_inode(self):
        """Sans identifiant de fichier, l'empreinte retombe sur le chemin."""
        class Reseau(type(Path("."))):
            def resolve(self, strict=False):
                raise OSError(1005, "volume inconnu")
        empreinte = rename.source_identity(Reseau("Z:/media/Film.mkv"), (0, 0, 10, 20))
        self.assertEqual(len(empreinte), 64)

