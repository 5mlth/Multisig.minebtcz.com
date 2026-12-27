import pathlib,subprocess,unittest
ROOT=pathlib.Path(__file__).resolve().parents[1]
class Infrastructure(unittest.TestCase):
    def node(self, code):
        subprocess.run(['node','-e',code],cwd=ROOT,check=True)
    def test_independent_health_and_port_allowlist(self):
        self.node("""
const assert=require('assert/strict'),{projectInfrastructure}=require('./bin/rescue-infrastructure');
const s=projectInfrastructure({template:{running:false,rpcOk:false,blocks:9,rpcPort:'1979',rpcHost:'SECRET'},reference:{blocks:20,headers:20,initialblockdownload:false,rpcPassword:'SECRET'},referencePort:'1980',wireguardPort:'51820'});
assert.equal(s.template.state,'stopped');assert.equal(s.template.blocks,null);assert.equal(s.reference.state,'ready');assert.equal(s.reference.port,1980);assert.equal(s.wireguardPort,51820);assert.ok(!JSON.stringify(s).includes('SECRET'));
const t=projectInfrastructure({template:{running:true,rpcOk:true,blocks:10,headers:20},reference:null,referencePort:'evil',wireguardPort:99999});
assert.equal(t.template.state,'syncing');assert.equal(t.template.percent,50);assert.equal(t.reference.state,'unavailable');assert.equal(t.reference.port,null);assert.equal(t.wireguardPort,null);
""")
    def test_shared_cache(self):
        self.node("""
const assert=require('assert/strict'),{createInfrastructureCache}=require('./bin/rescue-infrastructure');
(async()=>{let calls=0,now=0;const read=createInfrastructureCache(async()=>++calls,{clock:()=>now,ttl:15});
assert.deepEqual(await Promise.all([read(),read(),read()]),[1,1,1]);now=10;assert.equal(await read(),1);now=16;assert.equal(await read(),2);assert.equal(calls,2);})().catch(e=>{console.error(e);process.exitCode=1;});
""")
    def test_relay_port_and_deploy_label(self):
        self.node("""
const assert=require('assert/strict'),{summarize}=require('./bin/rescue-summary'),{readSigningRelayPort,readPublicDashboard}=require('./bin/rescue-live-web');
const fs=require('fs'),os=require('os'),path=require('path'),root=fs.mkdtempSync(path.join(os.tmpdir(),'relay-')),sid='rescue-123-abcdef12';
try{const f=path.join(root,sid+'.json');fs.writeFileSync(f,JSON.stringify({createdAt:100,updatedAt:100,sessionId:sid,details:{8:{relay:'Signing relay TCP port: 24336'}}}),{mode:0o600});
assert.equal(readSigningRelayPort(root,sid,101),24336);assert.equal(readSigningRelayPort(root,'rescue-999-abcdef12',101),null);
assert.ok(!JSON.stringify(readPublicDashboard(root,sid,101)).includes('24336'));
const data={sid,status:{sessionId:sid,phase:'unknown'},live:{sessionId:sid,active:true,completed:false,hostSampleAge:1,hostSample:{CONTAINER:'absent'}},relayPort:24336};
assert.equal(summarize(data).phase,'deploying');assert.equal(summarize(data).signingPort,null);
data.live.hostSample.CONTAINER='running';assert.equal(summarize(data).signingPort,24336);
assert.equal(summarize({...data,cleaned:{sessionId:sid}}).signingPort,null);
}finally{fs.rmSync(root,{recursive:true,force:true});}
""")
    def test_observer_does_not_start_template(self):
        source=(ROOT/'rescue-controller.js').read_text()
        self.assertIn("if (!readOnly && !out.running",source)
        self.assertIn("templateDaemonStatus(req.query.readonly==='1')",source)
        self.assertIn("if (readOnly) {",source)
        html=(ROOT/'public/coinbase-rescue.html').read_text()
        for label in ('Docker Template','Reference node','WireGuard','Keyholder SSH','Transaction proofs'):
            self.assertIn(label,html)
        self.assertNotIn('Rescue host cluster',html)
