#!/usr/bin/env bash
set -euo pipefail

PROJECT_DIR="${BTCZ_MULTISIG_DIR:-/opt/btcz-multisig-docker}"
START_USER="${BTCZ_START_GATE_USER:-btcz-rescue-start}"
TEST_USER="${BTCZ_TEST_GATE_USER:-btcz-rescue-test}"
AUTH_KEYS="/home/${START_USER}/.ssh/authorized_keys"
TEST_AUTH="/home/${TEST_USER}/.ssh/authorized_keys"

usage(){ echo "usage: $0 enable-test KEYHOLDER STAGED_FILE TARGET_FILE | confirm KEYHOLDER STAGED_FILE TARGET_FILE" >&2; exit 2; }
clean_id(){ printf '%s' "$1" | tr '[:lower:]' '[:upper:]' | tr -cd 'A-Z0-9_'; }
require_safe_path(){
  local p="$1"
  case "$p" in
    "$PROJECT_DIR/data/ssh-rotate/"*|"$PROJECT_DIR/keys/"*) return 0 ;;
    *) echo "ERROR: unsafe path: $p" >&2; exit 1 ;;
  esac
}
clean_pubkey_file(){
  python3 - "$1" <<'PY'
import sys,re
p=sys.argv[1]
s=open(p, errors='replace').read().replace('\ufeff','')
s=' '.join(s.replace('\r',' ').replace('\n',' ').split())
parts=s.split()
if len(parts)<2 or parts[0] not in ('ssh-ed25519','ssh-rsa','ecdsa-sha2-nistp256','ecdsa-sha2-nistp384','ecdsa-sha2-nistp521') or not re.match(r'^[A-Za-z0-9+/=]+$', parts[1]):
    sys.exit(1)
print(' '.join(parts[:3]) if len(parts)>=3 else ' '.join(parts[:2]))
PY
}
reload_ssh(){ sshd -t >/dev/null && (systemctl reload ssh 2>/dev/null || systemctl reload sshd 2>/dev/null || true); }
regen_start_keys(){
  "$PROJECT_DIR/bin/generate-keyholder-authorized-keys.sh" > "$AUTH_KEYS"
  chown -R "$START_USER:$START_USER" "/home/$START_USER/.ssh"
  chmod 755 "/home/$START_USER"
  chmod 700 "/home/$START_USER/.ssh"
  chmod 600 "$AUTH_KEYS"
}

[ $# -eq 4 ] || usage
action="$1"; keyholder="$(clean_id "$2")"; staged="$3"; target="$4"
[ -n "$keyholder" ] || usage
require_safe_path "$staged"; require_safe_path "$target"
cd "$PROJECT_DIR"

case "$action" in
  enable-test)
    [ -s "$staged" ] || { echo "ERROR: missing staged pubkey" >&2; exit 1; }
    tmp="$(mktemp)"
    clean_pubkey_file "$staged" > "$tmp"
    install -m 600 -o "$START_USER" -g "$START_USER" "$tmp" "$staged"
    rm -f "$tmp"
    # v115: the test user must exist before creating/chowning its .ssh directory.
    if ! id "$TEST_USER" >/dev/null 2>&1; then useradd -m -s /bin/bash "$TEST_USER"; fi
    mkdir -p "/home/$TEST_USER/.ssh"
    passwd -l "$TEST_USER" >/dev/null 2>&1 || true
    printf 'command="%s/bin/keyholder-rotation-confirm.sh %s %s %s",no-agent-forwarding,no-X11-forwarding,no-port-forwarding,no-user-rc %s\n' \
      "$PROJECT_DIR" "$keyholder" "$staged" "$target" "$(cat "$staged")" > "$TEST_AUTH"
    chown -R "$TEST_USER:$TEST_USER" "/home/$TEST_USER/.ssh"
    chmod 755 "/home/$TEST_USER"
    chmod 700 "/home/$TEST_USER/.ssh"
    chmod 600 "$TEST_AUTH"
    reload_ssh
    echo "OK: temporary test access enabled for $keyholder"
    ;;
  confirm)
    [ -s "$staged" ] || { echo "ERROR: missing staged pubkey" >&2; exit 1; }
    mkdir -p "$(dirname "$target")"
    if [ -f "$target" ]; then cp -a "$target" "$target.backup.$(date +%Y%m%d-%H%M%S)"; fi
    install -m 600 -o root -g root "$staged" "$target"
    regen_start_keys
    : > "$TEST_AUTH"
    chown "$TEST_USER:$TEST_USER" "$TEST_AUTH" 2>/dev/null || true
    chmod 600 "$TEST_AUTH" 2>/dev/null || true
    rm -rf "$PROJECT_DIR/data/ssh-rotate/$keyholder" 2>/dev/null || true
    reload_ssh
    # kill the old start-gate jail after the new key proved itself
    pkill -KILL -u "$START_USER" 2>/dev/null || true
    echo "SSH rotation successful for $keyholder. Old key revoked."
    ;;
  *) usage ;;
esac
