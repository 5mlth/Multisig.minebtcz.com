#!/bin/bash
set -euo pipefail
SESSION_DIR="${SESSION_DIR:-/session}"
OPID="${1:?opid missing}"
DATADIR="${2:-/root/.bitcoinz}"
BTCZCLI="${BTCZ_CLI:-/btcz-bin/bitcoinz-cli}"
STATUS_FILE="$SESSION_DIR/status.json"
append_txid(){
  local txid="$1" phase="${2:-unknown}"
  [ -n "$txid" ] && [ "$txid" != "null" ] || return 0
  local tmp="$STATUS_FILE.txid.$$"
  jq --arg txid "$txid" --arg opid "$OPID" --arg phase "$phase" --arg at "$(date -u +%Y-%m-%dT%H:%M:%SZ)" '
    .txids = ((.txids // []) + [{txid:$txid,opid:$opid,phase:$phase,detectedAt:$at,explorerUrl:("https://explorer.example.invalid/tx/" + $txid)}] | unique_by(.txid))
  ' "$STATUS_FILE" > "$tmp" 2>/dev/null && cat "$tmp" > "$STATUS_FILE" || true
  rm -f "$tmp" 2>/dev/null || true
  printf '%s\n' "$txid" >> "$SESSION_DIR/txids.txt" 2>/dev/null || true
}
for i in $(seq 1 720); do
  STATUS="$($BTCZCLI -datadir="$DATADIR" z_getoperationstatus "[\"$OPID\"]")"
  echo "$STATUS" > "$SESSION_DIR/opid-${OPID}.json"
  if echo "$STATUS" | jq -e '.[0].status == "success"' >/dev/null; then
    TXID="$(echo "$STATUS" | jq -r '.[0].result.txid // .[0].result.txids[0] // .[0].result // empty' 2>/dev/null || true)"
    PHASE="$(jq -r '.phase // "unknown"' "$STATUS_FILE" 2>/dev/null || echo unknown)"
    append_txid "$TXID" "$PHASE"
    /rescue/bin/opid-ledger.sh success "$OPID" "$PHASE" "" "$DATADIR" 2>/dev/null || true
    exit 0
  fi
  if echo "$STATUS" | jq -e '.[0].status == "failed"' >/dev/null; then
    echo "$STATUS" > "$SESSION_DIR/opid-${OPID}-failed.json" 2>/dev/null || true
    jq -r '.[0].error.message // .[0].error // "z operation failed"' <<<"$STATUS" > "$SESSION_DIR/logs/error.log" 2>/dev/null || true
    /rescue/bin/opid-ledger.sh failed "$OPID" "$PHASE" "" "$DATADIR" 2>/dev/null || true
    exit 1
  fi
  sleep 10
done
echo "z operation timeout: $OPID" > "$SESSION_DIR/logs/error.log" 2>/dev/null || true
/rescue/bin/opid-ledger.sh timeout "$OPID" "$PHASE" "" "$DATADIR" 2>/dev/null || true
exit 1
