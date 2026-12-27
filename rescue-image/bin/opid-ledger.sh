#!/bin/bash
set -euo pipefail
ACTION="${1:-update}"
OPID="${2:-}"
TYPE="${3:-unknown}"
BATCH="${4:-}"
DATADIR="${5:-/root/.bitcoinz}"
SESSION_DIR="${SESSION_DIR:-/session}"
BTCZCLI="${BTCZ_CLI:-/btcz-bin/bitcoinz-cli}"
LEDGER="$SESSION_DIR/opids.json"
STATUS_FILE="$SESSION_DIR/status.json"
mkdir -p "$SESSION_DIR" "$SESSION_DIR/logs" 2>/dev/null || true
[ -n "$OPID" ] || exit 0
now(){ date -u +%Y-%m-%dT%H:%M:%SZ; }
read_status(){
  local raw st
  raw="$($BTCZCLI -datadir="$DATADIR" z_getoperationstatus "[\"$OPID\"]" 2>/dev/null || echo '[]')"
  st="$(echo "$raw" | jq -r '.[0].status // "unknown"' 2>/dev/null || echo unknown)"
  echo "$raw" > "$SESSION_DIR/opid-${OPID}.json" 2>/dev/null || true
  printf '%s' "$st"
}
ZSTATUS="unknown"
if [ "$ACTION" != "start" ]; then ZSTATUS="$(read_status)"; else ZSTATUS="queued"; fi
TMP="$LEDGER.tmp.$$"
[ -s "$LEDGER" ] || echo '[]' > "$LEDGER"
jq -c \
  --arg opid "$OPID" \
  --arg type "$TYPE" \
  --arg batch "$BATCH" \
  --arg action "$ACTION" \
  --arg status "$ZSTATUS" \
  --arg ts "$(now)" '
  (map(select(.opid != $opid)) + [
    ((map(select(.opid == $opid))[0] // {opid:$opid,createdAt:$ts})
     + {opid:$opid,type:$type,batchId:$batch,status:$status,lastAction:$action,updatedAt:$ts})
  ]) | sort_by(.createdAt)
' "$LEDGER" > "$TMP" 2>/dev/null && cat "$TMP" > "$LEDGER" || true
rm -f "$TMP" 2>/dev/null || true
# Mirror into status.json so the WebUI can show all opids without knowing the file layout.
if [ -s "$STATUS_FILE" ]; then
  TMP2="$STATUS_FILE.opids.$$"
  jq --slurp '.[0] + {opids: (.[1] // [])}' "$STATUS_FILE" "$LEDGER" > "$TMP2" 2>/dev/null && cat "$TMP2" > "$STATUS_FILE" || true
  rm -f "$TMP2" 2>/dev/null || true
fi
