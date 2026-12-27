#!/usr/bin/env bash
set -euo pipefail
# v71: no persistent template-sync container. The canonical chain is on the VPS host
# at /root/.bitcoinz-template and the live RPC is the host daemon reachable from
# containers at 172.17.0.1:1979. Keep this script as a safe no-op for old UI buttons.
mkdir -p "${BTCZ_TEMPLATE_HOST_DIR:-/root/.bitcoinz-template}" "${BTCZ_PARAMS_HOST_DIR:-/root/.zcash-params}" "${BTCZ_BIN_HOST_DIR:-/root/btcz-bin}"
printf 'template sync host-rpc mode: no container started\n'
exit 0
