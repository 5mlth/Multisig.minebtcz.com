#!/bin/bash
set -euo pipefail

SESSION_DIR="${SESSION_DIR:-/session}"
DATADIR="${BTCZ_DATADIR:-/root/.bitcoinz}"
BTCZCLI="${BTCZ_CLI:-/btcz-bin/bitcoinz-cli}"
BTCZD="${BTCZD:-/btcz-bin/bitcoinzd}"
SHUTDOWN_JSON="$SESSION_DIR/shutdown.json"
mkdir -p "$SESSION_DIR/logs"

ts(){ date -u +%Y-%m-%dT%H:%M:%SZ; }
json_escape(){ printf '%s' "$1" | sed 's/\\/\\\\/g; s/"/\\"/g'; }

write_shutdown(){
  local state="$1"; shift
  local message="$1"; shift || true
  local safe="${1:-false}"
  local zbal="${2:-}"
  local txid="${3:-}"
  cat > "$SHUTDOWN_JSON" <<JSON
{
  "requested": true,
  "state": "$(json_escape "$state")",
  "message": "$(json_escape "$message")",
  "safe": $safe,
  "zBalance": "$(json_escape "$zbal")",
  "lastTxid": "$(json_escape "$txid")",
  "updatedAt": "$(ts)"
}
JSON
  /rescue/bin/write-status.sh "$state" running || true
}

num_gt_zero(){
  awk -v n="${1:-0}" 'BEGIN{ if ((n+0) > 0.00000000) print 1; else print 0; }'
}

rpc_ready(){
  "$BTCZCLI" -datadir="$DATADIR" getblockcount >/dev/null 2>&1
}

z_status_has_active(){
  local status
  status="$($BTCZCLI -datadir="$DATADIR" z_getoperationstatus 2>/dev/null || echo '[]')"
  echo "$status" > "$SESSION_DIR/logs/shutdown-z-operationstatus.json" || true
  echo "$status" | jq -e 'any(.[]?; .status == "queued" or .status == "executing")' >/dev/null 2>&1
}

opid_state(){
  local opid="$1"
  [ -n "$opid" ] || { echo "unknown"; return; }
  local status
  status="$($BTCZCLI -datadir="$DATADIR" z_getoperationstatus "[\"$opid\"]" 2>/dev/null || echo '[]')"
  echo "$status" > "$SESSION_DIR/logs/shutdown-opid-$opid.json" || true
  echo "$status" | jq -r '.[0].status // "unknown"' 2>/dev/null || echo unknown
}

last_success_txid(){
  local txid=""
  for f in "$SESSION_DIR"/*_opid.txt "$SESSION_DIR"/shield_opid.txt "$SESSION_DIR"/return_opid.txt "$SESSION_DIR"/test_t3_to_z_opid.txt; do
    [ -f "$f" ] || continue
    opid="$(cat "$f" 2>/dev/null || true)"
    [ -n "$opid" ] || continue
    result="$($BTCZCLI -datadir="$DATADIR" z_getoperationresult "[\"$opid\"]" 2>/dev/null || echo '[]')"
    maybe="$(echo "$result" | jq -r '.[0].result.txid // .[0].result // empty' 2>/dev/null || true)"
    [ -n "$maybe" ] && txid="$maybe"
  done
  echo "$txid"
}

if [ -e "$SESSION_DIR/shamir-manifest.json" ] && [ ! -e "$SESSION_DIR/shamir-settled" ]; then
  write_shutdown "wipe_refused" "v303 protected wallet: reconcile shield/return before cleanup." false
  exit 93
fi
write_shutdown "shutdown_requested" "Safe Kill requested. Freezing new actions and waiting for a safe state." false
# Marker used by operators/UI. Existing flows should not start new work once this exists.
touch "$SESSION_DIR/shutdown.requested" 2>/dev/null || true

# Fast safe path: if no z-temp address and no known OPID were ever created,
# no shielded transfer can be in flight. This covers aborted tests or START-only sessions.
if ! ls "$SESSION_DIR"/*_opid.txt "$SESSION_DIR"/shield_opid.txt "$SESSION_DIR"/return_opid.txt "$SESSION_DIR"/test_t3_to_z_opid.txt >/dev/null 2>&1    && [ ! -s "$SESSION_DIR/z_temp.txt" ]; then
  write_shutdown "safe_to_kill" "No z-temp address or OPID exists. Nothing is in flight; safe to stop Docker." true "0" ""
  /rescue/bin/write-status.sh safe_to_kill running || true
  find "$SESSION_DIR/inbox" -type f -name 'privkey*' -delete 2>/dev/null || true
  rm -f -- /dev/shm/btcz-shamir/{k1,k2,k3}/privkey /dev/shm/btcz-shamir/{k1,k2,k3}/privkey.tmp.*
  find /home -path '*/.ssh/authorized_keys' -type f -exec sh -c ': > "$1"' _ {} \; 2>/dev/null || true
  write_shutdown "killed" "Safe Kill completed. Container is stopping." true "0" ""
  /rescue/bin/write-status.sh killed stopped || true
  sleep 2
  kill -TERM 1 2>/dev/null || true
  exit 0
fi

stable_zero=0
for i in $(seq 1 2160); do  # up to 6 hours at 10s; container may be left running longer by restarting request
  if ! rpc_ready; then
    write_shutdown "safe_to_kill" "Daemon RPC is not active. No wallet operation appears to be running; stopping container." true
    break
  fi

  if z_status_has_active; then
    write_shutdown "waiting_z_operation" "A shielded operation is queued or executing. Waiting before stopping Docker." false
    sleep 10
    continue
  fi

  # If known opids still show queued/executing, wait.
  active_opid=0
  failed_opid=""
  for f in "$SESSION_DIR"/*_opid.txt "$SESSION_DIR"/shield_opid.txt "$SESSION_DIR"/return_opid.txt "$SESSION_DIR"/test_t3_to_z_opid.txt; do
    [ -f "$f" ] || continue
    opid="$(cat "$f" 2>/dev/null || true)"
    [ -n "$opid" ] || continue
    st="$(opid_state "$opid")"
    case "$st" in
      queued|executing|unknown)
        active_opid=1
        ;;
      failed)
        failed_opid="$opid"
        ;;
    esac
  done
  if [ "$active_opid" = "1" ]; then
    write_shutdown "waiting_z_operation" "Known OPID is still active or not fully reported. Waiting before stopping Docker." false
    sleep 10
    continue
  fi

  zbal=""
  if [ -f "$SESSION_DIR/z_temp.txt" ]; then
    zaddr="$(cat "$SESSION_DIR/z_temp.txt" 2>/dev/null || true)"
    if [ -n "$zaddr" ]; then
      zbal="$($BTCZCLI -datadir="$DATADIR" z_getbalance "$zaddr" 2>/dev/null || echo '')"
      if [ "$(num_gt_zero "$zbal")" = "1" ]; then
        stable_zero=0
        if [ -n "$failed_opid" ]; then
          write_shutdown "waiting_manual_recovery" "An OPID failed and z-temp still has balance. Safe Kill is waiting; manual review may be required." false "$zbal" "$(last_success_txid)"
        else
          write_shutdown "waiting_incoming_or_return" "z-temp still has balance or funds are in transition. Waiting for return flow to complete." false "$zbal" "$(last_success_txid)"
        fi
        sleep 10
        continue
      fi
    fi
  fi

  stable_zero=$((stable_zero+1))
  if [ "$stable_zero" -lt 2 ]; then
    write_shutdown "verifying_balance" "z-temp balance is zero. Waiting one more check before stopping Docker." false "${zbal:-0}" "$(last_success_txid)"
    sleep 10
    continue
  fi

  write_shutdown "safe_to_kill" "Safe state reached: no active z operation and z-temp balance is zero." true "${zbal:-0}" "$(last_success_txid)"
  break

done

/rescue/bin/write-status.sh safe_to_kill running || true
# Stop daemon gracefully, remove temporary secrets, revoke SSH access.
"$BTCZCLI" -datadir="$DATADIR" stop >/dev/null 2>&1 || true
sleep 5
find "$SESSION_DIR/inbox" -type f -name 'privkey*' -delete 2>/dev/null || true
  rm -f -- /dev/shm/btcz-shamir/{k1,k2,k3}/privkey /dev/shm/btcz-shamir/{k1,k2,k3}/privkey.tmp.*
find /home -path '*/.ssh/authorized_keys' -type f -exec sh -c ': > "$1"' _ {} \; 2>/dev/null || true
write_shutdown "killed" "Safe Kill completed. Container is stopping." true
/rescue/bin/write-status.sh killed stopped || true
sleep 2
kill -TERM 1 2>/dev/null || true
exit 0
