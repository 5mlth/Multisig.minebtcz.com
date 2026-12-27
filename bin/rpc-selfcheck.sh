#!/bin/bash
set -euo pipefail
RPC_PORT="${BTCZ_RPC_PORT:-1979}"
RPC_USER="${BTCZ_RPC_USER:-}"
RPC_PASSWORD="${BTCZ_RPC_PASSWORD:-}"
CLI="${BTCZ_CLI_PATH:-${BTCZ_BIN_HOST_DIR:-/root/btcz-bin}/bitcoinz-cli}"
CANDIDATES=()
[ -n "${BTCZ_NODE_RPC_HOST:-}" ] && CANDIDATES+=("$BTCZ_NODE_RPC_HOST")
[ -n "${BTCZ_RPC_HOST:-}" ] && CANDIDATES+=("$BTCZ_RPC_HOST")
CANDIDATES+=("host.docker.internal" "172.17.0.1" "10.99.0.1")
seen=""
echo "RPC selfcheck candidates on port $RPC_PORT"
for h in "${CANDIDATES[@]}"; do
  case " $seen " in *" $h "*) continue;; esac
  seen="$seen $h"
  echo -n " - $h:$RPC_PORT ... "
  if command -v nc >/dev/null 2>&1; then
    if nc -z -w 2 "$h" "$RPC_PORT" >/dev/null 2>&1; then echo "tcp open"; else echo "tcp closed/refused"; fi
  elif [ -x "$CLI" ]; then
    if "$CLI" -rpcconnect="$h" -rpcport="$RPC_PORT" -rpcuser="$RPC_USER" -rpcpassword="$RPC_PASSWORD" getblockcount >/dev/null 2>&1; then echo "rpc ok"; else echo "rpc failed"; fi
  else
    echo "no nc/cli to test"
  fi
done
