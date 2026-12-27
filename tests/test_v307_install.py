import importlib.util, pathlib, tempfile, unittest, hashlib, json
ROOT=pathlib.Path(__file__).resolve().parents[1]
spec=importlib.util.spec_from_file_location('clean',ROOT/'bin/install-rescue-clean.py')
m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)
class Clean(unittest.TestCase):
    def test_session_clear_keeps_public_registry_and_caches(self):
        with tempfile.TemporaryDirectory() as t:
            r=pathlib.Path(t)/'rescue'; r.mkdir()
            for n in ('sessions','quarantine','archive','zwallets'):
                (r/n).mkdir();(r/n/'test').write_text('fixture')
            (r/'current-session.json').write_text('{}')
            outside=r.parent/'cache'; outside.mkdir();(outside/'blocks').touch()
            (r/'external').symlink_to(outside)
            m.clear(r,('zwallets',))
            self.assertEqual([x.name for x in r.iterdir()],['zwallets'])
            self.assertTrue((outside/'blocks').exists())
    def test_public_record_roundtrip_and_reject_secret(self):
        with tempfile.TemporaryDirectory() as t:
            root=pathlib.Path(t)
            p=dict(sessionId='rescue-1-abcdef12',stream='BP',rescueMode='coinbase_production',t3Source='t3example',planHash='a'*64)
            raw=json.dumps(p).encode()
            b=dict(session=p['sessionId'],planHash=p['planHash'],planDigest=hashlib.sha256(raw).hexdigest(),stream='BP',destination='t3example',version=306,threshold=3,height=1,zAddress='zs'+'a'*60,commitments=dict(k1='a'*64,k2='b'*64,k3='c'*64))
            obj=dict(sessionId=p['sessionId'],backup=b)
            m.register(root,raw,obj)
            m.register(root,raw,obj)
            self.assertEqual(m.read(root/'zwallets/BP.json'),b)
            with self.assertRaises(ValueError):m.register(root,raw,dict(obj,secret='never'))
            with self.assertRaises(ValueError):m.register(root,raw,dict(obj,backup=dict(b,secret='never')))
    def test_install_mode(self):
        s=(ROOT/'restart.sh').read_text()
        self.assertIn('--install-clean',s);self.assertIn('--preserve-sessions',s)
        self.assertIn('flock -xn',s)
        self.assertIn('flock -sn',(ROOT/'bin/keyholder-authorize-start.sh').read_text())
        h=(ROOT/'bin/install-rescue-host-clean.sh').read_text()
        self.assertNotIn('docker system prune',h);self.assertNotIn('docker volume prune',h)
        self.assertIn('btcz-chain-bootstrap.tar',h)
if __name__=='__main__': unittest.main()
