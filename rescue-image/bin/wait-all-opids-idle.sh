#!/bin/bash
set -euo pipefail
DATADIR="${1:-/root/.bitcoinz}"
SESSION_DIR="${SESSION_DIR:-/session}"
BTCZCLI="${BTCZ_CLI:-/btcz-bin/bitcoinz-cli}"
mkdir -p "$SESSION_DIR/logs" 2>/dev/null || true
for i in $(seq 1 720); do
  STATUS="$($BTCZCLI -datadir="$DATADIR" z_getoperationstatus 2>/dev/null || echo '[]')"
  echo "$STATUS" > "$SESSION_DIR/opid-pool-status.json" 2>/dev/null || true
  PENDING="$(echo "$STATUS" | jq '[.[] | select((.status // "") == "queued" or (.status // "") == "executing")] | length' 2>/dev/null || echo 0)"
  if [ "${PENDING:-0}" -eq 0 ] 2>/dev/null; then
    exit 0
  fi
  # Update ledger records for visible opids while waiting.
  echo "$STATUS" | jq -r '.[] | select(.id? or .opid?) | (.id // .opid)' 2>/dev/null | while read -r op; do
    [ -n "$op" ] && /rescue/bin/opid-ledger.sh update "$op" pool "" "$DATADIR" 2>/dev/null || true
  done
  /rescue/bin/write-status.sh opid_pool_wait running 2>/dev/null || true
  sleep 10
done
echo "Timed out waiting for z operation pool to be idle." > "$SESSION_DIR/logs/error.log" 2>/dev/null || true
exit 1
