#!/usr/bin/env bash
set -euo pipefail

PROJECT_DIR="${BTCZ_MULTISIG_DIR:-/opt/btcz-multisig-docker}"
KEYS_DIR="$PROJECT_DIR/keys"

keyholder_for_file() {
  local base="$1" norm
  norm="$(printf '%s' "$base" | tr '[:lower:]' '[:upper:]' | tr '-' '_' | tr -cd 'A-Z0-9_')"
  case "$norm" in
    BTCZ_RESCUE_K1|K1|HOLDER1) echo "HOLDER1" ;;
    BTCZ_RESCUE_K2|K2|HOLDER2) echo "HOLDER2" ;;
    BTCZ_RESCUE_K3|K3|HOLDER3) echo "HOLDER3" ;;
    BTCZ_RESCUE_K4|K4|HOLDER4) echo "HOLDER4" ;;
    BTCZ_RESCUE_K5|K5|HOLDER5) echo "HOLDER5" ;;
    BTCZ_RESCUE_K6|K6|HOLDER6) echo "HOLDER6" ;;
    *) echo "$norm" ;;
  esac
}

clean_pubkey_file() {
  python3 -c '
import sys,re
p=sys.argv[1]
s=open(p, errors="replace").read()
s=s.replace("\ufeff","")
s=" ".join(s.replace("\r"," ").replace("\n"," ").split())
parts=s.split()
if len(parts)<2 or parts[0] not in ("ssh-ed25519","ssh-rsa","ecdsa-sha2-nistp256","ecdsa-sha2-nistp384","ecdsa-sha2-nistp521") or not re.match(r"^[A-Za-z0-9+/=]+$", parts[1]):
    sys.exit(1)
print(" ".join(parts[:3]) if len(parts)>=3 else " ".join(parts[:2]))
' "$1"
}

i=0
shopt -s nullglob
for n in 1 2 3 4 5 6; do
  pub="$KEYS_DIR/btcz_rescue_k${n}.pub"
  [ -f "$pub" ] || { echo "# SKIP missing official pubkey: $pub" >&2; continue; }
  base="btcz_rescue_k${n}"
  keyholder="$(keyholder_for_file "$base")"
  if ! line="$(clean_pubkey_file "$pub")"; then
    echo "# SKIP invalid pubkey: $pub" >&2
    continue
  fi
  [ -n "$line" ] || continue
  printf 'command="%s %s",no-agent-forwarding,no-X11-forwarding,no-port-forwarding,no-user-rc %s\n' \
    "$PROJECT_DIR/bin/keyholder-authorize-start.sh" \
    "$keyholder" \
    "$line"
  i=$((i+1))
done

[ "$i" -gt 0 ] || {
  echo "ERROR: no valid .pub files found in $KEYS_DIR" >&2
  exit 1
}
