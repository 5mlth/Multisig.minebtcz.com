#!/bin/bash
# Deliberate recovery-safe archival, only on the dedicated Debian host.
set -euo pipefail
umask 077
[[ $EUID == 0 && "${1:-}" == QUARANTINE ]] || { echo "Usage (dedicated host root): $0 QUARANTINE"; exit 64; }
base=/opt/btcz-rescue-host
name=btcz-dedicated-rescue-session
[[ -d "$base" && ! -L "$base" ]] || exit 65
exec 9>/run/lock/btcz-host-quarantine.lock
flock -n 9 || exit 75
q="/opt/btcz-rescue-quarantine/$(date -u +%Y%m%dT%H%M%SZ)-$$"
install -d -m 700 /opt/btcz-rescue-quarantine "$q"
names="$(docker ps -a --format '{{.Names}}')"
if grep -Fxq "$name" <<<"$names"; then
  # Inspect metadata can contain secrets: keep it root-only on THIS host.
  docker inspect "$name" > "$q/container-inspect.json"
  python3 - "$q/container-inspect.json" "$base" <<'PY'
import json,sys,os
m=json.load(open(sys.argv[1]))[0]['Mounts']
v=[x for x in m if x.get('Destination')=='/root/.bitcoinz' and x.get('Type')=='volume' and x.get('Name')]
b=[x for x in m if x.get('Destination')=='/session' and x.get('Type')=='bind' and x.get('Source')==sys.argv[2]+'/current/session']
if len(v)!=1 or len(b)!=1: raise SystemExit('Unknown wallet/session mount; no container removed.')
open(os.path.join(os.path.dirname(sys.argv[1]),'preserved-volume.txt'),'w').write(v[0]['Name']+'\n')
PY
  docker volume inspect "$(cat "$q/preserved-volume.txt")" >/dev/null
  docker update --restart=no "$name" >/dev/null
  docker stop -t 60 "$name" >/dev/null
  # Leave the named wallet volume intact. Do not use docker rm -v.
  docker rm "$name" >/dev/null
fi
if [[ -d "$base/current" && ! -L "$base/current" ]]; then mv -- "$base/current" "$q/current"; fi
install -d -m 700 -o btcz-rescue -g "$(id -gn btcz-rescue)" "$base/current"
sync -f "$q"
echo "HOST_QUARANTINED: $q"
echo "Wallet volume, if any, preserved. Do not prune Docker volumes."
