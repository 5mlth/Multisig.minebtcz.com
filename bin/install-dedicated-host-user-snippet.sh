#!/usr/bin/env bash
set -euo pipefail
USER_NAME="${1:-btcz-rescue}"
BASE="${2:-/opt/btcz-rescue-host}"
if [ "$EUID" -ne 0 ]; then echo "Run as root on dedicated host." >&2; exit 1; fi
id "$USER_NAME" >/dev/null 2>&1 || useradd -m -s /bin/bash "$USER_NAME"
usermod -aG docker "$USER_NAME" 2>/dev/null || true
mkdir -p "$BASE/incoming" "$BASE/current" "$BASE/archive" "$BASE/logs"
chown -R "$USER_NAME:$USER_NAME" "$BASE"
chmod 700 "$BASE" "$BASE/incoming" "$BASE/current" "$BASE/archive" "$BASE/logs"
echo "Dedicated host user ready: $USER_NAME"
echo "NOTE: docker group is root-equivalent. Use this only on a dedicated rescue host."
