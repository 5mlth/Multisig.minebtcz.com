import pathlib,subprocess,unittest
ROOT=pathlib.Path(__file__).resolve().parents[1]
class RescueSummary(unittest.TestCase):
    def node(self, code):
        subprocess.run(['node','-e',code],cwd=ROOT,check=True)
    def test_proofs_survive_cleaned_container_and_do_not_leak(self):
        self.node("""
const assert=require('assert/strict'),{summarize}=require('./bin/rescue-summary');
const sid='rescue-123-abcdef12', a='a'.repeat(64),b='b'.repeat(64);
const s=summarize({sid,plan:{sessionId:sid,required:3,total:3,stream:'BP',rescueMode:'coinbase_production',privateKey:'SECRET'},
status:{sessionId:sid,phase:'completed_no_wipe',docker:'removed',keyholders:{k1:'received'},txids:[{txid:b,phase:'returning_batch_1'}],debugFiles:{directFinalHex:'SECRET'}},
safe:{sessionId:'rescue-999-abcdef12',txids:[{txid:'c'.repeat(64)}]},
archive:[{txid:a,phase:'shielding_batch_1'},{txid:b,phase:'returning_batch_1'},{txid:'opid-abc'}],
live:{sessionId:sid,nodeAlive:true,hostSampleAge:1,hostSample:{KEYS:['received','received','received','waiting_keys']}}});
assert.equal(s.phase,'completed_no_wipe');assert.equal(s.docker,'removed');assert.equal(s.nodeAlive,false);assert.equal(s.receipts.length,2);
assert.deepEqual(s.receipts.map(x=>x.txid),[a,b]);assert.equal(s.receipts[1].confirmations,undefined);
assert.equal(s.keyholders.k1,'received');assert.ok(!JSON.stringify(s).includes('SECRET'));
""")
    def test_only_explicit_txids_and_confirmations(self):
        self.node("""
const assert=require('assert/strict'),{summarize}=require('./bin/rescue-summary');
const sid='rescue-123-abcdef12', b='b'.repeat(64);
const s=summarize({sid,plan:{sessionId:sid,zwalletMode:'return'},status:{sessionId:sid,phase:'shamir_recovery_complete',returnVerification:{sessionId:sid,txid:b,zeroBalance:true,confirmations:2,amount:5}},live:{sessionId:sid,nodeAlive:true,hostSampleAge:26}});
assert.equal(s.receipts[0].confirmations,2);assert.equal(s.receipts[0].amount,5);assert.equal(s.nodeAlive,false);
const empty=summarize({sid,status:{sessionId:sid,phase:'shamir_backup_verified',opids:[{status:'success',opid:'opid-123'}]}});
assert.deepEqual(empty.receipts,[]);
""")
    def test_read_only_page(self):
        html=(ROOT/'public/coinbase-rescue.html').read_text()
        self.assertIn('Transaction proofs',html)
        self.assertIn('Signing quorum',html)
        for marker in ('Rescue host cluster','Current transfer','Deployment workflow','broadcastBtn','directFinalHex','rescue-hd.js'):
            self.assertNotIn(marker,html)
        js=(ROOT/'public/rescue-status.js').read_text()
        self.assertIn('/api/rescue/summary',js)
        self.assertNotIn('method:',js)
