"""Preserve the original Compose file verbatim except our marked service."""
import pathlib, re, sys
source,template,out,uid,gid=sys.argv[1:]
if not (uid.isdecimal() and gid.isdecimal() and int(uid)>0):
    raise SystemExit("Invalid chat UID/GID")
s=pathlib.Path(source).read_text()
block=pathlib.Path(template).read_text().replace('__BRIDGE_UID__',uid).replace('__BRIDGE_GID__',gid)
begin='  # BEGIN BTCZ Z-TEXT BRIDGE'
end='  # END BTCZ Z-TEXT BRIDGE'
pattern=r'(?m)^'+re.escape(begin)+r'\n[\s\S]*?^'+re.escape(end)+r'\n'
if begin in s or end in s:
    if s.count(begin)!=1 or s.count(end)!=1 or len(re.findall(pattern,s))!=1:
        raise SystemExit('Unexpected existing bridge markers')
    s=re.sub(pattern,'',s)
if re.search(r'(?m)^\s+btcz-ztext-bridge\s*:',s):
    raise SystemExit('Existing unmanaged bridge, refusing to overwrite')
headers=list(re.finditer(r'(?m)^services:[ \t]*(?:#[^\n]*)?\n',s))
if len(headers)!=1:
    raise SystemExit('Could not identify the services block')
p=headers[0].end()
pathlib.Path(out).write_text(s[:p]+block+s[p:])
