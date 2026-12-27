#!/bin/bash
set -euo pipefail
SESSION_DIR="${SESSION_DIR:-/session}"
OUT="$SESSION_DIR/safe-debug"
mkdir -p "$OUT"
chmod 755 "$OUT" 2>/dev/null || true

redact_stream(){
  # Fail-closed redactor: any line that might contain a secret is fully removed.
  # WIF/private keys are never preserved, even partially.
  sed -E \
    -e 's/BTCZ303\.[A-Za-z0-9_=-]+/[REDACTED_SHAMIR]/g' \
    -e '/importprivkey/I s/.*/[REDACTED: private key command]/' \
    -e '/(privkey|private[_ -]?key|wif|seed|mnemonic|secret|rpcpassword|BEGIN OPENSSH PRIVATE KEY|BEGIN RSA PRIVATE KEY|BEGIN EC PRIVATE KEY)/I s/.*/[REDACTED: sensitive line]/' \
    -e 's/[5KL][1-9A-HJ-NP-Za-km-z]{50,52}/[REDACTED_WIF]/g' \
    -e 's/(rpcpassword=)[^[:space:]]+/\1[REDACTED]/Ig' \
    -e 's/(privkey[=:[:space:]]+)[^[:space:]]+/\1[REDACTED]/Ig'
}

copy_safe(){
  local src="$1" name="$2"
  [ -f "$src" ] || return 0
  case "$src" in
    */inbox/*|*/ssh/*|*authorized_keys*|*id_*|*.key) return 0 ;;
  esac
  redact_stream < "$src" > "$OUT/$name" || echo '[REDACTED: unreadable log]' > "$OUT/$name"
  chmod 644 "$OUT/$name" 2>/dev/null || true
}

for f in entrypoint.log watchdog.log watchdog-supervisor.log watchdog-exited.log bitcoinzd-ensure.log bitcoinzd-start.log entrypoint-bitcoinzd-start.log coinbase-production.log terminal.log error.log warnings.log rpc-conf.log sshd.log; do
  copy_safe "$SESSION_DIR/logs/$f" "$f"
done
[ -f "$SESSION_DIR/status.json" ] && redact_stream < "$SESSION_DIR/status.json" > "$OUT/status.json" || true
[ -f "$SESSION_DIR/bootstrap-paths.txt" ] && redact_stream < "$SESSION_DIR/bootstrap-paths.txt" > "$OUT/bootstrap-paths.txt" || true
[ -f "$SESSION_DIR/bootstrap-paths.json" ] && redact_stream < "$SESSION_DIR/bootstrap-paths.json" > "$OUT/bootstrap-paths.json" || true
[ -f "$SESSION_DIR/opids.json" ] && redact_stream < "$SESSION_DIR/opids.json" > "$OUT/opids.json" || true
[ -f "$SESSION_DIR/debug/terminal.log.jsonl" ] && redact_stream < "$SESSION_DIR/debug/terminal.log.jsonl" > "$OUT/terminal.log.jsonl" || true

# Produce an index for the WebUI.
{ echo "BTCZ_RESCUE_SAFE_DEBUG_V252"; date -u +%Y-%m-%dT%H:%M:%SZ; find "$OUT" -maxdepth 1 -type f -printf '%f\n' 2>/dev/null | sort; } > "$OUT/INDEX.txt"
chmod 644 "$OUT/INDEX.txt" 2>/dev/null || true
