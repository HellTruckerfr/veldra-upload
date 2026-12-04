import base64
import unittest
from unittest.mock import patch
from test_veldra_upload import TorrentFixtureMixin
from test_envoi import FakeServer, NEWCOMER
import fusion_engine as fusion
import veldra_upload as core

class FusionTests(TorrentFixtureMixin, unittest.TestCase):
    def payload(self):
        path = self.write_torrent('sample.torrent', self.valid_info(private=True))
        return {'action':'publish','destination':'production','token':'fixture', 'confirmed':True, 'verified':True,
                'torrent':base64.b64encode(path.read_bytes()).decode(), 'hash':core.read_torrent(path).info_hash,
                'fields':{'title':'Fixture','description':'Description fictive pour un test de publication locale.','category_id':'1'},
                'attributes':{'qualite':['101']}, 'nfo':'Données techniques fictives'}
    def test_catalog_and_publish_via_existing_engine(self):
        class Capture(FakeServer):
            def __call__(self, method, url, token, timeout, **kwargs):
                if method == "POST": self.body = kwargs["body"]
                return super().__call__(method, url, token, timeout, **kwargs)
        server = Capture([(201,{'id':42,'status':'pending','warnings':[]})])
        with patch.object(core,'_request',server):
            catalog=fusion.dispatch({'action':'catalog','destination':'production','token':'fixture'})
            self.assertTrue(catalog['ok']); self.assertEqual(catalog['categories'][0]['groups'][0]['options'][0]['id'],'101')
            result = fusion.dispatch(self.payload(),self.folder)
            self.assertTrue(result['ok']); self.assertEqual(result['status'],'pending'); self.assertEqual(result['seeders'],1)
            self.assertFalse(fusion.dispatch(self.payload(),self.folder)['ok'])
        self.assertEqual(server.post_calls,1)
        self.assertIn(b'name="attributes[]"', server.body)
        self.assertIn(b'name="nfo"', server.body)
    def test_blocks_unverified_or_unauthorized(self):
        server=FakeServer([])
        payload=self.payload()
        with patch.object(core,'_request',server):
            with self.assertRaises(ValueError): fusion.dispatch({**payload,'verified':False},self.folder)
            with self.assertRaises(ValueError): fusion.dispatch({**payload,'attributes':{'qualite':['112']}},self.folder)
            with self.assertRaises(ValueError): fusion.dispatch({**payload,'hash':'a'*40},self.folder)
            server.account=NEWCOMER
            self.assertTrue(fusion.dispatch(payload,self.folder)['fatal'])
        self.assertEqual(server.post_calls,0)

