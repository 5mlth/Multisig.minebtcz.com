import hashlib, importlib.util, json, pathlib, tempfile, unittest
from unittest.mock import patch
from types import SimpleNamespace
ROOT=pathlib.Path(__file__).resolve().parents[1]
spec=importlib.util.spec_from_file_location('clean312',ROOT/'bin/install-rescue-clean.py')
m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)
class Reinstall(unittest.TestCase):
    def fixture(self):
        p=dict(sessionId='rescue-1-abcdef12',stream='BP',rescueMode='coinbase_production',t3Source='t3example',planHash='a'*64)
        raw=json.dumps(p).encode()
        b=dict(session=p['sessionId'],planHash=p['planHash'],planDigest=hashlib.sha256(raw).hexdigest(),stream='BP',destination='t3example',version=306,threshold=3,height=1,zAddress='zs'+'a'*60,commitments=dict(k1='a'*64,k2='b'*64,k3='c'*64))
        return raw,b,dict(sessionId=p['sessionId'],backup=b)
    def test_remote_orphan_already_registered(self):
        raw,b,rec=self.fixture()
        with tempfile.TemporaryDirectory() as t:
            r=pathlib.Path(t);m.register(r,raw,rec)
            with patch.object(m,'R',r),patch.object(m,'output',return_value=json.dumps(rec)) as out,patch.object(m,'run') as run:
                m.preserve_remote_record(['ssh'])
                self.assertNotIn('docker exec',out.call_args.args[-1])
                run.assert_not_called()
    def test_orphan_can_recover_public_record_from_remote_plan(self):
        raw,b,rec=self.fixture()
        with tempfile.TemporaryDirectory() as t:
            r=pathlib.Path(t)
            with patch.object(m,'R',r),patch.object(m,'output',return_value=json.dumps(rec)),patch.object(m,'run',return_value=SimpleNamespace(stdout=raw)):
                m.preserve_remote_record(['ssh'])
                self.assertEqual(m.read(r/'zwallets/BP.json'),b)
    def test_conflicting_record_refused(self):
        raw,b,rec=self.fixture()
        with tempfile.TemporaryDirectory() as t:
            r=pathlib.Path(t);m.register(r,raw,rec)
            rec['backup']=dict(b,zAddress='zs'+'b'*60)
            with patch.object(m,'R',r),patch.object(m,'output',return_value=json.dumps(rec)),patch.object(m,'run') as run:
                with self.assertRaisesRegex(ValueError,'differs'):m.preserve_remote_record(['ssh'])
                run.assert_not_called()
    def test_missing_plan_and_missing_registry_refuse(self):
        raw,b,rec=self.fixture()
        with tempfile.TemporaryDirectory() as t:
            r=pathlib.Path(t)
            with patch.object(m,'R',r),patch.object(m,'output',return_value=json.dumps(rec)),patch.object(m,'run',return_value=SimpleNamespace(stdout=b'{}')):
                with self.assertRaises((ValueError,KeyError)):m.preserve_remote_record(['ssh'])
                self.assertFalse((r/'zwallets/BP.json').exists())
    def test_clean_default_and_remote_preflight(self):
        s=(ROOT/'restart.sh').read_text()
        self.assertIn('  "") install_clean=1 ;;',s)
        c=(ROOT/'bin/install-rescue-clean.py').read_text()
        self.assertIn('if not hosts and registered:',c)
        self.assertLess(c.index('        preserve_remote_record(ssh)'),c.index("run('docker','compose','stop'"))
    def test_dashboard_distinguishes_missing_pointer_from_missing_plan(self):
        spec=importlib.util.spec_from_file_location('reader312',ROOT/'bin/rescue-session-read-root.py')
        reader=importlib.util.module_from_spec(spec);spec.loader.exec_module(reader)
        with patch.object(reader.os,'geteuid',return_value=0),patch.object(reader.sys,'argv',['reader','view']),patch.object(reader,'get',side_effect=FileNotFoundError),patch('builtins.print') as emit:
            reader.main()
            self.assertEqual(json.loads(emit.call_args.args[0])['status']['phase'],'idle')
        pointer={'sessionId':'rescue-1-abcdef12','plan':{}}
        with patch.object(reader.os,'geteuid',return_value=0),patch.object(reader.sys,'argv',['reader','view']),patch.object(reader,'get',side_effect=[pointer,FileNotFoundError]):
            with self.assertRaises(FileNotFoundError):reader.main()
if __name__=='__main__':unittest.main()

