import json, os, subprocess, tempfile, unittest
from pathlib import Path
from test_rescue_dashboard import mod, ROOT
class TestV298(unittest.TestCase):
    def test_monitor_keeps_port_and_completion(self):
        d=mod.Dashboard(8,'Rescue monitoring','BP',529)
        d.cluster_enabled=True
        d.standalone=True
        d.feed('Public signing relay: keyholder@multisig.example.invalid -p 24489')
        d.state={'8':{'metrics':dict(d.metrics),'seconds':211}}
        for size in [(80,24),(132,32),(55,21)]:
            for cluster in (False,True):
                d.cluster=cluster
                frame=d.frame(*size)
                self.assertIn('24489',frame)
                self.assertIn('100.0%',frame)
                self.assertIn('Q exit',frame)
                self.assertLess(len(frame.splitlines()),size[1])
        d.state={}
        self.assertNotIn('24489',d.frame(80,24))
    def test_public_projection(self):
        with tempfile.TemporaryDirectory() as tmp:
            session='rescue-123-abcdef12'
            p=Path(tmp)/(session+'.json')
            p.write_text(json.dumps(dict(sessionId=session, createdAt=100,updatedAt=105,stage=8,active=True,host='PRIVATEHOST',operation='PRIVATE TEXT',hostSampleAge=0,hostSample={'CPU':[22],'ETH':['private0',1,2,3],'processes':[[123,4,5,'bitcoinzd']]},details={'8':{'relay':'Signing relay TCP port: 24489'}})))
            p.chmod(0o600)
            js=ROOT/'bin/rescue-live-web.js'
            def get(s,now):
                return json.loads(subprocess.check_output(['node','-e','console.log(JSON.stringify(require(process.argv[1]).readPublicDashboard(process.argv[2],process.argv[3],Number(process.argv[4]))))',str(js),tmp,s,str(now)]))
            result=get(session,110)
            self.assertEqual(result['hostSample']['CPU'],[22])
            self.assertEqual(result['hostSample']['ETH'][0],'ETH')
            self.assertIsNone(result['operation'])
            for forbidden in ['PRIVATEHOST','private0','24489','processes','details']:
                self.assertNotIn(forbidden,json.dumps(result))
            self.assertFalse(get(session,140)['active'])
            self.assertEqual(get(session,140)['hostSample'],{})
            self.assertIsNone(get('rescue-124-abcdef12',110))
    def test_review_gate(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/'plan.json'
            h='a'*64
            p.write_text(json.dumps({'planHash':h,'stream':'BP','sessionId':'rescue-123-abcdef12','transactionPolicy':{'returnLockedToSource':True},'redeemDecoded':{'addresses':['t1-test1','t1-test2','t1-test3']}}))
            (Path(tmp)/'plan.hash').write_text(h+'\n')
            env=dict(os.environ,SESSION_DIR=tmp,PLAN_FILE=str(p),HASH=h,KH='k1',MODE='coinbase_production',T3='t3-source',SOURCE='t3-source',DEST='t3-source',T3RETURN='t3-source',REQUIRED='3',TOTAL='3',REQAMT='ALL_MINUS_AUTO_FEE',ESTBYTES='1213',MINFEE='0',MAXFEE='0.001',SCAN='0')
            script=r'''set -eu
jqr(){ jq -r "$1 // \"$2\"" "$PLAN_FILE"; }
source "$1"
REVIEW_DIGEST="$(review_plan_digest)"
review_confirm
'''
            def run(data, **overrides):
                return subprocess.run(['bash','-c',script,'_',str(ROOT/'rescue-image/bin/keyholder-review.sh')],input=data,text=True,capture_output=True,env=env|overrides)
            r=run('secret-test\nR\ny\n')
            self.assertEqual(r.returncode,0,r.stderr)
            self.assertNotIn('secret-test',r.stdout+r.stderr)
            self.assertIn('t1-test1',r.stdout)
            self.assertNotEqual(run('Q\n').returncode,0)
            self.assertNotEqual(run('y\n',DEST='t3-other').returncode,0)
            mutation=script.replace('review_confirm','printf " " >> "$PLAN_FILE"\nreview_confirm')
            self.assertNotEqual(subprocess.run(['bash','-c',mutation,'_',str(ROOT/'rescue-image/bin/keyholder-review.sh')],input='y\n',text=True,capture_output=True,env=env).returncode,0)
