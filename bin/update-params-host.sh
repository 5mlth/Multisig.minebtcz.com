#!/bin/sh
set -eu
SRC="${BTCZ_PARAMS_SOURCE_DIR:-/home/node/.zcash-params}"
DST="${BTCZ_PARAMS_TARGET_DIR:-/root/.zcash-params}"
mkdir -p "$DST"
[ -d "$SRC" ] || { echo "missing params source dir: $SRC" >&2; exit 1; }
# Minimal sanity check for BitcoinZ/Zcash params. Do not require every legacy file,
# but fail if directory looks empty.
COUNT=$(find "$SRC" -type f 2>/dev/null | wc -l | tr -d ' ')
[ "$COUNT" -gt 0 ] || { echo "params source dir is empty: $SRC" >&2; exit 1; }
rsync -a --delete "$SRC"/ "$DST"/
# Public parameter files must be readable by the SSH deploy user even when
# root runs this script with a restrictive umask. Do not grant access to
# arbitrary other files copied from the source directory.
chmod 755 "$DST"
for file in sapling-spend.params sapling-output.params sprout-groth16.params sprout-proving.key sprout-verifying.key; do
  if [ -e "$DST/$file" ] || [ -L "$DST/$file" ]; then
    [ -f "$DST/$file" ] && [ ! -L "$DST/$file" ] || { echo "Invalid parameter file: $file" >&2; exit 1; }
    chmod 644 "$DST/$file"
  fi
done
{
  echo "BTCZ/Zcash params copied at $(date -u +%Y-%m-%dT%H:%M:%SZ)"
  echo "source=$SRC"
  echo "target=$DST"
  echo "files=$COUNT"
  find "$DST" -maxdepth 1 -type f -printf '%f %s bytes\n' | sort
} > "$DST/README_PARAMS_COPY.txt"
chmod 644 "$DST/README_PARAMS_COPY.txt"
echo "OK params updated in $DST"
