import json, os, subprocess, tempfile, unittest
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
HASH='a'*64
SID='rescue-123-abcdef'
class TestStatus(unittest.TestCase):
    def setup_dir(self,d):
        (d/'plan.hash').write_text(HASH)
        (d/'plan.json').write_text(json.dumps({'sessionId':SID,'planHash':HASH}))
        for k in ('k1','k2','k3'):
            (d/'inbox'/k).mkdir(parents=True)
    def receipt(self,d,k,h=HASH):
        (d/'inbox'/k/'receipt.json').write_text(json.dumps({'keyholder':k,'planHash':h,'receivedAt':'2026-12-22T17:00:00Z'}))
    def write(self,d,phase):
        subprocess.run(['bash',str(ROOT/'rescue-image/bin/write-status.sh'),phase,'running'],env={**os.environ,'SESSION_DIR':str(d)},check=True,capture_output=True)
        return json.loads((d/'status.json').read_text())
    def test_named_receipts_and_json(self):
        with tempfile.TemporaryDirectory() as t:
            d=Path(t); self.setup_dir(d)
            self.receipt(d,'k2')
            self.receipt(d,'k3','b'*64)
            st=self.write(d,'waiting_keys')
            self.assertEqual(st['keyholders'],{'k1':'authorized','k2':'received','k3':'authorized'})
            self.assertIsInstance(st['debugFiles'],dict)
            for k in ('k1','k3'): self.receipt(d,k)
            st=self.write(d,'returning_batch_1')
            self.assertEqual(list(st['keyholders'].values()),['received']*3)
            self.assertEqual(self.write(d,'waiting_keys')['phase'],'returning_batch_1')
    def test_read_only_sampler(self):
        with tempfile.TemporaryDirectory() as t:
            d=Path(t); self.setup_dir(d)
            self.receipt(d,'k2'); self.receipt(d,'k1','b'*64)
            (d/'status.json').write_text(json.dumps({'planHash':HASH,'phase':'returning_batch_1','keyholders':{'k1':'-','k2':'-','k3':'-'},'updatedAt':'2026-12-22T17:00:00Z'}))
            script=(ROOT/'bin/rescue-host-telemetry.sh').read_text().split("<<'BTCZ_KEY_STATUS'",1)[1].split('\nBTCZ_KEY_STATUS',1)[0].split('\n',1)[1].replace('/session',str(d))
            def sample(sid):
                return subprocess.check_output(['bash','-s','--',sid],input=script,text=True,stderr=subprocess.DEVNULL).strip()
            self.assertEqual(sample(SID).splitlines()[-1],'KEYS unknown received unknown returning_batch_1 2026-12-22T17:00:00Z')
            self.assertEqual(sample('rescue-other'),'')
            (d/'status.json').write_text('{broken')
            self.assertEqual(sample(SID).splitlines()[-1],'KEYS unknown received unknown unknown -')
    def test_phase_display(self):
        js=(ROOT/'public/coinbase-rescue.js').read_text().split('let refreshing=false;')[0]
        js+='''
const assert=require('assert');
const plan={rescueMode:'coinbase_production',coinbasePlan:{expectedBatchCount:1,batches:[{}]}};
const st=displayRescueStatus({current:{sessionId:'s'},status:{phase:'ssh_start_authorized'},liveDashboard:{sessionId:'s',hostSampleAge:2,hostSample:{KEYS:['unknown','received','unknown','returning_batch_1','-']}}});
assert.equal(st.phase,'returning_batch_1');
assert.equal(st.keyholders.k2,'received');
let flow=renderCoinbaseProductionFlow(st,plan);
for(const label of ['6. Waiting','7. 3/3','7.1 Import','8. Decoding','9. Verifying','10. Redeem','11. Rescue','12. Executing']) assert(flow.includes('[✓] '+label),flow);
assert(flow.includes('[⟳] 13. Returning'));
assert(flow.includes('individual receipts unavailable'));
assert.equal(displayRescueStatus({current:{sessionId:'s'},status:{phase:'waiting_keys'},liveDashboard:{sessionId:'other',hostSampleAge:2,hostSample:{KEYS:['received','received','received','returning_batch_1','-']}}}).phase,'waiting_keys');
'''
        subprocess.run(['node','-e',js],check=True,capture_output=True)
if __name__=='__main__': unittest.main()
