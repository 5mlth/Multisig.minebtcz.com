import importlib.util, json, pathlib, tempfile, unittest, hashlib, os, subprocess
from unittest.mock import patch
ROOT=pathlib.Path(__file__).resolve().parents[1]
spec=importlib.util.spec_from_file_location('shamir306',ROOT/'rescue-image/bin/shamir-recovery.py')
m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)
class Reuse(unittest.TestCase):
    def test_new_and_restore_same_wallet(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp=pathlib.Path(tmp)
            rawkey='test-fixture-not-a-real-spending-key-'*2
            z='zs'+'a'*60
            current={}
            def rpc(method,*args):
                if method=='getblockcount':return 12345
                if method=='z_getnewaddress':return z
                if method=='z_exportkey':return rawkey
                if method=='getblockchaininfo':return dict(blocks=12345,headers=12345,verificationprogress=1)
                if method=='getconnectioncount':return 4
                if method=='z_getbalance':return 0
                raise AssertionError(method)
            def make(i,backup=None):
                s=tmp/f's{i}';r=tmp/f'r{i}';s.mkdir();r.mkdir()
                for slot in m.SLOTS:(r/slot).mkdir()
                p=dict(sessionId=f'rescue-{i}-abcdef12',stream='BP',rescueMode='coinbase_production',t3Source='t3example',t3Return='t3example',transactionPolicy=dict(destination='t3example',returnLockedToSource=True),redeemDecoded=dict(reqSigs=3,totalKeys=3),planHash='a'*64,zwalletMode='reuse',zwalletBackup=backup)
                (s/'plan.json').write_text(json.dumps(p));(s/'plan.hash').write_text(p['planHash'])
                return s,r,p
            s,r,p=make(1)
            with patch.multiple(m,S=s,R=r,M=s/'shamir-manifest.json',GATE=tmp/'gate1'),patch.object(m,'cli',side_effect=rpc):
                m.prepare_reusable();manifest=m.manifest();backup=manifest['backup']
                tokens={slot:(r/slot/'offer').read_text() for slot in m.SLOTS}
                self.assertFalse(m.slot_ready("k1"))
                with self.assertRaises(ValueError):m.unlock_reusable()
                self.assertFalse(m.GATE.exists())
                for slot,token in tokens.items():
                    self.assertTrue(m.verify(token,slot,manifest))
                    (r/slot/'confirmed').write_text(m.sha(token.encode()))
                    self.assertTrue(m.slot_ready(slot))
                m.unlock_reusable()
                self.assertTrue(m.GATE.exists())
                self.assertFalse(any((r/slot/'offer').exists() for slot in m.SLOTS))
                self.assertNotIn(rawkey,(s/'zwallet-public.json').read_text())
                self.assertNotIn(tokens['k1'],(s/'zwallet-public.json').read_text())
            s,r,p=make(2,backup)
            with patch.multiple(m,S=s,R=r,M=s/'shamir-manifest.json',GATE=tmp/'gate2'),patch.object(m,'cli',side_effect=rpc),patch.object(m,'import_secret',return_value={'address':z}) as import_key:
                m.prepare_reusable();self.assertEqual(m.manifest()['zAddress'],z)
                self.assertFalse(any((r/slot/'offer').exists() for slot in m.SLOTS))
                with self.assertRaises(ValueError):m.verify(tokens['k1'],'k2',m.manifest())
                with self.assertRaises(ValueError):m.validate_backup(backup,'ZF','t3example')
                for slot,token in tokens.items():
                    (r/slot/'recovery').write_text(token)
                    self.assertTrue(m.slot_ready(slot))
                m.unlock_reusable()
                import_key.assert_called_once_with(rawkey,12245)
                self.assertTrue(all(m.slot_ready(s) for s in m.SLOTS))
                self.assertTrue(m.GATE.exists())
                self.assertEqual(json.loads((s/'zwallet-public.json').read_text())['backup'],backup)
                self.assertFalse(any((r/slot/'recovery').exists() for slot in m.SLOTS))
    def test_registry_rejects_private_extra_fields(self):
        script="""const assert=require('assert');const r=require('./bin/zwallet-registry');const b={session:'rescue-1-abcdef12',planHash:'a'.repeat(64),planDigest:'b'.repeat(64),destination:'t3example',version:306,threshold:3,height:1,zAddress:'zs'+'a'.repeat(60),stream:'BP',commitments:{k1:'a'.repeat(64),k2:'b'.repeat(64),k3:'c'.repeat(64)}};assert.deepStrictEqual(r.schema(b,'BP','t3example'),b);assert.throws(()=>r.schema({...b,secret:'test'},'BP','t3example'));assert.throws(()=>r.schema(b,'ZF','t3example'));"""
        subprocess.run(['node','-e',script],cwd=ROOT,check=True)
    def test_no_generic_volume_deletion(self):
        p=(ROOT/'bin/build-dedicated-host-package.sh').read_text()
        self.assertNotIn('docker volume rm "$v"',p)
        self.assertIn('COMPOSE_PROJECT_NAME="btcz-$SID"',p)
        self.assertIn('EXISTING_SESSION_VOLUME',p)
        q=(ROOT/'bin/quarantine-host-rescue.sh').read_text()
        self.assertIn('docker rm "$name"',q)
        self.assertNotIn('docker rm -v "$name"',q)
if __name__=='__main__': unittest.main()
