import importlib.util, pathlib, tempfile, unittest, subprocess
from unittest.mock import patch
from types import SimpleNamespace
ROOT=pathlib.Path(__file__).resolve().parents[1]
spec=importlib.util.spec_from_file_location('clean321',ROOT/'bin/install-rescue-clean.py')
m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)
class InstallPreflight(unittest.TestCase):
    def test_delay_before_first_probe_only_when_reloaded(self):
        for reloaded in (True,False):
            calls=[]
            with patch.object(m.time,'sleep',side_effect=lambda n:calls.append(('sleep',n))),patch.object(m.subprocess,'run',side_effect=lambda *a,**kw:(calls.append(('ssh',)),SimpleNamespace(returncode=0,stderr=''))[1]):
                m.wait_cleanup_ssh(['ssh'],'HOLDER2',reloaded=reloaded)
            self.assertEqual(calls,([('sleep',5)] if reloaded else [])+[('ssh',)])
    def test_bounded_offline_and_no_false_success(self):
        fail=SimpleNamespace(returncode=255,stderr='ssh: No route to host')
        with patch.object(m.subprocess,'run',return_value=fail) as run,patch.object(m.time,'sleep') as sleep:
            with self.assertRaisesRegex(ValueError,'--preserve-sessions'):
                m.wait_cleanup_ssh(['ssh'],'HOLDER2',reloaded=True)
            self.assertEqual(run.call_count,6)
            self.assertEqual([c.args for c in sleep.call_args_list],[(5,)]*6)
    def test_install_modes_forward_explicitly(self):
        with tempfile.TemporaryDirectory() as t:
            p=pathlib.Path(t)
            (p/'install.sh').write_text((ROOT/'install.sh').read_text())
            r=p/'restart.sh';r.write_text('#!/bin/bash\nprintf "%s\\n" "$*"\n');r.chmod(0o700)
            for args,expected in (([],'--install-clean'),(['--preserve-sessions'],'--preserve-sessions')):
                self.assertEqual(subprocess.check_output(['bash',str(p/'install.sh'),*args],text=True).strip(),expected)
if __name__=='__main__':unittest.main()
