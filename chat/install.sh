#!/bin/bash
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")"
[[ $EUID == 0 && $PWD == /opt/btcz-multisig-chat ]] || { echo 'Run as root from /opt/btcz-multisig-chat'; exit 1; }
id btcz-rescue-start >/dev/null
id btcz-chat >/dev/null 2>&1 || useradd --system --no-create-home --shell /usr/sbin/nologin btcz-chat
install -d -o btcz-chat -g btcz-chat -m 0700 data
install -d -o btcz-chat -g "$(id -gn btcz-rescue-start)" -m 1730 tickets
install -d -o root -g root -m 0755 config
python3 sync-streams.py
# Publish only the installation URL, never the root .env.
python3 - <<'PYURL'
from pathlib import Path
from urllib.parse import urlsplit
src=Path('/opt/btcz-multisig-docker/.env')
url=next((x.split('=',1)[1].strip().strip('"') for x in src.read_text().splitlines() if x.startswith('BTCZ_PUBLIC_BASE_URL=')), '')
parts=urlsplit(url)
if parts.scheme!='https' or not parts.hostname or parts.username or parts.password or parts.path not in ('','/') or parts.query or parts.fragment:
    raise SystemExit('Configure a valid HTTPS BTCZ_PUBLIC_BASE_URL first.')
Path('config/public-url').write_text(url.rstrip('/')+'\n')
Path('config/public-url').chmod(0o644)
PYURL
install -d -o btcz-chat -g 10001 -m 2750 data/discord-link
if [[ ! -e .env ]]; then
  umask 077
  printf 'CHAT_UID=%s\nCHAT_GID=%s\nJAIL_GID=%s\n' "$(id -u btcz-chat)" "$(id -g btcz-chat)" "$(id -g btcz-rescue-start)" > .env
fi
if ! grep -q '^CHAT_ORIGIN=' .env; then
  printf 'CHAT_ORIGIN=%s\n' "$(cat config/public-url)" >> .env
fi
chmod 600 .env
chmod 755 /opt/btcz-multisig-chat
chown root:root identity.py issue-ticket.py
chmod 644 identity.py issue-ticket.py
# Verify exactly six installed public-key files, never mount unexpected key material.
python3 - <<'PY'
from pathlib import Path
from identity import HOLDERS,fingerprint
p=Path('/opt/btcz-multisig-docker/keys')
allowed={'README.md'}|{f'btcz_rescue_k{i}.pub' for i in range(1,7)}
if any(x.name not in allowed or x.is_symlink() or not x.is_file() for x in p.iterdir()):
    raise SystemExit('Unexpected file in keys directory. Review before mounting.')
if any(not fingerprint(p,u) for u in HOLDERS):
    raise SystemExit('Missing/invalid public key.')
PY
if docker compose version >/dev/null 2>&1; then compose=(docker compose); else compose=(docker-compose); fi
"${compose[@]}" up -d --build
echo 'Chat container started. The integrated Multisig jail already has option 9; standalone installations need the SSH menu setup.'
