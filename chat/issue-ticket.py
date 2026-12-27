#!/usr/bin/env python3
"""Only invoked from the authenticated, forced-command SSH hub."""
import json, os, pathlib, secrets, sys, time
from identity import fingerprint
root=pathlib.Path('/opt/btcz-multisig-chat')
if len(sys.argv)==3 and sys.argv[1]=='--fingerprint':
    print(fingerprint('/opt/btcz-multisig-docker/keys',sys.argv[2]) or '')
    sys.exit(0)
if len(sys.argv)!=3: sys.exit('Missing authenticated identity')
user, login_fp=sys.argv[1:]
fp=fingerprint('/opt/btcz-multisig-docker/keys',user)
if not fp or fp!=login_fp: sys.exit('SSH key changed; reconnect to SSH.')
token=secrets.token_urlsafe(32)
path=root/'tickets'/token
fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o640)
os.fchmod(fd,0o640)
with os.fdopen(fd,'w') as f: json.dump({'user':user,'fp':fp,'expires':int(time.time())+120},f)
print('Open within 2 minutes (one-time, private link):')
print((root/'config/public-url').read_text().strip()+'/chat/#ticket='+token)
