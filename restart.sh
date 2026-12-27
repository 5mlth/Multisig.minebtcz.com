#!/bin/bash
set -euo pipefail

# v283: normalize permissions, provision scoped sudo, and clear stale template maintenance locks.
# restart.sh is run as root, so it is the single authority that repairs ownership
# after Docker/root-created files, archive extraction, or interrupted snapshots.
PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$PROJECT_DIR"
WG_JAIL_USER="${WG_JAIL_USER:-btcz-rescue-start}"

# v312: installation/update is always clean; preservation is explicit.
[[ $EUID == 0 ]] || { echo 'Run as root.' >&2; exit 77; }
case "${1:-}" in
  --install-clean) install_clean=1 ;;
  --preserve-sessions) install_clean=0 ;;
  "") install_clean=1 ;;
  *) echo "Usage: $0 [--install-clean|--preserve-sessions]" >&2; exit 64 ;;
esac
if [[ "$install_clean" == 1 ]]; then
  # Separate admission lock: reject new jail logins while existing ones are
  # still holding their session lock. Close them only after confirmation.
  touch /run/lock/btcz-rescue-maintenance.lock /run/lock/btcz-rescue-install.lock
  chmod 0644 /run/lock/btcz-rescue-maintenance.lock /run/lock/btcz-rescue-install.lock
  exec 7<>/run/lock/btcz-rescue-maintenance.lock
  flock -xn 7 || { echo 'Installation already in progress.' >&2; exit 75; }
  exec 8<>/run/lock/btcz-rescue-install.lock
  # Python acquires fd 8 after confirmation and closing the jail. The lock
  # stays held by this shell until the complete installation finishes.
  python3 "$PROJECT_DIR/bin/install-rescue-clean.py"
fi

repair_jail_access_v277() {
  local jail_user="$WG_JAIL_USER"
  local jail_group="docker"

  groupadd -f "$jail_group" >/dev/null 2>&1 || true
  if ! id "$jail_user" >/dev/null 2>&1; then
    echo "WARN START_GATE_USER_NOT_FOUND_V277 user=$jail_user"
    return 0
  fi

  usermod -aG "$jail_group" "$jail_user"

  # Executable entrypoints and traversable project parents.
  chmod 755 "$PROJECT_DIR" "$PROJECT_DIR/bin" "$PROJECT_DIR/rescue-image/bin" 2>/dev/null || true
  find "$PROJECT_DIR/bin" "$PROJECT_DIR/rescue-image/bin" -type f -name '*.sh' -exec chmod 755 {} + 2>/dev/null || true
  # v309: immutable Python source must also be readable by the package builder.
  chmod 755 "$PROJECT_DIR/rescue-image/bin/shamir-recovery.py" || return 1
  chmod 755 "$PROJECT_DIR/restart.sh" "$PROJECT_DIR/setup.sh" "$PROJECT_DIR/stop.sh" 2>/dev/null || true

  

  # v280: do not chown the complete project to the SSH jail. Keep code,
  # configuration and secrets root-owned; grant the jail only traversal and the
  # operational data paths it must write. Executable helpers remain root-owned.
  chown root:root "$PROJECT_DIR" "$PROJECT_DIR/bin" "$PROJECT_DIR/rescue-image/bin" 2>/dev/null || true
  chmod 755 "$PROJECT_DIR" "$PROJECT_DIR/bin" "$PROJECT_DIR/rescue-image/bin" 2>/dev/null || true
  chown root:root "$PROJECT_DIR/bin/build-chain-bootstrap-root.sh" 2>/dev/null || true
  chmod 755 "$PROJECT_DIR/bin/build-chain-bootstrap-root.sh" 2>/dev/null || true
  install -d -m 0755 -o root -g root "$PROJECT_DIR/data"

  # v278/v280: template snapshots are root-only. The jail invokes the tightly scoped
  # sudo helper, but never owns or modifies LevelDB snapshot files itself.
  local snapshot="$PROJECT_DIR/data/template-snapshot"
  rm -rf "$snapshot"
  install -d -m 0700 -o root -g root "$snapshot"
  install -d -m 0700 -o root -g root "$snapshot/.bitcoinz"

  # Operational jail paths only. Do not expose .env, keys/, wallets, or other
  # project secrets. setgid keeps the docker group on newly created children.
  local d
  for d in \
    "$PROJECT_DIR/data/bootstrap" \
    "$PROJECT_DIR/data/packages" \
    "$PROJECT_DIR/data/wireguard" \
    "$PROJECT_DIR/data/wireguard/hosts" \
    "$PROJECT_DIR/data/wireguard/deploy" \
    "$PROJECT_DIR/data/wireguard/tokens" \
    "$PROJECT_DIR/data/wireguard/staging" \
    "$PROJECT_DIR/data/wireguard/runtime" \
    "$PROJECT_DIR/data/wireguard/relays"; do
    install -d -m 2770 -o "$jail_user" -g "$jail_group" "$d"
  done

  chown -R "$jail_user:$jail_group" \
    "$PROJECT_DIR/data/bootstrap" \
    "$PROJECT_DIR/data/packages" \
    "$PROJECT_DIR/data/wireguard" 2>/dev/null || true
  find "$PROJECT_DIR/data/bootstrap" "$PROJECT_DIR/data/packages" "$PROJECT_DIR/data/wireguard" \
    -type d -exec chmod 2770 {} + 2>/dev/null || true
  find "$PROJECT_DIR/data/bootstrap" "$PROJECT_DIR/data/packages" "$PROJECT_DIR/data/wireguard" \
    -type f -exec chmod 660 {} + 2>/dev/null || true

  # Default ACL is used when available so root/Docker-created descendants remain
  # writable by both the jail user and docker group without repeated manual fixes.
  if command -v setfacl >/dev/null 2>&1; then
    setfacl -Rm "u:${jail_user}:rwX,g:${jail_group}:rwX,m::rwX" \
      "$PROJECT_DIR/data/bootstrap" "$PROJECT_DIR/data/packages" "$PROJECT_DIR/data/wireguard" 2>/dev/null || true
    setfacl -Rdm "u:${jail_user}:rwX,g:${jail_group}:rwX,m::rwX" \
      "$PROJECT_DIR/data/bootstrap" "$PROJECT_DIR/data/packages" "$PROJECT_DIR/data/wireguard" 2>/dev/null || true
  fi

  if id -nG "$jail_user" | tr ' ' '\n' | grep -qx "$jail_group"; then
    echo "BTCZ_RESCUE_START_ACCESS_OK_V280 user=$jail_user group=$jail_group snapshot_owner=root"
  else
    echo "ERROR BTCZ_RESCUE_START_DOCKER_GROUP_MISSING_V277 user=$jail_user" >&2
    return 77
  fi
}

echo "🔄 Restart Docker Stack..."

# v283: a hard power loss or killed bootstrap helper can leave the shared lock behind.
# restart.sh is the authoritative recovery path and clears it before the controller starts.
rm -f "$PROJECT_DIR/data/template-maintenance.lock" 2>/dev/null || true
echo "BTCZ_TEMPLATE_MAINTENANCE_LOCK_RESET_V283"

# v272: pass the host Docker socket group into btcz-rescue-controller.
# The controller performs docker exec against btcz-template-sync to read the
# authoritative RPC height. Without the matching numeric GID, docker.sock
# returns EACCES even though it is bind-mounted.
if [ -S /var/run/docker.sock ]; then
  DOCKER_GID="$(stat -c '%g' /var/run/docker.sock 2>/dev/null || echo 0)"
else
  DOCKER_GID=0
fi
export DOCKER_GID
echo "🐳 Docker socket access v272: gid=$DOCKER_GID socket=/var/run/docker.sock"

# Persist/update only the generated DOCKER_GID line for compose/manual starts.
if [ -f .env ]; then
  if grep -q '^DOCKER_GID=' .env; then
    sed -i "s/^DOCKER_GID=.*/DOCKER_GID=$DOCKER_GID/" .env
  else
    printf '\nDOCKER_GID=%s\n' "$DOCKER_GID" >> .env
  fi
fi

echo "🔐 Repair script permissions v275..."
# Archives and manual file replacements can drop the executable bit. Repair all
# project shell entrypoints before any helper is called.
chmod 755 ./restart.sh ./setup.sh ./stop.sh 2>/dev/null || true
chmod 755 ./bin ./rescue-image/bin 2>/dev/null || true
find ./bin ./rescue-image/bin -type f -name "*.sh" -exec chmod 755 {} \; 2>/dev/null || true
chmod 755 ./rescue-image/bin/shamir-recovery.py

# Build the dedicated rescue image first. It contains sshd + jail scripts;
# bitcoinzd/bitcoinz-cli are copied to /root/btcz-bin and bind-mounted into containers.
echo "🐳 Build BTCZ rescue image..."
docker build -t btcz-rescue-image:local ./rescue-image

echo "🔐 Update local BTCZ binaries from RPC node paths..."
BTCZ_BINARY_SOURCE_ZD="${BTCZ_BINARY_SOURCE_ZD:-/root/btcz-bin/bitcoinzd}" \
BTCZ_BINARY_SOURCE_CLI="${BTCZ_BINARY_SOURCE_CLI:-/root/btcz-bin/bitcoinz-cli}" \
BTCZ_BIN_TARGET_DIR="${BTCZ_BIN_TARGET_DIR:-/root/btcz-bin}" \
./bin/update-binaries-host.sh || echo "⚠️ Binary update skipped/failed. You can run ./bin/update-binaries-host.sh manually."


echo "🔐 Update local BTCZ/Zcash params from RPC node params path..."
BTCZ_PARAMS_SOURCE_DIR="${BTCZ_PARAMS_SOURCE_DIR:-/home/node/.zcash-params}" \
BTCZ_PARAMS_TARGET_DIR="${BTCZ_PARAMS_TARGET_DIR:-/root/.zcash-params}" \
./bin/update-params-host.sh || echo "⚠️ Params update skipped/failed. You can run ./bin/update-params-host.sh manually."

# Ensure persistent master blockchain template exists outside Docker on the VPS root.
# This is the ONLY master blockchain template written by btcz-template-sync.
mkdir -p /root/.bitcoinz /root/.bitcoinz-template /root/.zcash-params /root/btcz-bin data/rescue/sessions data/rescue/locks data/rescue/logs data/rescue/archive data/bootstrap

# v212: coordinator containers must be able to read the blockchain template
# bind-mounted from /root/.bitcoinz-template. Keep wallet files private, but give
# read/traverse access to blocks/chainstate so Step 6 can tar the bootstrap.
# Without this the container sees the path but gets: Permission denied.
echo "🔐 Grant coordinator read access to template blocks/chainstate..."
chmod 711 /root 2>/dev/null || true
chmod 755 /root/.bitcoinz-template 2>/dev/null || true
for d in blocks chainstate database; do
  if [ -d "/root/.bitcoinz-template/$d" ]; then
    chmod -R a+rX "/root/.bitcoinz-template/$d" 2>/dev/null || true
  fi
done
# Config/debug files may be useful for RPC/template status, but never expose wallet secrets.
find /root/.bitcoinz-template -maxdepth 1 -type f \
  ! -name 'wallet.dat' \
  ! -name '.walletlock' \
  ! -name '*.key' \
  ! -name '*.pem' \
  -exec chmod a+r {} \; 2>/dev/null || true
chmod 600 /root/.bitcoinz-template/wallet.dat /root/.bitcoinz-template/.walletlock 2>/dev/null || true
# v278: template-snapshot remains root-only; bootstrap/package paths are repaired for the jail.
chmod 755 data 2>/dev/null || true
# v217: LevelDB files may be recreated with restrictive modes after each sync.
# Grant read/traverse to chain data before Step 6 snapshots it; keep wallet private.
chmod 755 /root/.bitcoinz-template 2>/dev/null || true
[ -d /root/.bitcoinz-template/blocks ] && chmod -R a+rX /root/.bitcoinz-template/blocks 2>/dev/null || true
[ -d /root/.bitcoinz-template/chainstate ] && chmod -R a+rX /root/.bitcoinz-template/chainstate 2>/dev/null || true
[ -d /root/.bitcoinz-template/database ] && chmod -R a+rX /root/.bitcoinz-template/database 2>/dev/null || true
chmod 600 /root/.bitcoinz-template/wallet.dat /root/.bitcoinz-template/.walletlock 2>/dev/null || true

# v82: bitcoinz-cli on the VPS host may refuse to run when the default
# bitcoinz.conf is missing. Touch it safely and populate only if empty.
echo "🧾 Ensure host bitcoinz.conf exists for CLI..."
touch /root/.bitcoinz/bitcoinz.conf /root/.bitcoinz-template/bitcoinz.conf 2>/dev/null || true
if [ ! -s /root/.bitcoinz/bitcoinz.conf ] && [ -f .env ]; then
  RPC_USER="$(grep -E '^BTCZ_RPC_USER=' .env | tail -1 | cut -d= -f2- || true)"
  RPC_PASS="$(grep -E '^BTCZ_RPC_PASSWORD=' .env | tail -1 | cut -d= -f2- || true)"
  RPC_HOST="$(grep -E '^BTCZ_RPC_HOST=' .env | tail -1 | cut -d= -f2- || true)"
  RPC_PORT="$(grep -E '^BTCZ_RPC_PORT=' .env | tail -1 | cut -d= -f2- || true)"
  RPC_HOST="${RPC_HOST:-127.0.0.1}"
  RPC_PORT="${RPC_PORT:-1979}"
  cat > /root/.bitcoinz/bitcoinz.conf <<EOF
# Auto-generated by btcz-multisig restart.sh v82 only because file was empty.
rpcconnect=${RPC_HOST}
rpcport=${RPC_PORT}
rpcuser=${RPC_USER}
rpcpassword=${RPC_PASS}
EOF
  chmod 600 /root/.bitcoinz/bitcoinz.conf 2>/dev/null || true
fi


# v281: restart.sh owns the complete sudo setup for the SSH jail/menu user.
# Step 6 exports only bootstrap-related variables and invokes the root helper with
# sudo -n -E.  SETENV is therefore required on this single command; without it,
# sudo rejects the call with "not allowed to preserve the environment".
BOOT_HELPER="$PROJECT_DIR/bin/build-chain-bootstrap-root.sh"
SUDOERS_FILE="/etc/sudoers.d/btcz-rescue-bootstrap"
if [ -x "$BOOT_HELPER" ] && id "$WG_JAIL_USER" >/dev/null 2>&1; then
  echo "🔐 Install scoped bootstrap sudoers v281..."
  install -d -m 0755 -o root -g root /etc/sudoers.d
  SUDOERS_TMP="$(mktemp /etc/sudoers.d/.btcz-rescue-bootstrap.XXXXXX)"
  cat > "$SUDOERS_TMP" <<EOF2
# Managed by $PROJECT_DIR/restart.sh v281. Manual changes will be replaced.
Defaults:$WG_JAIL_USER !requiretty
$WG_JAIL_USER ALL=(root) NOPASSWD:SETENV: $BOOT_HELPER
EOF2
  chown root:root "$SUDOERS_TMP"
  chmod 0440 "$SUDOERS_TMP"
  if command -v visudo >/dev/null 2>&1; then
    visudo -cf "$SUDOERS_TMP" >/dev/null
  else
    echo "ERROR: visudo is required to safely install $SUDOERS_FILE" >&2
    rm -f "$SUDOERS_TMP"
    exit 78
  fi
  mv -f "$SUDOERS_TMP" "$SUDOERS_FILE"
  chown root:root "$SUDOERS_FILE"
  chmod 0440 "$SUDOERS_FILE"
  visudo -cf /etc/sudoers >/dev/null

  # Test exact non-interactive authorization now, before a rescue session reaches Step 6.
  if sudo -n -l -U "$WG_JAIL_USER" 2>/dev/null | grep -Fq "$BOOT_HELPER"; then
    echo "BTCZ_BOOTSTRAP_SUDOERS_OK_V281 user=$WG_JAIL_USER helper=$BOOT_HELPER setenv=1"
  else
    echo "ERROR BTCZ_BOOTSTRAP_SUDOERS_VERIFY_FAILED_V281 user=$WG_JAIL_USER" >&2
    exit 79
  fi
fi

# v307: session purge occurs only in the explicitly confirmed install path.
if [[ "$install_clean" == 0 ]]; then echo "Preserving rescue sessions during ordinary restart."; fi
# v128: official start-gate identity is ONLY the 6 canonical keyholder pub files.
# Custom quorum keys are ephemeral per rescue and must never live in ./keys.
echo "🧹 Normalize keyholder pubkey directory: keep only btcz_rescue_k1.pub..btcz_rescue_k6.pub + README..."
if [ -d keys ]; then
  find keys -maxdepth 1 -type f     ! -name 'README.md'     ! -name 'btcz_rescue_k1.pub'     ! -name 'btcz_rescue_k2.pub'     ! -name 'btcz_rescue_k3.pub'     ! -name 'btcz_rescue_k4.pub'     ! -name 'btcz_rescue_k5.pub'     ! -name 'btcz_rescue_k6.pub'     -print -delete 2>/dev/null || true
fi

# v128: clear stale browser upload tokens and transient custom quorum staging on restart.
rm -rf data/quorum-upload/* data/ssh-rotate/* 2>/dev/null || true
mkdir -p data/quorum-upload/tokens data/ssh-rotate/tokens data/ssh-portal data/wireguard/tokens data/wireguard/hosts data/wireguard/deploy data/wireguard/staging data/wireguard/runtime data/wireguard/relays data/packages dist 2>/dev/null || true

# v132: WireGuard storage ownership for the start jail user.
# The SSH jail user must be able to store public WG keys/tokens, but not gain root except for wg/wg-quick via sudoers below.
WG_JAIL_USER="${WG_JAIL_USER:-btcz-rescue-start}"
if id "$WG_JAIL_USER" >/dev/null 2>&1; then
  chown -R "$WG_JAIL_USER:docker" data/wireguard data/packages 2>/dev/null || true
fi
chmod 2770 data/wireguard data/wireguard/tokens data/wireguard/deploy data/wireguard/staging data/wireguard/runtime data/wireguard/relays data/packages 2>/dev/null || true
chmod 2770 data/wireguard/hosts 2>/dev/null || true
find data/wireguard -type f -exec chmod 600 {} \; 2>/dev/null || true

# v132: install strict sudoers for WireGuard only.
# This lets btcz-rescue-start manage wg lifecycle without sudo shell/docker/systemctl privileges.
echo "🔐 Install restricted WireGuard sudoers for $WG_JAIL_USER..."
if id "$WG_JAIL_USER" >/dev/null 2>&1; then
  SUDOERS_WG="/etc/sudoers.d/btcz-rescue-wireguard"
  WG_BIN="$(command -v wg || echo /usr/bin/wg)"
  WGQ_BIN="$(command -v wg-quick || echo /usr/bin/wg-quick)"
  WG_CONF="${BTCZ_WG_CONF:-$PWD/data/wireguard/vps-wg0.conf}"
  cat > "$SUDOERS_WG" <<EOF
$WG_JAIL_USER ALL=(root) NOPASSWD: $WG_BIN show
$WG_JAIL_USER ALL=(root) NOPASSWD: $WG_BIN show *
$WG_JAIL_USER ALL=(root) NOPASSWD: $WG_BIN syncconf *
$WG_JAIL_USER ALL=(root) NOPASSWD: $WGQ_BIN strip *
$WG_JAIL_USER ALL=(root) NOPASSWD: $WGQ_BIN up $WG_CONF
$WG_JAIL_USER ALL=(root) NOPASSWD: $WGQ_BIN down $WG_CONF
EOF
  chmod 440 "$SUDOERS_WG"
  if visudo -cf "$SUDOERS_WG" >/dev/null; then
    echo "  OK sudoers: $SUDOERS_WG"
  else
    echo "  ERROR invalid sudoers file: $SUDOERS_WG"
    rm -f "$SUDOERS_WG"
    exit 1
  fi
else
  echo "  WARN user $WG_JAIL_USER does not exist yet; start-gate install will create it later."
fi

# v136: repair generated deploy SSH key permissions for btcz-rescue-start.
# The controller container can create these files as root on the bind mount; the SSH jail
# user must be able to read private deploy keys to orchestrate the dedicated host.
if id "$WG_JAIL_USER" >/dev/null 2>&1; then
  find data/wireguard/deploy -maxdepth 1 -type f -name '*_deploy' -exec chown "$WG_JAIL_USER:docker" {} \; -exec chmod 600 {} \; 2>/dev/null || true
  find data/wireguard/deploy -maxdepth 1 -type f -name '*_deploy.pub' -exec chown "$WG_JAIL_USER:docker" {} \; -exec chmod 644 {} \; 2>/dev/null || true
fi

# v132: optionally wipe persistent uploaded host WG pubkeys during testing.
# Default is keep=SAFE. Set BTCZ_WG_CLEAN_HOST_KEYS_ON_RESTART=1 only when you intentionally want a clean WG host registry.
if [[ "$install_clean" == 0 && "${BTCZ_WG_CLEAN_HOST_KEYS_ON_RESTART:-0}" == 1 ]]; then
  echo "🧹 Removing uploaded WireGuard host pubkeys because BTCZ_WG_CLEAN_HOST_KEYS_ON_RESTART=1"
  find data/wireguard/hosts -maxdepth 1 -type f -name '*.pub' -delete 2>/dev/null || true
fi

# v131/v132: cleanup stale WireGuard app state and managed temporary interfaces.
# This must NOT destroy personal host environments; it only cleans btcz-managed state.
echo "🔐 WireGuard lifecycle cleanup..."
if [ -x ./bin/wireguard-lifecycle.sh ]; then
  if [[ "$install_clean" == 1 ]]; then
    ./bin/wireguard-lifecycle.sh install-idle
  else
    ./bin/wireguard-lifecycle.sh restart-cleanup || echo "⚠️ WireGuard cleanup skipped/failed"
  fi
else
  echo "⚠️ ./bin/wireguard-lifecycle.sh missing; skipping WireGuard cleanup"
fi

# v99: ensure dedicated SSH start-gate user exists and authorized_keys/sshd
# drop-in are updated from .env on every restart. This must never touch
# root/ubuntu/debian authorized_keys. If it fails, abort before changing app
# containers so SSH can be repaired safely.
echo "🔐 Ensure dedicated SSH start-gate user is installed/updated..."
if [ -x ./bin/install-start-gate-user.sh ]; then
  ./bin/install-start-gate-user.sh
else
  echo "⚠️ ./bin/install-start-gate-user.sh missing; skipping start-gate install"
fi

# v277: the user now exists; apply Docker membership and repair every operational
# directory used by the forced-command SSH jail before containers are recreated.
repair_jail_access_v277

# Fixed, read-only session projection and package export. No shell wildcard,
# arbitrary file arguments, or directory ACL. Install after the jail user exists.
install -d -m 0700 -o root -g root "$PROJECT_DIR/data/rescue"
reader="$PROJECT_DIR/bin/rescue-session-read-root.py"
chown root:root "$reader"
chmod 0755 "$reader"
# Remove any inherited/legacy ACL on this *directory*; do not change descendants.
if command -v setfacl >/dev/null 2>&1; then setfacl -b -k "$PROJECT_DIR/data/rescue"; fi
chmod 0700 "$PROJECT_DIR/data/rescue"
install -d -m 0700 -o root -g root "$PROJECT_DIR/data/rescue/zwallets" "$PROJECT_DIR/data/rescue/quarantine"
if [ -s "$PROJECT_DIR/data/rescue/current-session.json" ]; then
  echo "RESCUE_SESSION_PRESERVED: review option 8; ordinary restart preserves unresolved wallets."
fi

reader_sudoers="$(mktemp /etc/sudoers.d/.btcz-rescue-reader.XXXXXX)"
printf '%s ALL=(root) NOPASSWD: NOSETENV: %s probe, %s view, %s package, %s wg-host\n' "$WG_JAIL_USER" "$reader" "$reader" "$reader" "$reader" > "$reader_sudoers"
chown root:root "$reader_sudoers"
chmod 0440 "$reader_sudoers"
visudo -cf "$reader_sudoers" >/dev/null || { rm -f "$reader_sudoers"; exit 78; }
mv "$reader_sudoers" /etc/sudoers.d/btcz-rescue-session-reader
sudo -u "$WG_JAIL_USER" sudo -n "$reader" probe
if sudo -u "$WG_JAIL_USER" test -x "$PROJECT_DIR/data/rescue"; then
  echo "ERROR: raw rescue directory is traversable by coordinator jail" >&2
  exit 78
fi

# v132: re-apply WireGuard ownership/sudoers after start-gate user exists.
WG_JAIL_USER="${WG_JAIL_USER:-btcz-rescue-start}"
mkdir -p data/wireguard/hosts data/wireguard/deploy data/wireguard/tokens data/wireguard/staging data/wireguard/runtime data/packages 2>/dev/null || true
if id "$WG_JAIL_USER" >/dev/null 2>&1; then
  chown -R "$WG_JAIL_USER:docker" data/wireguard data/packages 2>/dev/null || true
  chmod 2770 data/wireguard data/wireguard/tokens data/wireguard/deploy data/wireguard/staging data/wireguard/runtime data/wireguard/relays data/packages 2>/dev/null || true
  chmod 2770 data/wireguard/hosts 2>/dev/null || true
  find data/wireguard -type f -exec chmod 600 {} \; 2>/dev/null || true
  SUDOERS_WG="/etc/sudoers.d/btcz-rescue-wireguard"
  WG_BIN="$(command -v wg || echo /usr/bin/wg)"
  WGQ_BIN="$(command -v wg-quick || echo /usr/bin/wg-quick)"
  WG_CONF="${BTCZ_WG_CONF:-$PWD/data/wireguard/vps-wg0.conf}"
  cat > "$SUDOERS_WG" <<EOF
$WG_JAIL_USER ALL=(root) NOPASSWD: $WG_BIN show
$WG_JAIL_USER ALL=(root) NOPASSWD: $WG_BIN show *
$WG_JAIL_USER ALL=(root) NOPASSWD: $WG_BIN syncconf *
$WG_JAIL_USER ALL=(root) NOPASSWD: $WGQ_BIN strip *
$WG_JAIL_USER ALL=(root) NOPASSWD: $WGQ_BIN up $WG_CONF
$WG_JAIL_USER ALL=(root) NOPASSWD: $WGQ_BIN down $WG_CONF
EOF
  chmod 440 "$SUDOERS_WG"
  visudo -cf "$SUDOERS_WG" >/dev/null || { echo "ERROR invalid sudoers: $SUDOERS_WG"; rm -f "$SUDOERS_WG"; exit 1; }
fi

# Stop containers
docker compose down

# Rebuild + restart
docker compose up -d --build

# v272: fail early if the controller still cannot reach Docker API.
if ! docker exec btcz-rescue-controller sh -lc 'test -S /var/run/docker.sock && docker ps >/dev/null 2>&1'; then
  echo "❌ CONTROLLER_DOCKER_SOCKET_ACCESS_FAILED_V272" >&2
  echo "   host_gid=$DOCKER_GID host_socket=$(ls -ln /var/run/docker.sock 2>/dev/null || true)" >&2
  docker exec btcz-rescue-controller sh -lc 'id; ls -ln /var/run/docker.sock 2>/dev/null || true' >&2 || true
  exit 72
fi
echo "✅ CONTROLLER_DOCKER_SOCKET_ACCESS_OK_V272 gid=$DOCKER_GID"

# v248: force-restart/recreate the template daemon container on a real existing
# Docker network.  Do NOT create a fixed subnet anymore: that caused
# "Pool overlaps with other one on this address space" on VPS hosts that already
# have 172.18/172.20 project networks.  restart.sh is the source of truth:
# detect the selected network gateway, write it into bitcoinz.conf, then launch
# the template on that network.
echo "🧩 Ensure template daemon docker is running with adaptive v248 network..."
TEMPLATE_CONTAINER="${BTCZ_TEMPLATE_CONTAINER:-btcz-template-sync}"
TEMPLATE_IMAGE="${BTCZ_TEMPLATE_IMAGE:-73497947b89d}"
TEMPLATE_CHAIN_DIR="${BTCZ_TEMPLATE_HOST_DIR:-/root/.bitcoinz-template}"
TEMPLATE_PARAMS_DIR="${BTCZ_PARAMS_HOST_DIR:-/root/.zcash-params}"
# v270: resolve the host directory that really contains the executable BTCZ
# binaries.  Never bind-mount an empty data/btcz-bin directory over /btcz-bin.
# Prefer the persistent host cache, then project/package locations.
TEMPLATE_BIN_DIR="${BTCZ_BIN_HOST_DIR:-}"
if [ -z "$TEMPLATE_BIN_DIR" ]; then
  for cand in \
    /root/btcz-bin \
    "$PWD/btcz-bin" \
    "$PWD/data/btcz-bin" \
    /opt/btcz-bin; do
    if [ -x "$cand/bitcoinzd" ] && [ -x "$cand/bitcoinz-cli" ]; then
      TEMPLATE_BIN_DIR="$cand"
      break
    fi
  done
fi

# If the host cache is absent but the freshly started coordinator contains the
# binaries, recover them into the persistent host cache before template boot.
if [ -z "$TEMPLATE_BIN_DIR" ] || [ ! -x "$TEMPLATE_BIN_DIR/bitcoinzd" ] || [ ! -x "$TEMPLATE_BIN_DIR/bitcoinz-cli" ]; then
  mkdir -p /root/btcz-bin
  if docker ps --format '{{.Names}}' | grep -qx btcz-multisig; then
    docker cp btcz-multisig:/app/btcz-bin/bitcoinzd /root/btcz-bin/bitcoinzd >/dev/null 2>&1 || true
    docker cp btcz-multisig:/app/btcz-bin/bitcoinz-cli /root/btcz-bin/bitcoinz-cli >/dev/null 2>&1 || true
    chmod 755 /root/btcz-bin/bitcoinzd /root/btcz-bin/bitcoinz-cli 2>/dev/null || true
  fi
  if [ -x /root/btcz-bin/bitcoinzd ] && [ -x /root/btcz-bin/bitcoinz-cli ]; then
    TEMPLATE_BIN_DIR=/root/btcz-bin
  fi
fi

if [ -z "$TEMPLATE_BIN_DIR" ] || [ ! -x "$TEMPLATE_BIN_DIR/bitcoinzd" ] || [ ! -x "$TEMPLATE_BIN_DIR/bitcoinz-cli" ]; then
  echo "ERROR_V270: unable to locate executable bitcoinzd and bitcoinz-cli for btcz-template-sync" >&2
  echo "Checked: /root/btcz-bin, $PWD/btcz-bin, $PWD/data/btcz-bin, /opt/btcz-bin, btcz-multisig:/app/btcz-bin" >&2
  for cand in /root/btcz-bin "$PWD/btcz-bin" "$PWD/data/btcz-bin" /opt/btcz-bin; do
    echo "--- $cand ---" >&2
    ls -la "$cand" >&2 2>/dev/null || true
  done
  exit 70
fi
echo "TEMPLATE_BIN_DIR_OK_V270 path=$TEMPLATE_BIN_DIR bitcoinzd=$(stat -c %s "$TEMPLATE_BIN_DIR/bitcoinzd" 2>/dev/null || echo unknown) cli=$(stat -c %s "$TEMPLATE_BIN_DIR/bitcoinz-cli" 2>/dev/null || echo unknown)"
# Default to Docker's built-in bridge because it is always NATed and was proven
# on the VPS: btcz-template-sync -> bridge, IP 172.17.0.2, gateway 172.17.0.1.
# You may override with BTCZ_TEMPLATE_DOCKER_NETWORK=btcz-net if needed.
TEMPLATE_NET="${BTCZ_TEMPLATE_DOCKER_NETWORK:-bridge}"
mkdir -p "$TEMPLATE_CHAIN_DIR" "$TEMPLATE_PARAMS_DIR" "$TEMPLATE_BIN_DIR" 2>/dev/null || true

if ! docker network inspect "$TEMPLATE_NET" >/dev/null 2>&1; then
  echo "  WARN requested template network '$TEMPLATE_NET' does not exist; falling back to Docker bridge"
  TEMPLATE_NET="bridge"
fi

TEMPLATE_GATEWAY="$(docker network inspect "$TEMPLATE_NET" -f '{{range .IPAM.Config}}{{if .Gateway}}{{.Gateway}}{{end}}{{end}}' 2>/dev/null | head -n1 || true)"
TEMPLATE_SUBNET="$(docker network inspect "$TEMPLATE_NET" -f '{{range .IPAM.Config}}{{if .Subnet}}{{.Subnet}}{{end}}{{end}}' 2>/dev/null | head -n1 || true)"
if [ -z "$TEMPLATE_GATEWAY" ]; then
  # Safe fallback for Docker default bridge; do not fail restart over a missing format field.
  TEMPLATE_GATEWAY="172.17.0.1"
fi

echo "  Template network: $TEMPLATE_NET subnet=${TEMPLATE_SUBNET:-unknown} gateway=$TEMPLATE_GATEWAY"

# Write the template daemon config deterministically.  Do not add server=1.
# Do not addnode=127.0.0.1.  Use the actual Docker gateway of the network the
# template runs on, plus WireGuard and the public seed.
cat > "$TEMPLATE_CHAIN_DIR/bitcoinz.conf" <<EOF
# Auto-generated by restart.sh v248 for btcz-template-sync.
# No server=1 by project policy.
onlynet=ipv4
dnsseed=1
debug=0
printtoconsole=0
shrinkdebugfile=1
addnode=10.99.0.1
addnode=$TEMPLATE_GATEWAY
EOF
chmod 600 "$TEMPLATE_CHAIN_DIR/bitcoinz.conf" 2>/dev/null || true
rm -f "$TEMPLATE_CHAIN_DIR/debug.log" "$TEMPLATE_CHAIN_DIR/db.log" "$TEMPLATE_CHAIN_DIR/peers.dat" 2>/dev/null || true

if docker ps -a --format '{{.Names}}' | grep -qx "$TEMPLATE_CONTAINER"; then
  docker rm -f "$TEMPLATE_CONTAINER" >/dev/null 2>&1 || true
fi

# IMPORTANT: no --ip here. The built-in bridge does not need a fixed container IP
# and Docker may reject --ip on non-user-defined networks. Connectivity depends
# on the gateway addnode, not on the template container IP.
docker run -d \
  --name "$TEMPLATE_CONTAINER" \
  --restart unless-stopped \
  --network "$TEMPLATE_NET" \
  --dns 1.1.1.1 \
  --dns 8.8.8.8 \
  -v "$TEMPLATE_CHAIN_DIR:/root/.bitcoinz" \
  -v "$TEMPLATE_PARAMS_DIR:/root/.zcash-params:ro" \
  -v "$TEMPLATE_BIN_DIR:/btcz-bin:ro" \
  --entrypoint /btcz-bin/bitcoinzd \
  "$TEMPLATE_IMAGE" \
  -datadir=/root/.bitcoinz -conf=/root/.bitcoinz/bitcoinz.conf 2>data/template-docker-run-v270.err || {
    rc=$?
    echo "ERROR_V270: could not create/start $TEMPLATE_CONTAINER with image $TEMPLATE_IMAGE on network $TEMPLATE_NET rc=$rc" >&2
    cat data/template-docker-run-v270.err >&2 2>/dev/null || true
    exit "$rc"
  }
rm -f data/template-docker-run-v270.err 2>/dev/null || true
if docker ps --format '{{.Names}}' | grep -qx "$TEMPLATE_CONTAINER"; then
  TEMPLATE_IP="$(docker inspect "$TEMPLATE_CONTAINER" -f '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}' 2>/dev/null || true)"
  echo "  OK $TEMPLATE_CONTAINER running on $TEMPLATE_NET ip=${TEMPLATE_IP:-unknown} gateway=$TEMPLATE_GATEWAY"
else
  echo "  WARN $TEMPLATE_CONTAINER is not running"
fi


# v200: quick local Docker RPC sanity check. This must not fail restart; it only warns.
echo "🔎 RPC selfcheck from btcz-multisig container..."
docker exec btcz-multisig /app/bin/rpc-selfcheck.sh 2>/dev/null || echo "⚠️ RPC selfcheck failed/skipped. Verify bitcoinzd rpcbind/rpcallowip if WebUI shows RPC ERR."

# Show status
echo ""
echo "📊 Containers status:"
docker compose ps

echo ""

# v313 stop.sh stops coordinator services only; install.sh performs verified cleanup.
mkdir -p data
printf "338\n" > data/.installed-release
chmod 600 data/.installed-release
echo "✅ Done."

# V333: native interface cleanup after verified settlement.
./bin/install-rescue-link-timer.sh

# V335: independent communication service; never purge its data with Rescue.
if ! ./bin/install-chat-v334.sh; then
  echo "WARN: Multisig is running; Chat installation needs attention. Retry bin/install-chat-v334.sh." >&2
fi
