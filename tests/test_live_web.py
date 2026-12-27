import contextlib,io,os,sys,tempfile,unittest,json,subprocess
from pathlib import Path
from types import SimpleNamespace
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'bin'))
import rescue_live_web as w
class TestPrivateWeb(unittest.TestCase):
    def test_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            old=w.ROOT
            try:
                w.ROOT=Path(tmp)/'live'
                out=io.StringIO()
                with contextlib.redirect_stdout(out): w.init()
                digest,token=out.getvalue().split()
                os.environ['BTCZ_DASHBOARD_WEB_ID']=digest
                w.bind_session('rescue-123-abcdef12')
                d=SimpleNamespace(overall=lambda now:(23,100),estimate_paused=lambda now:False,stream='BP',mode='coinbase_production',host='TEST',stage=6,status='Uploading blockchain snapshot',start=0,transfer_pct=30,transfer_bytes=300,bytes_total=1000,resume_offset=200,rate='1.1 MiB/s',transfer_eta=90,checksum='Pending',host_sample={'CPU':[22]},host_error=False,host_sample_at=__import__('time').monotonic(),standalone=False,state={},metrics={'template_height':'Template RPC height: 1894000','secret':'do not leak'})
                w.publish(d)
                f=w.ROOT/(digest+'.json')
                self.assertNotIn(token,f.read_text())
                self.assertNotIn('do not leak',f.read_text())
                self.assertEqual(f.stat().st_mode&0o777,0o600)
                js=str(Path(__file__).resolve().parents[1]/'bin'/'rescue-live-web.js')
                def get(t,extra=''):
                    return json.loads(subprocess.check_output(['node','-e','const m=require(process.argv[1]);console.log(JSON.stringify(m.readLiveDashboard(process.argv[2],process.argv[3]'+extra+')))',js,str(w.ROOT),t]))
                self.assertEqual(get(token)['hostSample']['CPU'],[22])
                self.assertIsNone(get('a'*64))
                self.assertIsNone(get(token,',Date.now()/1000+86401'))
                w.finish(8,0)
                self.assertTrue(get(token)['completed'])
            finally:
                w.ROOT=old
                os.environ.pop('BTCZ_DASHBOARD_WEB_ID',None)
