#!/usr/bin/env bash
set -euo pipefail

PROJECT_DIR="${PROJECT_DIR:-/opt/btcz-multisig-docker}"
SRC="${BTCZ_TEMPLATE_HOST_DIR:-/root/.bitcoinz-template}"
SNAP="${BTCZ_TEMPLATE_SNAPSHOT_DIR:-$PROJECT_DIR/data/template-snapshot/.bitcoinz}"
BOOT_DIR="${BTCZ_BOOTSTRAP_PUBLIC_DIR:-$PROJECT_DIR/data/bootstrap}"
CLI="${BTCZ_TEMPLATE_CLI:-/root/btcz-bin/bitcoinz-cli}"
DAEMON="${BTCZ_TEMPLATE_DAEMON:-/root/btcz-bin/bitcoinzd}"
[ -x "$CLI" ] || CLI="${BTCZ_TEMPLATE_CLI_FALLBACK:-bitcoinz-cli}"
[ -x "$DAEMON" ] || DAEMON="${BTCZ_TEMPLATE_DAEMON_FALLBACK:-bitcoinzd}"
DATADIR_ARG="-datadir=$SRC"
TEMPLATE_CONTAINER="${BTCZ_TEMPLATE_CONTAINER:-btcz-template-sync}"
LIVE_HEIGHT_OVERRIDE="${BTCZ_TEMPLATE_LIVE_HEIGHT:-}"
# v283: shared maintenance lock visible inside btcz-rescue-controller through ./data:/app/data.
# This prevents the WebUI status poller from auto-starting the template while a coherent
# LevelDB snapshot is being copied.
MAINTENANCE_LOCK="${BTCZ_TEMPLATE_MAINTENANCE_LOCK:-$PROJECT_DIR/data/template-maintenance.lock}"

template_container_running(){
  command -v docker >/dev/null 2>&1 && docker ps --format '{{.Names}}' 2>/dev/null | grep -qx "$TEMPLATE_CONTAINER"
}

docker_template_cli(){
  docker exec "$TEMPLATE_CONTAINER" \
    /btcz-bin/bitcoinz-cli \
    -datadir=/root/.bitcoinz \
    -conf=/root/.bitcoinz/bitcoinz.conf \
    "$@"
}

log(){ printf '%s\n' "$*"; }

[ "$(id -u)" = "0" ] || { echo "ERROR: build-chain-bootstrap-root.sh must run as root" >&2; exit 126; }
[ -d "$SRC/blocks" ] || { echo "ERROR: missing $SRC/blocks" >&2; exit 42; }
[ -d "$SRC/chainstate" ] || { echo "ERROR: missing $SRC/chainstate" >&2; exit 42; }

# v278: the template snapshot lifecycle is root-only.  The SSH jail user never
# deletes, copies, or owns LevelDB snapshot files.
install -d -m 0700 -o root -g root "$(dirname "$SNAP")"
install -d -m 0700 -o root -g root "$SNAP"
mkdir -p "$BOOT_DIR"
chmod 755 "$BOOT_DIR" 2>/dev/null || true

# v231: do not block bootstrap/package creation on template RPC readiness.
# The template is a blockchain snapshot source; RPC is not a health gate here.

wait_template_full_sync(){
  local attempts="${BTCZ_TEMPLATE_SYNC_WAIT_ATTEMPTS:-120}"
  local sleep_s="${BTCZ_TEMPLATE_SYNC_WAIT_SECONDS:-30}"
  local min_conn="${BTCZ_TEMPLATE_MIN_CONNECTIONS:-1}"
  local min_progress="${BTCZ_TEMPLATE_MIN_VERIFY_PROGRESS:-0.99999}"
  local i info conn status blocks headers progress ibd remaining ok
  for i in $(seq 1 "$attempts"); do
    info="$($CLI $DATADIR_ARG getblockchaininfo 2>/dev/null || true)"
    conn="$($CLI $DATADIR_ARG getconnectioncount 2>/dev/null | tr -dc '0-9' || true)"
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
          log "ROOT_BOOTSTRAP_TEMPLATE_FULL_SYNC_OK blocks=$blocks headers=$headers connections=$conn progress=$progress"
          return 0
        fi
        log "ROOT_BOOTSTRAP_WAIT_TEMPLATE_FULL_SYNC attempt=$i/$attempts blocks=$blocks headers=$headers remaining=$remaining connections=$conn progress=$progress ibd=$ibd"
      else
        log "ROOT_BOOTSTRAP_DAEMON_SYNCING attempt=$i/$attempts connections=$conn"
      fi
    else
      log "ROOT_BOOTSTRAP_DAEMON_SYNCING attempt=$i/$attempts connections=$conn"
    fi
    sleep "$sleep_s"
  done
  echo "ERROR: template not full sync; refusing bootstrap snapshot" >&2
  exit 45
}

log "TEMPLATE_RPC_READY_CHECK_SKIPPED_V231 using_existing_template_snapshot_source"
PRESTOP_HEIGHT="$(printf '%s' "$LIVE_HEIGHT_OVERRIDE" | tr -dc '0-9')"
if [ -z "$PRESTOP_HEIGHT" ] && template_container_running; then
  PRESTOP_HEIGHT="$(docker_template_cli getblockcount 2>/dev/null | tr -dc '0-9' || true)"
fi
if [ -z "$PRESTOP_HEIGHT" ]; then
  PRESTOP_HEIGHT="$($CLI $DATADIR_ARG getblockcount 2>/dev/null | tr -dc '0-9' || true)"
fi
log "ROOT_BOOTSTRAP_STOP_TEMPLATE_START_V278 src=$SRC height=${PRESTOP_HEIGHT:-unknown}"
install -d -m 0755 -o root -g root "$(dirname "$MAINTENANCE_LOCK")"
printf 'pid=%s\nstarted=%s\ncontainer=%s\n' "$$" "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$TEMPLATE_CONTAINER" > "$MAINTENANCE_LOCK"
chmod 0644 "$MAINTENANCE_LOCK"
log "ROOT_BOOTSTRAP_MAINTENANCE_LOCK_ACQUIRED_V283 path=$MAINTENANCE_LOCK"
TEMPLATE_RESTART_POLICY=""
TEMPLATE_WAS_RUNNING=0
if template_container_running; then
  TEMPLATE_WAS_RUNNING=1
  TEMPLATE_RESTART_POLICY="$(docker inspect -f '{{.HostConfig.RestartPolicy.Name}}' "$TEMPLATE_CONTAINER" 2>/dev/null || true)"
  [ -n "$TEMPLATE_RESTART_POLICY" ] || TEMPLATE_RESTART_POLICY="unless-stopped"

  # v278: disable Docker auto-restart BEFORE stopping the template.  Previously
  # bitcoinz-cli stop made the container entrypoint exit and --restart
  # unless-stopped immediately launched bitcoinzd again during the snapshot.
  docker update --restart=no "$TEMPLATE_CONTAINER" >/dev/null
  log "ROOT_BOOTSTRAP_CONTAINER_AUTORESTART_DISABLED_V278 previous=$TEMPLATE_RESTART_POLICY"

  # docker stop sends SIGTERM and waits for a clean LevelDB shutdown.  A long
  # timeout avoids dirty snapshots without ever using SIGKILL in the normal path.
  if ! docker stop -t "${BTCZ_TEMPLATE_STOP_TIMEOUT:-300}" "$TEMPLATE_CONTAINER" >/dev/null; then
    echo "ERROR: unable to stop template container cleanly" >&2
    exit 44
  fi
  if docker ps --format '{{.Names}}' 2>/dev/null | grep -qx "$TEMPLATE_CONTAINER"; then
    echo "ERROR: template container still running after clean-stop timeout" >&2
    exit 44
  fi
  log "ROOT_BOOTSTRAP_TEMPLATE_CONTAINER_STOPPED_OK_V278"
else
  $CLI $DATADIR_ARG stop >/dev/null 2>&1 || true
  for i in $(seq 1 300); do
    if ! pgrep -f "bitcoinzd.*$SRC" >/dev/null 2>&1; then
      log "ROOT_BOOTSTRAP_TEMPLATE_STOPPED_OK_V278 attempt=$i"
      break
    fi
    [ "$i" = "300" ] && { echo "ERROR: host template bitcoinzd still running after 300 seconds" >&2; exit 44; }
    sleep 1
  done
fi

restart_template(){
  # Remove the inter-process lock only as part of the controlled restart/cleanup path.
  rm -f "$MAINTENANCE_LOCK" 2>/dev/null || true
  log "ROOT_BOOTSTRAP_MAINTENANCE_LOCK_RELEASED_V283 path=$MAINTENANCE_LOCK"
  log "ROOT_BOOTSTRAP_RESTART_TEMPLATE_V278"
  if [ "$TEMPLATE_WAS_RUNNING" = "1" ] && command -v docker >/dev/null 2>&1; then
    docker update --restart="${TEMPLATE_RESTART_POLICY:-unless-stopped}" "$TEMPLATE_CONTAINER" >/dev/null 2>&1 || true
    docker start "$TEMPLATE_CONTAINER" >/dev/null 2>&1 || true
    # v285: the coherent bootstrap already exists at this point.  Restart the
    # template in background, but do not delay package delivery while it opens
    # chainstate, reconnects, or catches up.  The next operation will query its
    # live height only when a fresh cache decision is actually required.
    log "ROOT_BOOTSTRAP_TEMPLATE_RESTART_DISPATCHED_V285 rpc_wait_skipped=1"
    return 0
  else
    $DAEMON $DATADIR_ARG -daemon >/dev/null 2>&1 || true
  fi
}
trap restart_template EXIT INT TERM ERR

log "ROOT_BOOTSTRAP_APPLY_READ_RIGHTS_AFTER_STOP"
chmod 711 /root 2>/dev/null || true
chmod 755 "$SRC" 2>/dev/null || true
chmod -R a+rX "$SRC/blocks" 2>/dev/null || true
chmod -R a+rX "$SRC/chainstate" 2>/dev/null || true
[ -d "$SRC/database" ] && chmod -R a+rX "$SRC/database" 2>/dev/null || true
find "$SRC" -maxdepth 1 -type f \
  ! -name 'wallet.dat' ! -name '.walletlock' ! -name '*.key' ! -name '*.pem' \
  -exec chmod a+r {} \; 2>/dev/null || true
chmod 600 "$SRC/wallet.dat" "$SRC/.walletlock" 2>/dev/null || true

# v282: Docker can report the container stopped a fraction before every
# LevelDB rename/unlink is fully visible through the bind mount.  Let the
# filesystem settle, then retry an rsync that returns code 24 (vanished files).
# A code 24 is never accepted as a completed snapshot: only a clean pass wins.
SNAPSHOT_SETTLE_SECONDS="${BTCZ_SNAPSHOT_SETTLE_SECONDS:-5}"
SNAPSHOT_COPY_ATTEMPTS="${BTCZ_SNAPSHOT_COPY_ATTEMPTS:-5}"
log "ROOT_BOOTSTRAP_FILESYSTEM_SETTLE_V282 seconds=$SNAPSHOT_SETTLE_SECONDS"
sync 2>/dev/null || true
sleep "$SNAPSHOT_SETTLE_SECONDS"

if [ "$TEMPLATE_WAS_RUNNING" = "1" ] && docker ps --format '{{.Names}}' 2>/dev/null | grep -qx "$TEMPLATE_CONTAINER"; then
  restart_count="$(docker inspect -f '{{.RestartCount}}' "$TEMPLATE_CONTAINER" 2>/dev/null || echo unknown)"
  started_at="$(docker inspect -f '{{.State.StartedAt}}' "$TEMPLATE_CONTAINER" 2>/dev/null || echo unknown)"
  echo "ERROR_V283: template container restarted during maintenance lock restart_count=$restart_count started_at=$started_at" >&2
  echo "HINT_V283: controller autostart must honor $MAINTENANCE_LOCK" >&2
  exit 44
fi
log "ROOT_BOOTSTRAP_TEMPLATE_REMAINED_STOPPED_V283 lock=$MAINTENANCE_LOCK"

rm -rf "$SNAP"
install -d -m 0700 -o root -g root "$SNAP"
log "ROOT_BOOTSTRAP_SNAPSHOT_START_V282 owner=root mode=0700 attempts=$SNAPSHOT_COPY_ATTEMPTS"
if command -v rsync >/dev/null 2>&1; then
  copy_ok=0
  for copy_attempt in $(seq 1 "$SNAPSHOT_COPY_ATTEMPTS"); do
    log "ROOT_BOOTSTRAP_RSYNC_ATTEMPT_V282 attempt=$copy_attempt/$SNAPSHOT_COPY_ATTEMPTS"
    set +e
    rsync -aH --numeric-ids --delete \
      --exclude='wallet.dat' --exclude='.walletlock' --exclude='*.lock' --exclude='.lock' \
      --exclude='debug.log' --exclude='db.log' --exclude='peers.dat' \
      "$SRC/" "$SNAP/"
    copy_rc=$?
    set -e
    if [ "$copy_rc" -eq 0 ]; then
      copy_ok=1
      log "ROOT_BOOTSTRAP_RSYNC_OK_V282 attempt=$copy_attempt"
      break
    fi
    if [ "$copy_rc" -eq 24 ] && [ "$copy_attempt" -lt "$SNAPSHOT_COPY_ATTEMPTS" ]; then
      log "ROOT_BOOTSTRAP_RSYNC_RETRY_V282 rc=24 attempt=$copy_attempt filesystem_still_settling=1"
      sync 2>/dev/null || true
      sleep 3
      continue
    fi
    echo "ERROR: snapshot rsync failed rc=$copy_rc attempt=$copy_attempt" >&2
    exit "$copy_rc"
  done
  [ "$copy_ok" = "1" ] || { echo "ERROR: snapshot rsync never completed cleanly" >&2; exit 24; }
else
  (cd "$SRC" && tar \
    --exclude='wallet.dat' --exclude='.walletlock' --exclude='*.lock' --exclude='.lock' \
    --exclude='debug.log' --exclude='db.log' --exclude='peers.dat' \
    -cpf - .) | tar -C "$SNAP" -xpf -
fi

# v266: use only the live RPC height captured immediately before the clean
# template shutdown. Snapshot metadata copied from the datadir may be stale.
SNAP_REPORTED_HEIGHT="$(cat "$SNAP/blockheight.txt" 2>/dev/null | tr -dc '0-9' || true)"
HEIGHT="$PRESTOP_HEIGHT"
if [ -z "$HEIGHT" ] || [ "$HEIGHT" = "unknown" ] || [ "$HEIGHT" -le 0 ] 2>/dev/null; then
  echo "ERROR: live template RPC height unavailable before snapshot; refusing to create a mislabeled bootstrap" >&2
  echo "HINT: bitcoinz-cli getblockcount must succeed against the running template before snapshot." >&2
  exit 46
fi
if [ -n "$SNAP_REPORTED_HEIGHT" ] && [ "$SNAP_REPORTED_HEIGHT" != "$HEIGHT" ]; then
  log "ROOT_BOOTSTRAP_STALE_HEIGHT_OVERRIDDEN snapshot_file=$SNAP_REPORTED_HEIGHT authoritative_rpc=$HEIGHT"
fi
printf '%s
' "$HEIGHT" > "$SNAP/blockheight.txt"
printf '%s
' "$HEIGHT" > "$SNAP/bootstrap-height.txt"
DATE_TAG="$(date -u +%Y%m%d-%H%M%S)"
BOOT_NAME="btcz-template-bootstrap-H${HEIGHT}-${DATE_TAG}.tar"
STABLE_BOOT_NAME="btcz-chain-bootstrap.tar"
BOOT_PATH="$BOOT_DIR/$BOOT_NAME"
STABLE_BOOT_PATH="$BOOT_DIR/$STABLE_BOOT_NAME"
log "ROOT_BOOTSTRAP_TAR_START name=$BOOT_NAME height=$HEIGHT"
(cd "$SNAP" && tar -cpf "$BOOT_PATH" .)
# v253: never duplicate the multi-GB bootstrap.  The public download name stays
# stable, but points to the verified height-tagged archive with a hardlink/symlink.
rm -f "$STABLE_BOOT_PATH"
ln "$BOOT_PATH" "$STABLE_BOOT_PATH" 2>/dev/null || ln -s "$BOOT_NAME" "$STABLE_BOOT_PATH"
chmod 644 "$BOOT_PATH" "$STABLE_BOOT_PATH" 2>/dev/null || true
printf '%s\n' "$BOOT_NAME" > "$BOOT_DIR/latest.txt"
printf '%s\n' "$HEIGHT" > "$BOOT_DIR/latest-height.txt"
printf '%s\n' "$STABLE_BOOT_NAME" > "$BOOT_DIR/stable.txt"
test -s "$BOOT_PATH"
test -s "$STABLE_BOOT_PATH"
cat > "$BOOT_DIR/bootstrap.env" <<ENV
HEIGHT=$HEIGHT
BOOT_NAME=$BOOT_NAME
STABLE_BOOT_NAME=$STABLE_BOOT_NAME
BOOT_PATH=$BOOT_PATH
STABLE_BOOT_PATH=$STABLE_BOOT_PATH
ENV
chmod 644 "$BOOT_DIR/bootstrap.env" 2>/dev/null || true
log "ROOT_BOOTSTRAP_CREATED_OK path=$BOOT_PATH stable=$STABLE_BOOT_PATH height=$HEIGHT link_not_copy=1"
trap - EXIT INT TERM ERR
restart_template
