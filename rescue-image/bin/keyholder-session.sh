#!/bin/bash
set -euo pipefail
KH="${1:?keyholder missing}"

if [ -n "${SSH_ORIGINAL_COMMAND:-}" ]; then
  echo "Commandes SSH interdites. Session BTCZ Rescue seulement."
  exit 1
fi

# v40: do NOT use tmux here. ForceCommand must exec the key receiver directly.
# tmux detached/closed sessions on some mobile/terminal clients could lose stdin
# before the private key was written to /session/inbox/<k>/privkey.
export SESSION_DIR="${SESSION_DIR:-/session}"
exec /rescue/bin/enter-privkey.sh "$KH"
