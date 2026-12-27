#!/bin/bash
set -euo pipefail
SESSION_DIR="${SESSION_DIR:-/session}"
DATADIR="${BTCZ_DATADIR:-/root/.bitcoinz}"
BTCZCLI="${BTCZ_CLI:-/btcz-bin/bitcoinz-cli}"
LOGDIR="$SESSION_DIR/logs"
mkdir -p "$LOGDIR" "$DATADIR" "$SESSION_DIR/inbox" 2>/dev/null || true
log(){ printf '[%s] %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$*" >> "$LOGDIR/sensitive-purge.log" 2>/dev/null || true; }

if [ -e "$SESSION_DIR/shamir-manifest.json" ] && [ ! -e "$SESSION_DIR/shamir-settled" ]; then
  log "v303 protected wallet: purge refused"
  exit 93
fi
log "v251 sensitive purge start: removing old wallet/key material before daemon boot/new transaction"
# Stop any retained daemon before deleting wallet files.  This protects against
# reused debug-retained containers whose wallet.dat still contains imported WIFs.
if pgrep -x bitcoinzd >/dev/null 2>&1; then
  log "bitcoinzd running during purge; requesting stop"
  "$BTCZCLI" stop >> "$LOGDIR/sensitive-purge.log" 2>&1 || true
  for i in $(seq 1 30); do
    pgrep -x bitcoinzd >/dev/null 2>&1 || break
    sleep 1
  done
  if pgrep -x bitcoinzd >/dev/null 2>&1; then
    log "bitcoinzd still running; killing before wallet purge"
    pkill -x bitcoinzd >> "$LOGDIR/sensitive-purge.log" 2>&1 || true
    sleep 2
  fi
fi

# Wallet/private-key state must never survive into a new rescue transaction.
rm -f \
  "$DATADIR/wallet.dat" \
  "$DATADIR/wallet.dat".* \
  "$DATADIR/.walletlock" \
  "$DATADIR/.lock" \
  "$DATADIR/db.log" \
  "$DATADIR/debug.log" 2>/dev/null || true
# Berkeley DB environment logs can contain wallet pages; remove them only after daemon stopped.
rm -f "$DATADIR/database"/log.* "$DATADIR/database"/__db.* "$DATADIR/database"/LOCK 2>/dev/null || true

# Remove prior keyholder private key inbox and stale runtime state, but preserve plan/bootstrap/logs.
# Include hidden temporary files in the old inbox and abort on failure.
# This script is called only before SSH startup.
shopt -s dotglob nullglob
rm -rf -- "$SESSION_DIR/inbox"/* "$SESSION_DIR/keys" "$SESSION_DIR/keyholders"
shopt -u dotglob nullglob
rm -f \
  "$SESSION_DIR/opids.json" \
  "$SESSION_DIR/txids.json" \
  "$SESSION_DIR/debug-retained.json" \
  "$SESSION_DIR/ztemp.addr" \
  "$SESSION_DIR/z_balance.txt" \
  "$SESSION_DIR/z_after_return_balance.txt" \
  "$SESSION_DIR/direct-final.hex" \
  "$SESSION_DIR/direct-signed"*.json \
  "$SESSION_DIR/broadcast_error.json" 2>/dev/null || true
mkdir -p "$SESSION_DIR/inbox" "$SESSION_DIR/logs" "$SESSION_DIR/debug" 2>/dev/null || true
chmod 755 "$SESSION_DIR/inbox" 2>/dev/null || true
chmod 777 "$SESSION_DIR/logs" "$SESSION_DIR/debug" 2>/dev/null || true

# Reset status keyholder state if jq exists.  Do this before keys are entered;
# later keyholder uploads will mark received again.
if command -v jq >/dev/null 2>&1 && [ -s "$SESSION_DIR/status.json" ]; then
  tmp="$SESSION_DIR/status.json.v251.tmp"
  jq '.phase="ready_for_keys" | .keyholders={"k1":"-","k2":"-","k3":"-"} | .opids=[] | .txids=[] | .terminalLog=[] | .debugRetained=false | .debugReason="" | .purgeAllowed=false | .updatedAt=(now|todate)' "$SESSION_DIR/status.json" > "$tmp" 2>/dev/null && mv "$tmp" "$SESSION_DIR/status.json" || rm -f "$tmp"
fi
log "v251 sensitive purge complete"
