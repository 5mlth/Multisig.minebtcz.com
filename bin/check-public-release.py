#!/usr/bin/env python3
"""Run on clean source tree before staging a public commit; does not print secret values."""
from pathlib import Path
import re, sys
root=Path(__file__).resolve().parents[1]
bad=[]
patterns={
 'wallet address':r'(?<![A-Za-z0-9])(?:t[13][1-9A-HJ-NP-Za-km-z]{30,40}|zs1[0-9a-z]{60,100})(?![A-Za-z0-9])',
 'private key literal':r'-----BEGIN [A-Z ]*PRIVATE KEY-----',
 'SSH key literal':r'ssh-(?:rsa|ed25519) AAAA[A-Za-z0-9+/]{30,}',
 'long hex literal':r'\b[a-fA-F0-9]{100,}\b',
}
runtime={'data','keys','secrets','tickets','wireguard','__pycache__','.git','node_modules'}
for f in root.rglob('*'):
 if not f.is_file():continue
 rel=f.relative_to(root)
 if set(rel.parts[:-1])&runtime or f.name=='.env' or f.suffix in ('.sqlite','.db','.key','.priv','.pem','.pub','.log'):
  bad.append((str(rel),'runtime/private file'));continue
 if f==Path(__file__).resolve(): continue
 try:s=f.read_text()
 except UnicodeError:
  if str(rel)!='docs/architecture.webp':bad.append((str(rel),'unreviewed binary'))
  continue
 for label,pattern in patterns.items():
  if re.search(pattern,s):bad.append((str(rel),label))
for path,reason in bad: print(f'{path}: {reason}')
print(f'{len(bad)} source-only scan findings')
sys.exit(bool(bad))
