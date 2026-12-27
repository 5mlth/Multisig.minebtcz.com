#!/usr/bin/env bash
set -euo pipefail

# v173: this script can run either inside the WebUI container (/app) or on the
# native VPS checkout (/opt/btcz-multisig-docker). Auto-detect the real project
# directory so deploy keys are found in both contexts.
if [ -n "${BTCZ_MULTISIG_DIR:-}" ]; then
  PROJECT_DIR="$BTCZ_MULTISIG_DIR"
elif [ -d "/app/data/wireguard" ]; then
  PROJECT_DIR="/app"
elif [ -d "./data/wireguard" ]; then
  PROJECT_DIR="$(pwd)"
elif [ -d "/opt/btcz-multisig-docker/data/wireguard" ]; then
  PROJECT_DIR="/opt/btcz-multisig-docker"
else
  PROJECT_DIR="/app"
fi
REMOTE_USER="${BTCZ_DEDICATED_HOST_USER:-btcz-rescue}"
REMOTE_IP="10.99.0.2"
REMOTE_BASE="${BTCZ_DEDICATED_HOST_BASE:-/opt/btcz-rescue-host}"
HOST_ID_RAW="${BTCZ_DEDICATED_HOST_ID:-}"
HOST_ID="$(printf '%s' "$HOST_ID_RAW" | tr '[:lower:]' '[:upper:]' | tr -cd 'A-Z0-9_')"
if [ -z "$HOST_ID" ]; then
  echo "ERROR: BTCZ_DEDICATED_HOST_ID is required. Do not fall back to remote user." >&2
  exit 64
fi
DEPLOY_KEY="${BTCZ_DEDICATED_HOST_SSH_KEY:-$PROJECT_DIR/data/wireguard/deploy/${HOST_ID}_deploy}"
# v173 fallback: if called from the host while PROJECT_DIR was container-style,
# also try the native checkout path before declaring the deploy key missing.
if [ ! -f "$DEPLOY_KEY" ] && [ -f "/opt/btcz-multisig-docker/data/wireguard/deploy/${HOST_ID}_deploy" ]; then
  DEPLOY_KEY="/opt/btcz-multisig-docker/data/wireguard/deploy/${HOST_ID}_deploy"
fi
if [ ! -f "$DEPLOY_KEY" ] && [ -f "$(pwd)/data/wireguard/deploy/${HOST_ID}_deploy" ]; then
  DEPLOY_KEY="$(pwd)/data/wireguard/deploy/${HOST_ID}_deploy"
fi
RELAY_DIR="$PROJECT_DIR/data/wireguard/relays"
RELAY_PORT_BASE="${BTCZ_DEDICATED_RELAY_PORT_BASE:-24100}"
# Deterministic public relay port per host id unless explicitly overridden.
RELAY_OFFSET=$(printf '%s' "$HOST_ID" | od -An -tu1 | awk '{for(i=1;i<=NF;i++)s+=$i} END{print s%500}')
RELAY_PORT="${BTCZ_DEDICATED_RELAY_PORT:-$((RELAY_PORT_BASE + RELAY_OFFSET))}"
RELAY_PID_FILE="$RELAY_DIR/${HOST_ID}.pid"
RELAY_LOG_FILE="$RELAY_DIR/${HOST_ID}.log"
SSH_OPTS=(-o "HostKeyAlias=btcz-rescue-$HOST_ID" -o CheckHostIP=no -o BatchMode=yes -o IdentitiesOnly=yes -o StrictHostKeyChecking=accept-new -o ConnectTimeout=6 -o ConnectionAttempts=1 -o ServerAliveInterval=5 -o ServerAliveCountMax=2)
if [ -f "$DEPLOY_KEY" ]; then
  chmod 600 "$DEPLOY_KEY" 2>/dev/null || true
  [ -f "$DEPLOY_KEY.pub" ] && chmod 644 "$DEPLOY_KEY.pub" 2>/dev/null || true
  SSH_OPTS+=(-i "$DEPLOY_KEY")
fi

usage(){
  cat <<USAGE
Usage: $0 <status|telemetry|host-preflight|bootstrap|sync-template|deploy|start|recover-shamir|stop|logs|cleanup|relay-start|relay-stop|relay-status|pull-artifacts|push-artifacts> [package.tar|session_id]

Environment:
  BTCZ_DEDICATED_HOST_USER   default: btcz-rescue
  BTCZ_DEDICATED_HOST_WG_IP  default: 10.99.0.2
  BTCZ_DEDICATED_HOST_BASE   default: /opt/btcz-rescue-host
  BTCZ_DEDICATED_HOST_ID     default: remote user, used to pick data/wireguard/deploy/<ID>_deploy
  BTCZ_DEDICATED_HOST_SSH_KEY optional explicit deploy private key path

This script is intended to run on the VPS/coordinator and connect to the
keyholder dedicated host over WireGuard using the generated deploy SSH key.
USAGE
}

remote(){ ssh "${SSH_OPTS[@]}" "$REMOTE_USER@$REMOTE_IP" "$@"; }
# v287 params fix: checked, staged transfer of public parameter files only.
source "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/sync-rescue-params.sh"
source "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/sync-rescue-bootstrap.sh"
copy(){
  local size rc kind=package cmd
  if [ "$2" = "$REMOTE_BASE/incoming/btcz-chain-bootstrap.tar" ]; then kind=bootstrap; fi
  if [ "${BTCZ_DASHBOARD:-0}" = 1 ]; then
    size="$(stat -c %s -- "$1")" || return 1
    printf 'BTCZ_COPY_START kind=%s total=%s\n' "$kind" "$size"
    # Preserve scp and its SSH options; a private PTY enables its native meter.
    # No typescript is retained; no stdin prompts (BatchMode=yes).
    if command -v script >/dev/null 2>&1; then
      printf -v cmd '%q ' scp "${SSH_OPTS[@]}" "$1" "$REMOTE_USER@$REMOTE_IP:$2"
      SHELL=/bin/bash LC_ALL=C script -q -e -f -c "$cmd" /dev/null </dev/null || return $?
    else
      scp "${SSH_OPTS[@]}" "$1" "$REMOTE_USER@$REMOTE_IP:$2" || return $?
    fi
    printf 'BTCZ_COPY_COMPLETE kind=%s\n' "$kind"
  else
    scp "${SSH_OPTS[@]}" "$1" "$REMOTE_USER@$REMOTE_IP:$2"
  fi
}

# v263: WebUI polling can call this script often. Use small file locks for
# status/artifact actions so Node never spawns a pile of concurrent ssh children.
soft_lock(){
  local name="$1" ttl="${2:-20}" dir="$PROJECT_DIR/data/wireguard/locks" lock now old
  mkdir -p "$dir" 2>/dev/null || true
  lock="$dir/${HOST_ID}.${name}.lock"
  if mkdir "$lock" 2>/dev/null; then
    date +%s > "$lock/ts" 2>/dev/null || true
    trap 'rm -rf "$lock" 2>/dev/null || true' EXIT INT TERM
    return 0
  fi
  now="$(date +%s)"
  old="$(cat "$lock/ts" 2>/dev/null || echo 0)"
  if [ $((now-old)) -gt "$ttl" ]; then
    rm -rf "$lock" 2>/dev/null || true
    if mkdir "$lock" 2>/dev/null; then
      date +%s > "$lock/ts" 2>/dev/null || true
      trap 'rm -rf "$lock" 2>/dev/null || true' EXIT INT TERM
      return 0
    fi
  fi
  echo "REMOTE_ORCHESTRATOR_SKIPPED_LOCKED $name"
  exit 0
}

ssh_timeout(){
  local seconds="$1"; shift
  if command -v timeout >/dev/null 2>&1; then
    timeout -k 5s "$seconds" ssh "${SSH_OPTS[@]}" "$@"
  else
    ssh "${SSH_OPTS[@]}" "$@"
  fi
}

# v207: template docker helpers must be defined before sync-template source detection.
template_container_running(){
  command -v docker >/dev/null 2>&1 && docker ps --format '{{.Names}}' 2>/dev/null | grep -qx "${BTCZ_TEMPLATE_CONTAINER:-btcz-template-sync}"
}
template_container_exists(){
  command -v docker >/dev/null 2>&1 && docker ps -a --format '{{.Names}}' 2>/dev/null | grep -qx "${BTCZ_TEMPLATE_CONTAINER:-btcz-template-sync}"
}

remote_layout(){
  require_deploy_key
  local cmd
  printf -v cmd 'bash -s -- %q %q %q %q' "$1" "$REMOTE_BASE" "${2:-}" "${3:-}"
  remote "$cmd" < "$(dirname "${BASH_SOURCE[0]}")/rescue-host-layout.sh"
}
remote_reset_layout(){ remote_layout prepare; }


remote_sync_bootstrap(){
  # v189: prepare the dedicated host layout immediately before uploading
  # zcash params / blockchain artifacts. This is intentionally NOT the full
  # remote_reset_layout because start() must not wipe the already deployed
  # package in current/. It only ensures directories/tools exist and leaves
  # the user's network/default gateway untouched.
  require_deploy_key
  ssh "${SSH_OPTS[@]}" "$REMOTE_USER@$REMOTE_IP" "REMOTE_BASE='$REMOTE_BASE' bash -s" <<'EOS'
set -euo pipefail
BASE="${REMOTE_BASE:-/opt/btcz-rescue-host}"
mkdir -p "$BASE" "$BASE/current" "$BASE/incoming" "$BASE/archive" "$BASE/logs" "$BASE/zcash-params" "$BASE/template-cache/.bitcoinz" "$BASE/network-backup"
chmod 700 "$BASE" "$BASE/current" "$BASE/incoming" "$BASE/archive" "$BASE/logs" "$BASE/template-cache" "$BASE/template-cache/.bitcoinz" 2>/dev/null || true
chmod 755 "$BASE/zcash-params" 2>/dev/null || true
# Basic tools only; do not fail if the host is offline. Params upload uses tar,
# so tar is mandatory on a correctly bootstrapped host.
if ! command -v tar >/dev/null 2>&1; then
  if command -v apt-get >/dev/null 2>&1; then
    apt-get update >/dev/null 2>&1 || true
    DEBIAN_FRONTEND=noninteractive apt-get install -y tar gzip ca-certificates wget curl >/dev/null 2>&1 || true
  fi
fi
command -v tar >/dev/null 2>&1 || { echo "ERROR: tar missing on dedicated host; run bootstrap-host/<HOST>.sh as root first." >&2; exit 86; }
# Never allow WireGuard to become the host default gateway.
if ip route show default 2>/dev/null | grep -q 'host-wg0'; then
  echo "ERROR: default route points to host-wg0; refusing sync bootstrap." >&2
  exit 88
fi
echo SYNC_BOOTSTRAP_OK
EOS
}

remote_network_guard(){
  # v188: keyholder host network safety guard.  Rescue must never replace or
  # remove the owner's normal internet gateway.  Only host-wg0/10.99.0.0/24 is
  # allowed to be managed by this project.
  require_deploy_key
  ssh "${SSH_OPTS[@]}" "$REMOTE_USER@$REMOTE_IP" "bash -s" <<'EOS'
set -euo pipefail
mkdir -p /opt/btcz-rescue-host/network-backup 2>/dev/null || true
{
  echo "# $(date -Is)"
  ip addr 2>/dev/null || true
  echo "--- routes ---"
  ip route 2>/dev/null || true
} > /opt/btcz-rescue-host/network-backup/last-state.txt 2>/dev/null || true
if ! ip route show default 2>/dev/null | grep -q '^default '; then
  echo "HOST_DEFAULT_ROUTE_MISSING"
  echo "ERROR: keyholder host/VM has no default gateway; refusing rescue operations instead of touching LAN/network profiles." >&2
  exit 89
fi
echo "HOST_DEFAULT_ROUTE_OK: $(ip route show default | head -1)"
# Enforce WireGuard scoped routing only; never default via host-wg0.
ip route show default 2>/dev/null | grep -q 'host-wg0' && {
  echo "ERROR: default route points to host-wg0; refusing to continue." >&2
  exit 88
} || true
EOS
}

require_deploy_key(){
  # Shared WireGuard IP: never send operations for host A to active host B.
  local active
  active="$(cat "$PROJECT_DIR/data/wireguard/active-host" 2>/dev/null || true)"
  if [[ "$active" != "$HOST_ID" ]]; then
    echo "Host $HOST_ID is not the selected WireGuard peer. Activate it in the coordinator jail first." >&2
    exit 65
  fi
  if [ ! -f "$DEPLOY_KEY" ]; then
    echo "Deploy key missing for host id: $HOST_ID" >&2
    echo "Expected: $DEPLOY_KEY" >&2
    echo "Run the HTTPS WireGuard/bootstrap flow for this exact Host ID first." >&2
    exit 65
  fi
}

relay_is_running(){
  [ -f "$RELAY_PID_FILE" ] || return 1
  local pid
  pid="$(cat "$RELAY_PID_FILE" 2>/dev/null || true)"
  [ -n "$pid" ] || return 1
  kill -0 "$pid" 2>/dev/null || return 1
}

relay_stop(){
  mkdir -p "$RELAY_DIR"
  if relay_is_running; then
    local pid
    pid="$(cat "$RELAY_PID_FILE")"
    kill "$pid" 2>/dev/null || true
    sleep 1
    kill -9 "$pid" 2>/dev/null || true
  fi
  rm -f "$RELAY_PID_FILE"
  # Best effort cleanup for an old ssh -L process even if pidfile was stale.
  pkill -f "ssh .*${RELAY_PORT}:127.0.0.1:2222.*${REMOTE_USER}@${REMOTE_IP}" 2>/dev/null || true
}

relay_start(){
  require_deploy_key
  mkdir -p "$RELAY_DIR"
  chmod 700 "$RELAY_DIR" 2>/dev/null || true
  relay_stop
  : > "$RELAY_LOG_FILE"
  chmod 600 "$RELAY_LOG_FILE" 2>/dev/null || true
  # Verify the remote rescue SSH jail is listening on the dedicated host.
  remote "sh -lc 'if command -v ss >/dev/null 2>&1; then ss -ltn | grep -q \":2222 \"; else netstat -ltn 2>/dev/null | grep -q \":2222 \"; fi'" || {
    echo "Remote rescue SSH jail is not listening on 127.0.0.1:2222 yet." >&2
    echo "Start the remote Docker package first and check remote logs." >&2
    exit 66
  }
  ssh "${SSH_OPTS[@]}" \
    -o ExitOnForwardFailure=yes \
    -o ServerAliveInterval=20 \
    -o ServerAliveCountMax=3 \
    -f -N \
    -L "0.0.0.0:${RELAY_PORT}:127.0.0.1:2222" \
    "$REMOTE_USER@$REMOTE_IP" >>"$RELAY_LOG_FILE" 2>&1
  sleep 1
  local pid
  pid="$(pgrep -f "ssh .*${RELAY_PORT}:127.0.0.1:2222.*${REMOTE_USER}@${REMOTE_IP}" | head -1 || true)"
  if [ -z "$pid" ]; then
    echo "Relay failed to stay running. Log:" >&2
    cat "$RELAY_LOG_FILE" >&2 || true
    exit 67
  fi
  echo "$pid" > "$RELAY_PID_FILE"
  echo "RELAY_OK"
  echo "Public signing relay: keyholder@multisig.example.invalid -p $RELAY_PORT"
}

relay_status(){
  echo "Relay host id: $HOST_ID"
  echo "Relay port: $RELAY_PORT"
  echo "Relay pidfile: $RELAY_PID_FILE"
  if relay_is_running; then
    echo "Relay: RUNNING pid=$(cat "$RELAY_PID_FILE")"
    ss -ltn 2>/dev/null | grep ":$RELAY_PORT " || true
  else
    echo "Relay: STOPPED"
  fi
}

BOOTSTRAP_PROGRESS_STYLE=dot:giga
[ "${BTCZ_DASHBOARD:-0}" != 1 ] || BOOTSTRAP_PROGRESS_STYLE=bar:force:noscroll
cmd="${1:-}"; shift || true
case "$cmd" in
  telemetry)
    require_deploy_key
    # Reuse the existing authenticated transport; never mutate remote state.
    printf -v telemetry_cmd 'bash -s -- %q %q' "$REMOTE_BASE" "${1:-}"
    remote "$telemetry_cmd" < "$(dirname "${BASH_SOURCE[0]}")/rescue-host-telemetry.sh"
    ;;
  status)
    echo "Dedicated host: $REMOTE_USER@$REMOTE_IP"
    echo "Host id: ${HOST_ID:-unknown}"
    if [ -f "$DEPLOY_KEY" ]; then echo "Deploy key: $DEPLOY_KEY"; else echo "Deploy key missing: $DEPLOY_KEY"; fi
    # v277: do not ICMP-ping the WireGuard address. Some hosts intentionally
    # block ICMP even when SSH/WireGuard is healthy; the authenticated SSH test
    # below is the authoritative connectivity check.
    echo "WireGuard ICMP ping: skipped (v277); validating authenticated SSH instead."
    require_deploy_key
    remote 'echo "SSH: OK"; id; command -v jq >/dev/null || { echo "HOST_DEPENDENCY_MISSING: jq (apt install jq on Rescue Host)" >&2; exit 86; }; command -v python3 >/dev/null || { echo "HOST_DEPENDENCY_MISSING: python3" >&2; exit 86; }; command -v docker >/dev/null && docker --version || echo "Docker: missing"; command -v docker-compose >/dev/null && docker-compose --version || true; docker compose version 2>/dev/null || true; df -h / | tail -1'
    ;;
  host-preflight)
    if [[ "${1:-}" == fresh ]]; then
      require_deploy_key
      [[ "$REMOTE_BASE" == /opt/btcz-rescue-host ]] || exit 64
      relay_stop || true
      remote 'bash -s -- FRESH_RESCUE' < "$(dirname "${BASH_SOURCE[0]}")/install-rescue-host-clean.sh"
      remote_layout prepare
      echo HOST_REUSE_RESET_OK
    else
      remote_layout check
    fi
    ;;
  bootstrap)
    remote_network_guard || true
    echo "Bootstrapping/resetting dedicated host path only. This does not alter personal files outside $REMOTE_BASE."
    remote_reset_layout
    remote_network_guard || true
    echo BOOTSTRAP_OK
    ;;

  sync-template)
    require_deploy_key
    remote_network_guard || true
    echo "Preparing dedicated host bootstrap/layout before zparams upload..."
    remote_sync_bootstrap

    # v189: bootstrap/layout is uploaded/prepared first, then zparams are streamed.
    # v183: params sync must happen even if the blockchain template path is absent.
    # Previous versions exited on missing /root/.bitcoinz before copying the valid
    # /root/.zcash-params cache, leaving the host with README-only params.
    PARAM_SRC="${BTCZ_PARAMS_DIR:-/root/.zcash-params}"
    if [ ! -s "$PARAM_SRC/sapling-spend.params" ] || [ ! -s "$PARAM_SRC/sapling-output.params" ]; then
      for cand in /app/params /root/.zcash-params /opt/btcz-params /opt/zcash-params; do
        if [ -s "$cand/sapling-spend.params" ] && [ -s "$cand/sapling-output.params" ]; then
          PARAM_SRC="$cand"
          break
        fi
      done
    fi
    if [ -s "$PARAM_SRC/sapling-spend.params" ] && [ -s "$PARAM_SRC/sapling-output.params" ]; then
      sync_rescue_params "$PARAM_SRC"
    elif remote "test -s '$REMOTE_BASE/zcash-params/sapling-spend.params' && test -r '$REMOTE_BASE/zcash-params/sapling-spend.params' && test -s '$REMOTE_BASE/zcash-params/sapling-output.params' && test -r '$REMOTE_BASE/zcash-params/sapling-output.params'" >/dev/null 2>&1; then
      echo "WARN: reusing readable host params; coordinator source unavailable for checksum comparison." >&2
    else
      echo "WARN: BTCZ/Zcash params missing on VPS; host will try local cache/fetch. Checked: $PARAM_SRC" >&2
    fi

    # v212: if this script is running on the native VPS as root, repair
    # template permissions before the coordinator/container tries to read it.
    # This grants read/traverse only to blocks/chainstate/database and keeps wallet private.
    if [ "$(id -u 2>/dev/null || echo 1)" = "0" ] && [ -d /root/.bitcoinz-template ]; then
      chmod 711 /root 2>/dev/null || true
      chmod 755 /root/.bitcoinz-template 2>/dev/null || true
      for d in blocks chainstate database; do
        [ -d "/root/.bitcoinz-template/$d" ] && chmod -R a+rX "/root/.bitcoinz-template/$d" 2>/dev/null || true
      done
      find /root/.bitcoinz-template -maxdepth 1 -type f \
        ! -name 'wallet.dat' ! -name '.walletlock' ! -name '*.key' ! -name '*.pem' \
        -exec chmod a+r {} \; 2>/dev/null || true
      chmod 600 /root/.bitcoinz-template/wallet.dat /root/.bitcoinz-template/.walletlock 2>/dev/null || true
    fi

    # v217: Step 6 builds the blockchain bootstrap tar under data/bootstrap and prefers the live template container to avoid host bind-mount permission issues.
    # The coordinator may run either on the native VPS or inside a Docker service.
    # v217: prefer the live template container first. The coordinator can sometimes
    # see /root/.bitcoinz-template but cannot read LevelDB files from that bind mount;
    # docker exec in btcz-template-sync has the correct ownership namespace.
    SRC=""
    TEMPLATE_CONTAINER="${BTCZ_TEMPLATE_CONTAINER:-btcz-template-sync}"
    if command -v docker >/dev/null 2>&1 && docker ps -a --format '{{.Names}}' 2>/dev/null | grep -qx "$TEMPLATE_CONTAINER"; then
      for dcand in /root/.bitcoinz /rpc/.bitcoinz /app/.bitcoinz-template /root/.bitcoinz-template; do
        if docker exec "$TEMPLATE_CONTAINER" sh -c "test -d '$dcand/blocks' && test -d '$dcand/chainstate'" >/dev/null 2>&1; then
          SRC="__DOCKER_TEMPLATE__:$dcand"
          break
        fi
      done
    fi

    if [ -z "$SRC" ]; then
      for cand in       "${BTCZ_TEMPLATE_TARGET_DIR:-}"       /app/.bitcoinz-template       /rpc/.bitcoinz       "${BTCZ_TEMPLATE_DIR:-}"       "${BTCZ_TEMPLATE_HOST_DIR:-}"       /root/.bitcoinz-template       /root/.bitcoinz       /opt/btcz-template/.bitcoinz; do
        [ -n "$cand" ] || continue
        if [ -d "$cand/blocks" ] && [ -d "$cand/chainstate" ]; then
          SRC="$cand"
          break
        fi
      done
    fi

    if [ -z "$SRC" ]; then
      echo "ERROR: Template source missing blocks/chainstate in coordinator namespace." >&2
      echo "Checked: BTCZ_TEMPLATE_TARGET_DIR=${BTCZ_TEMPLATE_TARGET_DIR:-}, /app/.bitcoinz-template, /rpc/.bitcoinz, BTCZ_TEMPLATE_DIR=${BTCZ_TEMPLATE_DIR:-}, BTCZ_TEMPLATE_HOST_DIR=${BTCZ_TEMPLATE_HOST_DIR:-}, /root/.bitcoinz-template, /root/.bitcoinz, /opt/btcz-template/.bitcoinz" >&2
      echo "DEBUG ls /app/.bitcoinz-template /rpc/.bitcoinz /root/.bitcoinz-template:" >&2
      ls -ld /app/.bitcoinz-template /app/.bitcoinz-template/blocks /app/.bitcoinz-template/chainstate /rpc/.bitcoinz /rpc/.bitcoinz/blocks /rpc/.bitcoinz/chainstate /root/.bitcoinz-template /root/.bitcoinz-template/blocks /root/.bitcoinz-template/chainstate 2>&2 || true
      echo "ERROR: v221 requires a synced template/bootstrap for transparent Overwinter and z_shieldcoinbase flows." >&2
      echo TEMPLATE_SYNC_FAILED_NO_BLOCKS
      exit 42
    fi

    SKIP_TEMPLATE=0
    if printf '%s' "$SRC" | grep -q '^__DOCKER_TEMPLATE__:'; then
      DOCKER_TEMPLATE_DATADIR="${SRC#__DOCKER_TEMPLATE__:}"
      echo "Template source: ${TEMPLATE_CONTAINER}:$DOCKER_TEMPLATE_DATADIR"
    elif [ ! -d "$SRC/blocks" ]; then
      echo "ERROR: Template source missing blocks/: $SRC" >&2
      echo "ERROR: v221 requires a synced template/bootstrap for transparent Overwinter and z_shieldcoinbase flows." >&2
      echo "Fix template sync on VPS first; refusing to start host with an empty chain." >&2
      echo TEMPLATE_SYNC_FAILED_NO_BLOCKS
      exit 42
    fi

    if [ "$SKIP_TEMPLATE" = "0" ]; then
    # v195: HTTPS blockchain bootstrap flow.
    # Stop template daemon only while making a local coherent snapshot, restart it
    # immediately, publish a dated block-height tar under public/bootstrap, then
    # let the keyholder host fetch it with wget. WireGuard is only control/status.
    SNAP="${BTCZ_TEMPLATE_SNAPSHOT_DIR:-$PROJECT_DIR/data/template-snapshot/.bitcoinz}"
    BOOT_DIR="${BTCZ_BOOTSTRAP_PUBLIC_DIR:-$PROJECT_DIR/data/bootstrap}"
    PUBLIC_BASE="${BTCZ_PUBLIC_BASE_URL:-https://multisig.example.invalid}"
    STOP_FOR_SNAPSHOT="${BTCZ_TEMPLATE_STOP_FOR_SNAPSHOT:-1}"

    # v273: the active RPC datadir inside btcz-template-sync and the persistent
    # host snapshot directory are different by design:
    #   RPC inside container: /root/.bitcoinz
    #   snapshot on host:     /root/.bitcoinz-template
    # Never use the host snapshot path as a bitcoinz-cli RPC datadir.
    TEMPLATE_RPC_CLI="/btcz-bin/bitcoinz-cli"
    TEMPLATE_RPC_DATADIR="/root/.bitcoinz"
    TEMPLATE_RPC_CONF="/root/.bitcoinz/bitcoinz.conf"

    template_docker_preflight_v273(){
      local errfile rc
      errfile="$(mktemp)"
      if ! command -v docker >/dev/null 2>&1; then
        echo "ERROR: TEMPLATE_DOCKER_CLI_MISSING_V273" >&2
        rm -f "$errfile"
        return 1
      fi
      if ! docker ps >/dev/null 2>"$errfile"; then
        rc=$?
        echo "ERROR: TEMPLATE_DOCKER_API_UNAVAILABLE_V273 rc=$rc socket=/var/run/docker.sock" >&2
        sed -n '1,20p' "$errfile" >&2 || true
        rm -f "$errfile"
        return 1
      fi
      rm -f "$errfile"
      if ! docker ps --format '{{.Names}}' | grep -qx "$TEMPLATE_CONTAINER"; then
        echo "ERROR: TEMPLATE_CONTAINER_NOT_RUNNING_V273 container=$TEMPLATE_CONTAINER" >&2
        return 1
      fi
      return 0
    }

    docker_template_cli(){
      local method="$1"
      shift || true
      docker exec "$TEMPLATE_CONTAINER" \
        "$TEMPLATE_RPC_CLI" \
        -datadir="$TEMPLATE_RPC_DATADIR" \
        -conf="$TEMPLATE_RPC_CONF" \
        "$method" "$@"
    }

    template_rpc_available(){
      template_docker_preflight_v273 >/dev/null 2>&1
    }

    template_rpc_json(){
      template_docker_preflight_v273 || return 1
      docker_template_cli getblockchaininfo
    }

    template_block_count(){
      template_docker_preflight_v273 || return 1
      docker_template_cli getblockcount 2>/dev/null | tr -dc '0-9'
    }

    template_live_height_v273(){
      local attempts="${BTCZ_TEMPLATE_HEIGHT_ATTEMPTS:-60}"
      local sleep_s="${BTCZ_TEMPLATE_HEIGHT_SLEEP_SECONDS:-2}"
      local i h errfile err

      # Fail immediately on Docker socket/container errors. Retrying those sixty
      # times only hides the real problem and wastes two minutes.
      template_docker_preflight_v273 || return 1

      errfile="$(mktemp)"
      for i in $(seq 1 "$attempts"); do
        : >"$errfile"
        h="$(docker_template_cli getblockcount 2>"$errfile" | tr -dc '0-9' || true)"
        if [ -n "$h" ] && [ "$h" -gt 0 ] 2>/dev/null; then
          echo "TEMPLATE_RPC_HEIGHT_OK_V273 height=$h container=$TEMPLATE_CONTAINER rpc_datadir=$TEMPLATE_RPC_DATADIR snapshot_source=$SRC" >&2
          rm -f "$errfile"
          printf '%s\n' "$h"
          return 0
        fi

        err="$(sed -n '1,3p' "$errfile" 2>/dev/null | tr '\n' ' ' | sed 's/[[:space:]]\+/ /g')"
        case "$err" in
          *"permission denied"*docker.sock*|*"Cannot connect to the Docker daemon"*|*"No such container"*)
            echo "ERROR: TEMPLATE_RPC_HEIGHT_FATAL_V273 attempt=$i container=$TEMPLATE_CONTAINER error=$err" >&2
            rm -f "$errfile"
            return 1
            ;;
        esac

        echo "WAIT_TEMPLATE_RPC_HEIGHT_V273 attempt=$i/$attempts container=$TEMPLATE_CONTAINER${err:+ error=$err}" >&2
        sleep "$sleep_s"
      done

      echo "ERROR: TEMPLATE_RPC_HEIGHT_QUERY_FAILED_V273 container=$TEMPLATE_CONTAINER cli=$TEMPLATE_RPC_CLI datadir=$TEMPLATE_RPC_DATADIR conf=$TEMPLATE_RPC_CONF" >&2
      sed -n '1,40p' "$errfile" >&2 || true
      rm -f "$errfile"
      return 1
    }

    template_connection_count(){
      if template_rpc_available; then
        docker_template_cli getconnectioncount 2>/dev/null | tr -dc '0-9' || true
      elif [ -x "${BTCZ_TEMPLATE_CLI:-/root/btcz-bin/bitcoinz-cli}" ]; then
        ${BTCZ_TEMPLATE_CLI:-/root/btcz-bin/bitcoinz-cli} -datadir="$SRC" getconnectioncount 2>/dev/null | tr -dc '0-9' || true
      fi
    }

    wait_template_full_sync(){
      local attempts="${BTCZ_TEMPLATE_SYNC_WAIT_ATTEMPTS:-120}"
      local sleep_s="${BTCZ_TEMPLATE_SYNC_WAIT_SECONDS:-30}"
      local min_conn="${BTCZ_TEMPLATE_MIN_CONNECTIONS:-1}"
      local min_progress="${BTCZ_TEMPLATE_MIN_VERIFY_PROGRESS:-0.99999}"
      local i info status conn blocks headers ibd progress remaining ok
      for i in $(seq 1 "$attempts"); do
        info="$(template_rpc_json 2>/dev/null || true)"
        conn="$(template_connection_count 2>/dev/null || true)"
        [ -n "$conn" ] || conn=0
        if [ -n "$info" ]; then
          status="$(python3 - <<'PYST' 2>/dev/null || true
import json,sys
try:
    j=json.load(sys.stdin)
    b=int(j.get('blocks',0)); h=int(j.get('headers',0)); p=float(j.get('verificationprogress',0)); ibd=bool(j.get('initialblockdownload', False))
    print(f"{b} {h} {p:.8f} {str(ibd).lower()}")
except Exception:
    pass
PYST
<<<"$info")"
          if [ -n "$status" ]; then
            set -- $status
            blocks="$1"; headers="$2"; progress="$3"; ibd="$4"
            remaining=$((headers-blocks)); [ "$remaining" -lt 0 ] && remaining=0
            ok="$(python3 - <<PYOK
b=int('$blocks'); h=int('$headers'); p=float('$progress'); c=int('$conn'); mc=int('$min_conn'); mp=float('$min_progress'); ibd='$ibd' == 'true'
print('1' if (c>=mc and b>=h and not ibd and p>=mp) else '0')
PYOK
)"
            if [ "$ok" = "1" ]; then
              echo "TEMPLATE_FULL_SYNC_OK blocks=$blocks headers=$headers connections=$conn progress=$progress"
              CURRENT_HEIGHT="$blocks"
              return 0
            fi
            echo "WAIT_TEMPLATE_FULL_SYNC attempt=$i/$attempts blocks=$blocks headers=$headers remaining=$remaining connections=$conn progress=$progress ibd=$ibd"
          else
            echo "DAEMON_SYNCING attempt=$i/$attempts connections=$conn"
          fi
        else
          echo "DAEMON_SYNCING attempt=$i/$attempts connections=$conn"
        fi
        sleep "$sleep_s"
      done
      echo "ERROR: template not full sync; refusing bootstrap snapshot/cache decision" >&2
      echo "TEMPLATE_NOT_READY"
      exit 45
    }

    # v231: do not block cache/rebuild or package creation on TEMPLATE_RPC_READY.
    # The template is a blockchain snapshot source and may already be fully synced
    # even when the readiness probe misreads connections.
    echo "TEMPLATE_RPC_READY_CHECK_SKIPPED_V233 docker_template_cli_recovery_fixed"

    # v221/v230: cache-check first; if rebuild is needed and the template is root-owned, use sudo helper.
    MAX_BLOCK_DELTA="${BTCZ_BOOTSTRAP_MAX_BLOCK_DELTA:-4032}"
    MAX_BOOT_AGE_SECONDS="${BTCZ_BOOTSTRAP_MAX_AGE_SECONDS:-604800}"
    STABLE_BOOT_NAME="${STABLE_BOOT_NAME:-btcz-chain-bootstrap.tar}"
    STABLE_BOOT_PATH="$BOOT_DIR/$STABLE_BOOT_NAME"
    HEIGHT_FILE="$BOOT_DIR/latest-height.txt"
    BOOTSTRAP_REUSE=0
    BOOTSTRAP_HEIGHT="$(cat "$HEIGHT_FILE" 2>/dev/null | tr -dc '0-9' || true)"
    REMOTE_CACHE_READY=0
    REMOTE_CACHE_HEIGHT=""
    REMOTE_CACHE_MTIME="0"
    # v285: the dedicated keyholder host keeps the extracted bootstrap between
    # rescue sessions.  Its own bootstrap-height.txt is authoritative metadata
    # for that cache; do not force another multi-GB upload merely because the
    # coordinator latest-height.txt is absent.
    # v286: probe the retained cache on the keyholder host before any local
    # rebuild decision.  Use a small remote script instead of a heavily quoted
    # one-liner, try the configured base plus the canonical install path, and
    # emit diagnostics when SSH or permissions prevent the probe.
    # v287: REMOTE_BASE is the host install root, but the probe must test the
    # retained extracted cache itself. Pass the complete cache path instead of
    # appending the suffix inside the remote probe.
    REMOTE_CACHE_BASE="${REMOTE_BASE%/}/template-cache/.bitcoinz"
    REMOTE_CACHE_PROBE_ERR="$(mktemp)"
    REMOTE_CACHE_INFO="$(ssh "${SSH_OPTS[@]}" "$REMOTE_USER@$REMOTE_IP" "REMOTE_CACHE_BASE='$REMOTE_CACHE_BASE' bash -s" 2>"$REMOTE_CACHE_PROBE_ERR" <<'EOS_CACHE_PROBE' || true
set +e
for cache in "${REMOTE_CACHE_BASE:-/opt/btcz-rescue-host/template-cache/.bitcoinz}" /opt/btcz-rescue-host/template-cache/.bitcoinz; do
  [ -d "$cache/blocks" ] || continue
  [ -d "$cache/chainstate" ] || continue
  h="$(cat "$cache/bootstrap-height.txt" "$cache/blockheight.txt" 2>/dev/null | head -1 | tr -dc '0-9')"
  [ -n "$h" ] || continue
  m="$(stat -c %Y "$cache/bootstrap-height.txt" 2>/dev/null || stat -c %Y "$cache/chainstate" 2>/dev/null || echo 0)"
  printf 'CACHE_OK %s %s %s\n' "$h" "$m" "$cache"
  exit 0
done
printf 'CACHE_MISSING base=%s user=%s\n' "${REMOTE_CACHE_BASE:-/opt/btcz-rescue-host/template-cache/.bitcoinz}" "$(id -un 2>/dev/null || echo unknown)"
exit 0
EOS_CACHE_PROBE
)"
    REMOTE_CACHE_LINE="$(printf '%s\n' "$REMOTE_CACHE_INFO" | grep '^CACHE_OK ' | tail -1 || true)"
    if [ -n "$REMOTE_CACHE_LINE" ]; then
      REMOTE_CACHE_HEIGHT="$(printf '%s' "$REMOTE_CACHE_LINE" | awk '{print $2}' | tr -dc '0-9')"
      REMOTE_CACHE_MTIME="$(printf '%s' "$REMOTE_CACHE_LINE" | awk '{print $3}' | tr -dc '0-9')"
      REMOTE_CACHE_PATH="$(printf '%s' "$REMOTE_CACHE_LINE" | awk '{print $4}')"
      if [ -n "$REMOTE_CACHE_HEIGHT" ]; then
        REMOTE_CACHE_READY=1
        BOOTSTRAP_HEIGHT="$REMOTE_CACHE_HEIGHT"
        echo "BOOTSTRAP_KEYHOLDER_CACHE_DETECTED_V287 height=$REMOTE_CACHE_HEIGHT mtime=${REMOTE_CACHE_MTIME:-0} path=${REMOTE_CACHE_PATH:-unknown}"
      fi
    else
      PROBE_ERR="$(sed -n '1,4p' "$REMOTE_CACHE_PROBE_ERR" 2>/dev/null | tr '\n' ' ' | sed 's/[[:space:]]\+/ /g')"
      PROBE_OUT="$(printf '%s' "$REMOTE_CACHE_INFO" | tail -1)"
      echo "BOOTSTRAP_KEYHOLDER_CACHE_NOT_FOUND_V287 remote=$REMOTE_USER@$REMOTE_IP base=$REMOTE_CACHE_BASE probe=${PROBE_OUT:-empty}${PROBE_ERR:+ error=$PROBE_ERR}"
    fi
    rm -f "$REMOTE_CACHE_PROBE_ERR"
    # CURRENT_HEIGHT is set by wait_template_full_sync. v232 fallback asks the
    # running docker template with its own default bitcoinz-cli config first.
    CURRENT_HEIGHT="${CURRENT_HEIGHT:-}"
    if [ -z "$CURRENT_HEIGHT" ] || [ "$CURRENT_HEIGHT" -le 0 ] 2>/dev/null; then
      CURRENT_HEIGHT="$(template_live_height_v273 || true)"
    fi
    if [ -z "$CURRENT_HEIGHT" ] || [ "$CURRENT_HEIGHT" -le 0 ] 2>/dev/null; then
      echo "ERROR: TEMPLATE_LIVE_HEIGHT_REQUIRED_V273 cached_bootstrap_height=${BOOTSTRAP_HEIGHT:-unknown}" >&2
      echo "TEMPLATE_HEIGHT_QUERY_DIAGNOSTICS_V273 container=$TEMPLATE_CONTAINER rpc_datadir=$TEMPLATE_RPC_DATADIR snapshot_source=$SRC" >&2
      if template_rpc_available; then
        docker exec "$TEMPLATE_CONTAINER" sh -c 'ps aux 2>/dev/null | grep [b]itcoinzd || true; ls -la /btcz-bin /root/.bitcoinz 2>/dev/null || true' >&2 || true
      fi
      exit 46
    fi
    echo "TEMPLATE_RPC_HEIGHT_OK_V273 height=$CURRENT_HEIGHT container=$TEMPLATE_CONTAINER datadir=/root/.bitcoinz"
    NOW_TS="$(date +%s)"
    BOOT_MTIME="0"
    [ -s "$STABLE_BOOT_PATH" ] && BOOT_MTIME="$(stat -c %Y "$STABLE_BOOT_PATH" 2>/dev/null || echo 0)"
    # Prefer the retained keyholder cache timestamp when its height is the
    # metadata used for the decision.
    if [ "$REMOTE_CACHE_READY" = "1" ] && [ "$BOOTSTRAP_HEIGHT" = "$REMOTE_CACHE_HEIGHT" ] && [ "${REMOTE_CACHE_MTIME:-0}" -gt 0 ] 2>/dev/null; then
      BOOT_MTIME="$REMOTE_CACHE_MTIME"
    fi
    BOOT_AGE=$((NOW_TS-BOOT_MTIME))
    BLOCK_DELTA=999999999
    if [ -n "$CURRENT_HEIGHT" ] && [ -n "$BOOTSTRAP_HEIGHT" ]; then
      BLOCK_DELTA=$((CURRENT_HEIGHT-BOOTSTRAP_HEIGHT))
      [ "$BLOCK_DELTA" -lt 0 ] && BLOCK_DELTA=$((0-BLOCK_DELTA))
    fi
    echo "BOOTSTRAP_CACHE_CHECK current=${CURRENT_HEIGHT:-unknown} cached=${BOOTSTRAP_HEIGHT:-unknown} delta=$BLOCK_DELTA age_seconds=$BOOT_AGE max_delta=$MAX_BLOCK_DELTA max_age=$MAX_BOOT_AGE_SECONDS"
    if { [ -s "$STABLE_BOOT_PATH" ] || [ "$REMOTE_CACHE_READY" = "1" ]; } && [ -n "$BOOTSTRAP_HEIGHT" ] && [ -n "$CURRENT_HEIGHT" ] && [ "$BLOCK_DELTA" -le "$MAX_BLOCK_DELTA" ] && [ "$BOOT_AGE" -le "$MAX_BOOT_AGE_SECONDS" ]; then
      echo "BOOTSTRAP_REUSE_OK_V287 source=$([ "$REMOTE_CACHE_READY" = "1" ] && echo keyholder_cache || echo coordinator_tar) path=$STABLE_BOOT_PATH height=${BOOTSTRAP_HEIGHT:-unknown} delta=$BLOCK_DELTA age_seconds=$BOOT_AGE rule=delta_and_age"
      BOOTSTRAP_REUSE=1
    else
      if [ "$BLOCK_DELTA" -gt "$MAX_BLOCK_DELTA" ] 2>/dev/null; then
        echo "BOOTSTRAP_REBUILD_REQUIRED_V274 reason=delta_too_large path=$STABLE_BOOT_PATH height=${BOOTSTRAP_HEIGHT:-unknown} delta=$BLOCK_DELTA max_delta=$MAX_BLOCK_DELTA age_seconds=$BOOT_AGE"
      elif [ "$BOOT_AGE" -gt "$MAX_BOOT_AGE_SECONDS" ] 2>/dev/null; then
        echo "BOOTSTRAP_REBUILD_REQUIRED_V274 reason=bootstrap_too_old path=$STABLE_BOOT_PATH height=${BOOTSTRAP_HEIGHT:-unknown} delta=$BLOCK_DELTA age_seconds=$BOOT_AGE max_age=$MAX_BOOT_AGE_SECONDS"
      else
        echo "BOOTSTRAP_REBUILD_REQUIRED_V274 reason=missing_or_invalid_metadata path=$STABLE_BOOT_PATH height=${BOOTSTRAP_HEIGHT:-unknown} delta=$BLOCK_DELTA age_seconds=$BOOT_AGE"
      fi
    fi

    remote_install_bootstrap_from_local_tar(){
      echo "BOOTSTRAP_REMOTE_CACHE_INSTALL_FROM_LOCAL_TAR path=$STABLE_BOOT_PATH"
      remote_sync_bootstrap
      test -s "$STABLE_BOOT_PATH" || { echo "ERROR: local stable bootstrap tar missing: $STABLE_BOOT_PATH" >&2; exit 88; }
      sync_rescue_bootstrap "$STABLE_BOOT_PATH" "$BOOTSTRAP_HEIGHT"
    }

    bootstrap_download_to_remote_cache(){
      # v230: HTTPS download is no longer the default path. It is kept only as
      # an explicit fallback because some hosts time out waiting for headers.
      if [ "${BTCZ_BOOTSTRAP_USE_HTTPS:-0}" != "1" ]; then
        remote_install_bootstrap_from_local_tar
        return 0
      fi
      local boot_url="${PUBLIC_BASE%/}/bootstrap/$STABLE_BOOT_NAME"
      echo "Publishing bootstrap URL: $boot_url"
      remote_sync_bootstrap
      remote "mkdir -p '$REMOTE_BASE/template-cache/.bitcoinz' '$REMOTE_BASE/incoming' && chmod 700 '$REMOTE_BASE/template-cache' '$REMOTE_BASE/template-cache/.bitcoinz' && rm -rf '$REMOTE_BASE/template-cache/.bitcoinz'/*"
      remote "command -v wget >/dev/null 2>&1 || command -v curl >/dev/null 2>&1 || { echo 'ERROR: wget/curl missing on dedicated host for HTTPS bootstrap tar download' >&2; exit 87; }"
      remote "set -e; export LC_ALL=C; tmp='$REMOTE_BASE/incoming/$STABLE_BOOT_NAME'; echo HTTPS_TEMPLATE_BOOTSTRAP_DOWNLOAD_START url='$boot_url'; echo BOOTSTRAP_DOWNLOAD_PROGRESS_START; if command -v wget >/dev/null 2>&1; then wget -c --progress=$BOOTSTRAP_PROGRESS_STYLE --timeout=30 --tries=0 -O \"\$tmp\" '$boot_url'; rc=\$?; echo BOOTSTRAP_DOWNLOAD_EXIT_CODE=\$rc; else curl -fL -C - --retry 999 --retry-delay 5 --connect-timeout 30 --progress-bar -o \"\$tmp\" '$boot_url'; rc=\$?; echo BOOTSTRAP_DOWNLOAD_EXIT_CODE=\$rc; fi; test -s \"\$tmp\" || { echo BOOTSTRAP_DOWNLOAD_FAILED size=0; exit 88; }; echo HTTPS_TEMPLATE_BOOTSTRAP_DOWNLOAD_OK; tar -C '$REMOTE_BASE/template-cache/.bitcoinz' -xpf \"\$tmp\"; test -d '$REMOTE_BASE/template-cache/.bitcoinz/blocks'; test -d '$REMOTE_BASE/template-cache/.bitcoinz/chainstate'; rm -f \"\$tmp\"; echo HTTPS_TEMPLATE_BOOTSTRAP_OK tar=$STABLE_BOOT_NAME height=${BOOTSTRAP_HEIGHT:-unknown}"
    }

    if [ "$BOOTSTRAP_REUSE" = "1" ]; then
      # v285: a valid extracted cache already on the keyholder host is the final
      # delivery target.  Skip template restart readiness, host getblock probes,
      # tar upload, and re-extraction entirely.
      if [ "$REMOTE_CACHE_READY" = "1" ] && [ "$REMOTE_CACHE_HEIGHT" = "$BOOTSTRAP_HEIGHT" ]; then
        echo "BOOTSTRAP_KEYHOLDER_CACHE_REUSE_OK_V287 height=$REMOTE_CACHE_HEIGHT no_upload=1 no_extract=1 no_host_getblock=1 template_resync_wait=0"
        echo TEMPLATE_SYNC_OK
        exit 0
      fi
      echo "BOOTSTRAP_REMOTE_CACHE_MISSING_INSTALL_FROM_REUSED_LOCAL_TAR_V236 using_existing_tar=1 no_rebuild=1 no_https_download=1"
      remote_install_bootstrap_from_local_tar
      echo TEMPLATE_SYNC_OK
      exit 0
    fi

    # v219: if the template is the root-owned host directory and this script is
    # being run by btcz-rescue-start/non-root, do the sensitive template work via
    # a tightly-scoped sudo helper.  The helper performs exactly:
    # stop daemon -> wait stopped -> chmod blocks/chainstate -> snapshot/tar -> restart daemon.
    # Step 8/start never calls this path.
    ROOT_BOOT_HELPER="${BTCZ_ROOT_BOOTSTRAP_HELPER:-/opt/btcz-multisig-docker/bin/build-chain-bootstrap-root.sh}"
    # v280: every non-root rebuild uses the root helper, including when SRC is
    # the Docker RPC sentinel. The snapshot directory is intentionally root-only,
    # so falling through to mkdir -p as btcz-rescue-start can never succeed.
    # For a Docker template, the coherent persistent host source is the bind-mounted
    # /root/.bitcoinz-template directory, not the __DOCKER_TEMPLATE__ marker.
    if [ "$(id -u 2>/dev/null || echo 1)" != "0" ]; then
      if [ ! -x "$ROOT_BOOT_HELPER" ]; then
        echo "ERROR: root bootstrap helper missing or not executable: $ROOT_BOOT_HELPER" >&2
        echo "Run restart.sh as root to repair helper permissions and sudoers." >&2
        exit 126
      fi
      HELPER_SRC="$SRC"
      if printf '%s' "$SRC" | grep -q '^__DOCKER_TEMPLATE__:'; then
        HELPER_SRC="${BTCZ_TEMPLATE_HOST_DIR:-/root/.bitcoinz-template}"
      fi
      echo "v281: using sudo root bootstrap helper source=$HELPER_SRC helper=$ROOT_BOOT_HELPER setenv=1"
      PROJECT_DIR="$PROJECT_DIR" \
      BTCZ_TEMPLATE_HOST_DIR="$HELPER_SRC" \
      BTCZ_TEMPLATE_SNAPSHOT_DIR="$SNAP" \
      BTCZ_BOOTSTRAP_PUBLIC_DIR="$BOOT_DIR" \
      BTCZ_TEMPLATE_CONTAINER="$TEMPLATE_CONTAINER" \
      BTCZ_TEMPLATE_LIVE_HEIGHT="$CURRENT_HEIGHT" \
      BTCZ_TEMPLATE_CLI="${BTCZ_TEMPLATE_CLI:-/root/btcz-bin/bitcoinz-cli}" \
      BTCZ_TEMPLATE_DAEMON="${BTCZ_TEMPLATE_DAEMON:-/root/btcz-bin/bitcoinzd}" \
      sudo -n -E "$ROOT_BOOT_HELPER"
      test -r "$BOOT_DIR/bootstrap.env" || { echo "ERROR: root helper did not publish bootstrap.env" >&2; exit 47; }
      . "$BOOT_DIR/bootstrap.env"
      STABLE_BOOT_NAME="${STABLE_BOOT_NAME:-btcz-chain-bootstrap.tar}"
      HEIGHT="${HEIGHT:-unknown}"
      BOOT_URL="${PUBLIC_BASE%/}/bootstrap/$STABLE_BOOT_NAME"
      echo "BOOTSTRAP_DIRECT_URL_OK url=$BOOT_URL"
      echo "BOOTSTRAP_LATEST_OK url=${PUBLIC_BASE%/}/bootstrap/latest.txt"
      BOOTSTRAP_HEIGHT="$HEIGHT"
      bootstrap_download_to_remote_cache
      echo TEMPLATE_SYNC_OK
      exit 0
    fi
    CLI="${BTCZ_TEMPLATE_CLI:-/root/btcz-bin/bitcoinz-cli}"
    DAEMON="${BTCZ_TEMPLATE_DAEMON:-/root/btcz-bin/bitcoinzd}"
    [ -x "$CLI" ] || CLI="${BTCZ_TEMPLATE_CLI_FALLBACK:-bitcoinz-cli}"
    [ -x "$DAEMON" ] || DAEMON="${BTCZ_TEMPLATE_DAEMON_FALLBACK:-bitcoinzd}"
    DATADIR_ARG="-datadir=$SRC"
    if printf '%s' "$SRC" | grep -q '^__DOCKER_TEMPLATE__:'; then
      DOCKER_TEMPLATE_DATADIR="${SRC#__DOCKER_TEMPLATE__:}"
      DATADIR_ARG="-datadir=$DOCKER_TEMPLATE_DATADIR"
    fi

    template_stop(){
      [ "$STOP_FOR_SNAPSHOT" = "1" ] || return 0
      echo "Stopping ONLY the VPS/template bitcoinzd daemon for coherent bootstrap..."
      # v204: do not intentionally docker-stop btcz-template-sync before the
      # bootstrap is fully created. Ask bitcoinzd to shutdown cleanly first.
      if template_rpc_available; then
        docker_template_cli stop >/dev/null 2>&1 || true
      else
        ($CLI $DATADIR_ARG stop >/dev/null 2>&1 || true)
      fi
      for i in $(seq 1 180); do
        if template_container_running; then
          docker exec "${TEMPLATE_CONTAINER:-btcz-template-sync}" sh -c "pgrep -f bitcoinzd >/dev/null 2>&1" >/dev/null 2>&1 || return 0
        else
          pgrep -f "bitcoinzd.*$SRC" >/dev/null 2>&1 || return 0
        fi
        sleep 1
      done
      echo "ERROR: bitcoinzd still appears running; refusing dirty bootstrap snapshot." >&2
      return 1
    }
    template_start(){
      [ "$STOP_FOR_SNAPSHOT" = "1" ] || return 0
      echo "Restarting VPS/template bitcoinzd after bootstrap creation..."
      # If the daemon was PID 1, docker may exit after bitcoinz-cli stop. In that
      # case restart the container only after the tar/bootstrap was published.
      if template_container_exists && ! template_container_running; then
        docker start "${TEMPLATE_CONTAINER:-btcz-template-sync}" >/dev/null 2>&1 || true
        sleep 2
      fi
      if template_container_running; then
        docker exec -d "${TEMPLATE_CONTAINER:-btcz-template-sync}" \
          /btcz-bin/bitcoinzd \
          -datadir=/root/.bitcoinz \
          -conf=/root/.bitcoinz/bitcoinz.conf \
          -daemon >/dev/null 2>&1 || true
      else
        ($DAEMON $DATADIR_ARG -daemon >/dev/null 2>&1 || true)
      fi
    }

    mkdir -p "$SNAP" "$BOOT_DIR"
    PRESTOP_HEIGHT="$(template_block_count 2>/dev/null | tr -dc '0-9' || true)"
    if [ -z "$PRESTOP_HEIGHT" ] || [ "$PRESTOP_HEIGHT" -le 0 ] 2>/dev/null; then
      echo "ERROR: TEMPLATE_LIVE_HEIGHT_REQUIRED_V273; refusing to stop/template snapshot with unknown height" >&2
      exit 46
    fi
    echo "TEMPLATE_AUTHORITATIVE_HEIGHT_V271 height=$PRESTOP_HEIGHT source=live_rpc_before_stop"
    template_stop
    TEMPLATE_STOPPED=1
    trap 'if [ "${TEMPLATE_STOPPED:-0}" = "1" ]; then template_start >/dev/null 2>&1 || true; fi' EXIT INT TERM ERR
    rm -rf "$SNAP"
    mkdir -p "$SNAP"
    chmod 777 "$(dirname "$SNAP")" "$BOOT_DIR" 2>/dev/null || true
    echo "Creating coherent local template snapshot from $SRC ..."
    # v217: IMPORTANT ORDER. Apply read/traverse rights only AFTER
    # bitcoinzd has stopped cleanly and immediately BEFORE rsync/tar.
    # This is the exact sequence required for a coherent snapshot:
    #   stop daemon -> wait stopped -> chmod blocks/chainstate -> snapshot/tar -> restart daemon.
    # Keep wallet files private and never include them in the bootstrap.
    echo "Applying post-stop read rights to template blocks/chainstate before snapshot..."
    if printf '%s' "$SRC" | grep -q '^__DOCKER_TEMPLATE__:'; then
      docker exec "${TEMPLATE_CONTAINER:-btcz-template-sync}" sh -c "set -e; chmod 755 '$DOCKER_TEMPLATE_DATADIR' 2>/dev/null || true; [ -d '$DOCKER_TEMPLATE_DATADIR/blocks' ] && chmod -R a+rX '$DOCKER_TEMPLATE_DATADIR/blocks'; [ -d '$DOCKER_TEMPLATE_DATADIR/chainstate' ] && chmod -R a+rX '$DOCKER_TEMPLATE_DATADIR/chainstate'; [ -d '$DOCKER_TEMPLATE_DATADIR/database' ] && chmod -R a+rX '$DOCKER_TEMPLATE_DATADIR/database' 2>/dev/null || true; chmod 600 '$DOCKER_TEMPLATE_DATADIR/wallet.dat' '$DOCKER_TEMPLATE_DATADIR/.walletlock' 2>/dev/null || true"
      docker exec "${TEMPLATE_CONTAINER:-btcz-template-sync}" sh -c "test -r '$DOCKER_TEMPLATE_DATADIR/blocks' && test -r '$DOCKER_TEMPLATE_DATADIR/chainstate'"
    else
      chmod 755 "$SRC" 2>/dev/null || true
      [ -d "$SRC/blocks" ] || { echo "ERROR: missing template blocks after stop: $SRC/blocks" >&2; exit 42; }
      [ -d "$SRC/chainstate" ] || { echo "ERROR: missing template chainstate after stop: $SRC/chainstate" >&2; exit 42; }
      chmod -R a+rX "$SRC/blocks"
      chmod -R a+rX "$SRC/chainstate"
      [ -d "$SRC/database" ] && chmod -R a+rX "$SRC/database" 2>/dev/null || true
      find "$SRC" -maxdepth 1 -type f ! -name 'wallet.dat' ! -name '.walletlock' ! -name '*.key' ! -name '*.pem' -exec chmod a+r {} \; 2>/dev/null || true
      chmod 600 "$SRC/wallet.dat" "$SRC/.walletlock" 2>/dev/null || true
      if find "$SRC/blocks" "$SRC/chainstate" ! -readable -print -quit 2>/dev/null | grep -q .; then
        echo "ERROR: unreadable template files remain after chmod; run the build as root or fix host permissions." >&2
        find "$SRC/blocks" "$SRC/chainstate" ! -readable -print 2>/dev/null | head -20 >&2 || true
        exit 43
      fi
    fi
    if printf '%s' "$SRC" | grep -q '^__DOCKER_TEMPLATE__:'; then
      docker exec "${TEMPLATE_CONTAINER:-btcz-template-sync}" sh -c "cd '$DOCKER_TEMPLATE_DATADIR' && tar --exclude='wallet.dat' --exclude='.walletlock' --exclude='*.lock' --exclude='.lock' --exclude='debug.log' --exclude='db.log' --exclude='peers.dat' -cpf - ." | tar -C "$SNAP" -xpf -
    elif command -v rsync >/dev/null 2>&1; then
      rsync -aH --numeric-ids --delete \
        --exclude='wallet.dat' --exclude='.walletlock' --exclude='*.lock' --exclude='.lock' \
        --exclude='debug.log' --exclude='db.log' --exclude='peers.dat' \
        "$SRC/" "$SNAP/"
    else
      (cd "$SRC" && tar \
        --exclude='wallet.dat' --exclude='.walletlock' --exclude='*.lock' --exclude='.lock' \
        --exclude='debug.log' --exclude='db.log' --exclude='peers.dat' \
        -cpf - .) | tar -C "$SNAP" -xpf -
    fi
    # v266: label the fresh snapshot only with the live RPC height captured
    # immediately before stopping the template. A copied blockheight.txt can be
    # stale and must never override the live chain height.
    SNAP_REPORTED_HEIGHT="$(cat "$SNAP/blockheight.txt" 2>/dev/null | tr -dc '0-9' || true)"
    HEIGHT="$PRESTOP_HEIGHT"
    if [ -z "$HEIGHT" ] || [ "$HEIGHT" -le 0 ] 2>/dev/null; then
      echo "ERROR: live template height unavailable before snapshot; refusing mislabeled bootstrap" >&2
      exit 46
    fi
    if [ -n "$SNAP_REPORTED_HEIGHT" ] && [ "$SNAP_REPORTED_HEIGHT" != "$HEIGHT" ]; then
      echo "BOOTSTRAP_STALE_HEIGHT_OVERRIDDEN snapshot_file=$SNAP_REPORTED_HEIGHT authoritative_rpc=$HEIGHT"
    fi
    printf '%s
' "$HEIGHT" > "$SNAP/blockheight.txt"
    printf '%s
' "$HEIGHT" > "$SNAP/bootstrap-height.txt"
    DATE_TAG="$(date -u +%Y%m%d-%H%M%S)"
    BOOT_NAME="btcz-template-bootstrap-H${HEIGHT}-${DATE_TAG}.tar"
    BOOT_PATH="$BOOT_DIR/$BOOT_NAME"
    echo "Packing HTTPS bootstrap: $BOOT_NAME"
    (cd "$SNAP" && tar -cpf "$BOOT_PATH" .)
    chmod 644 "$BOOT_PATH" 2>/dev/null || true
    # v210: keep a stable direct tar name in data/bootstrap for nginx/WebUI exposure.
    STABLE_BOOT_NAME="btcz-chain-bootstrap.tar"
    STABLE_BOOT_PATH="$BOOT_DIR/$STABLE_BOOT_NAME"
    rm -f "$STABLE_BOOT_PATH"
    ln "$BOOT_PATH" "$STABLE_BOOT_PATH" 2>/dev/null || ln -s "$BOOT_NAME" "$STABLE_BOOT_PATH"
    chmod 644 "$BOOT_PATH" "$STABLE_BOOT_PATH" 2>/dev/null || true
    printf '%s\n' "$BOOT_NAME" > "$BOOT_DIR/latest.txt"
    printf '%s\n' "$HEIGHT" > "$BOOT_DIR/latest-height.txt"
    printf '%s\n' "$STABLE_BOOT_NAME" > "$BOOT_DIR/stable.txt"
    test -s "$BOOT_PATH" || { echo "ERROR: bootstrap tar was not created: $BOOT_PATH" >&2; exit 43; }
    test -s "$STABLE_BOOT_PATH" || { echo "ERROR: stable bootstrap tar was not created: $STABLE_BOOT_PATH" >&2; exit 43; }
    echo "BOOTSTRAP_CREATED_OK path=$BOOT_PATH stable=$STABLE_BOOT_PATH height=$HEIGHT"
    echo "BOOTSTRAP_DIRECT_URL_OK url=${PUBLIC_BASE%/}/bootstrap/$STABLE_BOOT_NAME"
    echo "BOOTSTRAP_LATEST_OK url=${PUBLIC_BASE%/}/bootstrap/latest.txt"
    template_start
    TEMPLATE_STOPPED=0
    trap - EXIT INT TERM ERR

    BOOTSTRAP_HEIGHT="$HEIGHT"
    bootstrap_download_to_remote_cache
    fi
    echo TEMPLATE_SYNC_OK
    ;;
  deploy)
    pkg="${1:-}"; [ -f "$pkg" ] || { echo "Package not found: $pkg" >&2; exit 1; }
    require_deploy_key
    basepkg="$(basename "$pkg")"
    echo "Resetting remote dedicated rescue path before deploy..."
    remote_reset_layout
    copy "$pkg" "$REMOTE_BASE/incoming/$basepkg"
    remote_layout deploy "$basepkg" "${2:-}"
    ;;
  start)
    require_deploy_key
    remote_network_guard || true
    # v217: Step 8/start must NOT rebuild/re-copy the VPS template and must not stop the template daemon.
    # Step 6/sync-template already creates data/bootstrap/btcz-chain-bootstrap.tar,
    # uploads zparams, and populates the dedicated host template cache.
    # Here we only validate the remote cache and start the deployed rescue host.
    remote "test -d '$REMOTE_BASE/template-cache/.bitcoinz/blocks' && test -d '$REMOTE_BASE/template-cache/.bitcoinz/chainstate' || { echo 'START_BLOCKED_TEMPLATE_CACHE_MISSING: run step 6 sync-template/build before start; refusing to recopy VPS chain during step 8.' >&2; exit 45; }"
    remote "test -x '$REMOTE_BASE/current/start-host.sh' || { echo 'START_HOST_MISSING: deploy the dedicated host package first.' >&2; exit 44; }; cd '$REMOTE_BASE/current' && ./start-host.sh"
    echo
    echo "Starting VPS signing relay to the remote rescue SSH jail..."
    relay_start
    ;;
  recover-shamir)
    require_deploy_key
    # Do not recreate volumes, overwrite plans, or regenerate the Z key.
    remote "set -e; test -s '$REMOTE_BASE/current/session/shamir-manifest.json'; test ! -e '$REMOTE_BASE/current/session/shamir-settled'; docker restart btcz-dedicated-rescue-session >/dev/null"
    for i in $(seq 1 300); do
      if remote "docker exec btcz-dedicated-rescue-session sh -c 'test -f /run/btcz-shamir-recovery && test -s /home/keyholder/.ssh/authorized_keys'" >/dev/null 2>&1; then break; fi
      sleep 2
    done
    remote "docker exec btcz-dedicated-rescue-session sh -c 'test -f /run/btcz-shamir-recovery && test -s /home/keyholder/.ssh/authorized_keys'"
    relay_start
    echo "Shamir recovery jail ready. Each of K1, K2, K3 submits only their saved fragment."
    echo "SSH port: $RELAY_PORT"
    ;;
  stop)
    require_deploy_key
    remote "cd '$REMOTE_BASE/current' && ./stop-host.sh"
    relay_stop || true
    ;;
  logs)
    require_deploy_key
    remote "cd '$REMOTE_BASE/current' && (docker compose logs --tail=120 2>/dev/null || docker-compose logs --tail=120 2>/dev/null || true)"
    ;;
  host-status)
    soft_lock host-status "${BTCZ_REMOTE_STATUS_LOCK_TTL:-10}"
    require_deploy_key
    # v172: status must work even if the package status script is absent/broken.
    # Query Docker directly on the dedicated host over WireGuard using btcz-rescue.
    remote "sh -lc 'if test -x \"$REMOTE_BASE/current/status-host.sh\"; then cd \"$REMOTE_BASE/current\" && ./status-host.sh; else docker ps -a --filter name=btcz-dedicated-rescue-session --format \"{{.Names}} {{.Status}} {{.Ports}}\"; fi'"
    ;;
  pull-artifacts)
    sid="${1:-}"; [[ "$sid" =~ ^rescue-[0-9]+-[a-f0-9]{8}$ ]] || { echo "valid session id required" >&2; exit 69; }
    soft_lock "pull-artifacts-$sid" "${BTCZ_REMOTE_PULL_LOCK_TTL:-20}"
    require_deploy_key
    LOCAL_DIR="$PROJECT_DIR/data/rescue/sessions/$sid"
    mkdir -p "$LOCAL_DIR/logs" "$LOCAL_DIR/debug"
    # v187: do not spawn one scp per artifact on every WebUI poll. That created
    # long chains of short-lived scp children under node when the browser polled
    # frequently. Use a non-blocking local lock plus one ssh/tar stream.
    LOCK_DIR="$LOCAL_DIR/.pull-artifacts.lock"
    LOCK_TTL="${BTCZ_PULL_ARTIFACTS_LOCK_TTL:-60}"
    if ! mkdir "$LOCK_DIR" 2>/dev/null; then
      now="$(date +%s)"
      old="$(cat "$LOCK_DIR/ts" 2>/dev/null || echo 0)"
      if [ $((now-old)) -lt "$LOCK_TTL" ]; then
        echo PULL_ARTIFACTS_SKIPPED_LOCKED
        exit 0
      fi
      rm -rf "$LOCK_DIR" 2>/dev/null || true
      mkdir "$LOCK_DIR" 2>/dev/null || { echo PULL_ARTIFACTS_SKIPPED_LOCKED; exit 0; }
    fi
    date +%s > "$LOCK_DIR/ts" 2>/dev/null || true
    trap 'rm -rf "$LOCK_DIR" 2>/dev/null || true' EXIT INT TERM
    # Copy only non-secret runtime artifacts. Privkeys under inbox are never
    # listed or pulled back to the VPS.
    # v193: prefer reading artifacts directly from the live remote Docker
    # container. The host bind path may be root-owned, while btcz-rescue can
    # still use Docker to read /session safely from inside the container.
    remote_tar_cmd='
set -eu
FILES="status.json bootstrap-paths.txt bootstrap-paths.json direct_preview.json direct_raw.hex direct_signed.json direct_signed_k1.json direct_signed_k2.json direct_signed_k3.json direct_decoded.json direct_final.hex broadcast_request.json txids.json broadcast_error.json debug-retained.json plan.hash opids.json zwallet-public.json"
if command -v docker >/dev/null 2>&1 && docker ps --format "{{.Names}}" | grep -qx "btcz-dedicated-rescue-session"; then
  [ "$(docker exec btcz-dedicated-rescue-session jq -er .sessionId /session/plan.json)" = "$EXPECTED_SESSION" ] || exit 94
  docker exec btcz-dedicated-rescue-session sh -lc "/rescue/bin/redact-sensitive-logs.sh >/dev/null 2>&1 || true; cd /session 2>/dev/null || exit 0; FILES=\"$FILES\"; for f in \$FILES; do [ -f \"\$f\" ] && printf \"%s\\n\" \"\$f\"; done; [ -d safe-debug ] && find safe-debug -maxdepth 1 -type f 2>/dev/null | grep -E \"^safe-debug/(entrypoint[.]log|watchdog[.]log|watchdog-supervisor[.]log|watchdog-exited[.]log|bitcoinzd-ensure[.]log|bitcoinzd-start[.]log|entrypoint-bitcoinzd-start[.]log|coinbase-production[.]log|terminal[.]log|error[.]log|warnings[.]log|rpc-conf[.]log|sshd[.]log|status[.]json|bootstrap-paths[.]txt|bootstrap-paths[.]json|opids[.]json|terminal[.]log[.]jsonl|INDEX[.]txt)$\" || true" \
    | docker exec -i btcz-dedicated-rescue-session sh -lc "cd /session 2>/dev/null || exit 0; tar -cf - -T - 2>/dev/null"
else
  cd "$REMOTE_BASE/current/session" 2>/dev/null || exit 94
  [ "$(jq -er .sessionId plan.json)" = "$EXPECTED_SESSION" ] || exit 94
  { for f in $FILES; do [ -f "$f" ] && printf "%s\n" "$f"; done; [ -d safe-debug ] && find safe-debug -maxdepth 1 -type f 2>/dev/null | grep -E "^safe-debug/(entrypoint[.]log|watchdog[.]log|watchdog-supervisor[.]log|watchdog-exited[.]log|bitcoinzd-ensure[.]log|bitcoinzd-start[.]log|entrypoint-bitcoinzd-start[.]log|coinbase-production[.]log|terminal[.]log|error[.]log|warnings[.]log|rpc-conf[.]log|sshd[.]log|status[.]json|bootstrap-paths[.]txt|bootstrap-paths[.]json|opids[.]json|terminal[.]log[.]jsonl|INDEX[.]txt)$" || true; } | tar -cf - -T - 2>/dev/null
fi
'
    # If remote has no files yet, tar exits non-zero; keep WebUI alive.
    # v263: hard timeout the ssh/tar stream. Without this, aborted WebUI polls
    # could leave ssh zombies while node kept polling.
    ssh_timeout "${BTCZ_REMOTE_PULL_TIMEOUT_SEC:-12s}" "$REMOTE_USER@$REMOTE_IP" "REMOTE_BASE='$REMOTE_BASE' EXPECTED_SESSION='$sid' sh -lc '$remote_tar_cmd'" | tar -xf - -C "$LOCAL_DIR" 2>/dev/null || { echo "PULL_ARTIFACTS_REFUSED" >&2; exit 94; }
    [ -s "$LOCAL_DIR/direct_final.hex" ] && echo "PULL_ARTIFACTS_OK final_hex=1" || echo PULL_ARTIFACTS_OK
    ;;
  push-artifacts)
    sid="${1:-}"; [[ "$sid" =~ ^rescue-[0-9]+-[a-f0-9]{8}$ ]] || { echo "valid session id required" >&2; exit 69; }
    require_deploy_key
    LOCAL_DIR="$PROJECT_DIR/data/rescue/sessions/$sid"
    # v187: one tar/ssh push, no scp loop.
    tmp_list="$(mktemp)"; trap 'rm -f "$tmp_list" 2>/dev/null || true' EXIT INT TERM
    for f in txids.json broadcast_error.json status.json; do [ -s "$LOCAL_DIR/$f" ] && printf '%s
' "$f" >> "$tmp_list"; done
    if [ -s "$tmp_list" ]; then
      (cd "$LOCAL_DIR" && tar -cf - -T "$tmp_list") | ssh "${SSH_OPTS[@]}" "$REMOTE_USER@$REMOTE_IP" "test \"\$(jq -er .sessionId '$REMOTE_BASE/current/session/plan.json')\" = '$sid' && tar -xf - -C '$REMOTE_BASE/current/session'" >/dev/null 2>&1 || { echo "PUSH_ARTIFACTS_REFUSED" >&2; exit 94; }
    fi
    echo PUSH_ARTIFACTS_OK
    ;;
  empty-check)
    require_deploy_key
    remote "REMOTE_BASE='$REMOTE_BASE' bash -s" <<'EOS'
set -euo pipefail
names="$(docker ps -a --format '{{.Names}}')"
! grep -Fxq btcz-dedicated-rescue-session <<<"$names" || exit 93
test -d "$REMOTE_BASE/current"
test -z "$(find "$REMOTE_BASE/current" -mindepth 1 -maxdepth 1 -print -quit)"
echo HOST_EMPTY_FOR_NEW_RESCUE
EOS
    ;;
  settle-cleanup)
    sid="${1:-}"; [[ "$sid" =~ ^rescue-[0-9]+-[a-f0-9]{8}$ ]] || exit 69
    require_deploy_key
    remote "EXPECTED_SESSION='$sid' REMOTE_BASE='$REMOTE_BASE' bash -s" <<'EOS'
set -euo pipefail
cd "$REMOTE_BASE/current"
test "$(jq -er .sessionId session/plan.json)" = "$EXPECTED_SESSION"
name=btcz-dedicated-rescue-session
if docker ps -a --format '{{.Names}}' | grep -Fxq "$name"; then
  test "$(docker inspect -f '{{index .Config.Labels "com.docker.compose.project"}}' "$name")" = "btcz-$EXPECTED_SESSION"
fi
# Root-owned marker is read through the running rescue container.
docker exec "$name" sh -ec 'test -f /session/shamir-settled && test ! -L /session/shamir-settled && test "$(stat -c "%u:%a" /session/shamir-settled)" = 0:600'
# The fresh return requires durable proof, not just the terminal phase.
if jq -e '.zwalletMode=="return"' session/plan.json >/dev/null; then
  docker exec "$name" sh -ec 'test ! -L /session/shamir-return-result.json && test "$(stat -c "%u:%a" /session/shamir-return-result.json)" = 0:644'
  docker exec "$name" jq -e --arg sid "$EXPECTED_SESSION" --slurpfile p /session/plan.json '.sessionId==$sid and .destination==$p[0].t3Source and .zeroBalance==true and .confirmations>=2 and (.txid|test("^[a-f0-9]{64}$"))' /session/shamir-return-result.json >/dev/null
fi
docker exec "$name" jq -e --arg sid "$EXPECTED_SESSION" '.sessionId==$sid and (.phase=="completed_no_wipe" or .phase=="shamir_recovery_complete" or .phase=="shamir_backup_verified")' /session/status.json >/dev/null
./stop-host.sh
# Remove only this proven settled package; never touch the bootstrap cache.
docker run --rm -v "$REMOTE_BASE/current:/target" alpine:3.20 sh -ec 'find /target -mindepth 1 -maxdepth 1 -exec rm -rf -- {} +'
names="$(docker ps -a --format '{{.Names}}')"
! grep -Fxq "$name" <<<"$names" || exit 93
echo SETTLED_CLEANUP_OK
EOS
    relay_stop || true
    ;;
  cleanup)
    require_deploy_key
    remote_reset_layout
    relay_stop || true
    echo CLEANUP_OK
    ;;
  relay-start)
    relay_start
    ;;
  relay-stop)
    relay_stop
    echo "RELAY_STOPPED"
    ;;
  relay-status)
    relay_status
    ;;
  *) usage; exit 1;;
esac
