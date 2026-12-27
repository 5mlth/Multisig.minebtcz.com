#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")"
[[ $EUID == 0 && -f .env && ! -L .env ]] || { echo "Run as root with bridge/.env"; exit 1; }
chmod 0600 .env
grep -qx 'BRIDGE_WALLET_DEDICATED=YES' .env || { echo "Refusing: confirm the RPC wallet is dedicated to Z-Text first."; exit 1; }
docker compose config --quiet
docker compose up -d --build
docker compose ps
