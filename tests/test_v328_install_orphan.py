import json, os, pathlib, subprocess, tempfile, unittest
import test_v300_status
ROOT=pathlib.Path(__file__).resolve().parents[1]
SID='rescue-1798063018108-8dfa6c87'
VOL='btcz-'+SID+'_rescue-runtime'

class OrphanCleanup(unittest.TestCase):
    def test_abandoned_reuse_with_empty_status_id(self):
        # No real Docker or actual host files. Exercise exact installer
        # cleanup against a temporary root and simulated Docker name list.
        with tempfile.TemporaryDirectory() as t:
            root=pathlib.Path(t); base=root/'host'; session=base/'current/session'
            session.mkdir(parents=True)
            (session/'plan.json').write_text(json.dumps({'sessionId':SID,'rescueMode':'coinbase_production','zwalletMode':'reuse'}))
            (session/'status.json').write_text('{"sessionId":"","phase":"shamir_waiting_fragments","docker":"running"}')
            (base/'incoming').mkdir(); (base/'incoming/btcz-chain-bootstrap.tar').write_text('keep')
            (base/'incoming/old.tar').touch()
            (base/'template-cache').mkdir(); (base/'template-cache/blocks').touch()
            (base/'archive').mkdir(); (base/'logs').mkdir()
            volume_file=root/'volumes'; volume_file.write_text(VOL+'\nunrelated_volume\n')
            docker=root/'docker'; docker.write_text("""#!/bin/bash
set -eu
case "$1 $2" in
 "ps -a") exit 0;;
 "volume ls") cat "$MOCK_VOLUMES_FILE";;
 "volume rm") grep -Fxv "$3" "$MOCK_VOLUMES_FILE" > "$MOCK_VOLUMES_FILE.new"; mv "$MOCK_VOLUMES_FILE.new" "$MOCK_VOLUMES_FILE";;
 *) echo "Unexpected docker call: $*" >&2; exit 99;;
esac
"""); docker.chmod(0o700)
            # Substitute the fixed production path and run root branch only
            # on our own temporary files, without a privileged process.
            script=(ROOT/'bin/install-rescue-host-clean.sh').read_text().replace('base=/opt/btcz-rescue-host','base='+str(base)).replace('/opt/btcz-rescue-quarantine',str(root/'quarantine')).replace('$EUID','0')
            env={**os.environ,'PATH':str(root)+':'+os.environ['PATH'],'MOCK_VOLUMES_FILE':str(volume_file)}
            r=subprocess.run(['bash','-s','--','PURGE_RESCUE_SESSIONS'],input=script,text=True,capture_output=True,env=env)
            self.assertEqual(r.returncode,0,r.stderr);self.assertIn('HOST_INSTALL_RESCUE_CLEAN',r.stdout)
            self.assertEqual(list((base/'current').iterdir()),[])
            self.assertEqual(volume_file.read_text(),'unrelated_volume\n')
            self.assertTrue((base/'incoming/btcz-chain-bootstrap.tar').is_file())
            self.assertTrue((base/'template-cache/blocks').is_file())
            self.assertFalse((base/'incoming/old.tar').exists())
            # Same explicit cleanup is safe to retry.
            r=subprocess.run(['bash','-s','--','PURGE_RESCUE_SESSIONS'],input=script,text=True,capture_output=True,env=env)
            self.assertEqual(r.returncode,0,r.stderr)

    def test_nonroot_cleaner_uses_existing_image_not_rescue_entrypoint(self):
        with tempfile.TemporaryDirectory() as t:
            root=pathlib.Path(t); base=root/'host'; session=base/'current/session'
            session.mkdir(parents=True); (session/'plan.json').write_text('{}')
            docker=root/'docker'
            docker.write_text("""#!/usr/bin/env python3
import sys, pathlib, shutil
a=sys.argv[1:]
if a[:2] in (['ps','-a'],['volume','ls']): sys.exit(0)
if a == ['image','inspect','btcz-dedicated-rescue-session:local']: sys.exit(0)
if a[:1] == ['run']:
    assert a[a.index('--entrypoint')+1] == '/bin/sh'
    assert a[a.index('--network')+1] == 'none'
    assert a[a.index('--user')+1] == '0:0'
    assert 'btcz-dedicated-rescue-session:local' in a
    mount=a[a.index('--mount')+1]
    for p in pathlib.Path(mount.split(',')[1].split('=',1)[1]).iterdir():
        if p.is_dir(): shutil.rmtree(p)
        else: p.unlink()
    sys.exit(0)
sys.exit(99)
""");docker.chmod(0o700)
            script=(ROOT/'bin/install-rescue-host-clean.sh').read_text().replace('base=/opt/btcz-rescue-host','base='+str(base)).replace('/opt/btcz-rescue-quarantine',str(root/'quarantine')).replace('$EUID','1000')
            r=subprocess.run(['bash','-s','--','PURGE_RESCUE_SESSIONS'],input=script,text=True,capture_output=True,env={**os.environ,'PATH':str(root)+':'+os.environ['PATH']})
            self.assertEqual(r.returncode,0,r.stderr)
            self.assertEqual(list((base/'current').iterdir()),[])

    def test_status_first_write_uses_plan_id(self):
        with tempfile.TemporaryDirectory() as t:
            d=pathlib.Path(t); fixture=test_v300_status.TestStatus();fixture.setup_dir(d)
            (d/'plan.json').write_text(json.dumps({'sessionId':SID,'planHash':'a'*64}))
            self.assertEqual(fixture.write(d,'shamir_waiting_fragments')['sessionId'],SID)
            (d/'status.json').write_text('{"sessionId":"rescue-999-abcdef12"}')
            self.assertEqual(fixture.write(d,'shamir_waiting_fragments')['sessionId'],SID)

if __name__=='__main__':unittest.main()
