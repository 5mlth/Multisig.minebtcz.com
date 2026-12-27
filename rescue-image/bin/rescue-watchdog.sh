#!/bin/bash
set -euo pipefail
SESSION_DIR="${SESSION_DIR:-/session}"
PLAN="$SESSION_DIR/plan.json"
BTCZCLI="/btcz-bin/bitcoinz-cli"
BTCZD="/btcz-bin/bitcoinzd"
DATADIR="${BTCZ_DATADIR:-/root/.bitcoinz}"
mkdir -p "$SESSION_DIR/logs" "$DATADIR"

discover_keyfiles(){
  if [ "$RESCUE_MODE" = coinbase_production ]; then
    local slot f
    for slot in k1 k2 k3; do
      f="/dev/shm/btcz-shamir/$slot/privkey"
      if [ -f "$f" ] && [ ! -L "$f" ]; then printf '%s\n' "$f"; fi
    done
  else
    find "$SESSION_DIR/inbox" -maxdepth 5 -type f \( -name privkey -o -name 'privkey-*' \) 2>/dev/null | sort -u
  fi
}
count_keys(){ discover_keyfiles | wc -l | tr -d ' '; }

REQUIRED_KEYS="$(jq -r '.required // 2' "$PLAN" 2>/dev/null || echo 2)"
RESCUE_MODE="$(jq -r '.rescueMode // "coinbase_production"' "$PLAN" 2>/dev/null || echo coinbase_production)"
[ "$RESCUE_MODE" = "coinbase_rescue" ] && RESCUE_MODE="coinbase_production"
[ "$RESCUE_MODE" = "t3_transparent_spendable" ] && RESCUE_MODE="t3_transparent_spendable"
# Coinbase production requires all three stream wallets to reconstruct the 3-of-3 T3
# and make z_shieldcoinbase spendable, even if the Rescue authorization quorum is 2-of-3.
[ "$RESCUE_MODE" = "coinbase_production" ] && REQUIRED_KEYS=3
SCAN_FROM="$(jq -r '.scanFromHeight // 0' "$PLAN" 2>/dev/null || echo 0)"

# v56 fast path: transparent spendable multisig signs offline in the SSH jail.
# No template copy, no wallet import, no rescan, no rescue chain sync.
DIRECT_FAST="$(jq -r 'if ((.transactionPreview.directSpendLikely // false) == true and ((.feePolicy.utxoEstimate.coinbaseCount // 0) | tonumber) == 0 and ((.directSpendUtxos // []) | length) > 0) then "1" else "0" end' "$PLAN" 2>/dev/null || echo 0)"
if [ "$DIRECT_FAST" = "1" ] && [ "$RESCUE_MODE" != coinbase_production ]; then
  echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] DIRECT_FAST=1 exec direct-fast-sign.sh" >> "$SESSION_DIR/logs/watchdog.log" 2>/dev/null || true
  /rescue/bin/write-status.sh ready_for_keys running || true
  exec /bin/bash /rescue/bin/direct-fast-sign.sh
fi


# First prepare the rescue node. SSH commands should only be shown by the UI
# once this node is RPC-ready and able to receive privkeys.
# v241: do not rsync/copy /template into /root/.bitcoinz at boot.
# The package/deploy flow is responsible for placing blockchain data; bitcoinzd
# validates it and naturally syncs missing blocks.
/rescue/bin/write-status.sh preparing_datadir running || true
mkdir -p "$DATADIR" "$DATADIR/blocks" "$DATADIR/chainstate"
# v251: wallet/private-key purge is centralized in purge-sensitive-session.sh
# before daemon boot.  Do not delete wallet.dat here on watchdog restarts,
# because an OPID retry or in-flight flow may need the live wallet.
echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] v264: watchdog will not start bitcoinzd until the streamed bootstrap is fully extracted and marked ready." >> "$SESSION_DIR/logs/watchdog.log" 2>/dev/null || true

# v264: the container starts before the host streams the bootstrap tar.  Wait here
# instead of calling ensure-bitcoinzd early and creating an empty height-0 chain.
if [ "${BTCZ_BOOTSTRAP_REQUIRED:-0}" = "1" ]; then
  /rescue/bin/write-status.sh bootstrap_extracting running || true
  BOOTSTRAP_READY=0
  for i in $(seq 1 1800); do
    if [ -s "$SESSION_DIR/.bootstrap-extracted" ] && [ -d "$DATADIR/blocks" ] && [ -d "$DATADIR/chainstate" ] && [ -s "$DATADIR/bootstrap-height.txt" ]; then
      BOOTSTRAP_READY=1
      break
    fi
    if [ "$i" -eq 1 ] || [ $((i % 30)) -eq 0 ]; then
      echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] BOOTSTRAP_WAIT marker=$SESSION_DIR/.bootstrap-extracted attempt=$i" >> "$SESSION_DIR/logs/watchdog.log" 2>/dev/null || true
    fi
    sleep 2
  done
  if [ "$BOOTSTRAP_READY" != "1" ]; then
    echo "Bootstrap extraction did not complete; refusing to start bitcoinzd." > "$SESSION_DIR/logs/error.log"
    /rescue/bin/write-status.sh bootstrap_not_ready running || true
    exit 74
  fi
  EXPECTED_BOOTSTRAP_HEIGHT="$(cat "$DATADIR/bootstrap-height.txt" 2>/dev/null | head -1 | tr -dc '0-9' || true)"
  echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] BOOTSTRAP_READY expected_height=${EXPECTED_BOOTSTRAP_HEIGHT:-0}" >> "$SESSION_DIR/logs/watchdog.log" 2>/dev/null || true
fi

if [ ! -x "$BTCZD" ] || [ ! -x "$BTCZCLI" ]; then
  echo "bitcoinzd/bitcoinz-cli missing in rescue image" > "$SESSION_DIR/logs/error.log"
  /rescue/bin/write-status.sh failed running
  exit 1
fi

# v241: generate/repair bitcoinz.conf in /root/.bitcoinz before daemon boot.
# Coinbase production uses fresh randomized localhost-only RPC credentials inside
# this ephemeral rescue Docker. Transparent spendable may use coordinator RPC.
BTCZ_RESCUE_MODE="$RESCUE_MODE" BTCZ_DATADIR="$DATADIR" /rescue/bin/write-rpc-conf.sh

# v241: daemon boot is centralized in ensure-bitcoinzd.sh and must use /btcz-bin.
trap '/btcz-bin/bitcoinz-cli stop >/dev/null 2>&1 || true' EXIT
/rescue/bin/write-status.sh host_node_starting running || true
if ! /rescue/bin/ensure-bitcoinzd.sh; then
  echo "Host rescue bitcoinzd did not become RPC-ready inside Docker. See /session/logs/bitcoinzd-ensure.log" > "$SESSION_DIR/logs/error.log"
  echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] host_node_not_running: /btcz-bin/bitcoinzd failed to become RPC-ready inside host rescue Docker; watchdog will retry." >> "$SESSION_DIR/logs/terminal.log" 2>/dev/null || true
  /rescue/bin/write-status.sh host_node_not_running running || true
  sleep 10
  exit 1
fi
: > "$SESSION_DIR/logs/error.log" 2>/dev/null || true
echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] host_node_ready: /btcz-bin/bitcoinzd is running and bitcoinz-cli getblockcount responds." >> "$SESSION_DIR/logs/terminal.log" 2>/dev/null || true
MAX_FEE="$(jq -r '.feePolicy.maxFeeBtcz // 0.02' "$PLAN")"
FEE_RATE_SAT_BYTE="$(jq -r '.feePolicy.feeRateSatByte // .transactionPreview.feeRateSatByte // 1' "$PLAN")"
MIN_FEE="$(jq -r '.feePolicy.minAutoFeeBtcz // 0' "$PLAN")"
REQUEST_AMOUNT="$(jq -r '.feePolicy.requestedAmountBtcz // empty' "$PLAN")"
if [ "$RESCUE_MODE" = "coinbase_production" ] && awk -v f="${MIN_FEE:-0}" 'BEGIN{exit !((f+0)<=0)}'; then MIN_FEE="0.0001"; fi
T3_SOURCE="$(jq -r .t3Source "$PLAN")"
T3_RETURN="$(jq -r '.t3Return // .t3Source' "$PLAN")"
RETURN_DEST="$(jq -r '.transactionPolicy.destination // .t3Return // .t3Source' "$PLAN")"
DESTTYPE="$(jq -r '.transactionPolicy.destinationType // "t3"' "$PLAN")"
REDEEM="$(jq -r .redeemScript "$PLAN")"
SAT_PER_KB="$(jq -r '.feePolicy.minRelayFeeBtczPerKb // 0.00001' "$PLAN")"
EST_TX_BYTES="$(jq -r '.feePolicy.estimatedTxBytes // 0' "$PLAN")"
# v237: never allow auto fee reserve above 2,000,000 satoshis (0.02 BTCZ).
if awk -v f="${MAX_FEE:-0}" 'BEGIN{exit !((f+0)<=0 || (f+0)>0.02)}'; then MAX_FEE="0.02"; fi

estimate_fee_from_bytes(){
  local bytes="${1:-0}"
  awk -v bytes="$bytes" -v rate="${FEE_RATE_SAT_BYTE:-1}" -v min="${MIN_FEE:-0}" -v max="${MAX_FEE:-0.001}" 'BEGIN{
    b=int(bytes+0); if (b < 1) b=1;
    r=rate+0; if (r <= 0) r=1;
    mn=min+0; mx=max+0;
    sats=int((b*r)+0.999999); if (sats < 1) sats=1;
    f=sats/100000000;
    if (mn > 0 && f < mn) f=mn;
    if (mx > 0 && f > mx) f=mx;
    printf "%.8f", f;
  }'
}

estimate_spendable_bytes_from_utxos(){
  local utxos_json="$1"
  local count outputs
  count="$(echo "$utxos_json" | jq -r '[.[] | select((.spendable // true) == true)] | length' 2>/dev/null || echo 1)"
  [ "${count:-0}" -gt 0 ] 2>/dev/null || count=1
  outputs=1
  if [ -n "${REQUEST_AMOUNT:-}" ] && [ "$RETURN_DEST" != "$T3_SOURCE" ] && awk -v r="$REQUEST_AMOUNT" 'BEGIN{exit !((r+0)>0)}'; then
    outputs=2
  fi
  # Proven BTCZ v2.2 3-of-3 P2SH Overwinter sizing: 1 input + 2 outputs = 463-464 bytes.
  # Formula deliberately uses the high side for a safe 1 sat/byte fee.
  echo $((64 + (332 * count) + (34 * outputs)))
}

calc_auto_fee(){
  estimate_fee_from_bytes "${1:-$EST_TX_BYTES}"
}
calc_return_amount(){
  local bal="$1"
  local fee="$2"
  local req="${REQUEST_AMOUNT:-}"
  awk -v b="$bal" -v f="$fee" -v r="$req" 'BEGIN{
    if (r != "" && (r+0) > 0) a=r+0; else a=(b+0)-(f+0);
    if (a < 0) a=0;
    printf "%.8f", a;
  }'
}

append_terminal_log(){
  local event="$1"
  local msg="$2"
  local extra="${3:-{}}"
  mkdir -p "$SESSION_DIR/debug" "$SESSION_DIR/logs"
  local ts extra_safe
  ts="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
  if printf '%s' "$extra" | jq -e . >/dev/null 2>&1; then
    extra_safe="$(printf '%s' "$extra" | jq -c .)"
  else
    extra_safe="$(jq -cn --arg raw "$extra" '{raw:$raw,warning:"extra was not valid JSON"}')"
  fi
  jq -cn --arg ts "$ts" --arg event "$event" --arg msg "$msg" --argjson extra "$extra_safe"     '{ts:$ts,event:$event,message:$msg,extra:$extra}' >> "$SESSION_DIR/debug/terminal.log.jsonl" 2>/dev/null || true
  printf '[%s] %s: %s
' "$ts" "$event" "$msg" >> "$SESSION_DIR/logs/terminal.log" 2>/dev/null || true
}

extract_opid(){
  # Normalize BTCZ/Zcash async RPC return values:
  # z_sendmany usually returns a plain opid string, while z_shieldcoinbase can
  # return JSON with opid/operationid depending on build/version.
  local raw="${1:-}"
  local op=""
  if printf '%s' "$raw" | jq -e . >/dev/null 2>&1; then
    op="$(printf '%s' "$raw" | jq -r '.opid // .operationid // .operationId // .result.opid // .result.operationid // .result.operationId // .[0].opid // .[0].operationid // empty' 2>/dev/null || true)"
  else
    op="$(printf '%s' "$raw" | tr -d '"' | tr -d '
' | head -n1)"
  fi
  printf '%s' "$op"
}

wait_positive_z_balance(){
  local zaddr="$1" label="${2:-z_balance}"
  local bal="0"
  for i in $(seq 1 180); do
    bal="$($BTCZCLI -datadir="$DATADIR" z_getbalance "$zaddr" 2>/dev/null || echo 0)"
    echo "$bal" > "$SESSION_DIR/${label}.txt" 2>/dev/null || true
    if awk -v b="$bal" 'BEGIN{exit !((b+0)>0)}'; then
      printf '%s' "$bal"
      return 0
    fi
    sleep 10
  done
  printf '%s' "$bal"
  return 1
}

# v237: async z-operation guard.  Every opid is recorded in opids.json and the
# next pool operation is blocked while any opid is queued/executing.
wait_opid_pool_idle(){
  /rescue/bin/wait-all-opids-idle.sh "$DATADIR" 2>/dev/null || {
    echo "Timed out waiting for z operation pool to become idle." > "$SESSION_DIR/logs/error.log"
    append_terminal_log "opid_pool_timeout" "Pending z operation remained queued/executing; next step refused."
    /rescue/bin/write-status.sh opid_pool_wait running || true
    keep_debug_alive opid_pool_timeout
  }
}
record_opid_start(){
  local opid="$1" type="$2" batch="${3:-}"
  /rescue/bin/opid-ledger.sh start "$opid" "$type" "$batch" "$DATADIR" 2>/dev/null || true
  # Coinbase batches already published their precise stage. Keep that stage
  # visible while the ledger tracks the operation; do not replace it with a
  # generic (non-batch) phase.
  if [ "$RESCUE_MODE" != coinbase_production ]; then
    /rescue/bin/write-status.sh "${type}_opid_started" running || true
  fi
}

keep_debug_alive(){
  local reason="${1:-debug_hold}"
  local phase="$reason" purge=true
  if [ -e "$SESSION_DIR/shamir-manifest.json" ] && [ ! -e "$SESSION_DIR/shamir-settled" ]; then purge=false; fi
  local msg="Container kept alive for debugging; wipe disabled until watchdog policy is finalized."

  # v127: failures that are intentionally retained for debugging must not look
  # like live rescues.  Mark them as debug_retained and persist the root reason
  # so the WebUI/SSH jail can show a purge action instead of a phantom active flow.
  case "$reason" in
    awaiting_broadcast|completed_no_wipe) phase="$reason" ;;
    *) phase="debug_retained" ;;
  esac

  mkdir -p "$SESSION_DIR/logs" 2>/dev/null || true
  jq -cn \
    --arg reason "$reason" \
    --arg phase "$phase" \
    --arg message "$msg" \
    --arg retainedAt "$(date -u +%Y-%m-%dT%H:%M:%SZ)" --argjson purge "$purge" \
    '{debugRetained:true,debugReason:$reason,phase:$phase,message:$message,retainedAt:$retainedAt,purgeAllowed:$purge}' \
    > "$SESSION_DIR/debug-retained.json" 2>/dev/null || true

  append_terminal_log "debug_retained" "$msg" "$(cat "$SESSION_DIR/debug-retained.json" 2>/dev/null || echo '{}')"
  echo "DEBUG RETAINED: $reason; session retained for UI diagnostics." >> "$SESSION_DIR/logs/warnings.log"
  /rescue/bin/write-status.sh "$phase" running || true
  while true; do sleep 3600; done
}

# Wait for RPC + wallet readiness. Do not require IBD=false; a copied template can
# report IBD while still being safely past scanFromHeight. This fixes stream_syncing stuck.
/rescue/bin/write-status.sh stream_syncing running
READY=0
for i in $(seq 1 600); do
  INFO="$($BTCZCLI -datadir="$DATADIR" getblockchaininfo 2>/dev/null || true)"
  WALLET="$($BTCZCLI -datadir="$DATADIR" getwalletinfo 2>/dev/null || true)"
  BLOCKS="$(echo "$INFO" | jq -r '.blocks // 0' 2>/dev/null || echo 0)"
  if [ -n "$INFO" ] && [ -n "$WALLET" ] && [ "${BLOCKS:-0}" -ge "${SCAN_FROM:-0}" ]; then
    READY=1
    break
  fi
  sleep 3
done
if [ "$READY" != "1" ]; then
  echo "Node not ready for import after wait. scanFrom=$SCAN_FROM" > "$SESSION_DIR/logs/error.log"
  /rescue/bin/write-status.sh failed running
  exit 1
fi

# v303: provision the backed-up Z wallet before jail authentication.
if [ "$RESCUE_MODE" = coinbase_production ]; then
  source /rescue/bin/shamir-flow.sh
  # Verification-only plans are isolated before any normal/recovery spending flow.
  if jq -e '.zwalletMode=="return"' "$PLAN" >/dev/null; then
    shamir_return_flow
    exit 78
  fi
  if jq -e '.zwalletMode=="verify"' "$PLAN" >/dev/null; then
    shamir_verify_only
    exit 78
  fi
  if [ "${BTCZ_SHAMIR_RECOVERY:-0}" = 1 ]; then shamir_recover; fi
  if [ -s "$SESSION_DIR/shamir-manifest.json" ]; then
    # A watchdog retry must never repeat an uncertain shield/send operation.
    shamir_hold shamir_restart_requires_recovery
  fi
  /rescue/bin/write-status.sh shamir_preparing running || true
  python3 "$SHAMIR" prepare-reusable || shamir_hold shamir_provision_failed
  shamir_gate_open || shamir_hold shamir_ssh_gate_failed
  /rescue/bin/write-status.sh shamir_waiting_fragments running || true
  until python3 "$SHAMIR" fragments-ready >/dev/null 2>&1; do /rescue/bin/write-status.sh shamir_waiting_fragments running || true; sleep 3; done
  /rescue/bin/write-status.sh shamir_validating_wallet running || true
  for ((n=0;n<720;n++)); do
    info="$("$BTCZCLI" -datadir="$DATADIR" getblockchaininfo 2>/dev/null || true)"
    if jq -e '(.blocks|type)=="number" and .blocks==.headers and (.verificationprogress // 0)>=0.999 and (.initialblockdownload // false)==false' <<<"$info" >/dev/null &&
      [ "$("$BTCZCLI" -datadir="$DATADIR" getconnectioncount 2>/dev/null)" -gt 0 ]; then break; fi
    sleep 10
  done
  (( n < 720 )) || shamir_hold shamir_node_not_synced
  python3 "$SHAMIR" unlock-reusable || shamir_hold shamir_import_refused

fi
# Now expose SSH commands in the UI and wait for keyholders.
/rescue/bin/write-status.sh waiting_keys running || true
while true; do
  C="$(count_keys)"
  /rescue/bin/write-status.sh waiting_keys running || true
  if [ "$C" -ge "$REQUIRED_KEYS" ]; then
    if [ "$RESCUE_MODE" != coinbase_production ] || python3 "$SHAMIR" ready >/dev/null 2>&1; then break; fi
  fi
  sleep 3
done
/rescue/bin/write-status.sh keys_ready running
printf '{"keys":%s,"required":%s,"readyAt":"%s"}\n' "$(count_keys)" "$REQUIRED_KEYS" "$(date -u +%Y-%m-%dT%H:%M:%SZ)" > "$SESSION_DIR/keys-ready.watchdog.json" 2>/dev/null || true
append_terminal_log "keys_ready" "All required BTCZ private keys are present; starting coinbase production executor." "$(jq -cn --arg keys "$(count_keys)" --arg required "$REQUIRED_KEYS" '{keys:($keys|tonumber),required:($required|tonumber)}')"

/rescue/bin/write-status.sh importing_keys running
# v239 final Coinbase production import order:
#   1) import the 3 stream privkeys with rescan=false
#   2) import the source T3 address with rescan=false, so wallet indexes the address
#   3) decodescript redeemScript and extract pubkeys in exact redeem order
#   4) addmultisigaddress 3 [pubkeys] and verify rebuilt T3 == source T3
#   5) import redeemScript with rescan=true as the only full rescan
#   6) validate T3 ismine=true, then listunspent before z_shieldcoinbase
if [ "$RESCUE_MODE" = coinbase_production ]; then
  python3 "$SHAMIR" ready || shamir_hold shamir_pending_keys_refused
fi
mapfile -t KEYFILES < <(discover_keyfiles)
COUNT="${#KEYFILES[@]}"
PRIVKEYS=()
IDX=0
for F in "${KEYFILES[@]}"; do
  [ -f "$F" ] || continue
  IDX=$((IDX+1))
  KEY="$(cat "$F")"
  PRIVKEYS+=("$KEY")
  "$BTCZCLI" -datadir="$DATADIR" importprivkey "$KEY" "" false
  shred -u "$F" 2>/dev/null || rm -f "$F"
done
if [ "$COUNT" -lt "$REQUIRED_KEYS" ]; then
  echo "Not enough privkeys imported. count=$COUNT required=$REQUIRED_KEYS" > "$SESSION_DIR/logs/error.log"
  append_terminal_log "privkey_import_count_failed" "Not enough keyholder privkeys were imported." "$(jq -cn --arg count "$COUNT" --arg required "$REQUIRED_KEYS" '{count:($count|tonumber),required:($required|tonumber)}')"
  keep_debug_alive privkey_import_count_failed
fi
# Import the source T3 before the full rescan. Without this, the wallet can own
# the multisig script but still have txcount=0/listunspent=[] for historical coinbases.
"$BTCZCLI" -datadir="$DATADIR" importaddress "$T3_SOURCE" "" false || true

if [ "$RESCUE_MODE" = "coinbase_production" ]; then
  /rescue/bin/write-status.sh redeem_validating running || true
  DECODED_REDEEM="$($BTCZCLI -datadir="$DATADIR" decodescript "$REDEEM")"
  echo "$DECODED_REDEEM" > "$SESSION_DIR/redeem_decoded.json"
  REQ_SIGS="$(echo "$DECODED_REDEEM" | jq -r '.reqSigs // empty')"
  P2SH="$(echo "$DECODED_REDEEM" | jq -r '.p2sh // .address // empty')"
  ADDRS_JSON="$(echo "$DECODED_REDEEM" | jq -c '.addresses // []')"
  PUBKEYS_JSON="$(echo "$DECODED_REDEEM" | jq -rc '.asm // "" | split(" ") | map(select(test("^(02|03|04)[0-9a-fA-F]+$")))')"
  TOTAL_KEYS="$(echo "$PUBKEYS_JSON" | jq -r 'length')"
  if [ -z "$REQ_SIGS" ] || [ "$TOTAL_KEYS" -lt 1 ] || [ "$P2SH" != "$T3_SOURCE" ]; then
    echo "Redeem validation failed: reqSigs=$REQ_SIGS totalKeys=$TOTAL_KEYS p2sh=$P2SH expected=$T3_SOURCE" > "$SESSION_DIR/logs/error.log"
    append_terminal_log "redeem_validation_failed" "Original redeemScript does not decode to expected stream T3." "$(jq -cn --arg expected "$T3_SOURCE" --arg p2sh "$P2SH" --arg req "$REQ_SIGS" --arg total "$TOTAL_KEYS" '{expected:$expected,p2sh:$p2sh,reqSigs:$req,totalKeys:$total}')"
    keep_debug_alive redeem_validation_failed
  fi

  # Re-add the original multisig using pubkeys from the official redeemScript, not T1 addresses.
  # BTCZ addmultisigaddress cannot recover full pubkeys from bare t1 addresses.
  ADDR_RESULT="$($BTCZCLI -datadir="$DATADIR" addmultisigaddress "$REQ_SIGS" "$PUBKEYS_JSON" 2>&1 || true)"
  echo "$ADDR_RESULT" > "$SESSION_DIR/addmultisigaddress.raw.txt"
  if ! printf '%s' "$ADDR_RESULT" | grep -q "$T3_SOURCE"; then
    echo "addmultisigaddress did not recreate expected T3. result=$ADDR_RESULT expected=$T3_SOURCE" > "$SESSION_DIR/logs/error.log"
    append_terminal_log "addmultisigaddress_mismatch" "addmultisigaddress did not recreate the official T3." "$(jq -cn --arg expected "$T3_SOURCE" --arg result "$ADDR_RESULT" '{expected:$expected,result:$result}')"
    keep_debug_alive addmultisigaddress_mismatch
  fi

  /rescue/bin/write-status.sh rescanning running
  /rescue/bin/rescan-monitor.sh "$SCAN_FROM" >/dev/null 2>&1 & MONPID="$!"
  # Import redeemScript as P2SH script and trigger the one wallet rescan only
  # after privkeys + source T3 + addmultisigaddress are present.
  "$BTCZCLI" -datadir="$DATADIR" importaddress "$REDEEM" "" true true 2>/dev/null || "$BTCZCLI" -datadir="$DATADIR" importaddress "$REDEEM" "" true || true
  rm -f "$SESSION_DIR/rescan.active" 2>/dev/null || true
  wait "$MONPID" 2>/dev/null || true
  /rescue/bin/write-status.sh coinbase_wallets_rebuilt running || true
  append_terminal_log "coinbase_wallets_rebuilt" "Privkeys, source T3, redeemScript rescan and addmultisigaddress completed."

  T3_VALIDATE="$($BTCZCLI -datadir="$DATADIR" validateaddress "$T3_SOURCE" 2>/dev/null || echo '{}')"
  echo "$T3_VALIDATE" > "$SESSION_DIR/t3_source_validate_after_addmultisig.json"
  T3_ISMINE="$(echo "$T3_VALIDATE" | jq -r '.ismine // false' 2>/dev/null || echo false)"
  T3_ISWATCH="$(echo "$T3_VALIDATE" | jq -r '.iswatchonly // false' 2>/dev/null || echo false)"
  T3_SIGS="$(echo "$T3_VALIDATE" | jq -r '.sigsrequired // empty' 2>/dev/null || true)"
  if [ "$T3_ISMINE" != "true" ]; then
    echo "T3 source is not spendable after addmultisigaddress. ismine=$T3_ISMINE iswatchonly=$T3_ISWATCH" > "$SESSION_DIR/logs/error.log"
    append_terminal_log "t3_not_spendable_after_addmultisig" "Stream T3 remained watch-only after privkeys + redeemScript + addmultisigaddress." "$(jq -cn --argjson validate "$T3_VALIDATE" '{validateaddress:$validate}')"
    keep_debug_alive t3_not_spendable_after_addmultisig
  fi

  VERIFY_JSON="[]"
  MATCH_COUNT=0
  while IFS= read -r addr; do
    [ -n "$addr" ] || continue
    VADDR="$($BTCZCLI -datadir="$DATADIR" validateaddress "$addr" 2>/dev/null || echo '{}')"
    ISMINE="$(echo "$VADDR" | jq -r '.ismine // false' 2>/dev/null || echo false)"
    [ "$ISMINE" = "true" ] && MATCH_COUNT=$((MATCH_COUNT+1))
    VERIFY_JSON="$(jq -cn --argjson arr "$VERIFY_JSON" --arg addr "$addr" --argjson info "$VADDR" '$arr + [{address:$addr, ismine:($info.ismine // false), iswatchonly:($info.iswatchonly // false)}]')"
  done < <(echo "$ADDRS_JSON" | jq -r '.[]')
  echo "$VERIFY_JSON" > "$SESSION_DIR/imported_wallet_verify.json"
  if [ "$MATCH_COUNT" -lt "$TOTAL_KEYS" ]; then
    echo "Imported privkeys do not match all redeemScript addresses. match=$MATCH_COUNT/$TOTAL_KEYS" > "$SESSION_DIR/logs/error.log"
    append_terminal_log "wallet_match_failed" "Imported keyholder wallets do not match the original redeemScript addresses." "$(jq -cn --arg match "$MATCH_COUNT" --arg total "$TOTAL_KEYS" --argjson verify "$VERIFY_JSON" '{match:($match|tonumber),total:($total|tonumber),verify:$verify}')"
    keep_debug_alive wallet_match_failed
  fi
  jq -cn --arg req "$REQ_SIGS" --arg total "$TOTAL_KEYS" --arg p2sh "$P2SH" --argjson addresses "$ADDRS_JSON" --argjson pubkeys "$PUBKEYS_JSON" --argjson verify "$VERIFY_JSON" '{reqSigs:($req|tonumber),totalKeys:($total|tonumber),p2sh:$p2sh,addresses:$addresses,pubkeys:$pubkeys,walletMatch:$verify}' > "$SESSION_DIR/redeem_validation.json"
  /rescue/bin/write-status.sh redeem_validation_ok running || true
  append_terminal_log "redeem_validation_ok" "Original redeemScript, quorum and imported wallets validated." "$(cat "$SESSION_DIR/redeem_validation.json")"

  PLAN_BATCHES="$(jq -c '.coinbasePlan.batches // []' "$PLAN" 2>/dev/null || echo '[]')"
  BATCH_COUNT="$(echo "$PLAN_BATCHES" | jq -r 'length')"
  if [ "$BATCH_COUNT" -lt 1 ]; then
    # v237 fallback: now that addmultisigaddress makes the T3 spendable, the host
    # can derive a safe z_shieldcoinbase limit from visible coinbase UTXOs and the
    # requested send amount.  Batches are split under the 2 MB transaction limit.
    HOST_UTXOS="$($BTCZCLI -datadir="$DATADIR" listunspent 0 9999999 "[\"$T3_SOURCE\"]" 2>/dev/null || echo '[]')"
    echo "$HOST_UTXOS" > "$SESSION_DIR/coinbase_host_utxos_after_addmultisig.json"
    PLAN_BATCHES="$(echo "$HOST_UTXOS" | jq -c --arg req "${REQUEST_AMOUNT:-}" --arg fee "${MIN_FEE:-0.0001}" '
      def n: tonumber? // 0;
      def estbytes($cnt): (1800 + ($cnt * 2200));
      def maxbytes: 2000000;
      [ .[] | select((.coinbase // false) == true) | {amount:(.amount|n), txid, vout, height:(.height // 0)} ] as $u
      | ($u | sort_by(.height, .txid, .vout)) as $utxos
      | (($req|n) + ($fee|n)) as $need
      | reduce $utxos[] as $x ({sum:0, needed:[], done:false};
          if .done then . else
            .sum += ($x.amount|n) | .needed += [$x] | if .sum >= $need and $need > 0 then .done=true else . end
          end)
      | (if ($need <= 0) then {needed:$utxos} else . end).needed as $needed
      | reduce $needed[] as $x ({batches:[], cur:[], curBytes:1800};
          if ((.cur|length) > 0 and estbytes((.cur|length)+1) > maxbytes) then
            .batches += [{batchId:("batch-" + ((.batches|length)+1|tostring)), limit:(.cur|length), inputCount:(.cur|length), estimatedBytes:estbytes(.cur|length), maxBytes:maxbytes, utxos:.cur}]
            | .cur=[$x] | .curBytes=estbytes(1)
          else
            .cur += [$x] | .curBytes=estbytes(.cur|length)
          end)
      | if (.cur|length)>0 then .batches += [{batchId:("batch-" + ((.batches|length)+1|tostring)), limit:(.cur|length), inputCount:(.cur|length), estimatedBytes:estbytes(.cur|length), maxBytes:maxbytes, utxos:.cur}] else . end
      | .batches
    ' 2>/dev/null || echo '[]')"
    echo "$PLAN_BATCHES" > "$SESSION_DIR/coinbase_batches_host_calculated.json"
    BATCH_COUNT="$(echo "$PLAN_BATCHES" | jq -r 'length')"
  fi
  if [ "$BATCH_COUNT" -lt 1 ]; then
    echo "No coinbase batches available after addmultisigaddress/listunspent." > "$SESSION_DIR/logs/error.log"
    append_terminal_log "coinbase_plan_missing" "No coinbase batches found after host wallet rebuild." "{}"
    keep_debug_alive coinbase_plan_missing
  fi
  /rescue/bin/write-status.sh rescue_plan_loaded running || true
  append_terminal_log "rescue_plan_loaded" "Coinbase production batches loaded/calculated with 2 MB split guard." "$(jq -cn --argjson batches "$PLAN_BATCHES" '{plannedBatches:($batches|length),maxTxBytes:2000000,batches:$batches}')"

  BIDX=0
  echo "$PLAN_BATCHES" | jq -c '.[]' | while read -r BATCH; do
    BIDX=$((BIDX+1))
    LIMIT="$(echo "$BATCH" | jq -r '.limit // .inputCount // 1')"
    BID="$(echo "$BATCH" | jq -r '.batchId // ("batch-" + (.batchIndex|tostring))')"
    [ "$LIMIT" -gt 0 ] 2>/dev/null || LIMIT=1
    Z_TEMP="$(jq -er '.zAddress' "$SESSION_DIR/shamir-manifest.json")"
    [ ! -e "$SESSION_DIR/shamir-shield-${BIDX}.intent" ] || shamir_hold shamir_shield_needs_reconciliation
    shamir_marker "shamir-shield-${BIDX}.intent"
    echo "$Z_TEMP" > "$SESSION_DIR/z_temp_batch_${BIDX}.txt"
    /rescue/bin/write-status.sh "shielding_batch_${BIDX}" running || true
    wait_opid_pool_idle
    append_terminal_log "z_shieldcoinbase_start" "Starting planned coinbase batch shield." "$(jq -cn --arg batch "$BID" --argjson index "$BIDX" --arg source "$T3_SOURCE" --arg ztemp "$Z_TEMP" --arg fee "$MIN_FEE" --argjson limit "$LIMIT" '{batchId:$batch,batchIndex:$index,cmd:"z_shieldcoinbase",source:$source,ztemp:$ztemp,fee:$fee,limit:$limit}')"
    SHIELD_RAW="$($BTCZCLI -datadir="$DATADIR" z_shieldcoinbase "$T3_SOURCE" "$Z_TEMP" "$MIN_FEE" "$LIMIT")"
    echo "$SHIELD_RAW" > "$SESSION_DIR/shield_batch_${BIDX}_opid.raw.json"
    OPID="$(extract_opid "$SHIELD_RAW")"
    if [ -z "$OPID" ]; then
      echo "Unable to parse z_shieldcoinbase opid for $BID: $SHIELD_RAW" > "$SESSION_DIR/logs/error.log"
      append_terminal_log "z_shieldcoinbase_opid_parse_failed" "Unable to parse opid from z_shieldcoinbase." "$(jq -cn --arg batch "$BID" --arg raw "$SHIELD_RAW" '{batchId:$batch,raw:$raw}')"
      keep_debug_alive z_shieldcoinbase_opid_parse_failed
    fi
    echo "$OPID" > "$SESSION_DIR/shield_batch_${BIDX}_opid.txt"
    record_opid_start "$OPID" "z_shieldcoinbase" "$BID"
    /rescue/bin/wait-opid.sh "$OPID" "$DATADIR"
    SHIELD_TX="$(shamir_op_tx "$OPID")" || shamir_hold shamir_shield_needs_reconciliation
    shamir_marker "shamir-shield-${BIDX}.txid" "$SHIELD_TX"

    /rescue/bin/write-status.sh "returning_batch_${BIDX}" running || true
    BAL="$(wait_positive_z_balance "$Z_TEMP" "z_after_shield_batch_${BIDX}_balance" || true)"
    if [ "$(awk -v b="$BAL" 'BEGIN{print (b>0)?1:0}')" != "1" ]; then
      echo "No positive z balance after shield batch $BID. z=$Z_TEMP balance=$BAL" > "$SESSION_DIR/logs/error.log"
      append_terminal_log "z_balance_zero_after_shield" "Shield batch completed but z-temp balance is not positive." "$(jq -cn --arg batch "$BID" --arg z "$Z_TEMP" --arg bal "$BAL" '{batchId:$batch,zTemp:$z,balance:$bal}')"
      keep_debug_alive z_balance_zero_after_shield
    fi
    RETURN_BYTES="$(jq -r '.feePolicy.estimatedReturnBytes // 2500' "$PLAN" 2>/dev/null || echo 2500)"
    AUTO_FEE="$(calc_auto_fee "$RETURN_BYTES")"
    AMOUNT="$(calc_return_amount "$BAL" "$AUTO_FEE")"
    RETURN_SEND_JSON="$(jq -cn --arg addr "$RETURN_DEST" --arg amount "$AMOUNT" '[{address:$addr,amount:($amount|tonumber)}]')"
    wait_opid_pool_idle
    append_terminal_log "z_sendmany_return_start" "Returning planned batch funds to original T3." "$(jq -cn --arg batch "$BID" --arg z "$Z_TEMP" --arg dest "$RETURN_DEST" --arg amount "$AMOUNT" --arg fee "$AUTO_FEE" '{batchId:$batch,cmd:"z_sendmany",from:$z,to:$dest,amount:$amount,fee:$fee,minconf:1}')"
    shamir_marker "shamir-return-${BIDX}.intent"
    SEND_RAW="$($BTCZCLI -datadir="$DATADIR" z_sendmany "$Z_TEMP" "$RETURN_SEND_JSON" 1 "$AUTO_FEE")"
    echo "$SEND_RAW" > "$SESSION_DIR/return_batch_${BIDX}_opid.raw.json"
    SENDOP="$(extract_opid "$SEND_RAW")"
    if [ -z "$SENDOP" ]; then
      echo "Unable to parse z_sendmany return opid for $BID: $SEND_RAW" > "$SESSION_DIR/logs/error.log"
      append_terminal_log "z_sendmany_return_opid_parse_failed" "Unable to parse opid from return z_sendmany." "$(jq -cn --arg batch "$BID" --arg raw "$SEND_RAW" '{batchId:$batch,raw:$raw}')"
      keep_debug_alive z_sendmany_return_opid_parse_failed
    fi
    echo "$SENDOP" > "$SESSION_DIR/return_batch_${BIDX}_opid.txt"
    record_opid_start "$SENDOP" "z_sendmany_return" "$BID"
    /rescue/bin/wait-opid.sh "$SENDOP" "$DATADIR"
    RETURN_TX="$(shamir_op_tx "$SENDOP")" || shamir_hold shamir_return_needs_reconciliation
    shamir_marker "shamir-return-${BIDX}.txid" "$RETURN_TX"
    /rescue/bin/write-status.sh "confirming_return_batch_${BIDX}" running || true
    shamir_wait_tx "$RETURN_TX" || shamir_hold shamir_return_needs_reconciliation
    FINAL_BAL="$($BTCZCLI -datadir="$DATADIR" z_getbalance "$Z_TEMP" 0)"
    echo "$FINAL_BAL" > "$SESSION_DIR/z_final_balance_batch_${BIDX}.txt"
    if [ "$FINAL_BAL" != "0.00000000" ] && [ "$FINAL_BAL" != "0" ]; then
      echo "Z_TEMP still has balance after batch $BID: $FINAL_BAL. Wipe refused." > "$SESSION_DIR/logs/error.log"
      /rescue/bin/write-status.sh wipe_refused running
      keep_debug_alive z_temp_balance_not_zero
    fi
    append_terminal_log "coinbase_batch_complete" "Planned coinbase batch shielded and returned to original T3." "$(jq -cn --arg batch "$BID" --argjson index "$BIDX" --arg shield "$OPID" --arg ret "$SENDOP" '{batchId:$batch,batchIndex:$index,shieldOpid:$shield,returnOpid:$ret}')"
  done

  wait_opid_pool_idle
  /rescue/bin/write-status.sh verifying running || true
  jq -cn --arg completedAt "$(date -u +%Y-%m-%dT%H:%M:%SZ)" --arg mode "coinbase_production" '{mode:$mode,completedAt:$completedAt,temporaryZwalletBalance:"0"}' > "$SESSION_DIR/coinbase_production_complete.json"
  shamir_marker shamir-settled
  append_terminal_log "coinbase_production_complete" "All planned coinbase batches completed and returned to original T3."
  /rescue/bin/write-status.sh completed_no_wipe running
  keep_debug_alive completed_no_wipe
fi

# Classify UTXOs after rescan. If coins are already spendable, skip z-temp entirely.
UTXOS="$($BTCZCLI -datadir="$DATADIR" listunspent 1 9999999 "[\"$T3_SOURCE\"]" 2>/dev/null || echo '[]')"
SPENDABLE_COUNT="$(echo "$UTXOS" | jq '[.[] | select((.spendable // true) == true)] | length' 2>/dev/null || echo 0)"
COINBASE_COUNT="$(echo "$UTXOS" | jq '[.[] | select(.coinbase == true)] | length' 2>/dev/null || echo 0)"
SUM="$(echo "$UTXOS" | jq -r '[.[].amount] | add // 0' 2>/dev/null || echo 0)"
DIRECT_BYTES="$(estimate_spendable_bytes_from_utxos "$UTXOS")"
DIRECT_FEE="$(calc_auto_fee "$DIRECT_BYTES")"
DIRECT_AMOUNT="$(calc_return_amount "$SUM" "$DIRECT_FEE")"
cat > "$SESSION_DIR/utxo_classification.json" <<JSON
{
  "spendableCount": $SPENDABLE_COUNT,
  "coinbaseCount": $COINBASE_COUNT,
  "sourceAmount": "$SUM",
  "directEstimatedBytes": $DIRECT_BYTES,
  "directEstimatedFeeBtcz": "$DIRECT_FEE",
  "directReturnAmountBtcz": "$DIRECT_AMOUNT",
  "directDestination": "$RETURN_DEST",
  "directDestinationType": "$DESTTYPE"
}
JSON

if [ "${SPENDABLE_COUNT:-0}" -gt 0 ] && [ "${COINBASE_COUNT:-0}" -eq 0 ]; then
  /rescue/bin/write-status.sh direct_t3_spend running

  # v50: true autonomous transparent multisig raw-hex flow.
  # Build inputs and prevtx metadata from detected spendable UTXOs. The wallet already
  # has the privkeys + redeemScript imported, so signrawtransaction can sign the P2SH
  # multisig scriptSig automatically. Never broadcast unless complete=true.
  INPUTS_JSON="$(echo "$UTXOS" | jq -c '[.[] | select((.spendable // true) == true) | {txid:.txid, vout:.vout}]')"
  PREVTXS_JSON="$(echo "$UTXOS" | jq -c --arg redeem "$REDEEM" '[.[] | select((.spendable // true) == true) | {txid:.txid, vout:.vout, scriptPubKey:.scriptPubKey, redeemScript:$redeem, amount:(.amount|tonumber)}]')"
  # v78: BTCZ/Zcash-family transparent raw tx MUST be Overwinter v4.
  # Proven syntax from the first successful t3 spend: createrawtransaction inputs outputs 0 expiryheight.
  EXPIRYHEIGHT="$(jq -r '.transactionPreview.expiryheight // .expiryheight // 0' "$PLAN" 2>/dev/null || echo 0)"
  if ! echo "$EXPIRYHEIGHT" | grep -Eq '^[0-9]+$'; then EXPIRYHEIGHT=0; fi
  if [ "${EXPIRYHEIGHT:-0}" -le 0 ]; then
    HIGHEST_UTXO_HEIGHT="$(echo "$UTXOS" | jq -r '[.[].height // 0] | max // 0' 2>/dev/null || echo 0)"
    if echo "$HIGHEST_UTXO_HEIGHT" | grep -Eq '^[0-9]+$' && [ "$HIGHEST_UTXO_HEIGHT" -gt 0 ]; then
      EXPIRYHEIGHT=$((HIGHEST_UTXO_HEIGHT + 20000))
    else
      EXPIRYHEIGHT=0
    fi
  fi

  # Outputs policy:
  # - if requested amount is set and destination != source, send requested to destination
  #   and return change to source.
  # - otherwise return all minus fee to destination/source.
  REQ_NUM="${REQUEST_AMOUNT:-}"
  DEST_AMT="$DIRECT_AMOUNT"
  CHANGE_AMT="0.00000000"
  if [ -n "$REQ_NUM" ] && awk -v r="$REQ_NUM" 'BEGIN{exit !((r+0)>0)}'; then
    DEST_AMT="$(awk -v r="$REQ_NUM" 'BEGIN{printf "%.8f", r+0}')"
    CHANGE_AMT="$(awk -v s="$SUM" -v r="$REQ_NUM" -v f="$DIRECT_FEE" 'BEGIN{c=(s+0)-(r+0)-(f+0); if(c<0)c=0; printf "%.8f", c}')"
  fi

  if [ "$RETURN_DEST" = "$T3_SOURCE" ]; then
    # Same address: combine destination + change into one output to avoid useless duplicate outputs.
    OUT_AMOUNT="$(awk -v s="$SUM" -v f="$DIRECT_FEE" 'BEGIN{a=(s+0)-(f+0); if(a<0)a=0; printf "%.8f", a}')"
    OUTPUTS_JSON="$(jq -cn --arg addr "$RETURN_DEST" --argjson amt "$OUT_AMOUNT" '{($addr):$amt}')"
  else
    OUTPUTS_JSON="$(jq -cn --arg dest "$RETURN_DEST" --argjson damt "$DEST_AMT" --arg src "$T3_SOURCE" --argjson change "$CHANGE_AMT" 'if $change > 0.000001 then {($dest):$damt, ($src):$change} else {($dest):$damt} end')"
  fi

  cat > "$SESSION_DIR/direct_preview.json" <<JSON
{
  "mode": "direct_spendable_t3_rawhex",
  "from": "$T3_SOURCE",
  "to": "$RETURN_DEST",
  "destinationType": "$DESTTYPE",
  "sourceAmount": "$SUM",
  "requestedAmount": "${REQUEST_AMOUNT:-ALL_MINUS_FEE}",
  "destinationAmount": "$DEST_AMT",
  "changeAmount": "$CHANGE_AMT",
  "estimatedBytes": $DIRECT_BYTES,
  "autoFeeReserve": "$DIRECT_FEE",
  "expiryheight": $EXPIRYHEIGHT,
  "rawTxSyntax": "createrawtransaction inputs outputs 0 expiryheight",
  "inputs": $INPUTS_JSON,
  "outputs": $OUTPUTS_JSON,
  "reason": "All detected UTXOs are spendable. z-temp wallet and z_shieldcoinbase are skipped."
}
JSON

  if [ "$(awk -v a="$DIRECT_AMOUNT" 'BEGIN{print (a>0)?1:0}')" != "1" ]; then
    echo "No positive direct spend amount after fee. sum=$SUM fee=$DIRECT_FEE" > "$SESSION_DIR/logs/error.log"
    /rescue/bin/write-status.sh failed running
    exit 1
  fi

  append_terminal_log "createrawtransaction" "Building BTCZ Overwinter v4 raw transaction using synced host RPC: createrawtransaction inputs outputs 0 expiryheight. No legacy fallback allowed." "$(jq -cn --argjson inputs "$INPUTS_JSON" --argjson outputs "$OUTPUTS_JSON" --argjson expiry "$EXPIRYHEIGHT" '{cmd:"createrawtransaction",inputs:$inputs,outputs:$outputs,locktime:0,expiryheight:$expiry,syntax:"createrawtransaction inputs outputs 0 expiryheight",rpc:"synced_host"}')"
  RPC_ARGS=("-rpcconnect=${BTCZ_RPC_HOST:-172.17.0.1}" "-rpcport=${BTCZ_RPC_PORT:-1979}")
  if [ -n "${BTCZ_RPC_USER:-}" ]; then RPC_ARGS+=("-rpcuser=${BTCZ_RPC_USER}"); fi
  if [ -n "${BTCZ_RPC_PASSWORD:-}" ]; then RPC_ARGS+=("-rpcpassword=${BTCZ_RPC_PASSWORD}"); fi
  set +e
RAW_OUT="$($BTCZCLI "${RPC_ARGS[@]}" createrawtransaction "$INPUTS_JSON" "$OUTPUTS_JSON" 0 "$EXPIRYHEIGHT" 2>&1)"
RAW_RC=$?
set -e
if [ "$RAW_RC" -ne 0 ] || ! printf '%s' "$RAW_OUT" | grep -Eq '^04000080'; then
  echo "$RAW_OUT" > "$SESSION_DIR/logs/createrawtransaction-overwinter-error.log"
  append_terminal_log "createrawtransaction_overwinter_failed" "Overwinter raw transaction creation failed or returned non-overwinter hex; broadcast refused." "$(jq -cn --arg error "$RAW_OUT" --arg expiry "$EXPIRYHEIGHT" '{error:$error,expiryheight:$expiry,requiredPrefix:"04000080",fallback:"none"}')"
  /rescue/bin/write-status.sh rawtx_overwinter_failed running || true
  keep_debug_alive rawtx_overwinter_failed
fi
RAW_HEX="$RAW_OUT"
  echo "$RAW_HEX" > "$SESSION_DIR/direct_raw.hex"
  append_terminal_log "raw_hex_created" "Raw hex created and saved for UI debug." "$(jq -cn --arg raw "$RAW_HEX" '{rawHex:$raw,bytes:($raw|length/2)}')"

  append_terminal_log "signrawtransaction_all" "Signing transparent multisig raw hex once with all collected keys (v88)." "$(jq -cn --arg raw "$RAW_HEX" --argjson prevtxs "$PREVTXS_JSON" --argjson keyCount "$(printf '%s\n' "${PRIVKEYS[@]}" | awk 'NF && !seen[$0]++' | wc -l | tr -d ' ')" '{cmd:"signrawtransaction",flow:"all_keys_once_v88",rawHex:$raw,prevtxs:$prevtxs,privkeys:"<redacted-all>",keyCount:$keyCount}')"
  KEYS_JSON="$(printf '%s\n' "${PRIVKEYS[@]}" | awk 'NF && !seen[$0]++' | jq -R . | jq -s .)"
  /rescue/bin/write-status.sh signing_all running || true
  SIGNED_JSON="$($BTCZCLI -datadir="$DATADIR" signrawtransaction "$RAW_HEX" "$PREVTXS_JSON" "$KEYS_JSON")"
  echo "$SIGNED_JSON" > "$SESSION_DIR/direct_signed.json"
  echo "$SIGNED_JSON" > "$SESSION_DIR/direct_signed_k1.json"
  echo "$SIGNED_JSON" > "$SESSION_DIR/direct_signed_k2.json"
  echo "$SIGNED_JSON" > "$SESSION_DIR/direct_signed_k3.json"
  append_terminal_log "signed_result_all" "All-key sign result saved for UI debug." "$SIGNED_JSON"
  COMPLETE="$(echo "$SIGNED_JSON" | jq -r '.complete // false')"
  SIGNED_HEX="$(echo "$SIGNED_JSON" | jq -r '.hex // empty')"
  if [ "$COMPLETE" != "true" ] || [ -z "$SIGNED_HEX" ]; then
    echo "all-key signrawtransaction incomplete after ${#PRIVKEYS[@]} submitted key(s); broadcast refused" > "$SESSION_DIR/logs/error.log"
    append_terminal_log "sign_incomplete" "Broadcast refused because all-key signrawtransaction complete=false." "$SIGNED_JSON"
    keep_debug_alive sign_incomplete
  fi

  append_terminal_log "decoderawtransaction" "Decoding signed hex before broadcast." "$(jq -cn --arg hex "$SIGNED_HEX" '{cmd:"decoderawtransaction",signedHex:$hex}')"
  DECODED="$($BTCZCLI -datadir="$DATADIR" decoderawtransaction "$SIGNED_HEX")"
  echo "$DECODED" > "$SESSION_DIR/direct_decoded.json"
  append_terminal_log "decoded_result" "Decoded signed transaction saved for UI debug." "$DECODED"

  # Safety check: destination must be present in decoded outputs. Fee cap is enforced by construction.
  DEST_SEEN="$(echo "$DECODED" | jq -r --arg dest "$RETURN_DEST" '[.vout[].scriptPubKey.addresses? // [] | .[] | select(. == $dest)] | length')"
  if [ "${DEST_SEEN:-0}" -lt 1 ]; then
    echo "Decoded tx does not contain planned destination $RETURN_DEST; broadcast refused" > "$SESSION_DIR/logs/error.log"
    append_terminal_log "destination_check_failed" "Decoded tx does not contain planned destination; broadcast refused." "$(jq -cn --arg dest "$RETURN_DEST" --argjson decoded "$DECODED" '{destination:$dest,decoded:$decoded}')"
    keep_debug_alive destination_check_failed
  fi

  # v60: the rescue jail signs offline only. It must NOT broadcast through its
  # local daemon/wallet because that daemon may have no bitcoinz.conf or may not be
  # the trusted synced RPC. The controller reads this request and broadcasts with
  # the original synced BitcoinZ RPC, then persists txids.json for the Web UI.
  echo "$SIGNED_HEX" > "$SESSION_DIR/direct_final.hex"
  append_terminal_log "broadcast_request" "Final signed hex is complete. Broadcast requested from controller via original synced RPC." "$(jq -cn --arg hex "$SIGNED_HEX" '{cmd:"sendrawtransaction",signedHex:$hex,broadcastBy:"controller-original-synced-rpc"}')"
  jq -cn     --arg signedHex "$SIGNED_HEX"     --arg source "$T3_SOURCE"     --arg destination "$RETURN_DEST"     --arg mode "direct_spendable_t3_rawhex"     --arg createdAt "$(date -u +%Y-%m-%dT%H:%M:%SZ)"     '{signedHex:$signedHex, source:$source, destination:$destination, mode:$mode, broadcastBy:"controller-original-synced-rpc", createdAt:$createdAt}'     > "$SESSION_DIR/broadcast_request.json"

  append_terminal_log "awaiting_controller_broadcast" "Controller will broadcast the final hex and write txids.json. Session kept alive for debug/history."
  /rescue/bin/write-status.sh awaiting_broadcast running
  keep_debug_alive awaiting_broadcast
fi

Z_TEMP="$($BTCZCLI -datadir="$DATADIR" z_getnewaddress)"
echo "$Z_TEMP" > "$SESSION_DIR/z_temp.txt"

if [ "$RESCUE_MODE" = "t3_transparent_spendable" ]; then
  /rescue/bin/write-status.sh test_t3_to_z running

  AUTO_FEE="$(calc_auto_fee "$DIRECT_BYTES")"
  AMOUNT="$(awk -v b="$SUM" -v f="$AUTO_FEE" 'BEGIN{a=b-f; if(a<0) a=0; printf "%.8f", a}')"
  if [ "$(awk -v a="$AMOUNT" 'BEGIN{print (a>0)?1:0}')" != "1" ]; then
    echo "No positive spendable t3 balance after fee. sum=$SUM fee=$AUTO_FEE" > "$SESSION_DIR/logs/error.log"
    append_terminal_log "zero_spendable_balance" "No positive spendable transparent T3 balance after fee. Container retained for debug." "$(jq -cn --arg sum "$SUM" --arg fee "$AUTO_FEE" '{sum:$sum,fee:$fee,mode:"t3_transparent_spendable"}')"
    keep_debug_alive zero_spendable_balance
  fi

  # TEST ONLY fallback: spendable but not direct-classified, use normal transparent t3 -> z transfer.
  TEST_SEND_JSON="$(jq -cn --arg addr "$Z_TEMP" --arg amount "$AMOUNT" '[{address:$addr,amount:($amount|tonumber)}]')"
  TEST_RAW="$($BTCZCLI -datadir="$DATADIR" z_sendmany "$T3_SOURCE" "$TEST_SEND_JSON" 1 "$AUTO_FEE")"
  echo "$TEST_RAW" > "$SESSION_DIR/test_t3_to_z_opid.raw.json"
  TESTOP="$(extract_opid "$TEST_RAW")"
  if [ -z "$TESTOP" ]; then
    echo "Unable to parse test z_sendmany opid: $TEST_RAW" > "$SESSION_DIR/logs/error.log"
    append_terminal_log "test_z_sendmany_opid_parse_failed" "Unable to parse opid from z_sendmany." "$(jq -cn --arg raw "$TEST_RAW" '{raw:$raw}')"
    /rescue/bin/write-status.sh failed running
    keep_debug_alive test_z_sendmany_opid_parse_failed
  fi
  echo "$TESTOP" > "$SESSION_DIR/test_t3_to_z_opid.txt"
  append_terminal_log "test_t3_to_z_started" "Test t3 to z operation started." "$(jq -cn --arg opid "$TESTOP" --arg amount "$AMOUNT" --arg fee "$AUTO_FEE" '{opid:$opid,amount:$amount,fee:$fee}')"
  /rescue/bin/wait-opid.sh "$TESTOP" "$DATADIR"
else
  /rescue/bin/write-status.sh shielding running
  if [ "${COINBASE_COUNT:-0}" -lt 1 ]; then
    echo "No coinbase UTXO detected for production z_shieldcoinbase. coinbaseCount=$COINBASE_COUNT spendableCount=$SPENDABLE_COUNT" > "$SESSION_DIR/logs/error.log"
    append_terminal_log "coinbase_missing" "Production coinbase rescue requires at least one coinbase UTXO." "$(jq -cn --arg coinbase "$COINBASE_COUNT" --arg spendable "$SPENDABLE_COUNT" '{coinbaseCount:($coinbase|tonumber),spendableCount:($spendable|tonumber)}')"
    /rescue/bin/write-status.sh coinbase_missing running
    keep_debug_alive coinbase_missing
  fi
  cat > "$SESSION_DIR/shield_preview.json" <<JSON
{
  "mode": "production_coinbase_t3_to_z_to_t3",
  "source": "$T3_SOURCE",
  "zTemp": "$Z_TEMP",
  "coinbaseCount": $COINBASE_COUNT,
  "sourceAmount": "$SUM",
  "shieldFeeBtcz": "$MIN_FEE",
  "returnDestination": "$RETURN_DEST",
  "note": "z_shieldcoinbase source t3 -> z-temp; then z_sendmany z-temp -> official t3 return destination"
}
JSON
  wait_opid_pool_idle
  append_terminal_log "z_shieldcoinbase_start" "Starting production z_shieldcoinbase from t3 coinbase source to z-temp." "$(jq -cn --arg source "$T3_SOURCE" --arg ztemp "$Z_TEMP" --arg fee "$MIN_FEE" '{cmd:"z_shieldcoinbase",source:$source,ztemp:$ztemp,fee:$fee}')"
  SHIELD_RAW="$($BTCZCLI -datadir="$DATADIR" z_shieldcoinbase "$T3_SOURCE" "$Z_TEMP" "$MIN_FEE")"
  echo "$SHIELD_RAW" > "$SESSION_DIR/shield_opid.raw.json"
  OPID="$(extract_opid "$SHIELD_RAW")"
  if [ -z "$OPID" ]; then
    echo "Unable to parse z_shieldcoinbase opid: $SHIELD_RAW" > "$SESSION_DIR/logs/error.log"
    append_terminal_log "z_shieldcoinbase_opid_parse_failed" "Unable to parse opid from z_shieldcoinbase." "$(jq -cn --arg raw "$SHIELD_RAW" '{raw:$raw}')"
    /rescue/bin/write-status.sh failed running
    keep_debug_alive z_shieldcoinbase_opid_parse_failed
  fi
  echo "$OPID" > "$SESSION_DIR/shield_opid.txt"
  record_opid_start "$OPID" "z_shieldcoinbase" "legacy"
  append_terminal_log "z_shieldcoinbase_opid" "Shielding operation accepted by wallet." "$(jq -cn --arg opid "$OPID" '{opid:$opid}')"
  /rescue/bin/wait-opid.sh "$OPID" "$DATADIR"
fi

/rescue/bin/write-status.sh shielded running
BAL="$(wait_positive_z_balance "$Z_TEMP" "z_after_shield_balance" || true)"
if [ "$(awk -v b="$BAL" 'BEGIN{print (b>0)?1:0}')" != "1" ]; then
  echo "No positive z balance after shield/test operation. z=$Z_TEMP balance=$BAL" > "$SESSION_DIR/logs/error.log"
  append_terminal_log "z_balance_zero_after_shield" "Shield/test op completed but z-temp balance is not positive." "$(jq -cn --arg z "$Z_TEMP" --arg bal "$BAL" '{zTemp:$z,balance:$bal}')"
  /rescue/bin/write-status.sh failed running
  keep_debug_alive z_balance_zero_after_shield
fi

/rescue/bin/write-status.sh returning running
# Shielded return transaction size cannot be known exactly before proving, but reserve a conservative minimum.
RETURN_BYTES="$(jq -r '.feePolicy.estimatedReturnBytes // 2500' "$PLAN" 2>/dev/null || echo 2500)"
AUTO_FEE="$(calc_auto_fee "$RETURN_BYTES")"
AMOUNT="$(calc_return_amount "$BAL" "$AUTO_FEE")"
cat > "$SESSION_DIR/return_preview.json" <<JSON
{
  "from": "$Z_TEMP",
  "to": "$RETURN_DEST",
  "destinationType": "$DESTTYPE",
  "balance": "$BAL",
  "amount": "$AMOUNT",
  "estimatedBytes": $RETURN_BYTES,
  "autoFeeReserve": "$AUTO_FEE",
  "requestedAmountBtcz": "${REQUEST_AMOUNT:-ALL_MINUS_AUTO_FEE}",
  "maxFeeBtcz": "$MAX_FEE",
  "minAutoFeeBtcz": "$MIN_FEE",
  "syntax": "z_sendmany z-temp [{address:t3,amount}] 1 fee"
}
JSON
if [ "$(awk -v a="$AMOUNT" 'BEGIN{print (a>0)?1:0}')" != "1" ]; then
  echo "No positive z balance after fee. balance=$BAL fee=$AUTO_FEE" > "$SESSION_DIR/logs/error.log"
  /rescue/bin/write-status.sh failed running
  exit 1
fi
wait_opid_pool_idle
append_terminal_log "z_sendmany_return_start" "Returning shielded funds to official t3 destination." "$(jq -cn --arg z "$Z_TEMP" --arg dest "$RETURN_DEST" --arg amount "$AMOUNT" --arg fee "$AUTO_FEE" '{cmd:"z_sendmany",from:$z,to:$dest,amount:$amount,fee:$fee,minconf:1}')"
RETURN_SEND_JSON="$(jq -cn --arg addr "$RETURN_DEST" --arg amount "$AMOUNT" '[{address:$addr,amount:($amount|tonumber)}]')"
SEND_RAW="$($BTCZCLI -datadir="$DATADIR" z_sendmany "$Z_TEMP" "$RETURN_SEND_JSON" 1 "$AUTO_FEE")"
echo "$SEND_RAW" > "$SESSION_DIR/return_opid.raw.json"
SENDOP="$(extract_opid "$SEND_RAW")"
if [ -z "$SENDOP" ]; then
  echo "Unable to parse z_sendmany return opid: $SEND_RAW" > "$SESSION_DIR/logs/error.log"
  append_terminal_log "z_sendmany_return_opid_parse_failed" "Unable to parse opid from return z_sendmany." "$(jq -cn --arg raw "$SEND_RAW" '{raw:$raw}')"
  /rescue/bin/write-status.sh failed running
  keep_debug_alive z_sendmany_return_opid_parse_failed
fi
echo "$SENDOP" > "$SESSION_DIR/return_opid.txt"
record_opid_start "$SENDOP" "z_sendmany_return" "legacy"
/rescue/bin/wait-opid.sh "$SENDOP" "$DATADIR"

wait_opid_pool_idle
/rescue/bin/write-status.sh verifying running
FINAL_BAL="$($BTCZCLI -datadir="$DATADIR" z_getbalance "$Z_TEMP")"
echo "$FINAL_BAL" > "$SESSION_DIR/z_final_balance.txt"
if [ "$FINAL_BAL" != "0.00000000" ] && [ "$FINAL_BAL" != "0" ]; then
  echo "Z_TEMP still has balance: $FINAL_BAL. Wipe refused." > "$SESSION_DIR/logs/error.log"
  /rescue/bin/write-status.sh wipe_refused running
  exit 1
fi

append_terminal_log "completed_no_wipe" "Z rescue completed. Wipe disabled for debugging until watchdog policy is finalized."
/rescue/bin/write-status.sh completed_no_wipe running
keep_debug_alive completed_no_wipe
