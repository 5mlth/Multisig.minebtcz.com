import base64, hashlib, importlib.util, json, pathlib, subprocess, tempfile, unittest
ROOT=pathlib.Path(__file__).resolve().parents[1]
spec=importlib.util.spec_from_file_location('public_manifest',ROOT/'bin/public-wallet-manifest.py')
m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)
spec=importlib.util.spec_from_file_location('install314',ROOT/'bin/install-rescue-clean.py')
clean=importlib.util.module_from_spec(spec);spec.loader.exec_module(clean)
def fixture():
    return dict(session='rescue-1-abcdef12',planHash='a'*64,planDigest='b'*64,destination='t3example',version=306,threshold=3,height=100,zAddress='zs'+'a'*60,stream='BP',commitments=dict(k1='a'*64,k2='b'*64,k3='c'*64))
def encode(b):return base64.urlsafe_b64encode(json.dumps(b).encode()).decode()
class WalletSetup(unittest.TestCase):
    def test_public_manifest_only(self):
        b=fixture()
        self.assertEqual(m.parse(encode(b),'BP','t3example'),b)
        for raw in ('BTCZ303.'+encode(b),encode(dict(b,share='synthetic')),encode(dict(b,version=303)),encode(dict(b,height=True))):
            with self.assertRaises(Exception):m.parse(raw,'BP','t3example')
        for stream,dest in [('MG','t3example'),('BP','t3other')]:
            with self.assertRaises(ValueError):m.parse(encode(b),stream,dest)
    def test_recovery_without_registry_and_conflict(self):
        script="""const assert=require('assert'),fs=require('fs'),os=require('os'),path=require('path');
const r=require('./bin/zwallet-registry');const b=JSON.parse(process.argv[1]);
const root=fs.mkdtempSync(path.join(os.tmpdir(),'btcz314-'));
try {
assert.deepStrictEqual(r.chooseBackup(root,'BP','t3example','reuse',b),b);
assert.deepStrictEqual(r.chooseBackup(root,'BP','t3example','verify',b),b);
assert(!fs.existsSync(path.join(root,'zwallets')));
assert.throws(()=>r.chooseBackup(root,'BP','t3example','new',b),/MANIFEST_NOT_ALLOWED/);
assert.throws(()=>r.chooseBackup(root,'MG','t3example','reuse',b),/MANIFEST_INVALID/);
assert.throws(()=>r.chooseBackup(root,'BP','t3example','reuse',{...b,share:'synthetic'}),/MANIFEST_INVALID/);
const sid='rescue-2-abcdef12',dir=path.join(root,'sessions',sid);fs.mkdirSync(dir,{recursive:true});
const p={sessionId:sid,stream:'BP',t3Source:'t3example',rescueMode:'coinbase_production',zwalletBackup:b};
fs.writeFileSync(path.join(dir,'plan.json'),JSON.stringify(p));
fs.writeFileSync(path.join(dir,'zwallet-public.json'),JSON.stringify({sessionId:sid,backup:b}));
assert.deepStrictEqual(r.register(root,sid),b);
assert.throws(()=>r.chooseBackup(root,'BP','t3example','new'),/ALREADY_REGISTERED/);
assert.throws(()=>r.chooseBackup(root,'BP','t3example','reuse',{...b,zAddress:'zs'+'b'.repeat(60)}),/MANIFEST_MISMATCH/);
}finally{fs.rmSync(root,{recursive:true,force:true});}"""
        subprocess.run(['node','-e',script,json.dumps(fixture())],cwd=ROOT,check=True)
    def test_install_recovers_matching_verified_public_record(self):
        b=fixture(); sid='rescue-2-abcdef12'
        p=dict(sessionId=sid,stream='BP',rescueMode='coinbase_production',t3Source='t3example',zwalletBackup=b)
        with tempfile.TemporaryDirectory() as td:
            root=pathlib.Path(td)
            clean.register(root,json.dumps(p).encode(),dict(sessionId=sid,backup=b))
            self.assertEqual(clean.read(root/'zwallets/BP.json'),b)
            with self.assertRaises(ValueError):
                clean.register(root,json.dumps(p).encode(),dict(sessionId=sid,backup=dict(b,zAddress='zs'+'b'*60)))
    def test_real_shell_selection(self):
        s=(ROOT/'bin/keyholder-authorize-start.sh').read_text()
        choose=s[s.index('choose_rescue_zwallet() {'):s.index('prepare_rescue_for_stream() {')]
        script=choose+r"""
PROJECT_DIR="$1"; sid=BP; t3=t3example
wizard_note() { :; }
wizard_prompt() { read -r "$2"; }
choose_rescue_zwallet transaction || exit 9
printf '%s\n%s\n' "$zwallet_mode" "$zwallet_manifest"
"""
        b=fixture()
        for data,expected in [('1\n'+encode(b)+'\ny\n','reuse'),('2\n','new'),('1\nBTCZ303.invalid\ny\n'+encode(b)+'\ny\n','reuse')]:
            r=subprocess.run(['bash','-c',script,'_',str(ROOT)],input=data,text=True,capture_output=True,check=True)
            lines=r.stdout.splitlines()
            self.assertEqual(lines[0],expected)
            if expected=='reuse':self.assertEqual(json.loads(lines[1]),b)
            self.assertNotIn('BTCZ303.invalid',r.stdout+r.stderr)
    def test_wizard_wallet_before_host_and_no_fragment_transport(self):
        s=(ROOT/'bin/keyholder-authorize-start.sh').read_text()
        wizard=s.split('dedicated_start_rescue_wizard_v130() (',1)[1]
        self.assertLess(wizard.index('choose_rescue_zwallet "$purpose"'),wizard.index('Step 3/8 - Dedicated host selection'))
        self.assertIn('read -r -s raw',s)
        self.assertIn('out["zwalletManifest"]=json.loads(v[12])',s)
        self.assertNotIn('wizard_prompt 5 ans "Z wallet',s)
if __name__=='__main__':unittest.main()
