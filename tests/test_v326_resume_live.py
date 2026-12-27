import json, os, tempfile, time, unittest, hashlib, subprocess
from pathlib import Path
from unittest.mock import Mock, patch
from test_rescue_dashboard import mod
from test_v305_permissions import reader

SID="rescue-123-aabbccdd"
PLAN={"sessionId":SID,"stream":"BP","rescueMode":"coinbase_production"}
ROOT=Path(__file__).resolve().parents[1]

class ResumeLive(unittest.TestCase):
    def test_resume_polls_and_keeps_samples(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ,{"BTCZ_DASHBOARD_TELEMETRY":"1"}):
            path=Path(folder); now=time.time()
            snap={"sessionId":SID,"host":"HOLDER2","sshUser":"btcz-rescue","createdAt":now-900,"updatedAt":now-900,"stage":8,"completed":True,"totalPct":100,"details":{"8":{"relay":"Signing relay TCP port: 24336"}}}
            (path/(SID+".json")).write_text(json.dumps(snap))
            current={"sessionId":SID,"plan":PLAN,"dedicatedHost":"HOLDER2","status":{"sessionId":SID,"phase":"ssh_start_authorized"}}
            d=mod.Dashboard(8,"Rescue monitoring","BP",0);d.reattached=d.standalone=True;d.session_id=SID
            with patch.object(mod.web_live,"root",return_value=path),patch.object(mod,"read_current_metadata",return_value=current):
                self.assertTrue(mod.refresh_reattached(d))
                self.assertTrue(d.resume_authorized)
                self.assertEqual((d.host,d.wg_ip,d.ssh_user),("HOLDER2","10.99.0.2","btcz-rescue"))
                self.assertIn("24336",d.frame(120,40))
                sampler=mod.HostSampler(d)
                proc=Mock();proc.poll.return_value=0;proc.returncode=0
                proc.communicate.return_value=(b"CPU 12\nCONTAINER running\nNODE running\n",None)
                with patch.object(mod.subprocess,"Popen",return_value=proc) as call:
                    sampler.tick()
                    self.assertEqual(call.call_args.args[0][1:],["telemetry",SID])
                    self.assertEqual(call.call_args.kwargs["env"]["BTCZ_DEDICATED_HOST_ID"],"HOLDER2")
                    sampler.tick()
                self.assertTrue(mod.web_live.node_alive(d,time.monotonic()))
                measured=d.host_sample_at
                self.assertTrue(mod.refresh_reattached(d))
                self.assertEqual(d.host_sample_at,measured)
                self.assertTrue(mod.web_live.node_alive(d,time.monotonic()))
                mod.web_live.publish_resume(d)
                overlay=json.loads((path/(SID+".telemetry.json")).read_text())
                self.assertTrue(overlay["nodeAlive"])
                self.assertEqual(json.loads((path/(SID+".json")).read_text()),snap)
                token="a"*64
                digest=hashlib.sha256(token.encode()).hexdigest()
                (path/(digest+".json")).write_text(json.dumps(snap))
                for file in path.iterdir(): file.chmod(0o600)
                script="""const m=require(process.argv[1]),now=Date.now()/1000+Number(process.argv[5]);console.log(JSON.stringify([m.readLiveDashboard(process.argv[2],process.argv[3],now),m.readPublicDashboard(process.argv[2],process.argv[4],now)]))"""
                def read(offset=0):
                    return json.loads(subprocess.check_output(["node","-e",script,str(ROOT/"bin/rescue-live-web.js"),folder,token,SID,str(offset)]))
                for view in read():
                    self.assertTrue(view["nodeAlive"])
                    self.assertTrue(view["completed"])
                for view in read(26):self.assertFalse(view["nodeAlive"])
                current["hostCleaned"]=True
                self.assertTrue(mod.refresh_reattached(d))
                self.assertFalse(d.resume_authorized)
                mod.web_live.publish_resume(d)
                for view in read():self.assertFalse(view["nodeAlive"])
                current["dedicatedHost"]="OTHER"
                self.assertFalse(mod.refresh_reattached(d))

    def test_root_view_only_pinned_host(self):
        folder=reader.BASE/"sessions"/SID
        auth={"sessionId":SID,"stream":"BP","dedicatedHost":"HOLDER2","ok":True}
        def get(p):
            if p==folder/"start-authorized.json":return auth
            if p==reader.BASE/"status.json":return {}
            raise FileNotFoundError(p)
        with patch.object(reader,"get",side_effect=get):
            self.assertEqual(reader.view(SID,folder,PLAN)["dedicatedHost"],"HOLDER2")
            auth["sessionId"]="rescue-999-aabbccdd"
            self.assertEqual(reader.view(SID,folder,PLAN)["dedicatedHost"],"")

