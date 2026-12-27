import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from test_rescue_dashboard import mod

class Reattach(unittest.TestCase):
    def test_interrupted_and_completed_and_replaced(self):
        with tempfile.TemporaryDirectory() as folder:
            data=Path(folder)
            live=data/"ssh-portal"/"live-dashboard"
            rescue=data/"rescue"
            live.mkdir(parents=True); rescue.mkdir()
            sid="rescue-123456789-aabbccdd"
            plan={"sessionId":sid,"stream":"BP","rescueMode":"coinbase_production"}
            cur=rescue/"current-session.json"
            cur.write_text(json.dumps({"sessionId":sid,"plan":plan}))
            (rescue/"status.json").write_text(json.dumps({"sessionId":sid,"phase":"ssh_start_authorized"}))
            snap=live/(sid+".json")
            snapshot={"sessionId":sid,"stage":6,"totalPct":12.4,"elapsed":31,"updatedAt":time.time()-60,"active":True,"operation":"Blockchain template ready"}
            snap.write_text(json.dumps(snapshot))
            d=mod.Dashboard(8,"Rescue monitoring","BP",0)
            d.standalone=d.reattached=True
            d.session_id=sid
            with patch.object(mod.web_live,"root",return_value=live), patch.object(mod,"read_current_metadata",side_effect=lambda: {**json.loads((rescue/"current-session.json").read_text()),"status":mod.web_live.read(rescue/"status.json")}):
                self.assertTrue(mod.refresh_reattached(d))
                self.assertEqual(d.stage,6)
                self.assertEqual(d.replay_state,"INTERRUPTED")
                self.assertEqual(d.overall()[0],12.4)
                self.assertIn("INTERRUPTED",d.frame(120,40))
                self.assertNotIn("Deployment complete",d.frame(120,40))
                snapshot.update(updatedAt=time.time(),completed=True,stage=8,totalPct=100)
                snap.write_text(json.dumps(snapshot))
                self.assertTrue(mod.refresh_reattached(d))
                self.assertEqual(d.replay_state,"DEPLOYED")
                self.assertEqual(d.overall()[0],100)
                cur.write_text(json.dumps({"sessionId":"rescue-999-aabbccdd"}))
                self.assertFalse(mod.refresh_reattached(d))
    def test_no_snapshot_does_not_fabricate_completion(self):
        with tempfile.TemporaryDirectory() as folder:
            data=Path(folder); live=data/"ssh-portal"/"live-dashboard"; rescue=data/"rescue"
            live.mkdir(parents=True); rescue.mkdir()
            sid="rescue-123456789-aabbccdd"
            (rescue/"current-session.json").write_text(json.dumps({"sessionId":sid,"plan":{"sessionId":sid,"stream":"BP"}}))
            d=mod.Dashboard(8,"Rescue monitoring","BP",0)
            d.standalone=d.reattached=True; d.session_id=sid
            with patch.object(mod.web_live,"root",return_value=live), patch.object(mod,"read_current_metadata",side_effect=lambda: {**json.loads((rescue/"current-session.json").read_text()),"status":mod.web_live.read(rescue/"status.json")}):
                self.assertTrue(mod.refresh_reattached(d))
                self.assertEqual(d.stage,5)
                self.assertEqual(d.overall()[0],0)
