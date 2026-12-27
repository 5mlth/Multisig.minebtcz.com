import unittest, subprocess, json, time, tempfile, pathlib, os, sys, contextlib, io
from types import SimpleNamespace
ROOT=pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'bin'))
import rescue_live_web as w

class WebHeartbeat(unittest.TestCase):
    def test_snapshot_to_private_and_public(self):
        with tempfile.TemporaryDirectory() as tmp:
            old_root=w.ROOT
            old_id=os.environ.get('BTCZ_DASHBOARD_WEB_ID')
            sid='rescue-123-abcdef12'
            try:
                w.ROOT=pathlib.Path(tmp)/'live'
                out=io.StringIO()
                with contextlib.redirect_stdout(out): w.init()
                digest,token=out.getvalue().split()
                os.environ['BTCZ_DASHBOARD_WEB_ID']=digest
                w.bind_session(sid)
                d=SimpleNamespace(overall=lambda now:(100,0),estimate_paused=lambda now:False,stream='BP',mode='coinbase_production',host='TEST',stage=8,status='Rescue monitoring',start=0,transfer_pct=None,transfer_bytes=None,bytes_total=0,resume_offset=0,rate=None,transfer_eta=None,checksum='Verified',host_sample={},host_error=False,host_sample_at=0,standalone=True,state={},metrics={})
                def read_views(offset=0):
                    script="""const m=require(process.argv[1]),now=Date.now()/1000+Number(process.argv[5]);console.log(JSON.stringify([m.readLiveDashboard(process.argv[2],process.argv[3],now),m.readPublicDashboard(process.argv[2],process.argv[4],now)]))"""
                    return json.loads(subprocess.check_output(['node','-e',script,str(ROOT/'bin/rescue-live-web.js'),str(w.ROOT),token,sid,str(offset)]))
                for host,age,error,cleaned,expected in [
                    ({'CONTAINER':'running','NODE':'running','processes':[[10,1,60,'bitcoinzd']]},0,False,False,True),
                    ({'CONTAINER':'running','NODE':'stopped'},0,False,False,False),
                    ({'CONTAINER':'running','processes':[[10,1,60,'bitcoinzd']]},0,False,False,False),
                    ({'CONTAINER':'stopped','NODE':'running'},0,False,False,False),
                    ({'CONTAINER':'running','NODE':'running'},26,False,False,False),
                    ({'CONTAINER':'running','NODE':'running'},0,True,False,False),
                    ({'CONTAINER':'running','NODE':'running'},0,False,True,False),
                ]:
                    d.host_sample=host;d.host_sample_at=time.monotonic()-age;d.host_error=error;d.return_cleaned=cleaned
                    w.publish(d)
                    private,public=read_views()
                    self.assertEqual(private['nodeAlive'],expected)
                    self.assertEqual(public['nodeAlive'],expected)
                    self.assertNotIn('processes',public['hostSample'])
                d.return_cleaned=False;d.host_error=False;d.host_sample={'CONTAINER':'running','NODE':'running'};d.host_sample_at=time.monotonic()
                w.publish(d)
                for view in read_views(26):self.assertFalse(view['nodeAlive'])
            finally:
                w.ROOT=old_root
                if old_id is None:os.environ.pop('BTCZ_DASHBOARD_WEB_ID',None)
                else:os.environ['BTCZ_DASHBOARD_WEB_ID']=old_id

    def test_browser_staleness_and_session(self):
        script=r"""
const fs=require('fs'),vm=require('vm'),assert=require('assert');
const s=fs.readFileSync('public/rescue-hd.js','utf8');
const ctx={num:x=>typeof x==='number'&&Number.isFinite(x)&&x>=0};vm.createContext(ctx);
vm.runInContext(s.slice(s.indexOf('  function nodeHeartbeatAlive'),s.indexOf('  function renderNodeHeart')),ctx);
const check=ctx.nodeHeartbeatAlive, sample={sessionId:'s',nodeAlive:true,hostSampleAge:2};
assert(check(sample,'s',1000,1000,true,false));
assert(check(sample,'s',1000,24000,true,false));
assert(!check(sample,'s',1000,24001,true,false));
assert(!check(sample,'different',1000,1000,true,false));
assert(!check(sample,'s',1000,1000,false,false));
assert(!check(sample,'s',1000,1000,true,true));
assert(!check({...sample,nodeAlive:false},'s',1000,1000,true,false));
assert(!check({...sample,hostSampleAge:null},'s',1000,1000,true,false));
assert(!check(null,'s',1000,1000,true,false));
"""
        subprocess.run(['node','-e',script],cwd=ROOT,check=True)
