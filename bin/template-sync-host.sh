#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
# Always refresh binaries before syncing the template.
BTCZ_BINARY_SOURCE_ZD="${BTCZ_BINARY_SOURCE_ZD:-/root/btcz-bin/bitcoinzd}" \
BTCZ_BINARY_SOURCE_CLI="${BTCZ_BINARY_SOURCE_CLI:-/root/btcz-bin/bitcoinz-cli}" \
BTCZ_BIN_TARGET_DIR="${BTCZ_BIN_TARGET_DIR:-/root/btcz-bin}" \
./bin/update-binaries-host.sh

docker build -t btcz-rescue-image:local ./rescue-image
# Run through controller if stack is up; otherwise run profile service directly.
if docker compose ps btcz-rescue-controller 2>/dev/null | grep -q btcz-rescue-controller; then
  docker compose exec -T btcz-rescue-controller /app/bin/sync-template.sh
else
  docker compose --profile template run --rm btcz-template-sync
fi
