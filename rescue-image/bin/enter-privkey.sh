#!/bin/bash
set -euo pipefail
KH="${1:?keyholder missing}"
SESSION_DIR="${SESSION_DIR:-/session}"
PLAN_FILE="$SESSION_DIR/plan.json"
PIN_FILE="$SESSION_DIR/reset.pin"
INBOX_DIR="$SESSION_DIR/inbox/$KH"
# v88: single SSH user mode can receive multiple BTCZ private keys through the same
# keyholder login. Store each submitted privkey as a separate one-shot file instead
# of overwriting /inbox/keyholder/privkey. The signer will de-duplicate and consume
# the first REQUIRED valid keys. Legacy k1/k2/k3 paths remain supported.
if [ "$KH" = "keyholder" ]; then
  KEYS_DIR="$INBOX_DIR/keys"
  OUT="$KEYS_DIR/privkey-$(date +%s%N)-$$"
else
  KEYS_DIR="$INBOX_DIR"
  OUT="$INBOX_DIR/privkey"
fi
LOGDIR="$SESSION_DIR/logs"
LOG="$LOGDIR/keyholder-$KH.log"
STATE_FILE="$INBOX_DIR/state.json"
CONNECTED_FILE="$INBOX_DIR/connected.json"
DISCONNECTED_FILE="$INBOX_DIR/disconnected.json"
HASH="" # v262 safe default for early trap paths

# v261: SSH keyholder sessions may start before the inbox tree exists after
# package/bootstrap resets. Create the slot directory before any trap can write
# connected/disconnected/state files. This prevents login aborts like:
#   /session/inbox/k2/disconnected.json: No such file or directory
mkdir -p "$SESSION_DIR/inbox" "$INBOX_DIR" "${KEYS_DIR:-$INBOX_DIR}" "$LOGDIR" 2>/dev/null || true
chmod 755 "$SESSION_DIR/inbox" 2>/dev/null || true
chmod 700 "$INBOX_DIR" 2>/dev/null || true

write_kh_state(){
  local state="$1" reason="${2:-}"
  mkdir -p "$INBOX_DIR" "${KEYS_DIR:-$INBOX_DIR}" "$LOGDIR" 2>/dev/null || true
  printf '{"keyholder":"%s","state":"%s","reason":"%s","updatedAt":"%s","planHash":"%s"}\n' "$KH" "$state" "$reason" "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$HASH" > "$STATE_FILE" 2>/dev/null || true
  chmod 600 "$STATE_FILE" 2>/dev/null || true
}

mark_disconnected(){
  local reason="${1:-disconnect}"
  mkdir -p "$INBOX_DIR" "$LOGDIR" 2>/dev/null || true
  chmod 700 "$INBOX_DIR" 2>/dev/null || true
  if [ ! -f "$OUT" ] && [ ! -f "$INBOX_DIR/receipt.json" ]; then
    printf '{"keyholder":"%s","state":"disconnected","reason":"%s","updatedAt":"%s","planHash":"%s"}\n' "$KH" "$reason" "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$HASH" > "$DISCONNECTED_FILE" 2>/dev/null || true
    chmod 600 "$DISCONNECTED_FILE" 2>/dev/null || true
    write_kh_state disconnected "$reason"
    /rescue/bin/write-status.sh waiting_keys running >/dev/null 2>&1 || true
  fi
}
REVIEW_TTY=''
restore_review_tty(){ if [ -n "$REVIEW_TTY" ]; then stty "$REVIEW_TTY" 2>/dev/null || true; fi; }
trap 'mark_disconnected ssh_session_closed; restore_review_tty' EXIT

jqr(){
  local filter="$1" default="${2:-}"
  if [ ! -r "$PLAN_FILE" ]; then printf '%s' "$default"; return 0; fi
  jq -r "$filter // \"$default\"" "$PLAN_FILE" 2>/dev/null || printf '%s' "$default"
}

source /rescue/bin/keyholder-review.sh
REVIEW_DIGEST="$(review_plan_digest)" || exit 1
HASH="$(jqr '.planHash' "$(cat "$SESSION_DIR/plan.hash" 2>/dev/null || true)")"
MODE="$(jqr '.rescueMode // .type' '')"
# Normal coinbase deposits wait in the existing per-slot RAM directory, not on the host.
if [[ "$MODE" = coinbase_production || "$MODE" = coinbase_rescue ]]; then
  case "$KH" in k1|k2|k3) OUT="/dev/shm/btcz-shamir/$KH/privkey";; *) exit 1;; esac
fi
REQUIRED="$(jqr '.required' '?')"
TOTAL="$(jqr '.total' '?')"
SOURCE="$(jqr '.transactionPolicy.source // .t3Source' '')"
T3="$(jqr '.t3Source // .transactionPolicy.source' '')"
T3RETURN="$(jqr '.t3Return // .transactionPolicy.destination // .t3Source // .transactionPolicy.source' '')"
DEST="$(jqr '.transactionPolicy.destination // .t3Return // .t3Source' '')"
DESTTYPE="$(jqr '.transactionPolicy.destinationType' '')"
REQAMT="$(jqr '.feePolicy.requestedAmountBtcz // .transactionPreview.returnAmount' 'ALL_MINUS_AUTO_FEE')"
SCAN="$(jqr '.scanFromHeight // .transactionPreview.scanFromHeight' '0')"
MINFEE="$(jqr '.feePolicy.minAutoFeeBtcz // .transactionPreview.minAutoFeeBtcz' '')"
MAXFEE="$(jqr '.feePolicy.maxFeeBtcz // .transactionPreview.maxFeeBtcz' '')"
POLICY="$(jqr '.transactionPolicy.description' '')"
PIN="$(cat "$PIN_FILE" 2>/dev/null | tr -d '\r\n ' || true)"
ESTBYTES="$(jqr '.feePolicy.estimatedTxBytes // .transactionPreview.estimatedTxBytes' '')"
INPUTS="$(jqr '.feePolicy.estimatedInputCount // .transactionPreview.estimatedInputCount // .feePolicy.utxoEstimate.inputCount' '')"
SRCAMT="$(jqr '.feePolicy.estimatedSourceAmountBtcz // .transactionPreview.utxoEstimate.amount' '')"


required_missing=0
for val in "$HASH" "$MODE" "${T3:-$SOURCE}" "$DEST" "$PIN"; do
  if [ -z "$val" ] || [ "$val" = "null" ] || [ "$val" = "{}" ]; then
    required_missing=1
  fi
done

if [ ! -d "$INBOX_DIR" ]; then
  echo "Setup error: inbox directory missing for ${KH}: $INBOX_DIR"
  echo "Ask operator to restart rescue with v48+ session mount/permissions."
  exit 1
fi
if [ ! -w "$INBOX_DIR" ]; then
  echo "Setup error: inbox directory not writable for ${KH}: $INBOX_DIR"
  ls -ld "$SESSION_DIR" "$SESSION_DIR/inbox" "$INBOX_DIR" 2>/dev/null || true
  exit 1
fi
mkdir -p "$LOGDIR" 2>/dev/null || true
umask 077
if [ "$KH" != keyholder ]; then
  exec 8>"$INBOX_DIR/session.lock"
  flock -n 8 || { echo "This keyholder already has an active session."; exit 1; }
fi
{
  echo "[$(date -Is)] start keyholder=$KH user=$(id -un) uid=$(id -u) session=$SESSION_DIR inbox=$INBOX_DIR plan_readable=$(test -r "$PLAN_FILE" && echo yes || echo no) pin_readable=$(test -r "$PIN_FILE" && echo yes || echo no)"
} >> "$LOG" 2>/dev/null || true

# v75: expose live SSH state in the Web UI.
printf '{"keyholder":"%s","state":"connected","connectedAt":"%s","planHash":"%s"}\n' "$KH" "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$HASH" > "$CONNECTED_FILE" 2>/dev/null || true
chmod 600 "$CONNECTED_FILE" 2>/dev/null || true
rm -f "$DISCONNECTED_FILE" 2>/dev/null || true
write_kh_state connected ssh_login
/rescue/bin/write-status.sh waiting_keys running >/dev/null 2>&1 || true

clear || true

if [ "$required_missing" = "1" ]; then
  missing=""
  [ -n "$HASH" ] && [ "$HASH" != "null" ] && [ "$HASH" != "{}" ] || missing="$missing planHash"
  [ -n "$MODE" ] && [ "$MODE" != "null" ] && [ "$MODE" != "{}" ] || missing="$missing mode"
  [ -n "${T3:-$SOURCE}" ] && [ "${T3:-$SOURCE}" != "null" ] && [ "${T3:-$SOURCE}" != "{}" ] || missing="$missing source"
  [ -n "$DEST" ] && [ "$DEST" != "null" ] && [ "$DEST" != "{}" ] || missing="$missing destination"
  [ -n "$PIN" ] && [ "$PIN" != "null" ] && [ "$PIN" != "{}" ] || missing="$missing reset.pin"
  echo ""
  echo "REFUSÉ: informations de transaction/PIN incomplètes. Aucun dépôt de clé accepté."
  echo "Debug non secret: missing=${missing:-unknown}, plan_readable=$(test -r "$PLAN_FILE" && echo yes || echo no), pin_readable=$(test -r "$PIN_FILE" && echo yes || echo no), session=$SESSION_DIR"
  echo "[$(date -Is)] refused incomplete plan info missing='$missing' hash='$HASH' mode='$MODE' source='${T3:-$SOURCE}' dest='$DEST' pin_len=${#PIN}" >> "$LOG" 2>/dev/null || true
  sleep 3
  exit 1
fi

if [ "$KH" != "keyholder" ] && [ -f "$OUT" ] && [ ! -f /run/btcz-shamir-recovery ]; then
  echo "A key is already deposited for ${KH}. Session closed."
  echo "[$(date -Is)] already deposited" >> "$LOG" 2>/dev/null || true
  sleep 2
  exit 0
fi

# Disable echo before rendering any review prompts; fail closed on TTY error.
if [ -t 0 ]; then
  REVIEW_TTY="$(stty -g)" || exit 1
  stty -echo || exit 1
fi
# v299: same dashboard before private input, no background readers.
if ! review_confirm; then
  echo "Review cancelled or plan changed/inconsistent. No key accepted."
  exit 1
fi
if [ "$MODE" = coinbase_production ] || [ "$MODE" = coinbase_rescue ]; then
  [ -t 0 ] || { echo "A private SSH terminal is required."; exit 1; }
  case "$KH" in k1|k2|k3) ;; *) exit 1;; esac
  if [ -f /run/btcz-shamir-recovery ] || jq -e '.zwalletMode=="verify" or .zwalletMode=="return"' "$PLAN_FILE" >/dev/null; then
    python3 /rescue/bin/shamir-recovery.py submit "$KH" || exit 1
    AUTH_FILE="/home/${SSH_KEYHOLDER_USER:-keyholder}/.ssh/authorized_keys"
    (
      flock -x 9
      grep -v "keyholder-session.sh ${KH}" "$AUTH_FILE" > "${AUTH_FILE}.tmp.$$" 2>/dev/null || true
      chmod 600 "${AUTH_FILE}.tmp.$$"
      mv -f "${AUTH_FILE}.tmp.$$" "$AUTH_FILE"
    ) 9>"${AUTH_FILE}.lock"
    echo "Recovery fragment received. Session closed."
    exit 0
  fi
  if ! review_local_backup_ready; then
    review_backup_screen
    if [ "$(jq -r '.kind // "new"' "$SESSION_DIR/shamir-manifest.json")" = reuse ]; then
      python3 /rescue/bin/shamir-recovery.py submit "$KH" || exit 1
    else
      python3 /rescue/bin/shamir-recovery.py offer "$KH" || exit 1
    fi
  fi
  review_local_backup_ready || { echo "Your backup or plan is not valid. No T1 key accepted."; exit 1; }
  echo "Your fragment is validated. You can submit your T1 key now; no need to wait for other keyholders."
  # Flush only premature input before showing the private-key prompt.
  python3 -c 'import sys, termios; termios.tcflush(sys.stdin.fileno(), termios.TCIFLUSH)' || exit 1
fi
review_deposit_screen
IFS= read -rs PRIVKEY || {
  echo
  echo "No input received."
  echo "[$(date -Is)] read failed/no input" >> "$LOG" 2>/dev/null || true
  mark_disconnected no_input
  exit 1
}
echo
if ! review_plan_unchanged || { [[ "$MODE" = coinbase_production || "$MODE" = coinbase_rescue ]] && ! review_local_backup_ready; }; then
  unset PRIVKEY
  echo "Plan or wallet authorization changed during input. Key refused; reconnect and verify again."
  exit 1
fi
PRIVKEY="$(printf "%s" "$PRIVKEY" | tr -d '\r\n\t ')"
if [ -z "${PRIVKEY}" ]; then
  echo "Empty key refused."
  echo "[$(date -Is)] empty refused" >> "$LOG" 2>/dev/null || true
  mark_disconnected empty_key
  exit 1
fi
if [ ${#PRIVKEY} -lt 20 ]; then
  echo "Key too short; refused."
  echo "[$(date -Is)] too short len=${#PRIVKEY}" >> "$LOG" 2>/dev/null || true
  mark_disconnected key_too_short
  exit 1
fi

TMP="${OUT}.tmp.$$"
# A signal or write error must not leave a partially written pending key.
trap 'rm -f -- "${TMP:-}"; mark_disconnected ssh_session_closed; restore_review_tty' EXIT
printf "%s\n" "$PRIVKEY" > "$TMP"
unset PRIVKEY
chmod 600 "$TMP"
chown "$(id -un):$(id -gn)" "$TMP" 2>/dev/null || true
KEY_BYTES="$(wc -c < "$TMP" | tr -d ' ')"
mv -f "$TMP" "$OUT"
sync "$OUT" 2>/dev/null || true
if [[ "$MODE" = coinbase_production || "$MODE" = coinbase_rescue ]] && ! review_local_backup_ready; then
  rm -f -- "$OUT"
  echo "Wallet operation refused or plan changed. Key discarded."
  exit 1
fi

RECEIPT_FILE="$INBOX_DIR/receipt.json"
if [ "$KH" = "keyholder" ]; then RECEIPT_FILE="$INBOX_DIR/receipt-$(basename "$OUT").json"; fi
printf '{"keyholder":"%s","receivedAt":"%s","bytes":%s,"planHash":"%s","file":"%s"}\n' "$KH" "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$KEY_BYTES" "$HASH" "$(basename "$OUT")" > "$RECEIPT_FILE" 2>/dev/null || true
chmod 600 "$RECEIPT_FILE" 2>/dev/null || true
write_kh_state received privkey_deposited
rm -f "$DISCONNECTED_FILE" 2>/dev/null || true

AUTH_FILE="/home/${SSH_KEYHOLDER_USER:-keyholder}/.ssh/authorized_keys"
if [ -f "$AUTH_FILE" ] && [ "$KH" != "keyholder" ]; then
  # Legacy mode: revoke only the pubkey that mapped to this internal keyholder id.
  (
    flock -x 9
    grep -v "keyholder-session.sh ${KH}" "$AUTH_FILE" > "${AUTH_FILE}.tmp.$$" 2>/dev/null || true
    chmod 600 "${AUTH_FILE}.tmp.$$"
    mv -f "${AUTH_FILE}.tmp.$$" "$AUTH_FILE"
  ) 9>"${AUTH_FILE}.lock"
  rm -f "/dev/shm/btcz-shamir/$KH/offer" 2>/dev/null || true
fi

/rescue/bin/write-status.sh waiting_keys running || true
# v244: immediately trigger/verify the coinbase executor when all 3 BTCZ privkeys are present.
# The watchdog is still the real executor; this prevents a received-key state from staying stuck at waiting_keys.
/rescue/bin/trigger-coinbase-flow.sh >/dev/null 2>&1 || true

echo "[$(date -Is)] deposited file=$OUT bytes=$KEY_BYTES" >> "$LOG" 2>/dev/null || true
echo "Clé reçue pour ${KH}. Accès SSH révoqué. Session fermée."
if [[ "$MODE" = coinbase_production || "$MODE" = coinbase_rescue ]]; then
  echo "Your submission is complete. Processing starts only after all 3 backups and keys are verified."
fi
sleep 2
exit 0
