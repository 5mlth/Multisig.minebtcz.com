import os, pathlib, sys, tempfile, types, unittest, sqlite3
from unittest.mock import patch
sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[1]/'chat'))
tmp=tempfile.TemporaryDirectory()
os.environ.update(CHAT_DATA=tmp.name+'/data',CHAT_TICKETS=tmp.name+'/tickets',CHAT_MIN_FREE_BYTES='0')
stub=types.ModuleType('identity');stub.HOLDERS={'K1':1,'K2':2,'K3':3};stub.ROOMS=('general','BP','ZF','MG');stub.fingerprint=lambda k,u:'fp-'+u;stub.roles=lambda c:{}
sys.modules['identity']=stub
import server as s
class OpsTest(unittest.TestCase):
 def setUp(self):
  with s.db() as c:
   for t in ('messages','message_receipts','reads','operation_audit','emergency_outbox','mail_imports','sessions','profiles'):c.execute('DELETE FROM '+t)
   self.a=c.execute("INSERT INTO messages(room,user,body,created) VALUES('general','K2','École chat',100)").lastrowid
   self.b=c.execute("INSERT INTO messages(room,user,body,created) VALUES('general','K2','École 2',200)").lastrowid
   c.execute("INSERT INTO messages(room,user,body,created) VALUES('dm-2-3','K2','École secret',200)")
   c.execute("INSERT INTO messages(room,user,body,created) VALUES('dm-1-2','K2','École allowed',200)")
 def test_search_privacy_and_filters(self):
  with s.db() as c:
   x=s.search_messages(c,'K1',{'q':['éCOLE']})
   self.assertEqual(len(x['messages']),3)
   self.assertNotIn('dm-2-3',[m['room'] for m in x['messages']])
   self.assertRaises(ValueError,s.search_messages,c,'K1',{'q':['École'],'room':['dm-2-3']})
   self.assertEqual(len(s.search_messages(c,'K1',{'q':['École'],'author':['K2'],'start':['150'],'room':['general']})['messages']),1)
 def test_unread_no_skip(self):
  with s.db() as c:
   c.execute('INSERT INTO message_receipts VALUES(?,?,0,201,201)',(self.b,'K1'))
   s.advance_read_marker(c,'K1','general')
   self.assertIsNone(c.execute("SELECT last FROM reads WHERE user='K1'").fetchone())
   c.execute('INSERT INTO message_receipts VALUES(?,?,0,201,201)',(self.a,'K1'))
   s.advance_read_marker(c,'K1','general')
   self.assertEqual(c.execute("SELECT last FROM reads WHERE user='K1'").fetchone()[0],self.b)
 def test_audit_privacy(self):
  with s.db() as c:
   s.audit_event(c,'K2','private event')
   s.audit_event(c,'K2','dm only','dm-2-3')
   s.audit_event(c,'K2','public','general')
   s.audit_event(c,'K2','shared dm','dm-1-2')
   self.assertEqual({x['action'] for x in s.audit_history(c,'K1')},{'public','shared dm'})
 def test_mail_scope(self):
  with s.db() as c:
   c.execute("INSERT INTO emergency_outbox(id,sender,recipient,created,status,attempts,next_try,updated,message) VALUES('test1','K2','K3',100,'sent',1,0,100,'private')")
   c.execute("INSERT INTO emergency_outbox(id,sender,recipient,created,status,attempts,next_try,updated,message) VALUES('test2','K2','K1',100,'sent',1,0,100,'private')")
   c.execute("INSERT INTO mail_imports VALUES('test2',123,100)")
   rows=s.email_tracking(c,'K1')
   self.assertEqual(len(rows),1);self.assertTrue(rows[0]['replied']);self.assertNotIn('message',rows[0])
 def test_services(self):
  with s.bridge.db(s.BRIDGE_DB) as c:
   c.execute('INSERT OR REPLACE INTO health VALUES(1,?,?,?,?)',(s.now(),10001,1000,2))
   c.execute('INSERT OR REPLACE INTO receive_health VALUES(1,?)',(s.now(),))
  services=s.service_status()['services']
  self.assertEqual(services[1]['status'],'online');self.assertEqual(services[2]['status'],'online')
 def test_snapshot(self):
  with s.db() as c:
   c.execute("INSERT INTO sessions VALUES('test','K1','fp',123)")
   c.execute("INSERT INTO profiles VALUES('K1','HOLDER1','holder1')")
  self.assertGreater(s.snapshot_chat(),0)
  p=next((s.DATA/'backups').glob('chat-*.sqlite'))
  self.assertEqual(p.stat().st_mode & 0o777,0o600)
  with sqlite3.connect(p) as c:
   self.assertEqual(c.execute('SELECT count(*) FROM sessions').fetchone()[0],0)
   self.assertEqual(c.execute('SELECT count(*) FROM messages').fetchone()[0],4)
   self.assertEqual(c.execute('SELECT display FROM profiles').fetchone()[0],'HOLDER1')
  self.assertGreater(s.snapshot_chat(),0)
if __name__=='__main__':unittest.main()
