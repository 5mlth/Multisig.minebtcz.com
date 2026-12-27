import subprocess, unittest
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
class Transparent(unittest.TestCase):
    def test_selection(self):
        script = r"""
const fs=require('fs'), vm=require('vm'), assert=require('assert');
const s=fs.readFileSync('server.js','utf8');
const code=s.slice(s.indexOf('function estimateBtcz3of3OverwinterBytes('),s.indexOf('app.get("/api/rescue/utxo-groups"'));
const ctx={isInputLockedByOtherOrder:(t)=>t==='locked', satsToBtcz:n=>n/1e8,btczToZatoshi:n=>Math.round(n*1e8),RESCUE_GROUP_TARGET_BYTES:2000000};
vm.createContext(ctx);vm.runInContext(code,ctx);
const good={txid:'good',vout:0,height:100,scriptPubKey:'a91400',amount:11,satoshis:1100000000,coinbase:false,spendRestricted:false,coinbaseClassifierMethod:'getrawtransaction-vin-coinbase'};
const rows=[{...good,txid:'coinbase',coinbase:true},{...good,txid:'unknown',coinbaseClassifierMethod:'classification-failed'},{...good,txid:'locked'},{...good,txid:'unconfirmed',height:0},good];
const eligible=rows.filter(ctx.isVerifiedTransparentUtxo);
assert.deepStrictEqual(eligible.map(x=>x.txid),['locked','good']);
const selected=ctx.selectOldestRescueUtxos(eligible,{requestedAmount:10,outputCount:2});
assert(selected.complete);assert.equal(selected.selected.length,1);assert.equal(selected.selected[0].txid,'good');
assert(!ctx.selectOldestRescueUtxos(eligible,{requestedAmount:11,outputCount:2}).complete);
assert(!ctx.selectOldestRescueUtxos([],{requestedAmount:10}).complete);
"""
        subprocess.run(['node','-e',script],cwd=ROOT,check=True)
    def test_policy_and_error_paths(self):
        s=(ROOT/'server.js').read_text()
        w=(ROOT/'bin/keyholder-authorize-start.sh').read_text()
        for code in ('TRANSPARENT_REQUIRES_3_OF_3','TRANSPARENT_CUSTOM_SSH_QUORUM_REQUIRED','TRANSPARENT_DESTINATION_LOCKED','TRANSPARENT_CLASSIFICATION_UNAVAILABLE','NO_TRANSPARENT_UTXOS','INSUFFICIENT_TRANSPARENT_FUNDS','TRANSPARENT_UTXO_SCAN_FAILED'):
            self.assertIn(code,s);self.assertIn(code,w)
        self.assertIn('sourceUtxos.filter(isVerifiedTransparentUtxo)',s)
        self.assertIn('if (!directSelection.complete)',s)
        self.assertIn('redeem_normalized" != 53*53ae',w)
        self.assertIn('const canopyLockedReturn = productionCoinbaseMode || isCanopyMultisigT3(t3Source)',s)
