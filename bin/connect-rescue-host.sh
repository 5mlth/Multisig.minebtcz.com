#!/usr/bin/env bash
set -euo pipefail
P="$(cd "$(dirname "$0")/.." && pwd)"
host="${BTCZ_DEDICATED_HOST_ID:-}"
[[ "$host" =~ ^[A-Z0-9_]{1,32}$ && "$host" != UNKNOWN ]] || exit 64
"$P/bin/wireguard-lifecycle.sh" start "$host"
echo "Waiting 5 seconds for WireGuard before SSH verification..."
sleep 5
for ((i=1;i<=6;i++)); do
  echo "Checking authenticated SSH ($i/6)..."
  if result="$(LC_ALL=C "$P/bin/remote-host-orchestrator.sh" status 2>&1)"; then
    printf '%s\n' "$result"; exit 0
  else rc=$?; fi
  printf '%s\n' "$result"
  if [[ "$rc" != 255 ]] || ! grep -Eiq 'no route to host|connection timed out|operation timed out|network is unreachable|connection refused|connection reset' <<<"$result"; then exit "$rc"; fi
  ((i==6)) || sleep 5
done
echo "Rescue Host unavailable. Ensure the V333 host-link timer is installed and the host has HTTPS access." >&2
exit 255
