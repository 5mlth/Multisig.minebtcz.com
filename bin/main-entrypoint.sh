#!/bin/bash
set -euo pipefail
/app/bin/write-rpc-conf-container.sh || true
# v175: auto-stage BitcoinZ binaries into the shared /app/btcz-bin mount when
# the host source binaries are mounted. This keeps the WebUI package builder
# able to embed bitcoinzd/bitcoinz-cli without exposing RPC credentials.
if [ -x /host-binaries/bitcoinzd ] && [ -x /host-binaries/bitcoinz-cli ]; then
  /app/bin/update-binaries-controller.sh >/app/data/btcz-bin-update.log 2>&1 || cat /app/data/btcz-bin-update.log >&2 || true
fi
exec "$@"
