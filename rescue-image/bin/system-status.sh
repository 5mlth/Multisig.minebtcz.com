#!/bin/bash
set -euo pipefail
DATADIR="${BTCZ_DATADIR:-/root/.bitcoinz}"
SSH_PORT="22"
LOAD1="$(awk '{print $1}' /proc/loadavg 2>/dev/null || echo 0)"
MEM_JSON="{}"
if command -v free >/dev/null 2>&1; then
  MEM_JSON="$(free -m | awk '/Mem:/ {printf "{\"totalMB\":%s,\"usedMB\":%s,\"freeMB\":%s,\"usedPercent\":%.1f}", $2,$3,$4,($3/$2)*100}')"
fi
DISK_JSON="{}"
if command -v df >/dev/null 2>&1; then
  DISK_JSON="$(df -Pm "$DATADIR" 2>/dev/null | awk 'NR==2 {gsub("%","",$5); printf "{\"mount\":\"%s\",\"totalMB\":%s,\"usedMB\":%s,\"freeMB\":%s,\"usedPercent\":%s}", $6,$2,$3,$4,$5}')"
fi
PROC_JSON="[]"
if command -v ps >/dev/null 2>&1; then
  PROC_JSON="$(ps -eo pid=,user=,comm=,args= 2>/dev/null | awk '
    BEGIN{print "["; first=1}
    {
      pid=$1; user=$2; comm=$3; args=""; for(i=4;i<=NF;i++){args=args $i (i<NF?" ":"")}
      ok=0
      if (comm ~ /^(bitcoinzd|sshd|sleep|grep|awk|jq|ps|tail|cat|head|sed|date|df|free|sync|rm|chmod|chown|mkdir|mv|tee|tr|wc|sort|find|rsync|entrypoint.sh|keyholder-session.sh|enter-privkey.sh|write-status.sh|rescue-watchdog.sh|wait-opid.sh|rescan-monitor.sh|system-status.sh)$/) ok=1
      if (args ~ /\/rescue\/bin\//) ok=1
      if (ok==0) {
        args="[redacted]";
        if(!first) printf ","; first=0;
        printf "{\"pid\":%s,\"user\":\"%s\",\"comm\":\"%s\",\"args\":\"%s\"}", pid,user,comm,args
      }
    }
    END{print "]"}' | tr -d '\n')"
fi
CONN_JSON="[]"
if command -v ss >/dev/null 2>&1; then
  CONN_JSON="$(ss -tunp 2>/dev/null | awk '
    NR>1 {
      proto=$1; state=$2; local=$5; peer=$6; proc=""; for(i=7;i<=NF;i++){proc=proc $i (i<NF?" ":"")}
      alert=1
      if (peer ~ /^127\./ || peer ~ /^\[::1\]/ || peer == "*:*" || peer == "0.0.0.0:*") alert=0
      if (local ~ /:22$/ || local ~ /\.22$/) alert=0
      if (proc ~ /bitcoinzd/) alert=0
      gsub(/\\/, "\\\\", proc); gsub(/"/, "\\\"", proc);
      if (alert==1) {
        if(!first){printf "["; first=1} else printf ",";
        printf "{\"proto\":\"%s\",\"state\":\"%s\",\"local\":\"%s\",\"peer\":\"%s\",\"process\":\"%s\"}", proto,state,local,peer,proc
      }
    }
    END{if(first) print "]"; else print "[]"}' | tr -d '\n')"
fi
UNPROC_COUNT="$(echo "$PROC_JSON" | jq 'length' 2>/dev/null || echo 0)"
UNCONN_COUNT="$(echo "$CONN_JSON" | jq 'length' 2>/dev/null || echo 0)"
SEC_LEVEL="green"; COMP=false; REASON=""
if [ "${UNPROC_COUNT:-0}" -gt 0 ] || [ "${UNCONN_COUNT:-0}" -gt 0 ]; then
  SEC_LEVEL="yellow"; COMP=false; REASON="Unexpected runtime activity detected in debug monitor. Auto-kill not enabled in TEST mode."
fi
cat <<JSON
{
  "updatedAt":"$(date -u +%Y-%m-%dT%H:%M:%SZ)",
  "load1":"$LOAD1",
  "memory": $MEM_JSON,
  "disk": $DISK_JSON,
  "unexpectedProcesses": $PROC_JSON,
  "unexpectedProcessCount": ${UNPROC_COUNT:-0},
  "unexpectedConnections": $CONN_JSON,
  "unexpectedConnectionCount": ${UNCONN_COUNT:-0}
}
JSON
