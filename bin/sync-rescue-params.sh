#!/usr/bin/env bash
# Sourced by remote-host-orchestrator.sh. Transfer public proving parameters
# only, never the whole source directory or arbitrary README/metadata files.
sync_rescue_params() {
  local src="$1" cache="$REMOTE_BASE/zcash-params" file manifest bytes cmd
  local -a files=(sapling-spend.params sapling-output.params)
  # Legacy public Sprout parameters, when supplied by the installed daemon.
  for file in sprout-groth16.params sprout-proving.key sprout-verifying.key; do
    if [ -e "$src/$file" ] || [ -L "$src/$file" ]; then files+=("$file"); fi
  done
  for file in "${files[@]}"; do
    if [ ! -f "$src/$file" ] || [ -L "$src/$file" ] || [ ! -s "$src/$file" ] || [ ! -r "$src/$file" ]; then
      echo "ERROR: parameter missing or unreadable: $src/$file. Run bin/update-params-host.sh on the coordinator as root." >&2
      return 86
    fi
  done
  # Validate the cache against the coordinator, not merely a nonempty file.
  manifest="$(cd "$src" && sha256sum -- "${files[@]}")" || return 86
  # Reused caches must also have usable directory/file permissions. If an old
  # root-owned file cannot be repaired, stage a fresh copy instead.
  local verify_script='
set -euo pipefail
cache="$1"
shift
test -d "$cache"
test ! -L "$cache"
if [ "$(stat -c %a -- "$cache")" != 755 ]; then chmod 755 "$cache"; fi
cd "$cache"
for file in "$@"; do
  test -f "$file"
  test ! -L "$file"
  test -r "$file"
  if [ "$(stat -c %a -- "$file")" != 644 ]; then chmod 644 "$file"; fi
done
sha256sum --status -c -
'
  printf -v cmd 'bash -c %q params-verify %q' "$verify_script" "$cache"
  for file in "${files[@]}"; do printf -v cmd '%s %q' "$cmd" "$file"; done
  if printf '%s\n' "$manifest" | remote "$cmd" >/dev/null 2>&1; then
    echo "ZCASH_PARAMS_REUSE_OK (SHA256 match)"
    return 0
  fi
  # Fail before sending hundreds of MiB if host prerequisites are broken.
  printf -v cmd 'test -d %q && test -w %q && command -v flock >/dev/null && command -v sha256sum >/dev/null' "$REMOTE_BASE" "$REMOTE_BASE"
  if ! remote "$cmd"; then
    echo "ERROR: Rescue host needs a writable base, flock and sha256sum before parameter sync." >&2
    return 86
  fi
  bytes=0
  for file in "${files[@]}"; do
    bytes=$((bytes + $(stat -c %s -- "$src/$file")))
  done
  echo "Syncing BTCZ/Zcash params to dedicated host cache over WireGuard from $src ..."
  echo "PARAMS_TRANSFER_SIZE_BYTES=$bytes"

  # Extract under an owned staging directory. This avoids inheriting source
  # directory modes and avoids overwriting root-owned files in the old cache.
  # Publish only after the complete transfer has passed its checksum check.
  local receive_script='
set -euo pipefail
base="$1"
manifest="$2"
shift 2
cache="$base/zcash-params"
test -d "$base" && test -w "$base" || { echo "ERROR: Rescue host base is not writable by deploy user: $base" >&2; exit 86; }
stage="$(mktemp -d "$base/.zcash-params-stage.XXXXXX")"
old="$stage.old"
trap "rm -rf -- \"\$stage\"" EXIT
tar --no-same-owner --no-same-permissions -xf - -C "$stage" -- "$@"
for file in "$@"; do
  test -f "$stage/$file"
  test ! -L "$stage/$file"
  test -s "$stage/$file"
  chmod 644 "$stage/$file"
done
(cd "$stage" && printf "%s\n" "$manifest" | sha256sum --status -c -)
chmod 755 "$stage"
# Serialize only the final promotion. Never expose an incomplete cache.
(
  flock -x 9
  if [ -e "$cache" ] || [ -L "$cache" ]; then mv -T -- "$cache" "$old"; fi
  if ! mv -T -- "$stage" "$cache"; then
    if [ -e "$old" ] || [ -L "$old" ]; then mv -T -- "$old" "$cache"; fi
    exit 86
  fi
  if [ -e "$old" ] || [ -L "$old" ]; then
    rm -rf -- "$old" || echo "WARN: remove obsolete params cache manually: $old" >&2
  fi
) 9>"$base/.zcash-params-sync.lock"
echo PARAMS_SYNC_OK
'
  # SSH command uses the configured bash login shell. Quote all values,
  # including the multiline checksum manifest and the fixed filenames.
  printf -v cmd 'bash -c %q params-receiver %q %q' "$receive_script" "$REMOTE_BASE" "$manifest"
  for file in "${files[@]}"; do printf -v cmd '%s %q' "$cmd" "$file"; done
  if [ "${BTCZ_DASHBOARD:-0}" = 1 ] && command -v python3 >/dev/null 2>&1; then
    # GNU tar headers, file padding, end markers and default 10 KiB records.
    local tar_bytes=1024 size
    for file in "${files[@]}"; do
      size="$(stat -c %s -- "$src/$file")" || return 86
      tar_bytes=$((tar_bytes + 512 + (size+511)/512*512))
    done
    tar_bytes=$(((tar_bytes+10239)/10240*10240))
    (cd "$src" && tar -cf - -- "${files[@]}") | python3 "$(dirname "${BASH_SOURCE[0]}")/transfer-meter.py" "$tar_bytes" | remote "$cmd"
  elif command -v pv >/dev/null 2>&1; then
    echo "PARAMS_TRANSFER_PROGRESS: compact progress every 10 seconds (no terminal flood)."
    (cd "$src" && tar -cf - -- "${files[@]}") | pv -ptebar -i 10 -s "$bytes" | remote "$cmd"
  else
    echo "PARAMS_TRANSFER_PROGRESS: pv not installed; streaming tar."
    (cd "$src" && tar -cf - -- "${files[@]}") | remote "$cmd"
  fi
}
