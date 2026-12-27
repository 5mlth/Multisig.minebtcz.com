#!/bin/bash
set -euo pipefail

# v284: the rescue Docker must start bitcoinzd with a completely empty
# /root/.bitcoinz/bitcoinz.conf.  All rescue commands execute bitcoinz-cli
# locally inside the same Docker; do not inject rpcuser/rpcpassword/rpcbind,
# addnode, listen, or any other daemon option into this file.
SESSION_DIR="${SESSION_DIR:-/session}"
DATADIR="${BTCZ_DATADIR:-/root/.bitcoinz}"
CONF="$DATADIR/bitcoinz.conf"

mkdir -p "$DATADIR" "$SESSION_DIR/logs" /btcz-bin /usr/local/bin
chmod 700 "$DATADIR" 2>/dev/null || true

# Truncate instead of merely touching it so an inherited/previous RPC config
# cannot survive into ensure-bitcoinzd.
: > "$CONF"
chmod 600 "$CONF" 2>/dev/null || true

if [ -x "${BTCZ_CLI:-/btcz-bin/bitcoinz-cli}" ]; then
  ln -sf "${BTCZ_CLI:-/btcz-bin/bitcoinz-cli}" /usr/local/bin/bitcoinz-cli 2>/dev/null || true
fi
if [ -x "${BTCZD:-/btcz-bin/bitcoinzd}" ]; then
  ln -sf "${BTCZD:-/btcz-bin/bitcoinzd}" /usr/local/bin/bitcoinzd 2>/dev/null || true
fi

printf '[%s] RESCUE_BITCOINZ_CONF_EMPTY_V284 path=%s bytes=0\n' \
  "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$CONF" \
  >> "$SESSION_DIR/logs/rpc-conf.log" 2>/dev/null || true
