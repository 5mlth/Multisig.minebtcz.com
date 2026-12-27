#!/bin/bash
# Deploy the bundled chat as its own Compose project, never inside Rescue data.
set -euo pipefail
[[ $EUID == 0 ]] || { echo 'Run as root.' >&2; exit 77; }
P="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SRC="$P/chat"
DEST=/opt/btcz-multisig-chat
# Refuse unexpected host layout rather than writing outside the chat tree.
[[ "$P" == /opt/btcz-multisig-docker && ! -L "$DEST" ]] || { echo 'Unexpected Multisig or chat path.' >&2; exit 78; }
for d in "$DEST" "$DEST/public" "$DEST/tests"; do
  [[ ! -L "$d" ]] || { echo "Unexpected symbolic link: $d" >&2; exit 78; }
  install -d -o root -g root -m 0755 "$d"
done
# Explicit code-only allowlist: do not copy/remove data, tickets, config or .env.
for f in Dockerfile docker-compose.yml .dockerignore README.md identity.py server.py bridge_store.py guest.py discord_api.py guest-admin.py issue-ticket.py sync-streams.py nginx-chat.conf public/index.html public/app.js public/style.css public/guest.html public/guest.js public/request.html public/request.js smtp.env.example imap.env.example tests/test_chat.py install.sh enable-ssh-menu.sh; do
  [[ -f "$SRC/$f" && ! -L "$SRC/$f" && ! -L "$DEST/$f" ]] || { echo "Missing or unsafe chat source/destination: $f" >&2; exit 78; }
  mode=0644
  case "$f" in *.sh) mode=0755;; esac
  install -o root -g root -m "$mode" "$SRC/$f" "$DEST/$f"
done
"$DEST/install.sh"
ready=0
for attempt in $(seq 1 10); do
  if curl -fsS --max-time 2 http://127.0.0.1:3010/chat/ >/dev/null 2>&1; then ready=1; break; fi
  sleep 1
done
if [[ "$ready" != 1 ]]; then
  echo 'Chat container started but local HTTP check failed; inspect docker logs btcz-multisig-chat.' >&2
  exit 1
fi
echo 'BTCZ CHAT READY: https://multisig.example.invalid/chat/ (Keyholder Hub option 9)'
if [[ -f /etc/nginx/sites-available/multisig ]]; then
  if ! python3 "$P/bin/configure-chat-nginx.py"; then
    echo 'WARN: Chat HTTP is ready, but check the existing HTTPS Nginx include and reload manually.' >&2
    exit 1
  fi
else
  echo 'Add include /opt/btcz-multisig-chat/nginx-chat.conf; inside the existing HTTPS server block and reload Nginx.'
fi
