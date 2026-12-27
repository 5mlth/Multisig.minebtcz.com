#!/bin/bash
# Sourced by root watchdog. Never source user-provided text.
SHAMIR=/rescue/bin/shamir-recovery.py
shamir_gate_open(){
  install -o "${SSH_KEYHOLDER_USER:-keyholder}" -g "${SSH_KEYHOLDER_USER:-keyholder}" -m 600 /run/btcz-authorized-pending "/home/${SSH_KEYHOLDER_USER:-keyholder}/.ssh/authorized_keys"
}
shamir_marker(){
  # Durable intent BEFORE RPC; if interrupted in this window recovery refuses
  # to guess whether a transaction was broadcast.
  (umask 077; printf '%s\n' "${2:-intent}" > "$SESSION_DIR/$1.tmp"; sync "$SESSION_DIR/$1.tmp"; mv "$SESSION_DIR/$1.tmp" "$SESSION_DIR/$1"; sync -f "$SESSION_DIR")
}
shamir_wait_tx(){
  local tx="$1" confirm
  [[ "$tx" =~ ^[0-9a-fA-F]{64}$ ]] || return 1
  for ((i=0;i<720;i++)); do
    confirm="$("$BTCZCLI" -datadir="$DATADIR" gettransaction "$tx" 2>/dev/null | jq -r '.confirmations // 0' || true)"
    [[ "$confirm" =~ ^[0-9]+$ ]] && (( confirm >= 2 )) && return 0
    sleep 10
  done
  return 1
}
shamir_op_tx(){
  jq -er '.[0]|select(.status=="success")|.result.txid|select(test("^[a-fA-F0-9]{64}$"))' "$SESSION_DIR/opid-$1.json"
}
shamir_hold(){
  # Notify waiting SSH sessions even if another status writer updates status.json.
  (umask 022; printf "%s\n" "$1" > /run/btcz-shamir-hold)
  # Unimported T1 deposits are never recovery material. Discard on a hold.
  rm -f -- /dev/shm/btcz-shamir/{k1,k2,k3}/privkey /dev/shm/btcz-shamir/{k1,k2,k3}/privkey.tmp.*
  /rescue/bin/write-status.sh "$1" running || true
  echo "v303: $1; wallet/manifest preserved; do not redeploy." >> "$SESSION_DIR/logs/warnings.log"
  while true; do sleep 60; done
}
shamir_recover(){
  if jq -e '.zwalletMode=="verify" or .zwalletMode=="return"' "$PLAN" >/dev/null; then shamir_hold shamir_verify_wrong_flow; fi
  shamir_gate_open
  /rescue/bin/write-status.sh shamir_waiting_fragments running || true
  while ! { test -s /dev/shm/btcz-shamir/k1/recovery && test -s /dev/shm/btcz-shamir/k2/recovery && test -s /dev/shm/btcz-shamir/k3/recovery; }; do sleep 3; done
  /rescue/bin/write-status.sh shamir_recovering running || true
  python3 "$SHAMIR" recover-key || shamir_hold shamir_import_refused
  Z_TEMP="$(jq -er '.zAddress' "$SESSION_DIR/shamir-manifest.json")"
  # Never send based on a stale node, unknown shield/return RPC or ambiguous mempool.
  for ((n=0;n<720;n++)); do
    local info
    info="$("$BTCZCLI" -datadir="$DATADIR" getblockchaininfo 2>/dev/null || true)"
    if jq -e '(.blocks|type)=="number" and .blocks==.headers and (.verificationprogress // 0)>=0.999 and (.initialblockdownload // false)==false' <<<"$info" >/dev/null &&
      [ "$("$BTCZCLI" -datadir="$DATADIR" getconnectioncount)" -gt 0 ]; then break; fi
    sleep 10
  done
  (( n < 720 )) || shamir_hold shamir_node_not_synced
  shopt -s nullglob
  local f tx shield_count=0
  for f in "$SESSION_DIR"/shamir-shield-*.intent; do
    shield_count=$((shield_count+1))
    tx="$(cat "${f%.intent}.txid" 2>/dev/null || true)"
    shamir_wait_tx "$tx" || shamir_hold shamir_shield_needs_reconciliation
  done
  for f in "$SESSION_DIR"/shamir-return-*.intent; do
    tx="$(cat "${f%.intent}.txid" 2>/dev/null || true)"
    shamir_wait_tx "$tx" || shamir_hold shamir_return_needs_reconciliation
  done
  (( shield_count > 0 )) || shamir_hold shamir_no_known_shield
  wait_opid_pool_idle
  # No other process should be spending the same Z key. Existing pending
  # transactions and uncertain journal entries are refused above.
  BAL="$("$BTCZCLI" -datadir="$DATADIR" z_getbalance "$Z_TEMP" 2)"
  BAL0="$("$BTCZCLI" -datadir="$DATADIR" z_getbalance "$Z_TEMP" 0)"
  [[ "$BAL" =~ ^[0-9]+(\.[0-9]+)?$ && "$BAL0" =~ ^[0-9]+(\.[0-9]+)?$ ]] || shamir_hold shamir_balance_unknown
  awk -v a="$BAL" -v b="$BAL0" 'BEGIN{exit !(a==b)}' || shamir_hold shamir_unconfirmed_balance
  if awk -v a="$BAL" 'BEGIN{exit !(a>0)}'; then
    AUTO_FEE="$(calc_auto_fee "$(jq -r '.feePolicy.estimatedReturnBytes // 2500' "$PLAN")")"
    AMOUNT="$(awk -v b="$BAL" -v f="$AUTO_FEE" 'BEGIN{printf "%.8f",b-f}')"
    awk -v a="$AMOUNT" 'BEGIN{exit !(a>0)}' || shamir_hold shamir_balance_below_fee
    [ ! -e "$SESSION_DIR/shamir-return-recovery.intent" ] || shamir_hold shamir_return_needs_reconciliation
    shamir_marker shamir-return-recovery.intent
    SEND_RAW="$("$BTCZCLI" -datadir="$DATADIR" z_sendmany "$Z_TEMP" "$(jq -cn --arg addr "$RETURN_DEST" --arg amt "$AMOUNT" '[{address:$addr,amount:($amt|tonumber)}]')" 2 "$AUTO_FEE")" || shamir_hold shamir_return_needs_reconciliation
    SENDOP="$(extract_opid "$SEND_RAW")"
    [[ "$SENDOP" =~ ^opid-[0-9a-fA-F-]+$ ]] || shamir_hold shamir_return_needs_reconciliation
    record_opid_start "$SENDOP" z_sendmany_return recovery
    /rescue/bin/wait-opid.sh "$SENDOP" "$DATADIR" || shamir_hold shamir_return_needs_reconciliation
    tx="$(shamir_op_tx "$SENDOP")" || shamir_hold shamir_return_needs_reconciliation
    shamir_marker shamir-return-recovery.txid "$tx"
    shamir_wait_tx "$tx" || shamir_hold shamir_return_needs_reconciliation
  fi
  FINAL_BAL="$("$BTCZCLI" -datadir="$DATADIR" z_getbalance "$Z_TEMP" 0)"
  [[ "$FINAL_BAL" =~ ^0(\.0+)?$ ]] || shamir_hold shamir_balance_not_zero
  # A recovery only resolves the shielded wallet; unexecuted planned batches
  # remain at T3 and must not be silently processed.
  shamir_marker shamir-settled
  shamir_hold shamir_recovery_complete
}


# Fresh recovery-return is isolated from all original T3 signing flows.
shamir_return_flow(){
  rm -f /run/btcz-zwallet-ready
  touch /run/btcz-shamir-recovery
  if [ -e "$SESSION_DIR/shamir-return-intent.json" ]; then
    shamir_hold shamir_return_needs_reconciliation
  fi
  if [ ! -s "$SESSION_DIR/shamir-manifest.json" ]; then
    python3 "$SHAMIR" prepare-reusable || shamir_hold shamir_provision_failed
  fi
  shamir_gate_open || shamir_hold shamir_ssh_gate_failed
  until python3 "$SHAMIR" fragments-ready >/dev/null 2>&1; do
    /rescue/bin/write-status.sh shamir_waiting_fragments running || true
    sleep 3
  done
  /rescue/bin/write-status.sh shamir_validating_wallet running || true
  local rc=0
  python3 "$SHAMIR" return-only || rc=$?
  case "$rc" in
    0) shamir_hold shamir_recovery_complete ;;
    3) shamir_hold shamir_return_waiting_or_no_funds ;;
    *) shamir_hold shamir_return_needs_reconciliation ;;
  esac
}

# v311: independent fresh-package verification, not transaction recovery.
shamir_verify_only(){
  rm -f /run/btcz-zwallet-ready
  touch /run/btcz-shamir-recovery
  if [ ! -s "$SESSION_DIR/shamir-manifest.json" ]; then
    python3 "$SHAMIR" prepare-reusable || shamir_hold shamir_provision_failed
  fi
  shamir_gate_open || shamir_hold shamir_ssh_gate_failed
  /rescue/bin/write-status.sh shamir_waiting_fragments running || true
  until python3 "$SHAMIR" fragments-ready >/dev/null 2>&1; do sleep 3; done
  /rescue/bin/write-status.sh shamir_validating_wallet running || true
  local n info rc=0
  for ((n=0;n<720;n++)); do
    info="$("$BTCZCLI" -datadir="$DATADIR" getblockchaininfo 2>/dev/null || true)"
    if jq -e '(.blocks|type)=="number" and .blocks==.headers and (.verificationprogress // 0)>=0.999 and (.initialblockdownload // false)==false' <<<"$info" >/dev/null &&
      [ "$("$BTCZCLI" -datadir="$DATADIR" getconnectioncount 2>/dev/null)" -gt 0 ]; then break; fi
    sleep 10
  done
  (( n < 720 )) || shamir_hold shamir_node_not_synced
  python3 "$SHAMIR" verify-only || rc=$?
  case "$rc" in
    0) shamir_marker shamir-settled; shamir_hold shamir_backup_verified ;;
    3) shamir_hold shamir_backup_verified_funded ;;
    *) shamir_hold shamir_import_refused ;;
  esac
}
