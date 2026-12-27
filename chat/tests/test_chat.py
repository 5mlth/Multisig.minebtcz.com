import unittest, tempfile, pathlib, os, json, subprocess, sys, urllib.request, urllib.error, time, socket, secrets, hashlib, base64
ROOT=pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from identity import HOLDERS, fingerprint, roles
class ChatTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp=tempfile.TemporaryDirectory(); d=pathlib.Path(cls.tmp.name)
        cls.keys=d/'keys'; cls.keys.mkdir(); cls.tickets=d/'tickets'; cls.tickets.mkdir()
        for u,i in HOLDERS.items():
            (cls.keys/f'btcz_rescue_k{i}.pub').write_text('ssh-ed25519 '+base64.b64encode(('test-'+u).encode()).decode()+' test')
        cls.data=d/'data'; cls.config=d/'streams.env'; cls.config.write_text('STREAM_BP_KEYHOLDERS=HOLDER2,HOLDER4,HOLDER6\nSTREAM_ZF_KEYHOLDERS=HOLDER1,HOLDER3\nSTREAM_MG_KEYHOLDERS=HOLDER5\n')
        with socket.socket() as s: s.bind(('127.0.0.1',0)); port=s.getsockname()[1]
        cls.base=f'http://127.0.0.1:{port}'; env=dict(os.environ,CHAT_DATA=str(d/'data'),CHAT_TICKETS=str(cls.tickets),CHAT_KEYS=str(cls.keys),CHAT_STREAM_CONFIG=str(cls.config),CHAT_ORIGIN=cls.base,CHAT_LOCAL_TEST='1',PORT=str(port),CHAT_ATTACHMENT_QUOTA_BYTES='100',CHAT_DM_QUOTA_BYTES='100',CHAT_MIN_FREE_BYTES='0')
        cls.proc=subprocess.Popen([sys.executable,str(ROOT/'server.py')],env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        for _ in range(100):
            try:
                urllib.request.urlopen(cls.base+'/chat/',timeout=.2); break
            except OSError: time.sleep(.05)
        else: raise RuntimeError('Server unavailable')
    @classmethod
    def tearDownClass(cls): cls.proc.terminate();cls.proc.wait(timeout=5);cls.tmp.cleanup()
    def call(self,p,data=None,cookie=None,origin=None):
        headers={'Origin':origin or self.base}
        if cookie: headers['Cookie']=cookie
        if data is not None: headers['Content-Type']='application/json'
        r=urllib.request.Request(self.base+'/chat/api/'+p,headers=headers,data=json.dumps(data).encode() if data is not None else None)
        try: out=urllib.request.urlopen(r,timeout=3)
        except urllib.error.HTTPError as e: out=e
        with out: return out.status,json.load(out),out.headers.get('Set-Cookie')
    def ticket(self,u,expiry=None):
        token=secrets.token_urlsafe(32)
        (self.tickets/token).write_text(json.dumps({'user':u,'fp':fingerprint(self.keys,u),'expires':expiry or int(time.time())+30}))
        return token
    def login(self,u):
        code,_,cookie=self.call('login',{'ticket':self.ticket(u)})
        self.assertEqual(code,200);return cookie.split(';')[0]
    def test_01_auth(self):
        self.assertEqual(self.call('state')[0],401)
        t=self.ticket('HOLDER1')
        self.assertEqual(self.call('login',{'ticket':t},origin='https://evil.example')[0],403)
        code,_,cookie=self.call('login',{'ticket':t});self.assertEqual(code,200);self.assertIn('HttpOnly',cookie);self.assertIn('SameSite=Strict',cookie)
        self.assertEqual(self.call('login',{'ticket':t})[0],403)
        self.assertEqual(self.call('login',{'ticket':self.ticket('HOLDER1',int(time.time())-10)})[0],403)
        self.assertEqual(self.call('state',cookie=cookie.split(';')[0])[1]['user'],'HOLDER1')
    def test_02_stream_roles_and_observer_messages(self):
        s=self.login('HOLDER1'); r=self.login('HOLDER2')
        state=self.call('state',cookie=s)[1]
        self.assertEqual(next(h for h in state['holders'] if h['id']=='HOLDER1')['streams'],['ZF'])
        self.assertEqual(next(h for h in state['holders'] if h['id']=='HOLDER2')['streams'],['BP'])
        text='<script>alert(1)</script> 🚀'
        self.assertEqual(self.call('send',{'room':'BP','body':text,'user':'HOLDER2'},s)[0],200)
        msg=self.call('messages?room=BP',cookie=r)[1]['messages'][-1]
        self.assertEqual((msg['user'],msg['body']),('HOLDER1',text))
        self.assertEqual(self.call('messages?room=ZF',cookie=r)[1]['messages'],[])
        self.assertEqual(self.call('send',{'room':'unknown','body':'hi'},s)[0],400)
        self.assertEqual(self.call('react',{'id':msg['id'],'emoji':'👍'},r)[0],200)
        self.assertEqual(self.call('messages?room=BP',cookie=s)[1]['messages'][-1]['reactions'][0]['user'],'HOLDER2')
        self.assertEqual(self.call('send',{'room':'ZF','body':'reply','reply':msg['id']},s)[0],400)
        self.assertEqual(self.call('translate',{'id':msg['id'],'lang':'fr'},s)[0],404)
        self.assertEqual(self.call('read',{'room':'BP','last':msg['id']},r)[0],200)
        self.assertEqual(self.call('state',cookie=r)[1]['unread']['BP'],0)
    def test_03_rotation_revokes(self):
        c=self.login('HOLDER3'); p=self.keys/'btcz_rescue_k3.pub'
        p.write_text('ssh-ed25519 '+base64.b64encode(b'rotated').decode())
        self.assertEqual(self.call('state',cookie=c)[0],401)
    def test_04_logout(self):
        c=self.login('HOLDER5'); self.assertEqual(self.call('logout',{},c)[0],200)
        self.assertEqual(self.call('state',cookie=c)[0],401)
    def file_request(self,room,filename,data,cookie=None):
        headers={'Origin':self.base,'Content-Type':'application/octet-stream','X-File-Name':filename}
        if cookie: headers['Cookie']=cookie
        req=urllib.request.Request(self.base+'/chat/api/upload?room='+room,headers=headers,data=data)
        try: out=urllib.request.urlopen(req,timeout=3)
        except urllib.error.HTTPError as e: out=e
        with out: return out.status,json.load(out)
    def download(self,id,cookie=None):
        req=urllib.request.Request(self.base+'/chat/api/file?id='+str(id),headers={'Cookie':cookie} if cookie else {})
        try: out=urllib.request.urlopen(req,timeout=3)
        except urllib.error.HTTPError as e: out=e
        with out: return out.status,out.read()
    def test_05_shared_quota_fifo(self):
        s=self.login('HOLDER1');r=self.login('HOLDER2')
        self.assertEqual(self.file_request('BP','one.bin',b'a'*60)[0],401)
        self.assertEqual(self.file_request('BP','one.bin',b'a'*60,s)[0],200)
        first=self.call('messages?room=BP',cookie=r)[1]['messages'][-1]
        self.assertEqual(self.download(first['id'],r),(200,b'a'*60))
        self.assertEqual(self.download(first['id'])[0],401)
        self.assertEqual(self.file_request('ZF','too-large.bin',b'x'*101,s)[0],507)
        self.assertEqual(self.download(first['id'],r),(200,b'a'*60))
        self.assertEqual(self.file_request('MG','second.bin',b'b'*60,r)[0],200)
        result=self.call('messages?room=BP&known_from=0',cookie=s)[1]
        self.assertIn(first['id'],result['removed'])
        self.assertTrue(any(m['body']=='<script>alert(1)</script> 🚀' for m in result['messages']))
        self.assertEqual(self.download(first['id'],r)[0],404)
        second=self.call('messages?room=MG',cookie=s)[1]['messages'][-1]
        self.assertEqual(self.download(second['id'],s),(200,b'b'*60))
        self.assertEqual(self.call('state',cookie=s)[1]['storageUsed'],60)
        self.assertEqual(self.call('state',cookie=s)[1]['storageLimit'],100)
        self.assertGreater(second['file']['expires'],int(time.time()))
        # Force expiry for an immediate regression test.
        import sqlite3
        with sqlite3.connect(self.data/'chat.sqlite') as c:
            c.execute('UPDATE attachments SET expires=? WHERE message=?',(int(time.time())-1,second['id']))
        self.assertEqual(self.download(second['id'],s)[0],410)
        self.assertEqual(self.file_request('general','next.bin',b'c'*100,s)[0],200)
        self.assertEqual(self.download(second['id'],s)[0],404)
        self.assertIn(second['id'],self.call('messages?room=MG&known_from=0',cookie=s)[1]['removed'])
    def test_06_pins_protect_files(self):
        s=self.login('HOLDER1');r=self.login('HOLDER2')
        self.assertEqual(self.file_request('BP','protected.bin',b'p'*60,s)[0],200)
        item=self.call('messages?room=BP',cookie=s)[1]['messages'][-1]
        self.assertEqual(self.call('pin',{'id':item['id'],'pin':True},s)[0],200)
        self.assertEqual(self.file_request('MG','old.bin',b'o'*40,r)[0],200)
        old=self.call('messages?room=MG',cookie=s)[1]['messages'][-1]
        self.assertEqual(self.file_request('ZF','new.bin',b'n'*40,r)[0],200)
        self.assertEqual(self.download(old['id'],s)[0],404)
        self.assertEqual(self.download(item['id'],r),(200,b'p'*60))
        self.assertEqual(self.file_request('ZF','too-big.bin',b'x'*41,r)[0],507)
        import sqlite3
        with sqlite3.connect(self.data/'chat.sqlite') as c: c.execute('UPDATE attachments SET expires=? WHERE message=?',(int(time.time())-1,item['id']))
        self.assertEqual(self.download(item['id'],r),(200,b'p'*60))
        pinned=self.call('messages?room=BP',cookie=r)[1]['pinned']
        self.assertEqual(pinned[0]['id'],item['id']);self.assertFalse(pinned[0]['file']['expired'])
        self.assertEqual(self.call('pin',{'id':item['id'],'pin':False},r)[0],200)
        self.assertEqual(self.call('messages?room=BP',cookie=r)[1]['pinned'],[])
        self.assertEqual(self.file_request('general','full.bin',b'f'*100,r)[0],200)
        self.assertEqual(self.download(item['id'],r)[0],404)
    def test_07_screenshot_preview(self):
        import base64
        s=self.login('HOLDER1');r=self.login('HOLDER2')
        png=base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+/3ioAAAAASUVORK5CYII=')
        self.assertEqual(self.file_request('BP','screenshot.png',png,s)[0],200)
        msg=self.call('messages?room=BP',cookie=r)[1]['messages'][-1]
        self.assertTrue(msg['file']['image'])
        url=self.base+'/chat/api/preview?id='+str(msg['id'])
        with self.assertRaises(urllib.error.HTTPError) as unauth:
            urllib.request.urlopen(url)
        self.assertEqual(unauth.exception.code,401)
        with urllib.request.urlopen(urllib.request.Request(url,headers={'Cookie':r})) as out:
            self.assertEqual(out.read(),png)
            self.assertEqual(out.headers['Content-Type'],'image/png')
            self.assertTrue(out.headers['Content-Disposition'].startswith('inline'))
            self.assertEqual(out.headers['X-Content-Type-Options'],'nosniff')
        self.assertEqual(self.call('pin',{'id':msg['id'],'pin':True},s)[0],200)
        self.assertTrue(self.call('messages?room=BP',cookie=r)[1]['pinned'][0]['file']['image'])
        self.assertEqual(self.file_request('BP','fake.png',b'<svg></svg>',r)[0],200)
        fake=self.call('messages?room=BP',cookie=s)[1]['messages'][-1]
        self.assertFalse(fake['file']['image'])
        with self.assertRaises(urllib.error.HTTPError) as unsafe:
            urllib.request.urlopen(urllib.request.Request(self.base+'/chat/api/preview?id='+str(fake['id']),headers={'Cookie':s}))
        self.assertEqual(unsafe.exception.code,415)
        self.assertEqual(self.download(fake['id'],s),(200,b'<svg></svg>'))
    def test_08_display_names(self):
        s=self.login('HOLDER1');r=self.login('HOLDER2')
        self.assertEqual(self.call('profile',{'display':'Hugo'})[0],401)
        self.assertEqual(self.call('profile',{'display':'HOLDER2'},s)[0],409)
        self.assertEqual(self.call('profile',{'display':'Ｋ２'},s)[0],409)
        self.assertEqual(self.call('profile',{'display':'abc\u202edef'},s)[0],400)
        self.assertEqual(self.call('profile',{'display':'<script>'},s)[0],400)
        self.assertEqual(self.call('profile',{'display':'Hugo','user':'HOLDER2'},s)[0],200)
        self.assertEqual(self.call('profile',{'display':'hUGO'},r)[0],409)
        st=self.call('state',cookie=r)[1]
        holder1=next(h for h in st['holders'] if h['id']=='HOLDER1')
        holder2=next(h for h in st['holders'] if h['id']=='HOLDER2')
        self.assertEqual((holder1['display'],holder1['slot'],holder2['display']),('Hugo',1,'HOLDER2'))
        self.assertEqual(self.call('profile',{'display':''},s)[0],200)
        self.assertEqual(next(h for h in self.call('state',cookie=r)[1]['holders'] if h['id']=='HOLDER1')['display'],'HOLDER1')
    def test_09_imported_multisig_labels(self):
        labels={u:u for u in HOLDERS};labels['HOLDER1']='Holder1 BTCZ'
        self.config.with_name('holders.json').write_text(json.dumps(labels))
        s=self.login('HOLDER1');r=self.login('HOLDER2')
        h=next(h for h in self.call('state',cookie=r)[1]['holders'] if h['id']=='HOLDER1')
        self.assertEqual((h['id'],h['display'],h['defaultDisplay'],h['slot']),('HOLDER1','Holder1 BTCZ','Holder1 BTCZ',1))
        self.assertEqual(self.call('profile',{'display':'Holder1 BTCZ'},r)[0],409)
        self.assertEqual(self.call('profile',{'display':'Hugo'},s)[0],200)
        self.assertEqual(self.call('profile',{'display':''},s)[1]['display'],'Holder1 BTCZ')
        self.config.with_name('holders.json').unlink()
    def test_10_request_lifecycle(self):
        form={'stream':'BP','name':'Example team','contact':'contact@example.invalid','title':'Community funding','amount':'100.00000001','destination':'test-address','description':'Deliver documentation'}
        self.assertEqual(self.call('request-submit',dict(form,amount='-1'))[0],400)
        self.assertEqual(self.call('request-submit',dict(form,website='bot'))[0],400)
        self.assertEqual(self.call('request-submit',form,origin='https://evil.invalid')[0],403)
        code,out,_=self.call('request-submit',form);self.assertEqual(code,201);rid=out['reference']
        self.assertEqual(self.call('requests?room=inbox')[0],401)
        s=self.login('HOLDER1'); r=self.login('HOLDER2'); k4=self.login('HOLDER4');k6=self.login('HOLDER6')
        item=self.call('requests?room=inbox',cookie=s)[1]['requests'][0]
        self.assertEqual(item['id'],rid);self.assertNotIn('ip_hash',item)
        self.assertEqual(self.call('request-move',{'id':rid,'room':'BP'})[0],401)
        self.assertEqual(self.call('request-move',{'id':rid,'room':'ZF'},s)[0],400)
        self.assertEqual(self.call('request-vote',{'id':rid,'vote':'approve'},r)[0],403)
        self.assertEqual(self.call('request-move',{'id':rid,'room':'BP'},s)[0],200)
        self.assertEqual(self.call('requests?room=inbox',cookie=s)[1]['requests'],[])
        self.assertEqual(self.call('request-vote',{'id':rid,'vote':'approve','user':'HOLDER2'},s)[0],403)
        self.assertEqual(self.call('request-vote',{'id':rid,'vote':'approve'},r)[0],200)
        self.assertEqual(self.call('requests?room=BP',cookie=s)[1]['requests'][0]['status'],'pending')
        self.assertEqual(self.call('request-vote',{'id':rid,'vote':'reject'},k4)[0],200)
        self.assertEqual(self.call('requests?room=BP',cookie=s)[1]['requests'][0]['status'],'rejected')
        self.assertEqual(self.call('request-vote',{'id':rid,'vote':'approve'},k4)[0],200)
        self.assertEqual(self.call('request-vote',{'id':rid,'vote':'approve'},k6)[0],200)
        self.assertEqual(self.call('requests?room=BP',cookie=s)[1]['requests'][0]['status'],'approved')
        for target in ('general','spam','trash','inbox','BP'):
            self.assertEqual(self.call('request-move',{'id':rid,'room':target},s)[0],200)
            item=self.call('requests?room='+target,cookie=r)[1]['requests'][0]
            self.assertEqual(item['id'],rid);self.assertEqual(len(item['votes']),3)
        self.assertGreaterEqual(len(item['history']),6)
        self.assertEqual(self.call('request-submit',form)[0],201)
        self.assertEqual(self.call('request-submit',form)[0],201)
        self.assertEqual(self.call('request-submit',form)[0],429)
    def test_11_presence_duration(self):
        import sqlite3
        c=self.login('HOLDER2')
        with sqlite3.connect(self.data/'chat.sqlite') as db:
            db.execute('UPDATE presence_starts SET since=? WHERE user=?',(int(time.time())-300,'HOLDER2'))
        st=self.call('state',cookie=c)[1];h=next(h for h in st['holders'] if h['id']=='HOLDER2')
        self.assertTrue(h['online']);self.assertGreaterEqual(st['serverTime']-h['onlineSince'],300)
        with sqlite3.connect(self.data/'chat.sqlite') as db:
            db.execute('UPDATE presence SET seen=? WHERE user=?',(int(time.time())-60,'HOLDER2'))
        st=self.call('state',cookie=c)[1];h=next(h for h in st['holders'] if h['id']=='HOLDER2')
        self.assertLessEqual(st['serverTime']-h['onlineSince'],2)
    def test_12_delete_own_text_only(self):
        s=self.login('HOLDER1'); r=self.login('HOLDER2')
        self.assertEqual(self.call('send',{'room':'general','body':'author deletion fixture'},s)[0],200)
        m=self.call('messages?room=general',cookie=r)[1]['messages'][-1]
        mid=m['id']
        self.assertEqual(self.call('delete-message',{'id':mid})[0],401)
        self.assertEqual(self.call('delete-message',{'id':mid,'user':'HOLDER1'},r)[0],403)
        self.assertEqual(self.call('delete-message',{'id':True},s)[0],400)
        self.assertEqual(self.call('pin',{'id':mid,'pin':True},r)[0],200)
        self.assertEqual(self.call('react',{'id':mid,'emoji':'👍'},r)[0],200)
        self.assertEqual(self.call('send',{'room':'general','body':'reply remains','reply':mid},r)[0],200)
        reply=self.call('messages?room=general',cookie=s)[1]['messages'][-1]
        self.assertEqual(self.call('delete-message',{'id':mid},s)[0],200)
        for cookie in (s,r):
            result=self.call('messages?room=general&known_from=0',cookie=cookie)[1]
            self.assertIn(mid,result['removed'])
            self.assertFalse(any(x['id']==mid for x in result['messages']+result['pinned']))
            self.assertTrue(any(x['id']==reply['id'] for x in result['messages']))
        self.assertEqual(self.call('delete-message',{'id':mid},s)[0],404)
        self.assertEqual(self.call('react',{'id':mid,'emoji':'👍'},r)[0],404)
        import sqlite3
        with sqlite3.connect(self.data/'chat.sqlite') as c:
            self.assertEqual(c.execute('SELECT count(*) FROM pins WHERE message=?',(mid,)).fetchone()[0],0)
            self.assertEqual(c.execute('SELECT count(*) FROM reactions WHERE message=?',(mid,)).fetchone()[0],0)
    def test_13_delete_own_pinned_attachment(self):
        s=self.login('HOLDER1'); r=self.login('HOLDER2')
        self.assertEqual(self.file_request('ZF','author.txt',b'own file',s)[0],200)
        item=self.call('messages?room=ZF',cookie=s)[1]['messages'][-1]; mid=item['id']
        self.assertEqual(self.call('pin',{'id':mid,'pin':True},r)[0],200)
        old=self.call('state',cookie=s)[1]['storageUsed']
        self.assertEqual(self.call('delete-message',{'id':mid},r)[0],403)
        self.assertEqual(self.download(mid,r),(200,b'own file'))
        self.assertEqual(self.call('delete-message',{'id':mid},s)[0],200)
        self.assertEqual(self.download(mid,r)[0],404)
        self.assertEqual(self.call('state',cookie=s)[1]['storageUsed'],old-len(b'own file'))
        self.assertNotIn(mid,[m['id'] for m in self.call('messages?room=ZF',cookie=r)[1]['pinned']])
    def test_14_trash_retention(self):
        # Test the actual janitor function in an isolated subprocess sharing our test DB.
        import sqlite3
        r=self.login('HOLDER2'); s=self.login('HOLDER1')
        data=self.data/'chat.sqlite'
        refs=[row['id'] for row in self.call('requests?room=inbox',cookie=r)[1]['requests']]
        self.assertGreaterEqual(len(refs),2)
        for ref in refs[:2]:
            self.assertEqual(self.call('request-move',{'id':ref,'room':'trash'},s)[0],200)
        now=int(time.time())
        recent=refs[0]; expired=refs[1]
        with sqlite3.connect(data) as c:
            c.execute('UPDATE requests SET updated=? WHERE id=?',(now-29*86400,recent))
            c.execute('UPDATE requests SET updated=? WHERE id=?',(now-31*86400,expired))
            c.execute('INSERT OR REPLACE INTO request_votes VALUES(?,?,?,?)',(expired,'HOLDER2','approve',now))
        # Current trash deadline is returned to the UI.
        items=self.call('requests?room=trash',cookie=r)[1]['requests']
        self.assertEqual(next(x for x in items if x['id']==recent)['deleteAt'],now+86400)
        env=dict(os.environ,CHAT_DATA=str(self.data),CHAT_TICKETS=str(self.tickets),CHAT_KEYS=str(self.keys),CHAT_STREAM_CONFIG=str(self.config))
        subprocess.run([sys.executable,'-c','import server; server.purge_request_trash()'],cwd=ROOT,env=env,check=True)
        items=self.call('requests?room=trash',cookie=r)[1]['requests']
        self.assertIn(recent,[i['id'] for i in items]);self.assertNotIn(expired,[i['id'] for i in items])
        with sqlite3.connect(data) as c:
            self.assertEqual(c.execute('SELECT count(*) FROM request_moves WHERE request=?',(expired,)).fetchone()[0],0)
            self.assertEqual(c.execute('SELECT count(*) FROM request_votes WHERE request=?',(expired,)).fetchone()[0],0)
        # Restoring the form prevents cleanup even if it used to be old.
        self.assertEqual(self.call('request-move',{'id':recent,'room':'inbox'},r)[0],200)
        self.assertIn(recent,[i['id'] for i in self.call('requests?room=inbox',cookie=s)[1]['requests']])
    def test_15_emergency_contact_identity(self):
        s=self.login('HOLDER1'); r=self.login('HOLDER2')
        self.assertEqual(self.call('contacts')[0],401)
        self.assertEqual(self.call('contact',{'email':'holder1@example.invalid','notify':True})[0],401)
        self.assertEqual(self.call('contact',{'email':'invalid\r\nBcc:evil@example.invalid','notify':True},s)[0],400)
        self.assertEqual(self.call('contact',{'email':'holder1@example.invalid','notify':True,'user':'HOLDER2'},s)[0],200)
        self.assertEqual(self.call('contact',{'email':'holder2@example.invalid','notify':True},r)[0],200)
        contacts=self.call('contacts',cookie=s)[1]['contacts']
        self.assertEqual(next(c for c in contacts if c['user']=='HOLDER1')['email'],'holder1@example.invalid')
        self.assertNotIn('email',next(c for c in contacts if c['user']=='HOLDER2'))
        self.assertNotIn('holder2@example.invalid',json.dumps(contacts))
        self.assertEqual(next(c for c in self.call('contacts',cookie=r)[1]['contacts'] if c['user']=='HOLDER2')['email'],'holder2@example.invalid')
        state=self.call('state',cookie=s)[1]
        self.assertEqual(state['emergencyContactStatus'],'unverified')
        self.assertFalse(next(h for h in state['holders'] if h['id']=='HOLDER2')['emergencyContactActive'])
        self.assertNotIn('holder2@example.invalid',json.dumps(state))
        self.assertEqual(self.call('contact-send-code',{},s)[0],503)
        self.assertNotIn('holder1@example.invalid',json.dumps(state))
        path=self.keys/'btcz_rescue_k2.pub'; original=path.read_text()
        try:
            path.write_text('ssh-ed25519 '+base64.b64encode(b'new key').decode())
            self.assertEqual(self.call('contact',{'email':'wrong@example.invalid','notify':True},r)[0],401)
            self.assertEqual(next(c for c in self.call('contacts',cookie=s)[1]['contacts'] if c['user']=='HOLDER2')['status'],'reconfirm')
            fresh=self.login('HOLDER2')
            self.assertEqual(self.call('contact',{'email':'holder2@example.invalid','notify':True},fresh)[0],200)
            self.assertEqual(self.call('state',cookie=fresh)[1]['emergencyContactStatus'],'unverified')
        finally:path.write_text(original)
        fresh=self.login('HOLDER2')
        self.assertEqual(self.call('contact',{'email':'holder2@example.invalid','notify':True},fresh)[0],200)
    def test_16_manually_authorized_stream_notice_from_spam(self):
        import sqlite3
        s=self.login('HOLDER1'); r=self.login('HOLDER2');k4=self.login('HOLDER4');k6=self.login('HOLDER6')
        self.assertEqual(self.call('contact',{'email':'k4@example.invalid','notify':False},k4)[0],200)
        self.assertEqual(self.call('contact',{'email':'k6@example.invalid','notify':True},k6)[0],200)
        items=self.call('requests?room=inbox',cookie=r)[1]['requests']
        rid=items[0]['id']
        self.assertEqual(self.call('request-move',{'id':rid,'room':'spam'},s)[0],200)
        self.assertEqual(self.call('request-notify',{'id':rid},s)[0],503)
        with sqlite3.connect(self.data/'chat.sqlite') as c:
            self.assertEqual(c.execute('SELECT count(*) FROM mail_outbox').fetchone()[0],0)
        # A configured HTTP instance without the mail thread; no external SMTP traffic.
        with socket.socket() as sock:sock.bind(('127.0.0.1',0));port=sock.getsockname()[1]
        oldbase=self.base;self.base=f'http://127.0.0.1:{port}'
        env=dict(os.environ,CHAT_DATA=str(self.data),CHAT_TICKETS=str(self.tickets),CHAT_KEYS=str(self.keys),CHAT_STREAM_CONFIG=str(self.config),CHAT_ORIGIN=self.base,CHAT_LOCAL_TEST='1',CHAT_SMTP_HOST='smtp.example.invalid',CHAT_SMTP_FROM='notifications@example.invalid',PORT=str(port))
        proc=subprocess.Popen([sys.executable,'-c','import server,os,http.server;server.send_contact_code=lambda config,email,code:(server.DATA/"test-code").write_text(code);http.server.ThreadingHTTPServer(("127.0.0.1",int(os.environ["PORT"])),server.Handler).serve_forever()'],cwd=ROOT,env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        try:
            for _ in range(100):
                try: urllib.request.urlopen(self.base+'/chat/',timeout=.2);break
                except OSError: time.sleep(.05)
            else: self.fail('Mock provider server unavailable')
            self.assertEqual(self.call('request-notify',{'id':rid})[0],401)
            self.assertEqual(self.call('request-notify',{'id':rid},s,origin='https://evil.invalid')[0],403)
            self.assertEqual(self.call('request-notify',{'id':rid},s)[0],409)
            self.assertEqual(self.call('emergency-notify',{'user':'HOLDER2'},s)[0],409)
            for cookie in (r,k4,k6):
                self.assertEqual(self.call('contact-send-code',{},cookie)[0],200)
                verification=(self.data/'test-code').read_text()
                self.assertEqual(len(verification),10)
                self.assertEqual(self.call('contact-send-code',{},cookie)[0],429)
                self.assertEqual(self.call('contact-verify',{'code':verification},s)[0],409)
                bad='A'*10 if verification!='A'*10 else 'B'*10
                self.assertEqual(self.call('contact-verify',{'code':bad},cookie)[0],400)
                self.assertEqual(self.call('contact-verify',{'code':verification},cookie)[0],200)
                self.assertEqual(self.call('contact-verify',{'code':verification},cookie)[0],409)
            state=self.call('state',cookie=s)[1]
            self.assertTrue(next(h for h in state['holders'] if h['id']=='HOLDER2')['emergencyContactActive'])
            self.assertNotIn('holder2@example.invalid',json.dumps(state))
            self.assertEqual(self.call('contact',{'email':'holder2@example.invalid','notify':True},r)[0],200)
            self.assertEqual(self.call('state',cookie=r)[1]['emergencyContactStatus'],'current')
            # HOLDER1 is not a BP signer, yet any of the six can authorize from Spam.
            code,out,_=self.call('request-notify',{'id':rid,'email':'evil@example.invalid','stream':'ZF'},s)
            self.assertEqual((code,out['queued']),(200,2))
            self.assertEqual(self.call('request-notify',{'id':rid},r)[0],409)
            req=next(x for x in self.call('requests?room=spam',cookie=r)[1]['requests'] if x['id']==rid)
            self.assertEqual(req['mailNotice']['authorizedBy'],'HOLDER1')
            self.assertEqual({x['user'] for x in req['mailNotice']['recipients']},{'HOLDER2','HOLDER6'})
            worker="""import server,json
sent=[]
server.send_notice=lambda config,email,stream,rid,user:sent.append([config[3],email,stream,rid,user])
while server.process_mail_once():pass
print(json.dumps(sent))"""
            out=subprocess.check_output([sys.executable,'-c',worker],cwd=ROOT,env=env,text=True)
            messages=json.loads(out)
            self.assertEqual({x[1] for x in messages},{'holder2@example.invalid','k6@example.invalid'})
            self.assertTrue(all(x[0]=='notifications@example.invalid' and x[2]=='BP' and x[3]==rid for x in messages))
            req=next(x for x in self.call('requests?room=spam',cookie=r)[1]['requests'] if x['id']==rid)
            self.assertTrue(all(x['status']=='sent' for x in req['mailNotice']['recipients']))
            self.assertEqual(self.call('emergency-notify',{'user':'HOLDER2'})[0],401)
            self.assertEqual(self.call('emergency-notify',{'user':'HOLDER1'},s)[0],400)
            self.assertEqual(self.call('emergency-notify',{'user':'HOLDER2','preset':'custom','message':'x'*1001},s)[0],400)
            self.assertEqual(self.call('emergency-notify',{'user':'HOLDER2','preset':'invalid'},s)[0],400)
            self.assertEqual(self.call('emergency-notify',{'user':'HOLDER2','email':'evil@example.invalid','preset':'custom','message':'Please check the private chat.'},s)[0],200)
            self.assertEqual(self.call('emergency-notify',{'user':'HOLDER2'},s)[0],429)
            worker2='import server,json; sent=[]; server.send_emergency=lambda config,email,sender,recipient,ref,message:sent.append([email,sender,recipient,message]); server.process_emergency_once();print(json.dumps(sent))'
            dispatched=json.loads(subprocess.check_output([sys.executable,'-c',worker2],cwd=ROOT,env=env,text=True))
            self.assertEqual(dispatched,[['holder2@example.invalid','HOLDER1','HOLDER2','Please check the private chat.']])
            directory=self.call('contacts',cookie=s)[1]
            self.assertNotIn('holder2@example.invalid',json.dumps(directory))
            self.assertEqual(directory['emergencyNotices'][0]['status'],'sent')
            self.assertEqual(self.call('contact',{'email':'new@example.invalid','notify':True},r)[0],200)
            self.assertFalse(next(h for h in self.call('state',cookie=s)[1]['holders'] if h['id']=='HOLDER2')['emergencyContactActive'])
            self.assertEqual(self.call('contact-verify',{'code':verification},r)[0],409)
        finally:
            proc.terminate();proc.wait(timeout=5);self.base=oldbase
    def test_17_smtp_envelope_and_tls_mock(self):
        env=dict(os.environ,CHAT_DATA=str(self.data),CHAT_TICKETS=str(self.tickets),CHAT_KEYS=str(self.keys),CHAT_STREAM_CONFIG=str(self.config),CHAT_SMTP_HOST='smtp.example.invalid',CHAT_SMTP_FROM='notifications@example.invalid',CHAT_SMTP_PORT='587',CHAT_SMTP_MODE='starttls',CHAT_SMTP_USER='fixture',CHAT_SMTP_PASSWORD='fixture')
        worker="""import server,json
events=[]
class Fake:
 def __init__(self,*a,**kw):events.append(['connect',a[0],a[1]])
 def __enter__(self):return self
 def __exit__(self,*args):return False
 def ehlo(self):events.append(['ehlo'])
 def starttls(self,context):events.append(['tls',context.check_hostname])
 def login(self,u,p):events.append(['auth'])
 def send_message(self,m,from_addr,to_addrs):events.append(['send',from_addr,to_addrs,m['Subject'],m.get_content(),m['Message-ID']])
server.smtplib.SMTP=Fake
server.send_notice(server.smtp_config(),'recipient@example.invalid','BP','a'*16,'HOLDER2')
print(json.dumps(events))
"""
        events=json.loads(subprocess.check_output([sys.executable,'-c',worker],cwd=ROOT,env=env,text=True))
        self.assertIn(['tls',True],events)
        sent=next(x for x in events if x[0]=='send')
        self.assertEqual(sent[1:3],['notifications@example.invalid',['recipient@example.invalid']])
        self.assertIn('BP',sent[3]);self.assertIn('https://multisig.example.invalid/chat/',sent[4])
        self.assertNotIn('#ticket=',sent[4])
        self.assertEqual(sent[5],'<'+('a'*16)+'.k2@example.invalid>')
        env['CHAT_SMTP_FROM']='sender@other.invalid'
        self.assertEqual(subprocess.check_output([sys.executable,'-c','import server; print(server.smtp_config() is None)'],cwd=ROOT,env=env,text=True).strip(),'True')
    def test_18_direct_privacy_and_independent_storage(self):
        s=self.login('HOLDER1');r=self.login('HOLDER2');f=self.login('HOLDER3')
        dm='dm-1-2';other='dm-1-3'
        self.assertEqual(self.call('send',{'room':dm,'body':'private test'},s)[0],200)
        row=self.call('messages?room='+dm,cookie=r)[1]['messages'][-1]; mid=row['id']
        self.assertEqual(row['body'],'private test')
        self.assertEqual(self.call('messages?room='+dm,cookie=f)[0],404)
        self.assertEqual(self.call('send',{'room':dm,'body':'intrusion'},f)[0],400)
        self.assertEqual(self.call('read',{'room':dm,'last':mid},f)[0],400)
        for endpoint,payload in [('pin',{'id':mid,'pin':True}),('react',{'id':mid,'emoji':'👍'}),('delete-message',{'id':mid})]:
            self.assertEqual(self.call(endpoint,payload,f)[0],404)
        self.assertEqual(self.call('delete-message',{'id':mid},r)[0],403)
        self.assertEqual(self.call('pin',{'id':mid,'pin':True},r)[0],200)
        self.assertEqual(self.call('react',{'id':mid,'emoji':'👍'},r)[0],200)
        self.assertEqual(self.call('send',{'room':'general','body':'cross-room','reply':mid},r)[0],400)
        self.assertEqual(self.file_request(dm,'private-a.bin',b'a'*60,s)[0],200)
        file1=self.call('messages?room='+dm,cookie=r)[1]['messages'][-1]['id']
        self.assertEqual(self.download(file1,r),(200,b'a'*60))
        self.assertEqual(self.download(file1,f)[0],404)
        self.assertEqual(self.call('preview?id='+str(file1),cookie=f)[0],404)
        self.assertEqual(self.file_request(dm,'unauthorized.bin',b'x',f)[0],400)
        self.assertEqual(self.file_request(other,'other-dm.bin',b'b'*60,s)[0],200)
        second=self.call('messages?room='+other,cookie=f)[1]['messages'][-1]['id']
        before=self.call('state',cookie=s)[1]['storageUsed']
        self.assertEqual(self.file_request(dm,'private-b.bin',b'c'*60,r)[0],200)
        self.assertEqual(self.download(file1,r)[0],404)
        self.assertEqual(self.download(second,f),(200,b'b'*60))
        current=self.call('messages?room='+dm,cookie=r)[1]['messages'][-1]['id']
        self.assertEqual(self.call('pin',{'id':current,'pin':True},r)[0],200)
        self.assertEqual(self.file_request(dm,'over-quota.bin',b'd'*41,s)[0],507)
        self.assertEqual(self.call('send',{'room':dm,'body':'x'*30},s)[0],507)
        state=self.call('state',cookie=s)[1]
        self.assertEqual(state['storageUsed'],before)
        self.assertEqual(next(d for d in state['directMessages'] if d['room']==dm)['storageUsed'],60+len('private test'))
        outside=self.call('state',cookie=f)[1]
        self.assertNotIn(dm,[d['room'] for d in outside['directMessages']])
        self.assertNotIn(dm,outside['unread'])
        self.assertNotIn('private test',json.dumps(outside))
        self.assertEqual(self.call('requests?room='+dm,cookie=s)[0],400)
    def test_19_max_six_private_conversations(self):
        import sqlite3
        cookies={u:self.login(u) for u in HOLDERS}
        by_slot={n:u for u,n in HOLDERS.items()}
        # Two rooms were opened in the preceding test. Add four more pairs.
        for a,b in [(2,3),(2,4),(3,4),(4,5)]:
            room=f'dm-{a}-{b}'
            self.assertEqual(self.call('send',{'room':room,'body':'slot test'},cookies[by_slot[a]])[0],200)
        state=self.call('state',cookie=cookies['HOLDER1'])[1]
        self.assertEqual(state['directActiveCount'],6)
        self.assertEqual(state['directLimit'],6)
        self.assertEqual(self.call('send',{'room':'dm-5-6','body':'seventh'},cookies[by_slot[5]])[0],409)
        self.assertEqual(self.file_request('dm-5-6','blocked.txt',b'x',cookies[by_slot[5]])[0],409)
        last=self.call('messages?room=dm-4-5',cookie=cookies[by_slot[4]])[1]['messages'][0]['id']
        self.assertEqual(self.call('delete-message',{'id':last},cookies[by_slot[4]])[0],200)
        self.assertEqual(self.call('send',{'room':'dm-5-6','body':'new slot'},cookies[by_slot[5]])[0],200)
        self.assertEqual(self.call('state',cookie=cookies['HOLDER1'])[1]['directActiveCount'],6)
if __name__=='__main__': unittest.main()
