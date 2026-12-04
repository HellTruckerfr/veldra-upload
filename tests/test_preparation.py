import json
import tempfile
import unittest
from pathlib import Path
import veldra_upload as core

class PreparationImportTests(unittest.TestCase):
    def test_manifest_uses_hash_and_rejects_duplicates(self):
        release = {'torrent': {'infoHash':'a'*40, 'fichier':'../../not-used.torrent'}, 'titre':'Fixture', 'categorie':'films', 'description':'Description', 'attributsVeldra':{'qualite':['1080p']}}
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'lot.json'
            path.write_text(json.dumps({'version':1, 'releases':[release]}),encoding='utf-8')
            result=core.load_csv_overrides(path)
            self.assertEqual(set(result), {'hash:'+'a'*40})
            self.assertEqual(result['hash:'+'a'*40]['attributes'],'qualite:1080p')
            path.write_text(json.dumps({'version':1, 'releases':[release,release]}),encoding='utf-8')
            with self.assertRaises(SystemExit): core.load_csv_overrides(path)
