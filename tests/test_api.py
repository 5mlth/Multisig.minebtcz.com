import json,os,sys,types,tempfile,unittest
sys.path.insert(0,sys.argv.pop(1))
tmp=tempfile.TemporaryDirectory()
os.environ.update(CHAT_DATA=tmp.name+'/data',CHAT_TICKETS=tmp.name+'/tickets',CHAT_MIN_FREE_BYTES='0')
stub=types.ModuleType('identity');stub.HOLDERS={'K1':1,'K5':5};stub.ROOMS=('general','BP','ZF','MG');stub.fingerprint=lambda k,u:'fp-'+u;stub.roles=lambda c:{}
sys.modules['identity']=stub
import server as s
class H:
    def user(self):return 'K1'
    def send(self,n,data):self.status=n;self.data=data
    def err(self,n,msg):self.send(n,{'error':msg})
class ApiTest(unittest.TestCase):
    def test_email_flags_both_views(self):
        with s.db() as c:
            c.execute("INSERT INTO emergency_contacts(user,email,fp,notify,updated,verified) VALUES('K5','private@example.com','fp-K5',1,0,0)")
        h=H(); h.path='/chat/api/state';s.Handler.do_GET(h)
        k5=next(x for x in h.data['holders'] if x['id']=='K5')
        self.assertEqual(k5['emergencyContactStatus'],'unverified')
        self.assertFalse(k5['emergencyContactActive'])
        self.assertNotIn('private@example.com',json.dumps(h.data))
        h.path='/chat/api/contacts';s.Handler.do_GET(h)
        k5=next(x for x in h.data['contacts'] if x['user']=='K5')
        self.assertEqual(k5['status'],'unverified')
        self.assertNotIn('private@example.com',json.dumps(h.data))
if __name__=='__main__':unittest.main()
