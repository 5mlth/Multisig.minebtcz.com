import pathlib,sys,unittest
from types import SimpleNamespace as NS
from test_room_sync import Sync
sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[1]/"bot"))
from link import relay_reference,has_receipt
import discord

class Native(Sync):
    def setUp(self):
        super().setUp()
        for room in ("BP","ZF","MG"):
            self.c.execute("INSERT INTO discord_sync VALUES(?,?,?,?,NULL,NULL)",(self.cfg['generation'],room,1,"100000000000000101"))
        self.c.commit()
    def invoke(self,op,room="general",**kw):
        import discord_api as api
        with self.c:
            return api.route(self.c,self.cfg,dict(op=op,generation=self.cfg["generation"],room=room,guild=self.cfg["guild"],channel=self.cfg["rooms"][room],**kw),{"HOLDER1":1},{})
    def native(self,id=100000000000000104,room="general",**kw):
        return self.invoke("native",room,id=id,author=100000000000000107,name="member",body="hello",**kw)
    def test_plain_all_humans_no_echo(self):
        a=self.native(); b=self.native()
        self.assertEqual(a["id"],b["id"])
        self.assertIsNone(self.invoke("pull")["message"])
        self.assertEqual(self.c.execute("SELECT count(*) FROM discord_delivery").fetchone()[0],1)
    def test_reply_routes_and_reads(self):
        m=self.add("BP","HOLDER1","stream");self.c.commit()
        self.invoke("pull","BP");self.invoke("ack","BP",id=m)
        a=self.native(room="BP",target=m)
        self.assertEqual(tuple(self.c.execute("SELECT room,reply FROM messages WHERE id=?",(a["id"],)).fetchone()),("BP",m))
        self.assertEqual(self.c.execute("SELECT count(*) FROM discord_read").fetchone()[0],1)
        b=self.native(id=100000000000000105,target_source=100000000000000104)
        self.assertEqual(tuple(self.c.execute("SELECT room,reply FROM messages WHERE id=?",(b["id"],)).fetchone()),("BP",a["id"]))
        self.assertIsNone(self.invoke("pull","BP")["message"])
        self.assertIsNone(self.invoke("pull")["message"])
        with self.assertRaises(ValueError): self.native(id=100000000000000106,target=m)
    def test_old_message_rejected(self):
        self.cfg["since"]=1800000000000
        with self.assertRaises(ValueError): self.native()
    def test_pending_and_new_messages(self):
        first=self.add("general","HOLDER1","out");self.c.commit()
        self.invoke("pull")
        self.native()
        self.invoke("ack",id=first)
        last=self.add("general","HOLDER1","next");self.c.commit()
        self.assertEqual(self.invoke("pull")["message"]["id"],last)
    def test_unknown_deleted_reference_fails(self):
        with self.assertRaises(ValueError):self.native(target_source=100000000000000103,require_target=True)
    def test_stream_slash_still_echoes(self):
        a=self.invoke("reply","MG",id=100000000000000102,author=self.cfg["users"][0],name="Holder1",body="stream")
        self.assertIsNone(self.invoke("pull")["message"])
        self.assertEqual(self.invoke("pull","MG")["message"]["id"],a["id"])

class Parsing(unittest.TestCase):
    def test_plain(self):
        c={"generation":"a"*32}
        msg=NS(content="**[ZF]** · 🖥️ **Holder1** · test · ✓ `#47 · aaaaaaaa`",embeds=[])
        self.assertEqual(relay_reference(c,msg),("ZF",47))
        self.assertIsNone(relay_reference({"generation":"b"*32},msg))
        self.assertTrue(has_receipt(msg))
        msg.content+=" x";self.assertIsNone(relay_reference(c,msg))
    def test_compact(self):
        c={"generation":"a"*32}
        msg=NS(content="",embeds=[discord.Embed(description="**[MG]** · text"),discord.Embed(description="rest · ✓ `#13 · aaaaaaaa`")])
        self.assertEqual(relay_reference(c,msg),("MG",13))
    def test_legacy(self):
        c={"generation":"a"*32}
        msg=NS(content="",embeds=[discord.Embed(title="[GENERAL] · VPS · Holder1",description="hi").set_footer(text="BTCZ:aaaaaaaa:21")])
        self.assertEqual(relay_reference(c,msg),("general",21))
