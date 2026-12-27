import pathlib, tempfile, subprocess, os, unittest, json
ROOT=pathlib.Path(__file__).resolve().parents[1]

class Link(unittest.TestCase):
    def test_dedicated_agent_lifecycle(self):
        with tempfile.TemporaryDirectory() as tmp:
            d=pathlib.Path(tmp); b=d/'bin'; b.mkdir()
            (d/'link.env').write_text('WG_IF=host-wg0\nLINK_URL=https://example.invalid\n')
            (d/'link.curl').write_text('')
            (d/'host-wg0.conf').write_text('')
            def mock(n,s):
                p=b/n;p.write_text('#!/bin/bash\n'+s+'\n');p.chmod(0o700)
            mock('curl','[[ "${FAIL_API:-}" != 1 ]] || exit 22; cat "$D/answer"')
            mock('docker','[[ "${FAIL_DOCKER:-}" != 1 ]] || exit 1; cat "$D/names"')
            mock('wg','test -f "$D/up"')
            mock('wg-quick','echo "$1" >> "$D/events"; if [[ "$1" == up ]]; then touch "$D/up"; else rm -f "$D/up"; fi')
            mock('ip','exit 0');mock('ping','exit 0')
            (d/'names').write_text(''); (d/'events').write_text('')
            script=d/'agent.sh'; script.write_text((ROOT/'bin/rescue-host-link.sh').read_text().replace('DIR=/root/btcz-rescue-wireguard',f'DIR={d}').replace('CONF="/etc/wireguard/$WG_IF.conf"','CONF="$DIR/$WG_IF.conf"'))
            env={**os.environ,'PATH':str(b)+':'+os.environ['PATH'],'D':str(d)}
            def tick(value,**kwargs):
                (d/'answer').write_text(value)
                subprocess.run(['bash',str(script)],env={**env,**kwargs},check=True)
            a='on:'+'a'*32; c='on:'+'b'*32; e='on:'+'c'*32
            tick(a);self.assertTrue((d/'up').exists());self.assertEqual((d/'events').read_text(),'up\n')
            tick(a);self.assertEqual((d/'events').read_text(),'up\n')
            tick(c);self.assertEqual((d/'events').read_text(),'up\ndown\nup\n')
            (d/'names').write_text('btcz-dedicated-rescue-session\n')
            tick(e);tick('off');self.assertTrue((d/'up').exists())
            self.assertEqual((d/'events').read_text(),'up\ndown\nup\n')
            (d/'names').write_text('')
            tick('off',FAIL_API='1');tick('off',FAIL_DOCKER='1');self.assertTrue((d/'up').exists())
            tick('off');self.assertFalse((d/'up').exists())
            tick(a);self.assertTrue((d/'up').exists())
    def test_authenticated_read_only_endpoint(self):
        s=(ROOT/'server.js').read_text()
        code=s[s.index('function readLinkText('):s.index('function hostWireGuardSetupScript(')]
        js=r'''
const fs=require('fs'),crypto=require('crypto'),os=require('os'),path=require('path'),assert=require('assert');
const WG_DIR=fs.mkdtempSync(path.join(os.tmpdir(),'link333-'));
let handler; const app={get:(_,fn)=>{handler=fn}}, jsonNoStore=()=>{};
'''+code+r'''
const secret=installLinkCredential({hostId:'HOLDER2',token:'secret-setup'});
function call(id,token){
 let result={code:200};const r={status(n){result.code=n;return r},end(){},type(){return r},send(x){result.body=x}};
 handler({params:{hostId:id},headers:{authorization:'Bearer '+token}},r);return result;
}
try{
 assert.equal(call('HOLDER2','a'.repeat(64)).code,403);
 assert.equal(call('HOLDER2',secret).body,'off');
 fs.writeFileSync(path.join(WG_DIR,'active-host'),'HOLDER2');
 fs.writeFileSync(path.join(WG_DIR,'link-request'),'HOLDER2 '+'b'.repeat(32));
 assert.equal(call('HOLDER2',secret).body,'on:'+'b'.repeat(32));
 assert.equal(call('OTHER',secret).code,403);
 fs.writeFileSync(path.join(WG_DIR,'active-host'),'OTHER');
 assert.equal(call('HOLDER2',secret).body,'off');
} finally {fs.rmSync(WG_DIR,{recursive:true,force:true})}
'''
        subprocess.run(['node','-e',js],check=True)
    def test_housekeeping_only_after_matching_cleanup(self):
        s=(ROOT/'bin/wireguard-lifecycle.sh').read_text()
        fn=s[s.index('reap_settled(){'):s.index('stop_iface(){')]
        with tempfile.TemporaryDirectory() as tmp:
            d=pathlib.Path(tmp)
            (d/'active').write_text('HOLDER2'); (d/'request').write_text('HOLDER2 '+'a'*32)
            # Isolate pure guard and replace privileged functions with mocks.
            code=fn.replace('[[ $EUID == 0 ]]','true')+'''
run_root(){ printf '%s' "$SETTLED"; }
install_idle(){ echo closed; }
PROJECT_DIR=/unused
reap_settled
'''
            def run(settled):
                return subprocess.check_output(['bash','-c',code],text=True,env={**os.environ,'WG_ACTIVE':str(d/'active'),'WG_REQUEST':str(d/'request'),'SETTLED':settled}).strip()
            self.assertEqual(run(''),'')
            self.assertEqual(run('HOLDER2 '+'b'*32),'')
            self.assertEqual(run('OTHER '+'a'*32),'')
            self.assertEqual(run('HOLDER2 '+'a'*32),'closed')
if __name__=='__main__':unittest.main()
