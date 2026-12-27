#!/bin/bash
set -euo pipefail
[[ $EUID == 0 ]] || exit 1
python3 - <<'PY'
from pathlib import Path
import os, shutil, subprocess, tempfile
p=Path('/opt/btcz-multisig-docker/bin/keyholder-authorize-start.sh')
s=p.read_text()
if '# BTCZ_CHAT_MENU_V1' in s:
    print('Chat menu already installed.'); raise SystemExit(0)
anchor='cd "$PROJECT_DIR"\n'
menu="    printf '    [5] Open private status hub\\n\\n'\n"
case='      8)\n'
for x in (anchor,menu,case):
    if s.count(x)!=1: raise SystemExit('Unexpected SSH hub version — no changes made.')
# Capture fingerprint at SSH forced-command launch, not at menu selection.
s=s.replace(anchor,anchor+'''
# BTCZ_CHAT_MENU_V1
CHAT_LOGIN_FP="$(python3 /opt/btcz-multisig-chat/issue-ticket.py --fingerprint "$KEYHOLDER_ID" 2>/dev/null || true)"
''',1)
s=s.replace(menu,"    printf '    [5] Open private status hub\\n'\n    printf '    [9] Open Keyholder Chat\\n\\n'\n",1)
s=s.replace(case,'''      9)
        python3 /opt/btcz-multisig-chat/issue-ticket.py "$KEYHOLDER_ID" "$CHAT_LOGIN_FP" || true
        read -r -p "Press ENTER to return to the hub..." || true
        ;;
'''+case,1)
st=p.stat()
if st.st_uid!=0 or st.st_mode & 0o022: raise SystemExit('SSH hub must be root-owned and not group/world writable.')
with tempfile.NamedTemporaryFile(mode='w',dir=p.parent,delete=False) as f: f.write(s); tmp=Path(f.name)
try:
    subprocess.run(['bash','-n',str(tmp)],check=True)
    backup=p.with_suffix('.sh.pre-chat')
    if not backup.exists(): shutil.copy2(p,backup)
    os.chown(tmp,st.st_uid,st.st_gid); os.chmod(tmp,st.st_mode & 0o777)
    os.replace(tmp,p)
finally: tmp.unlink(missing_ok=True)
print('Option [9] installed. Reconnect to SSH to use it.')
PY
