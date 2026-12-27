#!/usr/bin/env bash
set -euo pipefail

PROJECT_DIR="${BTCZ_MULTISIG_DIR:-/opt/btcz-multisig-docker}"
API_URL="${BTCZ_MULTISIG_API_URL:-http://127.0.0.1:3000}"
KEYHOLDER_ID="$(printf '%s' "${1:-UNKNOWN}" | tr '[:lower:]' '[:upper:]' | tr -cd 'A-Z0-9_')"
KEYS_DIR="$PROJECT_DIR/keys"
START_USER="${BTCZ_START_GATE_USER:-btcz-rescue-start}"
TEST_USER="${BTCZ_TEST_GATE_USER:-btcz-rescue-test}"
AUTH_KEYS="/home/${START_USER}/.ssh/authorized_keys"
TEST_AUTH="/home/${TEST_USER}/.ssh/authorized_keys"
ROTATE_DIR="$PROJECT_DIR/data/ssh-rotate/$KEYHOLDER_ID"
QUORUM_DIR="$PROJECT_DIR/data/quorum-upload"
PORTAL_DIR="$PROJECT_DIR/data/ssh-portal/$KEYHOLDER_ID"
PUBLIC_BASE_URL="$(sed -n 's/^BTCZ_PUBLIC_BASE_URL=//p' "$PROJECT_DIR/data/public-streams.env" 2>/dev/null | tr -d '"' | tail -n1)"
PUBLIC_BASE_URL="${PUBLIC_BASE_URL:-https://multisig.example.invalid}"
PUBLIC_HOST="${PUBLIC_BASE_URL#https://}"
export BTCZ_PUBLIC_BASE_URL="$PUBLIC_BASE_URL"
HUB_URL="$PUBLIC_BASE_URL/keyholder/$KEYHOLDER_ID"

cd "$PROJECT_DIR"

# BTCZ_CHAT_MENU_V1 — integrated natively in V334
# V334: capture the authenticated key fingerprint at login; a key rotation
# invalidates chat tickets from this already-open SSH session.
CHAT_LOGIN_FP="$(python3 /opt/btcz-multisig-chat/issue-ticket.py --fingerprint "$KEYHOLDER_ID" 2>/dev/null || true)"

# v310: reject new jail connections during an installation, including key tests.
if [[ -e /run/lock/btcz-rescue-maintenance.lock ]]; then
  exec 7</run/lock/btcz-rescue-maintenance.lock
  flock -sn 7 || { echo 'Installation maintenance in progress; reconnect later.'; exit 75; }
  flock -u 7
  exec 7<&-
fi

# v307: keep a shared lock for the entire coordinator session.
if [[ -e /run/lock/btcz-rescue-install.lock ]]; then
  exec 8</run/lock/btcz-rescue-install.lock
  flock -sn 8 || { echo 'Installation maintenance in progress; reconnect later.'; exit 75; }
fi

PUBLIC_ENV_FILE="$PROJECT_DIR/data/public-streams.env"
ENV_FILE="$PUBLIC_ENV_FILE"
[ -r "$PUBLIC_ENV_FILE" ] || ENV_FILE="/dev/null"
export BTCZ_ENV_FILE="$ENV_FILE"

read_env() {
  python3 - "$1" <<'PY'
import sys
key=sys.argv[1]
import os
try: lines=open(os.environ.get('BTCZ_ENV_FILE','.env'), errors='replace').read().splitlines()
except Exception: sys.exit(0)
for raw in lines:
    line=raw.strip()
    if not line or line.startswith('#') or '=' not in line: continue
    k,v=line.split('=',1)
    if k.strip()!=key: continue
    v=v.strip()
    if len(v)>=2 and ((v[0]==v[-1]=='"') or (v[0]==v[-1]=="'")): v=v[1:-1]
    print(v); break
PY
}

clean_pubkey() {
  python3 -c '
import sys,re
s=" ".join(sys.stdin.read().replace("\r"," ").replace("\n"," ").split())
parts=s.split()
if len(parts)<2 or parts[0] not in ("ssh-ed25519","ssh-rsa","ecdsa-sha2-nistp256","ecdsa-sha2-nistp384","ecdsa-sha2-nistp521") or not re.match(r"^[A-Za-z0-9+/=]+$", parts[1]):
    sys.exit(1)
print(" ".join(parts[:3]) if len(parts)>=3 else " ".join(parts[:2]))
'
}

key_file_for() {
  case "$1" in
    HOLDER1) echo "$KEYS_DIR/btcz_rescue_k1.pub" ;;
    HOLDER2) echo "$KEYS_DIR/btcz_rescue_k2.pub" ;;
    HOLDER3) echo "$KEYS_DIR/btcz_rescue_k3.pub" ;;
    HOLDER4) echo "$KEYS_DIR/btcz_rescue_k4.pub" ;;
    HOLDER5) echo "$KEYS_DIR/btcz_rescue_k5.pub" ;;
    HOLDER6) echo "$KEYS_DIR/btcz_rescue_k6.pub" ;;
    *) echo "$KEYS_DIR/${1}.pub" ;;
  esac
}

safe_kill_pin() {
  local pin=""
  pin="$(jq -r '.resetPin // .pin // empty' data/rescue/current-session.json 2>/dev/null || true)"
  [ -n "$pin" ] || pin="$(find data/rescue/sessions -name reset.pin -type f -printf '%T@ %p\n' 2>/dev/null | sort -nr | head -1 | cut -d' ' -f2- | xargs -r cat 2>/dev/null || true)"
  printf '%s' "${pin:-not available}"
}

api_post_json() {
  local path="$1" body="$2"
  curl -fsS -X POST "$API_URL$path" -H 'Content-Type: application/json' -d "$body"
}

api_prepare_rescue_with_retry() {
  local body="$1" mode="$2" out="$3" attempt=1 max_attempts=60 http tmp err retryable
  tmp="${out}.tmp"
  err="${out}.err"
  while [ "$attempt" -le "$max_attempts" ]; do
    rm -f "$tmp" "$err" 2>/dev/null || true
    http="$(curl -sS -o "$tmp" -w '%{http_code}' -X POST "$API_URL/api/rescue/prepare" -H 'Content-Type: application/json' -d "$body" 2>"$err" || true)"
    if [ "$http" = "200" ]; then
      mv "$tmp" "$out"
      rm -f "$err" 2>/dev/null || true
      return 0
    fi
    retryable="$(python3 - "$tmp" <<'PYR' 2>/dev/null || true
import json,sys
try:
    j=json.load(open(sys.argv[1]))
except Exception:
    print('')
else:
    print('1' if j.get('retryable') else '')
PYR
)"
    if [ "$mode" = "coinbase_production" ] && { [ "$retryable" = "1" ] || [ "$http" = "500" ] || [ "$http" = "503" ]; }; then
      echo "RPC_RESCAN_IN_PROGRESS: waiting for RPC resync response... attempt $attempt/$max_attempts http=$http"
      if [ -s "$tmp" ]; then
        python3 - "$tmp" <<'PYR' 2>/dev/null || cat "$tmp"
import json,sys
try: j=json.load(open(sys.argv[1]))
except Exception: sys.exit(1)
msg=j.get('error') or j.get('message') or ''
phase=j.get('phase') or ''
if phase: print('  phase:', phase)
if msg: print('  rpc:', msg)
PYR
      fi
      sleep 10
      attempt=$((attempt+1))
      continue
    fi
    echo "ERROR: prepare rescue failed http=$http" >&2
    jq -r '(.error // "PREPARE_FAILED") | if type=="string" and test("^[A-Z0-9_]{1,100}$") then . else "PREPARE_FAILED" end' "$tmp" > "$dashboard_state_dir/prepare-error" 2>/dev/null || true
    [ -s "$tmp" ] && cat "$tmp" >&2 || true
    [ -s "$err" ] && cat "$err" >&2 || true
    return 1
  done
  printf '%s\n' RPC_RESCAN_TIMEOUT > "$dashboard_state_dir/prepare-error"
  echo "ERROR: prepare rescue timed out waiting for RPC resync response" >&2
  return 1
}

streams_for_keyholder() {
  # v222: SSH jail rescue wizard shows only the 3 official streams.
  # TEST is intentionally hidden; dev/test can be done by temporarily
  # replacing STREAM_BP_* values in .env so the same production variables
  # are exercised.
  python3 - "$KEYHOLDER_ID" <<'PY'
import os
try:
    lines=open(os.environ.get('BTCZ_ENV_FILE','.env'), errors='replace').read().splitlines()
except Exception:
    lines=[]
env={}
for raw in lines:
    line=raw.strip()
    if not line or line.startswith('#') or '=' not in line:
        continue
    k,v=line.split('=',1); v=v.strip()
    if len(v)>=2 and ((v[0]==v[-1]=='"') or (v[0]==v[-1]=="'")):
        v=v[1:-1]
    env[k.strip()]=v
for sid in ('BP','ZF','MG'):
    if env.get(f'STREAM_{sid}_T3') or env.get(f'STREAM_{sid}_REDEEMSCRIPT') or env.get(f'STREAM_{sid}_KEYHOLDERS'):
        print('\t'.join([
            sid,
            env.get(f'STREAM_{sid}_NAME', sid),
            env.get(f'STREAM_{sid}_MODE','coinbase_production'),
            env.get(f'STREAM_{sid}_T3',''),
            env.get(f'STREAM_{sid}_QUORUM','')
        ]))
PY
}

pub_for_holder() {
  local hid="$1" f
  f="$(key_file_for "$hid")"
  if [ -s "$f" ]; then clean_pubkey < "$f"; return; fi
  return 1
}

json_escape() { python3 -c 'import json,sys; print(json.dumps(sys.stdin.read().strip())[1:-1])'; }


list_active_rescues() {
  local view stream holders
  view="$(sudo -n "$PROJECT_DIR/bin/rescue-session-read-root.py" view)" || return 1
  stream="$(jq -er '.plan.stream' <<<"$view")" || return 1
  [[ "$stream" =~ ^(BP|ZF|MG)$ ]] || return 1
  holders="$(read_env "STREAM_${stream}_KEYHOLDERS")"
  printf '%s' "$holders" | tr '[:lower:]' '[:upper:]' | tr ',' '\n' | sed 's/^[[:space:]]*//;s/[[:space:]]*$//' | grep -Fxq "$KEYHOLDER_ID" || return 1
  jq -r '[1,.sessionId,.plan.stream,.plan.rescueMode,"-",.status.phase,""]|@tsv' <<<"$view"
}

safe_kill_rescue() {
  mapfile -t resc < <(list_active_rescues)
  if [ "${#resc[@]}" -eq 0 ]; then echo "No active/debug rescues visible."; read -r -p "Press ENTER..."; return 0; fi
  echo; echo "Active / debug rescues on your authorized streams:"; echo
  for r in "${resc[@]}"; do
    IFS=$'\t' read -r idx session stream mode req phase reason <<< "$r"
    echo "  $idx) $stream / $mode"
    echo "     session: $session"
    echo "     phase: $phase${reason:+ ($reason)}"
    echo "     requested by: $req"
  done
  echo
  read -r -p "Select rescue to purge/safe stop [0=back]: " sel || return 0
  [ "$sel" = "0" ] && return 0
  local chosen=""
  for r in "${resc[@]}"; do
    IFS=$'\t' read -r idx session stream mode req phase reason <<< "$r"
    if [ "$idx" = "$sel" ]; then chosen="$session"; break; fi
  done
  [ -n "$chosen" ] || { echo "Invalid selection."; read -r -p "Press ENTER..."; return 1; }
  echo
  echo "Safe purge will stop the debug/rescue container, revoke temporary SSH state,"
  echo "and remove the session from active views. It does not broadcast anything."
  read -r -p "Type YES to continue: " ans || true
  [ "$ans" = "YES" ] || { echo "Cancelled."; return 0; }
  api_post_json "/api/rescue/purge-debug" "{\"sessionId\":\"$chosen\"}" >/dev/null || { echo "Purge failed."; read -r -p "Press ENTER..."; return 1; }
  echo "Rescue/debug session purged. Funds preserved."
  read -r -p "Press ENTER..."
}

make_quorum_upload_token() {
  local sid="$1" name="$2" mode="$3" token expires dir
  mkdir -p "$QUORUM_DIR/tokens" "$QUORUM_DIR"
  chmod 755 "$QUORUM_DIR" "$QUORUM_DIR/tokens" 2>/dev/null || true
  find "$QUORUM_DIR/tokens" -type f -name '*.json' -mmin +30 -delete 2>/dev/null || true
  token="$(openssl rand -hex 24 2>/dev/null || python3 -c 'import secrets; print(secrets.token_hex(24))')"
  expires="$(date -u -d '+10 minutes' '+%Y-%m-%dT%H:%M:%SZ' 2>/dev/null || python3 -c 'from datetime import datetime, timezone, timedelta; print((datetime.now(timezone.utc)+timedelta(minutes=10)).strftime("%Y-%m-%dT%H:%M:%SZ"))')"
  dir="$QUORUM_DIR/$token"
  rm -rf "$dir" 2>/dev/null || true
  mkdir -p "$dir"
  chmod 755 "$dir" 2>/dev/null || true
  python3 - "$QUORUM_DIR/tokens/$token.json" "$KEYHOLDER_ID" "$sid" "$name" "$mode" "$expires" <<'PYQ'
import json,sys,os
from datetime import datetime, timezone
path,keyholder,sid,name,mode,expires=sys.argv[1:]
os.makedirs(os.path.dirname(path), exist_ok=True)
with open(path,'w') as f:
    json.dump({'token':os.path.basename(path).split('.')[0],'keyholderId':keyholder,'streamId':sid,'streamName':name,'rescueMode':mode,'createdAt':datetime.now(timezone.utc).isoformat().replace('+00:00','Z'),'expiresAt':expires}, f, indent=2)
PYQ
  chmod 644 "$QUORUM_DIR/tokens/$token.json" 2>/dev/null || true
  printf '%s' "$token"
}

# The wizard alone owns the alternate screen. Child dashboards only repaint it.
wizard_note() {
  if [ "${BTCZ_DASHBOARD_CONTINUOUS:-}" != 1 ]; then echo "$@"; return; fi
  case "${1:-}" in ERROR:*|*failed*|*Failed*|*not\ ready*|*Invalid*) wizard_failure="$*" ;; esac
  return 0
}

wizard_screen() {
  local step="$1" question="$2"; shift 2
  printf '%s\n' "$question" "$@" | BTCZ_DASHBOARD_HOST="${host_id:-}" BTCZ_DASHBOARD_STATE="${dashboard_state_dir:+$dashboard_state_dir/state.json}" python3 "$PROJECT_DIR/bin/rescue-dashboard.py" --setup "$step" "${sid:-}" "$((SECONDS-${wizard_started:-SECONDS}))"
}

wizard_prompt() {
  if [ "${BTCZ_DASHBOARD_CONTINUOUS:-}" = 1 ]; then
    wizard_screen "$1" "$3" "${@:4}" || return 1
    read -r "$2"
  else
    read -r -p "$3 " "$2"
  fi
}

wizard_setup_notice() {
  if [ "${BTCZ_DASHBOARD_CONTINUOUS:-}" = 1 ]; then wizard_screen "$@" || true; fi
}

wait_for_custom_quorum_keys() {
  local token="$1" keysfile="$QUORUM_DIR/$token/custom-keys.json" end ans
  if [ "${BTCZ_DASHBOARD_CONTINUOUS:-}" != 1 ]; then echo "Waiting for browser quorum upload..." >&2; fi
  end=$((SECONDS + 600))
  while [ $SECONDS -lt $end ]; do
    if [ -s "$keysfile" ]; then
      if [ ! -r "$keysfile" ]; then
        if [ "${BTCZ_DASHBOARD_CONTINUOUS:-}" != 1 ]; then echo "Custom quorum uploaded but SSH jail cannot read it yet. Waiting for permissions..." >&2; fi
        sleep 2
        continue
      fi
      local fingerprints
      fingerprints="$(python3 - "$keysfile" <<'PYQ'
import json,sys
j=json.load(open(sys.argv[1]))
for k,v in j.get('pubkeys',{}).items():
    print(f"  {k.upper()}: {v.get('fingerprint','')}")
PYQ
)"
      if [ "${BTCZ_DASHBOARD_CONTINUOUS:-}" != 1 ]; then
        printf 'Custom quorum pubkeys received:\n%s\n' "$fingerprints" >&2
      fi
      wizard_prompt 5 ans "Prepare rescue with these 3 SSH pubkeys? Type YES:" "Custom quorum pubkeys received:" "$fingerprints" || return 1
      [ "$ans" = "YES" ] || return 1
      python3 - "$keysfile" <<'PYQ'
import json,sys
j=json.load(open(sys.argv[1]))
p=j.get('pubkeys',{})
out={k:p[k]['pubkey'] for k in ('k1','k2','k3')}
out['_customQuorum']={
  'enabled': True,
  'source': 'http_quorum_upload',
  'token': j.get('token',''),
  'keyholderId': j.get('keyholderId',''),
  'streamId': j.get('streamId',''),
  'streamName': j.get('streamName',''),
  'required': int(j.get('required',3) or 3),
  'total': int(j.get('total',3) or 3),
  'keys': [
    {'slot': 'K1', 'pubkey': p.get('k1',{}).get('pubkey',''), 'fingerprint': p.get('k1',{}).get('fingerprint',''), 'comment': (p.get('k1',{}).get('pubkey','').split(' ',2)+['',''])[2]},
    {'slot': 'K2', 'pubkey': p.get('k2',{}).get('pubkey',''), 'fingerprint': p.get('k2',{}).get('fingerprint',''), 'comment': (p.get('k2',{}).get('pubkey','').split(' ',2)+['',''])[2]},
    {'slot': 'K3', 'pubkey': p.get('k3',{}).get('pubkey',''), 'fingerprint': p.get('k3',{}).get('fingerprint',''), 'comment': (p.get('k3',{}).get('pubkey','').split(' ',2)+['',''])[2]},
  ]
}
print(json.dumps(out))
PYQ
      return 0
    fi
    sleep 2
  done
  wizard_note "ERROR: Custom quorum upload timed out." >&2
  return 1
}


# Presentation only: retain the command exit code; never echo raw payloads.
dashboard_run() {
  local stage="$1" label="$2"; shift 2
  local -a result
  BTCZ_DASHBOARD=1 "$@" 2>&1 | BTCZ_DASHBOARD_TELEMETRY=1 BTCZ_DASHBOARD_SESSION="${current_session_id:-}" BTCZ_DASHBOARD_STATE="${dashboard_state_dir:+$dashboard_state_dir/state.json}" BTCZ_DASHBOARD_MODE="${mode:-}" BTCZ_DASHBOARD_HOST="${host_id:-}" BTCZ_DASHBOARD_QUORUM="${quorum:-}" BTCZ_DASHBOARD_T3="${t3:-}" BTCZ_DASHBOARD_HOLDERS="${holders:-}" BTCZ_DASHBOARD_WG_IP="${wg_ip:-}" BTCZ_DASHBOARD_SSH_USER="${remote_user:-}" python3 "$PROJECT_DIR/bin/rescue-dashboard.py" "$stage" "$label" "${sid:-}" "$((SECONDS-${wizard_started:-SECONDS}))"
  result=("${PIPESTATUS[@]}")
  if [ -n "${BTCZ_DASHBOARD_WEB_ID:-}" ]; then
    python3 "$PROJECT_DIR/bin/rescue-dashboard.py" --web-finish "$stage" "${result[0]}" || true
  fi
  if [ "${result[0]}" -ne 0 ]; then
    local reason=""
    if [ "${result[0]}" = 93 ]; then
      reason="$(jq -r --arg stage "$stage" '.[$stage].metrics.layout_error // empty' "${dashboard_state_dir}/state.json" 2>/dev/null || true)"
      case "$reason" in
        "Existing rescue container"|"Existing rescue plan"|"Existing host package content")
          wizard_failure="Step $stage: $reason. Existing wallet and session preserved. Run confirmed install.sh cleanup on the VPS if the old wallet is backed up; otherwise preserve the session." ;;
        *) wizard_failure="Step $stage failed (exit 93). Existing rescue state may require review." ;;
      esac
    else
      wizard_failure="Step $stage failed (exit ${result[0]})"
    fi
    if [ "${BTCZ_DASHBOARD_CONTINUOUS:-}" != 1 ]; then printf '[%s/8] %s\n' "$stage" "$wizard_failure" >&2; fi
    return "${result[0]}"
  fi
  if [ "${result[1]}" -ne 0 ]; then
    if [ "${BTCZ_DASHBOARD_CONTINUOUS:-}" != 1 ]; then printf '[%s/8] Display unavailable (exit %s)\n' "$stage" "${result[1]}" >&2; fi
  fi
  if [ "${BTCZ_DASHBOARD_CONTINUOUS:-}" != 1 ]; then printf '[%s/8] Operation completed\n' "$stage"; fi
}

# v314: wallet selection is completed in setup, before connecting to the host.
choose_rescue_zwallet() {
  local purpose="$1" ans raw
  zwallet_mode=reuse
  zwallet_manifest=""
  if [[ "$purpose" = verify || "$purpose" = return ]]; then
    zwallet_mode="$purpose"
  else
    wizard_note "1) Recover existing Z wallet (Shamir 3/3) [default]"
    wizard_note "2) Generate new Z wallet on Rescue host"
    wizard_note "0) Cancel"
    wizard_prompt 2 ans "Rescue Z wallet [1]:" "1) Recover existing Z wallet (Shamir 3/3) [default]" "2) Generate new Z wallet on Rescue host" "0) Cancel" || return 1
    case "${ans:-1}" in
      1) zwallet_mode=reuse ;;
      2) zwallet_mode=new; return 0 ;;
      *) return 1 ;;
    esac
  fi
  while true; do
    if [ "${BTCZ_DASHBOARD_CONTINUOUS:-}" = 1 ]; then
      wizard_screen 2 "Paste PUBLIC recovery manifest (0 = cancel):" "Stream: $sid" "Paste the public manifest, NOT a BTCZ303 fragment or spending key." "Input hidden; only public metadata is accepted." || return 1
    else
      printf '%s\n' "Paste PUBLIC recovery manifest (0 = cancel). Never paste a fragment or spending key." >&2
    fi
    IFS= read -r -s raw || return 1
    printf '\n' >&2
    [ "$raw" = 0 ] && return 1
    if zwallet_manifest="$(printf '%s' "$raw" | python3 "$PROJECT_DIR/bin/public-wallet-manifest.py" "$sid" "$t3")"; then
      unset raw
      break
    fi
    unset raw
    wizard_prompt 2 ans "Invalid public manifest. Retry? [Y/n]:" "Use the public manifest for this stream; fragments belong only on the Rescue host." || return 1
    [[ "${ans:-Y}" =~ ^[Yy]$ ]] || return 1
  done
  local z
  z="$(jq -er '.zAddress' <<<"$zwallet_manifest")" || return 1
  wizard_note "Z address: $z | Compare with your trusted offline backup."
  wizard_prompt 2 ans "Confirm this Z wallet? [y/N]:" "Stream: $sid | Mode: $zwallet_mode" "Z address: $z" "Compare with your trusted offline backup." "The 3 fragments will be requested only on the Rescue host." || return 1
  [[ "$ans" =~ ^[Yy]$ ]]
}

prepare_rescue_for_stream() {
  local sid="$1" mode_override="${2:-}" mode name t3 quorum holders redeem dest amount fee expiry scan body sshjson kh p idx ans zwallet_mode="${4:-reuse}" zwallet_manifest="${5:-}"
  if [ "${3:-}" = verify ]; then zwallet_mode=verify; fi
  name="$(read_env "STREAM_${sid}_NAME")"; [ -n "$name" ] || name="$sid"
  mode="${mode_override:-$(read_env "STREAM_${sid}_MODE")}"; [ -n "$mode" ] || mode="coinbase_production"
  t3="$(read_env "STREAM_${sid}_T3")"
  quorum="$(read_env "STREAM_${sid}_QUORUM")"
  holders="$(read_env "STREAM_${sid}_KEYHOLDERS")"
  redeem="$(read_env "STREAM_${sid}_REDEEMSCRIPT")"
  fee="$(read_env "STREAM_${sid}_FEE_RATE_SATBYTE")"; [ -n "$fee" ] || fee="1"
  expiry="$(read_env "STREAM_${sid}_EXPIRY_BLOCKS")"; [ -n "$expiry" ] || expiry="500"
  scan="$(read_env "STREAM_${sid}_SCAN_FROM_HEIGHT")"; [ -n "$scan" ] || scan="0"

  wizard_note; wizard_note "Creating rescue for stream: $name ($sid)"; wizard_note "Mode: $mode"; wizard_note "T3: $t3"; wizard_note
  coinbase_selection=""
  if [ "$zwallet_mode" = return ]; then
    dest="$t3"; amount=""; coinbase_selection=""
    wizard_prompt 5 ans "Return ALL recovered Z funds to source T3? [y/N]:" "Destination LOCKED: $t3" "Fresh Docker, Shamir 3/3, no T1 keys. All confirmed funds minus fee." || return 1
    [[ "$ans" =~ ^[Yy]$ ]] || return 1
  elif [ "$zwallet_mode" = verify ]; then
    dest="$t3"; amount=0; coinbase_selection=""
    wizard_prompt 5 ans "Verify existing Z wallet backup? [y/N]:" "Fresh Docker, 3 Shamir fragments, no T1 keys, no transaction." "Source T3: $t3" || return 1
    [[ "$ans" =~ ^[Yy]$ ]] || return 1
  elif [ "$mode" = "coinbase_production" ]; then
    wizard_note "Production Coinbase mode: destination is LOCKED to official stream T3: $t3"
    dest="$t3"; amount=""
    wizard_note
    wizard_note "Coinbase UTXO selection for this rescue plan:"
    wizard_note "  1) First coinbase UTXO only"
    wizard_note "  2) All coinbase UTXOs, split into <=2MB batches until exhausted [default]"
    wizard_note "  3) Manual selection (reserved; falls back to first for now)"
    wizard_prompt 5 ans "Coinbase selection [2]:" "Destination LOCKED to official stream T3:" "$t3" "1) First coinbase UTXO only" "2) All coinbase UTXOs (up to 2MB per batch) [default]" "3) Manual (reserved; falls back to first)" || return 1
    case "$ans" in
      1) coinbase_selection="first" ;;
      3) coinbase_selection="manual" ;;
      *) coinbase_selection="all" ;;
    esac
    wizard_note "Selected coinbase UTXO mode: $coinbase_selection"
  else
    dest="$(read_env "STREAM_${sid}_DEFAULT_DESTINATION")"
    wizard_prompt 5 ans "Destination [$dest]:" "Mode: $mode" "Source T3: $t3" || return 1; dest="${ans:-$dest}"
    wizard_prompt 5 amount "Amount BTCZ (empty = all minus fee):" "Destination: $dest" || return 1
  fi
  if [[ "$zwallet_mode" != verify && "$zwallet_mode" != return ]]; then
  wizard_prompt 5 ans "Expiry blocks [$expiry]:" "Destination: $dest" "Selection: ${coinbase_selection:-transparent} | Amount: ${amount:-all minus fee}" || return 1; expiry="${ans:-$expiry}"
  wizard_prompt 5 ans "Fee rate sat/byte [$fee]:" "Destination: $dest" "Selection: ${coinbase_selection:-transparent} | Amount: ${amount:-all minus fee}" "Expiry blocks: $expiry | Scan height: $scan" || return 1; fee="${ans:-$fee}"

  if [ "${BTCZ_DASHBOARD_CONTINUOUS:-}" = 1 ]; then
    wizard_prompt 5 ans "Confirm these transaction parameters? [y/N]:" "Mode: $mode" "Source T3: $t3" "Destination: $dest" "Selection: ${coinbase_selection:-transparent} | Amount: ${amount:-all minus fee}" "Expiry: $expiry blocks | Fee: $fee sat/byte | Scan: $scan" || return 1
    [[ "$ans" =~ ^[Yy]$ ]] || return 1
  fi

  fi
  if [ "$mode" = "t3_transparent_spendable" ]; then
    # The on-chain redeemScript, not the configured SSH quorum, controls this policy.
    local redeem_normalized="${redeem,,}"
    redeem_normalized="${redeem_normalized#0x}"
    if [[ "$redeem_normalized" != 53*53ae ]]; then
      printf '%s\n' TRANSPARENT_REQUIRES_3_OF_3 > "$dashboard_state_dir/prepare-error"
      return 1
    fi
    wizard_note
    wizard_note "Transparent 3-of-3 spendable mode requires a FRESH custom SSH quorum for this rescue."
    wizard_note "The 6 official keyholders can create/manage the rescue, but signing SSH access is not taken from preset key files."
    wizard_note "You must upload exactly 3 new SSH public keys by HTTP link."
    token="$(make_quorum_upload_token "$sid" "$name" "$mode")"
    wizard_note
    wizard_note "Custom quorum upload link, valid for 10 minutes:"
    wizard_note
    wizard_note "  ${PUBLIC_BASE_URL}/quorum-upload/$token"
    wizard_note
    wizard_note "Upload/paste exactly 3 SSH .pub keys in the browser."
    wizard_setup_notice 5 "Waiting for 3 SSH PUBLIC keys (up to 10 minutes)" "Open the private browser link:" "${PUBLIC_BASE_URL}/quorum-upload/$token" "Upload exactly 3 SSH .pub keys."
    sshjson="$(wait_for_custom_quorum_keys "$token")" || return 1
  else
    sshjson=""
  fi

  if [ -z "$sshjson" ]; then
    sshjson="{"; IFS=',' read -r -a arr <<< "$holders"; idx=1
    for kh in "${arr[@]}"; do
      kh="$(printf '%s' "$kh" | tr '[:lower:]' '[:upper:]' | tr -cd 'A-Z0-9_')"
      p="$(pub_for_holder "$kh" || true)"
      if [ -z "$p" ]; then wizard_note "ERROR: missing pubkey file for keyholder $kh"; return 1; fi
      [ $idx -gt 1 ] && sshjson+=","
      sshjson+="\"k${idx}\":\"$(printf '%s' "$p" | json_escape)\""
      idx=$((idx+1)); [ $idx -le 3 ] || break
    done
    sshjson+="}"
  fi

  body="$(printf '%s\0' "$sid" "$mode" "$t3" "$redeem" "$dest" "$amount" "$scan" "$fee" "$expiry" "$coinbase_selection" "$sshjson" "${zwallet_mode:-reuse}" "$zwallet_manifest" "${host_id:-}" | python3 -c 'import json,sys
v=sys.stdin.buffer.read().decode().split("\0")
keys=("stream","rescueMode","t3Source","redeemScript","returnDestination","returnAmountBtcz","scanFromHeight","feeRateSatByte","expiryBlocks","coinbaseSelectionMode")
out=dict(zip(keys,v[:10])); out["ssh"]=json.loads(v[10]); out["zwalletMode"]=v[11]
if v[12]: out["zwalletManifest"]=json.loads(v[12])
if v[13]: out["dedicatedHost"]=v[13]
print(json.dumps(out))')" || return 1
  wizard_note; wizard_note "Preparing rescue..."
  if [[ "$zwallet_mode" = verify || "$zwallet_mode" = return ]]; then
    wizard_note "Verifying registered protected wallet; no UTXO selection."
  elif [ "$mode" = "coinbase_production" ]; then
    wizard_note "COINBASE_PLAN_START: coordinator will scan coinbase=true UTXOs only."
    wizard_note "WAIT_FOR_RPC_RESCAN_RESPONSE: this can take several minutes if bitcoinzd is rescanning."
  fi
  (
    plan_dir="$(mktemp -d)" || exit 1
    trap 'rm -rf -- "$plan_dir"' EXIT
    dashboard_run 5 "$([ "$zwallet_mode" = verify ] && echo "Preparing Shamir verification" || echo "Preparing transaction plan")" api_prepare_rescue_with_retry "$body" "$([[ "$zwallet_mode" = verify || "$zwallet_mode" = return ]] && echo verify || echo "$mode")" "$plan_dir/result.json" &&
      jq -er '.sessionId | select(test("^rescue-[0-9]+-[a-f0-9]{8}$"))' "$plan_dir/result.json" > "$dashboard_state_dir/session-id" &&
      BTCZ_DASHBOARD_STATE="${dashboard_state_dir:+$dashboard_state_dir/state.json}" python3 "$PROJECT_DIR/bin/rescue-dashboard.py" --summary "$plan_dir/result.json"
  ) || return 1
}


# Transparent funds use the existing multisig WebUI order, not the dedicated host.
prepare_transparent_web_order() {
  local sid="$1" source="$2" redeem dest amount fee expiry ans payload response order token pin quorum
  [[ "$sid" =~ ^(BP|ZF|MG)$ ]] || return 1
  source="$(read_env "STREAM_${sid}_T3")"
  redeem="$(read_env "STREAM_${sid}_REDEEMSCRIPT")"
  fee="$(read_env "STREAM_${sid}_FEE_RATE_SATBYTE")"; fee="${fee:-1}"
  expiry="$(read_env "STREAM_${sid}_EXPIRY_BLOCKS")"; expiry="${expiry:-500}"
  dest="$(read_env "STREAM_${sid}_DEFAULT_DESTINATION")"
  wizard_prompt 2 ans "Destination [$dest]:" "TRANSPARENT HEX / WEBUI | Source: $source" "No dedicated Docker or WireGuard." || return 1
  dest="${ans:-$dest}"
  wizard_prompt 2 amount "Amount BTCZ:" "Source: $source" "Destination: $dest" "Enter an exact positive amount." || return 1
  wizard_prompt 2 ans "Fee rate sat/byte [$fee]:" "Amount: $amount BTCZ | Destination: $dest" || return 1; fee="${ans:-$fee}"
  wizard_prompt 2 ans "Expiry blocks [$expiry]:" "Fee rate: $fee sat/byte" || return 1; expiry="${ans:-$expiry}"
  wizard_prompt 2 ans "Prepare unsigned HEX? [y/N]:" "Stream: $sid | Source: $source" "Destination: $dest | Amount: $amount BTCZ" "Fee: $fee sat/byte | Expiry: $expiry blocks" "No transaction is broadcast." || return 1
  [[ "$ans" =~ ^[Yy]$ ]] || return 0
  payload="$(jq -cn --arg source "$source" --arg redeem "$redeem" --arg dest "$dest" --arg amount "$amount" --arg fee "$fee" --arg expiry "$expiry" '{transparentHandoff:true,mode:"send",sourceT3:$source,redeemScript:$redeem,destination:$dest,amount:$amount,feeRateSatByte:$fee,expiryBlocks:$expiry}')"
  wizard_setup_notice 2 "Preparing unsigned HEX via main RPC..." "No remote host access needed."
  # curl without -f so stable server error can be shown (never dump the capability response).
  response="$(curl -sS --max-time 120 -X POST "$API_URL/api/stream/$sid/build" -H 'Content-Type: application/json' -d "$payload")" || { wizard_failure="Transparent order request failed; check existing orders before retrying."; return 1; }
  order="$(jq -er 'select(.ok==true) | .order.id | select(test("^[a-f0-9]{24}$"))' <<<"$response" 2>/dev/null)" || {
    wizard_failure="Transparent order: $(jq -r '(.error // "PREPARE_FAILED")|if test("^[A-Z0-9_]{1,100}$") then . else "PREPARE_FAILED" end' <<<"$response" 2>/dev/null || echo PREPARE_FAILED)"
    return 1
  }
  token="$(jq -er '.ownerToken | select(test("^[a-f0-9]{48}$"))' <<<"$response")" || return 1
  pin="$(jq -er '.pin | select(test("^[0-9]{3}$"))' <<<"$response")" || return 1
  quorum="$(jq -er '.order | "\(.requiredSigs)/\(.totalKeys)"' <<<"$response")" || return 1
  if [[ "${BTCZ_DASHBOARD_CONTINUOUS:-}" = 1 ]]; then printf '\033[?25h\033[?1049l' >&2; unset BTCZ_DASHBOARD_CONTINUOUS; fi
  printf '\nTRANSPARENT HEX READY | %s | quorum %s\n' "$sid" "$quorum"
  printf "Coordinator (PRIVATE — do not share):\n${PUBLIC_BASE_URL}/stream.html?stream=%s&order=%s#owner=%s\n\n" "$sid" "$order" "$token"
  printf "Keyholder signing link (share PIN separately):\n${PUBLIC_BASE_URL}/stream.html?stream=%s&order=%s\nOrder PIN: %s\n" "$sid" "$order" "$pin"
  printf 'Unsigned HEX prepared; sign locally and submit signed HEX. Nothing broadcast.\n'
  read -r -p 'Press ENTER to return to hub...' ans || true
}

dedicated_start_rescue_wizard_v130() (
  wizard_note
  local wizard_started=$SECONDS dashboard_state_dir purpose="${1:-transaction}"
  # Serialize coordinator deployments through preparation and launch.
  mkdir -p "$PROJECT_DIR/data/packages"
  exec 6>"$PROJECT_DIR/data/packages/.rescue-wizard.lock"
  flock -xn 6 || { echo "Another rescue deployment is in progress." >&2; return 75; }
  dashboard_state_dir="$(mktemp -d)" || return 1
  local wizard_failure="" tty_cols tty_rows
  unset BTCZ_DASHBOARD_CONTINUOUS
  if [[ -t 0 && -t 2 && "${TERM:-dumb}" != dumb ]] && read -r tty_rows tty_cols < <(stty size </dev/tty) &&
     (( tty_cols >= 55 && tty_rows >= 21 )); then
    export BTCZ_DASHBOARD_CONTINUOUS=1
    printf '\033[?1049h\033[?25h' >&2
  fi
  trap 'rc=$?; flock -u 6 || true; if [ "${BTCZ_DASHBOARD_CONTINUOUS:-}" = 1 ]; then printf "\033[?25h\033[?1049l" >&2; fi; if ((rc)); then printf "Rescue wizard stopped (exit %s). %s\n" "$rc" "${wizard_failure:-Check rescue status before retrying.}" >&2; fi; rm -rf -- "$dashboard_state_dir"' EXIT
  trap 'exit 130' INT
  trap 'exit 143' TERM
  trap 'exit 129' HUP
  wizard_note "+----------------------------------------------------------+"
  wizard_note "| BTCZ MULTISIG  /  RESCUE WIZARD                          |"
  wizard_note "+----------------------------------------------------------+"
  wizard_note "This wizard keeps the VPS as coordinator and deploys the rescue package to a dedicated host over WireGuard."
  wizard_note "The dedicated host provides compute only; all signers still use the normal SSH jail path."
  wizard_note

  mapfile -t streams < <(streams_for_keyholder)
  if [ ${#streams[@]} -eq 0 ]; then wizard_prompt 1 ans "No streams authorized. Press ENTER to return:" "Keyholder: $KEYHOLDER_ID" || true; return 1; fi

  local sel sid name mode t3 quorum holders host_id wg_ip remote_user ans pkg zwallet_mode=reuse zwallet_manifest=""
  while true; do
    wizard_note "Step 1/8 - Select stream"
    local n=1
    local -a choices=()
    for line in "${streams[@]}"; do
      IFS=$'\t' read -r sid name mode t3 quorum <<< "$line"
      wizard_note "  $n) $name ($sid) - $mode - quorum ${quorum:-?}"
      choices+=("$n) $name ($sid) | quorum ${quorum:-?}")
      n=$((n+1))
    done
    wizard_note "  0) Cancel"
    sid=""
    wizard_prompt 1 sel "Select stream (0 = cancel):" "${choices[@]}" || return 1
    [ "$sel" = "0" ] && return 0
    if [[ "$sel" =~ ^[0-9]+$ ]] && [ "$sel" -ge 1 ] && [ "$sel" -le ${#streams[@]} ]; then
      IFS=$'\t' read -r sid name mode t3 quorum <<< "${streams[$((sel-1))]}"
      break
    fi
    wizard_note "Invalid selection."
  done

  wizard_note
  holders="$(read_env "STREAM_${sid}_KEYHOLDERS")"
  wizard_note "Step 2/8 - Select rescue mode"
  wizard_note "  Stream: $name ($sid)"
  wizard_note "  Official/default mode from .env: $mode"
  wizard_note "  T3: $t3"
  wizard_note "  Quorum: ${quorum:-?}"
  wizard_note
  if [[ "$purpose" = verify || "$purpose" = return ]]; then
    mode=coinbase_production
    wizard_note "Shamir $purpose (fresh Docker)"
  else
  wizard_note "  1) coinbase_production"
  wizard_note "  2) t3_transparent_spendable"
  wizard_note "  0) Cancel"
  wizard_prompt 2 ans "Select rescue mode:" "Stream: $name ($sid)" "Default: $mode | Configured quorum: ${quorum:-?}" "Source T3: $t3" "1) coinbase_production" "2) t3_transparent_spendable" "0) Cancel" || return 1
  case "$ans" in
    1) mode="coinbase_production" ;;
    2) mode="t3_transparent_spendable" ;;
    0) return 0 ;;
    *) wizard_note "Invalid mode."; return 1 ;;
  esac
  wizard_note
  wizard_note "Selected rescue mode: $mode"
  wizard_prompt 2 ans "Continue with this mode? [y/N]:" "Stream: $name ($sid)" "Mode: $mode" "Source T3: $t3" "Configured quorum: ${quorum:-?}" || return 1
  [[ "$ans" =~ ^[Yy]$ ]] || return 0

  fi
  if [ "$mode" = t3_transparent_spendable ]; then
    prepare_transparent_web_order "$sid" "$t3"
    return $?
  fi
  if [ "$mode" = coinbase_production ]; then
    choose_rescue_zwallet "$purpose" || return 0
  fi
  wizard_note
  wizard_note "Step 3/8 - Dedicated host selection"
  wizard_note "Enter a host identifier. This is not displayed as an IP in the public WebUI."
  wizard_prompt 3 host_id "Host ID [$KEYHOLDER_ID]:" "Stream: $sid | Mode: $mode" "The host supplies compute; the VPS coordinates." || return 1
  host_id="${host_id:-$KEYHOLDER_ID}"
  host_id="$(printf '%s' "$host_id" | tr '[:lower:]' '[:upper:]' | tr -cd 'A-Z0-9_')"
  wizard_prompt 3 ans "Dedicated host WireGuard: 10.99.0.2 (ENTER):" "Host ID: $host_id" "Private endpoint - fixed for every host." || return 1
  wg_ip="10.99.0.2"
  wizard_prompt 3 remote_user "Dedicated host SSH user [btcz-rescue]:" "Host: $host_id | WireGuard: $wg_ip" || return 1
  remote_user="${remote_user:-btcz-rescue}"

  wizard_note
  # Optional private read-only WebUI. No credentials/host endpoints are posted.
  local web_link_data web_token
  if web_link_data="$(python3 "$PROJECT_DIR/bin/rescue-dashboard.py" --web-init 2>/dev/null)"; then
    read -r BTCZ_DASHBOARD_WEB_ID web_token <<< "$web_link_data"
    export BTCZ_DASHBOARD_WEB_ID
    if [ "${BTCZ_DASHBOARD_CONTINUOUS:-}" = 1 ]; then
      wizard_prompt 3 ans "Press ENTER to verify WireGuard / SSH:" "Host: $host_id | WireGuard: $wg_ip" "SSH user: $remote_user" "Private live WebUI (read-only, valid for 24h):" "${PUBLIC_BASE_URL}/coinbase-rescue#live=$web_token" || return 1
    else
      printf "\nPrivate live WebUI (read-only telemetry, valid for 24h):\n${PUBLIC_BASE_URL}/coinbase-rescue#live=%s\n\n" "$web_token"
    fi
    unset web_token web_link_data
  else
    wizard_note "Private live WebUI unavailable; terminal workflow continues."
  fi
    wizard_note "Step 4/8 - WireGuard / host status check"
  wizard_note "  Host ID: $host_id"
  wizard_note "  WireGuard IP: hidden from WebUI (internal: $wg_ip)"
  wizard_note "  SSH user: $remote_user"
  wizard_note "  Deploy key expected: $PROJECT_DIR/data/wireguard/deploy/${host_id}_deploy"
  wizard_note
  BTCZ_DEDICATED_HOST_ID="$host_id" BTCZ_DEDICATED_HOST_WG_IP="$wg_ip" BTCZ_DEDICATED_HOST_USER="$remote_user" dashboard_run 4 "Connecting WireGuard / authenticated SSH" "$PROJECT_DIR/bin/connect-rescue-host.sh" || {
    wizard_note
    wizard_note "Host is not ready."
    wizard_note "If this is a new dedicated host, create the Linux user/path on that machine with:"
    wizard_note
    wizard_note "  wget ${PUBLIC_BASE_URL}/bootstrap-host/$host_id.sh -O ${host_id}.sh"
    wizard_note "  sudo chown root:root ${host_id}.sh"
    wizard_note "  sudo chmod 700 ${host_id}.sh"
    wizard_note "  sudo ./${host_id}.sh"
    wizard_note
    wizard_note "Then ensure WireGuard ping and SSH over WireGuard work."
    wizard_prompt 4 ans "Host not ready. ENTER returns to the hub:" "Run on dedicated host if not provisioned:" "wget ${PUBLIC_BASE_URL}/bootstrap-host/$host_id.sh -O ${host_id}.sh" "sudo chown root:root ${host_id}.sh" "sudo chmod 700 ${host_id}.sh" "sudo ./${host_id}.sh" "Verify WireGuard and authenticated SSH." || true
    return 1
  }

  wizard_note
  # A new dedicated deployment always replaces the previous remote runtime.
  # Resume remains a separate, read-only operation.
  BTCZ_DEDICATED_HOST_ID="$host_id" BTCZ_DEDICATED_HOST_WG_IP="$wg_ip" BTCZ_DEDICATED_HOST_USER="$remote_user" dashboard_run 4 "Preparing fresh Rescue Docker" "$PROJECT_DIR/bin/remote-host-orchestrator.sh" host-preflight fresh || return $?
  wizard_note "Step 5/8 - Prepare rescue plan locally"
  wizard_note "This step may ask for destination/fee/expiry depending on mode."
  prepare_rescue_for_stream "$sid" "$mode" "$purpose" "$zwallet_mode" "$zwallet_manifest" || {
    local code
    code="$(cat "$dashboard_state_dir/prepare-error" 2>/dev/null || echo PREPARE_FAILED)"
    case "$code" in
      TRANSPARENT_REQUIRES_3_OF_3) wizard_failure="Transparent mode currently requires a 3-of-3 redeemScript; this stream is not eligible." ;;
      TRANSPARENT_CUSTOM_SSH_QUORUM_REQUIRED) wizard_failure="Transparent mode requires three custom SSH public keys." ;;
      TRANSPARENT_DESTINATION_LOCKED) wizard_failure="This source is locked to its original T3; requested destination refused." ;;
      NO_TRANSPARENT_UTXOS) wizard_failure="No confirmed non-coinbase UTXO found at source T3." ;;
      TRANSPARENT_CLASSIFICATION_UNAVAILABLE) wizard_failure="RPC could not classify the source UTXOs reliably; try again after sync." ;;
      INSUFFICIENT_TRANSPARENT_FUNDS) wizard_failure="Not enough eligible unlocked transparent funds for amount plus fee." ;;
      TRANSPARENT_UTXO_SCAN_FAILED) wizard_failure="Transparent UTXO RPC scan failed; check node sync and retry." ;;
      *) wizard_failure="Transaction preparation: $code. Check current rescue (option 8)." ;;
    esac
    return 1
  }
  current_session_id="$(cat "$dashboard_state_dir/session-id")" || return 1
  api_post_json "/api/rescue/authorize-start" "{\"sessionId\":\"$current_session_id\",\"keyholderId\":\"$KEYHOLDER_ID\",\"stream\":\"$sid\",\"dedicatedHost\":\"$host_id\"}" >/dev/null || { wizard_failure="Current rescue authorization failed."; return 1; }

  wizard_note
  wizard_note "Step 6/8 - Build dedicated host package"
  wizard_note "Preparing verified parameters and blockchain cache."
  set +e
  BTCZ_DEDICATED_HOST_ID="$host_id" BTCZ_DEDICATED_HOST_WG_IP="$wg_ip" BTCZ_DEDICATED_HOST_USER="$remote_user" dashboard_run 6 "Preparing blockchain and parameters" "$PROJECT_DIR/bin/remote-host-orchestrator.sh" sync-template
  sync_rc=$?
  set -e
  if [ "$sync_rc" -ne 0 ]; then
    wizard_failure="Template/bootstrap sync failed (rc=$sync_rc). Current plan preserved."
    wizard_note "ERROR: template/bootstrap sync failed before package build rc=$sync_rc"
    wizard_note "The dedicated host package will not be built with an empty blockchain template."
    return "$sync_rc"
  fi
  mkdir -p "$PROJECT_DIR/data/packages" 2>/dev/null || true
  local view
  view="$(sudo -n "$PROJECT_DIR/bin/rescue-session-read-root.py" view)" || { wizard_failure="Protected session metadata unavailable (v305 reader)."; return 1; }
  [[ "$(jq -er '.sessionId' <<<"$view")" == "$current_session_id" ]] || { wizard_failure="Prepared session changed; deployment refused."; return 1; }
  pkg_log="$PROJECT_DIR/data/packages/build-${host_id}-${current_session_id}.log"
  pkg_out="$PROJECT_DIR/data/packages/build-${host_id}-${current_session_id}.out"
  rm -f "$pkg_log" "$pkg_out" 2>/dev/null || true
  set +e
  dashboard_run 6 "Building rescue package" bash -c '"$1" "$2" "$3" "$4" >"$5" 2>"$6"' _ "$PROJECT_DIR/bin/build-dedicated-host-package.sh" "$host_id" "$PROJECT_DIR/data/packages" "$current_session_id" "$pkg_out" "$pkg_log"
  rc=$?
  set -e
  if [ "$rc" -ne 0 ]; then
    wizard_failure="Package build failed (rc=$rc). Inspect protected package build log."
    wizard_note "Package build failed with real rc=$rc"
    wizard_note "Build failed. Ask the operator to inspect protected build diagnostics."
    return 1
  fi
  pkg="$(grep -E '/[^ ]+\.tar$' "$pkg_out" 2>/dev/null | tail -n1 || true)"
  [ -n "$pkg" ] || pkg="$(tail -n1 "$pkg_out" 2>/dev/null || true)"
  wizard_note "  Package: $pkg"
  if [ -z "$pkg" ] || [ ! -f "$pkg" ]; then
    wizard_note "Package build failed: empty or missing tar path."
    wizard_note "Build failed. Ask the operator to inspect protected build diagnostics."
    return 1
  fi

  wizard_note
  wizard_note "Step 7/8 - Deploy package over WireGuard"
  wizard_note "This will copy the rescue package to the dedicated host through WireGuard."
  wizard_note "Automatic deployment enabled."
  BTCZ_DEDICATED_HOST_ID="$host_id" BTCZ_DEDICATED_HOST_WG_IP="$wg_ip" BTCZ_DEDICATED_HOST_USER="$remote_user" dashboard_run 7 "Preparing remote layout" "$PROJECT_DIR/bin/remote-host-orchestrator.sh" bootstrap || return $?
  BTCZ_DEDICATED_HOST_ID="$host_id" BTCZ_DEDICATED_HOST_WG_IP="$wg_ip" BTCZ_DEDICATED_HOST_USER="$remote_user" dashboard_run 7 "Uploading and extracting package" "$PROJECT_DIR/bin/remote-host-orchestrator.sh" deploy "$pkg" "$current_session_id" || return $?

  wizard_note
  wizard_note "Step 8/8 - Start remote Docker package"
  wizard_note "Automatic startup enabled."
  BTCZ_DEDICATED_HOST_ID="$host_id" BTCZ_DEDICATED_HOST_WG_IP="$wg_ip" BTCZ_DEDICATED_HOST_USER="$remote_user" dashboard_run 8 "Starting Docker and signing relay" "$PROJECT_DIR/bin/remote-host-orchestrator.sh" start || {
    wizard_note "Remote start failed. Check logs with option 6 / remote logs."
    return 1
  }
  wizard_note
  if [ "${BTCZ_DASHBOARD_CONTINUOUS:-}" != 1 ]; then printf '\n[####################] 100%% DEPLOYMENT COMPLETE | elapsed %ss\n' "$((SECONDS-wizard_started))"; fi
  wizard_note "Remote Docker package started."
  local relay_line relay_port
  relay_line="$(jq -r '."8".metrics.relay // empty' "$dashboard_state_dir/state.json" 2>/dev/null || true)"
  if [[ "$relay_line" =~ ^Signing\ relay\ TCP\ port:\ ([0-9]{1,5})$ ]]; then
    relay_port="${BASH_REMATCH[1]}"
    if (( 10#$relay_port >= 1 && 10#$relay_port <= 65535 )); then
      if [ "${BTCZ_DASHBOARD_CONTINUOUS:-}" != 1 ]; then
        printf 'Keyholder SSH port: %s\n' "$relay_port"
        printf "ssh -tt -o IdentitiesOnly=yes -i ~/.ssh/YOUR_KEY -p %s keyholder@${PUBLIC_HOST}\n" "$relay_port"
      fi
    fi
  else
    wizard_note "Signing relay port not reported; verify relay before connecting."
  fi
  wizard_note "Live monitor: Q returns to the hub without stopping the rescue."
  # Stay in the same completed deployment dashboard; Q returns to the hub.
  BTCZ_DASHBOARD_TELEMETRY=1 BTCZ_DASHBOARD_SESSION="$current_session_id" BTCZ_DASHBOARD_STATE="$dashboard_state_dir/state.json" BTCZ_DASHBOARD_MODE="$mode" BTCZ_DASHBOARD_HOST="$host_id" BTCZ_DASHBOARD_WG_IP="$wg_ip" BTCZ_DASHBOARD_SSH_USER="$remote_user" python3 "$PROJECT_DIR/bin/rescue-dashboard.py" --monitor "$sid" "$((SECONDS-wizard_started))" || true
)

make_rotate_token() {
  # v115: never reuse a previous staged key. Each rotation attempt must start clean,
  # otherwise the jail can provision an old staged.pub before the browser upload arrives.
  mkdir -p "$PROJECT_DIR/data/ssh-rotate/tokens" "$ROTATE_DIR"
  rm -f "$ROTATE_DIR/staged.pub" "$ROTATE_DIR/clean.pub" "$ROTATE_DIR/target.path" 2>/dev/null || true
  find "$PROJECT_DIR/data/ssh-rotate/tokens" -type f -name '*.json' -mmin +30 -delete 2>/dev/null || true
  chown -R "$START_USER:$START_USER" "$PROJECT_DIR/data/ssh-rotate" 2>/dev/null || true
  chmod 750 "$PROJECT_DIR/data/ssh-rotate" "$PROJECT_DIR/data/ssh-rotate/tokens" "$ROTATE_DIR" 2>/dev/null || true
  local token expires target
  token="$(openssl rand -hex 24 2>/dev/null || python3 -c 'import secrets; print(secrets.token_hex(24))')"
  expires="$(date -u -d '+10 minutes' '+%Y-%m-%dT%H:%M:%SZ' 2>/dev/null || python3 -c 'from datetime import datetime, timezone, timedelta; print((datetime.now(timezone.utc)+timedelta(minutes=10)).strftime("%Y-%m-%dT%H:%M:%SZ"))')"
  target="$(key_file_for "$KEYHOLDER_ID")"
  python3 - "$PROJECT_DIR/data/ssh-rotate/tokens/$token.json" "$KEYHOLDER_ID" "$target" "$expires" <<'PY'
import json,sys,os
from datetime import datetime, timezone
path,keyholder,target,expires=sys.argv[1:]
os.makedirs(os.path.dirname(path), exist_ok=True)
with open(path,'w') as f:
    json.dump({'token':os.path.basename(path).split('.')[0],'keyholderId':keyholder,'targetFile':target,'createdAt':datetime.now(timezone.utc).isoformat().replace('+00:00','Z'),'expiresAt':expires}, f, indent=2)
PY
  printf '%s' "$token"
}

setup_test_access_from_staged() {
  local staged="$ROTATE_DIR/staged.pub" target="$ROTATE_DIR/target.path"
  [ -s "$staged" ] || return 1
  key_file_for "$KEYHOLDER_ID" > "$target"
  # Needs root because sshd StrictModes requires the test authorized_keys to be safely owned.
  sudo -n "$PROJECT_DIR/bin/rotation-root-helper.sh" enable-test "$KEYHOLDER_ID" "$staged" "$(cat "$target")"
}

stage_rotation_from_scp() {
  mkdir -p "$ROTATE_DIR"
  local staged="$ROTATE_DIR/staged.pub" target
  /usr/bin/scp -t "$staged"
  if ! setup_test_access_from_staged; then
    rm -f "$staged" "$ROTATE_DIR/clean.pub"
    echo "Invalid SSH public key uploaded."
    exit 1
  fi
  echo "New key staged for $KEYHOLDER_ID. Test it with your NEW private key: ssh -tt -o IdentitiesOnly=yes -i ~/.ssh/btcz_rescue_${KEYHOLDER_ID}_new $TEST_USER@${PUBLIC_HOST}"
  exit 0
}

rotate_key() {
  echo; echo "SSH pubkey rotation for $KEYHOLDER_ID"
  echo "Your current key remains active until the NEW key proves it can connect."
  echo
  token="$(make_rotate_token)"
  url="${PUBLIC_BASE_URL}/key-rotate/$token"
  echo "Temporary browser upload link, valid for 10 minutes:"
  echo
  echo "  $url"
  echo
  echo "Open the link, upload/paste your new .pub file, then return here."
  echo "Waiting for browser upload..."
  staged="$ROTATE_DIR/staged.pub"
  end=$((SECONDS + 600))
  while [ $SECONDS -lt $end ]; do
    if [ -s "$staged" ]; then
      if setup_test_access_from_staged; then
        fp="$(ssh-keygen -lf "$staged" 2>/dev/null || true)"
        if [ -z "$fp" ]; then
          echo "Uploaded key could not be fingerprinted. Upload again."
          rm -f "$staged" "$ROTATE_DIR/clean.pub" 2>/dev/null || true
          sleep 2
          continue
        fi
        echo
        echo "New key staged and temporary test access enabled."
        echo "Fingerprint: $fp"
        echo
        echo "Now test the NEW private key from another terminal:"
        echo
        echo "  ssh -tt -o IdentitiesOnly=yes -i ~/.ssh/btcz_rescue_${KEYHOLDER_ID}_new $TEST_USER@${PUBLIC_HOST}"
        echo
        echo "Successful test = automatic permanent replacement + old key revoked."
        echo "This old jail will be killed automatically after success."
        while true; do sleep 60; done
      else
        echo "Uploaded key is invalid. Upload a valid ssh-ed25519 .pub file before timeout."
        rm -f "$staged" "$ROTATE_DIR/clean.pub" 2>/dev/null || true
      fi
    fi
    sleep 2
  done
  echo "Rotation upload timed out. Old key is still active."
}

safe_kill() {
  echo; echo "Safe Kill PIN: $(safe_kill_pin)"
  read -r -p "Enter PIN to safe-kill active rescue: " pin
  api_post_json "/api/rescue/safe-kill" "{\"pin\":\"$pin\"}" || true
  echo
}


# v301: dual-path WireGuard setup, same host token and backend as WebUI.
wireguard_setup_wizard() {
  local resp token expires pub answer staged wg_ip
  local base="${PUBLIC_BASE_URL}"
  if ! [[ "$KEYHOLDER_ID" =~ ^[A-Z0-9_]{1,32}$ ]] || [ "$KEYHOLDER_ID" = UNKNOWN ]; then
    echo "No valid keyholder identity."; return 1
  fi
  echo "Preparing VPS WireGuard master key..."
  if ! "$PROJECT_DIR/bin/wireguard-lifecycle.sh" ensure-vps-keys >/dev/null 2>&1; then
    echo "ERROR: VPS WireGuard keypair unavailable. Check native WireGuard tools/permissions."
    return 1
  fi
  resp="$(api_post_json "/api/wireguard/host-token" "$(jq -cn --arg id "$KEYHOLDER_ID" '{hostId:$id,createdBy:$id}')" 2>/dev/null)" || {
    echo "Could not create WireGuard link."; return 1
  }
  token="$(printf '%s' "$resp" | jq -er --arg id "$KEYHOLDER_ID" 'select(.ok==true and .meta.hostId==$id and .meta.createdBy==$id) | .token | select(type=="string" and test("^[a-f0-9]{48}$"))')" || {
    echo "Invalid WireGuard setup response."; return 1
  }
  expires="$(printf '%s' "$resp" | jq -r '.meta.expiresAt // "unknown"')"
  echo
  printf '╔═ WireGuard dedicated host: %s ═╗\n' "$KEYHOLDER_ID"
  printf '  Link expires: %s\n' "$expires"
  echo "  [1/4] HOST SETUP — copy into the dedicated host terminal"
  echo
  printf 'wget %s/wireguard-host/%s/host-setup.sh -O host-setup.sh &&\n' "$base" "$token"
  echo 'sudo chown root:root host-setup.sh &&'
  echo 'sudo chmod 700 host-setup.sh &&'
  echo 'sudo ./host-setup.sh'
  echo
  echo "  [2/4] PUBLIC KEY — paste here after host-setup.sh succeeds."
  echo "  Alternative WebUI (same link, same host):"
  printf '  %s/wireguard-host/%s\n' "$base" "$token"
  echo "  Only use the PUBLIC key printed by the script. Never paste the private key."
  echo "  ENTER without a key = continue through the WebUI instead."
  while true; do
    read -r -p "WireGuard PUBLIC key: " pub || return 0
    if [ -z "$pub" ]; then
      echo "WebUI path retained. After browser staging, run the displayed bootstrap on the host, then Rescue Host option 2 here."
      return 0
    fi
    if ! [[ "$pub" =~ ^[A-Za-z0-9+/]{43}=$ ]]; then
      echo "Invalid public key format. Paste the 44-character key shown by host-setup.sh."; continue
    fi
    printf '  Host: %s | PUBLIC key: %s\n' "$KEYHOLDER_ID" "$pub"
    # A valid pasted public key is the explicit submission; backend validation remains mandatory.
    # Existing HTTPS form handler, same expiring token. Never send input to a new public API.
    if ! staged="$(curl --max-time 25 -fsS -X POST "$API_URL/wireguard-host/$token/upload" \
        -H 'Accept: application/json' -H 'X-Forwarded-Proto: https' \
        -H "X-Forwarded-Host: $PUBLIC_HOST" \
        --data-urlencode "wgPublicKey=$pub" 2>/dev/null)"; then
      echo "Staging not confirmed. Link may have expired. Reopen Rescue Host option 1 with the same host public key; do not regenerate it."
      return 1
    fi
    if ! printf '%s' "$staged" | jq -e --arg id "$KEYHOLDER_ID" --arg key "$pub" '.ok==true and .hostId==$id and .publicKey==$key' >/dev/null 2>&1; then
      echo "Staging response not confirmed. Check the WebUI or reopen Rescue Host option 1."; return 1
    fi
    echo "[OK] Public key staged. This is not yet a verified WireGuard connection."
    break
  done
  echo
  echo "  [3/4] SSH BOOTSTRAP — copy into the dedicated host terminal"
  echo
  printf 'wget %s/bootstrap-host/%s.sh -O %s.sh &&\n' "$base" "$KEYHOLDER_ID" "$KEYHOLDER_ID"
  printf 'sudo chown root:root %s.sh &&\n' "$KEYHOLDER_ID"
  printf 'sudo chmod 700 %s.sh &&\n' "$KEYHOLDER_ID"
  printf 'sudo ./%s.sh\n' "$KEYHOLDER_ID"
  echo
  echo "  Next: reload WireGuard and verify SSH. Do not continue during an active rescue."
  read -r -p "When host bootstrap succeeds, press ENTER to continue (Q = defer): " answer || return 0
  if [ -n "$answer" ]; then
    echo "Key remains staged. Use Rescue Host option 2 after host bootstrap."
    return 0
  fi
  echo "  [4/4] Reload VPS WireGuard and verify authenticated SSH."
  if ! "$PROJECT_DIR/bin/wireguard-lifecycle.sh" start "$KEYHOLDER_ID"; then echo "WireGuard reload failed. Use Rescue Host option 2 to retry."; return 1; fi
  wg_ip="10.99.0.2"
  if ! python3 -c 'import ipaddress,sys; ipaddress.IPv4Address(sys.argv[1])' "$wg_ip" >/dev/null 2>&1; then
    echo "Invalid IPv4 address. Verify later with Rescue Host option 2."; return 1
  fi
  echo "  Waiting 5 seconds for WireGuard before SSH verification..."
  sleep 5 || return 1
  # The dedicated host sends a keepalive every 25 seconds. A successful
  # VPS reload does not mean the peer endpoint is already learned.
  local attempt check_output rc
  for ((attempt=1; attempt<=6; attempt++)); do
    printf '  Checking authenticated SSH (%s/6)...\n' "$attempt"
    if check_output="$(LC_ALL=C BTCZ_DEDICATED_HOST_ID="$KEYHOLDER_ID" BTCZ_DEDICATED_HOST_WG_IP="$wg_ip" BTCZ_DEDICATED_HOST_USER=btcz-rescue "$PROJECT_DIR/bin/remote-host-orchestrator.sh" status 2>&1)"; then
      printf '%s\n' "$check_output"
      echo "[OK] Authenticated SSH check completed."
      return 0
    else
      rc=$?
    fi
    printf '%s\n' "$check_output"
    # Only retry network failures, never authentication/host-key/dependency
    # errors. Do not re-render or reload the peer while waiting.
    if [[ "$rc" != 255 ]] || ! grep -Eiq 'no route to host|connection timed out|operation timed out|network is unreachable|connection refused|connection reset' <<<"$check_output"; then
      echo "SSH verification refused. Check the error above."; return 1
    fi
    if ((attempt < 6)); then
      echo "  WireGuard not ready yet. Retrying in 5 seconds..."
      sleep 5 || return 1
    fi
  done
  echo "SSH verification failed after 6 attempts. Check WireGuard handshake, host availability and Rescue Host option 2."
  return 1
}

wireguard_maintenance() {
  while true; do
    printf '\nRESCUE HOST / AUTOMATIC WIREGUARD\n\n'
    echo "  1) Configure / register Rescue Host (one-time setup)"
    echo "  2) Connect and check Rescue Host"
    echo "  3) Rescue Docker logs"
    echo "  4) Verify protected Z wallet backup (fresh Docker, Shamir 3/3)"
    echo "  5) Recover interrupted rescue (existing Docker)"
    echo "  6) Recover Z wallet and return ALL funds to source T3 (fresh Docker)"
    echo "  0) Back to main hub"
    echo
    read -r -p "> " wgchoice || return 0
    case "$wgchoice" in
      1)
        (
          mkdir -p "$PROJECT_DIR/data/packages"
          exec 6>"$PROJECT_DIR/data/packages/.rescue-wizard.lock"
          flock -xn 6 || { echo "Rescue deployment already in progress."; exit 75; }
          pinned="$(sudo -n "$PROJECT_DIR/bin/rescue-session-read-root.py" wg-host)" || exit 1
          [[ -z "$pinned" ]] || { echo "A rescue session is active; use Connect or Resume instead."; exit 75; }
          wireguard_setup_wizard
        ) || true ;;
      2)
        (
          mkdir -p "$PROJECT_DIR/data/packages"
          exec 6>"$PROJECT_DIR/data/packages/.rescue-wizard.lock"
          flock -xn 6 || { echo "Rescue deployment already in progress; use its dashboard."; exit 75; }
          BTCZ_DEDICATED_HOST_ID="$KEYHOLDER_ID" BTCZ_DEDICATED_HOST_USER=btcz-rescue "$PROJECT_DIR/bin/connect-rescue-host.sh" &&
          BTCZ_DEDICATED_HOST_ID="$KEYHOLDER_ID" "$PROJECT_DIR/bin/remote-host-orchestrator.sh" relay-status
        ) || true ;;
      3) BTCZ_DEDICATED_HOST_ID="$KEYHOLDER_ID" BTCZ_DEDICATED_HOST_USER=btcz-rescue "$PROJECT_DIR/bin/remote-host-orchestrator.sh" logs || true ;;
      4) dedicated_start_rescue_wizard_v130 verify || true ;;
      5)
        echo "Recover only an interrupted session; preserve its wallet and journal."
        read -r -p "Recover interrupted rescue? [y/N]: " ans || return 0
        if [[ "$ans" =~ ^[Yy]$ ]]; then
          (
            mkdir -p "$PROJECT_DIR/data/packages"
            exec 6>"$PROJECT_DIR/data/packages/.rescue-wizard.lock"
            flock -xn 6 || { echo "Another rescue deployment is in progress."; exit 75; }
            BTCZ_DEDICATED_HOST_ID="$KEYHOLDER_ID" BTCZ_DEDICATED_HOST_USER=btcz-rescue "$PROJECT_DIR/bin/connect-rescue-host.sh" &&
            BTCZ_DEDICATED_HOST_ID="$KEYHOLDER_ID" BTCZ_DEDICATED_HOST_USER=btcz-rescue "$PROJECT_DIR/bin/remote-host-orchestrator.sh" recover-shamir
          ) || echo "Recovery start refused; preserve the original host."
        fi ;;
      6) dedicated_start_rescue_wizard_v130 return || true ;;
      0) return 0 ;;
      *) echo "Invalid choice." ;;
    esac
    read -r -p "Press ENTER..." || return 0
  done
}

portal_connect() {
  mkdir -p "$PORTAL_DIR" 2>/dev/null || true
  python3 - "$PORTAL_DIR/active.json" "$KEYHOLDER_ID" "$$" "${SSH_CONNECTION:-}" <<'PYSTATUS' 2>/dev/null || true
import json,sys,datetime,os
path,kid,pid,conn=sys.argv[1:]
os.makedirs(os.path.dirname(path), exist_ok=True)
parts=conn.split()
obj={'keyholderId':kid,'pid':pid,'connectedAt':datetime.datetime.now(datetime.timezone.utc).isoformat().replace('+00:00','Z'),'sshConnection':conn}
if len(parts)>=4:
    obj.update({'clientIp':parts[0],'clientPort':parts[1],'serverIp':parts[2],'serverPort':parts[3]})
open(path,'w').write(json.dumps(obj,indent=2))
PYSTATUS
}
portal_disconnect() {
  mkdir -p "$PORTAL_DIR" 2>/dev/null || true
  python3 - "$PORTAL_DIR/closed.json" "$KEYHOLDER_ID" "$$" <<'PYSTATUS' 2>/dev/null || true
import json,sys,datetime,os
path,kid,pid=sys.argv[1:]
os.makedirs(os.path.dirname(path), exist_ok=True)
open(path,'w').write(json.dumps({'keyholderId':kid,'pid':pid,'closedAt':datetime.datetime.now(datetime.timezone.utc).isoformat().replace('+00:00','Z')},indent=2))
PYSTATUS
  rm -f "$PORTAL_DIR/active.json" 2>/dev/null || true
}
portal_connect
trap portal_disconnect EXIT


setup_environment_assistant() {
  echo
  echo "BTCZ Rescue Environment Setup Assistant"
  echo "This assistant explains and prepares Docker / Docker Compose / VirtualBox / VMware rescue environments."
  echo "Recommended mode: run inside a clean VM, not directly on a personal host."
  echo
  if [ -x "$PROJECT_DIR/bin/keyholder-setup-menu.sh" ]; then
    BTCZ_RESCUE_BASE_URL="${BTCZ_RESCUE_BASE_URL:-${PUBLIC_BASE_URL}}" \
    BTCZ_RESCUE_WORK_DIR="${BTCZ_RESCUE_WORK_DIR:-/opt/btcz-rescue-vm}" \
      "$PROJECT_DIR/bin/keyholder-setup-menu.sh"
  elif [ -r "$PROJECT_DIR/bin/keyholder-setup-menu.sh" ]; then
    chmod 700 "$PROJECT_DIR/bin/keyholder-setup-menu.sh" 2>/dev/null || true
    BTCZ_RESCUE_BASE_URL="${BTCZ_RESCUE_BASE_URL:-${PUBLIC_BASE_URL}}" \
    BTCZ_RESCUE_WORK_DIR="${BTCZ_RESCUE_WORK_DIR:-/opt/btcz-rescue-vm}" \
      bash "$PROJECT_DIR/bin/keyholder-setup-menu.sh"
  else
    echo "Local setup menu missing. Download it with:"
    echo
    echo "wget ${PUBLIC_BASE_URL}/setup/keyholder-setup-menu.sh -O keyholder-setup-menu.sh"
    echo "chmod 700 keyholder-setup-menu.sh"
    echo "sudo ./keyholder-setup-menu.sh"
    echo
    echo "Web tutorial: ${PUBLIC_BASE_URL}/setup-tutorials"
  fi
}

if [ -n "${SSH_ORIGINAL_COMMAND:-}" ] && printf '%s' "$SSH_ORIGINAL_COMMAND" | grep -Eq '^scp[[:space:]]+-t'; then
  stage_rotation_from_scp
fi


# Reattach to the selected current plan without preparing, authorizing or deploying.
resume_current_dashboard() {
  local view current_session stream holders
  view="$(sudo -n "$PROJECT_DIR/bin/rescue-session-read-root.py" view)" || { echo "Current session metadata inconsistent; run install.sh to clean it after recovery verification."; return 1; }
  current_session="$(jq -r '.sessionId // empty' <<<"$view")"
  stream="$(jq -r '.plan.stream // empty' <<<"$view")"
  if ! [[ "$current_session" =~ ^rescue-[0-9]+-[a-f0-9]{8}$ && "$stream" =~ ^(BP|ZF|MG)$ ]]; then
    echo "No current rescue session. Use option 2 to deploy, or 6 / 4 to test Shamir recovery."; return 0
  fi
  holders="$(read_env "STREAM_${stream}_KEYHOLDERS")"
  if ! printf '%s' "$holders" | tr '[:lower:]' '[:upper:]' | tr ',' '\n' | sed 's/^[[:space:]]*//;s/[[:space:]]*$//' | grep -Fxq "$KEYHOLDER_ID"; then
    echo "Current rescue stream is not authorized for this keyholder."; return 1
  fi
  BTCZ_DASHBOARD_SESSION="$current_session" BTCZ_DASHBOARD_TELEMETRY=1 BTCZ_DASHBOARD_WEB_ID= BTCZ_DASHBOARD_STATE= \
    python3 "$PROJECT_DIR/bin/rescue-dashboard.py" --reattach "$stream" 0
}

main_menu() {
  while true; do
    clear 2>/dev/null || true
    echo
    printf '+----------------------------------------------------------+\n'
    printf '| BTCZ MULTISIG  /  KEYHOLDER HUB                          |\n'
    printf '+----------------------------------------------------------+\n'
    printf '  Signed in: %s\n\n' "$KEYHOLDER_ID"
    printf '  RESCUE PROCEDURE\n'
    printf '    [2] Prepare and deploy rescue\n'
    printf '    [8] Resume current rescue dashboard\n'
    printf '    [1] Authorize prepared rescue\n'
    printf '    [4] Active rescues / safe stop\n'
    printf '    [5] Open private status hub\n'
    printf '    [9] Open Keyholder Chat\n\n'
    printf '  CONFIGURATION\n'
    printf '    [6] Rescue Host / automatic WireGuard\n'
    printf '    [7] Rescue environment setup\n'
    printf '    [3] Rotate SSH public key\n\n'
    printf '    [0] Exit\n'
    printf '+----------------------------------------------------------+\n'
    read -r -p "> " choice || choice=""
    case "$choice" in
      ""|1)
        if api_post_json "/api/rescue/authorize-start" "{\"keyholderId\":\"$KEYHOLDER_ID\"}" >/dev/null; then
          echo "Authorized. Return to Web UI and press START Docker Rescue."
        else
          echo "Authorization failed or no prepared rescue is waiting."
        fi
        read -r -p "Press ENTER to return to the hub..." || true
        ;;
      2)
        if ! dedicated_start_rescue_wizard_v130; then
          read -r -p "Press ENTER to return to the hub..." || true
        fi
        ;;
      3)
        rotate_key || true
        read -r -p "Press ENTER to return to the hub..." || true
        ;;
      4)
        safe_kill_rescue || true
        ;;
      5)
        echo "$HUB_URL"
        read -r -p "Press ENTER to return to the hub..." || true
        ;;
      6)
        wireguard_maintenance || true
        ;;
      7)
        setup_environment_assistant || true
        read -r -p "Press ENTER to return to the hub..." || true
        ;;
      9)
        if [ -n "$CHAT_LOGIN_FP" ] && [ -r /opt/btcz-multisig-chat/issue-ticket.py ]; then
          python3 /opt/btcz-multisig-chat/issue-ticket.py "$KEYHOLDER_ID" "$CHAT_LOGIN_FP" || true
        else
          echo "Chat unavailable. Install the V335 chat service and reconnect to SSH."
        fi
        read -r -p "Press ENTER to return to the hub..." || true
        ;;
      8)
        resume_current_dashboard || true
        read -r -p "Press ENTER to return to the hub..." || true
        ;;
      0)
        echo "Bye."
        exit 0
        ;;
      *)
        echo "Invalid choice."
        sleep 1
        ;;
    esac
  done
}

main_menu
