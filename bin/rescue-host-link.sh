#!/usr/bin/env bash
# Root-owned dedicated host helper. Only manages the exact rescue interface.
set -euo pipefail
DIR=/root/btcz-rescue-wireguard
source "$DIR/link.env"
[[ "$WG_IF" =~ ^host-wg[0-9]+$ ]] || exit 64
CONF="/etc/wireguard/$WG_IF.conf"
[[ -f "$CONF" && ! -L "$CONF" ]] || exit 65
exec 9>"$DIR/link.lock"
flock -n 9 || exit 0
# Certificate-verified HTTPS control, independent of the rescue tunnel.
# No action when HTTPS/authentication fails; preserve in-flight wallets.
answer="$(curl -fsS --max-time 8 --proto '=https' --config "$DIR/link.curl" "$LINK_URL")" || exit 0
[[ "$answer" =~ ^(off|on:[a-f0-9]{32})$ ]] || exit 0
names="$(docker ps -a --format '{{.Names}}')" || exit 0
active=0
grep -Fxq btcz-dedicated-rescue-session <<<"$names" && active=1
up(){ wg show "$WG_IF" >/dev/null 2>&1; }
down(){ if up; then wg-quick down "$CONF" || return 1; fi; ! up; }
if [[ "$answer" == off ]]; then
  # A stopped container is still a wallet. Never close a retained rescue.
  [[ "$active" == 0 ]] || exit 0
  down
  rm -f "$DIR/link-generation"
  exit 0
fi
nonce="${answer#on:}"
old="$(cat "$DIR/link-generation" 2>/dev/null || true)"
if [[ "$nonce" != "$old" && "$active" == 0 ]]; then down; fi
if ! up; then wg-quick up "$CONF"; old=""; fi
# Table=off: reinstall only the route to the VPS, never the default route.
ip route replace 10.99.0.1/32 dev "$WG_IF"
# Stimulate the handshake, even if ICMP replies are blocked.
if [[ "$nonce" != "$old" ]]; then ping -I "$WG_IF" -c 1 -W 1 10.99.0.1 >/dev/null 2>&1 || true; fi
printf '%s\n' "$nonce" > "$DIR/link-generation"
