#!/bin/bash
# Shared non-mutating check for host, coordinator, package and Rescue.
set -euo pipefail
dir="${1:?binary directory required}"
minimum=2.3.1
version_of(){
  local output version
  output="$(timeout 15 "$1" --version 2>&1)" || return 1
  version="$(printf '%s\n' "$output" | grep -Eo '[0-9]+\.[0-9]+\.[0-9]+' | head -n1)" || return 1
  [[ -n "$version" ]] || return 1
  # Do not accept release candidates below the stable security floor.
  if printf '%s\n' "$output" | head -n1 | grep -Eiq '(^|[- ])(rc[0-9]*|alpha|beta)([^a-z]|$)'; then return 1; fi
  printf '%s\n' "$version"
}
fail(){ echo "BTCZ binary verification failed: $*; run sudo ./install.sh" >&2; exit 1; }
for f in bitcoinzd bitcoinz-cli; do
  [[ -f "$dir/$f" && -x "$dir/$f" ]] || fail "missing $f"
done
zd="$(version_of "$dir/bitcoinzd")" || fail "bitcoinzd cannot run or version is unknown"
cli="$(version_of "$dir/bitcoinz-cli")" || fail "bitcoinz-cli cannot run or version is unknown"
[[ "$zd" == "$cli" ]] || fail "daemon/CLI mismatch"
[[ "$(printf '%s\n' "$minimum" "$zd" | sort -V | head -n1)" == "$minimum" ]] || fail "version $zd below $minimum"
if [[ -f "$dir/SHA256SUMS" ]]; then
  # Legacy v288 manifests used absolute filenames. Extract just the digest
  # and expected basename, then independently hash these two selected files.
  [[ "$(wc -l < "$dir/SHA256SUMS")" -eq 2 ]] || fail "invalid manifest"
  for f in bitcoinzd bitcoinz-cli; do
    expected="$(awk -v name="$f" 'NF==2 {n=$2; sub(/^.*\//,"",n); if(n==name) print $1}' "$dir/SHA256SUMS")"
    [[ "$expected" =~ ^[a-fA-F0-9]{64}$ ]] || fail "invalid $f manifest"
    actual="$(sha256sum "$dir/$f" | cut -d' ' -f1)"
    [[ "${expected,,}" == "$actual" ]] || fail "checksum mismatch: $f"
  done
fi
printf '%s\n' "$zd"
