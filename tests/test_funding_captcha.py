import base64, os, sys, tempfile, types, unittest, sqlite3, threading, http.client, json
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'chat'))
tmp=tempfile.TemporaryDirectory()
os.environ.update(CHAT_DATA=tmp.name+'/data',CHAT_TICKETS=tmp.name+'/tickets')
stub=types.ModuleType('identity');stub.HOLDERS={'K1':1};stub.ROOMS=('general','BP','ZF','MG');stub.fingerprint=lambda k,u:'fp-'+u;stub.roles=lambda c:{}
sys.modules['identity']=stub
import server as s
class Funding(unittest.TestCase):
    def setUp(self):
        with s.db() as c:
            for table in ['funding_guard_events','funding_challenges','funding_duplicates','requests','messages']:c.execute('DELETE FROM '+table)
        self.http=s.http.server.ThreadingHTTPServer(('127.0.0.1',0),s.Handler)
        self.thread=threading.Thread(target=self.http.serve_forever,daemon=True);self.thread.start()
        self.form={'stream':'BP','amount':'1','name':'Example','contact':'','title':'Test proposal','destination':'t1example','description':'Improve documentation!','website':''}
    def tearDown(self):
        self.http.shutdown();self.http.server_close();self.thread.join()
    def post(self,path,data,ip='192.0.2.2'):
        conn=http.client.HTTPConnection('127.0.0.1',self.http.server_port,timeout=5)
        conn.request('POST','/chat/api/'+path,json.dumps(data),{'Content-Type':'application/json','Origin':s.ORIGIN,'X-Real-IP':ip})
        r=conn.getresponse();code=r.status;body=json.loads(r.read());conn.close();return code,body
    def challenge(self,ip='192.0.2.2'):
        # Capture actual answer at the server only; verify API never discloses it.
        captured=[]
        original=s.funding_png
        def render(chars,selected):
            captured.append(''.join(chars[i] for i in selected));return original(chars,selected)
        with patch.object(s,'funding_png',side_effect=render):
            code,j=self.post('request-challenge',{},ip)
        self.assertEqual(code,200);self.assertEqual(set(j),{'token','count','expiresIn','image'})
        self.assertTrue(base64.b64decode(j['image'].split(',')[1]).startswith(b'\x89PNG'))
        self.assertEqual(len(captured[0]),j['count'])
        return j['token'],captured[0],j
    def submit(self,t,a,ip='192.0.2.2',**data):
        return self.post('request-submit',dict(self.form,captcha_token=t,captcha_answer=a,**data),ip)
    def test_valid_replay_and_duplicate_across_ips(self):
        self.assertEqual(self.post('request-submit',self.form)[0],400)
        t,a,_=self.challenge();self.assertEqual(self.submit(t,a)[0],201)
        self.assertEqual(self.submit(t,a)[0],400)
        t,a,_=self.challenge('192.0.2.3')
        self.assertEqual(self.submit(t,a,'192.0.2.3',description='  IMPROVE documentation. ',title='Changed title')[0],409)
        with s.db() as c:
            self.assertEqual(c.execute('SELECT count(*) FROM requests').fetchone()[0],1)
            msgs=c.execute('SELECT room,user,body FROM messages').fetchall()
            self.assertEqual([tuple(m) for m in msgs],[('general','system:funding','New funding request submitted for BP · Pending review.')])
    def test_notice_correct_stream_no_private_data(self):
        for stream in ('MG','ZF'):
            t,a,_=self.challenge()
            self.assertEqual(self.submit(t,a,stream=stream,contact='private@example.com')[0],201)
        with s.db() as c:
            msgs=c.execute('SELECT room,user,body FROM messages ORDER BY id').fetchall()
            self.assertEqual([tuple(m) for m in msgs],[('general','system:funding','New funding request submitted for '+stream+' · Pending review.') for stream in ('MG','ZF')])
            self.assertNotIn('private@example.com',str([tuple(m) for m in msgs]))
    def test_wrong_ip_bad_answer_and_expiry(self):
        t,a,_=self.challenge();self.assertEqual(self.submit(t,a,'192.0.2.3')[0],400)
        self.assertEqual(self.submit(t,'ZZZZZ')[0],400);self.assertEqual(self.submit(t,a)[0],400)
        t,a,_=self.challenge()
        with s.db() as c:c.execute('UPDATE funding_challenges SET expires=0')
        self.assertEqual(self.submit(t,a)[0],400)
    def test_adaptive_and_traffic_limit(self):
        for i in range(4):
            t,a,j=self.challenge()
            self.assertEqual(j['count'],5+i//2)
            self.assertEqual(self.submit(t,'ZZZZZ')[0],400)
        t,a,j=self.challenge();self.assertEqual(j['count'],7)
        for i in range(4):self.post('request-submit',self.form)
        self.assertEqual(self.submit(t,a)[0],429)
    def test_accepted_limit_survives_deletion(self):
        for i in range(3):
            t,a,_=self.challenge();self.assertEqual(self.submit(t,a,description='Unique proposal '+str(i))[0],201)
            with s.db() as c:c.execute('DELETE FROM requests')
        t,a,_=self.challenge();self.assertEqual(self.submit(t,a,description='Fourth distinct proposal')[0],429)
    def test_independent_stylesheet(self):
        conn=http.client.HTTPConnection('127.0.0.1',self.http.server_port,timeout=5)
        conn.request('GET','/chat/request-captcha.css?v=038')
        r=conn.getresponse();self.assertEqual(r.status,200)
        self.assertIn('text/css',r.getheader('Content-Type'))
        self.assertIn(b'captcha-image',r.read());conn.close()
    def test_trusted_gateway_and_untrusted_header(self):
        gateway=s.ipaddress.ip_address('172.31.0.1')
        def handler(remote,forwarded):
            return types.SimpleNamespace(client_address=(remote,1),headers={'X-Real-IP':forwarded})
        with patch.object(s,'FUNDING_DOCKER_GATEWAY',gateway):
            actual=s.funding_ip(handler(str(gateway),'192.0.2.1'),b'k')
            self.assertEqual(actual,s.funding_ip(handler('127.0.0.1','192.0.2.1'),b'k'))
            self.assertNotEqual(actual,s.funding_ip(handler('172.31.0.2','192.0.2.1'),b'k'))
    def test_secret_persistent(self):
        with s.db() as c:key=s.funding_key(c)
        with s.db() as c:s.funding_schema(c);self.assertEqual(key,s.funding_key(c))
    def test_rotation_ipv6(self):
        self.assertEqual(s.funding_ip(types.SimpleNamespace(client_address=('127.0.0.1',0),headers={'X-Real-IP':'2001:db8:1::1'}),b'k'),s.funding_ip(types.SimpleNamespace(client_address=('127.0.0.1',0),headers={'X-Real-IP':'2001:db8:1::2'}),b'k'))
if __name__=='__main__':unittest.main()
