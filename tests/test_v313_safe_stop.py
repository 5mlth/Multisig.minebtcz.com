import importlib.util, pathlib, tempfile, unittest, subprocess
from unittest.mock import patch
from types import SimpleNamespace
ROOT=pathlib.Path(__file__).resolve().parents[1]
spec=importlib.util.spec_from_file_location('clean313',ROOT/'bin/install-rescue-clean.py')
m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)
class SafeStop(unittest.TestCase):
    def test_stop_keeps_network_and_files(self):
        s=(ROOT/'stop.sh').read_text()
        for forbidden in ('rm -','wg-quick','pkill','ip link','safe_empty_dir','chown','passwd'):
            self.assertNotIn(forbidden,s)
        self.assertIn('docker compose stop btcz-multisig btcz-rescue-controller',s)
    def test_retry_until_authenticated(self):
        fail=SimpleNamespace(returncode=255,stderr='ssh: No route to host')
        success=SimpleNamespace(returncode=0,stderr='')
        with patch.object(m.subprocess,'run',side_effect=[fail,fail,success]) as run,patch.object(m.time,'sleep') as sleep:
            m.wait_cleanup_ssh(['ssh'],'HOLDER2')
            self.assertEqual(run.call_count,3);self.assertEqual(sleep.call_count,2)
    def test_auth_failure_no_retry(self):
        fail=SimpleNamespace(returncode=255,stderr='Host key verification failed.')
        with patch.object(m.subprocess,'run',return_value=fail) as run,patch.object(m.time,'sleep') as sleep:
            with self.assertRaisesRegex(ValueError,'Authenticated SSH refused'):m.wait_cleanup_ssh(['ssh'],'HOLDER2')
            self.assertEqual(run.call_count,1);sleep.assert_not_called()
    def test_network_failure_bounded(self):
        fail=SimpleNamespace(returncode=255,stderr='ssh: No route to host')
        with patch.object(m.subprocess,'run',return_value=fail) as run,patch.object(m.time,'sleep'):
            with self.assertRaisesRegex(ValueError,'No session purge performed'):m.wait_cleanup_ssh(['ssh'],'HOLDER2',attempts=3)
            self.assertEqual(run.call_count,3)
    def test_no_silent_regeneration(self):
        s=(ROOT/'bin/wireguard-lifecycle.sh').read_text()
        self.assertLess(s.index('No automatic rotation'),s.index('"$WG_BIN" genkey'))
if __name__=='__main__':unittest.main()
