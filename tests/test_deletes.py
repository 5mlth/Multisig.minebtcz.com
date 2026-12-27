from test_native import Native
import discord_api as api

class Deletion(Native):
    def delete(self,c,mid):
        c.execute("INSERT OR IGNORE INTO removed_messages SELECT id,room FROM messages WHERE id=?",(mid,))
        c.execute("DELETE FROM discord_delivery WHERE message=?",(mid,))
        c.execute("DELETE FROM discord_read WHERE message=?",(mid,))
        c.execute("DELETE FROM messages WHERE id=?",(mid,))
    def invoke(self,op,room="general",**kw):
        with self.c:
            return api.route(self.c,self.cfg,dict(op=op,generation=self.cfg["generation"],room=room,guild=self.cfg["guild"],channel=self.cfg["rooms"][room],**kw),{"HOLDER1":1},{},delete_message=self.delete)
    def test_source_removal_and_idempotence(self):
        a=self.native()
        self.assertTrue(self.invoke("native_delete",id=100000000000000102)["deleted"])
        self.assertFalse(self.invoke("native_delete",id=100000000000000102)["deleted"])
        self.assertIsNone(self.c.execute("SELECT id FROM messages WHERE id=?",(a["id"],)).fetchone())
        self.assertEqual(self.native()["id"],a["id"]) # cannot reimport
    def test_bot_copy_delete_does_not_erase_vps(self):
        mid=self.add("general","HOLDER1","out");self.c.commit()
        self.invoke("pull");self.invoke("ack",id=mid,discord_id=100000000000000103)
        self.assertFalse(self.invoke("native_delete",id=100000000000000103)["deleted"])
        self.assertIsNotNone(self.c.execute("SELECT id FROM messages WHERE id=?",(mid,)).fetchone())
        with self.c: self.delete(self.c,mid)
        self.assertEqual(self.invoke("delete_pull")["items"],[dict(room="general",message=mid,discord_id="100000000000000103")])
        self.invoke("delete_ack",id=mid,discord_id=100000000000000103)
        self.assertEqual(self.invoke("delete_pull")["items"],[])
    def test_pending_deleted(self):
        mid=self.add("BP","HOLDER1","abc");self.c.commit()
        self.invoke("pull","BP")
        with self.c: self.delete(self.c,mid)
        self.assertEqual(self.invoke("pull","BP")["deleted_pending"],mid)
        self.invoke("replica_register",items=[["BP",mid,100000000000000106]])
        self.invoke("ack","BP",id=mid)
        self.assertEqual(len(self.invoke("delete_pull")["items"]),1)
        self.assertIsNone(self.c.execute("SELECT * FROM discord_delivery WHERE message=?",(mid,)).fetchone())
    def test_reconciliation_never_deletes_slash(self):
        a=self.invoke("reply",id=100000000000000101,author=self.cfg["users"][0],body="hi",name="holder1")
        self.assertFalse(self.invoke("native_delete",id=100000000000000101,reconcile=True)["deleted"])
        self.assertIsNotNone(self.c.execute("SELECT id FROM messages WHERE id=?",(a["id"],)).fetchone())
        self.native()
        self.assertTrue(self.invoke("native_delete",id=100000000000000102,reconcile=True)["deleted"])
    def test_backfill_existing_tombstone(self):
        mid=self.add("general","HOLDER1","legacy");self.c.commit()
        with self.c:self.delete(self.c,mid)
        self.invoke("replica_register",items=[["general",mid,100000000000000104],["BP",mid,100000000000000105]])
        self.assertEqual(len(self.invoke("delete_pull")["items"]),1)
