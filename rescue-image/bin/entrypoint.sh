#!/bin/bash
set -euo pipefail

log(){ echo "[entrypoint] $*" >&2; }

install_btcz_cli_links() {
  local cli="${BTCZ_CLI:-/btcz-bin/bitcoinz-cli}"
  local zd="${BTCZD:-/btcz-bin/bitcoinzd}"
  mkdir -p /usr/local/bin 2>/dev/null || true
  if [ -x "$cli" ]; then ln -sf "$cli" /usr/local/bin/bitcoinz-cli 2>/dev/null || cp "$cli" /usr/local/bin/bitcoinz-cli 2>/dev/null || true; fi
  if [ -x "$zd" ]; then ln -sf "$zd" /usr/local/bin/bitcoinzd 2>/dev/null || cp "$zd" /usr/local/bin/bitcoinzd 2>/dev/null || true; fi
  chmod +x /usr/local/bin/bitcoinz-cli /usr/local/bin/bitcoinzd 2>/dev/null || true
}

SESSION_DIR="${SESSION_DIR:-/session}"
# v305: only the generated dedicated-host compose enables the protected wallet.
# Fail before any purge, daemon startup or SSH key admission on the coordinator.
if [ "${RESCUE_MODE:-rescue}" != sync-template ]; then
  jq -e '.rescueMode=="coinbase_production" or .rescueMode=="coinbase_rescue" or .rescueMode=="t3_transparent_spendable"' "$SESSION_DIR/plan.json" >/dev/null 2>&1 || { log "RESCUE_PLAN_MODE_INVALID"; exit 78; }
fi
if [ -e "$SESSION_DIR/shamir-manifest.json" ] || jq -e '.rescueMode=="coinbase_production" or .rescueMode=="coinbase_rescue"' "$SESSION_DIR/plan.json" >/dev/null 2>&1; then
  [ "${BTCZ_DEDICATED_RESCUE_HOST:-0}" = 1 ] || { log "COINBASE_REQUIRES_DEDICATED_HOST"; exit 78; }
  install -m 0444 -o root -g root /dev/null /run/btcz-dedicated-rescue-host
fi

# v287 inbox fix: initialize only the parent directories here.
# init-ssh-users.sh creates the slots AFTER the startup purge.
mkdir -p "$SESSION_DIR" "$SESSION_DIR/logs" "$SESSION_DIR/debug" "$SESSION_DIR/inbox" "$SESSION_DIR/ssh"
chmod 1777 "$SESSION_DIR" "$SESSION_DIR/logs"
chmod 755 "$SESSION_DIR/inbox" "$SESSION_DIR/ssh"

touch "$SESSION_DIR/logs/entrypoint.log" 2>/dev/null || true
log_step(){ log "$*"; printf '[%s] %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$*" >> "$SESSION_DIR/logs/entrypoint.log" 2>/dev/null || true; }

install_btcz_cli_links
log_step "BTCZ Rescue entrypoint v285: empty bitcoinz.conf, purge old wallet state, bootstrap-validate chain before flow"
# The destructive cleanup belongs to PID 1 only, before any SSH login.
# Daemon ensure/retries must never purge a live session.
rm -f /run/btcz-zwallet-ready /run/btcz-shamir-hold /run/btcz-shamir-recovery
rm -rf /dev/shm/btcz-shamir
if [ -s "$SESSION_DIR/shamir-manifest.json" ]; then
  log_step "v303 protected session found; preserving wallet and entering recovery mode"
  export BTCZ_SHAMIR_RECOVERY=1
  touch /run/btcz-shamir-recovery
  if [ -e "$SESSION_DIR/shamir-settled" ]; then
    if jq -e '.zwalletMode=="verify"' "$SESSION_DIR/plan.json" >/dev/null; then
      /rescue/bin/write-status.sh shamir_backup_verified running || true
    else
      /rescue/bin/write-status.sh shamir_recovery_complete running || true
    fi
    while true; do sleep 3600; done
  fi
elif ! /rescue/bin/purge-sensitive-session.sh; then
  log_step "Rescue refused: startup purge failed"
  exit 1
fi
# Also on the first boot: the verification jail must only accept Shamir fragments.
if jq -e '.zwalletMode=="verify" or .zwalletMode=="return"' "$SESSION_DIR/plan.json" >/dev/null; then
  touch /run/btcz-shamir-recovery
fi
/rescue/bin/write-rpc-conf.sh || true
rm -f /root/.bitcoinz/debug.log /root/.bitcoinz/db.log 2>/dev/null || true

# v243: boot the host rescue daemon directly from the main entrypoint.
# Do not wait for the watchdog or a later docker exec; the container must
# start /btcz-bin/bitcoinzd as soon as it boots, then the host-start script
# can merely verify readiness. Keep this non-fatal so SSH diagnostics remain
# available even if bitcoinzd fails to become RPC-ready.
main_entrypoint_boot_bitcoinzd(){
  # v257: when a bootstrap tar must be unpacked inside this container, do NOT
  # start ensure-bitcoinzd from entrypoint. start-host.sh streams/extracts the
  # tar into /root/.bitcoinz first, then runs ensure-bitcoinzd. Starting early
  # created an empty chain/race and could hold the single-flight lock while an
  # 8GB bootstrap was still being copied.
  if [ "${BTCZ_BOOTSTRAP_REQUIRED:-0}" = "1" ] && [ ! -s "$SESSION_DIR/.bootstrap-extracted" ]; then
    echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] ENTRYPOINT_BITCOINZD_BOOT_V257 deferred_until_bootstrap_extracted marker=$SESSION_DIR/.bootstrap-extracted" >> "$SESSION_DIR/logs/entrypoint.log" 2>/dev/null || true
    return 0
  fi
  (
    set +e
    echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] ENTRYPOINT_BITCOINZD_BOOT_V257 delegating to ensure-bitcoinzd single-flight" >> "$SESSION_DIR/logs/entrypoint.log" 2>/dev/null || true
    /rescue/bin/ensure-bitcoinzd.sh >> "$SESSION_DIR/logs/entrypoint-bitcoinzd-start.log" 2>&1
    rc=$?
    echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] ENTRYPOINT_BITCOINZD_BOOT_V257 ensure_rc=$rc" >> "$SESSION_DIR/logs/entrypoint.log" 2>/dev/null || true
  ) &
}
main_entrypoint_boot_bitcoinzd

if [ "${RESCUE_MODE:-rescue}" = "sync-template" ]; then
  exec /rescue/bin/sync-node-until-ready.sh
fi

log_step "initializing SSH users"
/rescue/bin/init-ssh-users.sh
if jq -e '(.rescueMode=="coinbase_production" or .rescueMode=="coinbase_rescue")' "$SESSION_DIR/plan.json" >/dev/null 2>&1; then
  python3 /rescue/bin/shamir-recovery.py init
  mv "/home/${SSH_KEYHOLDER_USER:-keyholder}/.ssh/authorized_keys" /run/btcz-authorized-pending
  chown root:root /run/btcz-authorized-pending
  chmod 600 /run/btcz-authorized-pending
fi

log_step "preparing ssh runtime"
mkdir -p /run/sshd /var/run/sshd /etc/ssh 2>/dev/null || true
chmod 755 /run/sshd /var/run/sshd 2>/dev/null || true

log_step "generating ssh host keys if missing"
ssh-keygen -A >> "$SESSION_DIR/logs/sshd-hostkeys.log" 2>&1 || true

if id keyholder >/dev/null 2>&1; then
  mkdir -p /home/keyholder/.ssh 2>/dev/null || true
  chown -R keyholder:keyholder /home/keyholder/.ssh /home/keyholder 2>/dev/null || true
  chmod 700 /home/keyholder/.ssh 2>/dev/null || true
  chmod 600 /home/keyholder/.ssh/authorized_keys 2>/dev/null || true
fi

log_step "validating sshd config"
if ! /usr/sbin/sshd -t -f /etc/ssh/sshd_config >"$SESSION_DIR/logs/sshd-config-check.log" 2>"$SESSION_DIR/logs/sshd-config-error.log"; then
  log_step "sshd config validation failed"
  cat "$SESSION_DIR/logs/sshd-config-error.log" >&2 || true
  /rescue/bin/write-status.sh sshd_config_failed running || true
  while true; do sleep 3600; done
fi

# v92: start sshd first and keep PID 1 alive with sshd. The signer/watchdog is
# supervised separately. Never wait on a watchdog PID from a subshell: bash returns
# rc=127 (not a child) and the sign/broadcast loop can disappear silently.
log_step "starting sshd"
/usr/sbin/sshd -D -e -f /etc/ssh/sshd_config >> "$SESSION_DIR/logs/sshd.log" 2>&1 &
SSHD_PID=$!

/rescue/bin/write-status.sh preparing_datadir running || true

WATCHDOG_SUPERVISOR_PID=""
start_watchdog_supervisor(){
  (
    set +e
    ATTEMPT=0
    while true; do
      ATTEMPT=$((ATTEMPT+1))
      echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] watchdog start attempt=$ATTEMPT" >> "$SESSION_DIR/logs/watchdog-supervisor.log" 2>/dev/null || true
      /rescue/bin/rescue-watchdog.sh >> "$SESSION_DIR/logs/watchdog.log" 2>&1
      RC=$?
      echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] watchdog exited rc=$RC attempt=$ATTEMPT" >> "$SESSION_DIR/logs/watchdog-supervisor.log" 2>/dev/null || true
      echo "rescue-watchdog exited rc=$RC attempt=$ATTEMPT; supervisor will decide restart" >> "$SESSION_DIR/logs/watchdog-exited.log" 2>/dev/null || true

      # Success/error states should not restart the signer. Keep container alive for UI/debug.
      # Do NOT treat direct_final.hex alone as final failure/success; controller still
      # needs to create txids.json or broadcast_error.json.
      if [ -s "$SESSION_DIR/txids.json" ] || [ -s "$SESSION_DIR/broadcast_error.json" ]; then
        /rescue/bin/write-status.sh watchdog_done running 2>/dev/null || true
        while true; do sleep 3600; done
      fi

      # If keys are already in the inbox and watchdog crashed, restart quickly so
      # the all-keys sign/broadcast flow gets another chance.
      sleep 3
      if [ "$ATTEMPT" -ge 50 ]; then
        # v246: do not permanently give up. Mark degraded but keep supervising.
        /rescue/bin/write-status.sh watchdog_restarting running 2>/dev/null || true
        ATTEMPT=0
        sleep 10
      fi
    done
  ) &
  WATCHDOG_SUPERVISOR_PID=$!
}


# v245: maintain redacted SSH jail debug files. Raw logs stay inside host docker;
# WebUI should pull only /session/safe-debug for human troubleshooting.
(
  while true; do
    /rescue/bin/redact-sensitive-logs.sh >/dev/null 2>&1 || true
    sleep 3
  done
) &

log_step "starting rescue watchdog supervisor"
start_watchdog_supervisor

cleanup(){
  log_step "shutdown requested"
  if [ -n "${WATCHDOG_SUPERVISOR_PID:-}" ]; then kill "$WATCHDOG_SUPERVISOR_PID" 2>/dev/null || true; fi
  kill "$SSHD_PID" 2>/dev/null || true
  if [ -n "${WATCHDOG_SUPERVISOR_PID:-}" ]; then wait "$WATCHDOG_SUPERVISOR_PID" 2>/dev/null || true; fi
  wait "$SSHD_PID" 2>/dev/null || true
}
trap cleanup TERM INT EXIT

wait "$SSHD_PID" || SSHD_RC=$?
SSHD_RC="${SSHD_RC:-0}"
log_step "sshd exited rc=$SSHD_RC; keeping container alive for diagnostics"
/rescue/bin/write-status.sh sshd_exited running 2>/dev/null || true
while true; do sleep 3600; done
