#!/bin/bash
set -euo pipefail
echo "== BTCZ multisig env check =="
echo "BTCZ_TEMPLATE_HOST_DIR=${BTCZ_TEMPLATE_HOST_DIR:-/root/.bitcoinz-template}"
echo "BTCZ_PARAMS_HOST_DIR=${BTCZ_PARAMS_HOST_DIR:-/root/.zcash-params}"
echo "BTCZ_BIN_HOST_DIR=${BTCZ_BIN_HOST_DIR:-/root/btcz-bin}"
for d in "${BTCZ_TEMPLATE_HOST_DIR:-/root/.bitcoinz-template}" "${BTCZ_PARAMS_HOST_DIR:-/root/.zcash-params}" "${BTCZ_BIN_HOST_DIR:-/root/btcz-bin}"; do
  echo "-- $d"
  ls -ld "$d" || true
done
for f in "${BTCZ_BIN_HOST_DIR:-/root/btcz-bin}/bitcoinzd" "${BTCZ_BIN_HOST_DIR:-/root/btcz-bin}/bitcoinz-cli"; do
  if [ -x "$f" ]; then echo "OK $f"; sha256sum "$f"; else echo "ERR missing executable $f"; fi
done
if [ -d "${BTCZ_TEMPLATE_HOST_DIR:-/root/.bitcoinz-template}/blocks" ]; then echo "OK template blocks dir"; else echo "WARN no template blocks dir"; fi
if find "${BTCZ_PARAMS_HOST_DIR:-/root/.zcash-params}" -type f | head -1 | grep -q .; then echo "OK params files present"; else echo "WARN params empty"; fi
docker compose config >/tmp/btcz-compose-config.out && echo "OK docker compose config"
