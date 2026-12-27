#!/bin/bash
set -euo pipefail

BTCZD="${BTCZD:-/btcz-bin/bitcoinzd}"
BTCZCLI="${BTCZ_CLI:-/btcz-bin/bitcoinz-cli}"
DATADIR="${BTCZ_DATADIR:-/root/.bitcoinz}"
STATUS_FILE="$DATADIR/daemon_status.json"
mkdir -p "$DATADIR"

write_daemon_status() {
  local state="$1"; local height="${2:-0}"; local headers="${3:-0}"; local ibd="${4:-true}"; local progress="${5:-0}"; local mode="${6:-normal}"
  cat > "$STATUS_FILE" <<JSON
{"daemon":"$state","height":$height,"headers":$headers,"initialBlockDownload":$ibd,"verificationProgress":$progress,"mode":"$mode","updatedAt":"$(date -u +%Y-%m-%dT%H:%M:%SZ)"}
JSON
}

debug_tail() {
  if [ -f "$DATADIR/debug.log" ]; then
    echo "----- debug.log tail -----" >&2
    tail -80 "$DATADIR/debug.log" >&2 || true
    echo "--------------------------" >&2
  fi
}

# v53 hard safety: NEVER allow an accidental full block reindex.
# Full reindex shows as "Reindexing block file" or a very low UpdateTip replay from old dates.
# Chainstate reindex is allowed only when ALLOW_CHAINSTATE_REINDEX=1 or BitcoinZ explicitly requests it.
needs_chainstate_reindex() {
  [ -f "$DATADIR/debug.log" ] || return 1
  grep -qiE 'rebuild the database using -reindex-chainstate|Aborted block database rebuild|Error opening block database|chainstate.*corrupt' "$DATADIR/debug.log"
}

full_reindex_detected() {
  [ -f "$DATADIR/debug.log" ] || return 1
  # v54: only inspect the recent tail so old historical log lines do not poison a normal boot.
  tail -300 "$DATADIR/debug.log" 2>/dev/null | grep -qiE 'Reindexing block file|init message: Reindexing|LoadBlockIndexDB: last block file = 0|reindexing blocks on disk'
}

low_height_replay_detected() {
  # If this template previously reached a high blockheight but the recent UpdateTip
  # is replaying very low historical blocks, the daemon is effectively resuming a
  # full reindex/replay. Abort instead of wasting hours and exposing a bad template.
  [ -f "$DATADIR/debug.log" ] || return 1
  local prev="0" last="0"
  [ -f "$DATADIR/blockheight.txt" ] && prev="$(cat "$DATADIR/blockheight.txt" 2>/dev/null | tr -dc '0-9' || echo 0)"
  [ -n "$prev" ] || prev=0
  [ "$prev" -ge 1000000 ] 2>/dev/null || return 1
  last="$(tail -300 "$DATADIR/debug.log" 2>/dev/null | sed -nE 's/.*height=([0-9]+).*/\1/p' | tail -1)"
  [ -n "$last" ] || last=0
  [ -n "$last" ] || last=0
  [ "$last" -gt 0 ] 2>/dev/null || return 1
  # More than 100k blocks behind the last known template height during startup = not normal.
  [ "$last" -lt $((prev - 100000)) ] 2>/dev/null
}

sanitize_conf_no_reindex() {
  local conf="$DATADIR/bitcoinz.conf"
  [ -f "$conf" ] || return 0
  # Remove any old/debug reindex directives that may have survived from previous tests.
  sed -i -E '/^[[:space:]]*reindex[[:space:]]*=|^[[:space:]]*reindex-chainstate[[:space:]]*=/Id' "$conf" 2>/dev/null || true
}

abort_full_reindex() {
  local msg="FULL_REINDEX_BLOCKED: refusing to continue because BitcoinZ appears to be doing a full block reindex. This protects the template from multi-hour rebuilds. Set ALLOW_FULL_REINDEX=1 only for manual recovery."
  echo "template sync: $msg" >&2
  write_daemon_status "full_reindex_blocked" "$LAST_HEIGHT" "$LAST_HEIGHT" true 0 "blocked"
  echo "$msg" > "$DATADIR/full_reindex_blocked.txt" 2>/dev/null || true
  "$BTCZCLI" -datadir="$DATADIR" stop >/dev/null 2>&1 || true
  sleep 3
  pkill -f "bitcoinzd.*$DATADIR" >/dev/null 2>&1 || true
  while true; do sleep 3600; done
}

if [ ! -x "$BTCZD" ] || [ ! -x "$BTCZCLI" ]; then
  echo "[ERROR] bitcoinzd/bitcoinz-cli missing. Expected $BTCZD and $BTCZCLI." >&2
  debug_tail
  while true; do sleep 3600; done
fi

cat > "$DATADIR/bitcoinz.conf" <<CFG
# v245 template daemon config. Do not add server=1 by project policy.
rpcuser=${BTCZ_RPC_USER:-template}
rpcpassword=${BTCZ_RPC_PASSWORD:-templatepass}
rpcbind=127.0.0.1
rpcallowip=127.0.0.1
debug=0
printtoconsole=0
shrinkdebugfile=1
addnode=10.99.0.1
addnode=172.18.0.1
CFG
rm -f "$DATADIR/debug.log" "$DATADIR/db.log" 2>/dev/null || true
sanitize_conf_no_reindex

STOP_REQUESTED=0
trap 'STOP_REQUESTED=1; "$BTCZCLI" -datadir="$DATADIR" stop >/dev/null 2>&1 || true' TERM INT

REINDEX_ACTIVE=0
REINDEX_ALREADY_TRIED=0
LAST_HEIGHT=0

start_daemon() {
  local reindex="${1:-0}"
  local mode="normal"
  local args=("-datadir=$DATADIR" "-daemon")
  if [ "$reindex" = "1" ]; then
    if [ "${ALLOW_CHAINSTATE_REINDEX:-0}" != "1" ]; then
      echo "template sync: chainstate reindex requested but blocked by v53 safety (ALLOW_CHAINSTATE_REINDEX=0). Starting normal mode." >&2
      reindex=0
    fi
  fi
  if [ "$reindex" = "1" ]; then
    mode="reindex-chainstate"
    args+=("-reindex-chainstate")
    REINDEX_ACTIVE=1
    REINDEX_ALREADY_TRIED=1
  else
    REINDEX_ACTIVE=0
  fi
  write_daemon_status "starting" 0 0 true 0 "$mode"
  echo "BitcoinZ server starting ($mode)"
  "$BTCZD" "${args[@]}" || true
}

# Default: fast normal boot. Reindex is only used if explicitly requested or BitcoinZ asks for it.
if [ "${REINDEX_CHAINSTATE:-0}" = "1" ]; then
  start_daemon 1
else
  start_daemon 0
fi

while true; do
  if [ "$STOP_REQUESTED" = "1" ]; then
    write_daemon_status "stopped" "$LAST_HEIGHT" "$LAST_HEIGHT" false 1 "stopped"
    exit 0
  fi

  INFO="$($BTCZCLI -datadir="$DATADIR" getblockchaininfo 2>/tmp/btcz-cli.err || true)"
  if [ -z "$INFO" ]; then
    ERR="$(cat /tmp/btcz-cli.err 2>/dev/null || true)"
    echo "template sync: rpc not ready or temporarily unavailable: $ERR" >&2
    write_daemon_status "rpc_wait" "$LAST_HEIGHT" "$LAST_HEIGHT" true 0 "$([ "$REINDEX_ACTIVE" = "1" ] && echo reindex-chainstate || echo normal)"

    if [ "${ALLOW_FULL_REINDEX:-0}" != "1" ] && { full_reindex_detected || low_height_replay_detected; }; then
      abort_full_reindex
    fi

    # If daemon exited, decide whether a chainstate reindex is required.
    if ! pgrep -f "bitcoinzd" >/dev/null 2>&1; then
      echo "template sync: bitcoinzd is not running." >&2
      debug_tail
      if needs_chainstate_reindex && [ "$REINDEX_ALREADY_TRIED" = "0" ] && [ "${ALLOW_CHAINSTATE_REINDEX:-0}" = "1" ]; then
        echo "template sync: detected database rebuild request; restarting with -reindex-chainstate." >&2
        sleep 5
        start_daemon 1
      else
        echo "template sync: restarting normal daemon in 10 seconds." >&2
        sleep 10
        start_daemon "$REINDEX_ACTIVE"
      fi
    else
      sleep 10
    fi
    continue
  fi

  if [ "${ALLOW_FULL_REINDEX:-0}" != "1" ] && { full_reindex_detected || low_height_replay_detected; }; then
    abort_full_reindex
  fi

  HEIGHT="$(echo "$INFO" | jq -r '.blocks // 0')"
  HEADERS="$(echo "$INFO" | jq -r '.headers // .blocks // 0')"
  IB="$(echo "$INFO" | jq -r '.initialblockdownload // true')"
  VERIF="$(echo "$INFO" | jq -r '.verificationprogress // 0')"
  LAST_HEIGHT="$HEIGHT"

  echo "$HEIGHT" > "$DATADIR/blockheight.txt"
  write_daemon_status "syncing" "$HEIGHT" "$HEADERS" "$IB" "$VERIF" "$([ "$REINDEX_ACTIVE" = "1" ] && echo reindex-chainstate || echo normal)"
  echo "template sync: height=$HEIGHT headers=$HEADERS ibd=$IB progress=$VERIF mode=$([ "$REINDEX_ACTIVE" = "1" ] && echo reindex-chainstate || echo normal)"

  sleep 30
done
