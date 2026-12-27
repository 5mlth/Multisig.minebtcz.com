#!/usr/bin/env python3
"""Export only stream membership and public keyholder labels from the Multisig source."""
import pathlib, re, os, json, sys
from identity import HOLDERS
def read_labels(source):
    text=source.read_text()
    m=re.search(r'^const KEYHOLDER_MAP = \{\s*\n(.*?)^\};',text,re.M|re.S)
    if not m: raise ValueError('KEYHOLDER_MAP not found; review Multisig version before syncing.')
    labels={}
    for line in m[1].splitlines():
        p=re.fullmatch(r"\s*([A-Z0-9_]+):\s*\{\s*slot:\s*'k([1-6])',\s*file:\s*'(btcz_rescue_k[1-6]\.pub)',\s*label:\s*'([^'\r\n]{1,64})'\s*\},?\s*",line)
        if not p: raise ValueError('Unexpected keyholder registry format; no labels imported.')
        user,slot,file,label=p.groups()
        if user in labels or HOLDERS.get(user)!=int(slot) or file!=f'btcz_rescue_k{slot}.pub':
            raise ValueError('Keyholder identity or slot mismatch; review SSH integration.')
        labels[user]=label
    if set(labels)!=set(HOLDERS): raise ValueError('Expected the six configured keyholder identities.')
    return labels
def sync(source,dest):
    lines={}
    for line in (source/'.env').read_text().splitlines():
        m=re.match(r'^\s*STREAM_(BP|ZF|MG)_KEYHOLDERS\s*=',line)
        if m:
            if m[1] in lines: raise ValueError('Duplicate stream keyholder configuration.')
            lines[m[1]]=line
    if set(lines)!={'BP','ZF','MG'}: raise ValueError('Expected all three STREAM_*_KEYHOLDERS entries.')
    labels=read_labels(source/'server.js')
    for name,body in [('streams.env','\n'.join(lines.values())+'\n'),('holders.json',json.dumps(labels,ensure_ascii=False,indent=2)+'\n')]:
        dst=dest/name;tmp=dst.with_suffix('.tmp')
        tmp.write_text(body);os.chmod(tmp,0o644);tmp.replace(dst)
    print('Synced stream roles and public keyholder names; no RPC secrets copied.')
if __name__=='__main__':
    try: sync(pathlib.Path('/opt/btcz-multisig-docker'),pathlib.Path('/opt/btcz-multisig-chat/config'))
    except (OSError,ValueError) as e: sys.exit(str(e))
