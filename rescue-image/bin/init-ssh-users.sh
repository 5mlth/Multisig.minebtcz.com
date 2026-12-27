#!/bin/bash
set -euo pipefail
SESSION_DIR="${SESSION_DIR:-/session}"
SSH_USER="${SSH_KEYHOLDER_USER:-keyholder}"

id "$SSH_USER" >/dev/null 2>&1 || useradd -m -s /bin/bash "$SSH_USER"

# v168: remote dedicated host bind-mounts ./session from a root-only tar package.
# The forced SSH command runs as the keyholder user and must be able to update
# non-secret live status after a key is deposited.  Private keys remain in
# /session/inbox/<slot> with 700/600 permissions; only status.json is shared.
mkdir -p "$SESSION_DIR" "$SESSION_DIR/inbox" "$SESSION_DIR/logs" "$SESSION_DIR/ssh"
chgrp "$SSH_USER" "$SESSION_DIR" "$SESSION_DIR/logs" "$SESSION_DIR/debug" 2>/dev/null || true
chmod 1770 "$SESSION_DIR" 2>/dev/null || true
chmod 755 "$SESSION_DIR/ssh" 2>/dev/null || true
chmod 1770 "$SESSION_DIR/logs" "$SESSION_DIR/debug" 2>/dev/null || true
touch "$SESSION_DIR/status.json" "$SESSION_DIR/status.json.tmp" 2>/dev/null || true
chown "$SSH_USER:$SSH_USER" "$SESSION_DIR/status.json" "$SESSION_DIR/status.json.tmp" 2>/dev/null || true
chmod 660 "$SESSION_DIR/status.json" "$SESSION_DIR/status.json.tmp" 2>/dev/null || true
rm -f "$SESSION_DIR/status.json.tmp" 2>/dev/null || true
# inbox root is traversable; per-keyholder inboxes are locked down later.
chmod 755 "$SESSION_DIR/inbox" 2>/dev/null || true
# v261: create all keyholder inbox slots before sshd accepts any forced command.
# A missing /session/inbox/kN made enter-privkey.sh fail on disconnected.json.
echo "SESSION_INBOX_INIT_V262 preparing $SESSION_DIR/inbox/k1,k2,k3" >&2
for K in k1 k2 k3; do
  mkdir -p "$SESSION_DIR/inbox/$K" "$SESSION_DIR/ssh/$K"
  chown -R "$SSH_USER:$SSH_USER" "$SESSION_DIR/inbox/$K"
  chmod 700 "$SESSION_DIR/inbox/$K"
  [ -f "$SESSION_DIR/inbox/$K/state.json" ] || printf '{"keyholder":"%s","state":"ready","updatedAt":"%s"}\n' "$K" "$(date -u +%Y-%m-%dT%H:%M:%SZ)" > "$SESSION_DIR/inbox/$K/state.json" 2>/dev/null || true
  chown "$SSH_USER:$SSH_USER" "$SESSION_DIR/inbox/$K/state.json" 2>/dev/null || true
  chmod 600 "$SESSION_DIR/inbox/$K/state.json" 2>/dev/null || true
done

for F in "$SESSION_DIR/plan.json" "$SESSION_DIR/plan.hash" "$SESSION_DIR/reset.pin"; do
  if [ -f "$F" ]; then chown root:"$SSH_USER" "$F"; chmod 640 "$F"; fi
done

# v156: scripts copied through host packages could arrive as 711 after
# a restrictive package chmod. Bash scripts must be readable by the
# keyholder user. Keep them non-world-readable but allow the keyholder
# group to read/execute them.
chgrp -R "$SSH_USER" /rescue/bin 2>/dev/null || true
chmod 750 /rescue/bin 2>/dev/null || true
find /rescue/bin -type f \( -name '*.sh' -o -name '*.py' \) -exec chmod 750 {} \; 2>/dev/null || true

usermod -s /bin/bash "$SSH_USER" || true
passwd -d "$SSH_USER" >/dev/null 2>&1 || true
usermod -U "$SSH_USER" >/dev/null 2>&1 || true
chage -E -1 -I -1 "$SSH_USER" >/dev/null 2>&1 || true
mkdir -p "/home/$SSH_USER/.ssh"
: > "/home/$SSH_USER/.ssh/authorized_keys"

# v89: one Linux SSH user (keyholder), but keep internal identities k1/k2/k3.
# Accept both layouts:
#   new/simple: /session/ssh/keyholder/authorized_keys  (one or more pubkeys)
#   legacy:     /session/ssh/k1|k2|k3/authorized_keys
# Never exit silently: log exactly what is missing.
KEYHOLDER_KEYS="$SESSION_DIR/ssh/$SSH_USER/authorized_keys"
mkdir -p "$SESSION_DIR/ssh/$SSH_USER"

# v151: dedicated-host packages carry official SSH public keys in /keys.
# When a remote rescue container starts with an empty /session/ssh tree,
# bootstrap /session/ssh/k1..k3/authorized_keys from /keys/btcz_rescue_k*.pub.
# This prevents a restart loop caused by missing authorized_keys after SCP deploy.
bootstrap_slot_key_from_package() {
  local slot="$1"
  local dst="$SESSION_DIR/ssh/$slot/authorized_keys"
  local src="/keys/btcz_rescue_${slot}.pub"
  mkdir -p "$SESSION_DIR/ssh/$slot"
  if [ ! -s "$dst" ] && [ -s "$src" ]; then
    tr -d '\r' < "$src" | sed -E 's/[[:space:]]+/ /g; s/^ //; s/ $//' > "$dst"
    chmod 600 "$dst" 2>/dev/null || true
    echo "Loaded authorized_keys for $slot from $src" >&2
  fi
}
for K in k1 k2 k3; do
  bootstrap_slot_key_from_package "$K"
done

# Also support single-login keyholder authorized_keys by concatenating the first
# three package keys when no explicit keyholder authorized_keys exists.
if [ ! -s "$KEYHOLDER_KEYS" ]; then
  : > "$KEYHOLDER_KEYS"
  for K in k1 k2 k3; do
    src="/keys/btcz_rescue_${K}.pub"
    [ -s "$src" ] && tr -d '\r' < "$src" | sed -E 's/[[:space:]]+/ /g; s/^ //; s/ $//' >> "$KEYHOLDER_KEYS"
  done
  [ -s "$KEYHOLDER_KEYS" ] && chmod 600 "$KEYHOLDER_KEYS" 2>/dev/null || true
fi

legacy_count=0
for K in k1 k2 k3; do
  [ -s "$SESSION_DIR/ssh/$K/authorized_keys" ] && legacy_count=$((legacy_count+1)) || true
done

if [ -s "$KEYHOLDER_KEYS" ] && [ "$legacy_count" -eq 0 ]; then
  # Split the single keyholder authorized_keys file into k1/k2/k3 identities by line order.
  # This keeps one login command while preserving 3 distinct signing slots.
  i=1
  while IFS= read -r line || [ -n "$line" ]; do
    line="$(printf '%s' "$line" | tr -d '\r' | sed -E 's/[[:space:]]+/ /g; s/^ //; s/ $//')"
    [ -z "$line" ] && continue
    K="k$i"
    [ "$i" -le 3 ] || break
    mkdir -p "$SESSION_DIR/ssh/$K"
    printf '%s\n' "$line" > "$SESSION_DIR/ssh/$K/authorized_keys"
    chmod 600 "$SESSION_DIR/ssh/$K/authorized_keys" 2>/dev/null || true
    i=$((i+1))
  done < "$KEYHOLDER_KEYS"
fi

for K in k1 k2 k3; do
  mkdir -p "$SESSION_DIR/inbox/$K" "$SESSION_DIR/ssh/$K"
  if [ ! -s "$SESSION_DIR/ssh/$K/authorized_keys" ]; then
    echo "Missing authorized_keys for $K; checked $SESSION_DIR/ssh/$K/authorized_keys and $KEYHOLDER_KEYS" >&2
    ls -la "$SESSION_DIR/ssh" >&2 || true
    find "$SESSION_DIR/ssh" -maxdepth 2 -type f -name authorized_keys -print -exec wc -c {} \; >&2 || true
    exit 1
  fi
  PUBKEY="$(tr '\r\n' '  ' < "$SESSION_DIR/ssh/$K/authorized_keys" | sed -E 's/[[:space:]]+/ /g; s/^ //; s/ $//')"
  if [ -z "$PUBKEY" ]; then
    echo "Empty pubkey for $K" >&2
    exit 1
  fi
  # One Linux login user, three internal identities. The pubkey line itself forces k1/k2/k3.
  printf 'restrict,pty,command="/rescue/bin/keyholder-session.sh %s" %s\n' "$K" "$PUBKEY" >> "/home/$SSH_USER/.ssh/authorized_keys"
  chown -R "$SSH_USER:$SSH_USER" "$SESSION_DIR/inbox/$K" 2>/dev/null || true
  chmod 700 "$SESSION_DIR/inbox/$K"
done

echo "SSH keyholder authorized_keys ready: $(wc -l < /home/$SSH_USER/.ssh/authorized_keys) internal key slots" >&2

chown root:root /home
chmod 755 /home
chown "$SSH_USER:$SSH_USER" "/home/$SSH_USER"
chmod 755 "/home/$SSH_USER"
chown -R "$SSH_USER:$SSH_USER" "/home/$SSH_USER/.ssh"
chmod 700 "/home/$SSH_USER/.ssh"
chmod 600 "/home/$SSH_USER/.ssh/authorized_keys"

su -s /bin/bash -c "test -w '$SESSION_DIR/inbox/k1' && test -w '$SESSION_DIR/inbox/k2' && test -w '$SESSION_DIR/inbox/k3' && : >> '$SESSION_DIR/status.json' && touch '$SESSION_DIR/status-write-test' && rm -f '$SESSION_DIR/status-write-test'" "$SSH_USER" || {
  echo "Session/status or inbox not writable for $SSH_USER: $SESSION_DIR" >&2
  ls -ld "$SESSION_DIR" "$SESSION_DIR/inbox" "$SESSION_DIR/inbox/k1" "$SESSION_DIR/inbox/k2" "$SESSION_DIR/inbox/k3" >&2 || true
  ls -l "$SESSION_DIR/status.json" >&2 || true
  exit 1
}

cat > "/home/$SSH_USER/.tmux.conf" <<'TMUX'
unbind-key d
unbind-key D
set-option -g detach-on-destroy off
set-option -g status off
set-option -g escape-time 0
TMUX
chown "$SSH_USER:$SSH_USER" "/home/$SSH_USER/.tmux.conf"
chmod 600 "/home/$SSH_USER/.tmux.conf"

getent passwd "$SSH_USER" >/dev/null || { echo "Missing user $SSH_USER" >&2; exit 1; }
if passwd -S "$SSH_USER" 2>/dev/null | awk '{print $2}' | grep -q '^L$'; then
  echo "User $SSH_USER is still locked; refusing to start sshd" >&2
  exit 1
fi

cat > /etc/issue.net <<'BANNER'
************************************************************
 BTCZ RESCUE - SECURE KEYHOLDER SESSION
 Authorized keyholders only. Activity is logged without secrets.
 One SSH login user is used; each pubkey maps to k1/k2/k3 internally.
************************************************************
BANNER

cat > /etc/ssh/sshd_config <<CFG
Port 22
Protocol 2
PermitRootLogin no
PasswordAuthentication no
KbdInteractiveAuthentication no
PubkeyAuthentication yes
PermitEmptyPasswords no
ChallengeResponseAuthentication no
UsePAM no
X11Forwarding no
AllowTcpForwarding no
AllowAgentForwarding no
PermitTunnel no
PermitTTY yes
AllowUsers $SSH_USER
MaxAuthTries 2
LoginGraceTime 30
ClientAliveInterval 30
ClientAliveCountMax 2
Banner /etc/issue.net
Subsystem sftp /bin/false
CFG
ssh-keygen -A >/dev/null
