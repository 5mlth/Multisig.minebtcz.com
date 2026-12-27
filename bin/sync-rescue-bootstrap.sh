#!/usr/bin/env bash
# Sourced on the coordinator. Only the blockchain tar is resumable; packages
# containing session material retain their original transfer/cleanup lifecycle.
bootstrap_receiver() (
  set -euo pipefail
  umask 077
  local base="$1" hash="$2" total="$3" height="$4" action="$5" offset="${6:-0}" chunk_timeout="${7:-90}"
  local dir="$base/.bootstrap-transfer" part marker current stage cache actual chunk next rc
  [[ "$hash" =~ ^[0-9a-f]{64}$ && "$total" =~ ^[1-9][0-9]*$ && "$height" =~ ^[0-9]+$ && "$offset" =~ ^[0-9]+$ ]]
  [[ "$chunk_timeout" =~ ^[1-9][0-9]{0,3}$ ]] || exit 88
  mkdir -p -- "$dir"
  test ! -L "$dir"
  chmod 700 "$dir"
  part="$dir/snapshot.part"
  marker="$dir/snapshot.sha256"
  # Never append to or extract a file another transfer is modifying.
  test ! -L "$dir/lock"
  exec 9>"$dir/lock"
  # Compatibility repair for an orphaned v292/v293 receiver. Only the
  # deploy account's old cat with stdout on this exact partial inode AND
  # inherited fd 9 on this exact lock inode is eligible. Never unlink locks,
  # kill sshd/daemons, or interrupt a checksum/extraction process.
  recover_legacy_receiver() {
    local now modified signature lock_id part_id proc parent uid comm start
    local candidate="" candidate_start="" candidate_parent=""
    [ "$action" = probe ] || return 1
    test -f "$part" && test ! -L "$part" && test -f "$marker" && test ! -L "$marker" || return 1
    test "$(cat "$marker" 2>/dev/null)" = "$hash $total" || return 1
    modified="$(stat -c %Y -- "$part")" || return 1
    now="$(date +%s)" || return 1
    [ "$((now-modified))" -ge 120 ] || return 1
    signature="$(stat -c '%d:%i:%s:%y' -- "$part")" || return 1
    lock_id="$(stat -c '%d:%i' -- "$dir/lock")" || return 1
    part_id="$(stat -c '%d:%i' -- "$part")" || return 1
    uid="$(id -u)" || return 1
    for proc in /proc/[0-9]*; do
      IFS= read -r comm 2>/dev/null < "$proc/comm" || continue
      [ "$comm" = cat ] || continue
      [ "$(stat -c %u "$proc" 2>/dev/null)" = "$uid" ] || continue
      [ "$(stat -Lc '%d:%i' "$proc/fd/9" 2>/dev/null)" = "$lock_id" ] || continue
      [ "$(stat -Lc '%d:%i' "$proc/fd/1" 2>/dev/null)" = "$part_id" ] || continue
      parent="$(awk '/^PPid:/ {print $2}' "$proc/status" 2>/dev/null)" || continue
      [[ "$parent" =~ ^[1-9][0-9]*$ ]] || continue
      [ "$(cat "/proc/$parent/comm" 2>/dev/null)" = bash ] || continue
      [ "$(stat -c %u "/proc/$parent" 2>/dev/null)" = "$uid" ] || continue
      [ "$(stat -Lc '%d:%i' "/proc/$parent/fd/9" 2>/dev/null)" = "$lock_id" ] || continue
      start="$(awk '{print $22}' "$proc/stat" 2>/dev/null)" || continue
      [[ "$start" =~ ^[0-9]+$ ]] || continue
      [ -z "$candidate" ] || return 1
      candidate="${proc##*/}"
      candidate_start="$start"
      candidate_parent="$parent"
    done
    [ -n "$candidate" ] || return 1
    proc="/proc/$candidate"
    # Recheck identity and unchanged partial immediately before signalling.
    [ "$(awk '{print $22}' "$proc/stat" 2>/dev/null)" = "$candidate_start" ] || return 1
    [ "$(awk '/^PPid:/ {print $2}' "$proc/status" 2>/dev/null)" = "$candidate_parent" ] || return 1
    [ "$(stat -c %u "$proc" 2>/dev/null)" = "$uid" ] || return 1
    [ "$(stat -Lc '%d:%i' "$proc/fd/9" 2>/dev/null)" = "$lock_id" ] || return 1
    [ "$(stat -Lc '%d:%i' "$proc/fd/1" 2>/dev/null)" = "$part_id" ] || return 1
    [ "$(stat -c '%d:%i:%s:%y' -- "$part")" = "$signature" ] || return 1
    kill -TERM "$candidate" || return 1
    echo BOOTSTRAP_LEGACY_RECEIVER_STOPPED >&2
  }
  if ! flock -x -n 9; then
    recover_legacy_receiver || true
    flock -x -w 20 9 || { echo BOOTSTRAP_LOCK_BUSY >&2; exit 75; }
  fi
  test ! -L "$part" && test ! -L "$marker"
  if [ "$action" = probe ]; then
    if [ "$(cat "$marker" 2>/dev/null || true)" != "$hash $total" ]; then
      rm -f -- "$part" "$marker"
      printf '%s %s\n' "$hash" "$total" > "$marker"
    fi
    touch "$part"
    chmod 600 "$part" "$marker"
    current="$(stat -c %s -- "$part")"
    if [ "$current" -gt "$total" ]; then
      : > "$part"
      current=0
    fi
    printf '%s\n' "$current"
    exit 0
  fi
  test "$(cat "$marker")" = "$hash $total"
  current="$(stat -c %s -- "$part")"
  if [ "$action" = append ]; then
    test "$current" = "$offset" && test "$current" -lt "$total"
    # A disconnected SSH channel can leave stdin open indefinitely. Limit
    # each 1 MiB read/write to a bounded time, not the entire multi-hour
    # stream. Keep the same lock across chunks, and retain committed bytes.
    command -v timeout >/dev/null && command -v dd >/dev/null || {
      echo BOOTSTRAP_RECEIVER_TOOLS_MISSING >&2; exit 86;
    }
    while [ "$current" -lt "$total" ]; do
      chunk=$((total-current))
      [ "$chunk" -le 1048576 ] || chunk=1048576
      if timeout -k 5s "${chunk_timeout}s" dd bs=1048576 iflag=fullblock,count_bytes count="$chunk" status=none >> "$part"; then
        next="$(stat -c %s -- "$part")"
        # dd can succeed on short EOF. The saved prefix remains valid.
        [ "$next" -eq "$((current+chunk))" ] || { echo BOOTSTRAP_RECEIVER_SHORT >&2; exit 74; }
        current="$next"
      else
        rc=$?
        if [ "$rc" -eq 124 ] || [ "$rc" -eq 137 ]; then
          echo BOOTSTRAP_RECEIVER_TIMEOUT >&2
        else
          echo BOOTSTRAP_RECEIVER_IO_ERROR >&2
        fi
        exit 74
      fi
    done
    test "$(stat -c %s -- "$part")" = "$total"
    exit 0
  fi
  test "$action" = install && test "$current" = "$total"
  echo "BOOTSTRAP_VERIFY_START"
  actual="$(sha256sum -- "$part")"
  if [ "${actual%% *}" != "$hash" ]; then
    # A bad prefix must never be reused forever or extracted.
    rm -f -- "$part" "$marker"
    echo "ERROR: blockchain snapshot SHA256 mismatch; retry from zero" >&2
    exit 88
  fi
  echo "BOOTSTRAP_UPLOAD_COMPLETE bytes=$total"
  # Extract privately; only a completed cache is eligible for reuse.
  cache="$base/template-cache/.bitcoinz"
  stage="$base/template-cache/.bootstrap-stage"
  mkdir -p -- "$base/template-cache"
  test ! -L "$stage" && test ! -L "$cache"
  rm -rf -- "$stage"
  mkdir -m 700 -- "$stage"
  tar --no-same-owner -xpf "$part" -C "$stage"
  test -d "$stage/blocks" && test -d "$stage/chainstate"
  printf '%s\n' "$height" > "$stage/bootstrap-height.txt"
  chmod 700 "$stage"
  rm -rf -- "$cache"
  mv -T -- "$stage" "$cache"
  rm -f -- "$part" "$marker"
  echo "BOOTSTRAP_REMOTE_CACHE_READY height=$height"
)

bootstrap_remote() {
  local command definition
  definition="$(declare -f bootstrap_receiver)"
  printf -v command 'bash -c %q bootstrap-receiver %q' "$definition"$'\n''bootstrap_receiver "$@"' "$REMOTE_BASE"
  local arg
  for arg in "$@"; do printf -v command '%s %q' "$command" "$arg"; done
  remote "$command"
}

sync_rescue_bootstrap() (
  set -euo pipefail
  local src="$1" height="$2" fd pinned total hash offset attempt
  local meter="$(dirname "${BASH_SOURCE[0]}")/transfer-meter.py"
  local retries="${BTCZ_BOOTSTRAP_RETRIES:-12}" delay="${BTCZ_BOOTSTRAP_RETRY_DELAY:-5}"
  local chunk_timeout="${BTCZ_BOOTSTRAP_CHUNK_TIMEOUT:-90}"
  [[ "$chunk_timeout" =~ ^[1-9][0-9]{0,3}$ ]] || exit 88
  # Pin the open inode: a new stable-link publication cannot splice two tars.
  exec {fd}< "$src" || exit 88
  pinned="/proc/$BASHPID/fd/$fd"
  total="$(stat -Lc %s -- "$pinned")" || exit 88
  test "$total" -gt 0 && [[ "$height" =~ ^[0-9]+$ ]] || exit 88
  echo BOOTSTRAP_IDENTITY_START
  hash="$(sha256sum -- "$pinned")" || exit 88
  hash="${hash%% *}"
  echo "BTCZ_COPY_START kind=bootstrap total=$total"
  for ((attempt=1; attempt<=retries; attempt++)); do
    if offset="$(bootstrap_remote "$hash" "$total" "$height" probe)" && [[ "$offset" =~ ^[0-9]+$ ]] && [ "$offset" -le "$total" ]; then
      echo "BTCZ_BOOTSTRAP_RESUME bytes=$offset total=$total"
      if [ "$offset" = "$total" ]; then
        bootstrap_remote "$hash" "$total" "$height" install
        exit $?
      fi
      if tail -c "+$((offset+1))" -- "$pinned" |
         python3 "$meter" "$total" "$offset" |
         bootstrap_remote "$hash" "$total" "$height" append "$offset" "$chunk_timeout"; then
        bootstrap_remote "$hash" "$total" "$height" install
        exit $?
      fi
    else
      echo BOOTSTRAP_PROBE_FAILED
    fi
    echo "BTCZ_BOOTSTRAP_RETRY attempt=$attempt max=$retries delay=$delay"
    [ "$attempt" -ge "$retries" ] || sleep "$delay"
  done
  echo "ERROR: blockchain transfer interrupted; partial snapshot retained for next rescue" >&2
  exit 88
)
