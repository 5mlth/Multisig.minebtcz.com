#!/bin/bash
# v313: ordinary stop is intentionally non-destructive. The updater invokes
# this before install.sh, which owns all verified session cleanup.
set -euo pipefail
[[ $EUID == 0 ]] || { echo 'Run as root.' >&2; exit 77; }
cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")"
echo 'BTCZ coordinator stop (non-destructive)'
echo 'Leaving WireGuard, SSH identity, Rescue host and recovery data intact.'
# Keep the network available for the installer's authenticated remote cleanup.
docker compose stop btcz-multisig btcz-rescue-controller
echo 'Coordinator services stopped. Run install.sh for verified session purge.'
