import hashlib
import stat
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch, Mock
import veldra_sftp as sftp

class FakeClient:
    def __init__(self, root): self.root = root
    def path(self, p): return self.root / p.lstrip('/')
    def normalize(self, p): return '/' if p == '.' else p
    def lstat(self, p): return self.path(p).lstat()
    def listdir_iter(self, p, **kw):
        for child in self.path(p).iterdir():
            yield SimpleNamespace(filename=child.name, st_mode=child.lstat().st_mode, st_size=child.stat().st_size)
    def open(self, p, mode): return self.path(p).open(mode)

class SftpTests(unittest.TestCase):
    def test_creates_single_file_and_integral_without_overwriting(self):
        import veldra_upload as core

        class WriterClient(FakeClient):
            def open(self, path, mode):
                handle = self.path(path).open("xb" if mode == "wx" else mode)
                if mode == "rb":
                    def readv(blocks, **_kwargs):
                        for offset, length in blocks:
                            handle.seek(offset)
                            yield handle.read(length)
                    handle.readv = readv
                return handle

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            series = root / "Series"
            (series / "Saison 1").mkdir(parents=True)
            (series / "Saison 2").mkdir()
            data = series / "Saison 1" / "episode.mkv"
            data.write_bytes(b"a" * (2 * 1024 * 1024 + 19))
            second_episode = series / "Saison 2" / "episode.mkv"
            second_episode.write_bytes(b"c" * 123456)
            (series / "credits.txt").write_bytes(b"b" * 12000)
            (series / "episode.nfo").write_text("sidecar")
            session = sftp.SftpSession(Mock(), WriterClient(root))
            url = "https://tracker.example.invalid/announce"
            _, preview = session.creation_files("/Series", pack=True)
            self.assertEqual({parts for parts, _ in preview}, {("Saison 1", "episode.mkv"), ("Saison 2", "episode.mkv"), ("credits.txt",)})
            stopping = [False]
            with self.assertRaises(sftp.seed.ScanCancelled):
                session.create_torrent("/Series", "/", url, pack=True,
                                       progress=lambda *_: stopping.__setitem__(0, True), cancel=lambda: stopping[0])
            self.assertFalse((root / "Series.torrent").exists())
            self.assertTrue(data.exists())
            target = session.create_torrent("/Series", "/", url, pack=True)
            meta = core.read_torrent(root / target.lstrip("/"))
            self.assertTrue(meta.private)
            self.assertEqual(meta.file_count, 3)
            self.assertIn("vérifiées", session.verify_data(meta, "/", "complet"))
            self.assertIn("8 pièces contrôlées", session.verify_data(meta, "/Series", "rapide"))
            with data.open("r+b") as handle:
                handle.write(b"z")
            # En « rapide » SFTP on ne lit que 64 Ko d'en-tête par pièce : la
            # corruption est détectée en mode « complet » (hash de la pièce entière).
            with self.assertRaisesRegex(sftp.seed.SeedError, "pièce 1/"):
                session.verify_data(meta, "/", "complet")
            second = session.create_torrent("/Series", "/", url, pack=True)
            self.assertNotEqual(second, target)
            single = session.create_torrent("/Series/Saison 1/episode.mkv", "/", url, pack=False)
            meta = core.read_torrent(root / single.lstrip("/"))
            self.assertFalse(meta.multi_file)
            self.assertEqual(meta.size, data.stat().st_size)

    def test_fingerprint_before_secret(self):
        transport = Mock()
        transport.get_remote_server_key.return_value.asbytes.return_value = b'fixture'
        module = SimpleNamespace(Transport=Mock(return_value=transport), SSHException=OSError, SFTPClient=Mock())
        # veldra_sftp a déjà importé paramiko : on patche sa référence, pas sys.modules.
        with patch.object(sftp, 'paramiko', module), patch('socket.create_connection'):
            with self.assertRaises(sftp.FingerprintRequired):
                sftp.connect('example.invalid', 22, 'user', 'test-secret', '')
            with self.assertRaises(sftp.SftpError):
                sftp.connect('example.invalid', 22, 'user', 'test-secret', 'SHA256:'+'A'*43)
        transport.auth_password.assert_not_called()

    def test_interactive_auth_and_failure_diagnostics(self):
        import base64
        class AuthError(OSError): pass
        class BadAuth(AuthError):
            allowed_types = ['keyboard-interactive']
        transport = Mock()
        transport.get_remote_server_key.return_value.asbytes.return_value = b'fixture'
        transport.auth_password.side_effect = BadAuth()
        transport.is_authenticated.return_value = True
        transport.auth_interactive.side_effect = lambda user, handler: self.assertEqual(handler('', '', [('Password:', False)]), ['test-secret'])
        provider = Mock()
        provider.from_transport.return_value.normalize.return_value = '/home'
        module = SimpleNamespace(Transport=Mock(return_value=transport), SSHException=OSError,
                                 BadAuthenticationType=BadAuth, AuthenticationException=AuthError, SFTPClient=provider)
        fingerprint = 'SHA256:' + base64.b64encode(hashlib.sha256(b'fixture').digest()).decode().rstrip('=')
        with patch.object(sftp, 'paramiko', module), patch('socket.create_connection'):
            session = sftp.connect('example.invalid', 22, 'user', 'test-secret', fingerprint)
            self.assertEqual(session.home, '/home')
            transport.auth_interactive.assert_called_once()
            transport.auth_password.side_effect = AuthError('secret must never appear in message')
            with self.assertRaisesRegex(sftp.SftpError, 'refusé') as error:
                sftp.connect('example.invalid', 22, 'user', 'test-secret', fingerprint)
            self.assertNotIn('secret', str(error.exception))
            transport.auth_password.side_effect = None
            provider.from_transport.side_effect = OSError('subsystem unavailable')
            with self.assertRaisesRegex(sftp.SftpError, 'Authentification réussie'):
                sftp.connect('example.invalid', 22, 'user', 'test-secret', fingerprint)

    def test_stage_matches_nfo_case_on_seedbox(self):
        with tempfile.TemporaryDirectory() as source, tempfile.TemporaryDirectory() as target:
            root = Path(source)
            (root / "Avatar.mkv.torrent").write_bytes(b"fixture")
            (root / "AVATAR.MKV.NFO").write_bytes(b"report")
            session = sftp.SftpSession(Mock(), FakeClient(root))
            session.stage_torrents("/", Path(target), False)
            self.assertEqual((Path(target) / "Avatar.mkv.nfo").read_bytes(), b"report")

    def test_stage_and_verify(self):
        with tempfile.TemporaryDirectory() as source, tempfile.TemporaryDirectory() as target:
            root = Path(source)
            (root/'sample.torrent').write_bytes(b'torrent fixture')
            (root/'sample.nfo').write_bytes(b'notes')
            (root/'sample.bin').write_bytes(b'abc')
            (root/'unrelated.txt').write_bytes(b'private')
            session = sftp.SftpSession(Mock(), FakeClient(root))
            session.stage_torrents('/', Path(target), False)
            self.assertEqual({p.name for p in Path(target).iterdir()}, {'sample.torrent','sample.nfo'})
            meta = SimpleNamespace(root_name='sample.bin', multi_file=False, files=[((),3)], size=3, piece_count=1, piece_length=3, pieces=hashlib.sha1(b'abc').digest())
            self.assertIn('via SFTP', session.verify_data(meta, '/', 'complet'))
            with self.assertRaises(sftp.SftpError): session.checked_path('/', ('..', 'secret'))
            with self.assertRaises(sftp.SftpError): session.read_bounded('/', ('sample.bin',), 2)

if __name__ == '__main__': unittest.main()
