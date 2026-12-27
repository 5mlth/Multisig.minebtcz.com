import pathlib,sys,sqlite3,unittest
sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[1]/"chat"))
import discord_api as api

class Sync(unittest.TestCase):
    def setUp(self):
        self.c=sqlite3.connect(":memory:"); self.c.row_factory=sqlite3.Row
        self.c.executescript("""
        CREATE TABLE messages(id INTEGER PRIMARY KEY AUTOINCREMENT,room TEXT,user TEXT,body TEXT,created INTEGER,reply INTEGER);
        CREATE TABLE attachments(message INTEGER);
        CREATE TABLE removed_messages(id INTEGER PRIMARY KEY,room TEXT);
        CREATE TABLE bridge_imports(message INTEGER,source TEXT DEFAULT "public",auth TEXT DEFAULT "inbox-associated");
        CREATE TABLE mail_imports(message INTEGER);
        CREATE TABLE operation_audit(actor TEXT,action TEXT,room TEXT,created INTEGER);
        """)
        api.init(self.c)
        self.cfg=dict(generation="a"*32,guild=100000000000000102,rooms={r:100000000000000103 for r in api.ROOMS},mode="single-channel",roles=[],users=[100000000000000104])
        self.add("general","HOLDER1","old")
        self.c.execute("INSERT OR IGNORE INTO discord_sync VALUES(?,?,?,?,NULL,NULL)",(self.cfg['generation'],"general",1,"100000000000000105"));self.c.commit()
    def add(self,room,user,body):
        return self.c.execute("INSERT INTO messages(room,user,body,created) VALUES(?,?,?,0)",(room,user,body)).lastrowid
    def call(self,op,**kw):
        with self.c:
            return api.route(self.c,self.cfg,dict(op=op,generation=self.cfg["generation"],room="general",guild=self.cfg["guild"],channel=self.cfg["rooms"]["general"],**kw),{"HOLDER1":1},{"HOLDER1":"Holder1"})
    def test_no_history_or_private(self):
        self.add("dm-1-2","HOLDER1","secret");self.add("general","guest-1","guest")
        self.c.execute("INSERT INTO attachments VALUES(?)",(self.add("general","HOLDER1","file"),))
        self.c.execute("INSERT INTO bridge_imports(message) VALUES(?)",(self.add("general","HOLDER1","ztext"),))
        self.c.execute("INSERT INTO mail_imports VALUES(?)",(self.add("general","HOLDER1","email"),))
        self.c.commit()
        self.assertIsNone(self.call("pull")["message"])
        mid=self.add("general","HOLDER1","new");self.c.commit()
        self.assertEqual(self.call("pull")["message"]["id"],mid)
        self.assertTrue(self.call("pull")["retry"])
        self.call("ack",id=mid)
        self.assertIsNone(self.call("pull")["message"])
    def test_funding_notice_relay_once(self):
        self.add("MG","system:funding","not General")
        mid=self.add("general","system:funding","New funding request submitted for BP · Pending review.")
        self.c.commit()
        m=self.call("pull")["message"]
        self.assertEqual((m["id"],m["author"],m["origin"]),(mid,"Keybridge","System"))
        self.assertEqual(self.call("pull")["message"]["id"],mid)
        self.call("ack",id=mid)
        self.call("read",id=mid,author=self.cfg["users"][0])
        self.assertIsNone(self.call("pull")["message"])
    def test_external_activation_and_read(self):
        old=self.add("general","HOLDER1","old external")
        self.c.execute("INSERT INTO mail_imports VALUES(?)",(old,))
        self.cfg["external_after"]=old
        email=self.add("general","HOLDER1","email")
        self.c.execute("INSERT INTO mail_imports VALUES(?)",(email,))
        private=self.add("general","HOLDER1","should not relay")
        self.c.execute("INSERT INTO bridge_imports VALUES(?,?,?)",(private,"dm:private","dm-external"))
        ztext=self.add("general","HOLDER1","ztext")
        self.c.execute("INSERT INTO bridge_imports VALUES(?,?,?)",(ztext,"public","reply-code"))
        self.c.commit()
        m=self.call("pull")["message"]
        self.assertEqual((m["id"],m["origin"]),(email,"Email"))
        with self.assertRaises(ValueError): self.call("read",id=email,author=self.cfg["users"][0])
        self.call("ack",id=email)
        self.call("read",id=email,author=self.cfg["users"][0])
        self.call("read",id=email,author=self.cfg["users"][0])
        self.assertEqual(self.c.execute("SELECT count(*) FROM discord_read").fetchone()[0],1)
        m=self.call("pull")["message"]
        self.assertEqual((m["id"],m["origin"]),(ztext,"Z-Text"))
        self.call("ack",id=ztext)
        self.assertIsNone(self.call("pull")["message"])
        with self.assertRaises(ValueError):self.call("read",id=ztext,author=100000000000000108)
    def test_ztext_snapshot(self):
        self.cfg["external_after"]=1
        mid=self.add("general","HOLDER1","memo")
        self.c.execute("INSERT INTO bridge_imports VALUES(?,?,?)",(mid,"public","inbox-associated"))
        self.c.commit()
        req=dict(op="pull",generation=self.cfg["generation"],room="general",guild=self.cfg["guild"],channel=self.cfg["rooms"]["general"])
        with self.c: result=api.route(self.c,self.cfg,req,{"HOLDER1":1},{},lambda c,m:{"chainState":"confirmed","chainConfirmations":3})
        self.assertIn("3 blockchain confirmations",result["message"]["detail"])
        self.assertIn("not independently verified",result["message"]["detail"])
    def test_slash_reply_dedup_and_single_echo(self):
        args=dict(id=100000000000000106,author=self.cfg["users"][0],body="Hi",name="holder1")
        a=self.call("reply",**args);b=self.call("reply",**args)
        self.assertEqual(a["id"],b["id"])
        self.assertEqual(self.c.execute("SELECT count(*) FROM discord_imports").fetchone()[0],1)
        self.assertTrue(self.c.execute("SELECT user FROM messages ORDER BY id DESC LIMIT 1").fetchone()[0].startswith("discord:"))
        delivery=self.call("pull")["message"]
        self.assertEqual(delivery["id"],a["id"]);self.assertEqual(delivery["origin"],"Discord")
        self.call("ack",id=delivery["id"])
        self.assertIsNone(self.call("pull")["message"])
    def test_unauthorized_no_cursor_advance(self):
        with self.assertRaises(ValueError):
            self.call("reply",id=100000000000000106,author=100000000000000108,body="bad",name="fake")
        self.assertEqual(self.call("state")["discord"],100000000000000105)
    def test_mismatched_channel(self):
        with self.assertRaises(ValueError):
            api.route(self.c,self.cfg,dict(op="pull",generation=self.cfg["generation"],guild=self.cfg["guild"],room="general",channel=100000000000000108),{"HOLDER1":1},{})
    def test_wrong_ack(self):
        with self.assertRaises(ValueError): self.call("ack",id=3)
    def test_out_of_order_interactions(self):
        for i in (24,21):
            self.call("reply",id=100000000000000101+i,author=self.cfg["users"][0],body="Hi",name="holder1")
        self.assertEqual(self.c.execute("SELECT count(*) FROM discord_imports").fetchone()[0],2)
    def test_ordinary_messages_disabled(self):
        with self.assertRaises(ValueError):
            self.call("inbound",id=100000000000000106,skip=True)
    def test_same_channel_different_rooms(self):
        self.c.execute("INSERT OR IGNORE INTO discord_sync VALUES(?,?,?,?,NULL,NULL)",(self.cfg['generation'],"BP",1,"100000000000000105"));self.c.commit()
        req=dict(op="reply",generation=self.cfg["generation"],guild=self.cfg["guild"],room="BP",channel=self.cfg["rooms"]["BP"],id=100000000000000107,author=self.cfg["users"][0],body="BP only",name="Holder1")
        with self.c: result=api.route(self.c,self.cfg,req,{"HOLDER1":1},{})
        self.assertIsNone(self.call("pull")["message"])
        self.assertEqual(self.c.execute("SELECT room FROM messages WHERE id=?",(result["id"],)).fetchone()[0],"BP")
