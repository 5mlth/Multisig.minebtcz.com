import io,json,os,pathlib,subprocess,tempfile,unittest
from unittest.mock import patch
from test_rescue_dashboard import mod
ROOT=pathlib.Path(__file__).resolve().parents[1]
class Heartbeat(unittest.TestCase):
    def test_only_confirmed_fresh_node_pulses(self):
        d=mod.Dashboard(8,"Rescue","BP",0);d.start=100
        for sample,age,error,clean in [
            ("",0,False,False),
            ("CONTAINER running\nPROC 42 0 100 bitcoinzd",0,False,False),
            ("CONTAINER running\nNODE stopped",0,False,False),
            ("CONTAINER running\nNODE unavailable",0,False,False),
            ("CONTAINER stopped\nNODE running",0,False,False),
            ("CONTAINER running\nNODE running",26,False,False),
            ("CONTAINER running\nNODE running",0,True,False),
            ("CONTAINER running\nNODE running",0,False,True),
        ]:
            d.record_host_sample(mod.parse_telemetry(sample),100-age);d.host_error=error;d.return_cleaned=clean
            for t in (100.1,100.6):
                with patch.object(mod.time,"monotonic",return_value=t),patch.object(mod.sys,"stderr",io.TextIOWrapper(io.BytesIO(),encoding="utf-8")):
                    header=d.frame(100,24).splitlines()[1]
                    self.assertIn("\x1b[90m♡\x1b[0m",header)
                    self.assertNotIn("♥",header)
        self.assertNotIn("NODE",mod.parse_telemetry("CONTAINER running\nNODE nonsense"))
    def test_process_detector_is_session_bound(self):
        source=(ROOT/"bin/rescue-host-telemetry.sh").read_text()
        script=source.split("<<'BTCZ_KEY_STATUS' 2>/dev/null || true\n",1)[1].split("receipt(){",1)[0]
        with tempfile.TemporaryDirectory() as tmp:
            p=pathlib.Path(tmp)
            sid="rescue-123-abcdef12"
            plan=p/"plan.json";plan.write_text(json.dumps({"sessionId":sid,"planHash":"a"*64}))
            script=script.replace("/session/plan.json",str(plan))
            fake=p/"ps";fake.write_text('#!/bin/sh\nprintf "%s\\n" "$TEST_PS"\n');fake.chmod(0o755)
            for listing,expected in [("bitcoinzd Ssl\nsshd Ss","running"),("bitcoinzd Z\nbitcoinz-cli R","stopped"),("notbitcoinzd R","stopped"),("bitcoinzd T","stopped")]:
                env={**os.environ,"PATH":str(p)+":"+os.environ["PATH"],"TEST_PS":listing}
                result=subprocess.run(["bash","-s","--",sid],input=script,text=True,capture_output=True,env=env,check=True)
                self.assertEqual(result.stdout.strip(),"NODE "+expected)
                result=subprocess.run(["bash","-s","--","rescue-other"],input=script,text=True,capture_output=True,env=env,check=True)
                self.assertEqual(result.stdout,"")
    def test_web_heart_defaults_to_static(self):
        css=(ROOT/"public/coinbase-rescue-hd.css").read_text()
        html=(ROOT/"public/coinbase-rescue.html").read_text()
        self.assertIn("animation:none}",css.split(".heart{",1)[1])
        self.assertIn(".heart.alive",css)
        self.assertIn("animation:rescue-heartbeat",css)
        self.assertIn('id="nodeHeart" class="heart"',html)
        self.assertIn('>♡</span>',html)
if __name__=="__main__":unittest.main()
