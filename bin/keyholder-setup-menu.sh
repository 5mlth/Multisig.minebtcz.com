#!/usr/bin/env bash
set -euo pipefail

BASE_URL="${BTCZ_RESCUE_BASE_URL:-https://multisig.example.invalid}"
WORK_DIR="${BTCZ_RESCUE_WORK_DIR:-/opt/btcz-rescue-vm}"

need_root(){
  if [ "$(id -u)" -eq 0 ] || [ "$(id -un 2>/dev/null || true)" = "btcz-rescue-start" ]; then
    return 0
  fi
  echo "ERROR: run as root: sudo $0" >&2
  exit 1
}

install_base(){
  need_root
  mkdir -p "$WORK_DIR"
  if command -v apt-get >/dev/null 2>&1; then
    apt-get update
    DEBIAN_FRONTEND=noninteractive apt-get install -y ca-certificates curl wget gnupg lsb-release iproute2 wireguard tar openssh-client
  fi
}

install_docker(){
  need_root
  if command -v docker >/dev/null 2>&1; then
    echo "Docker already installed: $(docker --version)"
    return 0
  fi
  if command -v apt-get >/dev/null 2>&1; then
    apt-get update
    DEBIAN_FRONTEND=noninteractive apt-get install -y docker.io docker-compose-plugin || DEBIAN_FRONTEND=noninteractive apt-get install -y docker.io docker-compose
    systemctl enable --now docker || true
  else
    echo "ERROR: unsupported distro. Install Docker manually." >&2
    exit 2
  fi
}

selfcheck(){
  echo "=== BTCZ Rescue VM self-check ==="
  echo "Hostname: $(hostname)"
  echo "Kernel: $(uname -a)"
  echo "Default route:"
  ip route show default || true
  echo "Memory:"
  free -h || true
  echo "Disk:"
  df -h / || true
  echo "Docker:"
  docker --version 2>/dev/null || echo "missing"
  echo "WireGuard:"
  wg --version 2>/dev/null || echo "missing"
  echo "Docker compose:"
  docker compose version 2>/dev/null || docker-compose --version 2>/dev/null || echo "missing"
  echo "Network safety:"
  ip route show default >/dev/null && echo "default route OK" || echo "default route MISSING"
}

write_compose(){
  need_root
  mkdir -p "$WORK_DIR/session" "$WORK_DIR/bitcoinz" "$WORK_DIR/zcash-params" "$WORK_DIR/btcz-bin"
  cat > "$WORK_DIR/docker-compose.yml" <<YML
services:
  btcz-rescue-runtime:
    image: btcz-rescue-runtime:latest
    container_name: btcz-rescue-runtime
    restart: unless-stopped
    extra_hosts:
      - "host.docker.internal:host-gateway"
    volumes:
      - ./session:/session
      - ./bitcoinz:/root/.bitcoinz
      - ./zcash-params:/root/.zcash-params:ro
      - ./btcz-bin:/btcz-bin:ro
    ports:
      - "127.0.0.1:2222:22"
YML
  cat > "$WORK_DIR/README_DOCKER_COMPOSE.txt" <<TXT
BTCZ Rescue Docker Compose runtime

This directory is meant for a clean VM or dedicated Docker host.
Do not run rescue network/bootstrap scripts on a personal host unless you understand the risk.

Start:
  cd $WORK_DIR
  docker compose up -d || docker-compose up -d

Stop:
  docker compose down || docker-compose down

The coordinator will provide the actual rescue package/session/bootstrap when a rescue is prepared.
TXT
  echo "Wrote $WORK_DIR/docker-compose.yml"
  echo "Wrote $WORK_DIR/README_DOCKER_COMPOSE.txt"
}
install_join_helper(){
  need_root
  mkdir -p "$WORK_DIR"
  cat > "$WORK_DIR/join-rescue.sh" <<SH
#!/usr/bin/env bash
set -euo pipefail
BASE_URL="${BASE_URL}"
echo "BTCZ Rescue VM join helper"
echo "Base URL: \$BASE_URL"
echo
if ! command -v docker >/dev/null 2>&1; then
  echo "Docker missing. Run: sudo ./keyholder-setup-menu.sh and choose Install prerequisites." >&2
  exit 1
fi
if ! command -v wg >/dev/null 2>&1; then
  echo "WireGuard missing. Run: sudo ./keyholder-setup-menu.sh and choose Install prerequisites." >&2
  exit 1
fi
echo "Environment OK: Docker + WireGuard present."
echo
if [ -f ./docker-compose.yml ]; then
  echo "Docker Compose template present. You can start it with:"
  echo "  docker compose up -d || docker-compose up -d"
else
  echo "No docker-compose.yml in current directory. Generate it from the setup menu option: Write docker-compose template."
fi
echo
echo "Next step: use the coordinator-generated WireGuard host setup/bootstrap command INSIDE THIS VM."
echo "This VM mode never modifies your physical host gateway/NIC."
SH
  chmod 700 "$WORK_DIR/join-rescue.sh"
  echo "Wrote $WORK_DIR/join-rescue.sh"
}

write_docker_quickstart(){
  need_root
  mkdir -p "$WORK_DIR"
  cat > "$WORK_DIR/docker-quickstart.sh" <<SH
#!/usr/bin/env bash
set -euo pipefail
cd "${WORK_DIR}"
if ! command -v docker >/dev/null 2>&1; then
  echo "Docker missing. Run sudo ./keyholder-setup-menu.sh option 4 first." >&2
  exit 1
fi
[ -f docker-compose.yml ] || { echo "docker-compose.yml missing. Generate it from setup menu option 5." >&2; exit 1; }
docker compose up -d || docker-compose up -d
sleep 2
docker ps --format 'table {{.Names}}\t{{.Status}}\t{{.Ports}}'
echo "Docker rescue template started or ready."
SH
  chmod 700 "$WORK_DIR/docker-quickstart.sh"
  echo "Wrote $WORK_DIR/docker-quickstart.sh"
}
show_virtualbox(){
  cat <<TXT

=== VirtualBox recommended setup ===
1) Create/import a Debian minimal VM.
2) VM resources: 2 CPU, 6-8 GB RAM, 120 GB disk.
3) Network: NAT is safest. Bridge is OK for advanced users.
4) Inside the VM run:

   wget ${BASE_URL}/setup/keyholder-setup-menu.sh -O keyholder-setup-menu.sh
   chmod 700 keyholder-setup-menu.sh
   sudo ./keyholder-setup-menu.sh

5) Choose option 4, then option 6.
6) Use the WireGuard host-setup link from the coordinator inside the VM only.

TXT
}

show_vmware(){
  cat <<TXT

=== VMware recommended setup ===
1) Create/import a Debian minimal VM.
2) VM resources: 2 CPU, 6-8 GB RAM, 120 GB disk.
3) Network: NAT recommended. Bridge only if needed.
4) Inside the VM run:

   wget ${BASE_URL}/setup/keyholder-setup-menu.sh -O keyholder-setup-menu.sh
   chmod 700 keyholder-setup-menu.sh
   sudo ./keyholder-setup-menu.sh

5) Choose option 4, then option 6.
6) Run coordinator WireGuard/bootstrap scripts only inside the VM.

TXT
}

show_docker_direct(){
  cat <<TXT

=== Docker direct setup (advanced) ===
Use this only on a dedicated machine/VM. Recommended is VM mode.

Commands:
   sudo ./keyholder-setup-menu.sh
   choose option 4
   choose option 6

Then run the coordinator-generated WireGuard host setup inside this environment.

TXT
}

while true; do
  cat <<MENU

BTCZ Rescue Keyholder Setup Menu
Base URL: $BASE_URL
Work dir: $WORK_DIR

1) VirtualBox tutorial
2) VMware tutorial
3) Docker direct tutorial
4) Install VM prerequisites (Docker + WireGuard + tools)
5) Write docker-compose template
6) Write join-rescue helper
7) Write Docker quickstart script
8) Self-check
9) Quit
MENU
  read -rp "Choice: " c
  case "$c" in
    1) show_virtualbox ;;
    2) show_vmware ;;
    3) show_docker_direct ;;
    4) install_base; install_docker ;;
    5) write_compose ;;
    6) install_join_helper ;;
    7) write_docker_quickstart ;;
    8) selfcheck ;;
    9|q|Q) exit 0 ;;
    *) echo "Invalid choice" ;;
  esac
done
