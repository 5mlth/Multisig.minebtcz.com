import unittest,pathlib,sys
root=pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0,str(root/'chat'))
import discord_api as api
class PublicConfig(unittest.TestCase):
    def test_private_contact_scope(self):
        gid=10**17+1; channel=gid+1; user=gid+2; role=gid+3
        cfg={'guild':gid,'rooms':{'general':channel},'users':[user],'roles':[role],'contact_role':role}
        req={'author':user,'room':'general','guild':gid,'channel':channel,'role':role}
        self.assertTrue(api.contact_allowed(cfg,req))
        for k,v in [('author',gid+9),('role',gid+9),('channel',gid+9),('room','BP')]:
            self.assertFalse(api.contact_allowed(cfg,dict(req,**{k:v})))
        self.assertFalse(api.contact_allowed(dict(cfg,contact_role=None),req))
    def test_blank_distribution(self):
        env=dict(line.split('=',1) for line in (root/'.env.example').read_text().splitlines() if line and not line.startswith('#'))
        for name in ['BTCZ_RPC_USER','BTCZ_RPC_PASSWORD','BTCZ_PUBLIC_BASE_URL','STREAM_BP_T3','STREAM_BP_KEYHOLDERS','STREAM_ZF_REDEEMSCRIPT']:
            self.assertEqual(env[name],'')
        self.assertFalse((root/'.env').exists())
if __name__=='__main__':unittest.main()
