import tempfile, pathlib, unittest
from unittest.mock import patch
import bridge_store as b
import worker
DEST='zs1'+'q'*75
INBOX='zs1'+'p'*75
PAY='t1'+'A'*33
TX='a'*64
class Fake:
    def __init__(self): self.coins=[]; self.notes=[]; self.sends=[]; self.fail=False; self.pool=[]; self.views={}; self.confirmed={}
    def __call__(self,m,*a):
        if m=='z_validateaddress':return {'isvalid':True,'type':'sapling','ismine':False}
        if m=='z_getnewaddress':return INBOX
        if m=='getnewaddress':return PAY
        if m=='validateaddress':return {'isvalid':True,'ismine':True}
        if m=='listunspent':return self.coins
        if m=='z_sendmany':
            self.sends.append(a)
            if self.fail:raise TimeoutError()
            return 'opid-1'
        if m=='z_getoperationstatus':return [{'status':'success','result':{'txid':TX}}]
        if m=='z_listreceivedbyaddress':return self.notes
        if m=='getrawmempool':return self.pool
        if m=='z_viewtransaction':return {'outputs':self.views.get(a[0],[])}
        if m=='gettransaction':return {'confirmations':self.confirmed.get(a[0],1 if any(n['txid']==a[0] for n in self.notes) else 0)}
        raise AssertionError(m)
class Test(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.path=pathlib.Path(self.tmp.name)/'bridge.sqlite';b.init(self.path)
        self.patch=patch.object(worker,'PATH',self.path);self.patch.start();self.rpc=Fake()
        self.users={'A':1,'B':2}
        with b.db(self.path) as c:c.executemany('INSERT INTO identities VALUES(?,?,?)',[(u,u,b.now()) for u in self.users])
        self.action('B','contact',{'destination':DEST});self.cycle()
    def tearDown(self):self.patch.stop();self.tmp.cleanup()
    def action(self,u,r,d):return b.mutate(self.path,u,u,r,d,self.users,lambda u:u,lambda u:True)
    def cycle(self):worker.process(self.rpc,1,10000,2);worker.reception(self.rpc,True)
    def invoice(self):
        ref=self.action('A','invoice',{'user':'B','body':'Hello','email':True})['id'];self.cycle();return ref
    def row(self,id):
        with b.db(self.path) as c:return dict(c.execute('SELECT * FROM invoices WHERE id=?',(id,)).fetchone())
    def test_privacy(self):
        a=b.state(self.path,'A','A',self.users,lambda u:u);self.assertNotIn(DEST,str(a));self.assertNotIn(INBOX,str(a));self.assertTrue(a['contacts'][1]['ready'])
        self.assertEqual(b.state(self.path,'B','B',self.users,lambda u:u)['own']['inbox'],INBOX)
    def test_payment_and_reply(self):
        ref=self.invoice();self.assertEqual(self.row(ref)['status'],'awaiting')
        self.rpc.coins=[{'address':PAY,'amount':'0.00010001','confirmations':0}];self.cycle();self.assertEqual(self.row(ref)['status'],'confirming');self.assertFalse(self.rpc.sends)
        self.rpc.coins[0]['confirmations']=2;self.cycle();self.assertEqual(self.row(ref)['status'],'submitted')
        self.cycle();self.assertEqual(self.row(ref)['status'],'sent')
        memo=bytes.fromhex(self.rpc.sends[0][1][0]['memo']).decode();token=memo.split('BTCZ-REPLY ')[1].split('\n')[0]
        self.rpc.notes=[{'txid':'b'*64,'outindex':0,'memo':('BTCZ-REPLY '+token+'\nHello back').encode().hex()}];self.cycle();self.cycle()
        with b.db(self.path) as c:self.assertEqual([tuple(r) for r in c.execute('SELECT user,body,status,auth FROM inbound')],[('B','Hello back','approved','reply-code')])
        self.rpc.notes[0]['outindex']=1;self.cycle()
        with b.db(self.path) as c:self.assertEqual(c.execute("SELECT count(*) FROM inbound WHERE auth='inbox-associated'").fetchone()[0],1)
        self.assertEqual(len(self.rpc.sends),1)
    def test_overpayment_and_timeout(self):
        ref=self.invoice();self.rpc.coins=[{'address':PAY,'amount':'0.00010002','confirmations':2}];self.cycle();self.assertEqual(self.row(ref)['status'],'manual-review');self.assertFalse(self.rpc.sends)
        ref=self.invoice();self.rpc.coins[0]['amount']='0.00010001';self.rpc.fail=True;self.cycle();self.cycle();self.assertEqual(self.row(ref)['status'],'manual-review');self.assertEqual(len(self.rpc.sends),1)
    def test_mempool_then_confirmation_and_duplicate(self):
        tx='c'*64
        self.rpc.pool=[tx]
        self.rpc.views[tx]=[{'address':INBOX,'type':'sapling','outgoing':False,'output':0,'memoStr':'hey!'}]
        self.cycle();self.cycle()
        with b.db(self.path) as c:
            self.assertEqual([tuple(r) for r in c.execute('SELECT user,body,status,auth,chain_state,confirmations FROM inbound')],[('B','hey!','approved','inbox-associated','mempool',0)])
        self.rpc.pool=[]
        self.cycle()
        with b.db(self.path) as c:self.assertEqual(c.execute('SELECT chain_state FROM inbound').fetchone()[0],'not-seen')
        self.rpc.notes=[{'txid':tx,'outindex':0,'memo':b'hey!'.hex()}]
        self.rpc.confirmed[tx]=1
        self.cycle();self.cycle()
        with b.db(self.path) as c:self.assertEqual([tuple(r) for r in c.execute('SELECT chain_state,confirmations FROM inbound')],[('confirmed',1)])
    def test_direct_one_time_code(self):
        token=self.action('B','code',{})['prefix']
        memo=token+'\nverified test'
        self.rpc.notes=[{'txid':'d'*64,'outindex':0,'memo':memo.encode().hex()},{'txid':'e'*64,'outindex':0,'memo':memo.encode().hex()}]
        self.cycle()
        with b.db(self.path) as c:
            self.assertEqual([tuple(r) for r in c.execute('SELECT body,auth FROM inbound ORDER BY rowid')],[('verified test','reply-code'),('verified test','inbox-associated')])
            self.assertEqual(c.execute('SELECT count(*) FROM direct_codes').fetchone()[0],0)
    def test_inbox_only_and_disable(self):
        with b.db(self.path) as c:c.execute('UPDATE contacts SET updated=0 WHERE user="B"')
        self.action('B','contact',{'destination':''});self.cycle()
        self.assertEqual(b.state(self.path,'B','B',self.users,lambda u:u)['own']['status'],'inbox-only')
        with b.db(self.path) as c:c.execute('UPDATE contacts SET updated=0 WHERE user="B"')
        self.action('B','contact',{'destination':'','disable':True});self.cycle()
        self.assertEqual(b.state(self.path,'B','B',self.users,lambda u:u)['own']['status'],'disabled')
    def test_stale_identity_blocks_payment(self):
        with b.db(self.path) as c:c.execute("UPDATE identities SET fp='new' WHERE user='B'")
        ref=self.invoice();self.cycle();self.assertEqual(self.row(ref)['status'],'manual-review')
if __name__=='__main__':unittest.main()
