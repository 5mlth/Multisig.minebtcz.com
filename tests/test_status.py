import sys,tempfile,unittest
from pathlib import Path
sys.path.insert(0,sys.argv.pop(1))
import bridge_store as b
class ContactTests(unittest.TestCase):
    def test_contact_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            db=Path(tmp)/'bridge.sqlite';b.init(db)
            with b.db(db) as c:
                for u,fp,dest,inbox,status in [('K1','fp1','private1','in1','ready'),('K5','fp5','private5','in5','ready'),('K2','fp2','private2',None,'pending'),('K3','old','private3','in3','ready'),('K4','fp4','','','disabled')]:
                    c.execute('INSERT INTO contacts(user,fp,destination,inbox,status,updated) VALUES(?,?,?,?,?,?)',(u,fp,dest,inbox,status,0))
                c.execute("INSERT INTO inboxes VALUES('in1','K1','fp1',1)")
                c.execute("INSERT INTO verified_inboxes VALUES('K1','fp1','in1',1)")
            st=b.state(db,'K1','fp1',['K1','K2','K3','K4','K5','K6'],lambda u:'fp'+u[1:])
            out={v['user']:v for v in st['contacts']}
            self.assertEqual(out['K5'],dict(user='K5',ready=True,verified=False,registration='registered'))
            self.assertEqual(out['K2']['registration'],'registered')
            self.assertEqual(out['K3']['registration'],'reconfirm')
            self.assertEqual(out['K4']['registration'],'missing')
            self.assertEqual(out['K6']['registration'],'missing')
            self.assertTrue(out['K1']['verified'])
            self.assertNotIn('private5',str(st));self.assertNotIn('in5',str(st))
    def test_invalid_and_inbox(self):
        self.assertEqual(b.contact_registration(dict(fp='f',destination='z',inbox=None,status='invalid'),'f'),'invalid')
        self.assertEqual(b.contact_registration(dict(fp='f',destination='',inbox='i',status='inbox-only'),'f'),'inbox-only')
if __name__=='__main__':unittest.main()
