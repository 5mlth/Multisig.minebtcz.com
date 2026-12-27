import json, os, pathlib, subprocess, tempfile, unittest
ROOT=pathlib.Path(__file__).resolve().parents[1]
SID='rescue-1798063018108-8dfa6c87'
VOL='btcz-'+SID+'_rescue-runtime'

class Fresh(unittest.TestCase):
    def test_fresh_replaces_orphan_and_running_rescue(self):
        for running in (False,True):
            with self.subTest(running=running), tempfile.TemporaryDirectory() as t:
                root=pathlib.Path(t);base=root/'host';session=base/'current/session';session.mkdir(parents=True)
                (session/'plan.json').write_text(json.dumps({'sessionId':SID,'rescueMode':'coinbase_production','zwalletMode':'reuse'}))
                (session/'status.json').write_text('{"sessionId":"","phase":"shamir_waiting_fragments","docker":"running"}')
                for d in ('incoming','logs','archive','template-cache'):(base/d).mkdir()
                for f in ('incoming/btcz-chain-bootstrap.tar','archive/keep','template-cache/blocks','incoming/old.tar'):(base/f).touch()
                state=root/'state';state.write_text(json.dumps({'running':running,'volumes':[VOL,'btcz-rescue-1-abcdef12_rescue-runtime','unrelated_volume'],'calls':[]}))
                docker=root/'docker';docker.write_text("""#!/usr/bin/env python3
import json,os,sys,pathlib
p=pathlib.Path(os.environ['MOCK_STATE']);s=json.loads(p.read_text());a=sys.argv[1:];s['calls'].append(a)
def save():p.write_text(json.dumps(s))
if a[:2]==['ps','-a']:
    if s['running']:print('btcz-dedicated-rescue-session')
elif a[:2]==['volume','ls']:print('\\n'.join(s['volumes']))
elif a[:2]==['volume','rm']:s['volumes'].remove(a[2])
elif a[:1]==['inspect']:
    print(os.environ['MOCK_BASE']+'/current/session' if '/session' in a[2] else os.environ['MOCK_VOL'])
elif a[:1]==['update'] or a[:1]==['stop']: pass
elif a[:1]==['rm']:s['running']=False
else:sys.exit(99)
save()
""");docker.chmod(0o700)
                script=(ROOT/'bin/install-rescue-host-clean.sh').read_text().replace('base=/opt/btcz-rescue-host','base='+str(base)).replace('/opt/btcz-rescue-quarantine',str(root/'quarantine')).replace('$EUID','0')
                env={**os.environ,'PATH':str(root)+':'+os.environ['PATH'],'MOCK_STATE':str(state),'MOCK_BASE':str(base),'MOCK_VOL':VOL}
                r=subprocess.run(['bash','-s','--','FRESH_RESCUE'],input=script,text=True,capture_output=True,env=env)
                self.assertEqual(r.returncode,0,r.stderr);self.assertIn('HOST_INSTALL_RESCUE_CLEAN',r.stdout)
                result=json.loads(state.read_text())
                self.assertFalse(result['running']);self.assertNotIn(VOL,result['volumes'])
                self.assertIn('btcz-rescue-1-abcdef12_rescue-runtime',result['volumes'])
                self.assertIn('unrelated_volume',result['volumes'])
                self.assertEqual(list((base/'current').iterdir()),[])
                for f in ('incoming/btcz-chain-bootstrap.tar','archive/keep','template-cache/blocks'):self.assertTrue((base/f).exists())
                self.assertFalse((base/'incoming/old.tar').exists())
                self.assertEqual(any(x[0]=='stop' for x in result['calls']),running)
                r=subprocess.run(['bash','-s','--','FRESH_RESCUE'],input=script,text=True,capture_output=True,env=env)
                self.assertEqual(r.returncode,0,r.stderr)

    def test_wizard_and_api(self):
        s=(ROOT/'bin/keyholder-authorize-start.sh').read_text()
        self.assertLess(s.index('host-preflight fresh || return'),s.index('prepare_rescue_for_stream "$sid" "$mode" "$purpose"'))
        s=(ROOT/'bin/remote-host-orchestrator.sh').read_text()
        self.assertIn("remote 'bash -s -- FRESH_RESCUE'",s)
        self.assertIn('remote_layout prepare',s)
        s=(ROOT/'server.js').read_text()
        block=s[s.index('    let freshHostReady=false;'):s.index('    const canopyLockedReturn',s.index('    let freshHostReady=false;'))]
        code="""const assert=require('assert');
const previous={sessionId:'rescue-1-abcdef12',plan:{rescueMode:'coinbase_production'}};
const productionCoinbaseMode=true,req={body:{dedicatedHost:'HOLDER2'}};
const path=require('path'),DATA_DIR='/mock',__dirname='/mock';
""" # dirname is already defined by Node; use a different variable below
        code=code.replace(",__dirname='/mock'","")+"""
const fs={readFileSync:()=> 'HOLDER2'},safeSessionId=x=>x,deployKeyPaths=()=>({priv:'/mock/key'});
let boundHost='HOLDER2',ok=true;
const dedicatedHostIdForSession=()=>boundHost;
const spawnSync=(_p,args)=>{assert.deepEqual(args,['empty-check']);return {status:ok?0:93,stdout:ok?'HOST_EMPTY_FOR_NEW_RESCUE\\n':''};};
const readJson=()=>({phase:'shamir_waiting_fragments',sessionId:''}),RESCUE_STATUS_FILE='',rescueSessionStatusFile=()=>'';
function attempt(){ let error=null; const res={status:n=>({json:o=>({n,...o})})};
"""+block+"""
return {ok:true};}
assert.deepEqual(attempt(),{ok:true});
ok=false;assert.equal(attempt().error,'CURRENT_RESCUE_REQUIRES_REVIEW');
ok=true;boundHost='OTHER';assert.equal(attempt().error,'CURRENT_RESCUE_REQUIRES_REVIEW');
"""
        subprocess.run(['node','-e',code],check=True,capture_output=True)

if __name__=='__main__':unittest.main()
