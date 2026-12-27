import importlib.util,json,pathlib,tempfile,unittest
from decimal import Decimal
from unittest.mock import patch
ROOT=pathlib.Path(__file__).resolve().parents[1]
spec=importlib.util.spec_from_file_location("shamir315",ROOT/"rescue-image/bin/shamir-recovery.py")
m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)
class RecoveryReturn(unittest.TestCase):
    def run_case(self,case):
        with tempfile.TemporaryDirectory() as tmp:
            root=pathlib.Path(tmp); s=root/"session"; r=root/"ram";s.mkdir();r.mkdir()
            for slot in m.SLOTS:(r/slot).mkdir()
            key="synthetic-not-a-real-spending-key-"*2; z="zs"+"b"*60; dest="t3example"
            tx="a"*64; op="opid-abc123"; sends=[]; balance=Decimal("2")
            p=dict(sessionId="rescue-1-abcdef12",stream="BP",rescueMode="coinbase_production",t3Source=dest,t3Return=dest,transactionPolicy=dict(source=dest,destination=dest,returnLockedToSource=True),redeemDecoded=dict(reqSigs=3,totalKeys=3),planHash="b"*64,zwalletMode="new",zwalletBackup=None,coinbasePlan=dict(batches=[]),feePolicy=dict(returnAllMinusFee=True,feeRateSatByte=1,maxFeeBtcz=0.001,minRelayFeeBtczPerKb=0.00001))
            (s/"plan.hash").write_text(p["planHash"])
            def rpc(method,*args):
                nonlocal balance
                if method=="getblockcount":return 1000
                if method=="z_getnewaddress":return z
                if method=="z_exportkey":return key
                if method=="getblockchaininfo":return dict(blocks=1000,headers=1000,verificationprogress=1)
                if method=="getconnectioncount":return 3
                if method=="z_getoperationstatus":
                    return [dict(id=op,status="failed" if case=="failure" else "success",result=dict(txid=tx))] if args else []
                if method=="z_getbalance":return Decimal("0") if case=="empty" else balance
                if method=="z_sendmany":
                    self.assertTrue((s/"shamir-return-intent.json").exists())
                    self.assertEqual(args,(z,'[{"address":"t3example","amount":1.99997500}]',2,"0.00002500"))
                    sends.append(args)
                    balance=Decimal("0") if case!="residual" else Decimal("0.1")
                    return op
                if method=="gettransaction":return dict(confirmations=1 if case=="unconfirmed" else 2,hex="fake")
                if method=="decoderawtransaction":return dict(txid=tx,vout=[dict(value=Decimal("1.999975"),scriptPubKey=dict(addresses=["t3wrong" if case=="wrong_output" else dest]))])
                raise AssertionError(method)
            with patch.multiple(m,S=s,R=r,M=s/"shamir-manifest.json",GATE=root/"gate"),patch.object(m,"cli",side_effect=rpc),patch.object(m,"import_secret",return_value={"address":z}),patch.object(m.subprocess,"run"),patch.object(m.time,"sleep"):
                (s/"plan.json").write_text(json.dumps(p));m.prepare_reusable()
                b=m.manifest()["backup"];tokens={slot:(r/slot/"offer").read_text() for slot in m.SLOTS}
                m.M.unlink()
                p.update(sessionId="rescue-2-abcdef12",zwalletMode="return",zwalletBackup=b)
                if case=="wrong_destination":p["t3Return"]="t3wrong"
                if case=="fee":p["feePolicy"]["maxFeeBtcz"]=0.000001
                (s/"plan.json").write_text(json.dumps(p))
                if case=="wrong_destination":
                    with self.assertRaises(ValueError):m.prepare_reusable()
                    return
                m.prepare_reusable()
                for slot,t in tokens.items():
                    if case!="missing" or slot!="k3":(r/slot/"recovery").write_text(t)
                if case=="success":
                    self.assertEqual(m.return_only(),0)
                    result=m.read(s/"shamir-return-result.json")
                    self.assertEqual(result["destination"],dest);self.assertEqual(result["confirmations"],2);self.assertTrue(result["zeroBalance"])
                    self.assertTrue((s/"shamir-settled").exists())
                    with self.assertRaises(ValueError):m.return_only()
                    self.assertEqual(len(sends),1)
                else:
                    if case=="empty":self.assertEqual(m.return_only(),3)
                    else:
                        with self.assertRaises(ValueError):m.return_only()
                    self.assertFalse((s/"shamir-settled").exists())
                    self.assertEqual(len(sends),int(case in ("failure","wrong_output","residual","unconfirmed")))
    def test_cases(self):
        for case in ("success","missing","wrong_destination","fee","empty","failure","wrong_output","residual","unconfirmed"):
            with self.subTest(case=case):self.run_case(case)
if __name__=="__main__":unittest.main()
