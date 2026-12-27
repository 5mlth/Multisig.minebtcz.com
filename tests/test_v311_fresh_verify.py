import importlib.util, json, pathlib, tempfile, unittest
from unittest.mock import patch
ROOT=pathlib.Path(__file__).resolve().parents[1]
spec=importlib.util.spec_from_file_location("shamir311",ROOT/"rescue-image/bin/shamir-recovery.py")
m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)

class FreshVerify(unittest.TestCase):
    def test_independent_rebuild_and_funded_hold(self):
        with tempfile.TemporaryDirectory() as td:
            root=pathlib.Path(td)
            secret="synthetic-test-secret-never-a-real-key-"*2
            z="zs"+"a"*60
            calls=[]
            balance=0
            def rpc(method,*args):
                calls.append(method)
                if method=="getblockcount": return 1000
                if method=="z_getnewaddress": return z
                if method=="z_exportkey": return secret
                if method=="getblockchaininfo": return dict(blocks=1000,headers=1000,verificationprogress=1)
                if method=="getconnectioncount": return 2
                if method=="z_getbalance": return balance
                raise AssertionError(method)
            def setup(i,mode,backup):
                s=root/f"s{i}";r=root/f"r{i}";s.mkdir();r.mkdir()
                for slot in m.SLOTS:(r/slot).mkdir()
                plan=dict(sessionId=f"rescue-{i}-abcdef12",stream="BP",rescueMode="coinbase_production",
                    t3Source="t3example",t3Return="t3example",transactionPolicy=dict(destination="t3example",returnLockedToSource=True),
                    redeemDecoded=dict(reqSigs=3,totalKeys=3),planHash="a"*64,zwalletMode=mode,zwalletBackup=backup)
                (s/"plan.json").write_text(json.dumps(plan));(s/"plan.hash").write_text(plan["planHash"])
                return patch.multiple(m,S=s,R=r,M=s/"shamir-manifest.json",GATE=root/f"gate{i}")
            with setup(1,"reuse",None),patch.object(m,"cli",side_effect=rpc):
                m.prepare_reusable()
                original=m.manifest()["backup"]
                tokens={slot:(m.R/slot/"offer").read_text() for slot in m.SLOTS}
            for i,balance in ((2,0),(3,12)):
                calls.clear()
                with setup(i,"verify",original),patch.object(m,"cli",side_effect=rpc),patch.object(m,"import_secret",return_value={"address":z}) as importer:
                    m.prepare_reusable()
                    self.assertEqual(m.manifest()["zAddress"],z)
                    self.assertFalse(any((m.R/s/"offer").exists() for s in m.SLOTS))
                    with self.assertRaises(ValueError):m.verify_only()
                    for slot,t in tokens.items():(m.R/slot/"recovery").write_text(t)
                    with self.assertRaises(ValueError):m.unlock_reusable()
                    self.assertFalse(m.ready())
                    self.assertEqual(m.verify_only(),0 if balance==0 else 3)
                    self.assertFalse(m.GATE.exists())
                    importer.assert_called_once_with(secret,900)
                    self.assertFalse(any((m.R/s/"recovery").exists() for s in m.SLOTS))
                    self.assertEqual(json.loads((m.S/"zwallet-public.json").read_text())["backup"],original)
                    self.assertNotIn(secret,(m.S/"zwallet-public.json").read_text())
                    self.assertNotIn("z_getnewaddress",calls)
                    self.assertNotIn("z_sendmany",calls)
            with setup(4,"verify",None),patch.object(m,"cli",side_effect=AssertionError("No RPC expected")):
                with self.assertRaises(ValueError):m.prepare_reusable()
    def test_deployment_and_admission_guards(self):
        s=(ROOT/"server.js").read_text()
        self.assertIn("ZWALLET_PUBLIC_BACKUP_REQUIRED",s)
        self.assertIn('if (verifyBackup) {',s)
        self.assertIn('batches:[],totalDetectedCoinbaseUtxos:0',s)
        w=(ROOT/"rescue-image/bin/rescue-watchdog.sh").read_text()
        self.assertLess(w.index('shamir_verify_only'),w.index('then shamir_recover; fi'))
        flow=(ROOT/"rescue-image/bin/shamir-flow.sh").read_text().split('shamir_verify_only(){',1)[1]
        self.assertNotIn("z_sendmany",flow)
        self.assertNotIn("unlock-reusable",flow)
        self.assertIn("3) shamir_hold shamir_backup_verified_funded",flow)
        jail=(ROOT/"bin/keyholder-authorize-start.sh").read_text()
        self.assertIn("dedicated_start_rescue_wizard_v130 verify",jail)
        self.assertIn("5) Recover interrupted rescue",jail)
        self.assertIn("Deploy package over WireGuard",jail)
if __name__=="__main__":unittest.main()
