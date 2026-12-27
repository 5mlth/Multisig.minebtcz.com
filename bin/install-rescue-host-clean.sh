#!/bin/bash
# Dedicated host cleanup. Full install purge or scoped fresh Rescue deployment.
set -euo pipefail
case "${1:-}" in
  PURGE_RESCUE_SESSIONS) fresh=0 ;;
  FRESH_RESCUE) fresh=1 ;;
  *) echo 'Cleanup operation required.' >&2; exit 64 ;;
esac
base=/opt/btcz-rescue-host
name=btcz-dedicated-rescue-session
[[ ! -L "$base" ]] || exit 65
# Docker's exact rescue volume names; no global prune.
volumes=()
names="$(docker ps -a --format '{{.Names}}')"
if grep -Fxq "$name" <<<"$names"; then
  mount="$(docker inspect -f '{{range .Mounts}}{{if eq .Destination "/session"}}{{.Source}}{{end}}{{end}}' "$name")"
  [[ "$mount" == "$base/current/session" ]] || { echo 'Unknown session mount, refusing purge.' >&2; exit 65; }
  v="$(docker inspect -f '{{range .Mounts}}{{if and (eq .Destination "/root/.bitcoinz") (eq .Type "volume")}}{{.Name}}{{end}}{{end}}' "$name")"
  [[ "$v" =~ ^btcz-rescue-[0-9]+-[a-f0-9]{8}_rescue-runtime$ || "$v" =~ ^(btcz-dedicated-host_current|current|btcz-multisig-docker)_rescue-runtime$ || "$v" == rescue-runtime ]] || { echo 'Unknown Rescue runtime volume.' >&2; exit 65; }
  volumes+=("$v")
fi
# A fresh deployment replaces only the current Rescue package and its runtime.
# An explicit full install additionally clears older archived Rescue state.
sid=''
if [[ "$fresh" = 1 && -f "$base/current/session/plan.json" && ! -L "$base/current/session/plan.json" ]]; then
  sid="$(jq -er '.sessionId' "$base/current/session/plan.json" 2>/dev/null || true)"
  [[ "$sid" =~ ^rescue-[0-9]+-[a-f0-9]{8}$ ]] || sid=''
fi
all="$(docker volume ls --format '{{.Name}}')"
while IFS= read -r v; do
  if [[ "$fresh" = 1 ]]; then
    if [[ -n "$sid" && "$v" == "btcz-${sid}_rescue-runtime" ]]; then volumes+=("$v"); fi
    continue
  fi
  if [[ "$v" =~ ^btcz-rescue-[0-9]+-[a-f0-9]{8}_rescue-runtime$ || "$v" =~ ^(btcz-dedicated-host_current|current|btcz-multisig-docker)_rescue-runtime$ ]]; then
    volumes+=("$v")
  elif [[ "$v" == rescue-runtime ]]; then
    label="$(docker volume inspect -f '{{index .Labels "com.docker.compose.project"}}' "$v")"
    if [[ "$label" =~ ^(btcz-dedicated-host|current|btcz-multisig-docker|btcz-rescue-[0-9]+-[a-f0-9]{8})$ ]]; then volumes+=("$v"); fi
  fi
done <<<"$all"
for v in "${volumes[@]}"; do
  users="$(docker ps -a --filter "volume=$v" --format '{{.Names}}')"
  if [[ -n "$users" && "$users" != "$name" ]]; then echo "Volume used by another container: $v" >&2; exit 65; fi
done
# Ensure cleanup can reach root-created files, without mounting the whole host.
paths=()
targets=("$base/current" "$base/logs" "$base/incoming")
if [[ "$fresh" = 0 ]]; then targets+=("$base/archive" /opt/btcz-rescue-quarantine); fi
for d in "${targets[@]}"; do
  [[ ! -L "$d" ]] || { echo 'Unexpected symlink; refusing purge.' >&2; exit 65; }
  [[ ! -d "$d" ]] || paths+=("$d")
done
if [[ $EUID != 0 && ${#paths[@]} -gt 0 ]]; then
  # Prefer the already-built rescue image for filesystem cleanup; no
  # network pull required on a host with that image. Never run its entrypoint.
  if docker image inspect btcz-dedicated-rescue-session:local >/dev/null 2>&1; then
    cleaner_image=btcz-dedicated-rescue-session:local
  else
    cleaner_image=alpine:3.20
    docker image inspect "$cleaner_image" >/dev/null 2>&1 || docker pull "$cleaner_image" >/dev/null
  fi
fi
if grep -Fxq "$name" <<<"$names"; then
  docker update --restart=no "$name" >/dev/null
  docker stop -t 60 "$name" >/dev/null
  docker rm "$name" >/dev/null
fi
if [[ ${#volumes[@]} -gt 0 ]]; then
  printf 'Cleaning dedicated Rescue runtime volumes (including orphaned volumes).\n'
fi
for v in $(printf '%s\n' "${volumes[@]}" | sort -u); do
  docker volume rm "$v" >/dev/null
done
for d in "${paths[@]}"; do
  keep=''
  [[ "$d" != "$base/incoming" ]] || keep=btcz-chain-bootstrap.tar
  if [[ $EUID == 0 ]]; then
    find "$d" -mindepth 1 -maxdepth 1 ! -name "$keep" -exec rm -rf -- {} +
    [[ -z "$(find "$d" -mindepth 1 -maxdepth 1 ! -name "$keep" -print -quit)" ]] || exit 65
  else
    docker run --rm --network none --user 0:0 --entrypoint /bin/sh --mount "type=bind,source=$d,target=/target" "$cleaner_image" \
      -ec 'find /target -mindepth 1 -maxdepth 1 ! -name "$1" -exec rm -rf -- {} +; test -z "$(find /target -mindepth 1 -maxdepth 1 ! -name "$1" -print -quit)"' sh "$keep"
  fi
done
names="$(docker ps -a --format '{{.Names}}')"
if grep -Fxq "$name" <<<"$names"; then echo "Rescue container still exists" >&2; exit 65; fi
left="$(docker volume ls --format '{{.Name}}')"
for v in "${volumes[@]}"; do
  if grep -Fxq "$v" <<<"$left"; then echo "Rescue volume still exists: $v" >&2; exit 65; fi
done
if [[ -e "$base/current/session/plan.json" || -L "$base/current/session/plan.json" ]]; then
  echo 'Old Rescue plan still exists; cleanup incomplete.' >&2; exit 65
fi
echo HOST_INSTALL_RESCUE_CLEAN
