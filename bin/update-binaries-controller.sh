#!/bin/sh
set -eu
SRC_ZD="${BTCZ_BINARY_SOURCE_ZD:-/host-binaries/bitcoinzd}"
SRC_CLI="${BTCZ_BINARY_SOURCE_CLI:-/host-binaries/bitcoinz-cli}"
DST="${BTCZ_BIN_TARGET_DIR:-/app/btcz-bin}"
mkdir -p "$DST"
[ -x "$SRC_ZD" ] || { echo "missing/executable mounted bitcoinzd: $SRC_ZD" >&2; exit 1; }
[ -x "$SRC_CLI" ] || { echo "missing/executable mounted bitcoinz-cli: $SRC_CLI" >&2; exit 1; }
cp -f "$SRC_ZD" "$DST/bitcoinzd"
cp -f "$SRC_CLI" "$DST/bitcoinz-cli"
chmod 755 "$DST/bitcoinzd" "$DST/bitcoinz-cli"
sha256sum "$DST/bitcoinzd" "$DST/bitcoinz-cli" > "$DST/SHA256SUMS"
{
  echo "BTCZ binaries copied at $(date -u +%Y-%m-%dT%H:%M:%SZ)"
  echo "source bitcoinzd=$SRC_ZD"
  echo "source bitcoinz-cli=$SRC_CLI"
  "$DST/bitcoinzd" --version 2>&1 | head -5 || true
  "$DST/bitcoinz-cli" --version 2>&1 | head -5 || true
} > "$DST/VERSION.txt"
echo "OK binaries updated in $DST"
