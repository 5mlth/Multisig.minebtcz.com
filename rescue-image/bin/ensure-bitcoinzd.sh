#!/bin/bash
set -euo pipefail
SESSION_DIR="${SESSION_DIR:-/session}"
DATADIR="${BTCZ_DATADIR:-/root/.bitcoinz}"
BTCZD="${BTCZD:-/btcz-bin/bitcoinzd}"
BTCZCLI="${BTCZ_CLI:-/btcz-bin/bitcoinz-cli}"
LOGDIR="$SESSION_DIR/logs"
mkdir -p "$LOGDIR" "$DATADIR"
log(){ printf '[%s] %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$*" >> "$LOGDIR/bitcoinzd-ensure.log"; }

# v264: a bootstrap-backed rescue must never start bitcoinzd before the host
# finished streaming the tar into /root/.bitcoinz.  Both entrypoint and watchdog
# may call this script, so this check is enforced here as the final safety gate.
BOOTSTRAP_REQUIRED="${BTCZ_BOOTSTRAP_REQUIRED:-0}"
BOOTSTRAP_MARKER="$SESSION_DIR/.bootstrap-extracted"
if [ "$BOOTSTRAP_REQUIRED" = "1" ]; then
  if [ ! -s "$BOOTSTRAP_MARKER" ]; then
    log "BOOTSTRAP_NOT_READY marker_missing=$BOOTSTRAP_MARKER; refusing daemon start"
    exit 74
  fi
  if [ ! -d "$DATADIR/blocks" ] || [ ! -d "$DATADIR/chainstate" ]; then
    log "BOOTSTRAP_NOT_READY extracted marker exists but blocks/chainstate missing; refusing daemon start"
    exit 74
  fi
fi

expected_bootstrap_height(){
  local e
  e="$(cat "$DATADIR/bootstrap-height.txt" "$DATADIR/blockheight.txt" 2>/dev/null | head -1 | tr -dc '0-9' || true)"
  [ -n "$e" ] || e=0
  printf '%s' "$e"
}

# v250: single-flight daemon ensure. entrypoint + watchdog may call this at the
# same time; without a lock they both start bitcoinzd and corrupt/lock the datadir.
LOCKDIR="$SESSION_DIR/locks"
LOCK="$LOCKDIR/bitcoinzd.ensure.lock"
mkdir -p "$LOCKDIR"
if ! mkdir "$LOCK" 2>/dev/null; then
  log "ensure-bitcoinzd v250 lock busy; waiting for existing ensure to finish/RPC to become ready"
  for i in $(seq 1 360); do
    if [ -x "$BTCZCLI" ] && "$BTCZCLI" getblockcount >/dev/null 2>&1; then
      h="$("$BTCZCLI" getblockcount 2>/dev/null || echo 0)"
      e="$(expected_bootstrap_height)"
      if [ "$BOOTSTRAP_REQUIRED" != "1" ] || [ "$e" -eq 0 ] || [ "$h" -ge "$e" ]; then
        log "ensure-bitcoinzd v264 existing ensure completed; RPC ready height=$h expected_bootstrap_height=$e"
        exit 0
      fi
      if [ "$i" -eq 1 ] || [ $((i % 15)) -eq 0 ]; then
        log "ensure-bitcoinzd v264 existing daemon still loading bootstrap height=$h expected=$e attempt=$i"
      fi
    fi
    [ ! -d "$LOCK" ] && break
    sleep 2
  done
  log "ensure-bitcoinzd v250 stale lock timeout; continuing after removing stale lock"
  rmdir "$LOCK" 2>/dev/null || true
  mkdir "$LOCK" 2>/dev/null || true
fi
cleanup_lock(){ rmdir "$LOCK" 2>/dev/null || true; }
trap cleanup_lock EXIT

# v241: the dedicated rescue image stores BitcoinZ binaries in /btcz-bin.
# Never rely on PATH or /usr/local/bin symlinks for daemon boot.
# Config is expected at /root/.bitcoinz/bitcoinz.conf via DATADIR.
BTCZD="/btcz-bin/bitcoinzd"
BTCZCLI="/btcz-bin/bitcoinz-cli"
export BTCZD BTCZCLI

log "ensure-bitcoinzd v264 start BTCZD=$BTCZD BTCZCLI=$BTCZCLI DATADIR=$DATADIR CONF=$DATADIR/bitcoinz.conf"
ls -la /btcz-bin >> "$LOGDIR/bitcoinzd-ensure.log" 2>&1 || true

if [ ! -f "$BTCZD" ] || [ ! -f "$BTCZCLI" ]; then
  log "ERROR missing bitcoinzd/bitcoinz-cli in /btcz-bin"
  exit 75
fi
if [ ! -x "$BTCZD" ] || [ ! -x "$BTCZCLI" ]; then
  log "ERROR bitcoinzd/bitcoinz-cli not executable in /btcz-bin"
  exit 75
fi

# v242: do not rsync/copy the template chain at daemon boot.
# The bootstrap/chain data is prepared by the package/deploy flow; bitcoinzd
# validates and naturally syncs any missing blocks itself.
mkdir -p "$DATADIR"

# v287 inbox fix: startup purge is owned by entrypoint.sh.
# The bootstrap may finish after sshd starts. Never remove the inbox or
# wallet here: keyholders may already have submitted their keys.

# Stale locks from copied templates or crashed test containers make bitcoinzd exit immediately.
rm -f "$DATADIR/.lock" "$DATADIR/.walletlock" "$DATADIR/debug.log" "$DATADIR/db.log" 2>/dev/null || true
mkdir -p "$DATADIR"

# v284: the rescue daemon must launch with a completely empty bitcoinz.conf.
# Truncate it immediately before the stale-process check/start so no RPC or
# inherited template settings can survive into this daemon boot.
mkdir -p "$DATADIR"
: > "$DATADIR/bitcoinz.conf"
chmod 600 "$DATADIR/bitcoinz.conf" 2>/dev/null || true
log "RESCUE_BITCOINZ_CONF_EMPTY_V284 path=$DATADIR/bitcoinz.conf bytes=0"

# If a stale process exists but RPC is dead, stop/kill it before a clean boot.
if pgrep -x bitcoinzd >/dev/null 2>&1; then
  if "$BTCZCLI" getblockcount >/dev/null 2>&1; then
    h="$($BTCZCLI getblockcount 2>/dev/null || echo 0)"
    e="$(expected_bootstrap_height)"
    if [ "$BOOTSTRAP_REQUIRED" != "1" ] || [ "$e" -eq 0 ] || [ "$h" -ge "$e" ]; then
      log "bitcoinzd already running and RPC ready height=$h expected_bootstrap_height=$e"
      exit 0
    fi
    log "BOOTSTRAP_CHAIN_BELOW_EXPECTED running_height=$h expected=$e; stopping premature daemon"
  fi
  log "stale bitcoinzd process found but RPC not ready; requesting stop/kill"
  "$BTCZCLI" stop >> "$LOGDIR/bitcoinzd-ensure.log" 2>&1 || true
  sleep 3
  pkill -x bitcoinzd >> "$LOGDIR/bitcoinzd-ensure.log" 2>&1 || true
  sleep 2
fi

log "starting bitcoinzd from absolute path with default root datadir: $BTCZD"
(
  cd /root
  "$BTCZD"
) >> "$LOGDIR/bitcoinzd-start.log" 2>&1 &

sleep 2
RC=0
log "bitcoinzd start launched in background"
if [ "$RC" -ne 0 ]; then
  log "ERROR bitcoinzd start command failed rc=$RC"
  tail -120 "$LOGDIR/bitcoinzd-start.log" >> "$LOGDIR/bitcoinzd-ensure.log" 2>/dev/null || true
  exit 76
fi

EXPECTED_HEIGHT="$(expected_bootstrap_height)"
for i in $(seq 1 360); do
  if pgrep -x bitcoinzd >/dev/null 2>&1 && "$BTCZCLI" getblockcount >/dev/null 2>&1; then
    h="$($BTCZCLI getblockcount 2>/dev/null || echo 0)"
    p="$($BTCZCLI getconnectioncount 2>/dev/null || echo 0)"
    if [ "$BOOTSTRAP_REQUIRED" = "1" ] && [ "$EXPECTED_HEIGHT" -gt 0 ] && [ "$h" -lt "$EXPECTED_HEIGHT" ]; then
      if [ "$i" -eq 1 ] || [ $((i % 15)) -eq 0 ]; then
        log "BOOTSTRAP_LOADING current_height=$h expected=$EXPECTED_HEIGHT attempt=$i"
      fi
    else
      log "bitcoinzd RPC ready height=$h expected_bootstrap_height=$EXPECTED_HEIGHT peers=$p"
      if [ -f "$SESSION_DIR/logs/error.log" ] && grep -qi "bitcoinzd did not become RPC-ready" "$SESSION_DIR/logs/error.log" 2>/dev/null; then : > "$SESSION_DIR/logs/error.log"; fi
      exit 0
    fi
  fi
  if ! pgrep -x bitcoinzd >/dev/null 2>&1; then
    log "bitcoinzd process not visible yet attempt=$i"
  fi
  sleep 2
done
if [ "$BOOTSTRAP_REQUIRED" = "1" ] && [ "$EXPECTED_HEIGHT" -gt 0 ]; then
  CURRENT_HEIGHT="$($BTCZCLI getblockcount 2>/dev/null || echo 0)"
  log "BOOTSTRAP_CHAIN_CORRUPTED_OR_NOT_LOADED current=$CURRENT_HEIGHT expected=$EXPECTED_HEIGHT"
fi
log "ERROR bitcoinzd did not become ready"
{
  echo '--- /btcz-bin ---'; ls -la /btcz-bin 2>/dev/null || true
  echo '--- bitcoinzd-start.log ---'; tail -160 "$LOGDIR/bitcoinzd-start.log" 2>/dev/null || true
  echo '--- bitcoinz.conf ---'; sed -E 's/(rpcpassword=).*/\1***MASKED***/' "$DATADIR/bitcoinz.conf" 2>/dev/null || true
  echo '--- daemon debug log disabled by v245 ---'
  echo '--- ps ---'; ps aux || true
} >> "$LOGDIR/bitcoinzd-ensure.log" 2>&1
exit 76
