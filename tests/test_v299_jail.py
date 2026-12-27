import datetime, fcntl, json, os, pty, select, struct, subprocess, tempfile, termios, time, unittest
from pathlib import Path
from test_rescue_dashboard import ROOT
HELPER=str(ROOT/'rescue-image/bin/keyholder-review.sh')
SCRIPT=r'''set -eu
jqr(){ jq -r "$1 // \"$2\"" "$PLAN_FILE"; }
source "$1"
REVIEW_DIGEST="$(review_plan_digest)"
if [ -t 0 ]; then stty -echo; fi
review_confirm
review_deposit_screen
'''
class TestJail(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.root=Path(self.tmp.name)
        self.h='b'*64
        self.plan=self.root/'plan.json'
        self.plan.write_text(json.dumps({'planHash':self.h,'stream':'BP','sessionId':'rescue-123-bbbbbbbb','coinbasePlan':{'totalAmount':2500},'transactionPolicy':{'returnLockedToSource':True},'redeemDecoded':{'addresses':['t1-test-'+str(i) for i in range(3)]}}))
        (self.root/'plan.hash').write_text(self.h)
        self.status=self.root/'status.json'
        self.write_status()
        self.env=dict(os.environ,TERM='xterm',SESSION_DIR=str(self.root),PLAN_FILE=str(self.plan),HASH=self.h,KH='k1',MODE='coinbase_production',T3='t3-source',SOURCE='t3-source',DEST='t3-source',T3RETURN='t3-source',REQUIRED='3',TOTAL='3',REQAMT='ALL_MINUS_AUTO_FEE',ESTBYTES='1213',MINFEE='0',MAXFEE='0.001',SCAN='0',PIN='123')
    def tearDown(self):self.tmp.cleanup()
    def write_status(self,phase='waiting_keys',h=None,age=0):
        stamp=(datetime.datetime.now(datetime.timezone.utc)-datetime.timedelta(seconds=age)).strftime('%Y-%m-%dT%H:%M:%SZ')
        self.status.write_text(json.dumps({'planHash':h or self.h,'phase':phase,'updatedAt':stamp,'docker':'running','keyholders':{'k1':'received','k2':'connected','k3':'authorized'},'system':{'memory':{'usedPercent':41},'disk':{'usedPercent':67},'load1':'0.42','unexpectedProcesses':[{'args':'SECRET-MUST-NOT-DISPLAY'}]},'debugFiles':{'raw':'SECRET-MUST-NOT-DISPLAY'}}))
    def run_pipe(self,commands):
        return subprocess.run(['bash','-c',SCRIPT,'_',HELPER],input=commands,text=True,capture_output=True,env=self.env,timeout=10)
    def test_presentation(self):
        r=self.run_pipe('4\n2\n3\ny\n')
        self.assertEqual(r.returncode,0,r.stderr)
        for text in ['KEYHOLDER SSH JAIL','WORKFLOW / CURRENT OPERATION','TRANSACTION / VERIFY ADDRESSES','AMOUNT / FEES / UTXOs','RESCUE HOST / REPORTED TELEMETRY','41%','67%','t1-test-2','PLAN CONFIRMED','Reset PIN (private session only): 123','Collez votre clé privée']:
            self.assertIn(text,r.stdout)
        self.assertNotIn('SECRET-MUST-NOT-DISPLAY',r.stdout+r.stderr)
        self.assertEqual(r.stdout.count('Reset PIN'),1)
        self.assertNotIn('\x1b',r.stdout)
    def test_stale_and_mismatch(self):
        for h,age in [(self.h,100),('c'*64,0)]:
            self.write_status(h=h,age=age)
            r=self.run_pipe('Q\n')
            self.assertNotEqual(r.returncode,0)
            self.assertIn('No fresh matching status sample',r.stdout)
            self.assertNotIn('41%',r.stdout)
            self.assertNotIn('Reset PIN',r.stdout)
    def test_live_pty_refresh_and_cancel(self):
        master,slave=pty.openpty()
        fcntl.ioctl(slave,termios.TIOCSWINSZ,struct.pack('HHHH',28,100,0,0))
        proc=subprocess.Popen(['bash','-c',SCRIPT,'_',HELPER],stdin=slave,stdout=slave,stderr=slave,env=self.env)
        os.close(slave)
        def collect_until(needle,timeout=8):
            out=b''; end=time.monotonic()+timeout
            while time.monotonic()<end:
                if select.select([master],[],[],.2)[0]:
                    try: out+=os.read(master,65536)
                    except OSError: break
                    if needle in out:return out
            self.fail('missing '+repr(needle)+' in '+repr(out[-1400:]))
        try:
            initial=collect_until(b'Review command')
            self.assertIn(b'WORKFLOW / CURRENT OPERATION',initial)
            os.write(master,b'4\n')
            collect_until(b'Review command')
            self.write_status(phase='rescanning')
            updated=collect_until(b'Review command',timeout=9)
            self.assertIn(b'rescanning',updated)
            os.write(master,b'not-a-real-secret\n')
            out=collect_until(b'Review command')
            self.assertNotIn(b'not-a-real-secret',out)
            os.write(master,b'Q\n')
            self.assertNotEqual(proc.wait(timeout=5),0)
        finally:
            if proc.poll() is None:proc.kill();proc.wait()
            os.close(master)
