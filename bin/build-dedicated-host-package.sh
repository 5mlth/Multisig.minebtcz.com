#!/usr/bin/env bash
set -euo pipefail
umask 077
# V262_PERMISSION_NORMALIZE: preserve executable script permissions in host package.
trap 'rc=$?; echo "ERROR: ${0##*/} failed at line $LINENO with rc=$rc" >&2; exit $rc' ERR

PROJECT_DIR="${BTCZ_MULTISIG_DIR:-/opt/btcz-multisig-docker}"
HOST_ID="${1:-DEDICATED_HOST}"
OUT_DIR="${2:-$PROJECT_DIR/data/packages}"
SESSION_ID="${3:-manual-session}"
HOST_SAFE="$(printf '%s' "$HOST_ID" | tr '[:lower:]' '[:upper:]' | tr -cd 'A-Z0-9_')"
[ -n "$HOST_SAFE" ] || HOST_SAFE="DEDICATED_HOST"
PKG_NAME="btcz-dedicated-host-$HOST_SAFE"
PKG_DIR="$OUT_DIR/$PKG_NAME"
BTCZ_BIN_DIR="${BTCZ_BIN_DIR:-/root/btcz-bin}"
# v197: do not let template auto-detection fail the whole build under set -e.
# The template may be absent at package-build time because the host can download
# the HTTPS bootstrap later.  Use a safe detector that always returns 0.
detect_btcz_template_dir() {
  local d
  for d in /root/.bitcoinz-template /rpc/.bitcoinz /app/.bitcoinz-template /root/.bitcoinz; do
    if [ -d "$d/blocks" ]; then
      printf '%s\n' "$d"
      return 0
    fi
  done
  return 0
}
BTCZ_TEMPLATE_DIR="${BTCZ_TEMPLATE_DIR:-$(detect_btcz_template_dir)}"
BTCZ_TEMPLATE_DIR="${BTCZ_TEMPLATE_DIR:-/root/.bitcoinz-template}"
BTCZ_PARAMS_DIR="${BTCZ_PARAMS_DIR:-$([ -d /root/.zcash-params ] && echo /root/.zcash-params || { [ -d /app/params ] && echo /app/params || echo /opt/btcz-params; })}"

mkdir -p "$OUT_DIR"

copy_dir_contents() {
  local src="$1"
  local dst="$2"
  mkdir -p "$dst"
  if command -v rsync >/dev/null 2>&1; then
    rsync -a --delete \
      --exclude '.env' --exclude '*.key' --exclude '*_deploy' --exclude '*_deploy.pub' \
      --exclude 'data' --exclude 'node_modules' --exclude '.git' \
      "$src/" "$dst/"
  else
    find "$dst" -mindepth 1 -maxdepth 1 -exec rm -rf {} + 2>/dev/null || true
    ( shopt -s dotglob nullglob; cp -a "$src"/* "$dst"/ 2>/dev/null || true )
    rm -rf "$dst/.git" "$dst/node_modules" "$dst/data" 2>/dev/null || true
    find "$dst" -name '.env' -type f -delete 2>/dev/null || true
    find "$dst" -name '*.key' -type f -delete 2>/dev/null || true
    find "$dst" -name '*_deploy' -type f -delete 2>/dev/null || true
    find "$dst" -name '*_deploy.pub' -type f -delete 2>/dev/null || true
  fi
}

copy_dir_contents_all() {
  local src="$1"
  local dst="$2"
  mkdir -p "$dst"
  if command -v rsync >/dev/null 2>&1; then
    rsync -a --delete "$src/" "$dst/"
  else
    find "$dst" -mindepth 1 -maxdepth 1 -exec rm -rf {} + 2>/dev/null || true
    ( shopt -s dotglob nullglob; cp -a "$src"/* "$dst"/ 2>/dev/null || true )
  fi
}

rm -rf "$PKG_DIR"
mkdir -p \
  "$PKG_DIR/keys" "$PKG_DIR/session" "$PKG_DIR/wireguard" "$PKG_DIR/rescue" \
  "$PKG_DIR/template" "$PKG_DIR/zcash-params" "$PKG_DIR/app" "$PKG_DIR/rescue-image" "$PKG_DIR/btcz-bin"

# Public identity material only.
cp -a "$PROJECT_DIR/keys"/*.pub "$PKG_DIR/keys/" 2>/dev/null || true

# v305: narrow root reader exports only the exact current authorized plan and SSH public keys.
# The protected rescue directory remains 0700; no recursive ACL and no stale-plan fallback.
reader="$PROJECT_DIR/bin/rescue-session-read-root.py"
if [ "$(id -u)" = 0 ]; then read_session() { "$reader" "$@"; }; else read_session() { sudo -n "$reader" "$@"; }; fi
VIEW="$(read_session view)" || { echo "ERROR: current rescue metadata unavailable" >&2; exit 20; }
CUR_SID="$(jq -er '.sessionId' <<<"$VIEW")"
[[ "$SESSION_ID" == "$CUR_SID" ]] || { echo "ERROR: requested session is not the current session" >&2; exit 20; }
read_session package | tar --no-same-owner --no-same-permissions -xf - -C "$PKG_DIR/session"
[[ "$(jq -er '.sessionId' "$PKG_DIR/session/plan.json")" == "$SESSION_ID" ]] || exit 20
[[ "$(jq -er '.dedicatedHost' "$PKG_DIR/session/start-authorized.json")" == "$HOST_SAFE" ]] || { echo "ERROR: plan authorized for another host" >&2; exit 20; }
jq -n --slurpfile p "$PKG_DIR/session/plan.json" '{sessionId:$p[0].sessionId,plan:$p[0]}' > "$PKG_DIR/session/current-session.json"
chmod 600 "$PKG_DIR/session/current-session.json"
mkdir -p "$PKG_DIR/session/inbox" "$PKG_DIR/session/logs" "$PKG_DIR/session/debug"
# v168: host package is root-only overall, but session/status.json is non-secret
# live UI state and must be writable by the keyholder user inside the SSH jail.
touch "$PKG_DIR/session/status.json" 2>/dev/null || true
chmod 755 "$PKG_DIR/session" "$PKG_DIR/session/inbox" "$PKG_DIR/session/ssh" 2>/dev/null || true
chmod 700 "$PKG_DIR/session/logs" "$PKG_DIR/session/debug" 2>/dev/null || true
chmod 600 "$PKG_DIR/session/status.json" 2>/dev/null || true

# Refuse to build a package that would be rejected by enter-privkey.sh.
if ! jq -e '((.planHash // "")|length>0) and ((.rescueMode // .type // "")|length>0) and ((.t3Source // .transactionPolicy.source // "")|length>0) and ((.t3Return // .transactionPolicy.destination // .t3Source // .transactionPolicy.source // "")|length>0)' "$PKG_DIR/session/plan.json" >/dev/null 2>&1; then
  echo "ERROR: incomplete rescue plan in package; refusing to build broken dedicated-host package." >&2
  jq '{sessionId,rescueMode,type,planHash,t3Source,t3Return,transactionPolicy}' "$PKG_DIR/session/plan.json" >&2 2>/dev/null || cat "$PKG_DIR/session/plan.json" >&2
  exit 22
fi

# v160: dedicated-host START does not call the old local controller start API,
# so reset.pin may not exist yet. Generate a per-package PIN so the remote
# keyholder session has complete transaction/PIN metadata and does not refuse.
if [ ! -s "$PKG_DIR/session/reset.pin" ]; then
  if command -v shuf >/dev/null 2>&1; then
    printf '%03d\n' "$(shuf -i 0-999 -n 1)" > "$PKG_DIR/session/reset.pin"
  else
    printf '%03d\n' "$(( ( $(date +%s) + $$ ) % 1000 ))" > "$PKG_DIR/session/reset.pin"
  fi
fi
chmod 600 "$PKG_DIR/session/reset.pin" 2>/dev/null || true

MODE="$(jq -r '.rescueMode // .mode // "unknown"' "$PKG_DIR/session/plan.json" 2>/dev/null || echo unknown)"
[ "$MODE" = "coinbase_rescue" ] && MODE="coinbase_production"
DIRECT_FAST="$(jq -r 'if ((.transactionPreview.directSpendLikely // false) == true and ((.directSpendUtxos // []) | length) > 0) then "1" else "0" end' "$PKG_DIR/session/plan.json" 2>/dev/null || echo 0)"

# Generate host env. Spendable can call the synced VPS daemon over WireGuard for rawtx/broadcast RPC.
# Coinbase production must run bitcoinzd inside the rescue container using the mounted template.
# v170: for dedicated transparent signing, generate per-package RPC credentials when
# none are supplied. These are written only to the package host.env and a helper
# script so the coordinator/template daemon can be locked to temporary credentials.
GEN_RPC_USER="${BTCZ_RPC_USER:-}"
GEN_RPC_PASSWORD="${BTCZ_RPC_PASSWORD:-}"
if [ "$MODE" != "coinbase_production" ] && [ -z "$GEN_RPC_USER" ]; then
  if command -v openssl >/dev/null 2>&1; then
    GEN_RPC_USER="btcz_rescue_$(openssl rand -hex 8)"
    GEN_RPC_PASSWORD="$(openssl rand -hex 32)"
  else
    GEN_RPC_USER="btcz_rescue_$(date +%s)_$$"
    GEN_RPC_PASSWORD="$(cat /proc/sys/kernel/random/uuid 2>/dev/null || date +%s%N)"
  fi
fi
if [ -f "$PROJECT_DIR/.env" ]; then
  set -a
  # shellcheck disable=SC1090
  . "$PROJECT_DIR/.env" 2>/dev/null || true
  set +a
fi
if [ "$MODE" = "coinbase_production" ]; then
  # v145: coinbase production must not inherit or ship VPS RPC credentials.
  # bitcoinzd runs inside the ephemeral rescue Docker and write-rpc-conf.sh
  # generates fresh localhost-only credentials per session.
  cat > "$PKG_DIR/session/host.env" <<ENV
BTCZ_RESCUE_MODE=$MODE
BTCZ_DIRECT_FAST=$DIRECT_FAST
BTCZ_RPC_PORT=1979
BTCZ_LOCAL_RPC_PORT=1979
BTCZ_PUBLIC_BASE_URL=${BTCZ_PUBLIC_BASE_URL:-https://multisig.example.invalid}
ENV
else
  # v174: transparent spendable/light mode signs with a localhost-only ephemeral
  # bitcoinzd inside the rescue Docker. Do not ship coordinator/template RPC
  # credentials into the keyholder container.
  cat > "$PKG_DIR/session/host.env" <<ENV
BTCZ_RESCUE_MODE=$MODE
BTCZ_DIRECT_FAST=$DIRECT_FAST
BTCZ_LOCAL_RPC_PORT=1979
BTCZ_PUBLIC_BASE_URL=${BTCZ_PUBLIC_BASE_URL:-https://multisig.example.invalid}
ENV
fi
chmod 600 "$PKG_DIR/session/host.env" 2>/dev/null || true

# v174: no template RPC credential helper is generated. Keyholder private keys
# must never be used against a VPS/template daemon RPC.
cat > "$PKG_DIR/NO_TEMPLATE_RPC_CREDENTIALS_V174.txt" <<TXT
v174 intentionally does not inject or require template RPC credentials for signing.
Transparent signing uses a localhost-only ephemeral bitcoinzd inside the rescue container.
Coinbase production also uses local bitcoinzd with z_shieldcoinbase inside the container.
TXT

# Include source scaffold needed to build/run the rescue image on the dedicated host.
for f in Dockerfile docker-compose.yml package.json server.js rescue-controller.js; do
  [ -f "$PROJECT_DIR/$f" ] && cp -a "$PROJECT_DIR/$f" "$PKG_DIR/app/$f"
done
for d in bin public wireguard; do
  [ -d "$PROJECT_DIR/$d" ] && copy_dir_contents "$PROJECT_DIR/$d" "$PKG_DIR/app/$d" || true
done
# v309: fail closed on a partial copy. The jail builds as a non-root user;
# root-owned 0750 source was unreadable and the old copy swallowed that error.
copy_rescue_image() {
  local src="$1" dst="$2" req
  for req in Dockerfile bin/entrypoint.sh bin/rescue-watchdog.sh bin/ensure-bitcoinzd.sh bin/direct-fast-sign.sh bin/shamir-recovery.py bin/shamir-flow.sh bin/keyholder-review.sh; do
    if [ ! -f "$src/$req" ] || [ ! -r "$src/$req" ] || [ ! -s "$src/$req" ]; then
      echo "RESCUE_IMAGE_SOURCE_UNREADABLE: $req" >&2
      return 49
    fi
  done
  if ! cp -a "$src/." "$dst/"; then
    echo "RESCUE_IMAGE_COPY_FAILED" >&2
    return 49
  fi
  for req in Dockerfile bin/entrypoint.sh bin/rescue-watchdog.sh bin/ensure-bitcoinzd.sh bin/direct-fast-sign.sh bin/shamir-recovery.py bin/shamir-flow.sh bin/keyholder-review.sh; do
    if ! cmp -s "$src/$req" "$dst/$req"; then
      echo "RESCUE_IMAGE_COPY_INVALID: $req" >&2
      return 49
    fi
  done
}
copy_rescue_image "$PROJECT_DIR/rescue-image" "$PKG_DIR/rescue-image" || exit $?

# Include BTCZ binaries. v175 makes these mandatory and auto-stages them
# from host-mounted sources when available. No private key is ever sent to a
# template/coordinator RPC; signing/coinbase handling uses local bitcoinzd.
# Typical source on the VPS: /home/node/bitcoinz/src/{bitcoinzd,bitcoinz-cli}
# Shared target mounted by compose: /root/btcz-bin -> /app/btcz-bin
if [ ! -x "$PROJECT_DIR/btcz-bin/bitcoinzd" ] || [ ! -x "$PROJECT_DIR/btcz-bin/bitcoinz-cli" ]; then
  if [ -x "$PROJECT_DIR/bin/update-binaries-controller.sh" ] && [ -x "/host-binaries/bitcoinzd" ] && [ -x "/host-binaries/bitcoinz-cli" ]; then
    echo "INFO: staging BTCZ binaries from /host-binaries into $PROJECT_DIR/btcz-bin" >&2
    BTCZ_BIN_TARGET_DIR="$PROJECT_DIR/btcz-bin" "$PROJECT_DIR/bin/update-binaries-controller.sh" >&2 || true
  fi
fi
FOUND_BTCZ_BIN=""
for cand in "$PROJECT_DIR/btcz-bin" "$BTCZ_BIN_DIR" /root/btcz-bin /opt/btcz-bin /usr/local/bin /usr/bin /home/node/bitcoinz/src; do
  if [ -x "$cand/bitcoinzd" ] && [ -x "$cand/bitcoinz-cli" ]; then FOUND_BTCZ_BIN="$cand"; break; fi
done
if [ -z "$FOUND_BTCZ_BIN" ]; then
  echo "ERROR: BTCZ binaries missing; package not built." >&2
  echo "Need executable bitcoinzd and bitcoinz-cli in one of:" >&2
  echo "  $PROJECT_DIR/btcz-bin" >&2
  echo "  $BTCZ_BIN_DIR" >&2
  echo "  /root/btcz-bin" >&2
  echo "  /home/node/bitcoinz/src" >&2
  echo "Fix on VPS host, then rebuild:" >&2
  echo "  mkdir -p /root/btcz-bin" >&2
  echo "  cp /root/btcz-bin/bitcoinzd /root/btcz-bin/bitcoinz-cli /root/btcz-bin/" >&2
  echo "  chmod 755 /root/btcz-bin/bitcoinzd /root/btcz-bin/bitcoinz-cli" >&2
  exit 41
fi
mkdir -p "$PKG_DIR/btcz-bin"
cp -a "$FOUND_BTCZ_BIN/bitcoinzd" "$FOUND_BTCZ_BIN/bitcoinz-cli" "$PKG_DIR/btcz-bin/"
chmod 755 "$PKG_DIR/btcz-bin/bitcoinzd" "$PKG_DIR/btcz-bin/bitcoinz-cli" 2>/dev/null || true
sha256sum "$PKG_DIR/btcz-bin/bitcoinzd" "$PKG_DIR/btcz-bin/bitcoinz-cli" > "$PKG_DIR/btcz-bin/SHA256SUMS" 2>/dev/null || true
{
  echo "BTCZ binaries embedded at $(date -u +%Y-%m-%dT%H:%M:%SZ)"
  echo "source=$FOUND_BTCZ_BIN"
  "$PKG_DIR/btcz-bin/bitcoinzd" --version 2>&1 | head -5 || true
  "$PKG_DIR/btcz-bin/bitcoinz-cli" --version 2>&1 | head -5 || true
} > "$PKG_DIR/btcz-bin/VERSION.txt" 2>/dev/null || true

# v179: keep host package lightweight. Do not embed the huge zcash params
# in every upload. start-host.sh will reuse the host cache or fetch once, then
# mount zcash-params read-only into the rescue container.
mkdir -p "$PKG_DIR/zcash-params"
cat > "$PKG_DIR/zcash-params/README_PARAMS_HOST_CACHE_V183.txt" <<PARAMTXT
v186 does not embed zcash params in the package to avoid ~1GB uploads.
On the dedicated host, start-host.sh will use one of:
  /opt/btcz-rescue-host/zcash-params
  /root/.zcash-params
or it will run bitcoinz-fetch-params / zcutil/fetch-params.sh once when available.
PARAMTXT

# v179: keep uploads light. Do NOT embed blockchain template automatically, even
# for coinbase mode. The VPS will stop/snapshot/sync the template to the host over
# WireGuard at START, and start-host.sh copies ../template-cache/.bitcoinz into
# ./template if needed. Set BTCZ_INCLUDE_TEMPLATE=1 only for fully offline tests.
if [ "${BTCZ_INCLUDE_TEMPLATE:-0}" = "1" ]; then
  if [ -d "$BTCZ_TEMPLATE_DIR/blocks" ]; then
    if command -v rsync >/dev/null 2>&1; then rsync -aH --numeric-ids --delete \
      --exclude='wallet.dat' --exclude='.walletlock' --exclude='*.lock' --exclude='.lock' \
      --exclude='debug.log' --exclude='db.log' --exclude='peers.dat' \
      "$BTCZ_TEMPLATE_DIR/" "$PKG_DIR/template/"; else copy_dir_contents_all "$BTCZ_TEMPLATE_DIR" "$PKG_DIR/template"; rm -f "$PKG_DIR/template/wallet.dat" "$PKG_DIR/template/.walletlock" "$PKG_DIR/template/peers.dat" "$PKG_DIR/template/debug.log" "$PKG_DIR/template/db.log" 2>/dev/null || true; fi
    (cat "$BTCZ_TEMPLATE_DIR/blockheight.txt" 2>/dev/null || true) > "$PKG_DIR/template/blockheight.txt" 2>/dev/null || true
  else
    cat > "$PKG_DIR/template/README_TEMPLATE_REQUIRED.txt" <<TXT
Coinbase production requires a synced BitcoinZ template at package build time.
Expected: $BTCZ_TEMPLATE_DIR with blocks/ present.
Set BTCZ_TEMPLATE_DIR=/path/to/.bitcoinz-template and rebuild.
TXT
  fi
else
  cat > "$PKG_DIR/template/README_SPENDABLE_LIGHT_MODE.txt" <<TXT
v182 package does not embed blockchain template by default.
At START, remote-host-orchestrator.sh sync-template creates a coherent VPS snapshot and pushes it to ../template-cache/.bitcoinz over WireGuard.
start-host.sh then copies that cache into ./template when coinbase/local daemon mode needs it.
TXT
fi

cat > "$PKG_DIR/README_DEDICATED_HOST.md" <<README
# BTCZ Dedicated Rescue Host Package v211

Host: $HOST_SAFE
Session: $SESSION_ID
Mode detected: $MODE
Direct fast/spendable likely: $DIRECT_FAST

v211: transparent Overwinter signing and z_shieldcoinbase both require a synced host template/bootstrap before local daemon start.

This package is deployed from the VPS coordinator over WireGuard.

## v182 lightweight params

The package does not embed heavy zcash params by default. `start-host.sh` reuses/fetches params once on the dedicated host and mounts them read-only into `/root/.zcash-params`.


## v147 execution model

### Transparent spendable
- Lightweight dedicated host.
- Raw tx creation is forced Overwinter: `createrawtransaction inputs outputs 0 expiryheight`.
- A synced blockchain/template bootstrap is required so expiry height and Overwinter rules are valid.
- BTCZ private keys are entered only inside the rescue Docker.
- The controller/node RPC is used only to broadcast the final signed hex.

### Coinbase production
- The BitcoinZ daemon and wallet runtime must live inside the ephemeral rescue Docker.
- A clean synced blockchain snapshot is mounted into the container as /template.
- The container copies the template into its own internal datadir.
- Keyholders enter the 3 BTCZ private keys only inside this Docker SSH jail.
- The wallet imports the 3 keys, creates a z-temp address, runs `z_shieldcoinbase`, then `z_sendmany` back to the transparent T3 return/source.
- After completion, stop-host/cleanup-host destroys containers and volumes.

The native host should retain only WireGuard, Docker, and this deployed package. Runtime is isolated in the rescue Docker volume mounted at /root/.bitcoinz so bitcoinzd and bitcoinz-cli use the same default root datadir.
README

cat > "$PKG_DIR/docker-compose.yml" <<'COMPOSE'
services:
  btcz-rescue-session:
    build: ./rescue-image
    image: btcz-dedicated-rescue-session:local
    container_name: btcz-dedicated-rescue-session
    restart: unless-stopped
    env_file:
      - ./session/host.env
    environment:
      SESSION_DIR: /session
      BTCZ_DATADIR: /root/.bitcoinz
      BTCZ_CLI: /btcz-bin/bitcoinz-cli
      BTCZD: /btcz-bin/bitcoinzd
      BTCZ_BOOTSTRAP_REQUIRED: "1"
      BTCZ_DEDICATED_RESCUE_HOST: "1"
    shm_size: 64m
    volumes:
      - ./session:/session
      - ./keys:/keys:ro
      - ./btcz-bin:/btcz-bin:ro
      - ./zcash-params:/root/.zcash-params:ro
      - rescue-runtime:/root/.bitcoinz
    ports:
      - "127.0.0.1:2222:22"
volumes:
  rescue-runtime:
COMPOSE

cat > "$PKG_DIR/start-host.sh" <<'EOSH'
#!/usr/bin/env bash
set -euo pipefail
trap 'rc=$?; echo "ERROR: ${0##*/} failed at line $LINENO with rc=$rc" >&2; exit $rc' ERR
cd "$(dirname "$0")"
command -v jq >/dev/null || { echo "HOST_DEPENDENCY_MISSING: install jq on the Rescue Host" >&2; exit 86; }
# v309: refuse an incomplete image before touching any session or volume.
for req in rescue-image/bin/shamir-recovery.py rescue-image/bin/shamir-flow.sh rescue-image/bin/keyholder-review.sh; do
  if [ ! -s "$req" ] || [ ! -r "$req" ]; then
    echo "RESCUE_IMAGE_SOURCE_UNREADABLE: $req" >&2
    exit 49
  fi
done
SID="$(jq -er '.sessionId' session/plan.json)"
[[ "$SID" =~ ^rescue-[0-9]+-[a-f0-9]{8}$ ]] || exit 93
export COMPOSE_PROJECT_NAME="btcz-$SID"
if docker ps -a --format '{{.Names}}' | grep -Fxq btcz-dedicated-rescue-session; then
  echo "EXISTING_RESCUE_CONTAINER: refusing to overwrite." >&2; exit 93
fi

if docker volume ls --format '{{.Name}}' | grep -Fxq "${COMPOSE_PROJECT_NAME}_rescue-runtime"; then
  echo "EXISTING_SESSION_VOLUME: refusing to overwrite wallet." >&2; exit 93
fi
if [ -e session/shamir-manifest.json ] && [ ! -e session/shamir-settled ]; then
  echo "V303_PROTECTED_WALLET: recovery pending; do not remove Docker volumes." >&2
  exit 93
fi
params_ready(){
  local d="${1:-zcash-params}"
  [ -s "$d/sapling-spend.params" ] && [ -r "$d/sapling-spend.params" ] && [ -s "$d/sapling-output.params" ] && [ -r "$d/sapling-output.params" ]
}
copy_params_from(){
  local src="$1" file
  [ -d "$src" ] && params_ready "$src" || return 1
  echo "Copying BTCZ/Zcash params from $src into package zcash-params/ ..."
  mkdir -p zcash-params || return 1
  chmod 755 zcash-params || return 1
  # README files are not parameters; never copy them from the host cache.
  for file in sapling-spend.params sapling-output.params sprout-groth16.params sprout-proving.key sprout-verifying.key; do
    if [ -e "$src/$file" ] || [ -L "$src/$file" ]; then
      [ -f "$src/$file" ] && [ ! -L "$src/$file" ] && [ -s "$src/$file" ] && [ -r "$src/$file" ] || return 1
      install -m 644 -- "$src/$file" "zcash-params/$file" || return 1
    fi
  done
  params_ready zcash-params
}
# v168: repair host-side bind-mount permissions before Docker starts.
mkdir -p session inbox session/inbox session/logs session/debug 2>/dev/null || true
rm -rf inbox 2>/dev/null || true
# v253: before any new start, erase stale keyholder material/state from a
# retained or previously deployed host package.  Plan/bootstrap are preserved.
rm -rf session/inbox/* session/keys session/keyholders 2>/dev/null || true
rm -f session/opids.json session/txids.json session/debug-retained.json session/ztemp.addr session/z_balance.txt session/z_after_return_balance.txt session/direct-final.hex session/direct-signed*.json session/broadcast_error.json 2>/dev/null || true
chmod 755 session session/inbox 2>/dev/null || true
touch session/status.json 2>/dev/null || true
chmod 600 session/status.json 2>/dev/null || true
chmod 700 session/logs session/debug 2>/dev/null || true
if command -v jq >/dev/null 2>&1; then
  tmp="session/status.json.v253.tmp"
  jq '.phase="ready_for_keys" | .keyholders={"k1":"-","k2":"-","k3":"-"} | .opids=[] | .txids=[] | .terminalLog=[] | .debugRetained=false | .debugReason="" | .purgeAllowed=false | .updatedAt=(now|todate)' session/status.json > "$tmp" 2>/dev/null && mv "$tmp" session/status.json || rm -f "$tmp"
fi
echo "BTCZ dedicated rescue host package v260"
echo "Working dir: $(pwd)"
echo "Checking WireGuard..."
(wg show 2>/dev/null || true)
echo "Checking Docker..."
docker --version
(docker compose version 2>/dev/null || docker-compose --version 2>/dev/null || true)
echo "Checking package mode..."
MODE="$(jq -r '.rescueMode // .mode // empty' session/plan.json 2>/dev/null || true)"
if [ -z "$MODE" ] || [ "$MODE" = "null" ]; then
  MODE="$(jq -r '.plan.rescueMode // .plan.mode // empty' session/current-session.json 2>/dev/null || true)"
fi
if [ -z "$MODE" ] || [ "$MODE" = "null" ]; then MODE="unknown"; fi
[ "$MODE" = "coinbase_rescue" ] && MODE="coinbase_production"
echo "Mode: $MODE"
# v174: both transparent direct signing and coinbase production require local
# bitcoinzd/bitcoinz-cli inside the rescue Docker. No private key is sent to a
# template/coordinator RPC.
if [ ! -x btcz-bin/bitcoinzd ] || [ ! -x btcz-bin/bitcoinz-cli ]; then
  echo "ERROR: v177 requires btcz-bin/bitcoinzd and btcz-bin/bitcoinz-cli." >&2
  echo "Rebuild with BTCZ_BIN_DIR=/path/to/btcz-bin or place binaries in ./btcz-bin." >&2
  exit 41
fi
# v181: local bitcoinzd cannot start unless real Sapling params exist.
# A README placeholder is NOT enough. Keep uploads light, but cache/fetch once on host.
mkdir -p zcash-params
if ! params_ready zcash-params; then
  find zcash-params -maxdepth 1 -type f -name 'README_PARAMS_*' -delete 2>/dev/null || true
  for src in ../zcash-params /opt/btcz-rescue-host/zcash-params /root/.zcash-params /opt/btcz-params /opt/zcash-params; do
    copy_params_from "$src" && break || true
  done
fi
if ! params_ready zcash-params; then
  if command -v bitcoinz-fetch-params >/dev/null 2>&1; then
    echo "Fetching BTCZ params with bitcoinz-fetch-params ..."
    HOME=/root bitcoinz-fetch-params || true
  elif [ -x ./zcutil/fetch-params.sh ]; then
    echo "Fetching BTCZ params with ./zcutil/fetch-params.sh ..."
    HOME=/root ./zcutil/fetch-params.sh || true
  elif [ -x /usr/local/bin/bitcoinz-fetch-params ]; then
    echo "Fetching BTCZ params with /usr/local/bin/bitcoinz-fetch-params ..."
    HOME=/root /usr/local/bin/bitcoinz-fetch-params || true
  fi
  copy_params_from /root/.zcash-params || true
fi
if ! params_ready zcash-params; then
  echo "ERROR: BTCZ/Zcash params missing; local bitcoinzd would fail." >&2
  echo "Required files:" >&2
  echo "  sapling-spend.params" >&2
  echo "  sapling-output.params" >&2
  echo "Fix once on dedicated host, then restart:" >&2
  echo "  bitcoinz-fetch-params" >&2
  echo "or run the VPS sync-template flow, which copies /root/.zcash-params to /opt/btcz-rescue-host/zcash-params over WireGuard." >&2
  exit 43
fi
# The verified WireGuard cache normally already contains these files. Populate
# only missing cache entries (e.g. local fetch), never recopy README files.
mkdir -p ../zcash-params 2>/dev/null || true
for file in sapling-spend.params sapling-output.params sprout-groth16.params sprout-proving.key sprout-verifying.key; do
  if [ -f "zcash-params/$file" ] && [ ! -L "zcash-params/$file" ]; then
    chmod 644 "zcash-params/$file"
    if [ ! -s "../zcash-params/$file" ]; then
      install -m 644 -- "zcash-params/$file" "../zcash-params/$file" || echo "WARN: could not populate host params cache: $file" >&2
    fi
  fi
done
chmod 755 zcash-params
echo "BTCZ/Zcash params: OK ($(find zcash-params -maxdepth 1 -type f | wc -l | tr -d ' ') files)"
# v207: all production signing modes require a synced chain template.
# Transparent T3 spendable uses Overwinter expiryheight, so an empty/local-only
# daemon is no longer acceptable. z_shieldcoinbase obviously also requires it.
mode_requires_template(){
  return 0
}
TEMPLATE_CACHE="../template-cache/.bitcoinz"
mkdir -p "$TEMPLATE_CACHE" template
copy_template_from(){
  local src="$1"
  [ -d "$src/blocks" ] || return 1
  echo "Copying blockchain template from $src into host template cache ..."
  mkdir -p "$TEMPLATE_CACHE"
  if command -v rsync >/dev/null 2>&1; then
    rsync -aH --numeric-ids --delete \
      --exclude='wallet.dat' --exclude='.walletlock' --exclude='*.lock' --exclude='.lock' \
      --exclude='debug.log' --exclude='db.log' --exclude='peers.dat' \
      "$src/" "$TEMPLATE_CACHE/"
  else
    cp -a "$src/." "$TEMPLATE_CACHE/"
    rm -f "$TEMPLATE_CACHE/wallet.dat" "$TEMPLATE_CACHE/.walletlock" "$TEMPLATE_CACHE/peers.dat" "$TEMPLATE_CACHE/debug.log" "$TEMPLATE_CACHE/db.log" 2>/dev/null || true
    find "$TEMPLATE_CACHE" -name '*.lock' -delete 2>/dev/null || true
  fi
}
fetch_https_template_bootstrap(){
  local base latest name url tmp local_tar
  base="${BTCZ_PUBLIC_BASE_URL:-${PUBLIC_BASE_URL:-https://multisig.example.invalid}}"
  mkdir -p "$TEMPLATE_CACHE" ../incoming
  name="btcz-chain-bootstrap.tar"

  # v235: before any HTTPS/wireguard transfer, reuse the coordinator/local
  # bootstrap tar when it is already present.  This keeps the coinbase flow
  # moving without re-downloading/re-uploading the multi-GB bootstrap.
  for local_tar in \
    "${BTCZ_LOCAL_BOOTSTRAP_TAR:-}" \
    "../data/bootstrap/$name" \
    "data/bootstrap/$name" \
    "/opt/btcz-multisig-docker/data/bootstrap/$name" \
    "/app/data/bootstrap/$name"; do
    [ -n "$local_tar" ] || continue
    if [ -s "$local_tar" ]; then
      echo "LOCAL_TEMPLATE_BOOTSTRAP_REUSE_OK path=$local_tar"
      mkdir -p ../incoming
      # v255: keep a stable tar on the host keyholder and unpack it inside the
      # rescue Docker. Do not depend on /template -> /root/.bitcoinz copying.
      if [ "$local_tar" != "../incoming/$name" ]; then
        ln -f "$local_tar" "../incoming/$name" 2>/dev/null || cp -f "$local_tar" "../incoming/$name"
      fi
      rm -rf "$TEMPLATE_CACHE"/*
      tar -C "$TEMPLATE_CACHE" -xpf "../incoming/$name"
      test -d "$TEMPLATE_CACHE/blocks"
      echo "LOCAL_TEMPLATE_BOOTSTRAP_OK name=$name tar=../incoming/$name"
      return 0
    fi
  done

  # v211/v234: HTTPS fallback only; use resume so a cut connection can continue.
  url="${base%/}/bootstrap/$name"
  tmp="../incoming/$name"
  echo "Template cache missing; trying HTTPS bootstrap tar: $url"
  if command -v wget >/dev/null 2>&1; then
    LC_ALL=C wget -c --progress=bar:force:noscroll --timeout=30 --tries=0 -O "$tmp" "$url" || rm -f "$tmp"
  elif command -v curl >/dev/null 2>&1; then
    LC_ALL=C curl -fL -C - --retry 999 --retry-delay 5 --connect-timeout 30 --progress-bar -o "$tmp" "$url" || rm -f "$tmp"
  else
    echo "WARN: wget/curl missing; cannot fetch HTTPS bootstrap." >&2
    return 1
  fi
  if [ ! -s "$tmp" ]; then
    latest="${base%/}/bootstrap/latest.txt"
    echo "Stable tar missing; trying HTTPS bootstrap latest: $latest"
    if command -v wget >/dev/null 2>&1; then
      name="$(wget -qO- "$latest" 2>/dev/null | head -1 | tr -d '
' || true)"
    else
      name="$(curl -fsL "$latest" 2>/dev/null | head -1 | tr -d '
' || true)"
    fi
    [ -n "$name" ] || return 1
    case "$name" in *..*|/*|'') return 1 ;; esac
    url="${base%/}/bootstrap/$name"
    tmp="../incoming/$name"
    echo "Downloading HTTPS template bootstrap: $url"
    if command -v wget >/dev/null 2>&1; then LC_ALL=C wget -c --progress=bar:force:noscroll --timeout=30 --tries=0 -O "$tmp" "$url"; else LC_ALL=C curl -fL -C - --retry 999 --retry-delay 5 --connect-timeout 30 --progress-bar -o "$tmp" "$url"; fi
  fi
  rm -rf "$TEMPLATE_CACHE"/*
  tar -C "$TEMPLATE_CACHE" -xpf "$tmp"
  test -d "$TEMPLATE_CACHE/blocks"
  # v255: keep stable host tar for docker cp + resumable future downloads.
  if [ "$tmp" != "../incoming/btcz-chain-bootstrap.tar" ]; then
    ln -f "$tmp" "../incoming/btcz-chain-bootstrap.tar" 2>/dev/null || cp -f "$tmp" "../incoming/btcz-chain-bootstrap.tar"
  fi
  echo "HTTPS_TEMPLATE_BOOTSTRAP_OK name=$name tar=../incoming/btcz-chain-bootstrap.tar"
}
ensure_stable_bootstrap_tar(){
  # v256: the rescue Docker must receive one stable host tar and unpack it
  # directly into its private /root/.bitcoinz runtime.  Never mount the host
  # template cache as the daemon datadir and never copy wallet.dat into the tar.
  BOOTSTRAP_TAR="../incoming/btcz-chain-bootstrap.tar"
  mkdir -p "../incoming"
  [ -d "$TEMPLATE_CACHE/blocks" ] || { echo "ERROR: cannot build host bootstrap tar; missing $TEMPLATE_CACHE/blocks" >&2; return 1; }
  [ -d "$TEMPLATE_CACHE/chainstate" ] || { echo "ERROR: cannot build host bootstrap tar; missing $TEMPLATE_CACHE/chainstate" >&2; return 1; }

  needs_rebuild=0
  if [ ! -s "$BOOTSTRAP_TAR" ]; then
    needs_rebuild=1
    echo "BOOTSTRAP_HOST_TAR_MISSING: will build from $TEMPLATE_CACHE"
  elif ! tar -tf "$BOOTSTRAP_TAR" 2>/dev/null | grep -Eq '(^|[.]/)blocks(/|$)'; then
    needs_rebuild=1
    echo "BOOTSTRAP_HOST_TAR_INVALID_NO_BLOCKS: rebuilding $BOOTSTRAP_TAR"
  elif ! tar -tf "$BOOTSTRAP_TAR" 2>/dev/null | grep -Eq '(^|[.]/)chainstate(/|$)'; then
    needs_rebuild=1
    echo "BOOTSTRAP_HOST_TAR_INVALID_NO_CHAINSTATE: rebuilding $BOOTSTRAP_TAR"
  fi

  if [ "$needs_rebuild" = "1" ]; then
    abs_dir="$(cd "$(dirname "$BOOTSTRAP_TAR")" && pwd)"
    abs_tar="$abs_dir/$(basename "$BOOTSTRAP_TAR")"
    tmp="$abs_tar.tmp.$$"
    rm -f "$tmp"
    echo "BOOTSTRAP_HOST_TAR_BUILD_START source=$TEMPLATE_CACHE tar=$BOOTSTRAP_TAR"
    ( cd "$TEMPLATE_CACHE" && tar \
        --exclude='./wallet.dat' --exclude='wallet.dat' \
        --exclude='./wallet.dat.*' --exclude='wallet.dat.*' \
        --exclude='./.walletlock' --exclude='.walletlock' \
        --exclude='./debug.log' --exclude='debug.log' \
        --exclude='./db.log' --exclude='db.log' \
        --exclude='./peers.dat' --exclude='peers.dat' \
        --exclude='./banlist.dat' --exclude='banlist.dat' \
        --exclude='./.lock' --exclude='.lock' \
        -cpf "$tmp" . )
    test -s "$tmp"
    mv -f "$tmp" "$abs_tar"
    chmod 600 "$abs_tar" 2>/dev/null || true
    echo "BOOTSTRAP_HOST_TAR_BUILD_OK path=$BOOTSTRAP_TAR bytes=$(stat -c%s "$BOOTSTRAP_TAR" 2>/dev/null || wc -c < "$BOOTSTRAP_TAR")"
  else
    echo "BOOTSTRAP_HOST_TAR_REUSE_OK path=$BOOTSTRAP_TAR bytes=$(stat -c%s "$BOOTSTRAP_TAR" 2>/dev/null || wc -c < "$BOOTSTRAP_TAR")"
  fi

  # v258: validate the tar explicitly and never fail silently after BUILD_OK.
  # Some hosts run with set -e/pipefail, so bare `tar|grep` made Step 8 exit
  # immediately after BOOTSTRAP_HOST_TAR_BUILD_OK without showing the reason.
  local list_file="../incoming/bootstrap-tar-list.txt"
  if ! tar -tf "$BOOTSTRAP_TAR" > "$list_file" 2>"../incoming/bootstrap-tar-validate.err"; then
    echo "BOOTSTRAP_HOST_TAR_VALIDATE_FAILED tar_list_failed path=$BOOTSTRAP_TAR err=../incoming/bootstrap-tar-validate.err" >&2
    return 1
  fi
  if ! grep -Eq '^(\./)?blocks(/|$)' "$list_file"; then
    echo "BOOTSTRAP_HOST_TAR_VALIDATE_FAILED missing_blocks path=$BOOTSTRAP_TAR list=$list_file" >&2
    return 1
  fi
  if ! grep -Eq '^(\./)?chainstate(/|$)' "$list_file"; then
    echo "BOOTSTRAP_HOST_TAR_VALIDATE_FAILED missing_chainstate path=$BOOTSTRAP_TAR list=$list_file" >&2
    return 1
  fi
  echo "BOOTSTRAP_HOST_TAR_VALIDATE_OK path=$BOOTSTRAP_TAR list=$list_file"
}

if [ ! -d "$TEMPLATE_CACHE/blocks" ]; then
  for src in /rpc/.bitcoinz /app/.bitcoinz-template /root/.bitcoinz-template /root/.bitcoinz; do
    copy_template_from "$src" && break || true
  done
fi
if [ ! -d "$TEMPLATE_CACHE/blocks" ] && mode_requires_template "$MODE"; then
  fetch_https_template_bootstrap || true
fi
if [ ! -d "$TEMPLATE_CACHE/blocks" ]; then
  echo "ERROR: synced template/blocks missing; v221 requires a synced chain template for transparent Overwinter and z_shieldcoinbase flows." >&2
  echo "Expected one of: ../template-cache/.bitcoinz, /root/.bitcoinz-template, /root/.bitcoinz, or HTTPS /bootstrap/latest.txt." >&2
  echo "Run the VPS start/deploy flow again so remote-host-orchestrator publishes and downloads the HTTPS bootstrap." >&2
  exit 42
fi
# v253: show and validate host template/bootstrap status before Docker starts.
# Do not let a height=unknown bootstrap produce a low-height host chain.
ensure_stable_bootstrap_tar
LOCAL_TEMPLATE_HEIGHT="$(cat "$TEMPLATE_CACHE/bootstrap-height.txt" "$TEMPLATE_CACHE/blockheight.txt" 2>/dev/null | head -1 | tr -dc '0-9' || true)"
if [ -z "$LOCAL_TEMPLATE_HEIGHT" ] && [ -x btcz-bin/bitcoinz-cli ]; then
  LOCAL_TEMPLATE_HEIGHT="$(btcz-bin/bitcoinz-cli -datadir=$(cd "$TEMPLATE_CACHE" && pwd) getblockcount 2>/dev/null | tr -dc '0-9' || true)"
fi
[ -n "$LOCAL_TEMPLATE_HEIGHT" ] || LOCAL_TEMPLATE_HEIGHT="unknown"
echo "HOST_TEMPLATE_READY height=$LOCAL_TEMPLATE_HEIGHT cache=$TEMPLATE_CACHE bootstrap_tar=../incoming/btcz-chain-bootstrap.tar blocks=$(test -d "$TEMPLATE_CACHE/blocks" && echo yes || echo no) chainstate=$(test -d "$TEMPLATE_CACHE/chainstate" && echo yes || echo no)"
if [ "$LOCAL_TEMPLATE_HEIGHT" = "unknown" ] || [ "$LOCAL_TEMPLATE_HEIGHT" -le 0 ] 2>/dev/null; then
  echo "ERROR: host template/bootstrap height is unknown. Refusing to start rescue docker with an unvalidated bootstrap." >&2
  echo "Check ../template-cache/.bitcoinz/bootstrap-height.txt or rebuild the VPS bootstrap from a synced template." >&2
  exit 47
fi
printf '%s\n' "$LOCAL_TEMPLATE_HEIGHT" > "$TEMPLATE_CACHE/bootstrap-height.txt" 2>/dev/null || true
echo "Starting dedicated rescue Docker v260 with streamed host-tar bootstrap extraction and strict rescue-bin validation..."
# v306: never remove unknown containers or generic runtime volumes.
if docker ps -a --format '{{.Names}}' | grep -Fxq btcz-dedicated-rescue-session; then
  echo "EXISTING_RESCUE_CONTAINER: review or quarantine before starting." >&2; exit 93
fi
if docker volume ls --format '{{.Name}}' | grep -Fxq "${COMPOSE_PROJECT_NAME}_rescue-runtime"; then
  echo "EXISTING_SESSION_VOLUME: refusing to overwrite wallet." >&2; exit 93
fi
# v260: host-side package preflight before docker build.  The previous failure
# looked like ensure-bitcoinzd.sh was missing, but the validation message grouped
# three possible failures together.  Fail with the exact missing path and never
# build/start an image from an incomplete package.
echo "HOST_PACKAGE_PREFLIGHT_V260"
for req in \
  "rescue-image/bin/ensure-bitcoinzd.sh" \
  "rescue-image/bin/entrypoint.sh" \
  "rescue-image/bin/rescue-watchdog.sh" \
  "rescue-image/bin/direct-fast-sign.sh" \
  "btcz-bin/bitcoinzd" \
  "btcz-bin/bitcoinz-cli"; do
  if [ ! -f "$req" ]; then
    echo "HOST_PACKAGE_PREFLIGHT_FAILED missing=$req" >&2
    echo "Current directory: $(pwd)" >&2
    find rescue-image/bin btcz-bin -maxdepth 2 -type f -ls 2>/dev/null || true
    exit 49
  fi
  chmod 750 "$req" 2>/dev/null || chmod +x "$req" 2>/dev/null || true
  if [ ! -x "$req" ]; then
    echo "HOST_PACKAGE_PREFLIGHT_FAILED not_executable=$req" >&2
    ls -la "$req" >&2 || true
    exit 49
  fi
done
echo "HOST_PACKAGE_PREFLIGHT_OK_V260 ensure=$(ls -l rescue-image/bin/ensure-bitcoinzd.sh | awk '{print $1,$3,$4,$9}') btczd=$(ls -l btcz-bin/bitcoinzd | awk '{print $1,$5,$9}')"
# v238+: still force a clean image so old entrypoints/flows cannot survive.
if docker compose version >/dev/null 2>&1; then
  docker image rm -f btcz-dedicated-rescue-session:local >/dev/null 2>&1 || true
  docker compose build --no-cache --pull
  docker compose up -d --force-recreate --remove-orphans
else
  docker image rm -f btcz-dedicated-rescue-session:local >/dev/null 2>&1 || true
  docker-compose build --no-cache --pull
  docker-compose up -d --force-recreate --remove-orphans
fi

# v256: The bootstrap tar lives on the host keyholder. Push that single tar into
# the ephemeral rescue Docker and unpack it directly into /root/.bitcoinz before
# bitcoinzd is allowed to start. No host template directory is mounted as
# /root/.bitcoinz, so wallet.dat/private keys cannot sync back to the host.
BOOTSTRAP_TAR="../incoming/btcz-chain-bootstrap.tar"
if [ ! -s "$BOOTSTRAP_TAR" ]; then
  echo "ERROR: stable bootstrap tar missing on host keyholder: $BOOTSTRAP_TAR" >&2
  echo "Expected the HTTPS/local bootstrap stage to keep this file for docker extraction." >&2
  exit 48
fi
echo "BOOTSTRAP_HOST_TAR_V259 path=$BOOTSTRAP_TAR bytes=$(stat -c%s "$BOOTSTRAP_TAR" 2>/dev/null || wc -c < "$BOOTSTRAP_TAR")"
echo "Streaming bootstrap tar into rescue Docker and unpacking into /root/.bitcoinz ..."
printf 'BTCZ_HOST_STREAM_SIZE_BYTES=%s\n' "$(stat -c%s "$BOOTSTRAP_TAR")"

# v257: do not docker cp the 8GB tar into the container first. That needs extra
# space and can fail/timeout before extraction. Stream the tar from the host
# keyholder directly into tar running inside the rescue container.
LC_ALL=C dd if="$BOOTSTRAP_TAR" bs=1M status=progress | docker exec -i btcz-dedicated-rescue-session sh -lc '  set -e;   SESSION_DIR="${SESSION_DIR:-/session}"; DATADIR="${BTCZ_DATADIR:-/root/.bitcoinz}";   mkdir -p "$SESSION_DIR/logs" "$DATADIR";   rm -f "$SESSION_DIR/.bootstrap-extracted";   (/btcz-bin/bitcoinz-cli stop >/dev/null 2>&1 || true); pkill -x bitcoinzd >/dev/null 2>&1 || true; sleep 2;   rm -rf "$DATADIR/blocks" "$DATADIR/chainstate" "$DATADIR/database";   rm -f "$DATADIR/.lock" "$DATADIR/.walletlock" "$DATADIR/debug.log" "$DATADIR/db.log";   mkdir -p "$DATADIR";   echo "BOOTSTRAP_DOCKER_STREAM_EXTRACT_START source=stdin target=$DATADIR" | tee -a "$SESSION_DIR/logs/bootstrap-extract.log";   tar -C "$DATADIR" -xpf -;   test -d "$DATADIR/blocks" || { echo "BOOTSTRAP_DOCKER_EXTRACT_FAILED missing_blocks" | tee -a "$SESSION_DIR/logs/bootstrap-extract.log"; exit 61; }; test -d "$DATADIR/chainstate" || { echo "BOOTSTRAP_DOCKER_EXTRACT_FAILED missing_chainstate" | tee -a "$SESSION_DIR/logs/bootstrap-extract.log"; exit 62; };   E=$(cat "$DATADIR/bootstrap-height.txt" "$DATADIR/blockheight.txt" 2>/dev/null | head -1 | tr -dc "0-9" || true);   if [ -z "$E" ]; then E="'"$LOCAL_TEMPLATE_HEIGHT"'"; fi;   printf "%s\n" "$E" > "$DATADIR/bootstrap-height.txt";   printf "%s\n" "$E" > "$SESSION_DIR/.bootstrap-extracted";   { echo "BOOTSTRAP_PATHS_V257"; echo "host_tar='"$BOOTSTRAP_TAR"'"; echo "docker_stream=stdin"; echo "extract_to=$DATADIR"; echo "height_file=$DATADIR/bootstrap-height.txt"; echo "expected_height=$E"; echo "blocks=yes"; echo "chainstate=yes"; } > "$SESSION_DIR/bootstrap-paths.txt";   echo "BOOTSTRAP_DOCKER_STREAM_EXTRACT_OK expected_height=$E target=$DATADIR" | tee -a "$SESSION_DIR/logs/bootstrap-extract.log"; '
echo "Validating rescue Docker internals v243..."
# v242: rsync/template-copy was removed from daemon boot. Do not require rsync
# or mounted zcash params at this early container validation stage. The only
# hard requirements before daemon readiness are the BitcoinZ binaries and the
# rescue control scripts. zcash params are validated later only when a shielded
# operation is about to run.
docker exec btcz-dedicated-rescue-session sh -lc '
  set -e
  rc=0
  for req in /btcz-bin/bitcoinzd /btcz-bin/bitcoinz-cli /rescue/bin/ensure-bitcoinzd.sh /rescue/bin/entrypoint.sh /rescue/bin/rescue-watchdog.sh; do
    if [ ! -e "$req" ]; then echo "DOCKER_INTERNALS_MISSING path=$req"; rc=44; continue; fi
    if [ ! -x "$req" ]; then echo "DOCKER_INTERNALS_NOT_EXECUTABLE path=$req perms=$(ls -ld "$req" 2>/dev/null || true)"; rc=44; continue; fi
  done
  test -d /root/.bitcoinz || { echo "DOCKER_INTERNALS_MISSING path=/root/.bitcoinz"; rc=44; }
  echo "--- /btcz-bin ---"; ls -la /btcz-bin 2>/dev/null || true
  echo "--- /rescue/bin ensure/entry/watchdog ---"; ls -la /rescue/bin/ensure-bitcoinzd.sh /rescue/bin/entrypoint.sh /rescue/bin/rescue-watchdog.sh 2>/dev/null || true
  [ "$rc" -eq 0 ] || exit "$rc"
  echo DOCKER_INTERNALS_OK_V259
' || {
  echo "ERROR: Docker validation failed v260." >&2
  echo "One of the required runtime files is missing/non-executable inside the rescue container." >&2
  echo "Host-side package listing:" >&2
  ls -la btcz-bin rescue-image/bin/ensure-bitcoinzd.sh rescue-image/bin/entrypoint.sh rescue-image/bin/rescue-watchdog.sh >&2 2>/dev/null || true
  echo "Container mounts:" >&2
  docker inspect btcz-dedicated-rescue-session --format '{{json .Mounts}}' 2>/dev/null || true
  echo >&2
  docker logs btcz-dedicated-rescue-session --tail 120 2>/dev/null || true
  exit 44
}
echo "Ensuring host docker bitcoinzd readiness v260 with bootstrap-height validation..."
# v253: force deterministic daemon start and refuse a low-height chain. RPC-ready
# is not enough; current height must be >= bootstrap-height.txt when available.
if ! docker exec btcz-dedicated-rescue-session sh -lc '/rescue/bin/ensure-bitcoinzd.sh'; then
  echo "ERROR: host docker bitcoinzd/bootstrap validation failed. Showing logs/processes:" >&2
  docker exec btcz-dedicated-rescue-session sh -lc 'ps aux; echo ---bootstrap-paths; cat /session/bootstrap-paths.txt 2>/dev/null || true; echo ---logs; tail -220 /session/logs/bitcoinzd-ensure.log /session/logs/bitcoinzd-start.log /session/logs/watchdog.log /session/logs/entrypoint.log 2>/dev/null || true' >&2 || true
  exit 45
fi
READY=0
for i in $(seq 1 300); do
  if docker exec btcz-dedicated-rescue-session sh -lc 'H=$(/btcz-bin/bitcoinz-cli getblockcount 2>/dev/null || echo 0); E=$(cat /root/.bitcoinz/bootstrap-height.txt /root/.bitcoinz/blockheight.txt 2>/dev/null | head -1 | tr -dc "0-9" || echo 0); [ -n "$E" ] || E=0; [ "$E" -eq 0 ] || [ "$H" -ge "$E" ]' >/dev/null 2>&1; then
    READY=1
    break
  fi
  sleep 2
done
if [ "$READY" != "1" ]; then
  echo "ERROR: host docker chain below bootstrap height. Showing bootstrap status:" >&2
  docker exec btcz-dedicated-rescue-session sh -lc 'echo height=$(/btcz-bin/bitcoinz-cli getblockcount 2>/dev/null || echo 0); echo expected=$(cat /root/.bitcoinz/bootstrap-height.txt /root/.bitcoinz/blockheight.txt 2>/dev/null | head -1 | tr -dc "0-9" || echo 0); cat /session/bootstrap-paths.txt 2>/dev/null || true; tail -160 /session/logs/bitcoinzd-ensure.log 2>/dev/null || true' >&2 || true
  exit 46
fi
docker exec btcz-dedicated-rescue-session sh -lc 'H=$(/btcz-bin/bitcoinz-cli getblockcount 2>/dev/null); E=$(cat /root/.bitcoinz/bootstrap-height.txt /root/.bitcoinz/blockheight.txt 2>/dev/null | head -1 | tr -dc "0-9" || echo 0); echo HOST_DOCKER_BITCOINZD_OK height=$H expected_bootstrap_height=${E:-0} peers=$(/btcz-bin/bitcoinz-cli getconnectioncount 2>/dev/null || echo 0); echo ---BOOTSTRAP_PATHS---; cat /session/bootstrap-paths.txt 2>/dev/null || true'
if jq -e '(.rescueMode=="coinbase_production" or .rescueMode=="coinbase_rescue")' session/plan.json >/dev/null; then
  echo "Preparing Shamir wallet before keyholder authentication..."
  for i in $(seq 1 300); do
    if docker exec btcz-dedicated-rescue-session sh -c 'test -s /session/shamir-manifest.json && test -s /home/keyholder/.ssh/authorized_keys' >/dev/null 2>&1; then break; fi
    sleep 2
  done
  docker exec btcz-dedicated-rescue-session sh -c 'test -s /session/shamir-manifest.json && test -s /home/keyholder/.ssh/authorized_keys' || { echo "SHAMIR_GATE_NOT_READY" >&2; exit 93; }
fi
echo "HOST_PACKAGE_STARTED"
echo "SSH jail inside rescue container is bound to 127.0.0.1:2222 on this host. VPS relay should access it over WireGuard only."
echo "Docker status:"
docker ps --filter name=btcz-dedicated-rescue-session --format 'table {{.Names}}\t{{.Status}}\t{{.Ports}}' || true
EOSH
chmod +x "$PKG_DIR/start-host.sh"

cat > "$PKG_DIR/status-host.sh" <<'EOSH'
#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
echo "=== BTCZ dedicated host status v211 ==="
echo "PWD: $(pwd)"
echo
echo "--- session status ---"
cat session/status.json 2>/dev/null || echo "no session/status.json"
echo
echo "--- daemon/template RPC config target ---"
if [ -f session/host.env ]; then
  sed -E 's/^(BTCZ_RPC_PASSWORD=).*/\1***MASKED***/' session/host.env
fi
echo
echo "--- zcash params ---"
if [ -d zcash-params ]; then find zcash-params -maxdepth 1 -type f -printf '%f %s bytes\n' 2>/dev/null | sort | head -20; else echo "no zcash-params dir"; fi
echo
echo "--- bootstrap tar/cache ---"
if [ -s ../incoming/btcz-chain-bootstrap.tar ]; then
  echo "host bootstrap tar: ../incoming/btcz-chain-bootstrap.tar"
  ls -lh ../incoming/btcz-chain-bootstrap.tar 2>/dev/null || true
else
  echo "host bootstrap tar: missing"
fi
if [ -d ../template-cache/.bitcoinz/blocks ]; then
  echo "template-cache blocks: yes"
  cat ../template-cache/.bitcoinz/bootstrap-height.txt ../template-cache/.bitcoinz/blockheight.txt 2>/dev/null | head -1 | sed 's/^/template-cache height: /' || true
else
  echo "template-cache blocks: no"
fi
echo
echo "--- docker ps rescue ---"
docker ps -a --filter name=btcz-dedicated-rescue-session --format 'table {{.Names}}\t{{.Image}}\t{{.Status}}\t{{.Ports}}' || true
echo
echo "--- rescue logs tail ---"
docker logs btcz-dedicated-rescue-session --tail 80 2>/dev/null || true
echo
echo "--- session files ---"
find session -maxdepth 3 -type f | sort 2>/dev/null || true
EOSH
chmod +x "$PKG_DIR/status-host.sh"

cat > "$PKG_DIR/stop-host.sh" <<'EOSH'
#!/usr/bin/env bash
set -euo pipefail
trap 'rc=$?; echo "ERROR: ${0##*/} failed at line $LINENO with rc=$rc" >&2; exit $rc' ERR
cd "$(dirname "$0")"
SID="$(jq -er '.sessionId' session/plan.json)"
[[ "$SID" =~ ^rescue-[0-9]+-[a-f0-9]{8}$ ]] || exit 93
export COMPOSE_PROJECT_NAME="btcz-$SID"
if docker ps -a --format '{{.Names}}' | grep -Fxq btcz-dedicated-rescue-session; then
  [ "$(docker inspect -f '{{index .Config.Labels "com.docker.compose.project"}}' btcz-dedicated-rescue-session)" = "$COMPOSE_PROJECT_NAME" ] || exit 93
fi

if [ -e session/shamir-manifest.json ] && [ ! -e session/shamir-settled ]; then
  echo "V303_PROTECTED_WALLET: recovery pending; do not remove Docker volumes." >&2
  exit 93
fi
echo "Stopping BTCZ dedicated rescue package..."
if docker compose version >/dev/null 2>&1; then
  docker compose down -v --remove-orphans
else
  docker-compose down -v --remove-orphans
fi
echo "HOST_PACKAGE_STOPPED"
EOSH
chmod +x "$PKG_DIR/stop-host.sh"

cat > "$PKG_DIR/cleanup-host.sh" <<'EOSH'
#!/usr/bin/env bash
set -euo pipefail
trap 'rc=$?; echo "ERROR: ${0##*/} failed at line $LINENO with rc=$rc" >&2; exit $rc' ERR
cd "$(dirname "$0")"
if [ -e session/shamir-manifest.json ] && [ ! -e session/shamir-settled ]; then
  echo "V303_PROTECTED_WALLET: recovery pending; do not remove Docker volumes." >&2
  exit 93
fi
./stop-host.sh
# v144: cleanup removes runtime package contents, template, session data and docker volumes.
find . -mindepth 1 -maxdepth 1 ! -name cleanup-host.sh -exec rm -rf {} +
echo "HOST_PACKAGE_CLEANED"
EOSH
chmod +x "$PKG_DIR/cleanup-host.sh"

cat > "$PKG_DIR/wireguard/wg0.conf.example" <<'WG'
# Dedicated host WireGuard example
# PrivateKey stays only on this dedicated host.
[Interface]
Address = 10.99.0.2/32
PrivateKey = DEDICATED_HOST_PRIVATE_KEY

[Peer]
PublicKey = VPS_WIREGUARD_PUBLIC_KEY
Endpoint = multisig.example.invalid:51820
AllowedIPs = 10.99.0.1/32
PersistentKeepalive = 25
WG

chmod -R go-rwx "$PKG_DIR" 2>/dev/null || true
# v168: re-open only non-secret live status paths after global package hardening.
chmod 755 "$PKG_DIR/session" "$PKG_DIR/session/inbox" "$PKG_DIR/session/ssh" 2>/dev/null || true
chmod 700 "$PKG_DIR/session/logs" "$PKG_DIR/session/debug" 2>/dev/null || true
touch "$PKG_DIR/session/status.json" 2>/dev/null || true
chmod 600 "$PKG_DIR/session/status.json" 2>/dev/null || true
# v156: host package hardening should not turn rescue bash scripts into 711.
# They must be readable/executable by the keyholder group inside the container.
find "$PKG_DIR/rescue-image/bin" -type d -exec chmod 750 {} \; 2>/dev/null || true
find "$PKG_DIR/rescue-image/bin" -type f \( -name '*.sh' -o -name '*.py' \) -exec chmod 750 {} \;
chmod 750 "$PKG_DIR/start-host.sh" "$PKG_DIR/stop-host.sh" "$PKG_DIR/cleanup-host.sh" "$PKG_DIR/status-host.sh" 2>/dev/null || true
# Public keys and examples can be group/world readable inside tar where needed.
find "$PKG_DIR/keys" -type f -name '*.pub' -exec chmod 644 {} \; 2>/dev/null || true

PKG_TAR="$OUT_DIR/$PKG_NAME.tar"
rm -f "$PKG_TAR" 2>/dev/null || true
tar -C "$OUT_DIR" -cf "$PKG_TAR" "$PKG_NAME"
if [ ! -s "$PKG_TAR" ]; then
  echo "ERROR: tar was not created or is empty: $PKG_TAR" >&2
  exit 30
fi
echo "$PKG_TAR"
