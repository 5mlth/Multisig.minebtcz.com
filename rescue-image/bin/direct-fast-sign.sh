#!/bin/bash
set -euo pipefail
SESSION_DIR="${SESSION_DIR:-/session}"
PLAN="$SESSION_DIR/plan.json"
BTCZCLI="${BTCZ_CLI:-/btcz-bin/bitcoinz-cli}"
BTCZD="${BTCZD:-/btcz-bin/bitcoinzd}"
DATADIR="${BTCZ_DATADIR:-/root/.bitcoinz}"
mkdir -p "$SESSION_DIR/logs" "$SESSION_DIR/debug" "$DATADIR"
# v206: run the local signing daemon in root default datadir.
# This keeps bitcoinz-cli default behavior aligned with bitcoinzd and avoids
# the /runtime RPC credential split that made CLI calls miss /root/.bitcoinz/bitcoinz.conf.

append_terminal_log(){
  local event="$1" msg="$2" extra="${3:-{}}" ts extra_safe
  ts="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
  if printf '%s' "$extra" | jq -e . >/dev/null 2>&1; then extra_safe="$(printf '%s' "$extra" | jq -c .)"; else extra_safe="$(jq -cn --arg raw "$extra" '{raw:$raw,warning:"extra was not valid JSON"}')"; fi
  jq -cn --arg ts "$ts" --arg event "$event" --arg msg "$msg" --argjson extra "$extra_safe" '{ts:$ts,event:$event,message:$msg,extra:$extra}' >> "$SESSION_DIR/debug/terminal.log.jsonl" 2>/dev/null || true
  printf '[%s] %s: %s\n' "$ts" "$event" "$msg" >> "$SESSION_DIR/logs/terminal.log" 2>/dev/null || true
}
discover_keyfiles(){
  # v94: SSH deposits may be stored as /inbox/k1/privkey, /inbox/k1/keys/privkey-*,
  # or /inbox/keyholder/keys/privkey-* depending on the single-keyholder mapping.
  # Read recursively, but only accept privkey filenames so state/receipt JSON is ignored.
  find "$SESSION_DIR/inbox" -maxdepth 5 -type f \( -name privkey -o -name 'privkey-*' \) 2>/dev/null | sort -u
}
count_keys(){ discover_keyfiles | wc -l | tr -d ' '; }

append_hex_history(){
  local stage="$1" message="$2" file_path="${3:-}" extra_json="${4:-{}}"
  local hist="$SESSION_DIR/debug/hex-history.jsonl"
  mkdir -p "$SESSION_DIR/debug" 2>/dev/null || true
  local payload="{}"
  if [ -n "$file_path" ] && [ -s "$file_path" ]; then
    local content
    content="$(cat "$file_path" 2>/dev/null || true)"
    if printf '%s' "$content" | jq -e . >/dev/null 2>&1; then
      payload="$(printf '%s' "$content" | jq -c .)"
    else
      payload="$(jq -cn --arg text "$content" '{text:$text}')"
    fi
  fi
  if ! printf '%s' "$extra_json" | jq -e . >/dev/null 2>&1; then extra_json='{}'; fi
  jq -cn --arg ts "$(date -u +%Y-%m-%dT%H:%M:%SZ)" --arg stage "$stage" --arg message "$message" --argjson payload "$payload" --argjson extra "$extra_json"     '{ts:$ts,stage:$stage,message:$message,payload:$payload,extra:$extra}' >> "$hist" 2>/dev/null || true
}

keep_debug_alive(){
  append_terminal_log "$1" "Container kept alive for UI diagnostics; no wallet import/rescan was used."
  /rescue/bin/write-status.sh "$1" running || true
  while true; do
    if [ -s "$SESSION_DIR/txids.json" ]; then /rescue/bin/write-status.sh completed_no_wipe running || true; fi
    sleep 10
  done
}


# v174: transparent direct signing is fully local inside the SSH jail container.
# bitcoinz-cli is only an RPC client; it must talk to an ephemeral local bitcoinzd.
# Never send keyholder private keys to the VPS/template daemon over RPC.
LOCAL_DAEMON_STARTED=0
btcz_rpc_call(){
  local method="$1"; shift
  "$BTCZCLI" -datadir="$DATADIR" "$method" "$@"
}
start_local_offline_daemon(){
  if [ ! -x "$BTCZCLI" ] || [ ! -x "$BTCZD" ]; then
    echo "bitcoinzd/bitcoinz-cli missing in rescue image. Expected $BTCZD and $BTCZCLI" > "$SESSION_DIR/logs/error.log"
    /rescue/bin/write-status.sh btcz_binaries_missing running || true
    keep_debug_alive btcz_binaries_missing
  fi
  # v176/v177: bitcoinzd can fail immediately if datadir/config/params are absent.
  # Create the local ephemeral datadir and bitcoinz.conf before write-rpc-conf and daemon start.
  mkdir -p "$DATADIR" /root/.bitcoinz /root/.bitcoinz-template /tmp/btcz-rpc /root/.zcash-params
  touch "$DATADIR/bitcoinz.conf" /root/.bitcoinz/bitcoinz.conf /root/.bitcoinz-template/bitcoinz.conf /tmp/btcz-rpc/bitcoinz.conf
  chmod 700 "$DATADIR" /root/.bitcoinz /root/.bitcoinz-template /tmp/btcz-rpc 2>/dev/null || true
  chmod 755 /root/.zcash-params 2>/dev/null || true
  chmod 600 "$DATADIR/bitcoinz.conf" /root/.bitcoinz/bitcoinz.conf /root/.bitcoinz-template/bitcoinz.conf /tmp/btcz-rpc/bitcoinz.conf 2>/dev/null || true
  # v181: README placeholders are not valid network params. bitcoinzd needs real Sapling files.
  if [ ! -s /root/.zcash-params/sapling-spend.params ] || [ ! -s /root/.zcash-params/sapling-output.params ]; then
    {
      echo "BitcoinZ/Zcash params missing in /root/.zcash-params"
      echo "Required: sapling-spend.params and sapling-output.params"
      echo "Current files:"
      find /root/.zcash-params -maxdepth 1 -type f -printf '%f %s bytes\n' 2>/dev/null | sort || true
    } > "$SESSION_DIR/logs/error.log"
    append_terminal_log "local_params_missing" "Missing real BitcoinZ network parameters; README placeholder is not enough. Run bitcoinz-fetch-params on host or cache real params."
    /rescue/bin/write-status.sh local_params_missing running || true
    keep_debug_alive local_params_missing
  fi
  # v180: The local daemon must be chain-synced enough for Overwinter rules.
  # If a template snapshot is mounted at /template, hydrate the runtime datadir
  # before starting bitcoinzd. Exclude wallet/locks/logs so no template wallet is used.
  if [ ! -d "$DATADIR/blocks" ] && [ -d /template/blocks ]; then
    append_terminal_log "local_template_copy_start" "Copying mounted synced template into local runtime datadir before bitcoinzd start."
    if command -v rsync >/dev/null 2>&1; then
      rsync -aH --numeric-ids \
        --exclude='wallet.dat' --exclude='.walletlock' --exclude='*.lock' --exclude='.lock' \
        --exclude='debug.log' --exclude='db.log' --exclude='peers.dat' \
        /template/ "$DATADIR/" >> "$SESSION_DIR/logs/template-copy.log" 2>&1 || true
    else
      (shopt -s dotglob nullglob; cp -a /template/* "$DATADIR/" 2>>"$SESSION_DIR/logs/template-copy.log" || true)
      rm -f "$DATADIR/wallet.dat" "$DATADIR/.walletlock" "$DATADIR/peers.dat" "$DATADIR/debug.log" "$DATADIR/db.log" 2>/dev/null || true
      find "$DATADIR" -name '*.lock' -delete 2>/dev/null || true
    fi
    append_terminal_log "local_template_copy_done" "Template copy finished for local runtime datadir."
  fi
  TEMPLATE_HAS_BLOCKS="false"
  [ -d /template/blocks ] && TEMPLATE_HAS_BLOCKS="true"
  append_terminal_log "local_conf_ready" "Root bitcoinz.conf and zcash params ready before local bitcoinzd start."
  BTCZ_RESCUE_MODE="t3_transparent_spendable" BTCZ_DATADIR="$DATADIR" /rescue/bin/write-rpc-conf.sh || true
  # Ensure write-rpc-conf did not leave the config path absent.
  touch "$DATADIR/bitcoinz.conf"
  chmod 600 "$DATADIR/bitcoinz.conf" 2>/dev/null || true
  rm -f "$DATADIR/wallet.dat" "$DATADIR/.walletlock" "$DATADIR/peers.dat" "$DATADIR/.lock" 2>/dev/null || true
  append_terminal_log "local_offline_daemon_start" "Starting root-datadir localhost-only bitcoinzd for rawtx/sign/decode. Private keys never leave this container."
  "$BTCZD" -daemon -datadir="$DATADIR" >> "$SESSION_DIR/logs/local-bitcoinzd.log" 2>&1 || {
    {
      echo "failed to start local bitcoinzd"
      echo "--- local-bitcoinzd.log ---"
      tail -80 "$SESSION_DIR/logs/local-bitcoinzd.log" 2>/dev/null || true
    } > "$SESSION_DIR/logs/error.log"
    /rescue/bin/write-status.sh local_daemon_failed running || true
    keep_debug_alive local_daemon_failed
  }
  LOCAL_DAEMON_STARTED=1
  trap 'if [ "$LOCAL_DAEMON_STARTED" = "1" ]; then "$BTCZCLI" -datadir="$DATADIR" stop >/dev/null 2>&1 || true; fi' EXIT
  for i in $(seq 1 120); do
    if "$BTCZCLI" -datadir="$DATADIR" getinfo >/dev/null 2>&1 || "$BTCZCLI" -datadir="$DATADIR" getblockchaininfo >/dev/null 2>&1; then
      append_terminal_log "local_offline_daemon_ready" "Ephemeral local bitcoinzd RPC is ready."
      return 0
    fi
    sleep 1
  done
  echo "local bitcoinzd RPC not ready" > "$SESSION_DIR/logs/error.log"
  /rescue/bin/write-status.sh local_daemon_not_ready running || true
  keep_debug_alive local_daemon_not_ready
}


REQUIRED_KEYS="$(jq -r '.required // 3' "$PLAN" 2>/dev/null || echo 3)"
T3_SOURCE="$(jq -r '.t3Source // empty' "$PLAN")"
RETURN_DEST="$(jq -r '.transactionPolicy.destination // .t3Return // .t3Source // empty' "$PLAN")"
DESTTYPE="$(jq -r '.transactionPolicy.destinationType // "t3"' "$PLAN")"
REDEEM="$(jq -r '.redeemScript // empty' "$PLAN")"
REQUEST_AMOUNT="$(jq -r '.feePolicy.requestedAmountBtcz // empty' "$PLAN")"
MAX_FEE="$(jq -r '.feePolicy.maxFeeBtcz // 0.001' "$PLAN")"
MIN_FEE="$(jq -r '.feePolicy.minAutoFeeBtcz // 0.0001' "$PLAN")"
UTXOS="$(jq -c '.directSpendUtxos // []' "$PLAN" 2>/dev/null || echo '[]')"
# v195: Transparent spendable rawtx must be created on the synced local
# keyholder daemon with Overwinter/Sapling active.  Use the proven BTCZ syntax:
# createrawtransaction inputs outputs 0 expiryheight.  The host receives a clean
# HTTPS template bootstrap before START so this daemon is not an empty chain.
EXPIRYHEIGHT=0

if [ -z "$T3_SOURCE" ] || [ -z "$RETURN_DEST" ] || [ -z "$REDEEM" ] || [ "$(echo "$UTXOS" | jq 'length')" -lt 1 ]; then
  echo "Direct fast path missing t3Source/destination/redeemScript/directSpendUtxos" > "$SESSION_DIR/logs/error.log"
  /rescue/bin/write-status.sh direct_fast_plan_invalid running || true
  keep_debug_alive direct_fast_plan_invalid
fi

# v174: wait for key files first, then start an ephemeral local bitcoinzd.
# createrawtransaction/signrawtransaction/decoderawtransaction all run against
# localhost only. The VPS/template daemon is used only by the controller for
# UTXO discovery and final broadcast of signed hex.
/rescue/bin/write-status.sh ready_for_keys running || true
append_terminal_log "direct_fast_ready" "Direct transparent signer ready; waiting for keyholder privkeys. Local offline daemon starts only after keys are received."

append_terminal_log "direct_fast_mode" "Transparent UTXO detected: rescue uses local offline daemon signing only; no keyholder private key is sent to template/coordinator RPC. Broadcast is delegated to the original synced RPC controller." "$(jq -cn --arg source "$T3_SOURCE" --arg dest "$RETURN_DEST" '{mode:"DIRECT_FAST_OFFLINE_SIGN",source:$source,destination:$dest,noImport:true,noRescan:true,broadcastBy:"controller_original_rpc"}')"
/rescue/bin/write-status.sh waiting_keys running || true
WAIT_TICKS=0
while true; do
  C="$(count_keys)"
  if [ "$C" -ge "$REQUIRED_KEYS" ]; then break; fi
  /rescue/bin/write-status.sh waiting_keys running || true
  WAIT_TICKS=$((WAIT_TICKS+1))
  if [ $((WAIT_TICKS % 10)) -eq 0 ]; then
    append_terminal_log "waiting_keys" "Direct fast signer waiting for key files." "$(jq -cn --arg c "$C" --arg required "$REQUIRED_KEYS" '{received:($c|tonumber),required:($required|tonumber)}')"
  fi
  sleep 3
done
/rescue/bin/write-status.sh keys_ready running || true

mapfile -t KEYFILES < <(discover_keyfiles)
printf '%s\n' "${KEYFILES[@]}" > "$SESSION_DIR/debug/keyfiles-used.txt" 2>/dev/null || true
if [ "${#KEYFILES[@]}" -lt "$REQUIRED_KEYS" ]; then
  echo "Expected $REQUIRED_KEYS private key files but found ${#KEYFILES[@]}" > "$SESSION_DIR/logs/error.log"
  find "$SESSION_DIR/inbox" -maxdepth 5 -type f -printf '%p %s bytes\n' >> "$SESSION_DIR/logs/error.log" 2>/dev/null || true
  /rescue/bin/write-status.sh keyfile_discovery_failed running || true
  keep_debug_alive keyfile_discovery_failed
fi
PRIVKEYS=()
for F in "${KEYFILES[@]}"; do
  KEY="$(awk 'NF{print; exit}' "$F" | tr -d '\r\n\t ' || true)"
  if [ -n "$KEY" ] && [ "${#KEY}" -ge 20 ]; then
    PRIVKEYS+=("$KEY")
  else
    echo "Invalid/empty privkey file: $F" >> "$SESSION_DIR/logs/error.log"
  fi
done
if [ "${#PRIVKEYS[@]}" -lt "$REQUIRED_KEYS" ]; then
  echo "Expected $REQUIRED_KEYS valid private keys but found ${#PRIVKEYS[@]}" >> "$SESSION_DIR/logs/error.log"
  /rescue/bin/write-status.sh invalid_keyfiles running || true
  keep_debug_alive invalid_keyfiles
fi

/rescue/bin/write-status.sh starting_local_offline_daemon running || true
start_local_offline_daemon

SUM="$(echo "$UTXOS" | jq -r '[.[].amount|tonumber] | add // 0')"
FEE="$(jq -r '.transactionPreview.estimatedFeeBtcz // .feePolicy.minAutoFeeBtcz // 0.0001' "$PLAN")"
REQ="${REQUEST_AMOUNT:-}"
if [ -n "$REQ" ] && awk -v r="$REQ" 'BEGIN{exit !((r+0)>0)}'; then
  DEST_AMT="$(awk -v r="$REQ" 'BEGIN{printf "%.8f", r+0}')"
  CHANGE_AMT="$(awk -v s="$SUM" -v r="$REQ" -v f="$FEE" 'BEGIN{c=(s+0)-(r+0)-(f+0); if(c<0)c=0; printf "%.8f", c}')"
else
  DEST_AMT="$(awk -v s="$SUM" -v f="$FEE" 'BEGIN{a=(s+0)-(f+0); if(a<0)a=0; printf "%.8f", a}')"
  CHANGE_AMT="0.00000000"
fi

INPUTS_JSON="$(echo "$UTXOS" | jq -c '[.[] | {txid:.txid, vout:.vout}]')"
PREVTXS_JSON="$(echo "$UTXOS" | jq -c --arg redeem "$REDEEM" '[.[] | {txid:.txid, vout:.vout, scriptPubKey:.scriptPubKey, redeemScript:$redeem, amount:(.amount|tonumber)}]')"
if [ "$RETURN_DEST" = "$T3_SOURCE" ]; then
  OUT_AMOUNT="$(awk -v s="$SUM" -v f="$FEE" 'BEGIN{a=(s+0)-(f+0); if(a<0)a=0; printf "%.8f", a}')"
  OUTPUTS_JSON="$(jq -cn --arg addr "$RETURN_DEST" --argjson amt "$OUT_AMOUNT" '{($addr):$amt}')"
else
  OUTPUTS_JSON="$(jq -cn --arg dest "$RETURN_DEST" --argjson damt "$DEST_AMT" --arg src "$T3_SOURCE" --argjson change "$CHANGE_AMT" 'if $change > 0.000001 then {($dest):$damt, ($src):$change} else {($dest):$damt} end')"
fi

/rescue/bin/write-status.sh direct_fast_creating_raw running || true
LOCAL_HEIGHT="0"
LOCAL_HEIGHT="$(btcz_rpc_call getblockcount 2>/dev/null || echo 0)"
if ! echo "$LOCAL_HEIGHT" | grep -Eq '^[0-9]+$'; then LOCAL_HEIGHT=0; fi
if [ "$LOCAL_HEIGHT" -le 0 ]; then
  echo "local synced daemon returned invalid height; cannot create Overwinter rawtx" > "$SESSION_DIR/logs/error.log"
  append_terminal_log "local_height_invalid" "Local synced daemon has no block height; Overwinter rawtx creation would be invalid." "$(jq -cn --arg height "$LOCAL_HEIGHT" '{height:($height|tonumber)}')"
  /rescue/bin/write-status.sh local_height_invalid running || true
  keep_debug_alive local_height_invalid
fi
EXPIRYHEIGHT=$((LOCAL_HEIGHT + 500))

jq -cn --arg mode "direct_fast_synced_overwinter_sign" --arg from "$T3_SOURCE" --arg to "$RETURN_DEST" --arg type "$DESTTYPE" --arg sum "$SUM" --arg fee "$FEE" --arg expiry "$EXPIRYHEIGHT" --arg height "$LOCAL_HEIGHT" --argjson inputs "$INPUTS_JSON" --argjson outputs "$OUTPUTS_JSON" '{mode:$mode,from:$from,to:$to,destinationType:$type,sourceAmount:$sum,fee:$fee,rawTxSyntax:"bitcoinz-cli createrawtransaction inputs outputs 0 expiryheight",expiryheight:($expiry|tonumber),localHeight:($height|tonumber),inputs:$inputs,outputs:$outputs,reason:"Transparent spendable UTXO: create/sign inside SSH jail on synced keyholder daemon; controller broadcasts final signed hex only."}' > "$SESSION_DIR/direct_preview.json"

append_terminal_log "createrawtransaction" "Building transparent Overwinter raw transaction locally with synced bitcoinz-cli: createrawtransaction inputs outputs 0 expiryheight. No key leaves container. Broadcast later by controller only." "$(jq -cn --argjson inputs "$INPUTS_JSON" --argjson outputs "$OUTPUTS_JSON" --arg height "$LOCAL_HEIGHT" --arg expiry "$EXPIRYHEIGHT" '{cmd:"createrawtransaction",inputs:$inputs,outputs:$outputs,syntax:"createrawtransaction inputs outputs 0 expiryheight",expiryheight:($expiry|tonumber),localHeight:($height|tonumber),rpc:"local_synced_daemon",broadcast:"controller_only"}')"
set +e
RAW_OUT="$(btcz_rpc_call createrawtransaction "$INPUTS_JSON" "$OUTPUTS_JSON" 0 "$EXPIRYHEIGHT" 2>&1)"
RAW_RC=$?
set -e
if [ "$RAW_RC" -ne 0 ] || ! printf '%s' "$RAW_OUT" | grep -Eq '^04000080[0-9a-fA-F]{20,}$'; then
  echo "$RAW_OUT" > "$SESSION_DIR/logs/createrawtransaction-error.log"
  cp -f "$SESSION_DIR/logs/createrawtransaction-error.log" "$SESSION_DIR/logs/createrawtransaction-overwinter-error.log" 2>/dev/null || true
  append_terminal_log "createrawtransaction_overwinter_failed" "Transparent Overwinter raw transaction creation failed or returned non-Overwinter hex; broadcast refused." "$(jq -cn --arg error "$RAW_OUT" --arg height "$LOCAL_HEIGHT" --arg expiry "$EXPIRYHEIGHT" '{error:$error,syntax:"createrawtransaction inputs outputs 0 expiryheight",expiryheight:($expiry|tonumber),localHeight:($height|tonumber),requiredPrefix:"04000080",fallback:"none"}')"
  /rescue/bin/write-status.sh rawtx_overwinter_failed running || true
  keep_debug_alive rawtx_overwinter_failed
fi
RAW_HEX="$RAW_OUT"
echo "$RAW_HEX" > "$SESSION_DIR/direct_raw.hex"
append_hex_history "createrawtransaction" "Unsigned raw transaction created." "$SESSION_DIR/direct_raw.hex" "$(jq -cn --arg cmd createrawtransaction '{cmd:$cmd}')"
append_terminal_log "raw_hex_created" "Raw hex created locally with bitcoinz-cli; ready for all-key signature." "$(jq -cn --arg raw "$RAW_HEX" '{rawHex:$raw,bytes:($raw|length/2)}')"

# v88: sign with all collected keys in ONE signrawtransaction call. This avoids
# partial-scriptSig ordering issues where sequential signing can leave a false stack
# even though every key is valid. BTCZ signrawtransaction will order the signatures
# against the redeemScript pubkey order when all privkeys are supplied together.
KEYS_JSON="$(printf '%s\n' "${PRIVKEYS[@]}" | awk 'NF && !seen[$0]++' | jq -R . | jq -s .)"
/rescue/bin/write-status.sh signing_all running || true
append_terminal_log "signrawtransaction_all" "Signing raw hex once with all collected redacted keys." "$(jq -cn --arg raw "$RAW_HEX" --argjson prevtxs "$PREVTXS_JSON" --argjson keyCount "$(echo "$KEYS_JSON" | jq 'length')" '{cmd:"signrawtransaction",flow:"all_keys_once_v88",rawHex:$raw,prevtxs:$prevtxs,privkeys:"<redacted-all>",keyCount:$keyCount}')"
set +e
SIGNED_JSON="$(btcz_rpc_call signrawtransaction "$RAW_HEX" "$PREVTXS_JSON" "$KEYS_JSON" 2>&1)"
SIGN_RC=$?
set -e
if [ "$SIGN_RC" -ne 0 ] || ! printf '%s' "$SIGNED_JSON" | jq -e . >/dev/null 2>&1; then
  printf '%s\n' "$SIGNED_JSON" > "$SESSION_DIR/logs/signrawtransaction-error.log"
  echo "signrawtransaction failed rc=$SIGN_RC" > "$SESSION_DIR/logs/error.log"
  /rescue/bin/write-status.sh signrawtransaction_failed running || true
  keep_debug_alive signrawtransaction_failed
fi
echo "$SIGNED_JSON" > "$SESSION_DIR/direct_signed.json"
echo "$SIGNED_JSON" > "$SESSION_DIR/direct_signed_k1.json"
echo "$SIGNED_JSON" > "$SESSION_DIR/direct_signed_k2.json"
echo "$SIGNED_JSON" > "$SESSION_DIR/direct_signed_k3.json"
append_hex_history "signrawtransaction_all" "All-key signature result saved." "$SESSION_DIR/direct_signed.json" "$(jq -cn '{flow:"all_keys_once_v88"}')"
append_terminal_log "signed_result_all" "All-key sign result saved for UI debug." "$SIGNED_JSON"
COMPLETE="$(echo "$SIGNED_JSON" | jq -r '.complete // false')"
SIGNED_HEX="$(echo "$SIGNED_JSON" | jq -r '.hex // empty')"
if [ "$COMPLETE" != "true" ] || [ -z "$SIGNED_HEX" ]; then
  echo "all-key signrawtransaction incomplete; broadcast refused" > "$SESSION_DIR/logs/error.log"
  append_terminal_log "sign_incomplete" "Broadcast refused because all-key signrawtransaction complete=false." "$SIGNED_JSON"
  keep_debug_alive sign_incomplete
fi
# v93: only shred privkey files after a complete signed hex exists.
for F in "${KEYFILES[@]}"; do
  shred -u "$F" 2>/dev/null || rm -f "$F" 2>/dev/null || true
done
unset PRIVKEYS KEY KEYS_JSON

/rescue/bin/write-status.sh direct_fast_decoding running || true
set +e
DECODED="$(btcz_rpc_call decoderawtransaction "$SIGNED_HEX" 2>&1)"
DECODE_RC=$?
set -e
if [ "$DECODE_RC" -ne 0 ] || ! printf '%s' "$DECODED" | jq -e . >/dev/null 2>&1; then
  printf '%s\n' "$DECODED" > "$SESSION_DIR/logs/decoderawtransaction-error.log"
  echo "decoderawtransaction failed rc=$DECODE_RC" > "$SESSION_DIR/logs/error.log"
  /rescue/bin/write-status.sh decoderawtransaction_failed running || true
  keep_debug_alive decoderawtransaction_failed
fi
echo "$DECODED" > "$SESSION_DIR/direct_decoded.json"
append_hex_history "decoderawtransaction" "Decoded final signed transaction." "$SESSION_DIR/direct_decoded.json"
append_terminal_log "decoded_result" "Decoded signed transaction saved for UI debug." "$DECODED"
DEST_SEEN="$(echo "$DECODED" | jq -r --arg dest "$RETURN_DEST" '[.vout[].scriptPubKey.addresses? // [] | .[] | select(. == $dest)] | length')"
if [ "${DEST_SEEN:-0}" -lt 1 ]; then
  echo "Decoded tx does not contain planned destination $RETURN_DEST; broadcast refused" > "$SESSION_DIR/logs/error.log"
  keep_debug_alive destination_check_failed
fi

echo "$SIGNED_HEX" > "$SESSION_DIR/direct_final.hex"
append_hex_history "final_hex_ready" "Final complete signed hex ready for controller broadcast." "$SESSION_DIR/direct_final.hex" "$(jq -cn --arg where controller_original_rpc '{sendrawtransactionBy:$where}')"
jq -cn --arg hex "$SIGNED_HEX" --arg sessionId "$(basename "$SESSION_DIR")" --arg createdAt "$(date -u +%Y-%m-%dT%H:%M:%SZ)" '{kind:"broadcast_request",sessionId:$sessionId,signedHex:$hex,createdAt:$createdAt,broadcastBy:"controller_original_rpc"}' > "$SESSION_DIR/broadcast_request.json"
append_terminal_log "awaiting_controller_broadcast" "Complete signed hex is ready. Controller/main Web UI will broadcast using original synced BitcoinZ RPC." "$(jq -cn --arg file "broadcast_request.json" '{cmd:"sendrawtransaction",where:"controller_original_rpc",requestFile:$file}')"
/rescue/bin/write-status.sh awaiting_broadcast running || true

while true; do
  if [ -s "$SESSION_DIR/txids.json" ]; then
    append_terminal_log "broadcast_seen" "Controller wrote txid result."
    /rescue/bin/write-status.sh completed_no_wipe running || true
    keep_debug_alive completed_no_wipe
  fi
  if [ -s "$SESSION_DIR/broadcast_error.json" ]; then
    /rescue/bin/write-status.sh broadcast_failed running || true
    keep_debug_alive broadcast_failed
  fi
  /rescue/bin/write-status.sh awaiting_broadcast running || true
  sleep 5
done
