#!/usr/bin/env bash
set -euo pipefail

echo "BTCZ Rescue VM network self-check"
echo "================================="n
DEFAULT_ROUTE="$(ip route show default 2>/dev/null | head -1 || true)"
if [ -z "$DEFAULT_ROUTE" ]; then
  echo "FAIL: no default route. Fix the VM NAT/Bridge network before rescue."
  exit 1
fi

echo "Default route: $DEFAULT_ROUTE"
if ip route show default 2>/dev/null | grep -q 'host-wg0'; then
  echo "FAIL: default route points to host-wg0. WireGuard must never be the internet gateway."
  exit 2
fi

if ip route show 10.99.0.0/24 2>/dev/null | grep -q 'host-wg0'; then
  echo "WireGuard rescue route: OK"
else
  echo "WireGuard rescue route: not active yet"
fi

echo "Internet ping test:"
ping -c 2 -W 2 1.1.1.1 >/dev/null && echo "OK: internet reachable" || echo "WARN: internet ping failed"

echo "DNS test:"
getent hosts multisig.example.invalid >/dev/null && echo "OK: DNS reachable" || echo "WARN: DNS failed"
