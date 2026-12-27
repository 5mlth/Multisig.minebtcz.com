#!/usr/bin/env bash
set -euo pipefail
# Simulated SSH: both ends use only a temporary fixture; no real host or params.
PROJECT="$(cd "$(dirname "$0")/.." && pwd)"
fixture="$(mktemp -d)"
trap 'rm -rf "$fixture"' EXIT
src="$fixture/source"
REMOTE_BASE="$fixture/host"
mkdir -p "$src" "$REMOTE_BASE/zcash-params"
source "$PROJECT/bin/sync-rescue-params.sh"
remote() { bash -c "$1"; }
printf 'test-spend-data' > "$src/sapling-spend.params"
printf 'test-output-data' > "$src/sapling-output.params"
printf 'test-sprout-data' > "$src/sprout-groth16.params"
printf 'README must not travel' > "$src/README_PARAMS_COPY.txt"
printf 'unrelated fixture' > "$src/other.txt"
chmod 000 "$src/README_PARAMS_COPY.txt"
chmod 600 "$src/"*.params
printf 'incomplete' > "$REMOTE_BASE/zcash-params/sapling-spend.params"
printf 'old' > "$REMOTE_BASE/zcash-params/README_PARAMS_COPY.txt"
chmod 400 "$REMOTE_BASE/zcash-params/README_PARAMS_COPY.txt"
umask 077
sync_rescue_params "$src"
cache="$REMOTE_BASE/zcash-params"
for file in sapling-spend.params sapling-output.params sprout-groth16.params; do
  cmp "$src/$file" "$cache/$file"
  test "$(stat -c %a "$cache/$file")" = 644
done
test "$(stat -c %a "$cache")" = 755
test ! -e "$cache/README_PARAMS_COPY.txt"
test ! -e "$cache/other.txt"
# Reuse identical cache and repair restrictive modes.
chmod 700 "$cache"
chmod 600 "$cache/sapling-spend.params"
result="$(sync_rescue_params "$src")"
grep -q ZCASH_PARAMS_REUSE_OK <<< "$result"
test "$(stat -c %a "$cache")" = 755
test "$(stat -c %a "$cache/sapling-spend.params")" = 644
# Nonempty but corrupted cache must be replaced.
printf 'corrupted' > "$cache/sapling-spend.params"
sync_rescue_params "$src"
cmp "$src/sapling-spend.params" "$cache/sapling-spend.params"
# Simulate a source changing after manifest generation: transfer must fail
# and the previously verified cache must survive.
cp "$cache/sapling-spend.params" "$fixture/expected"
remote() {
  if [[ "$1" == *params-verify* ]]; then
    printf 'changed-after-checksum' > "$src/sapling-spend.params"
    return 1
  fi
  bash -c "$1"
}
if sync_rescue_params "$src"; then
  echo 'ERROR: checksum mismatch accepted' >&2
  exit 1
fi
cmp "$fixture/expected" "$cache/sapling-spend.params"
echo 'PASS: README exclusion, permission repair, cache reuse, corruption recovery, failed transfer preservation'
# Exercise generated host-side copy function, too.
(
 mkdir "$fixture/package"
 cd "$fixture/package"
 source <(sed -n '/^params_ready(){/,/^# v168:/p' "$PROJECT/bin/build-dedicated-host-package.sh" | sed '$d')
 copy_params_from "$cache"
 cmp "$cache/sapling-output.params" zcash-params/sapling-output.params
 test "$(stat -c %a zcash-params/sapling-output.params)" = 644
 test ! -e zcash-params/README_PARAMS_COPY.txt
)
echo 'PASS: host package copy permissions'
