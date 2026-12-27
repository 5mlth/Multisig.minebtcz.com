#!/usr/bin/env bash
set -euo pipefail
[[ $EUID == 0 ]] || exit 77
P="$(cd "$(dirname "$0")/.." && pwd)"
[[ "$P" =~ ^/[A-Za-z0-9_./-]+$ ]] || exit 64
# Host-side timer because WebUI Docker does not own the host network namespace.
cat > /etc/systemd/system/btcz-rescue-link-reap.service <<UNIT
[Unit]
Description=Close settled BTCZ Rescue WireGuard link
[Service]
Type=oneshot
Environment=BTCZ_MULTISIG_DIR=$P
ExecStart=$P/bin/wireguard-lifecycle.sh reap-settled
UNIT
cat > /etc/systemd/system/btcz-rescue-link-reap.timer <<'UNIT'
[Unit]
Description=Check settled BTCZ Rescue link
[Timer]
OnBootSec=10s
OnUnitActiveSec=5s
AccuracySec=1s
[Install]
WantedBy=timers.target
UNIT
systemctl daemon-reload
systemctl enable --now btcz-rescue-link-reap.timer
