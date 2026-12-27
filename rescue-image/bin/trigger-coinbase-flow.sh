#!/bin/bash
set -euo pipefail
SESSION_DIR="${SESSION_DIR:-/session}"
PLAN="$SESSION_DIR/plan.json"
LOGDIR="$SESSION_DIR/logs"
mkdir -p "$LOGDIR" "$SESSION_DIR/debug" 2>/dev/null || true
log(){ printf '[%s] %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$*" >> "$LOGDIR/coinbase-trigger.log" 2>/dev/null || true; }
json_log(){
  local event="$1" msg="$2" extra="${3:-{}}" ts safe
  ts="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
  if printf '%s' "$extra" | jq -e . >/dev/null 2>&1; then safe="$(printf '%s' "$extra" | jq -c .)"; else safe="$(jq -cn --arg raw "$extra" '{raw:$raw}')"; fi
  jq -cn --arg ts "$ts" --arg event "$event" --arg msg "$msg" --argjson extra "$safe" '{ts:$ts,event:$event,message:$msg,extra:$extra}' >> "$SESSION_DIR/debug/terminal.log.jsonl" 2>/dev/null || true
}
count_keys(){ find "$SESSION_DIR/inbox" -maxdepth 5 -type f \( -name privkey -o -name 'privkey-*' \) 2>/dev/null | wc -l | tr -d ' '; }
MODE="$(jq -r '.rescueMode // .type // "coinbase_production"' "$PLAN" 2>/dev/null || echo coinbase_production)"
[ "$MODE" = "coinbase_rescue" ] && MODE="coinbase_production"
# v303 coinbase watchdog is supervised by root and checks all fragment receipts.
[ "$MODE" != coinbase_production ] || exit 0
REQ="$(jq -r '.required // 2' "$PLAN" 2>/dev/null || echo 2)"
[ "$MODE" = "coinbase_production" ] && REQ=3
C="$(count_keys)"
log "trigger check mode=$MODE keys=$C required=$REQ"
if [ "${C:-0}" -lt "${REQ:-3}" ] 2>/dev/null; then
  /rescue/bin/write-status.sh waiting_keys running >/dev/null 2>&1 || true
  exit 0
fi
printf '{"keys":%s,"required":%s,"mode":"%s","triggeredAt":"%s"}\n' "$C" "$REQ" "$MODE" "$(date -u +%Y-%m-%dT%H:%M:%SZ)" > "$SESSION_DIR/keys-ready.trigger.json" 2>/dev/null || true
/rescue/bin/write-status.sh keys_ready running >/dev/null 2>&1 || true
json_log "keys_ready_trigger" "Required BTCZ private keys received; coinbase executor may continue." "$(jq -cn --arg mode "$MODE" --arg keys "$C" --arg required "$REQ" '{mode:$mode,keys:($keys|tonumber),required:($required|tonumber)}')"
# The entrypoint normally has a watchdog supervisor. If it is missing, start one.
# Do not spawn duplicates when the supervisor/watchdog is already alive.
if pgrep -af '/rescue/bin/rescue-watchdog.sh' >/dev/null 2>&1; then
  log "watchdog already running; not starting duplicate"
  exit 0
fi
log "watchdog not found; starting one-shot rescue-watchdog"
nohup /bin/bash /rescue/bin/rescue-watchdog.sh >> "$LOGDIR/watchdog-triggered.log" 2>&1 &
exit 0
