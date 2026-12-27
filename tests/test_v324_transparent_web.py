import subprocess, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

class TransparentWeb(unittest.TestCase):
    def test_build_route(self):
        script = r"""
const fs=require('fs'), vm=require('vm'), assert=require('assert');
const s=fs.readFileSync('server.js','utf8');
const slice=(a,b)=>s.slice(s.indexOf(a),s.indexOf(b,s.indexOf(a)));
const source='t3'+'A'.repeat(33), dest='t1'+'B'.repeat(33);
const redeem='52'+'21'+'02'+'a'.repeat(64)+'21'+'03'+'b'.repeat(64)+'21'+'02'+'c'.repeat(64)+'53ae';
const good={txid:'a'.repeat(64),vout:0,height:100,scriptPubKey:'a91400',amount:11,satoshis:1100000000,coinbase:false,spendRestricted:false,coinbaseClassifierMethod:'getrawtransaction-vin-coinbase'};
let rows=[{...good,txid:'b'.repeat(64),coinbase:true},{...good,txid:'c'.repeat(64),coinbaseClassifierMethod:'classification-failed'},good], orders=[], calls=[], route, locked=false;
const ctx={
 app:{post:(_,fn)=>route=fn}, cleanupExpiredOrdersAndLocks:()=>{},streamExists:()=>true,streamInfo:()=>({label:'BP',address:source,redeemScript:redeem}),
 getCurrentBlockHeight:async()=>1000, getAddressUtxos:async()=>rows, validateRedeemMatchesT3:async()=>({ok:true,required:2,total:3}),
 rpcCall:async(m,p)=>{calls.push([m,p]);if(m==='validateaddress')return {isvalid:p[0]===dest};if(m==='createrawtransaction')return 'abcd';throw Error(m)},
 normalizeHex:x=>String(x||'').toLowerCase(),isInputLockedByOtherOrder:()=>locked, DEFAULT_FEE:0.00001,DEFAULT_MAX_INPUTS:180,DEFAULT_MAX_ESTIMATED_BYTES:2000000,RESCUE_GROUP_TARGET_BYTES:2000000,
 estimateBytesMultisig:()=>300,satsToBtcz:n=>n/1e8,btczToZatoshi:n=>Math.round(n*1e8),
 txRefId:()=> 'a'.repeat(24),getRequiredSigsFromRedeem:()=>2,getTotalKeysFromRedeem:()=>3,nowIso:()=>'',nowTs:()=>100,PENDING_MS:600000,hashHex:()=>'',normalizePin:()=>'',generateOrderPin:()=> '123',generateOwnerToken:()=> 'd'.repeat(48),
 getOrders:()=>orders,setOrders:(_,o)=>orders=o,lockInputsForOrder:()=>{},buildCliCommands:()=>({}),ownerViewOrder:o=>o,enrichOrderWithSigningMeta:o=>o
};
vm.createContext(ctx);
vm.runInContext(slice('function buildOutputs(','function canonicalDecoded(')+slice('function estimateBtcz3of3OverwinterBytes(','app.get("/api/rescue/utxo-groups"')+slice('app.post("/api/stream/:stream/build"','app.post("/api/decoderawtransaction"'),ctx);
const body={transparentHandoff:true,mode:'send',sourceT3:source,redeemScript:redeem,destination:dest,amount:'10',feeRateSatByte:'1',expiryBlocks:'500'};
async function invoke(b){let code=200,data;await route({params:{stream:'BP'},body:b},{status(n){code=n;return this},json(d){data=d;return this}});return {code,data}}
(async()=>{
 const r=await invoke(body);assert.equal(r.code,200,JSON.stringify(r.data));assert.equal(r.data.order.requiredSigs,2);
 assert.equal(r.data.order.amount,10);assert.equal(r.data.order.feeSats,464);assert.equal(r.data.order.expiryheight,1500);
 assert.equal(r.data.order.inputs.length,1);assert.equal(r.data.order.inputs[0].txid,good.txid);assert.equal(r.data.order.outputs[dest],10);assert.equal(r.data.order.outputs[source],0.99999536);
 assert.equal(r.data.order.unsignedHex,'abcd');assert.equal(orders.length,1);assert.deepEqual(calls.map(x=>x[0]),['validateaddress','createrawtransaction']);
 assert.equal((await invoke({...body,sourceT3:dest})).data.error,'TRANSPARENT_STREAM_CONFIG_MISMATCH');
 assert.equal((await invoke({...body,destination:'t1'+'C'.repeat(33)})).data.error,'TRANSPARENT_DESTINATION_INVALID');
 assert.equal((await invoke({...body,amount:11})).data.error,'INSUFFICIENT_TRANSPARENT_FUNDS');
 locked=true;assert.equal((await invoke(body)).data.error,'NO_TRANSPARENT_UTXOS');locked=false;
 rows=rows.filter(x=>x!==good);assert.equal((await invoke(body)).data.error,'NO_TRANSPARENT_UTXOS');assert.equal(orders.length,1);
})().catch(e=>{console.error(e);process.exitCode=1});
"""
        subprocess.run(['node','-e',script],cwd=ROOT,check=True)

    def test_handoff_routing_and_link(self):
        w=(ROOT/'bin/keyholder-authorize-start.sh').read_text()
        fn=w[w.index('prepare_transparent_web_order() {'):w.index('dedicated_start_rescue_wizard_v130() (')]
        self.assertLess(w.index('prepare_transparent_web_order "$sid" "$t3"'),w.index('Step 3/8 - Dedicated host selection'))
        self.assertIn('/api/stream/$sid/build',fn)
        self.assertIn('stream=%s&order=%s#owner=%s',fn)
        self.assertIn('stream=%s&order=%s\\nOrder PIN',fn)
        self.assertNotIn('wireguard-lifecycle',fn)
        app=(ROOT/'public/app.js').read_text()
        self.assertIn('const detail = await loadOrderDetails(linkedOrder)',app)
        self.assertIn('No other order was selected',app)
        self.assertIn('setValue("toAddress", order.destination',app)
        self.assertIn('order.estimatedBytes ??',app)
        self.assertIn('order.keyholder3Hex,order.keyholder2Hex,order.keyholder1Hex,order.unsignedHex',app)
