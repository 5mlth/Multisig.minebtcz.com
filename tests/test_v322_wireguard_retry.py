import json, os, subprocess, tempfile, unittest
from pathlib import Path
from test_v301_wireguard_jail import TOKEN,PUB
ROOT=Path(__file__).resolve().parents[1]
class Retry(unittest.TestCase):
    def simulate(self,mode):
        src=(ROOT/'bin/keyholder-authorize-start.sh').read_text()
        fn=src[src.index('wireguard_setup_wizard() {'):src.index('wireguard_maintenance() {')]
        with tempfile.TemporaryDirectory() as tmp:
            d=Path(tmp); (d/'bin').mkdir()
            for name,body in [
                ('wireguard-lifecycle.sh','echo "wg $*" >> "$CALLS"'),
                ('remote-host-orchestrator.sh', '''
echo "ssh $*" >> "$CALLS"
n=$(grep -c '^ssh ' "$CALLS")
case "$MODE" in
  auth) echo 'Host key verification failed.' >&2; exit 255 ;;
  dependency) echo 'HOST_DEPENDENCY_MISSING: jq' >&2; exit 86 ;;
  offline) echo 'ssh: No route to host' >&2; exit 255 ;;
  late) if (( n < 6 )); then echo 'ssh: No route to host' >&2; exit 255; fi ;;
esac
echo 'SSH: OK'
''')]:
                p=d/'bin'/name;p.write_text('#!/bin/bash\n'+body+'\n');p.chmod(0o700)
            calls=d/'calls'
            response=json.dumps({'ok':True,'token':TOKEN,'meta':{'hostId':'HOLDER1','createdBy':'HOLDER1','expiresAt':'later'}})
            staged=json.dumps({'ok':True,'hostId':'HOLDER1','publicKey':PUB})
            script='set -eu\n'+fn+'''
api_post_json(){ printf '%s' "$TOKEN_RESPONSE"; }
curl(){ printf '%s' "$STAGED_RESPONSE"; }
sleep(){ echo "sleep $*" >> "$CALLS"; }
wireguard_setup_wizard
'''
            runner=d/'test.sh';runner.write_text(script)
            env={**os.environ,'PROJECT_DIR':tmp,'KEYHOLDER_ID':'HOLDER1','API_URL':'http://localhost','CALLS':str(calls),'TOKEN_RESPONSE':response,'STAGED_RESPONSE':staged,'MODE':mode}
            r=subprocess.run(['bash',str(runner)],input=PUB+'\n\n',text=True,capture_output=True,env=env)
            return r,calls.read_text().splitlines()
    def test_late_handshake(self):
        r,log=self.simulate('late')
        self.assertEqual(r.returncode,0,r.stdout+r.stderr)
        self.assertIn('Authenticated SSH check completed',r.stdout)
        self.assertEqual(log.count('wg start HOLDER1'),1)
        self.assertEqual(log.count('ssh status'),6)
        self.assertEqual(log.count('sleep 5'),6)
    def test_offline_and_hard_errors(self):
        for mode,count in [('offline',6),('auth',1),('dependency',1)]:
            r,log=self.simulate(mode)
            self.assertNotEqual(r.returncode,0)
            self.assertNotIn('Authenticated SSH check completed',r.stdout)
            self.assertEqual(log.count('ssh status'),count)
            self.assertEqual(log.count('wg start HOLDER1'),1)
