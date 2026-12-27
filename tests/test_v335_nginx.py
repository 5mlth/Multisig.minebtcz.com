import pathlib, unittest, importlib.util
P=pathlib.Path(__file__).resolve().parents[1]/'bin/configure-chat-nginx.py'
spec=importlib.util.spec_from_file_location('chat_nginx',P); mod=importlib.util.module_from_spec(spec);spec.loader.exec_module(mod)
class TestRoute(unittest.TestCase):
    def test_move_http_include(self):
        config='''server {
    listen 80;
    server_name multisig.example.invalid;
    include /opt/btcz-multisig-chat/nginx-chat.conf;
    return 301 https://$host$request_uri;
}

server {
    listen 443 ssl http2;
    server_name multisig.example.invalid;
    location / {
        proxy_pass http://127.0.0.1:3000;
    }
}
'''
        out=mod.relocate(config)
        self.assertEqual(out.count(mod.LINE),1)
        self.assertGreater(out.index(mod.LINE),out.index('listen 443'))
        self.assertLess(out.index(mod.LINE),out.index('location /'))
        self.assertEqual(out,mod.relocate(out))
        self.assertIn('return 301 https://$host$request_uri;',out)
    def test_unknown_layout(self):
        with self.assertRaises(ValueError): mod.relocate('server {\n listen 443;\n server_name example.org;\n}\n')
