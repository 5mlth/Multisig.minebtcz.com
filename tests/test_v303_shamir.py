import importlib.util, io, json, os, pathlib, tempfile, unittest
from unittest.mock import patch
ROOT=pathlib.Path(__file__).resolve().parents[1]
spec=importlib.util.spec_from_file_location("shamir",ROOT/"rescue-image/bin/shamir-recovery.py")
mod=importlib.util.module_from_spec(spec);spec.loader.exec_module(mod)
class ShamirTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.s=pathlib.Path(self.tmp.name); self.r=self.s/"ram";self.r.mkdir()
        for slot in mod.SLOTS:
            (self.r/slot).mkdir()
            (self.s/"inbox"/slot).mkdir(parents=True)
        self.p={"sessionId":"rescue-test","planHash":"a"*64,"rescueMode":"coinbase_production","t3Source":"t3Test","t3Return":"t3Test","transactionPolicy":{"destination":"t3Test","returnLockedToSource":True},"redeemDecoded":{"reqSigs":3,"totalKeys":3}}
        (self.s/"plan.json").write_text(json.dumps(self.p));(self.s/"plan.hash").write_text(self.p["planHash"])
        self.env=patch.multiple(mod,S=self.s,R=self.r,M=self.s/"shamir-manifest.json");self.env.start()
        self.key="secret-test-value-"+("x"*80);self.z="zsTestAddress"
        self.rpc=patch.object(mod,"cli",side_effect=lambda method,*args: {"getblockcount":12345,"z_getnewaddress":self.z,"z_exportkey":self.key}[method]);self.rpc.start()
    def tearDown(self):self.rpc.stop();self.env.stop();self.tmp.cleanup()
    def test_math(self):
        for length in (1,32,128,512):
            for _ in range(20):
                k=os.urandom(length); shares=mod.split(k)
                self.assertEqual(mod.combine(dict(enumerate(shares,1))),k)
        with self.assertRaises(ValueError):mod.combine({1:b'a',2:b'b'})
    def test_provision_verify_and_gate(self):
        mod.provision(); m=mod.manifest()
        self.assertNotIn(self.key,mod.M.read_text())
        shares={}
        for i,s in enumerate(mod.SLOTS,1):
            token=(self.r/s/"offer").read_text()
            shares[i]=mod.verify(token,s,m)
            self.assertNotIn(self.key,token)
            with self.assertRaises(ValueError):mod.verify(token,mod.SLOTS[i%3],m)
            with self.assertRaises(ValueError):mod.verify(token[:-1]+"!",s,m)
            with patch("sys.stdin",io.StringIO(token+"\n")),patch("sys.stdout",io.StringIO()):
                mod.prompt(s)
            (self.s/"inbox"/s/"privkey").touch()
            self.assertFalse(mod.ready())
        self.assertFalse(mod.ready());self.assertEqual(mod.combine(shares).decode(),self.key)
        (self.r/"k2"/"confirmed").write_text("wrong")
        self.assertFalse(mod.ready())
    def test_plan_binding(self):
        mod.provision(); self.p["transactionPolicy"]["destination"]="t3Other"
        (self.s/"plan.json").write_text(json.dumps(self.p))
        with self.assertRaises(ValueError):mod.manifest()
    def test_recovery_validates_imported_address(self):
        mod.provision()
        for slot in mod.SLOTS:
            token=(self.r/slot/"offer").read_text()
            with patch("sys.stdin",io.StringIO(token+"\n")),patch("sys.stdout",io.StringIO()):
                mod.prompt(slot,True)
        with patch.object(mod,"import_secret",return_value={"address":"zsOther"}):
            with self.assertRaises(ValueError):mod.recover_key()
        with patch.object(mod,"import_secret",return_value={"address":self.z}) as rpc:
            mod.recover_key();rpc.assert_called_once_with(self.key,12245)
        self.assertFalse(any((self.r/s/"recovery").exists() for s in mod.SLOTS))
    def test_durable_guards(self):
        watchdog=(ROOT/"rescue-image/bin/rescue-watchdog.sh").read_text()
        for stage,rpc in [('shield','z_shieldcoinbase'),('return','z_sendmany')]:
            self.assertLess(watchdog.index('shamir_marker "shamir-'+stage+'-'),watchdog.index('="$($BTCZCLI -datadir="$DATADIR" '+rpc))
        self.assertLess(watchdog.index('python3 "$SHAMIR" ready'),watchdog.index('importprivkey "$KEY"'))
        self.assertLess(watchdog.index('shamir_wait_tx "$RETURN_TX"'),watchdog.index('shamir_marker shamir-settled'))
        self.assertIn('shamir_return_needs_reconciliation',(ROOT/"rescue-image/bin/shamir-flow.sh").read_text())
        self.assertIn('shamir-manifest.json',(ROOT/"rescue-image/bin/purge-sensitive-session.sh").read_text())
        self.assertIn('rescue-host-layout.sh',(ROOT/"bin/remote-host-orchestrator.sh").read_text())
        self.assertIn('HOST_LAYOUT_PLAN_PRESENT',(ROOT/"bin/rescue-host-layout.sh").read_text())
        self.assertIn('HOST_LAYOUT_CONTAINER_PRESENT',(ROOT/"bin/rescue-host-layout.sh").read_text())
if __name__=="__main__":unittest.main()
