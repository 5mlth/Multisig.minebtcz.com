import pathlib,sys,tempfile,unittest
from unittest.mock import Mock
root=pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0,str(root/'bridge'))
import worker as w
from bridge_store import init,db,now
REF='a'*32; PAY='t1'+'A'*33; DEST='t1'+'B'*33; TX='b'*64; RETURN='c'*64
class Refund(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        w.PATH=pathlib.Path(self.tmp.name)/'bridge.sqlite';init(w.PATH)
        with db(w.PATH) as c:
            c.execute("INSERT INTO invoices(id,sender,sender_fp,recipient,recipient_fp,destination,inbox,body,email,created,status,payment,amount,fee) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",(REF,'discord:123','fp','K1','fp','z','z','test',0,now(),'refund-pending',PAY,1001,1000))
            c.execute("INSERT INTO discord_refunds(id,destination,total,fee,status,created,updated) VALUES(?,?,?,?,?,?,?)",(REF,DEST,100100000000,1000,'requested',now(),now()))
        self.coin={'address':PAY,'spendable':True,'amount':1001,'confirmations':2,'txid':TX,'vout':0,'scriptPubKey':'abc'}
        self.out={'value':1001,'confirmations':2,'coinbase':False,'scriptPubKey':{'addresses':[PAY],'hex':'abc'}}
        self.decoded={'txid':RETURN,'vin':[{'txid':TX,'vout':0}],'vout':[{'value':1000.99999,'scriptPubKey':{'addresses':[DEST]}}]}
        def rpc(method,*args):
            if method=='validateaddress': return {'isvalid':True,'ismine':args[0]==PAY}
            return {'listunspent':[self.coin],'listlockunspent':[],'z_getoperationstatus':[],'gettxout':self.out,'createrawtransaction':'raw','signrawtransaction':{'complete':True,'hex':'signed'},'decoderawtransaction':self.decoded,'sendrawtransaction':RETURN,'gettransaction':{'confirmations':2}}[method]
        self.rpc=Mock(side_effect=rpc)
    def status(self):
        with db(w.PATH) as c: return c.execute('SELECT status FROM discord_refunds').fetchone()[0]
    def approve(self):
        with db(w.PATH) as c: c.execute("UPDATE discord_refunds SET status='approved'")
    def test_no_approval_no_rpc(self):
        w.process_refunds(self.rpc,2); self.rpc.assert_not_called()
    def test_confirmations_and_once(self):
        self.approve();self.coin['confirmations']=1;w.process_refunds(self.rpc,2)
        self.assertEqual(self.status(),'approved')
        self.coin['confirmations']=2;w.process_refunds(self.rpc,2)
        self.assertEqual(self.status(),'broadcasted')
        w.process_refunds(self.rpc,2)
        self.assertEqual(sum(x.args[0]=='sendrawtransaction' for x in self.rpc.call_args_list),1)
        self.rpc.assert_any_call('createrawtransaction',[{'txid':TX,'vout':0}],{DEST:1000.99999})
        w.track_refunds(self.rpc,2);self.assertEqual(self.status(),'refunded')
    def test_extra_output_rejected(self):
        self.approve();self.decoded['vout'].append(self.decoded['vout'][0])
        w.process_refunds(self.rpc,2)
        self.assertEqual(self.status(),'review')
        self.assertFalse(any(x.args[0]=='sendrawtransaction' for x in self.rpc.call_args_list))
    def test_changed_amount_rejected(self):
        self.approve();self.coin['amount']=1002;w.process_refunds(self.rpc,2)
        self.assertEqual(self.status(),'review')
        self.assertFalse(any(x.args[0]=='sendrawtransaction' for x in self.rpc.call_args_list))
    def test_ambiguous_never_resends(self):
        self.approve();orig=self.rpc.side_effect
        def fail(method,*args):
            if method=='sendrawtransaction': raise TimeoutError()
            return orig(method,*args)
        self.rpc.side_effect=fail
        w.process_refunds(self.rpc,2);self.assertEqual(self.status(),'review')
        w.process_refunds(self.rpc,2)
        self.assertEqual(sum(x.args[0]=='sendrawtransaction' for x in self.rpc.call_args_list),1)
        w.track_refunds(self.rpc,2);self.assertEqual(self.status(),'refunded')
if __name__=='__main__':unittest.main()
