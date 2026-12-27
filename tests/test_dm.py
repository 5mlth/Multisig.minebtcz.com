import os,sys,tempfile,pathlib,types,unittest
root=pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0,str(root/'chat'));sys.path.insert(0,str(root/'bridge'))
tmp=tempfile.TemporaryDirectory()
os.environ.update(CHAT_DATA=tmp.name+'/data',CHAT_TICKETS=tmp.name+'/tickets',BRIDGE_DATA=tmp.name+'/data/bridge')
identity=types.ModuleType('identity')
identity.HOLDERS={'K1':1,'K2':2,'K3':3};identity.ROOMS=('general','BP','ZF','MG')
identity.fingerprint=lambda k,u:'fp-'+u;identity.roles=lambda c:{}
sys.modules['identity']=identity
import server as s,bridge_store as b,worker as w
class DM(unittest.TestCase):
 def setUp(self):
  with b.db(s.BRIDGE_DB) as c:
   for t in ('dm_scan_state','dm_observations','dm_return_delivery','dm_return_refs','dm_delivery','dm_payments','dm_refs','dm_addresses','dm_pairs','identities'):c.execute('DELETE FROM '+t)
   c.executemany('INSERT INTO identities VALUES(?,?,?)',[(u,s.bridge_fp(u),b.now()) for u in identity.HOLDERS])
   c.execute('INSERT OR REPLACE INTO health VALUES(1,?,?,?,?)',(b.now(),1,1000,2))
   c.execute('INSERT OR REPLACE INTO receive_health VALUES(1,?)',(b.now(),))
  with s.db() as c:
   c.execute('DELETE FROM messages');c.execute('DELETE FROM bridge_imports')
  self.addresses=['zs1'+'q'*75,'zs1'+'p'*75]
  self.calls=[];self.coins=[];self.op=[]
  self.mutate('create')
  w.allocate_dm(self.rpc)
 def rpc(self,m,*args):
  self.calls.append((m,args))
  if m=='z_getnewaddress':return self.addresses.pop(0)
  if m=='z_validateaddress':return {'isvalid':True,'ismine':True,'type':'sapling'}
  if m=='getnewaddress':return 't1'+'A'*33
  if m=='validateaddress':return {'isvalid':True,'ismine':True}
  if m=='listunspent':return self.coins
  if m=='z_sendmany':return 'opid-test'
  if m=='z_getoperationstatus':return self.op
  raise AssertionError(m)
 def mutate(self,route,body=None,ret=False):
  return b.dm_mutate(s.BRIDGE_DB,'dm-1-2','K1','K2',s.bridge_fp,route,body,ret)
 def state(self,u='K1',v='K2'):
  return b.dm_state(s.BRIDGE_DB,'dm-1-2',u,v,s.bridge_fp)
 def record(self,addr,memo,tx='a'*64,amount='0.00000001',chain='mempool',n=0):
  w.record_dm({'address':addr,'room':'dm-1-2','user':'K2' if addr==self.state()['destination'] else 'K1'},tx,{'memo':memo.encode().hex(),'amount':amount},0,chain,n)
 def test_direct_and_return(self):
  p=self.mutate('payment','é'* (b.DM_RETURN_BYTES//2),True)
  self.assertLessEqual(len(p['memo'].encode()),512)
  self.record(p['address'],p['memo'],amount='0.00000000')
  s.bridge_sync()
  with s.db() as c:self.assertEqual(c.execute('SELECT count(*) FROM messages').fetchone()[0],0)
  self.record(p['address'],p['memo'],amount='0.00001001');s.bridge_sync();s.bridge_sync()
  with s.db() as c:
   rows=c.execute('SELECT * FROM messages').fetchall();self.assertEqual(len(rows),1);self.assertEqual(rows[0]['room'],'dm-1-2');self.assertEqual(rows[0]['user'],'K1')
  self.assertEqual(len(self.state()['returns']),0)
  ret=self.state('K2','K1')['returns'][0]
  self.record(ret['address'],ret['prefix']+'Oui',tx='b'*64);s.bridge_sync()
  with s.db() as c:
   row=c.execute("SELECT * FROM messages WHERE user='K2'").fetchone();self.assertEqual(row['room'],'dm-1-2');self.assertIn('unverified',row['body'])
  self.record(ret['address'],ret['prefix']+'Replay',tx='c'*64);s.bridge_sync()
  with s.db() as c:self.assertEqual(c.execute('SELECT count(*) FROM messages').fetchone()[0],2)
 def test_permanent_and_rotation(self):
  a=self.state();self.mutate('create');w.allocate_dm(self.rpc);self.assertEqual(a['own'],self.state()['own'])
  with self.assertRaises(ValueError): b.dm_state(s.BRIDGE_DB,'dm-1-2','K1','K2',lambda u:'rotated')
  self.assertRaises(ValueError,self.mutate,'payment','é'*236)
 def test_transparent(self):
  p=self.mutate('transparent','Test')
  w.process_dm_payments(self.rpc,1,1000,2)
  pay=self.state()['payments'][0]['payment']
  self.coins=[{'address':pay,'amount':'0.00001001','confirmations':1,'spendable':True}]
  w.process_dm_payments(self.rpc,1,1000,2)
  self.assertFalse(any(m=='z_sendmany' for m,a in self.calls))
  self.coins[0]['confirmations']=2
  w.process_dm_payments(self.rpc,1,1000,2)
  a=[args for m,args in self.calls if m=='z_sendmany'][0]
  self.assertEqual(a[0],pay);self.assertEqual(a[1][0]['address'],self.state()['destination'])
  self.op=[{'status':'success','result':{'txid':'c'*64}}]
  w.process_dm_payments(self.rpc,1,1000,2)
  self.assertEqual(self.state()['payments'][0]['status'],'sent')
  self.record(a[1][0]['address'],bytes.fromhex(a[1][0]['memo']).decode(),tx='c'*64,chain='confirmed',n=1)
  s.bridge_sync()
  with s.db() as c:self.assertEqual(c.execute('SELECT room FROM messages').fetchone()[0],'dm-1-2')
 def test_uncertain_dispatch_no_retry(self):
  self.mutate('transparent','Test')
  w.process_dm_payments(self.rpc,1,1000,2)
  pay=self.state()['payments'][0]['payment']
  self.coins=[{'address':pay,'amount':'0.00001001','confirmations':2,'spendable':True}]
  def uncertain(m,*a):
   if m=='z_sendmany':
    self.calls.append((m,a));raise TimeoutError()
   return self.rpc(m,*a)
  w.process_dm_payments(uncertain,1,1000,2)
  w.process_dm_payments(self.rpc,1,1000,2)
  self.assertEqual(self.state()['payments'][0]['status'],'manual-review')
  self.assertEqual(sum(m=='z_sendmany' for m,a in self.calls),1)
 def test_wrong_destination_and_general(self):
  p=self.mutate('payment','private')
  self.record(self.state()['own'],p['memo'])
  w.record_note({'address':self.state()['own'],'user':'K1','fp':'fp-K1'},'f'*64,{'memo':p['memo'].encode().hex()},0,'confirmed',1)
  s.bridge_sync()
  with s.db() as c:self.assertEqual(c.execute('SELECT count(*) FROM messages').fetchone()[0],0)
 def test_recover_plain_confirmed(self):
  # Reproduce an existing confirmed 1001-sat payment, with no reference.
  addr=self.state()['destination']; tx='d'*64
  def rpc(method,*args):
   self.calls.append((method,args))
   if method=='getrawmempool':return []
   if method=='z_listreceivedbyaddress':
    return [{'txid':tx,'outindex':0,'amount':'0.00001001','memo':b'add me'.hex()+'00'*506}] if args[0]==addr else []
   if method=='gettransaction':return {'confirmations':3}
   raise AssertionError(method)
  w.reception(rpc,True);s.bridge_sync()
  w.reception(rpc,True);s.bridge_sync()
  with s.db() as c:
   rows=c.execute('SELECT m.*,i.auth FROM messages m JOIN bridge_imports i ON i.message=m.id').fetchall()
   self.assertEqual(len(rows),1)
   self.assertEqual(rows[0]['room'],'dm-1-2')
   self.assertEqual(rows[0]['auth'],'dm-external')
   self.assertTrue(rows[0]['body'].endswith('add me'))
   self.assertEqual(rows[0]['user'],'K1')
  self.assertFalse(any(m=='z_sendmany' for m,a in self.calls))
  with b.db(s.BRIDGE_DB) as c:
   self.assertEqual(c.execute('SELECT count(*) FROM dm_refs').fetchone()[0],0)
   self.assertEqual(c.execute('SELECT confirmations FROM dm_delivery').fetchone()[0],3)
 def test_plain_options_and_controls(self):
  p=b.dm_mutate(s.BRIDGE_DB,'dm-1-2','K1','K2',s.bridge_fp,'payment','é'*256,False,False)
  self.assertEqual(p['memo'],'é'*256); self.assertTrue(p['plain'])
  self.assertIsNone(p['expires'])
  self.assertRaises(ValueError,b.dm_mutate,s.BRIDGE_DB,'dm-1-2','K1','K2',s.bridge_fp,'payment','é'*257,False,False)
  self.record(p['address'],'BTCZ-DM bad',tx='1'*64)
  self.record(p['address'],'hello\nBTCZ-REPLY bad',tx='2'*64)
  self.record(p['address'],'BTCZ-DM '+'f'*32+'\nhello',tx='3'*64)
  self.record(p['address'],'empty payment',tx='4'*64,amount='0')
  self.record(p['address'],p['memo'],tx='5'*64)
  s.bridge_sync()
  with s.db() as c:self.assertEqual(c.execute('SELECT count(*) FROM messages').fetchone()[0],1)
  with b.db(s.BRIDGE_DB) as c:c.execute("UPDATE identities SET fp='rotated' WHERE user='K1'")
  self.record(p['address'],'blocked identity',tx='6'*64);s.bridge_sync()
  with s.db() as c:self.assertEqual(c.execute('SELECT count(*) FROM messages').fetchone()[0],1)
 def test_wallet_history_and_mempool(self):
  dest=self.state()['destination']; own=self.state()['own']
  notes=[{'txid':'a'*64,'outindex':0,'amount':'0.00001001','memo':b'add me'.hex()},
         {'txid':'b'*64,'outindex':0,'amount':'0.00001001','memo':b'add me'.hex()},
         {'txid':'c'*64,'outindex':0,'amount':'0.00001001','memo':'f6'+'00'*511},
         {'txid':'d'*64,'amount':'0.00001001','memo':b'missing index'.hex()}]
  pool=['a'*64]; conf={'a'*64:0,'b'*64:8,'c'*64:9,'d'*64:3}
  def rpc(m,*a):
   self.calls.append((m,a))
   if m=='getrawmempool':return pool
   if m=='z_viewtransaction':return {'outputs':[dict(notes[0],address=dest,output=0,outgoing=False)]}
   if m=='z_listreceivedbyaddress':return notes if a[0]==dest else []
   if m=='gettransaction':return {'confirmations':conf[a[0]]}
   raise AssertionError(m)
  w.reception(rpc,True);s.bridge_sync()
  history={r['txid']:r for r in self.state()['history']}
  self.assertEqual(len(history),4)
  self.assertEqual(history['a'*64]['chain_state'],'mempool')
  self.assertEqual(history['b'*64]['confirmations'],8)
  self.assertEqual(history['b'*64]['amount'],1001)
  self.assertEqual(history['b'*64]['delivery_status'],'imported')
  self.assertEqual(history['c'*64]['delivery_status'],'no-text-memo')
  self.assertEqual(history['d'*64]['delivery_status'],'missing-output-index')
  self.assertEqual(history['b'*64]['direction'],'peer-inbox')
  self.assertTrue(all(r['direction']=='incoming' for r in self.state('K2','K1')['history']))
  self.assertEqual(b.dm_state(s.BRIDGE_DB,'dm-1-3','K1','K3',s.bridge_fp)['history'],[])
  self.assertEqual(len(self.state()['scans']),2)
  pool.clear();conf['a'*64]=1;conf['b'*64]=13
  w.reception(rpc,True);s.bridge_sync()
  history={r['txid']:r for r in self.state()['history']}
  self.assertEqual(history['a'*64]['confirmations'],1)
  self.assertEqual(history['b'*64]['confirmations'],13)
  with s.db() as c:self.assertEqual(c.execute('SELECT count(*) FROM messages').fetchone()[0],2)
  self.assertFalse(any(m=='z_sendmany' for m,a in self.calls))
 def test_scan_failure_is_visible_and_legacy_history(self):
  dest=self.state()['destination']; self.record(dest,'legacy',tx='e'*64,chain='confirmed',n=6)
  def rpc(m,*a):
   if m=='getrawmempool':return []
   if m=='z_listreceivedbyaddress':
    if a[0]==dest:raise TimeoutError()
    return []
   raise AssertionError(m)
  w.reception(rpc,True)
  d=self.state()
  self.assertEqual(d['history'][0]['txid'],'e'*64)
  self.assertEqual({r['direction']:r['result'] for r in d['scans']},{'incoming':'ok','peer-inbox':'error'})
if __name__=='__main__':unittest.main()
