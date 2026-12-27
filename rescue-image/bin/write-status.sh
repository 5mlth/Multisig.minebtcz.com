#!/bin/bash
set -euo pipefail
PHASE="${1:-unknown}"
DOCKER="${2:-running}"
SESSION_DIR="${SESSION_DIR:-/session}"
STATUS="$SESSION_DIR/status.json"
SHUTDOWN="$SESSION_DIR/shutdown.json"
# Only session-bound receipt metadata identifies a named keyholder.
PLAN_HASH="$(cat "$SESSION_DIR/plan.hash" 2>/dev/null || true)"
keyholder_state(){
  local k="$1" dir st
  dir="$SESSION_DIR/inbox/$k"
  if [[ "$PLAN_HASH" =~ ^[a-fA-F0-9]{64}$ ]] && jq -e --arg k "$k" --arg h "$PLAN_HASH" '.keyholder==$k and .planHash==$h and (.receivedAt|type=="string")' "$dir/receipt.json" >/dev/null 2>&1; then
    echo received; return
  fi
  st="$(jq -r --arg k "$k" --arg h "$PLAN_HASH" 'select(.keyholder==$k and .planHash==$h) | .state // empty' "$dir/state.json" 2>/dev/null || true)"
  case "$st" in received|connected|disconnected|authorized) echo "$st";; *) echo authorized;; esac
}
K1="$(keyholder_state k1)"
K2="$(keyholder_state k2)"
K3="$(keyholder_state k3)"
# Generic single-login mode uses virtual slots, not named identities.
# Never count named submissions as virtual slots.
if [ "$K1" = authorized ] && [ "$K2" = authorized ] && [ "$K3" = authorized ] && [[ "$PLAN_HASH" =~ ^[a-fA-F0-9]{64}$ ]]; then
  SKC=0
  for receipt in "$SESSION_DIR/inbox/keyholder"/receipt-*.json; do
    if jq -e --arg h "$PLAN_HASH" '.keyholder=="keyholder" and .planHash==$h and (.receivedAt|type=="string")' "$receipt" >/dev/null 2>&1; then SKC=$((SKC+1)); fi
  done
  if [ "$SKC" -ge 1 ]; then K1=received; fi
  if [ "$SKC" -ge 2 ]; then K2=received; fi
  if [ "$SKC" -ge 3 ]; then K3=received; fi
fi
UPDATED="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
# Preserve controller-written public runtime fields. Keyholder/status updates must not
# erase sshPort/endpoint/sessionId/pinSet while overwriting status.json.
EXISTING="$STATUS"
SESSION_ID_JSON=""
SSH_PORT_JSON=""
SSH_BIND_JSON=""
SSH_ENDPOINT_JSON=""
CONTAINER_JSON=""
PIN_SET_JSON=""
TX_POLICY_JSON=""
TX_PREVIEW_JSON=""
RESCAN_JSON="null"
SYSTEM_JSON="null"
SECURITY_JSON="null"
TXIDS_JSON="[]"
TERMINAL_LOG_JSON="[]"
DEBUG_FILES_JSON="{}"
DEBUG_RETAINED_JSON="null"
OPIDS_JSON="[]"

json_or_default(){
  local val="${1:-}"
  local def="${2:-null}"
  # v246: status.json must always contain a single JSON value.
  # Older v245 could preserve malformed streams like []\n[], which made the
  # WebUI parser/status route unstable. Collapse any multi-document JSON stream
  # to the last valid value; otherwise return the supplied default.
  if [ -n "$val" ] && printf '%s' "$val" | jq -e . >/dev/null 2>&1; then
    printf '%s' "$val" | jq -cs 'if length>0 then .[-1] else empty end' 2>/dev/null || printf '%s' "$def"
  else
    printf '%s' "$def"
  fi
}

if [ -s "$EXISTING" ] && command -v jq >/dev/null 2>&1; then
  SESSION_ID_JSON="$(jq -r '.sessionId // empty' "$EXISTING" 2>/dev/null || true)"
  SSH_PORT_JSON="$(jq -r '.sshPort // empty' "$EXISTING" 2>/dev/null || true)"
  SSH_BIND_JSON="$(jq -r '.sshBind // empty' "$EXISTING" 2>/dev/null || true)"
  SSH_ENDPOINT_JSON="$(jq -r '.sshPublicEndpoint // empty' "$EXISTING" 2>/dev/null || true)"
  CONTAINER_JSON="$(jq -r '.container // empty' "$EXISTING" 2>/dev/null || true)"
  PIN_SET_JSON="$(jq -r '.pinSet // empty' "$EXISTING" 2>/dev/null || true)"
  TX_POLICY_JSON="$(jq -c '.transactionPolicy // empty' "$EXISTING" 2>/dev/null || true)"
  TX_PREVIEW_JSON="$(jq -c '.transactionPreview // empty' "$EXISTING" 2>/dev/null || true)"
  RESCAN_JSON="$(jq -c '.rescan // null' "$EXISTING" 2>/dev/null || echo null)"
  SYSTEM_JSON="$(jq -c '.system // null' "$EXISTING" 2>/dev/null || echo null)"
  SECURITY_JSON="$(jq -c '.security // null' "$EXISTING" 2>/dev/null || echo null)"
  TXIDS_JSON="$(jq -c '.txids // []' "$EXISTING" 2>/dev/null || echo [])"
  TERMINAL_LOG_JSON="$(jq -c '.terminalLog // []' "$EXISTING" 2>/dev/null || echo [])"
  DEBUG_FILES_JSON="$(jq -c '.debugFiles // {}' "$EXISTING" 2>/dev/null || echo {})"
  DEBUG_RETAINED_JSON="$(jq -c '{debugRetained:(.debugRetained // false),debugReason:(.debugReason // ""),retainedAt:(.debugRetainedAt // ""),purgeAllowed:(.purgeAllowed // false)}' "$EXISTING" 2>/dev/null || echo null)"
  OPIDS_JSON="$(jq -c '.opids // []' "$EXISTING" 2>/dev/null || echo [])"
fi

# The immutable plan is authoritative even on the first status update, or
# after a concurrent writer has left status.json empty. Never inherit a stale
# session identifier from another plan.
if [[ "$PLAN_HASH" =~ ^[a-fA-F0-9]{64}$ ]]; then
  plan_sid="$(jq -er --arg h "$PLAN_HASH" 'select(.planHash==$h) | .sessionId | select(type=="string" and test("^rescue-[0-9]+-[a-f0-9]{8}$"))' "$SESSION_DIR/plan.json" 2>/dev/null || true)"
  SESSION_ID_JSON="$plan_sid"
fi

# Collect non-secret debug artifacts for the Web UI. In debug mode raw/signed hex are intentionally visible.
if command -v jq >/dev/null 2>&1; then
  if [ -s "$SESSION_DIR/debug/terminal.log.jsonl" ]; then
    TERMINAL_LOG_JSON="$(tail -80 "$SESSION_DIR/debug/terminal.log.jsonl" | jq -s '.' 2>/dev/null || echo '[]')"
  fi
  RAW_HEX="$(cat "$SESSION_DIR/direct_raw.hex" 2>/dev/null || true)"
  FINAL_HEX="$(cat "$SESSION_DIR/direct_final.hex" 2>/dev/null || true)"
  SIGNED_JSON_FILE="$(cat "$SESSION_DIR/direct_signed.json" 2>/dev/null || true)"
  SIGNED_K1_FILE="$(cat "$SESSION_DIR/direct_signed_k1.json" 2>/dev/null || true)"
  SIGNED_K2_FILE="$(cat "$SESSION_DIR/direct_signed_k2.json" 2>/dev/null || true)"
  SIGNED_K3_FILE="$(cat "$SESSION_DIR/direct_signed_k3.json" 2>/dev/null || true)"
  DECODED_JSON_FILE="$(cat "$SESSION_DIR/direct_decoded.json" 2>/dev/null || true)"
  BROADCAST_REQ="$(cat "$SESSION_DIR/broadcast_request.json" 2>/dev/null || true)"
  BROADCAST_ERR="$(cat "$SESSION_DIR/broadcast_error.json" 2>/dev/null || true)"
  ERROR_LOG="$(tail -120 "$SESSION_DIR/logs/error.log" 2>/dev/null || true)"
  DIRECT_PREVIEW="$(cat "$SESSION_DIR/direct_preview.json" 2>/dev/null || echo '{}')"
  SIGNED_SAFE="$(json_or_default "$SIGNED_JSON_FILE" 'null')"
  SIGNED_K1_SAFE="$(json_or_default "$SIGNED_K1_FILE" 'null')"
  SIGNED_K2_SAFE="$(json_or_default "$SIGNED_K2_FILE" 'null')"
  SIGNED_K3_SAFE="$(json_or_default "$SIGNED_K3_FILE" 'null')"
  DECODED_SAFE="$(json_or_default "$DECODED_JSON_FILE" 'null')"
  PREVIEW_SAFE="$(json_or_default "$DIRECT_PREVIEW" '{}')"
  BROADCAST_REQ_SAFE="$(json_or_default "$BROADCAST_REQ" 'null')"
  BROADCAST_ERR_SAFE="$(json_or_default "$BROADCAST_ERR" 'null')"
  DEBUG_FILES_JSON="$(jq -cn     --arg raw "$RAW_HEX"     --arg finalHex "$FINAL_HEX"     --arg err "$ERROR_LOG"     --argjson signed "$SIGNED_SAFE"     --argjson signedK1 "$SIGNED_K1_SAFE"     --argjson signedK2 "$SIGNED_K2_SAFE"     --argjson signedK3 "$SIGNED_K3_SAFE"     --argjson decoded "$DECODED_SAFE"     --argjson preview "$PREVIEW_SAFE"     --argjson broadcastRequest "$BROADCAST_REQ_SAFE"     --argjson broadcastError "$BROADCAST_ERR_SAFE"     '{directRawHex:$raw, directFinalHex:$finalHex, directSigned:$signed, directSignedK1:$signedK1, directSignedK2:$signedK2, directSignedK3:$signedK3, directDecoded:$decoded, directPreview:$preview, broadcastRequest:$broadcastRequest, broadcastError:$broadcastError, errorLog:$err}' 2>/dev/null || echo '{}')"
fi
if [ -s "$SESSION_DIR/debug-retained.json" ] && command -v jq >/dev/null 2>&1; then
  DEBUG_RETAINED_JSON="$(jq -c . "$SESSION_DIR/debug-retained.json" 2>/dev/null || echo null)"
fi
if [ -s "$SESSION_DIR/opids.json" ] && command -v jq >/dev/null 2>&1; then
  OPIDS_JSON="$(jq -c . "$SESSION_DIR/opids.json" 2>/dev/null || echo [])"
fi
if [ -x /rescue/bin/system-status.sh ]; then
  SYSTEM_JSON="$(/rescue/bin/system-status.sh 2>/dev/null || echo null)"
  if command -v jq >/dev/null 2>&1; then
    UP="$(echo "$SYSTEM_JSON" | jq -r '.unexpectedProcessCount // 0' 2>/dev/null || echo 0)"
    UC="$(echo "$SYSTEM_JSON" | jq -r '.unexpectedConnectionCount // 0' 2>/dev/null || echo 0)"
    if [ "${UP:-0}" -gt 0 ] || [ "${UC:-0}" -gt 0 ]; then
      SECURITY_JSON="{\"level\":\"yellow\",\"compromised\":false,\"reason\":\"Unexpected process/connection detected. TEST/DEBUG mode: no automatic kill.\",\"autoKillPrepared\":true,\"updatedAt\":\"$UPDATED\"}"
    else
      SECURITY_JSON="{\"level\":\"green\",\"compromised\":false,\"reason\":\"No unexpected runtime activity detected.\",\"autoKillPrepared\":true,\"updatedAt\":\"$UPDATED\"}"
    fi
  fi
fi
TMP="$STATUS.tmp.$$"
OUT="$STATUS.out.$$"

# v43: keyholder users are not allowed to rename over a root-owned status.json
# inside a sticky shared /session directory. Build temp files, then overwrite the
# existing writable status.json with cat/truncate instead of mv/unlink.
mkdir -p "$SESSION_DIR" 2>/dev/null || true
touch "$STATUS" 2>/dev/null || true
# v168: status.json is non-secret and must be writable by the forced SSH user.
# If this script is running as root during container init, make the permission fix permanent.
if [ "$(id -u 2>/dev/null || echo 1)" = "0" ]; then
  chown "${SSH_KEYHOLDER_USER:-keyholder}:${SSH_KEYHOLDER_USER:-keyholder}" "$STATUS" 2>/dev/null || true
fi
chmod 660 "$STATUS" 2>/dev/null || true
rm -f "$TMP" "$OUT" 2>/dev/null || true

# v54: never let a malformed debug/preview JSON fragment crash status writing.
TX_POLICY_JSON="$(json_or_default "$TX_POLICY_JSON" 'null')"
TX_PREVIEW_JSON="$(json_or_default "$TX_PREVIEW_JSON" 'null')"
RESCAN_JSON="$(json_or_default "$RESCAN_JSON" 'null')"
SYSTEM_JSON="$(json_or_default "$SYSTEM_JSON" 'null')"
SECURITY_JSON="$(json_or_default "$SECURITY_JSON" 'null')"
TXIDS_JSON="$(json_or_default "$TXIDS_JSON" '[]')"
TERMINAL_LOG_JSON="$(json_or_default "$TERMINAL_LOG_JSON" '[]')"
DEBUG_FILES_JSON="$(json_or_default "$DEBUG_FILES_JSON" '{}')"
DEBUG_RETAINED_JSON="$(json_or_default "$DEBUG_RETAINED_JSON" 'null')"
OPIDS_JSON="$(json_or_default "$OPIDS_JSON" '[]')"

# Serialize through jq: shell interpolation can emit invalid JSON (including
# an extra } in the old debugFiles fallback and empty booleans).
# A delayed SSH receipt must not move a started executor back to waiting_keys.
if [ "$PHASE" = waiting_keys ]; then
  previous="$(jq -r --arg h "$PLAN_HASH" 'select(.planHash==$h) | .phase // empty' "$STATUS" 2>/dev/null || true)"
  if [ "$previous" = shamir_validating_wallet ] && [ -f /run/btcz-zwallet-ready ]; then previous=waiting_keys; fi
  case "$previous" in keys_ready|importing_keys|redeem_validating|rescanning|coinbase_wallets_rebuilt|redeem_validation_ok|rescue_plan_loaded|shielding*|returning*|confirming_return*|shamir_*|verifying|completed*|failed|debug_retained|wipe_refused|signing_all|awaiting_broadcast|direct_t3_spend|opid_pool_wait|*_opid_started) PHASE="$previous";; esac
fi
SHAMIR_JSON=null
if [ -s "$SESSION_DIR/shamir-manifest.json" ]; then
  b1=false; b2=false; b3=false; r1=false; r2=false; r3=false
  [ ! -s /dev/shm/btcz-shamir/k1/confirmed ] || b1=true
  [ ! -s /dev/shm/btcz-shamir/k2/confirmed ] || b2=true
  [ ! -s /dev/shm/btcz-shamir/k3/confirmed ] || b3=true
  [ ! -s /dev/shm/btcz-shamir/k1/recovery ] || r1=true
  [ ! -s /dev/shm/btcz-shamir/k2/recovery ] || r2=true
  [ ! -s /dev/shm/btcz-shamir/k3/recovery ] || r3=true
  if [ -f "$SESSION_DIR/zwallet-public.json" ] && [ ! -L "$SESSION_DIR/zwallet-public.json" ] &&
     [ "$(stat -c '%u:%a' "$SESSION_DIR/zwallet-public.json")" = 0:644 ] &&
     jq -e --arg sid "$SESSION_ID_JSON" '.sessionId==$sid' "$SESSION_DIR/zwallet-public.json" >/dev/null; then
    b1=true; b2=true; b3=true
    if [ -f /run/btcz-shamir-recovery ]; then r1=true; r2=true; r3=true; fi
  fi
  SHAMIR_JSON="$(jq -cn --argjson k1 "$b1" --argjson k2 "$b2" --argjson k3 "$b3" --argjson r1 "$r1" --argjson r2 "$r2" --argjson r3 "$r3" '{threshold:3,backupConfirmed:{k1:$k1,k2:$k2,k3:$k3},recoveryReceived:{k1:$r1,k2:$r2,k3:$r3}}')"
fi
RETURN_JSON=null
if [ -f "$SESSION_DIR/shamir-return-result.json" ] && [ ! -L "$SESSION_DIR/shamir-return-result.json" ] &&
   [ "$(stat -c '%u:%a' "$SESSION_DIR/shamir-return-result.json")" = 0:644 ]; then
  RETURN_JSON="$(jq -c --arg sid "$SESSION_ID_JSON" 'select(.sessionId==$sid and .zeroBalance==true and .confirmations>=2)' "$SESSION_DIR/shamir-return-result.json" 2>/dev/null || true)"
  RETURN_JSON="${RETURN_JSON:-null}"
  if [ "$RETURN_JSON" != null ]; then
    TXIDS_JSON="$(jq -c '[{txid,confirmations,amount,destination}]' <<<"$RETURN_JSON")"
  fi
fi
if ! jq -n --arg phase "$PHASE" --arg docker "$DOCKER" --arg updated "$UPDATED" \
  --arg hash "$PLAN_HASH" --arg sid "$SESSION_ID_JSON" --arg container "$CONTAINER_JSON" \
  --arg port "$SSH_PORT_JSON" --arg bind "$SSH_BIND_JSON" --arg endpoint "$SSH_ENDPOINT_JSON" \
  --arg pin "$PIN_SET_JSON" --arg k1 "$K1" --arg k2 "$K2" --arg k3 "$K3" \
  --argjson policy "$TX_POLICY_JSON" --argjson preview "$TX_PREVIEW_JSON" \
  --argjson rescan "$RESCAN_JSON" --argjson system "$SYSTEM_JSON" --argjson security "$SECURITY_JSON" \
  --argjson txids "$TXIDS_JSON" --argjson opids "$OPIDS_JSON" --argjson logs "$TERMINAL_LOG_JSON" \
  --argjson returned "$RETURN_JSON" --argjson shamir "$SHAMIR_JSON" --argjson debug "$DEBUG_FILES_JSON" --argjson retained "$DEBUG_RETAINED_JSON" '
  {phase:$phase,docker:$docker,updatedAt:$updated,planHash:$hash,sessionId:$sid,container:$container,
   sshPort:$port,sshBind:$bind,sshPublicEndpoint:$endpoint,pinSet:($pin=="true"),
   transactionPolicy:$policy,transactionPreview:$preview,rescan:$rescan,system:$system,security:$security,
   txids:$txids,opids:$opids,terminalLog:$logs,debugFiles:$debug,
   debugRetained:($retained.debugRetained==true),debugReason:($retained.debugReason//""),
   debugRetainedAt:($retained.retainedAt//""),purgeAllowed:($retained.purgeAllowed==true),
   returnVerification:$returned,shamirBackup:$shamir,keyholders:{k1:$k1,k2:$k2,k3:$k3}}
  ' > "$TMP"; then
  rm -f "$TMP"
  exit 1
fi

write_status_from_file() {
  local src="$1"
  # Do not mv over STATUS here: sticky dir + root-owned status can return EPERM.
  # STATUS is chmod 666 by init, so keyholder users can truncate/write it.
  if ! cat "$src" > "$STATUS"; then
    echo "write-status: cannot write $STATUS" >&2
    ls -ld "$SESSION_DIR" 2>/dev/null >&2 || true
    ls -l "$STATUS" "$src" 2>/dev/null >&2 || true
    return 1
  fi
  chmod 660 "$STATUS" 2>/dev/null || true
}

if [ -s "$SHUTDOWN" ] && command -v jq >/dev/null 2>&1; then
  if jq --slurp '.[0] + {shutdown: .[1]}' "$TMP" "$SHUTDOWN" > "$OUT"; then
    write_status_from_file "$OUT" || true
  else
    write_status_from_file "$TMP" || true
  fi
else
  write_status_from_file "$TMP" || true
fi

rm -f "$TMP" "$OUT" 2>/dev/null || true
