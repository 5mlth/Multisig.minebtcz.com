#!/usr/bin/env bash
set -euo pipefail
PROJECT_DIR="${BTCZ_MULTISIG_DIR:-/opt/btcz-multisig-docker}"
KEYHOLDER_ID="$(printf '%s' "${1:-UNKNOWN}" | tr '[:lower:]' '[:upper:]' | tr -cd 'A-Z0-9_')"
STAGED_FILE="${2:-}"
TARGET_FILE="${3:-}"
cd "$PROJECT_DIR"

# v310: reject new jail connections during an installation, including key tests.
if [[ -e /run/lock/btcz-rescue-maintenance.lock ]]; then
  exec 7</run/lock/btcz-rescue-maintenance.lock
  flock -sn 7 || { echo 'Installation maintenance in progress; reconnect later.'; exit 75; }
  flock -u 7
  exec 7<&-
fi
if [[ -e /run/lock/btcz-rescue-install.lock ]]; then
  exec 8</run/lock/btcz-rescue-install.lock
  flock -sn 8 || { echo 'Installation maintenance in progress; reconnect later.'; exit 75; }
fi
echo "New SSH key test succeeded for $KEYHOLDER_ID."
echo "Applying permanent rotation and revoking the old key..."
sudo -n "$PROJECT_DIR/bin/rotation-root-helper.sh" confirm "$KEYHOLDER_ID" "$STAGED_FILE" "$TARGET_FILE"
echo "Done. This temporary test session will close."
sleep 1
exit 0
