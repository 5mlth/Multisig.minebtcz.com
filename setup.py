#!/usr/bin/env python3
"""Fresh-install configuration, no private keys or real deployment values distributed."""
from pathlib import Path
from urllib.parse import urlsplit
import getpass, os, re, subprocess
root=Path(__file__).resolve().parent
if (root/'.env').exists(): raise SystemExit('Existing .env detected; edit it locally instead of overwriting it.')
def ask(label,default='',secret=False):
    v=(getpass.getpass(label+': ') if secret else input(label+(f' [{default}]' if default else '')+': ')).strip() or default
    if any(c in v for c in '\n\r\x00"\x27$\\`#'): raise SystemExit('Unsupported configuration character; choose a safe value.')
    return v
def require(v,condition,label):
    if not condition: raise SystemExit('Invalid or missing '+label)
    return v
def valid_url(v):
    q=urlsplit(v)
    return q.scheme=='https' and q.hostname and not q.username and not q.password and q.path in ('','/') and not q.query and not q.fragment and not q.hostname.endswith('.invalid')
cfg=dict(x.split('=',1) for x in (root/'.env.example').read_text().splitlines() if x and not x.startswith('#'))
cfg['BTCZ_PUBLIC_BASE_URL']=require(v:=ask('Your public HTTPS origin'),valid_url(v),'HTTPS origin').rstrip('/')
cfg['BTCZ_EXPLORER_URL']=ask('Explorer base URL (optional)')
cfg['BTCZ_RPC_HOST']=ask('RPC hostname','host.docker.internal')
cfg['BTCZ_NODE_RPC_HOST']=cfg['BTCZ_RPC_HOST']
cfg['BTCZ_RPC_PORT']=require(v:=ask('RPC port','1979'),v.isdigit() and 1<=int(v)<=65535,'RPC port')
for k in ('USER','PASSWORD'):
    cfg['BTCZ_RPC_'+k]=require(v:=ask('RPC '+k,secret=True),bool(v),'RPC credential')
for k in ('BTCZ_BIN_HOST_DIR','BTCZ_TEMPLATE_HOST_DIR','BTCZ_PARAMS_HOST_DIR'):
    cfg[k]=ask(k,cfg[k])
cfg['BTCZ_BINARY_SOURCE_ZD']=cfg['BTCZ_BIN_HOST_DIR']+'/bitcoinzd'
cfg['BTCZ_BINARY_SOURCE_CLI']=cfg['BTCZ_BIN_HOST_DIR']+'/bitcoinz-cli'
for stream in ('BP','ZF','MG','TEST'):
    prefix='STREAM_'+stream+'_'
    if stream=='TEST' and ask('Configure optional test stream? (yes/no)','no').lower()!='yes': continue
    cfg[prefix+'T3']=require(v:=ask(stream+' multisig address'),bool(re.fullmatch(r't3[1-9A-HJ-NP-Za-km-z]{32,35}',v)),'t3 address')
    cfg[prefix+'REDEEMSCRIPT']=require(v:=ask(stream+' redeem script'),bool(re.fullmatch(r'(?:[0-9a-fA-F]{2}){1,520}',v)),'redeem script')
    members=[x.strip().upper() for x in ask(stream+' members (comma-separated HOLDER1..HOLDER6)').split(',')]
    require(members,len(members)==len(set(members)) and 2<=len(members)<=6 and all(re.fullmatch('HOLDER[1-6]',m) for m in members),'members')
    cfg[prefix+'KEYHOLDERS']=','.join(members)
    cfg[prefix+'QUORUM']=require(v:=ask(stream+' quorum','2'),v.isdigit() and 2<=int(v)<=len(members),'quorum')
keys={}
for i in range(1,7):
    f=Path(ask(f'Path to HOLDER{i} SSH PUBLIC key')).expanduser()
    parts=f.read_text().split()
    require(parts,len(parts)>=2 and parts[0] in ('ssh-ed25519','ssh-rsa','ecdsa-sha2-nistp256','ecdsa-sha2-nistp384','ecdsa-sha2-nistp521'),'public SSH key')
    subprocess.run(['ssh-keygen','-l','-f',str(f)],check=True,stdout=subprocess.DEVNULL)
    require(parts[1],not any(key.split()[1]==parts[1] for key in keys.values()),'duplicate public key')
    keys[i]=' '.join(parts[:2])
os.umask(0o077)
(root/'keys').mkdir(exist_ok=True)
if any((root/'keys').iterdir()): raise SystemExit('Keys directory already populated; refusing overwrite.')
for i,key in keys.items(): (root/'keys'/f'btcz_rescue_k{i}.pub').write_text(key+'\n')
# The jail and container read these public keys only.
(root/'keys').chmod(0o755)
for f in (root/'keys').glob('*.pub'):f.chmod(0o644)
with (root/'.env').open('x') as f:f.write(''.join(k+'='+v+'\n' for k,v in cfg.items()))
print('Configuration created. Review memberships and validate scripts/addresses against your local node before install.')
