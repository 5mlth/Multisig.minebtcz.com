#!/bin/bash
# Presentation-only helper, sourced by the forced receiver before it reads a key.
# No RPC, network, wallet imports, or reading inbox secrets.
review_plan_digest(){
  sha256sum -- "$PLAN_FILE" | cut -d ' ' -f1
}
review_plan_unchanged(){
  [ "$(review_plan_digest)" = "$REVIEW_DIGEST" ] &&
  [ "$(jqr '.planHash' '')" = "$HASH" ] &&
  { [ ! -s "$SESSION_DIR/plan.hash" ] || [ "$(cat "$SESSION_DIR/plan.hash")" = "$HASH" ]; }
}
review_text(){
  # Never let plan-controlled text emit terminal escape sequences.
  LC_ALL=C tr -cd '\40-\176'
}
# v299: the forced-command view shares the orchestrator's visual language,
# not its privileged controls or SSH transport. Only local presentation.
review_init(){
  REVIEW_LIVE=0; REVIEW_WIDTH=96; REVIEW_HEIGHT=40
  REVIEW_CYAN=''; REVIEW_GREEN=''; REVIEW_GOLD=''; REVIEW_RESET=''; REVIEW_SOLID='#'; REVIEW_EMPTY='-'; REVIEW_VERT='|'
  if [ -t 0 ] && [ -t 1 ] && [ "${TERM:-dumb}" != dumb ]; then
    REVIEW_LIVE=1
    REVIEW_CYAN=$'\033[1;96m'; REVIEW_GREEN=$'\033[92m'
    REVIEW_GOLD=$'\033[1;93m'; REVIEW_RESET=$'\033[0m'; REVIEW_SOLID='█'; REVIEW_EMPTY='░'; REVIEW_VERT='│'
  fi
}
review_size(){
  local rows cols
  if (( REVIEW_LIVE )); then
    read -r rows cols < <(stty size 2>/dev/null) || true
    if [[ "${cols:-}" =~ ^[0-9]{1,4}$ ]] && (( cols >= 32 )); then
      REVIEW_WIDTH=$((cols-1)); (( REVIEW_WIDTH > 132 )) && REVIEW_WIDTH=132
    fi
    if [[ "${rows:-}" =~ ^[0-9]{1,4}$ ]] && (( rows >= 10 )); then REVIEW_HEIGHT=$rows; fi
  fi
  return 0
}
review_edge(){
  local rule
  printf -v rule '%*s' "$((REVIEW_WIDTH-2))" ''
  if (( REVIEW_LIVE )); then printf '%s├%s┤%s\n' "$REVIEW_CYAN" "${rule// /─}" "$REVIEW_RESET"; else printf '+%s+\n' "${rule// /-}"; fi
}
review_line(){
  local value tone="${2:-}" size=$((REVIEW_WIDTH-4))
  value="$(printf '%s' "$1" | review_text)"
  while (( ${#value} > size )); do
    printf '%s%s%s %s%-*s%s %s%s%s\n' "$REVIEW_CYAN" "$REVIEW_VERT" "$REVIEW_RESET" "$tone" "$size" "${value:0:size}" "$REVIEW_RESET" "$REVIEW_CYAN" "$REVIEW_VERT" "$REVIEW_RESET"
    value="${value:size}"
  done
  printf '%s%s%s %s%-*s%s %s%s%s\n' "$REVIEW_CYAN" "$REVIEW_VERT" "$REVIEW_RESET" "$tone" "$size" "$value" "$REVIEW_RESET" "$REVIEW_CYAN" "$REVIEW_VERT" "$REVIEW_RESET"
}
review_row(){ review_line "$(printf '%-19s %s' "$1" "$2")"; }
review_section(){ review_edge; review_line "$1" "$REVIEW_CYAN"; }

# Fixed fields only. The shared status file is a reported status, not
# independent evidence of signatures or on-chain confirmation.
review_sample(){
  REVIEW_SAMPLE='{}'; REVIEW_AGE=''; REVIEW_FRESH=0
  local stamp epoch now size
  [ -r "$SESSION_DIR/status.json" ] || return 0
  size="$(stat -c %s "$SESSION_DIR/status.json" 2>/dev/null || echo 0)"
  [[ "$size" =~ ^[0-9]+$ ]] && (( size > 0 && size <= 2097152 )) || return 0
  REVIEW_SAMPLE="$(jq -cs --arg hash "$HASH" '
    if length==1 and (.[0]|type)=="object" and .[0].planHash==$hash then .[0] |
      {updatedAt:(.updatedAt|if type=="string" and test("^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$") then . else null end),
       phase:(.phase|if type=="string" and test("^(ready_for_keys|waiting_keys|keys_ready|importing_keys|preparing_datadir|bootstrap_extracting|bootstrap_not_ready|host_node_starting|host_node_not_running|stream_syncing|rescanning|redeem_validating|redeem_validation_ok|coinbase_wallets_rebuilt|rescue_plan_loaded|shielding|shielded|returning|verifying|completed_no_wipe|failed|wipe_refused|signing_all|awaiting_broadcast|direct_t3_spend|opid_pool_wait|shamir_[a-z_]+|(?:shielding|returning|confirming_return)_batch_[0-9]{1,6})$") then . else "unknown" end),
       docker:(.docker|if .=="running" or .=="stopped" then . else "unknown" end),
       holders:([.keyholders.k1,.keyholders.k2,.keyholders.k3]|map(if .=="received" or .=="connected" or .=="authorized" or .=="disconnected" or .=="waiting" then . else "unknown" end)),
       ram:(.system.memory.usedPercent|if type=="number" and .>=0 and .<=100 then floor else null end),
       disk:(.system.disk.usedPercent|if type=="number" and .>=0 and .<=100 then floor else null end),
       load:(.system.load1|tonumber? // null)}
    else {} end' "$SESSION_DIR/status.json" 2>/dev/null)" || REVIEW_SAMPLE='{}'
  stamp="$(printf '%s' "$REVIEW_SAMPLE" | jq -r '.updatedAt // empty' 2>/dev/null)" || return 0
  [ -n "$stamp" ] || return 0
  epoch="$(date -u -d "$stamp" +%s 2>/dev/null)" || return 0
  now="$(date -u +%s)"
  REVIEW_AGE=$((now-epoch))
  (( REVIEW_AGE >= -5 && REVIEW_AGE <= 25 )) && REVIEW_FRESH=1
  return 0
}
review_value(){ printf '%s' "$REVIEW_SAMPLE" | jq -r "$1 // \"-\"" 2>/dev/null || printf '%s' '-'; }
review_meter(){
  local label="$1" pct="$2" width=20 filled bar empty
  if [[ "$pct" =~ ^[0-9]{1,3}$ ]] && (( pct <= 100 )); then
    filled=$((pct*width/100))
    printf -v bar '%*s' "$filled" ''; printf -v empty '%*s' "$((width-filled))" ''
    if (( REVIEW_LIVE )); then
      local content pad
      printf -v content '%-10s [%s%s] %3s%%' "$label" "${bar// /$REVIEW_SOLID}" "${empty// /$REVIEW_EMPTY}" "$pct"
      printf -v pad '%*s' "$(( REVIEW_WIDTH-4-${#content} > 0 ? REVIEW_WIDTH-4-${#content} : 0 ))" ''
      if (( REVIEW_WIDTH >= 44 )); then printf '%s│%s %s%s%s%s %s│%s\n' "$REVIEW_CYAN" "$REVIEW_RESET" "$REVIEW_GREEN" "$content" "$REVIEW_RESET" "$pad" "$REVIEW_CYAN" "$REVIEW_RESET"; else review_row "$label" "$pct%"; fi
    else review_line "$(printf '%-10s [%s%s] %3s%%' "$label" "${bar// /#}" "${empty// /-}" "$pct")" "$REVIEW_GREEN"; fi
  else review_row "$label" 'Unavailable'; fi
}
review_quorum(){
  local states received
  if (( REVIEW_FRESH )); then
    states="$(review_value '.holders | join(" / ")')"
    received="$(review_value '[.holders[]|select(.=="received")]|length')"
    review_line "K1 / K2 / K3    $states"
    if [[ "$received" =~ ^[0-3]$ ]]; then
      review_meter 'Receipts' "$((received*100/3))"
      review_line "$received / 3 reported key slots (not verified signatures)"
    fi
  else review_line 'K1 / K2 / K3    Status unavailable or stale' "$REVIEW_GOLD"; fi
}
review_addresses(){
  local i count
  review_section 'TRANSACTION / VERIFY ADDRESSES'
  review_row 'Source T3' "${T3:-$SOURCE}"
  review_row 'Destination' "$DEST"
  review_row 'Return T3' "$T3RETURN"
  count="$(jq -r '(.redeemDecoded.addresses // []) | length' "$PLAN_FILE" 2>/dev/null || echo 0)"
  [[ "$count" =~ ^[0-9]{1,2}$ ]] || count=0
  for ((i=0;i<count;i++)); do review_row "Redeem T1 #$((i+1))" "$(jqr ".redeemDecoded.addresses[$i]" '-')"; done
  if (( count == 0 )); then review_row 'Redeem T1s' 'Not reported'; fi
  review_row 'Decoded P2SH' "$(jqr '.redeemDecoded.p2sh' '-')"
  review_row 'Locked to source' "$(jqr '.transactionPolicy.returnLockedToSource | tostring' '-')"
  review_row 'Plan hash' "$HASH"
  review_line 'T1 order = redeem-script order, not SSH identity.'
}
review_amount(){
  review_section 'AMOUNT / FEES / UTXOs'
  review_row 'Selected BTCZ' "$(jqr '.coinbasePlan.totalAmount // .transactionPreview.utxoEstimate.selectedAmount // .feePolicy.estimatedSourceAmountBtcz' '-')"
  review_row 'Return amount' "$REQAMT"
  review_row 'Selected / detected' "$(jqr '.coinbasePlan.totalSelectedCoinbaseUtxos // .transactionPreview.utxoEstimate.selectedInputCount // .feePolicy.estimatedInputCount' '-') / $(jqr '.coinbasePlan.totalDetectedCoinbaseUtxos // .transactionPreview.utxoEstimate.inputCount' '-')"
  review_row 'Batches / tx bytes' "$(jqr '.coinbasePlan.expectedBatchCount' '-') / $ESTBYTES"
  review_row 'Fee rate / estimate' "$(jqr '.feePolicy.feeRateSatByte // .transactionPreview.feeRateSatByte' '-') sat/B / $(jqr '.transactionPreview.estimatedFeeSats' '-') sat"
  review_row 'Fee range (BTCZ)' "$MINFEE - $MAXFEE"
  review_row 'Scan height' "$SCAN"
  review_row 'Expiry blocks/height' "$(jqr '.transactionPreview.expiryBlocks' '-') / $(jqr '.transactionPreview.expiryheight' '-')"
  review_row 'First leg' "$(jqr '.transactionPreview.firstLeg' '-')"
  review_row 'Final return' "$(jqr '.transactionPreview.finalReturn' '-')"
}
review_cluster(){
  review_section 'RESCUE HOST / REPORTED TELEMETRY'
  if (( REVIEW_FRESH )); then
    review_row 'Phase / Docker' "$(review_value '.phase') / $(review_value '.docker')"
    review_row 'Sample age' "$(( REVIEW_AGE < 0 ? 0 : REVIEW_AGE )) s"
    review_meter 'RAM' "$(review_value '.ram')"
    review_meter 'DISK' "$(review_value '.disk')"
    review_row 'Load average 1m' "$(review_value '.load')"
    review_row 'CPU / ETH / disk I/O' 'Not supplied to this jail'
  else review_line 'No fresh matching status sample' "$REVIEW_GOLD"; fi
  review_quorum
}
render_review(){
  local page="${1:-1}" confirmed="${2:-0}" title heart
  review_size
  review_sample
  if (( REVIEW_LIVE )); then printf '\033[H\033[2J'; fi
  review_edge
  title='BTCZ MULTISIG RESCUE | KEYHOLDER SSH JAIL'
  if (( REVIEW_LIVE && REVIEW_WIDTH >= 50 )); then
    heart='  '; (( SECONDS % 2 == 0 )) && heart='<3'
    printf -v title '%-*s%s' "$((REVIEW_WIDTH-6))" "$title" "$heart"
  fi
  review_line "$title" "$REVIEW_CYAN"
  review_row 'Keyholder / stream' "$KH / $(jqr '.stream // .streamId' '-')"
  if (( confirmed )); then
    review_line 'PLAN CONFIRMED | PRIVATE KEY INPUT' "$REVIEW_GREEN"
  else
    review_row 'Mode / quorum' "$MODE / $REQUIRED-of-$TOTAL"
    review_line 'AUTHORIZED SESSION | READ-ONLY REVIEW' "$REVIEW_GREEN"
  fi
  case "$page" in
    1)
      review_section 'WORKFLOW / CURRENT OPERATION'
      review_line '01  SSH authentication              DONE' "$REVIEW_GREEN"
      review_line '02  Local plan consistency          CHECKED' "$REVIEW_GREEN"
      if (( confirmed )); then
        review_line '03  Signer plan confirmation        DONE' "$REVIEW_GREEN"
        review_line '04  Hidden private key input        ACTIVE' "$REVIEW_GOLD"
      else
        review_line '03  Signer plan confirmation        ACTIVE' "$REVIEW_GOLD"
        if [ -f /run/btcz-shamir-recovery ] || { [ -f "$SESSION_DIR/shamir-manifest.json" ] && [ ! -r /run/btcz-zwallet-ready ]; }; then review_line '04  Shamir fragment input           WAIT'; else review_line '04  Hidden private key input        WAIT'; fi
      fi
      review_line '05  Receipt / SSH closure           WAIT'
      if [ -r "$SESSION_DIR/shamir-manifest.json" ]; then
        review_section '03 / SHIELDED WALLET BACKUP'
        review_row 'Recovery quorum' '3 of 3 independent fragments'
        local slot cnt=0 row="" st
        for slot in k1 k2 k3; do
          st=WAIT
          if [ -s "/dev/shm/btcz-shamir/$slot/confirmed" ]; then st=SAVED; cnt=$((cnt+1)); fi
          if [ -f /run/btcz-shamir-recovery ] || { [ ! -r /run/btcz-zwallet-ready ] && [ "$(jq -r .kind "$SESSION_DIR/shamir-manifest.json")" = reuse ]; }; then
            st=WAIT; [ ! -s "/dev/shm/btcz-shamir/$slot/recovery" ] || st=RECEIVED
          fi
          row="$row  ${slot^^}: $st"
        done
        review_line "$row" "$REVIEW_GREEN"
        if [ ! -f /run/btcz-shamir-recovery ]; then review_meter 'Backup' "$((cnt*100/3))"; fi
        review_row 'Temporary Z address' "$(jq -r '.zAddress // "-"' "$SESSION_DIR/shamir-manifest.json" 2>/dev/null)"
        if [ "$(jqr '.zwalletMode' '')" = return ]; then review_line 'RECOVERY RETURN | all confirmed Z funds minus fee to original T3.' "$REVIEW_GOLD"; fi
        if [ -f /run/btcz-shamir-recovery ]; then
          review_line 'RECOVERY MODE | submit your saved fragment; no T1 key needed.' "$REVIEW_GOLD"
        elif review_signing_gate_ready; then
          review_line 'BACKUP VERIFIED | all 3 fragments checked.' "$REVIEW_GREEN"
        elif (( confirmed )) && review_local_backup_ready; then
          review_line 'YOUR BACKUP VERIFIED | submit T1 now; no need to wait.' "$REVIEW_GREEN"
        else
          review_line 'BACKUP REQUIRED | save and verify your own fragment before T1 input.' "$REVIEW_GOLD"
        fi
      fi
      review_row 'Source T3' "${T3:-$SOURCE}"
      review_row 'Destination' "$DEST"
      review_row 'Selected BTCZ' "$(jqr '.coinbasePlan.totalAmount // .transactionPreview.utxoEstimate.selectedAmount // .feePolicy.estimatedSourceAmountBtcz' '-')"
      review_quorum
      ;;
    2) review_addresses;;
    3) review_amount;;
    4) review_cluster;;
    A)
      review_addresses; review_amount; review_cluster
      review_row 'Session' "$(jqr '.sessionId' '-')"
      ;;
  esac
  review_edge
  if (( confirmed )); then
    review_line 'Reset PIN (private session only): '"$PIN"
    review_line 'Key is hidden; SSH closes after submission.' "$REVIEW_GOLD"
    review_line 'Verify the plan independently. Ctrl-C cancels.'
  else
    review_line 'Verify the plan against your trusted records.' "$REVIEW_GOLD"
    review_line '1 Workflow | 2 Addresses | 3 Amount | 4 Cluster'
    review_line 'A All details | R Refresh | y Confirm | Q Cancel'
  fi
  review_edge
}
review_confirm(){
  local response rc pending='' invalid=0 page=1
  [[ "${REVIEW_DIGEST:-}" =~ ^[a-f0-9]{64}$ ]] || return 1
  [[ "$HASH" =~ ^[a-fA-F0-9]{64}$ ]] || return 1
  review_plan_unchanged || return 1
  if [ "$MODE" = coinbase_production ] || [ "$(jqr '.transactionPolicy.returnLockedToSource | tostring' '')" = true ]; then
    [ "${T3:-$SOURCE}" = "$DEST" ] && [ "$DEST" = "$T3RETURN" ] || return 1
  fi
  review_init
  if (( ! REVIEW_LIVE )); then page=A; fi
  while :; do
    review_plan_unchanged || return 1
    render_review "$page"
    printf '\n  Review command (hidden): '
    response=''; rc=0
    if (( REVIEW_LIVE )) && [[ "$page" != A ]]; then
      IFS= read -rs -t 5 response || rc=$?
    else
      IFS= read -rs response || rc=$?
    fi
    # Never act on a timeout or suffix of a partial command.
    # Invalid/oversized input is discarded and not echoed.
    if (( ${#pending}+${#response} > 7 )); then invalid=1; pending=''
    elif (( ! invalid )); then pending+="$response"; fi
    unset response
    if (( rc > 128 )); then continue; fi
    (( rc == 0 )) || return 1
    printf '\n'
    if (( ! invalid )); then
      case "$pending" in
        Y|y) unset pending; review_plan_unchanged; return $?;;
        Q|q) unset pending; return 1;;
        1|2|3|4) page="$pending";;
        A|a) page=A;;
        R|r) ;;
        *) printf '  Confirmation required. Never paste a key here.\n';;
      esac
    fi
    pending=''; invalid=0
  done
}
review_backup_screen(){
  render_review 1
  review_section 'PRIVATE BACKUP / CURRENT OPERATION'
  if [ "$(jq -r '.kind // "new"' "$SESSION_DIR/shamir-manifest.json")" = reuse ]; then
    review_line 'Restore the previous Z wallet: paste your OWN saved fragment.' "$REVIEW_GOLD"
  else
    review_line 'Save your own fragment offline, then paste it back below.' "$REVIEW_GOLD"
  fi
  review_line 'T1 input opens after YOUR fragment is verified. You can then close SSH.'
  review_edge
}
review_deposit_screen(){
  # No background redraw or reads after opening sensitive input.
  render_review 1 1
  printf '\n  Collez votre clé privée BTCZ (hidden): '
}


# v317: only a root-owned, read-only gate bound to the reviewed plan permits T1 input.
# Only the watchdog uses the global gate to authorize wallet imports.
review_signing_gate_ready(){
  local gate="${1:-/run/btcz-zwallet-ready}"
  review_plan_unchanged &&
    [ ! -e "$SESSION_DIR/shutdown.requested" ] &&
    [ ! -e /run/btcz-shamir-recovery ] &&
    [ ! -e /run/btcz-shamir-hold ] &&
    [ -f "$gate" ] && [ ! -L "$gate" ] &&
    [ "$(stat -c '%u:%a' "$gate")" = '0:444' ] &&
    [ "$(cat "$gate")" = "$REVIEW_DIGEST" ] &&
    jq -e '(.zwalletMode // "new") | . == "new" or . == "reuse"' "$PLAN_FILE" >/dev/null
}
# v318: permit deposit (not import/signing) after the authenticated slot's own backup.
review_local_backup_ready(){
  review_plan_unchanged &&
    [ ! -e "$SESSION_DIR/shutdown.requested" ] &&
    [ ! -e /run/btcz-shamir-recovery ] &&
    [ ! -e /run/btcz-shamir-hold ] &&
    jq -e '(.zwalletMode // "new") | . == "new" or . == "reuse"' "$PLAN_FILE" >/dev/null &&
    python3 /rescue/bin/shamir-recovery.py slot-ready "$KH" >/dev/null 2>&1
}
