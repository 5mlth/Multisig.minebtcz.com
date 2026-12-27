#!/usr/bin/env python3
"""Target the known multisig vhost only. Never modify other virtual hosts."""
from pathlib import Path
import re, os, subprocess, tempfile, sys
LINE='include /opt/btcz-multisig-chat/nginx-chat.conf;'
def relocate(text, hostname='multisig.example.invalid'):
    host_pattern=re.escape(hostname)
    starts=list(re.finditer(r'(?m)^\s*server\s*\{[^\S\n]*$',text))
    if not starts: raise ValueError('No standalone server blocks')
    chunks=[text[m.start():starts[i+1].start() if i+1<len(starts) else len(text)] for i,m in enumerate(starts)]
    targets=[i for i,chunk in enumerate(chunks) if re.search(r'(?m)^\s*listen\s+443\b[^;]*;',chunk) and re.search(r'(?m)^\s*server_name\s+'+host_pattern+r'\s*;',chunk)]
    if len(targets)!=1: raise ValueError('Expected one HTTPS multisig server')
    for i,chunk in enumerate(chunks):
        if LINE in chunk and not re.search(r'(?m)^\s*server_name\s+'+host_pattern+r'\s*;',chunk): raise ValueError('Chat include in unrelated server')
    # Only support the standard vhost layout. Insert before first location in the TLS block.
    chunks=[re.sub(r'(?m)^[ \t]*'+re.escape(LINE)+r'[ \t]*\n','',c) for c in chunks]
    t=targets[0]; target=chunks[t]
    m=re.search(r'(?m)^([ \t]*)location\s+/\s*\{',target)
    if not m: raise ValueError('Expected the standard Multisig location / block')
    chunks[t]=target[:m.start()]+m[1]+LINE+'\n'+target[m.start():]
    return text[:starts[0].start()]+''.join(chunks)
def main():
    p=Path('/etc/nginx/sites-available/multisig')
    enabled=Path('/etc/nginx/sites-enabled/multisig')
    if not p.is_file() or enabled.resolve()!=p.resolve(): raise ValueError('Unable to locate active standard Multisig vhost')
    from urllib.parse import urlsplit
    hostname=urlsplit(Path('/opt/btcz-multisig-chat/config/public-url').read_text().strip()).hostname
    if not hostname: raise ValueError('Configure HTTPS host')
    old=p.read_text(); new=relocate(old,hostname)
    if old!=new:
        # Preserve the original in a private root-only backup.
        fd,name=tempfile.mkstemp(prefix='multisig-nginx-v335-',suffix='.bak',dir='/root')
        with os.fdopen(fd,'w') as f:f.write(old)
        p.write_text(new)
    try:
        subprocess.run(['nginx','-t'],check=True)
        subprocess.run(['systemctl','reload','nginx'],check=True)
    except (OSError,subprocess.CalledProcessError):
        if old!=new:p.write_text(old)
        raise
    print('Nginx HTTPS Chat route checked and reloaded.')
if __name__=='__main__':
    try:main()
    except (OSError,ValueError,subprocess.CalledProcessError) as e:
        print('Chat Nginx setup needs manual review: '+str(e),file=sys.stderr);sys.exit(1)
