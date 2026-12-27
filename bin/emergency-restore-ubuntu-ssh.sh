#!/usr/bin/env bash
set -euo pipefail

# Emergency SSH recovery helper for VPS console/KVM only.
# It NEVER overwrites ubuntu/root/debian authorized_keys.
# It only validates sshd config, ensures runtime dirs exist, and restarts SSH.

PROTECTED_USERS="root ubuntu debian"
START_USER="${BTCZ_START_GATE_USER:-btcz-rescue-start}"

log(){ printf '%s\n' "$*"; }

log "=== Emergency SSH restore / safety check ==="
log "Protected users: $PROTECTED_USERS"
log "Start-gate user: $START_USER"

mkdir -p /run/sshd /var/run/sshd
chmod 755 /run/sshd /var/run/sshd 2>/dev/null || true

# Make sure OpenSSH server exists.
if ! command -v sshd >/dev/null 2>&1 && ! command -v /usr/sbin/sshd >/dev/null 2>&1; then
  log "openssh-server missing; installing..."
  apt-get update
  DEBIAN_FRONTEND=noninteractive apt-get install -y openssh-server
fi

SSHD_BIN="$(command -v sshd || true)"
SSHD_BIN="${SSHD_BIN:-/usr/sbin/sshd}"

log "Generating missing host keys..."
ssh-keygen -A >/dev/null 2>&1 || true

SSHD_DROPIN="/etc/ssh/sshd_config.d/99-btcz-rescue-start.conf"
if [ "${1:-}" = "--remove-start-gate" ]; then
  log "Removing BTCZ start-gate sshd drop-in by request: $SSHD_DROPIN"
  rm -f "$SSHD_DROPIN"
fi

log "Validating sshd config..."
if ! "$SSHD_BIN" -t 2>/tmp/sshd_config_check.err; then
  log "ERROR: sshd config invalid:"
  cat /tmp/sshd_config_check.err || true
  if [ -f "$SSHD_DROPIN" ]; then
    log "Removing BTCZ start-gate drop-in and retrying to protect VPS access: $SSHD_DROPIN"
    rm -f "$SSHD_DROPIN"
    if ! "$SSHD_BIN" -t 2>/tmp/sshd_config_check.err; then
      log "ERROR: sshd config still invalid after removing BTCZ drop-in:"
      cat /tmp/sshd_config_check.err || true
      exit 1
    fi
  else
    exit 1
  fi
fi

# Ensure protected user authorized_keys ownership/permissions only; never modify content.
for u in $PROTECTED_USERS; do
  home="$(getent passwd "$u" | cut -d: -f6 || true)"
  [ -n "$home" ] || continue
  mkdir -p "$home/.ssh"
  chmod 700 "$home/.ssh" || true
  if [ -f "$home/.ssh/authorized_keys" ]; then
    chown "$u:$u" "$home/.ssh/authorized_keys" 2>/dev/null || true
    chmod 600 "$home/.ssh/authorized_keys" || true
    log "$u authorized_keys preserved: $home/.ssh/authorized_keys ($(wc -l < "$home/.ssh/authorized_keys") lines)"
  else
    log "WARN: $u has no authorized_keys at $home/.ssh/authorized_keys"
  fi
done

log "Restarting SSH service..."
if systemctl list-unit-files | grep -q '^ssh\.service'; then
  systemctl restart ssh
elif systemctl list-unit-files | grep -q '^sshd\.service'; then
  systemctl restart sshd
else
  service ssh restart || service sshd restart || true
fi

sleep 1
log "Listening sockets:"
ss -lntp | grep -E ':(22)\s' || {
  log "ERROR: nothing is listening on port 22"
  exit 1
}

log "SSH service status:"
(systemctl --no-pager --full status ssh || systemctl --no-pager --full status sshd || true) | sed -n '1,16p'

log "✅ Emergency SSH restore completed. Test from another terminal before closing console."
