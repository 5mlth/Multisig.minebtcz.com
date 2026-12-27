#!/bin/bash
set -euo pipefail
SESSION_DIR="${SESSION_DIR:-/session}"
DATADIR="${BTCZ_DATADIR:-/root/.bitcoinz}"
BTCZCLI="${BTCZ_CLI:-/btcz-bin/bitcoinz-cli}"
SCAN_FROM="${1:-0}"
FLAG="$SESSION_DIR/rescan.active"
STATUS="$SESSION_DIR/status.json"
START_TS="$(date +%s)"
touch "$FLAG"
while [ -f "$FLAG" ]; do
  TARGET="$($BTCZCLI -datadir="$DATADIR" getblockchaininfo 2>/dev/null | jq -r '.blocks // 0' 2>/dev/null || echo 0)"
  [ "${TARGET:-0}" -gt 0 ] || TARGET="$SCAN_FROM"
  # BTCZ does not expose wallet rescan height through RPC. Prefer debug.log hints, fallback to time-based heartbeat capped at 95%.
  HINT="$(grep -aEo 'height[= :]+[0-9]+' "$DATADIR/debug.log" 2>/dev/null | tail -1 | grep -Eo '[0-9]+' || true)"
  NOW="$(date +%s)"; ELAPSED=$((NOW-START_TS))
  if [ -n "$HINT" ] && [ "$HINT" -ge "$SCAN_FROM" ] 2>/dev/null; then
    CUR="$HINT"
    PCT="$(awk -v c="$CUR" -v s="$SCAN_FROM" -v t="$TARGET" 'BEGIN{if(t<=s){p=100}else{p=(c-s)*100/(t-s)}; if(p<0)p=0; if(p>99)p=99; printf "%.1f", p}')"
  else
    PCT="$(awk -v e="$ELAPSED" 'BEGIN{p=(e/1800)*95; if(p<1)p=1; if(p>95)p=95; printf "%.1f", p}')"
    CUR="$(awk -v s="$SCAN_FROM" -v t="$TARGET" -v p="$PCT" 'BEGIN{printf "%d", s + ((t-s)*p/100)}')"
  fi
  ETA="$(awk -v e="$ELAPSED" -v p="$PCT" 'BEGIN{if(p>0){eta=e*(100-p)/p; if(eta<0)eta=0}else eta=0; printf "%d", eta}')"
  TMP="$STATUS.rescan.$$"
  jq --argjson cur "${CUR:-0}" --argjson tgt "${TARGET:-0}" --argjson from "${SCAN_FROM:-0}" --argjson pct "${PCT:-0}" --argjson eta "${ETA:-0}" \
    '.rescan={active:true,fromHeight:$from,currentHeight:$cur,targetHeight:$tgt,percent:$pct,etaSeconds:$eta,message:"Wallet rescan in progress. This can take 2 to 30 minutes depending on scan height, disk/CPU and shielded wallet checks."}' \
    "$STATUS" > "$TMP" 2>/dev/null && cat "$TMP" > "$STATUS" || true
  rm -f "$TMP" 2>/dev/null || true
  sleep 5
done
TMP="$STATUS.rescan.done.$$"
jq '.rescan.active=false | .rescan.percent=100 | .rescan.message="Rescan completed or import finished."' "$STATUS" > "$TMP" 2>/dev/null && cat "$TMP" > "$STATUS" || true
rm -f "$TMP" 2>/dev/null || true
