import pathlib,sys,tempfile,unittest
from unittest.mock import Mock
root=pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0,str(root/'bridge'))
import worker as w
from bridge_store import init,db,now
INBOX='zs1'+'q'*75
DEST='zs1'+'p'*75
TOKEN='a'*32
ATTEMPT='b'*32
class PlainReply(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        w.PATH=pathlib.Path(self.tmp.name)/'bridge.sqlite';init(w.PATH)
        with db(w.PATH) as c:
            c.execute("INSERT INTO identities VALUES(?,?,?)",('K1','fp',now()))
            c.execute("INSERT INTO contacts(user,fp,destination,inbox,status,updated) VALUES(?,?,?,?,?,?)",('K1','fp',DEST,INBOX,'ready',now()))
            c.execute("INSERT INTO inboxes VALUES(?,?,?,1)",(INBOX,'K1','fp'))
    def test_discord_memo_no_code_and_limit(self):
        r={'sender':'discord:100000000000000101','body':'é'*140,'inbox':INBOX}
        memo,until=w.contact_memo(r,TOKEN,now())
        self.assertNotIn(TOKEN,memo);self.assertNotIn('BTCZ-REPLY',memo)
        self.assertIn('Reply to '+INBOX,memo)
        self.assertIn('shared General chat',memo)
        self.assertLessEqual(len(memo.encode()),512)
        self.assertIsNone(until)
    def test_legacy_reference_preserved(self):
        stamp=now();memo,until=w.contact_memo({'sender':'K2','body':'Hi','inbox':INBOX},TOKEN,stamp)
        self.assertIn('BTCZ-REPLY '+TOKEN,memo)
        self.assertEqual(until,stamp+30*86400)
    def test_inbound_just_message(self):
        inbox={'address':INBOX,'user':'K1','fp':'fp'}
        note={'memo':'Reçu merci!'.encode().hex()}
        w.record_note(inbox,'a'*64,note,0,'mempool',0)
        w.record_note(inbox,'a'*64,note,0,'confirmed',1)
        with db(w.PATH) as c:
            rows=c.execute("SELECT * FROM inbound").fetchall()
            self.assertEqual(len(rows),1)
            self.assertEqual(rows[0]['body'],'Reçu merci!')
            self.assertEqual(rows[0]['status'],'approved')
            self.assertEqual(rows[0]['auth'],'inbox-associated')
            self.assertEqual(rows[0]['confirmations'],1)
    def test_inactive_inbox_rejected(self):
        with db(w.PATH) as c:c.execute("UPDATE inboxes SET active=0")
        w.record_note({'address':INBOX,'user':'K1','fp':'fp'},'b'*64,{'memo':'Hello'.encode().hex()},0,'confirmed',1)
        with db(w.PATH) as c:self.assertEqual(c.execute("SELECT count(*) FROM inbound").fetchone()[0],0)
    def test_private_control_never_imported(self):
        w.record_note({'address':INBOX,'user':'K1','fp':'fp'},'b'*64,{'memo':('BTCZ-REPLY '+TOKEN+'\nHi').encode().hex()},0,'confirmed',1)
        with db(w.PATH) as c:
            r=c.execute("SELECT * FROM inbound").fetchone()
            self.assertEqual(r['status'],'control')
            self.assertEqual(r['body'],'')
    def test_dispatch_keeps_internal_marker(self):
        sender='discord:100000000000000101'; stamp=now(); pay='t1'+'A'*33
        with db(w.PATH) as c:
            c.execute("INSERT INTO identities VALUES(?,?,?)",(sender,'sfp',stamp))
            c.execute("INSERT INTO invoices(id,sender,sender_fp,recipient,recipient_fp,destination,inbox,body,email,created,status,payment,amount,fee) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",(ATTEMPT,sender,'sfp','K1','fp',DEST,INBOX,'Test',0,stamp,'awaiting',pay,1001,1000))
        calls=[]
        def rpc(m,*args):
            calls.append((m,args))
            if m=='validateaddress':return {'isvalid':True,'ismine':True}
            if m=='listunspent':return [{'address':pay,'amount':'0.00001001','spendable':True,'confirmations':2,'txid':'f'*64}]
            if m=='z_sendmany':return 'opid-test'
            raise AssertionError(m)
        w.process(rpc,1,1000,2)
        memo=bytes.fromhex(next(a[1][0]['memo'] for m,a in calls if m=='z_sendmany')).decode()
        self.assertNotIn('BTCZ-REPLY',memo)
        with db(w.PATH) as c:
            r=c.execute('SELECT status,reply_hash,reply_until FROM invoices WHERE id=?',(ATTEMPT,)).fetchone()
            self.assertEqual(r['status'],'submitted')
            self.assertTrue(r['reply_hash'])
            self.assertIsNone(r['reply_until'])
if __name__=='__main__':unittest.main()
