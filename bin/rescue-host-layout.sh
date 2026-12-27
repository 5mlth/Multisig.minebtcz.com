#!/usr/bin/env bash
# Runs on the authenticated dedicated host. Never delete an old rescue package.
set -euo pipefail
action="${1:?}"; BASE="${2:?}"
refuse(){ printf '%s\n' "$1" >&2; exit 93; }
check_layout(){
  local names entries volumes
  names="$(docker ps -a --format '{{.Names}}')" || exit 86
  if grep -Fxq btcz-dedicated-rescue-session <<<"$names"; then
    refuse HOST_LAYOUT_CONTAINER_PRESENT
  fi
  [[ ! -L "$BASE" && ! -L "$BASE/current" && ! -L "$BASE/incoming" ]] || refuse HOST_LAYOUT_CONTENT_PRESENT
  if [[ -e "$BASE/current/session/plan.json" || -L "$BASE/current/session/plan.json" ]]; then
    refuse HOST_LAYOUT_PLAN_PRESENT
  fi
  volumes="$(docker volume ls --format '{{.Name}}')" || exit 86
  if grep -Eq '^(btcz-rescue-[0-9]+-[a-f0-9]{8}|btcz-dedicated-host_current|current|btcz-multisig-docker)_rescue-runtime$' <<<"$volumes"; then
    echo HOST_LAYOUT_ORPHAN_RUNTIME >&2
  fi
  if [[ -e "$BASE/current" ]]; then
    [[ -d "$BASE/current" ]] || refuse HOST_LAYOUT_CONTENT_PRESENT
    # Empty directory scaffolding is harmless. Any file, symlink or special
    # entry (including inaccessible content) must be preserved.
    entries="$(find "$BASE/current" -mindepth 1 ! -type d -print -quit)" || refuse HOST_LAYOUT_CONTENT_PRESENT
    [[ -z "$entries" ]] || refuse HOST_LAYOUT_CONTENT_PRESENT
  fi
}
prepare_layout(){
  local remaining
  check_layout
  mkdir -p "$BASE/current" "$BASE/incoming" "$BASE/archive" "$BASE/logs"
  # rmdir can only remove empty directories; never use rm -rf on current.
  find "$BASE/current" -mindepth 1 -depth -type d -exec rmdir -- {} \; || refuse HOST_LAYOUT_CONTENT_PRESENT
  remaining="$(find "$BASE/current" -mindepth 1 -print -quit)" || refuse HOST_LAYOUT_CONTENT_PRESENT
  [[ -z "$remaining" ]] || refuse HOST_LAYOUT_CONTENT_PRESENT
  chmod 700 "$BASE" "$BASE/current" "$BASE/incoming" "$BASE/archive" "$BASE/logs"
  echo REMOTE_LAYOUT_RESET_OK
}
case "$action" in
  check) check_layout; echo HOST_LAYOUT_READY ;;
  prepare) prepare_layout ;;
  deploy)
    pkg="${3:?}"
    [[ "$pkg" != */* && "$pkg" == *.tar ]] || exit 64
    prepare_layout
    # An interrupted transfer/extraction must never leave a partial current
    # package. Stage outside current, on the same filesystem.
    stage="$(mktemp -d "$BASE/incoming/.deploy-XXXXXXXX")"
    trap 'rm -rf -- "$stage"' EXIT
    tar -xf "$BASE/incoming/$pkg" -C "$stage" --strip-components=1
    for f in start-host.sh stop-host.sh status-host.sh cleanup-host.sh; do
      [[ -f "$stage/$f" && ! -L "$stage/$f" ]] || exit 49
      chmod +x "$stage/$f"
    done
    [[ -s "$stage/session/plan.json" && ! -L "$stage/session/plan.json" ]] || exit 49
    sid="$(jq -er '.sessionId' "$stage/session/plan.json")"
    [[ "$sid" =~ ^rescue-[0-9]+-[a-f0-9]{8}$ ]] || exit 49
    [[ -z "${4:-}" || "$sid" == "$4" ]] || exit 49
    [[ -s "$stage/session/plan.hash" && "$(cat "$stage/session/plan.hash")" == "$(jq -er '.planHash' "$stage/session/plan.json")" ]] || exit 49
    # Recheck after extraction; mv -T cannot replace a nonempty directory.
    check_layout
    remaining="$(find "$BASE/current" -mindepth 1 -print -quit)" || refuse HOST_LAYOUT_CONTENT_PRESENT
    [[ -z "$remaining" ]] || refuse HOST_LAYOUT_CONTENT_PRESENT
    [[ "$(stat -c %d "$stage")" == "$(stat -c %d "$BASE/current")" ]] || refuse HOST_LAYOUT_CONTENT_PRESENT
    mv -T -- "$stage" "$BASE/current"
    trap - EXIT
    echo DEPLOY_OK
    ;;
  *) exit 64 ;;
esac
