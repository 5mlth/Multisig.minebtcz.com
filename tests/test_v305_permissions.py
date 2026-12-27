import importlib.util, json, pathlib, tarfile, io, unittest
from unittest.mock import patch
ROOT=pathlib.Path(__file__).resolve().parents[1]
spec=importlib.util.spec_from_file_location("reader",ROOT/"bin/rescue-session-read-root.py")
reader=importlib.util.module_from_spec(spec); spec.loader.exec_module(reader)
class PermissionTests(unittest.TestCase):
    def test_current_projection_and_export(self):
        sid="rescue-123-aabbccdd"; folder=reader.BASE/"sessions"/sid
        plan={"sessionId":sid,"stream":"BP","rescueMode":"coinbase_production","planHash":"a"*64,"customSshQuorum":{"token":"secret-test"}}
        data={reader.BASE/"current-session.json":json.dumps({"sessionId":sid,"plan":plan}).encode(),
              reader.BASE/"status.json":json.dumps({"sessionId":sid,"phase":"prepared","resetPin":"test-pin"}).encode(),
              folder/"plan.json":json.dumps(plan).encode(),folder/"plan.hash":b"a"*64,
              folder/"start-authorized.json":json.dumps({"sessionId":sid,"ok":True,"stream":"BP","dedicatedHost":"HOLDER1"}).encode()}
        for slot in ("k1","k2","k3","keyholder"): data[folder/"ssh"/slot/"authorized_keys"]=b"ssh-ed25519 AAAA test\n"
        class Output: buffer=io.BytesIO()
        with patch.object(reader,"get_bytes",side_effect=lambda p:data[p] if p.name!="host-cleaned.json" else (_ for _ in ()).throw(FileNotFoundError(p))):
            self.assertEqual(reader.current()[0],sid)
            view=json.dumps(reader.view(sid,folder,plan))
            self.assertNotIn("secret-test",view);self.assertNotIn("test-pin",view)
            with patch.object(reader.sys,"stdout",Output): reader.package(sid,folder,plan)
            with tarfile.open(fileobj=io.BytesIO(Output.buffer.getvalue())) as t:
                self.assertEqual(set(t.getnames()),{"plan.json","plan.hash","start-authorized.json",*["ssh/"+s+"/authorized_keys" for s in ("k1","k2","k3","keyholder")]})
            data[reader.BASE/"current-session.json"]=json.dumps({"sessionId":"rescue-999-aabbccdd","plan":plan}).encode()
            with self.assertRaises((ValueError,KeyError)):reader.current()
    def test_host_boundary_and_install(self):
        entry=(ROOT/"rescue-image/bin/entrypoint.sh").read_text()
        self.assertLess(entry.index("COINBASE_REQUIRES_DEDICATED_HOST"),entry.index("/rescue/bin/purge-sensitive-session.sh"))
        self.assertIn('BTCZ_DEDICATED_RESCUE_HOST: "1"',(ROOT/"bin/build-dedicated-host-package.sh").read_text())
        self.assertIn("if not dedicated_host()", (ROOT/"rescue-image/bin/shamir-recovery.py").read_text())
        restart=(ROOT/"restart.sh").read_text()
        self.assertIn('chmod 0700 "$PROJECT_DIR/data/rescue"',restart)
        self.assertNotIn("rm -f data/rescue/current-session.json",restart)
        self.assertIn("CURRENT_RESCUE_REQUIRES_REVIEW",(ROOT/"server.js").read_text())
