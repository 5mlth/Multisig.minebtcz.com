#!/usr/bin/env bash
set -euo pipefail

START_USER="${BTCZ_START_GATE_USER:-btcz-rescue-start}"
PROTECTED_USERS="root ubuntu debian"

fail=0

echo "=== SSH safety check v97b ==="
echo "Protected users must never be modified by btcz-multisig: $PROTECTED_USERS"
echo "Dedicated start-gate user: $START_USER"
echo
if [ -f /etc/ssh/sshd_config.d/99-btcz-rescue-start.conf ]; then
  echo "start-gate sshd drop-in: installed (/etc/ssh/sshd_config.d/99-btcz-rescue-start.conf)"
else
  echo "start-gate sshd drop-in: not installed"
fi
echo

if systemctl is-active --quiet ssh 2>/dev/null; then
  echo "ssh service: active"
elif systemctl is-active --quiet sshd 2>/dev/null; then
  echo "sshd service: active"
else
  echo "ERROR: ssh/sshd service not active"
  fail=1
fi

if command -v sshd >/dev/null 2>&1; then SSHD_BIN="$(command -v sshd)"; else SSHD_BIN="/usr/sbin/sshd"; fi
if [ -x "$SSHD_BIN" ]; then
  if "$SSHD_BIN" -t 2>/tmp/btcz_sshd_check.err; then
    echo "sshd config: OK"
  else
    echo "ERROR: sshd config invalid"
    cat /tmp/btcz_sshd_check.err || true
    fail=1
  fi
else
  echo "ERROR: sshd binary not found"
  fail=1
fi

echo
for u in $PROTECTED_USERS "$START_USER"; do
  home="$(getent passwd "$u" | cut -d: -f6 || true)"
  [ -n "$home" ] || { echo "$u: user missing"; continue; }
  f="$home/.ssh/authorized_keys"
  if [ -f "$f" ]; then
    echo "$u authorized_keys: $f ($(wc -l < "$f") lines)"
  else
    echo "$u authorized_keys: missing"
  fi
done

echo
if ss -lntp 2>/dev/null | grep -E ':(22)\s'; then
  echo "port 22: listening"
else
  echo "ERROR: nothing listening on port 22"
  fail=1
fi

echo
if [ "$START_USER" = "ubuntu" ] || [ "$START_USER" = "root" ] || [ "$START_USER" = "debian" ]; then
  echo "ERROR: unsafe BTCZ_START_GATE_USER=$START_USER"
  fail=1
fi

exit "$fail"
