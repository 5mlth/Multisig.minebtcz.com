import pathlib, unittest, subprocess, tempfile, os, json, shutil, importlib.util, sys
ROOT=pathlib.Path(__file__).resolve().parents[1]
class V334Chat(unittest.TestCase):
    def test_integration_preserves_rescue_behavior(self):
        restart=(ROOT/'restart.sh').read_text()
        menu=(ROOT/'bin/keyholder-authorize-start.sh').read_text()
        compose=(ROOT/'docker-compose.yml').read_text()
        stop=(ROOT/'stop.sh').read_text()
        self.assertIn('if ! ./bin/install-chat-v334.sh; then',restart)
        self.assertLess(restart.index('./bin/install-start-gate-user.sh'),restart.index('if ! ./bin/install-chat-v334.sh;'))
        self.assertIn('[9] Open Keyholder Chat',menu)
        self.assertIn('CHAT_LOGIN_FP',menu)
        self.assertNotIn('btcz-multisig-chat:',compose)
        self.assertNotIn('btcz-multisig-chat',stop)
        self.assertIn('href="/chat/"',(ROOT/'public/index.html').read_text())
        self.assertEqual(json.loads((ROOT/'package.json').read_text())['version'],'338.0.0')
    def test_bundle_install_preserves_existing_chat_state(self):
        # Exercise the real explicit file allowlist using a disposable host layout
        # and a mocked Compose/HTTP step. No system service is touched.
        with tempfile.TemporaryDirectory() as t:
            d=pathlib.Path(t); p=d/'btcz-multisig-docker'; dest=d/'btcz-multisig-chat'
            (p/'bin').mkdir(parents=True); shutil.copytree(ROOT/'chat',p/'chat')
            for dirname in ['data','tickets','config']: (dest/dirname).mkdir(parents=True)
            markers={'.env':b'CHAT_UID=123\n','data/chat.sqlite':b'database','data/pinned.png':b'file','tickets/token':b'ticket','config/streams.env':b'roles'}
            for path,body in markers.items(): (dest/path).write_bytes(body)
            # Replace only environment-specific install and privileged ownership operations.
            (p/'chat/install.sh').write_text('#!/bin/bash\nexit 0\n')
            script=(ROOT/'bin/install-chat-v334.sh').read_text().replace('[[ $EUID == 0 ]]','true').replace('/opt/btcz-multisig-docker',str(p)).replace('/opt/btcz-multisig-chat',str(dest)).replace('-o root -g root ','').replace('curl -fsS --max-time 2 http://127.0.0.1:3010/chat/','true').replace('/etc/nginx/sites-available/multisig',str(d/'no-nginx'))
            f=p/'bin/install-chat-v334.sh';f.write_text(script)
            subprocess.run(['bash',str(f)],check=True,capture_output=True)
            for path,body in markers.items(): self.assertEqual((dest/path).read_bytes(),body)
            self.assertEqual((dest/'server.py').read_bytes(),(ROOT/'chat/server.py').read_bytes())
            self.assertEqual((dest/'public/app.js').read_bytes(),(ROOT/'chat/public/app.js').read_bytes())
            self.assertTrue((dest/'public/request.html').is_file())
    def test_registry_import_from_real_v333_map(self):
        sys.path.insert(0,str(ROOT/'chat'))
        try:
            spec=importlib.util.spec_from_file_location('chat_sync',ROOT/'chat/sync-streams.py')
            mod=importlib.util.module_from_spec(spec);spec.loader.exec_module(mod)
            labels=mod.read_labels(ROOT/'server.js')
            self.assertEqual(labels['HOLDER1'],'HOLDER1');self.assertEqual(len(labels),6)
        finally: sys.path.remove(str(ROOT/'chat'))
if __name__=='__main__':unittest.main()
