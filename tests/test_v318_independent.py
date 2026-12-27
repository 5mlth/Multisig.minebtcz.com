import importlib.util,json,pathlib,subprocess,tempfile,unittest
from unittest.mock import patch
ROOT=pathlib.Path(__file__).resolve().parents[1]
spec=importlib.util.spec_from_file_location("shamir318",ROOT/"rescue-image/bin/shamir-recovery.py")
m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)

class Independent(unittest.TestCase):
    def test_early_deposit_then_global_gate(self):
        with tempfile.TemporaryDirectory() as tmp:
            s=pathlib.Path(tmp);r=s/"ram";r.mkdir()
            for slot in m.SLOTS:(r/slot).mkdir()
            p=dict(sessionId="rescue-123-abcdef12",stream="BP",rescueMode="coinbase_production",t3Source="t3example",t3Return="t3example",transactionPolicy=dict(destination="t3example",returnLockedToSource=True),redeemDecoded=dict(reqSigs=3,totalKeys=3),planHash="a"*64,zwalletMode="new")
            (s/"plan.json").write_text(json.dumps(p));(s/"plan.hash").write_text(p["planHash"])
            def rpc(method,*args):
                return {"getblockcount":12345,"z_getnewaddress":"zs"+"a"*60,"z_exportkey":"fixture-not-real-"*4,"getblockchaininfo":dict(blocks=12345,headers=12345,verificationprogress=1),"getconnectioncount":4,"z_getbalance":0}[method]
            with patch.multiple(m,S=s,R=r,M=s/"shamir-manifest.json",GATE=s/"gate"),patch.object(m,"cli",side_effect=rpc):
                m.prepare_reusable()
                manifest=m.manifest()
                for slot in m.SLOTS:
                    self.assertFalse(m.slot_ready(slot))
                    token=(r/slot/"offer").read_text()
                    m.verify(token,slot,manifest)
                    m.atom(r/slot/"confirmed",m.sha(token.encode()).encode())
                    self.assertTrue(m.slot_ready(slot))
                    m.atom(r/slot/"privkey",b"fixture-not-a-real-key\n",0o600)
                    self.assertTrue(m.pending_key(slot))
                    # Even with all three submissions, no import before global gate.
                    self.assertFalse(m.ready())
                m.unlock_reusable()
                self.assertEqual(m.GATE.read_text(),manifest["planDigest"])
                # Model root-owned gate in non-root test harness.
                with patch.object(m,"gate_verified",return_value=True):
                    self.assertTrue(m.ready())
                    (r/"k3"/"privkey").unlink()
                    self.assertFalse(m.ready())
                    m.atom(r/"k3"/"privkey",b"fixture-not-a-real-key\n",0o600)
                    (r/"k2"/"privkey").chmod(0o644)
                    self.assertFalse(m.ready())
                    (r/"k2"/"privkey").chmod(0o600)
                    (s/"shutdown.requested").touch()
                    self.assertFalse(m.ready())
    def test_local_confirmation_independent(self):
        helper=ROOT/"rescue-image/bin/keyholder-review.sh"
        with tempfile.TemporaryDirectory() as tmp:
            p=pathlib.Path(tmp)/"plan.json";p.write_text('{"zwalletMode":"new"}')
            script=r'''source "$1"; SESSION_DIR="$2"; PLAN_FILE="$2/plan.json"; KH=k1
review_plan_unchanged(){ return 0; }
python3(){ [[ "$*" == *"slot-ready k1" ]]; }
review_local_backup_ready'''
            self.assertEqual(subprocess.run(["bash","-c",script,"_",str(helper),tmp]).returncode,0)
            for mode in ("return","verify"):
                p.write_text(json.dumps({"zwalletMode":mode}))
                self.assertNotEqual(subprocess.run(["bash","-c",script,"_",str(helper),tmp]).returncode,0)
    def test_receiver_and_executor_order(self):
        src=(ROOT/"rescue-image/bin/enter-privkey.sh").read_text()
        self.assertNotIn("review_wait_signing_gate",src)
        self.assertIn('OUT="/dev/shm/btcz-shamir/$KH/privkey"',src)
        self.assertLess(src.index("Recovery fragment received. Session closed."),src.index("review_local_backup_ready"))
        self.assertLess(src.index("review_local_backup_ready"),src.index("IFS= read -rs PRIVKEY"))
        self.assertLess(src.index("&& ! review_local_backup_ready"),src.index('printf "%s\\n" "$PRIVKEY"'))
        watchdog=(ROOT/"rescue-image/bin/rescue-watchdog.sh").read_text()
        self.assertLess(watchdog.index('python3 "$SHAMIR" unlock-reusable'),watchdog.index('python3 "$SHAMIR" ready'))
        self.assertLess(watchdog.index('python3 "$SHAMIR" ready'),watchdog.index('importprivkey "$KEY"'))
        self.assertIn('/dev/shm/btcz-shamir/$slot/privkey',watchdog)
if __name__=="__main__":unittest.main()
