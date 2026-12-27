import os, pathlib, tempfile, subprocess, unittest, base64, importlib.util
from unittest.mock import patch
ROOT=pathlib.Path(__file__).resolve().parents[1]
class WireGuard(unittest.TestCase):
    def test_select_and_replace_live_peer(self):
        with tempfile.TemporaryDirectory() as td:
            d=pathlib.Path(td); data=d/'data/wireguard'; hosts=data/'hosts'; hosts.mkdir(parents=True)
            a=base64.b64encode(bytes([1])*32).decode(); b=base64.b64encode(bytes([2])*32).decode()
            for h,k in [('HOLDER1',a),('OTHER',b)]: (hosts/(h+'.pub')).write_text(k+'\n')
            (data/'vps_private.key').write_text(a); (data/'vps_public.key').write_text(a)
            bin=d/'bin';bin.mkdir()
            def put(n,body):
                p=bin/n;p.write_text('#!/bin/bash\nset -eu\n'+body);p.chmod(0o700)
            put('sudo','[[ "$1" == -n ]] && shift; exec "$@"\n')
            put('rescue-session-read-root.py','[[ "$1" == wg-host ]]; [[ "${PINNED:-}" != BROKEN ]] || exit 1; printf "%s\\n" "${PINNED:-}"\n')
            put('wg','''case "$1" in
show)
  if [[ "$#" == 2 ]]; then test -f "$STATE"; fi
  if [[ "${3:-}" == peers ]]; then awk '/^PublicKey = / {print $3}' "$STATE"; fi
  if [[ "${3:-}" == allowed-ips ]]; then awk '/^PublicKey = / {k=$3} /^AllowedIPs = / {print k "\\t" $3}' "$STATE"; fi
  ;;
syncconf) cp "$3" "$STATE" ;;
*) exit 2 ;;
esac
''')
            put('wg-quick','case "$1" in strip) cat "$2";; up) cp "$2" "$STATE";; down) rm -f "$STATE";; esac\n')
            env={**os.environ,'PATH':str(bin)+':'+os.environ['PATH'],'BTCZ_MULTISIG_DIR':td,'BTCZ_WG_BIN':str(bin/'wg'),'BTCZ_WGQ_BIN':str(bin/'wg-quick'),'STATE':str(d/'state'),'PINNED':''}
            script=d/'wireguard-lifecycle-fixture.sh'
            script.write_text((ROOT/'bin/wireguard-lifecycle.sh').read_text().replace('[[ $EUID == 0 ]]','[[ 0 == 0 ]]'))
            def run(*args,pin=''):
                return subprocess.run(['bash',str(script),*args],env={**env,'PINNED':pin},text=True,capture_output=True)
            self.assertNotEqual(run('start').returncode,0)
            # Prior live peer configuration from legacy release contains 2 peers.
            (d/'state').write_text('[Peer]\nPublicKey = '+b+'\nAllowedIPs = 10.99.0.109/32\n[Peer]\nPublicKey = '+a+'\nAllowedIPs = 10.99.0.2/32\n')
            r=run('start','HOLDER1');self.assertEqual(r.returncode,0,r.stderr)
            self.assertEqual((data/'active-host').read_text().strip(),'HOLDER1')
            state=(d/'state').read_text();self.assertEqual(state.count('[Peer]'),1)
            self.assertIn(a,state);self.assertNotIn(b,state);self.assertIn('AllowedIPs = 10.99.0.2/32',state)
            self.assertNotEqual(run('start','OTHER',pin='HOLDER1').returncode,0)
            self.assertEqual((d/'state').read_text(),state)
            r=run('start','OTHER');self.assertEqual(r.returncode,0,r.stderr)
            state=(d/'state').read_text();self.assertEqual(state.count('[Peer]'),1);self.assertIn(b,state)
            self.assertIn('AllowedIPs = 10.99.0.2/32',state);self.assertEqual(len(list(hosts.glob('*.pub'))),2)
            r=run('start');self.assertEqual(r.returncode,0,r.stderr)
            self.assertEqual((data/'active-host').read_text().strip(),'OTHER')
            self.assertNotEqual(run('start','UNKNOWN').returncode,0)
            # The stale reader cannot select a different host; root-only
            # installation can verify and reconnect only the persisted peer.
            self.assertNotEqual(run('start','OTHER',pin='BROKEN').returncode,0)
            self.assertEqual(run('verify-active','OTHER',pin='BROKEN').returncode,0)
            self.assertNotEqual(run('verify-active','HOLDER1').returncode,0)
            self.assertNotEqual(run('install-reconnect','HOLDER1',pin='BROKEN').returncode,0)
            (d/'state').unlink()
            self.assertEqual(run('install-reconnect','OTHER',pin='BROKEN').returncode,0)
            self.assertEqual(run('install-idle',pin='BROKEN').returncode,0)
            self.assertFalse((data/'active-host').exists())
            self.assertFalse((d/'state').exists())
            self.assertEqual(len(list(hosts.glob('*.pub'))),2)
            self.assertEqual(run('restart-cleanup').returncode,0)
            self.assertFalse((d/'state').exists())
            (hosts/'HOLDER1.pub').unlink()
            self.assertEqual(run('restart-cleanup').returncode,0)
            self.assertFalse((d/'state').exists())
            self.assertEqual(run('start','OTHER').returncode,0)

    def test_pinned_until_cleanup(self):
        spec=importlib.util.spec_from_file_location('reader',ROOT/'bin/rescue-session-read-root.py')
        m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)
        sid='rescue-1-abcdef12'; folder=m.BASE/'sessions'/sid
        records={m.BASE/'current-session.json':{'sessionId':sid},folder/'start-authorized.json':{'ok':True,'sessionId':sid,'dedicatedHost':'HOLDER1'},folder/'status.json':{'sessionId':sid,'phase':'completed_no_wipe'}}
        def read(p):
            if p not in records: raise FileNotFoundError
            return records[p]
        with patch.object(m,'get',side_effect=read):
            self.assertEqual(m.wg_host(),'HOLDER1')
            records[folder/'host-cleaned.json']={'sessionId':sid}
            self.assertEqual(m.wg_host(),'')
    def test_fixed_target_and_alias(self):
        s=(ROOT/'bin/remote-host-orchestrator.sh').read_text()
        self.assertIn('REMOTE_IP="10.99.0.2"',s);self.assertIn('HostKeyAlias=btcz-rescue-$HOST_ID',s)
        self.assertIn('active-host',s)
        self.assertIn("const hostAddr = '10.99.0.2/32';",(ROOT/'server.js').read_text())
if __name__=='__main__':unittest.main()
