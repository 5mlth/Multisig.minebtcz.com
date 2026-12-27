import importlib.util, pathlib, tempfile, unittest, os
from unittest.mock import patch, Mock
from types import SimpleNamespace
ROOT=pathlib.Path(__file__).resolve().parents[1]
spec=importlib.util.spec_from_file_location('clean310',ROOT/'bin/install-rescue-clean.py')
m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)
class Install(unittest.TestCase):
    def test_no_confirmation_no_shutdown(self):
        with tempfile.TemporaryDirectory() as t:
            root=pathlib.Path(t)
            with patch.object(m,'P',root),patch.object(m,'R',root/'data/rescue'),patch.object(m.os,'geteuid',return_value=0),patch.dict(m.os.environ,{},clear=True),patch.object(m.sys.stdin,'isatty',return_value=False),patch.object(m,'close_jail_and_lock') as close,patch.object(m,'run') as run:
                with self.assertRaisesRegex(ValueError,'cancelled'):
                    m.main()
                close.assert_not_called();run.assert_not_called()

    def test_only_dedicated_uids_and_shared_lock(self):
        users=[SimpleNamespace(pw_name='btcz-rescue-start',pw_uid=1006),SimpleNamespace(pw_name='btcz-rescue-test',pw_uid=1007),SimpleNamespace(pw_name='holder1',pw_uid=1000),SimpleNamespace(pw_name='root',pw_uid=0)]
        def account(name):
            return next(x for x in users if x.pw_name==name)
        st=SimpleNamespace(st_dev=1,st_ino=8)
        with patch.dict(m.os.environ,{},clear=True),patch.object(m.os,'fstat',return_value=st),patch.object(m.os,'stat',return_value=st),patch.object(m.pwd,'getpwnam',side_effect=account),patch.object(m.pwd,'getpwall',return_value=users),patch.object(m.fcntl,'flock') as lock,patch.object(m.time,'sleep'),patch.object(m.subprocess,'run',return_value=SimpleNamespace(returncode=0)) as run:
            m.close_jail_and_lock()
            self.assertEqual({c.args[0][-1] for c in run.call_args_list},{'1006','1007'})
            self.assertEqual([x.args[0] for x in lock.call_args_list],[7,8])

    def test_existing_peer_does_not_call_session_reader(self):
        with patch.object(m.subprocess,'run',return_value=SimpleNamespace(returncode=0)) as check,patch.object(m,'run') as run:
            m.ensure_cleanup_tunnel('HOLDER2')
            self.assertEqual(check.call_args.args[0][-2:],['verify-active','HOLDER2'])
            run.assert_not_called()

    def test_reconnect_only_same_host_after_failed_selection(self):
        with patch.object(m.subprocess,'run',return_value=SimpleNamespace(returncode=1)),patch.object(m,'run') as run:
            m.ensure_cleanup_tunnel('HOLDER2')
            self.assertEqual([c.args[-2:] for c in run.call_args_list],[('install-reconnect','HOLDER2'),('verify-active','HOLDER2')])
    def test_install_flow(self):
        clean=(ROOT/'bin/install-rescue-clean.py').read_text()
        self.assertLess(clean.index('    close_jail_and_lock()'),clean.index("run('docker','compose','stop'"))
        self.assertLess(clean.index("run(*ssh,'bash -s -- '+CONFIRM"),clean.index("),'install-idle'"))
        self.assertLess(clean.index("),'install-idle'"),clean.index("    clear(R,('zwallets',))"))
        for name in ['keyholder-authorize-start.sh','keyholder-rotation-confirm.sh']:
            self.assertIn('btcz-rescue-maintenance.lock',(ROOT/'bin'/name).read_text())
if __name__=='__main__':unittest.main()
