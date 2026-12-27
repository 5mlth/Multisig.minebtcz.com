import importlib.util, os, pathlib, subprocess, tempfile, unittest
from unittest.mock import patch

ROOT=pathlib.Path(__file__).resolve().parents[1]
spec=importlib.util.spec_from_file_location('clean316',ROOT/'bin/install-rescue-clean.py')
m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)

class SimplePrompts(unittest.TestCase):
    def test_install_confirmation_short_and_safe(self):
        for answer,approved in [('y',True),('oui',True),('',False),('n',False),('invalid',False)]:
            with self.subTest(answer=answer),tempfile.TemporaryDirectory() as tmp:
                root=pathlib.Path(tmp)
                with patch.object(m,'P',root),patch.object(m,'R',root/'data/rescue'),patch.object(m.os,'geteuid',return_value=0),patch.dict(m.os.environ,{},clear=True),patch.object(m.sys.stdin,'isatty',return_value=True),patch('builtins.input',return_value=answer) as prompt,patch.object(m,'close_jail_and_lock',side_effect=RuntimeError('checkpoint')) as close,patch.object(m,'run') as run:
                    if approved:
                        with self.assertRaisesRegex(RuntimeError,'checkpoint'):m.main()
                        close.assert_called_once()
                    else:
                        with self.assertRaisesRegex(ValueError,'cancelled'):m.main()
                        close.assert_not_called()
                    self.assertNotIn(m.CONFIRM,prompt.call_args.args[0])
                    run.assert_not_called()
    def test_option_two_connects_once_without_reload_input(self):
        s=(ROOT/'bin/keyholder-authorize-start.sh').read_text()
        fn=s[s.index('wireguard_maintenance() {'):s.index('portal_connect() {')]
        with tempfile.TemporaryDirectory() as tmp:
            root=pathlib.Path(tmp);(root/'bin').mkdir()
            script=root/'bin/connect-rescue-host.sh'
            script.write_text('#!/bin/bash\nprintf "%s\\n" "$BTCZ_DEDICATED_HOST_ID" >> "$CALLS"\n')
            script.chmod(0o700)
            calls=root/'calls'
            run=subprocess.run(['bash','-c',fn+'\nwireguard_maintenance'],input='2\n\n0\n',text=True,capture_output=True,check=True,timeout=5,env={**os.environ,'PROJECT_DIR':tmp,'KEYHOLDER_ID':'HOLDER2','CALLS':str(calls)})
            self.assertEqual(calls.read_text(),'HOLDER2\n')
            self.assertNotIn('Type RELOAD',run.stdout)
if __name__=='__main__':unittest.main()
