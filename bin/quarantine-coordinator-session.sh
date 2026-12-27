#!/bin/bash
# Root only, maintenance operation. Does not delete wallet or history.
set -euo pipefail
umask 077
[[ $EUID == 0 && "${1:-}" =~ ^rescue-[0-9]+-[a-f0-9]{8}$ && "${2:-}" == HOST_QUARANTINED ]] || { echo "Usage: $0 SESSION_ID HOST_QUARANTINED (after dedicated host quarantine)"; exit 64; }
sid="$1"
cd "$(dirname "$0")/.."
base=data/rescue
exec 9>/run/lock/btcz-coordinator-quarantine.lock
flock -n 9 || exit 75
[[ "$(jq -er .sessionId "$base/current-session.json")" == "$sid" ]] || { echo 'CURRENT_SESSION_MISMATCH'; exit 93; }
[[ "$(jq -er .sessionId "$base/sessions/$sid/plan.json")" == "$sid" ]] || exit 93
host="$(jq -er '.dedicatedHost' "$base/sessions/$sid/start-authorized.json")"
[[ "$host" =~ ^[A-Z0-9_]+$ ]] || exit 93
# Verify the actual configured host using its deploy identity. Never infer safety from VPS docker=stopped.
export BTCZ_MULTISIG_DIR="$PWD" BTCZ_DEDICATED_HOST_ID="$host"
bin/remote-host-orchestrator.sh empty-check
# Stop only this project's two services during pointer archival.
if docker compose version >/dev/null 2>&1; then compose=(docker compose); else compose=(docker-compose); fi
"${compose[@]}" stop btcz-multisig btcz-rescue-controller
trap '"${compose[@]}" start btcz-multisig btcz-rescue-controller' EXIT
[[ "$(jq -er .sessionId "$base/current-session.json")" == "$sid" ]] || exit 93
bin/remote-host-orchestrator.sh relay-stop
bin/remote-host-orchestrator.sh empty-check
q="$base/quarantine/$sid-$(date -u +%Y%m%dT%H%M%SZ)"
install -d -m 700 "$base/quarantine" "$q"
mv -- "$base/sessions/$sid" "$q/session"
if [[ -f "$base/status.json" ]] && [[ "$(jq -r .sessionId "$base/status.json")" == "$sid" ]]; then mv -- "$base/status.json" "$q/status.json"; fi
mv -- "$base/current-session.json" "$q/current-session.json"
sync -f "$q"
echo "COORDINATOR_QUARANTINED: $q"
echo "Public Z wallet registry and blockchain cache retained."
