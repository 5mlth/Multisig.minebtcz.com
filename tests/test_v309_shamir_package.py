import contextlib, io, json, os, pathlib, re, shutil, subprocess, tempfile, unittest
from unittest.mock import patch
import sys
ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'bin'))
import rescue_live_web as web

class ShamirPackageTests(unittest.TestCase):
    def test_packaging_refuses_missing_and_unreadable_source(self):
        text=(ROOT/'bin/build-dedicated-host-package.sh').read_text()
        match=re.search(r'^copy_rescue_image\(\) \{\n.*?^\}', text, re.M|re.S)
        self.assertIsNotNone(match)
        with tempfile.TemporaryDirectory() as td:
            src=pathlib.Path(td)/'src'
            dst=pathlib.Path(td)/'dst'
            shutil.copytree(ROOT/'rescue-image', src, ignore=shutil.ignore_patterns('__pycache__'))
            dst.mkdir()
            cmd=match[0]+'\ncopy_rescue_image "$1" "$2"'
            def run():
                return subprocess.run(['bash','-e','-c',cmd,'_',str(src),str(dst)],capture_output=True,text=True)
            self.assertEqual(run().returncode,0)
            self.assertEqual((src/'bin/shamir-recovery.py').read_bytes(),(dst/'bin/shamir-recovery.py').read_bytes())
            p=src/'bin/shamir-recovery.py'
            p.chmod(0)
            if os.geteuid()!=0:
                result=run()
                self.assertEqual(result.returncode,49)
                self.assertIn('RESCUE_IMAGE_SOURCE_UNREADABLE: bin/shamir-recovery.py',result.stderr)
            p.unlink()
            self.assertEqual(run().returncode,49)

    def test_source_and_image_guards(self):
        self.assertTrue((ROOT/'rescue-image/bin/shamir-recovery.py').stat().st_mode & 0o004)
        self.assertIn('chmod 755 ./rescue-image/bin/shamir-recovery.py',(ROOT/'restart.sh').read_text())
        self.assertIn('test -s /rescue/bin/shamir-recovery.py',(ROOT/'rescue-image/Dockerfile').read_text())
        self.assertIn('python3 -m py_compile /rescue/bin/shamir-recovery.py',(ROOT/'rescue-image/Dockerfile').read_text())

    def test_failed_snapshot_retains_exit_and_last_phase(self):
        with tempfile.TemporaryDirectory() as td, patch.object(web,'ROOT',pathlib.Path(td)/'live'), patch.dict(os.environ,{},clear=False):
            out=io.StringIO()
            with contextlib.redirect_stdout(out):
                web.init()
            digest,_=out.getvalue().split()
            os.environ['BTCZ_DASHBOARD_WEB_ID']=digest
            sid='rescue-123-abcdef12'
            web.bind_session(sid)
            f=web.ROOT/(digest+'.json')
            data=web.read(f)
            data['operation']='Rescue image source missing or unreadable'
            web.persist(f,data)
            web.finish(8,49)
            result=web.read(web.ROOT/(sid+'.json'))
            self.assertTrue(result['failed'])
            self.assertTrue(result['paused'])
            self.assertEqual(result['operation'],'Operation failed (exit 49): Rescue image source missing or unreadable')
