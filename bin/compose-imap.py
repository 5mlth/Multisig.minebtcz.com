#!/usr/bin/env python3
"""Add only IMAP environment mappings, keeping the existing Compose settings."""
import re,sys,pathlib
p=pathlib.Path(sys.argv[1]);s=p.read_text()
keys=('HOST','PORT','USER','PASSWORD','MAILBOX','REPLY_TO')
defaults={'PORT':'993','MAILBOX':'INBOX'}
for key in keys:
    name='CHAT_IMAP_'+key
    if len(re.findall(r'^\s*'+name+r'\s*:',s,re.M))>1:sys.exit('Duplicate IMAP mapping')
present=[k for k in keys if re.search(r'^\s*CHAT_IMAP_'+k+r'\s*:',s,re.M)]
if present and len(present)!=len(keys):sys.exit('Partial IMAP mapping; review compose manually')
if len(present)==len(keys):sys.exit(0)
matches=list(re.finditer(r'^( +)CHAT_SMTP_PASSWORD:\s*[^\n]+$',s,re.M))
if len(matches)!=1:sys.exit('Expected exactly one SMTP password mapping; no changes')
m=matches[0];a=m.group(1)
lines=''.join('\n'+a+'CHAT_IMAP_'+k+': "${CHAT_IMAP_'+k+':-'+defaults.get(k,'')+'}"' for k in keys)
if '--check' not in sys.argv:p.write_text(s[:m.end()]+lines+s[m.end():])
