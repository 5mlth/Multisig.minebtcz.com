#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
source "$ROOT/bin/sync-rescue-bootstrap.sh"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
export REMOTE_BASE="$tmp/rescue"
mkdir -p "$REMOTE_BASE" "$tmp/chain/blocks" "$tmp/chain/chainstate"
head -c 262144 /dev/urandom > "$tmp/chain/blocks/blk00000.dat"
printf 'chainstate' > "$tmp/chain/chainstate/data"
tar -cf "$tmp/bootstrap.tar" -C "$tmp/chain" .
export BTCZ_BOOTSTRAP_RETRY_DELAY=0
export BTCZ_BOOTSTRAP_RETRIES=1
# Local mock SSH executes the actual receiver, but injects a broken pipe after
# 100000 bytes on the first append, exactly as a connection loss would.
remote() {
    if [[ "$1" == *' append 0 '* ]] && [ ! -e "$tmp/interrupted" ]; then
        touch "$tmp/interrupted"
        head -c 100000 | bash -c "$1"
        return 1
    fi
    bash -c "$1"
}
if sync_rescue_bootstrap "$tmp/bootstrap.tar" 123 > "$tmp/first.log" 2>&1; then
    echo 'Expected interrupted transfer to fail' >&2
    exit 1
fi
test "$(stat -c %s "$REMOTE_BASE/.bootstrap-transfer/snapshot.part")" = 100000
test ! -e "$REMOTE_BASE/template-cache/.bitcoinz"
export BTCZ_BOOTSTRAP_RETRIES=2
sync_rescue_bootstrap "$tmp/bootstrap.tar" 123 > "$tmp/second.log" 2>&1
grep -q 'BTCZ_BOOTSTRAP_RESUME bytes=100000' "$tmp/second.log"
cmp "$tmp/chain/blocks/blk00000.dat" "$REMOTE_BASE/template-cache/.bitcoinz/blocks/blk00000.dat"
test "$(cat "$REMOTE_BASE/template-cache/.bitcoinz/bootstrap-height.txt")" = 123
test ! -e "$REMOTE_BASE/.bootstrap-transfer/snapshot.part"
# Repeated drop within one invocation must resume automatically.
rm -f "$tmp/interrupted"
sync_rescue_bootstrap "$tmp/bootstrap.tar" 123 > "$tmp/auto.log" 2>&1
grep -q 'BTCZ_BOOTSTRAP_RETRY attempt=1' "$tmp/auto.log"
grep -q 'BTCZ_BOOTSTRAP_RESUME bytes=100000' "$tmp/auto.log"
# Simulate an SSH transport that stays open but delivers no further bytes.
hash="$(sha256sum "$tmp/bootstrap.tar" | cut -d' ' -f1)"
total="$(stat -c %s "$tmp/bootstrap.tar")"
test "$(bootstrap_remote "$hash" "$total" 123 probe)" = 0
head -c 100 "$tmp/bootstrap.tar" > "$REMOTE_BASE/.bootstrap-transfer/snapshot.part"
mkfifo "$tmp/stalled"
(sleep 8) > "$tmp/stalled" &
writer=$!
if bootstrap_remote "$hash" "$total" 123 append 100 1 < "$tmp/stalled" > "$tmp/stall.log" 2>&1; then
    kill "$writer" 2>/dev/null || true
    echo "Expected stalled stream to fail" >&2; exit 1
fi
grep -q BOOTSTRAP_RECEIVER_TIMEOUT "$tmp/stall.log"
# The writer is still alive at this point; receiver must release lock anyway.
kill -0 "$writer"
flock -n "$REMOTE_BASE/.bootstrap-transfer/lock" true
test "$(bootstrap_remote "$hash" "$total" 123 probe)" = 100
kill "$writer" 2>/dev/null || true
wait "$writer" 2>/dev/null || true
sync_rescue_bootstrap "$tmp/bootstrap.tar" 123 > "$tmp/stall-resumed.log" 2>&1
grep -q 'BTCZ_BOOTSTRAP_RESUME bytes=100' "$tmp/stall-resumed.log"
# Reproduce the v292/v293 orphan: cat inherited fd 9 from a legacy bash
# receiver and its SSH input stays open. This is the user's exact failure.
test "$(bootstrap_remote "$hash" "$total" 123 probe)" = 0
head -c 100 "$tmp/bootstrap.tar" > "$REMOTE_BASE/.bootstrap-transfer/snapshot.part"
touch -d '3 minutes ago' "$REMOTE_BASE/.bootstrap-transfer/snapshot.part"
mkfifo "$tmp/legacy"
sleep 35 > "$tmp/legacy" &
writer=$!
bash -c 'exec 9>"$1/lock"; flock -x 9; cat >> "$1/snapshot.part"; test -s "$1/snapshot.part"' _ "$REMOTE_BASE/.bootstrap-transfer" < "$tmp/legacy" &
legacy=$!
for i in {1..100}; do
    if ! flock -n "$REMOTE_BASE/.bootstrap-transfer/lock" true && pgrep -P "$legacy" -x cat >/dev/null; then break; fi
    sleep .02
done
! flock -n "$REMOTE_BASE/.bootstrap-transfer/lock" true
# Repair must leave partial bytes untouched and free the lock automatically.
test "$(bootstrap_remote "$hash" "$total" 123 probe 2> "$tmp/repair.log")" = 100
grep -q BOOTSTRAP_LEGACY_RECEIVER_STOPPED "$tmp/repair.log"
flock -n "$REMOTE_BASE/.bootstrap-transfer/lock" true
kill -0 "$writer"
kill "$writer" 2>/dev/null || true
wait "$writer" 2>/dev/null || true
wait "$legacy" 2>/dev/null || true
sync_rescue_bootstrap "$tmp/bootstrap.tar" 123 > "$tmp/legacy-resumed.log" 2>&1
grep -q 'BTCZ_BOOTSTRAP_RESUME bytes=100' "$tmp/legacy-resumed.log"
# A different cat holding the lock must not be killed by this repair.
test "$(bootstrap_remote "$hash" "$total" 123 probe)" = 0
head -c 100 "$tmp/bootstrap.tar" > "$REMOTE_BASE/.bootstrap-transfer/snapshot.part"
touch -d '3 minutes ago' "$REMOTE_BASE/.bootstrap-transfer/snapshot.part"
mkfifo "$tmp/unrelated"
sleep 2 > "$tmp/unrelated" &
writer=$!
bash -c 'exec 9>"$1/lock"; flock -x 9; cat >> "$2"; echo normal > "$3"' _ "$REMOTE_BASE/.bootstrap-transfer" "$tmp/other-file" "$tmp/normal-exit" < "$tmp/unrelated" &
legacy=$!
for i in {1..100}; do
    if ! flock -n "$REMOTE_BASE/.bootstrap-transfer/lock" true && pgrep -P "$legacy" -x cat >/dev/null; then break; fi
    sleep .02
done
test "$(bootstrap_remote "$hash" "$total" 123 probe 2> "$tmp/other.log")" = 100
wait "$legacy"
wait "$writer"
test "$(cat "$tmp/normal-exit")" = normal
! grep -q BOOTSTRAP_LEGACY_RECEIVER_STOPPED "$tmp/other.log"
# Different hash with identical size must reset offset.
bootstrap_remote "$(printf 'b%.0s' {1..64})" "$total" 124 probe >/dev/null
hash="$(sha256sum "$tmp/bootstrap.tar" | cut -d' ' -f1)"
total="$(stat -c %s "$tmp/bootstrap.tar")"
test "$(bootstrap_remote "$hash" "$total" 123 probe)" = 0
head -c 100 "$tmp/bootstrap.tar" > "$REMOTE_BASE/.bootstrap-transfer/snapshot.part"
other="$(printf 'a%.0s' {1..64})"
test "$(bootstrap_remote "$other" "$total" 124 probe)" = 0
# Corrupt full file cannot reach extraction, and old valid cache is preserved.
test "$(bootstrap_remote "$hash" "$total" 123 probe)" = 0
cp "$tmp/bootstrap.tar" "$REMOTE_BASE/.bootstrap-transfer/snapshot.part"
printf 'X' | dd of="$REMOTE_BASE/.bootstrap-transfer/snapshot.part" bs=1 seek=100 conv=notrunc status=none
if bootstrap_remote "$hash" "$total" 123 install; then exit 1; fi
test ! -e "$REMOTE_BASE/.bootstrap-transfer/snapshot.part"
cmp "$tmp/chain/blocks/blk00000.dat" "$REMOTE_BASE/template-cache/.bitcoinz/blocks/blk00000.dat"
echo 'PASS: interruption, automatic retry, restart resume, stalled receiver timeout, legacy lock repair, changed snapshot, checksum rejection'
