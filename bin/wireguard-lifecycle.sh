#!/usr/bin/env bash
set -euo pipefail

PROJECT_DIR="${BTCZ_MULTISIG_DIR:-/opt/btcz-multisig-docker}"
WG_DATA_DIR="${BTCZ_WG_DATA_DIR:-$PROJECT_DIR/data/wireguard}"
WG_RUNTIME_DIR="${BTCZ_WG_RUNTIME_DIR:-$WG_DATA_DIR/runtime}"
WG_TOKENS_DIR="$WG_DATA_DIR/tokens"
WG_HOSTS_DIR="$WG_DATA_DIR/hosts"
WG_STAGING_DIR="$WG_DATA_DIR/staging"
WG_IFACE="${BTCZ_WG_INTERFACE:-vps-wg0}"
# v140: the managed VPS config is generated from data/wireguard/hosts/*.pub.
# Keep it inside project data so btcz-rescue-start can operate without editing /etc by hand.
WG_CONF="${BTCZ_WG_CONF:-$WG_DATA_DIR/${WG_IFACE}.conf}"
WG_PRIV="${BTCZ_WG_VPS_PRIVATE_KEY_FILE:-$WG_DATA_DIR/vps_private.key}"
WG_PUB="${BTCZ_WG_VPS_PUBLIC_KEY_FILE:-$WG_DATA_DIR/vps_public.key}"
WG_LISTEN_PORT="${BTCZ_WG_LISTEN_PORT:-51820}"
WG_VPS_ADDRESS="${BTCZ_WG_VPS_ADDRESS:-10.99.0.1/24}"
WG_HOST_IP="10.99.0.2/32"
WG_ACTIVE="$WG_DATA_DIR/active-host"
WG_REQUEST="$WG_DATA_DIR/link-request"
WG_MANAGED_PREFIX="${BTCZ_WG_MANAGED_PREFIX:-btczwg}"
WG_BIN="${BTCZ_WG_BIN:-$(command -v wg || echo /usr/bin/wg)}"
WGQ_BIN="${BTCZ_WGQ_BIN:-$(command -v wg-quick || echo /usr/bin/wg-quick)}"

mkdir -p "$WG_DATA_DIR" "$WG_RUNTIME_DIR" "$WG_TOKENS_DIR" "$WG_HOSTS_DIR" "$WG_STAGING_DIR"
chmod 700 "$WG_DATA_DIR" "$WG_RUNTIME_DIR" "$WG_TOKENS_DIR" "$WG_STAGING_DIR" 2>/dev/null || true
chmod 750 "$WG_HOSTS_DIR" 2>/dev/null || true

run_root(){
  if [ "${EUID:-$(id -u)}" -eq 0 ]; then
    "$@"
  else
    # Never prompt inside the SSH jail. If sudoers is missing/wrong, fail clearly.
    sudo -n "$@"
  fi
}

wg_show(){ run_root "$WG_BIN" show "$@"; }
wgq(){ run_root "$WGQ_BIN" "$@"; }

valid_wg_pub(){ printf '%s' "$1" | grep -Eq '^[A-Za-z0-9+/]{43}=$'; }

ensure_vps_keys(){
  mkdir -p "$WG_DATA_DIR"
  if [ ! -s "$WG_PRIV" ]; then
    # Existing peers expect the old public key. Never silently rotate the
    # identity when reinstalling an already configured coordinator.
    if [[ -s "$WG_PUB" || -f "$WG_ACTIVE" ]] || compgen -G "$WG_HOSTS_DIR/*.pub" >/dev/null; then
      echo "VPS WireGuard identity missing: restore the original private key or explicitly re-enrol the hosts. No automatic rotation." >&2
      return 1
    fi
    echo "Generating VPS WireGuard keypair in $WG_DATA_DIR"
    umask 077
    "$WG_BIN" genkey | tee "$WG_PRIV" | "$WG_BIN" pubkey > "$WG_PUB"
  elif [ ! -s "$WG_PUB" ]; then
    "$WG_BIN" pubkey < "$WG_PRIV" > "$WG_PUB"
  fi
  chmod 600 "$WG_PRIV" 2>/dev/null || true
  chmod 644 "$WG_PUB" 2>/dev/null || true
}

# Select exactly one identity. Existing stored keys are a registry, not peers.
valid_host(){ [[ "$1" =~ ^[A-Z0-9_]{1,32}$ ]] && [[ "$1" != UNKNOWN ]]; }
select_host(){
  local requested="${1:-}" pinned="" stored="" f
  local reader="$PROJECT_DIR/bin/rescue-session-read-root.py"
  pinned="$(run_root "$reader" wg-host)" || { echo "Cannot verify current Rescue host; selection refused." >&2; return 1; }
  if [[ -n "$pinned" ]]; then
    if [[ -n "$requested" && "$requested" != "$pinned" ]]; then
      echo "Active Rescue pinned to $pinned; complete/clean it before switching." >&2; return 1
    fi
    requested="$pinned"
  fi
  if [[ -z "$requested" && -f "$WG_ACTIVE" ]]; then
    stored="$(cat "$WG_ACTIVE")"; requested="$stored"
  fi
  if [[ -z "$requested" ]]; then
    local keys=()
    shopt -s nullglob
    keys=("$WG_HOSTS_DIR"/*.pub)
    shopt -u nullglob
    if [[ ${#keys[@]} == 1 ]]; then requested="$(basename "${keys[0]}" .pub)"
    elif [[ ${#keys[@]} -gt 1 ]]; then
      echo "Multiple stored hosts; specify start HOST_ID. No peer selected." >&2; return 2
    else return 0
    fi
  fi
  valid_host "$requested" || { echo "Invalid host ID." >&2; return 1; }
  f="$WG_HOSTS_DIR/$requested.pub"
  [[ -f "$f" && ! -L "$f" ]] || { echo "Host key missing: $requested" >&2; return 1; }
  valid_wg_pub "$(tr -d '\r\n ' < "$f")" || { echo "Invalid host public key." >&2; return 1; }
  printf '%s\n' "$requested"
}

render_config(){
  local host="${1:-}" pub="" tmp
  ensure_vps_keys || return 1
  umask 077
  tmp="$(mktemp "$WG_DATA_DIR/.wg-config.XXXXXX")" || return 1
  if [[ -n "$host" ]]; then
    pub="$(tr -d '\r\n ' < "$WG_HOSTS_DIR/$host.pub")"
    valid_wg_pub "$pub" || { rm -f "$tmp"; return 1; }
  fi
  {
    echo "# BTCZ Rescue: one selected host only"
    echo "[Interface]"
    echo "Address = $WG_VPS_ADDRESS"
    echo "ListenPort = $WG_LISTEN_PORT"
    echo "PrivateKey = $(cat "$WG_PRIV")"
    if [[ -n "$host" ]]; then
      echo
      echo "# Host: $host"
      echo "[Peer]"
      echo "PublicKey = $pub"
      echo "AllowedIPs = $WG_HOST_IP"
    fi
  } > "$tmp"
  mv -f "$tmp" "$WG_CONF" || return 1
  chmod 600 "$WG_CONF" || return 1
  echo "Rendered WireGuard config: $WG_CONF"
}

publish_request(){
  local host="$1" tmp nonce
  nonce="$(od -An -N16 -tx1 /dev/urandom | tr -d ' \n')"
  [[ "$nonce" =~ ^[a-f0-9]{32}$ ]] || return 1
  tmp="$(mktemp "$WG_DATA_DIR/.link-request.XXXXXX")" || return 1
  printf '%s %s\n' "$host" "$nonce" > "$tmp"
  mv -f "$tmp" "$WG_REQUEST"
}

remember_host(){
  local tmp
  umask 077
  tmp="$(mktemp "$WG_DATA_DIR/.active-host.XXXXXX")" || return 1
  printf '%s\n' "$1" > "$tmp"
  mv -f "$tmp" "$WG_ACTIVE"
}
with_lock(){
  # Serialize render and live changes across concurrent jail terminals.
  umask 077
  exec 9>>"$WG_DATA_DIR/.lifecycle.lock"
  flock -x 9
  "$@"
}
render_selected(){
  local host
  host="$(select_host "${1:-}")" || return 1
  render_config "$host"
}

status(){
  echo "WireGuard lifecycle status"
  echo "  interface: $WG_IFACE"
  echo "  conf:      $WG_CONF"
  echo "  data:      $WG_DATA_DIR"
  echo "  user:      $(id -un 2>/dev/null || true)"
  echo
  if [ -f "$WG_PUB" ]; then echo "VPS public key: $(cat "$WG_PUB")"; fi
  echo
  if command -v "$WG_BIN" >/dev/null 2>&1; then
    if wg_show "$WG_IFACE" >/dev/null 2>&1; then
      echo "Interface $WG_IFACE: UP"
      wg_show "$WG_IFACE" || true
    else
      echo "Interface $WG_IFACE: DOWN or not found"
      wg_show all 2>/dev/null || true
    fi
  else
    echo "WireGuard command not installed: $WG_BIN"
  fi
  echo
  echo "Selected host: $(cat "$WG_ACTIVE" 2>/dev/null || echo none)"
  echo "Known stored host public keys (inactive unless selected):"
  find "$WG_HOSTS_DIR" -maxdepth 1 -type f -name '*.pub' -printf '  %f\n' 2>/dev/null | sort || true
}

stop_known_interfaces(){
  if ! command -v "$WG_BIN" >/dev/null 2>&1; then return 0; fi
  wg_show interfaces 2>/dev/null | tr ' ' '\n' | grep -E "^(${WG_IFACE}|${WG_MANAGED_PREFIX}-.*|vps-wg[0-9]+)$" | sort -u | while read -r ifc; do
    [ -n "$ifc" ] || continue
    echo "  - stopping WireGuard interface: $ifc"
    if [ "$ifc" = "$WG_IFACE" ] && [ -f "$WG_CONF" ]; then
      wgq down "$WG_CONF" 2>/dev/null || run_root ip link delete "$ifc" 2>/dev/null || true
    else
      run_root ip link delete "$ifc" 2>/dev/null || true
    fi
  done
}

restart_cleanup(){
  echo "WireGuard restart cleanup"
  echo "  Cleaning stale app tokens/staging/runtime state..."
  find "$WG_TOKENS_DIR" -type f -name '*.json' -mmin +30 -delete 2>/dev/null || true
  rm -rf "$WG_STAGING_DIR"/* "$WG_RUNTIME_DIR"/* 2>/dev/null || true
  mkdir -p "$WG_STAGING_DIR" "$WG_RUNTIME_DIR" 2>/dev/null || true
  chmod 700 "$WG_STAGING_DIR" "$WG_RUNTIME_DIR" 2>/dev/null || true

  if [ "${BTCZ_WG_CLEAN_HOST_KEYS_ON_RESTART:-0}" = "1" ]; then
    echo "  Removing persistent uploaded host WG pubkeys (testing mode flag enabled)..."
    find "$WG_HOSTS_DIR" -maxdepth 1 -type f -name '*.pub' -delete 2>/dev/null || true
  else
    echo "  Keeping persistent host WG pubkeys. Set BTCZ_WG_CLEAN_HOST_KEYS_ON_RESTART=1 to wipe them."
  fi

  # Do not tear down a known live tunnel just because the application restarts.
  # An ambiguous legacy multi-peer configuration is disabled until explicit selection.
  local host pinned
  local rc=0
  # A clean installation has no selected host. Registry entries must not
  # reactivate themselves during an ordinary application restart.
  pinned="$(run_root "$PROJECT_DIR/bin/rescue-session-read-root.py" wg-host)" || return 1
  if [[ -z "$pinned" && ! -f "$WG_ACTIVE" ]]; then
    if wg_show "$WG_IFACE" >/dev/null 2>&1; then
      stop_iface || return 1
      render_config "" || return 1
    else
      render_config "" || return 1
    fi
    rm -f "$WG_REQUEST"
    return 0
  fi
  host="$(select_host "")" || rc=$?
  if [[ "$rc" == 2 ]]; then
    echo "WireGuard selection required: disabling only the managed VPS interface."
    stop_iface || return 1
    render_config "" || return 1
    rm -f "$WG_ACTIVE" "$WG_REQUEST"
    return 0
  elif [[ "$rc" != 0 ]]; then
    echo "Could not validate the current host; leaving the existing tunnel untouched." >&2; return 1
  fi
  if wg_show "$WG_IFACE" >/dev/null 2>&1; then
    apply_host "$host" || return 1
  else
    render_config "$host" || return 1
  fi
  echo "WireGuard cleanup OK"
}

apply_host(){
  local host="$1" expected="" stripped peers ips
  render_config "$host" || return 1
  if [[ -n "$host" ]]; then expected="$(tr -d '\r\n ' < "$WG_HOSTS_DIR/$host.pub")"; fi
  if wg_show "$WG_IFACE" >/dev/null 2>&1; then
    # Real file instead of /dev/fd process substitution (sudo closes descriptors).
    stripped="$(mktemp "$WG_DATA_DIR/.wg-strip.XXXXXX")"
    if ! run_root "$WGQ_BIN" strip "$WG_CONF" > "$stripped" ||
       ! run_root "$WG_BIN" syncconf "$WG_IFACE" "$stripped"; then
      rm -f "$stripped"; echo "WireGuard sync failed; no fallback to multiple peers." >&2; return 1
    fi
    rm -f "$stripped"
  else
    wgq up "$WG_CONF" || return 1
  fi
  peers="$(wg_show "$WG_IFACE" peers)" || return 1
  if [[ "$peers" != "$expected" ]]; then
    echo "WireGuard peer verification failed." >&2; return 1
  fi
  if [[ -n "$host" ]]; then
    ips="$(wg_show "$WG_IFACE" allowed-ips)" || return 1
    [[ "$(printf '%s' "$ips" | awk '{$1=$1;print}')" == "$expected $WG_HOST_IP" ]] || {
      echo "WireGuard AllowedIPs verification failed." >&2; return 1;
    }
    remember_host "$host" || return 1
    echo "Active Rescue peer: $host ($WG_HOST_IP)"
  else
    rm -f "$WG_ACTIVE"
  fi
  wg_show "$WG_IFACE"
}

# Root-only installer operations. A broken session reader must never allow
# selecting another host. Reuse only the already active, exact registered peer.
verify_active(){
  local host="$1" expected peers ips
  [[ $EUID == 0 ]] || return 77
  valid_host "$host" || return 1
  [[ -f "$WG_ACTIVE" && ! -L "$WG_ACTIVE" && "$(cat "$WG_ACTIVE")" == "$host" ]] || return 1
  [[ -f "$WG_HOSTS_DIR/$host.pub" && ! -L "$WG_HOSTS_DIR/$host.pub" ]] || return 1
  expected="$(tr -d '\r\n ' < "$WG_HOSTS_DIR/$host.pub")"
  valid_wg_pub "$expected" || return 1
  peers="$(wg_show "$WG_IFACE" peers)" || return 1
  [[ "$peers" == "$expected" ]] || return 1
  ips="$(wg_show "$WG_IFACE" allowed-ips)" || return 1
  [[ "$(printf '%s' "$ips" | awk '{$1=$1;print}')" == "$expected $WG_HOST_IP" ]]
}
# If the interface was stopped, reconnect only the persisted selected host.
# No permission is added to sudoers for this maintenance-only operation.
install_reconnect(){
  local host="$1" expected peers
  [[ $EUID == 0 ]] || return 77
  valid_host "$host" || return 1
  [[ -f "$WG_ACTIVE" && ! -L "$WG_ACTIVE" && "$(cat "$WG_ACTIVE")" == "$host" ]] || return 1
  [[ -f "$WG_HOSTS_DIR/$host.pub" && ! -L "$WG_HOSTS_DIR/$host.pub" ]] || return 1
  expected="$(tr -d '\r\n ' < "$WG_HOSTS_DIR/$host.pub")"
  valid_wg_pub "$expected" || return 1
  if wg_show "$WG_IFACE" >/dev/null 2>&1; then
    peers="$(wg_show "$WG_IFACE" peers)" || return 1
    [[ -z "$peers" || "$peers" == "$expected" ]] || return 1
  fi
  apply_host "$host" || return 1
  publish_request "$host"
}
install_idle(){
  [[ $EUID == 0 ]] || return 77
  stop_iface || return 1
  rm -f "$WG_ACTIVE" "$WG_REQUEST"
  render_config "" || return 1
  echo "WireGuard idle: managed interface removed; registered keys retained."
}

start_iface(){
  local host pinned request
  host="$(select_host "${1:-}")" || return 1
  [[ -n "$host" ]] || { echo "No registered host selected." >&2; return 1; }
  pinned="$(run_root "$PROJECT_DIR/bin/rescue-session-read-root.py" wg-host)" || return 1
  # Never reset a tunnel pinned to an authorized, outstanding rescue.
  if [[ -z "$pinned" ]]; then
    stop_iface || return 1
    apply_host "$host" || return 1
    publish_request "$host"
  else
    apply_host "$host" || return 1
    request="$(cat "$WG_REQUEST" 2>/dev/null || true)"
    [[ "$request" =~ ^$host\ [a-f0-9]{32}$ ]] || publish_request "$host"
  fi
}

reap_settled(){
  [[ $EUID == 0 ]] || return 77
  local settled request active
  settled="$(run_root "$PROJECT_DIR/bin/rescue-session-read-root.py" wg-settled)" || return 1
  [[ -n "$settled" ]] || return 0
  request="$(cat "$WG_REQUEST" 2>/dev/null || true)"
  active="$(cat "$WG_ACTIVE" 2>/dev/null || true)"
  [[ "$settled" == "$request" && "$settled" == "$active "* ]] || return 0
  install_idle
}

stop_iface(){
  echo "Stopping $WG_IFACE"
  if wg_show "$WG_IFACE" >/dev/null 2>&1; then
    wgq down "$WG_CONF" 2>/dev/null || run_root ip link delete "$WG_IFACE" 2>/dev/null || return 1
  fi
  ! wg_show "$WG_IFACE" >/dev/null 2>&1
}

install_host_pub(){
  host="$(printf '%s' "${1:-}" | tr '[:lower:]' '[:upper:]' | tr -cd 'A-Z0-9_')"
  pub="${2:-}"
  [ -n "$host" ] || { echo "missing host id"; exit 1; }
  [ -f "$pub" ] || { echo "missing pubkey file: $pub"; exit 1; }
  line="$(tr -d '\r\n ' < "$pub")"
  if ! valid_wg_pub "$line"; then
    echo "invalid WireGuard public key format"
    exit 1
  fi
  umask 077
  printf '%s\n' "$line" > "$WG_HOSTS_DIR/${host}.pub"
  chmod 600 "$WG_HOSTS_DIR/${host}.pub" 2>/dev/null || true
  echo "Stored WireGuard public key for $host at $WG_HOSTS_DIR/${host}.pub"
  echo "Key staged only. Activate explicitly with start $host."
}

case "${1:-status}" in
  status) status ;;
  restart-cleanup) with_lock restart_cleanup ;;
  verify-active) [[ $EUID == 0 ]] || exit 77; with_lock verify_active "${2:-}" ;;
  install-reconnect) [[ $EUID == 0 ]] || exit 77; with_lock install_reconnect "${2:-}" ;;
  install-idle) [[ $EUID == 0 ]] || exit 77; with_lock install_idle ;;
  reap-settled) [[ $EUID == 0 ]] || exit 77; with_lock reap_settled ;;
  render-config) with_lock render_selected "${2:-}" ;;
  start|up) with_lock start_iface "${2:-}" ;;
  stop|down) with_lock stop_iface ;;
  ensure-vps-keys|ensure-keys) ensure_vps_keys; echo "VPS WireGuard public key: $(cat "$WG_PUB")" ;;
  install-host-pub) shift; with_lock install_host_pub "$@" ;;
  *) echo "Usage: $0 <status|restart-cleanup|render-config [HOST]|start [HOST]|stop|ensure-vps-keys|install-host-pub HOST file.pub>"; exit 1 ;;
esac
