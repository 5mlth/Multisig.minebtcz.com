#!/usr/bin/env bash
# Read-only sampling on the dedicated host. Only fixed-format public metrics.
set -u
export LC_ALL=C
base="${1:-/opt/btcz-rescue-host}"
session="${2:-}"
container=btcz-dedicated-rescue-session
[ -d "$base" ] || base=/
# awk's default numeric print rounds large counters on long-running hosts.
cpu(){ awk '/^cpu /{s=0;for(i=2;i<=9;i++)s+=$i; printf "%.0f %.0f\n",s,$5+$6;exit}' /proc/stat; }
dev="$(findmnt -n -o MAJ:MIN -T "$base" 2>/dev/null | awk 'NR==1{print $1}')"
scope=device
# Some filesystems (e.g. btrfs) report a virtual mount ID. Try the
# explicitly reported backing source before falling back to host disks.
has_dev(){ awk -v dev="$1" '($1":"$2)==dev{found=1}END{exit !found}' /proc/diskstats; }
if ! has_dev "$dev"; then
  src="$(findmnt -n -o SOURCE -T "$base" 2>/dev/null | head -1)"
  src="${src%%\[*}"
  if [[ "$src" == /dev/* && -b "$src" ]]; then
    dev="$(lsblk -dn -o MAJ:MIN -- "$src" 2>/dev/null | awk 'NR==1{print $1}')"
  fi
fi
devs="$dev"
if ! has_dev "$dev"; then
  scope=host-disks
  devs=""
  # Whole non-virtual devices only: no partition/mapper/RAID double-counting.
  for block in /sys/block/*; do
    target="$(readlink -f "$block" 2>/dev/null || true)"
    [[ "$target" == /sys/devices/* && "$target" != /sys/devices/virtual/* ]] || continue
    [[ -r "$block/dev" ]] || continue
    read -r id < "$block/dev" || continue
    [[ "$id" =~ ^[0-9]+:[0-9]+$ ]] && devs="$devs $id"
  done
fi
disc(){ awk -v devs="$devs" 'BEGIN{n=split(devs,d);for(i=1;i<=n;i++)wanted[d[i]]=1} ($1":"$2) in wanted {printf "%s %.0f %.0f %.0f\n",$1":"$2,$6,$10,$13}' /proc/diskstats; }
iface="$(ip -o route show default 2>/dev/null | awk '{for(i=1;i<NF;i++)if($i=="dev"){print $(i+1);exit}}')"
wg="$(ip -o link show type wireguard 2>/dev/null | awk -F': ' 'NR==1{print $2}')"
net(){ local n="$1"; [[ "$n" =~ ^[a-zA-Z0-9_.-]{1,15}$ ]] || return 0; local r t; read -r r < "/sys/class/net/$n/statistics/rx_bytes" && read -r t < "/sys/class/net/$n/statistics/tx_bytes" && echo "$r $t"; }
a="$(cpu)"; b="$(disc)"; c="$(net "$iface" 2>/dev/null)"; d="$(net "$wg" 2>/dev/null)"
read -r start _ < /proc/uptime
sleep 1
a2="$(cpu)"; b2="$(disc)"; c2="$(net "$iface" 2>/dev/null)"; d2="$(net "$wg" 2>/dev/null)"
read -r end _ < /proc/uptime
awk -v a="$a" -v b="$a2" 'BEGIN{split(a,x);split(b,y);t=y[1]-x[1];if(t>0)printf "CPU %.1f\n",100*(1-(y[2]-x[2])/t)}'
awk '/^MemTotal:/{t=$2}/^MemAvailable:/{a=$2;ok=1}END{if(t>0&&ok)printf "RAM %.0f %.0f\n",t-a,t}' /proc/meminfo
awk '{print "LOAD",$1,$2,$3}' /proc/loadavg
df -P -B1 "$base" 2>/dev/null | awk 'NR==2{print "DISK",$3,$2}'
# Sum read/write throughput for selected devices; busy is the busiest
# device, not a sum of percentages. Skip resets and incomplete samples.
awk -v a="$b" -v b="$b2" -v scope="$scope" -v dt="$(awk -v s="$start" -v e="$end" 'BEGIN{print e-s}')" '
BEGIN{
  if(a==""||b==""||dt<=0)exit
  n=split(a,old,"\n"); m=split(b,new,"\n")
  for(i=1;i<=n;i++){split(old[i],x);r[x[1]]=x[2];w[x[1]]=x[3];t[x[1]]=x[4]}
  for(i=1;i<=m;i++){split(new[i],y);id=y[1];if(!(id in r)||y[2]<r[id]||y[3]<w[id]||y[4]<t[id])continue
    rd+=y[2]-r[id];wr+=y[3]-w[id];busy=(y[4]-t[id])/dt/10;if(busy>max)max=busy;ok++}
  if(ok==n&&ok==m) printf "IO %.0f %.0f %.1f\nIO_SCOPE %s\n",rd*512/dt,wr*512/dt,max,scope
}'
for kind in ETH WG; do
  if [ "$kind" = ETH ]; then n="$iface"; x="$c"; y="$c2"; else n="$wg"; x="$d"; y="$d2"; fi
  [[ "$n" =~ ^[a-zA-Z0-9_.-]{1,15}$ ]] || continue
  [ "$kind" != WG ] || [ "$n" != "$iface" ] || continue
  speed=0
  if [ "$kind" = ETH ]; then read -r speed < "/sys/class/net/$n/speed" 2>/dev/null || speed=0; [[ "$speed" =~ ^[0-9]+$ ]] || speed=0; fi
  awk -v k="$kind" -v n="$n" -v a="$x" -v b="$y" -v s="$start" -v e="$end" -v speed="$speed" 'BEGIN{if(a==""||b==""||e<=s)exit;split(a,x);split(b,y);if(y[1]>=x[1]&&y[2]>=x[2])printf "%s %s %.0f %.0f %s\n",k,n,(y[1]-x[1])/(e-s),(y[2]-x[2])/(e-s),speed}'
done
running="$(timeout 3 docker inspect --format '{{.State.Running}}' "$container" 2>/dev/null)" || running=unknown
if [ "$running" != true ]; then
  # Distinguish missing/stopped containers from an unavailable Docker daemon.
  if [ "$running" = false ]; then echo "CONTAINER stopped"
  elif timeout 3 docker ps -a --format '{{.Names}}' >/dev/null 2>&1; then echo "CONTAINER absent"
  else echo "CONTAINER unavailable"; fi
  exit 0
fi
echo "CONTAINER running"
timeout 4 docker stats --no-stream --format '{{.CPUPerc}} {{.MemPerc}}' "$container" 2>/dev/null | awk '$1~/^[0-9.]+%$/&&$2~/^[0-9.]+%$/{gsub(/%/,"");print "DOCKER",$1,$2}'
# No args, env or command lines. Mask unknown executable names on the host.
timeout 3 docker top "$container" -eo pid,pcpu,rss,comm 2>/dev/null | awk 'NR>1&&$1~/^[0-9]+$/&&$2~/^[0-9.]+$/&&$3~/^[0-9]+$/{n=$4;if(n!~/^(bitcoinzd|bitcoinz-cli|sshd|sshd-session|bash|sh|dash|python3|python|node|tini|sleep|tar|dd|cat|jq|flock|timeout|curl|wget|rescue-watchdog|entrypoint.sh|write-status.sh|enter-privkey.sh)$/)n="other";print "PROC",$1,$2,$3,n}' | sort -k3,3nr | head -12
# Only the current expected session; never transport status.json or debug fields.
if [[ "$session" =~ ^rescue-[a-zA-Z0-9_-]{1,100}$ ]]; then
  timeout 3 docker exec -i "$container" bash -s -- "$session" <<'BTCZ_KEY_STATUS' 2>/dev/null || true
sid="$1"
hash="$(jq -er --arg sid "$sid" 'select(.sessionId==$sid) | .planHash | select(type=="string" and test("^[a-fA-F0-9]{64}$"))' /session/plan.json)" || exit 0
# Exact process name and state, inside the matching session container.
# Never send command lines, RPC credentials or arguments.
if node_ps="$(ps -eo comm=,stat= 2>/dev/null)"; then
  printf '%s\n' "$node_ps" | awk '$1=="bitcoinzd" && $2~/^[RSDI]/ {live=1} END{print "NODE", live?"running":"stopped"}'
else
  echo "NODE unavailable"
fi
receipt(){
  jq -r --arg k "$1" --arg h "$hash" '.keyholder==$k and .planHash==$h and (.receivedAt|type=="string") or (.keyholder==$k and .planHash==$h and .state=="received")' "/session/inbox/$1/receipt.json" "/session/inbox/$1/state.json" 2>/dev/null | grep -qx true && echo received || echo unknown
}
# Read only receipt/state metadata; no private input or debug output.
jq -r --arg sid "$sid" --arg r1 "$(receipt k1)" --arg r2 "$(receipt k2)" --arg r3 "$(receipt k3)" --slurpfile plan /session/plan.json '
    def state: if .=="authorized" or .=="connected" or .=="received" or .=="disconnected" then . else "unknown" end;
    if $plan[0].sessionId == $sid and ($plan[0].planHash|type)=="string" and ($plan[0].planHash|test("^[a-fA-F0-9]{64}$")) and .planHash==$plan[0].planHash then
      ["KEYS", (if $r1=="received" then $r1 else (.keyholders.k1|state) end), (if $r2=="received" then $r2 else (.keyholders.k2|state) end), (if $r3=="received" then $r3 else (.keyholders.k3|state) end),
       (if (.phase|type)=="string" and (.phase|test("^(ready_for_keys|waiting_keys|keys_ready|importing_keys|preparing_datadir|bootstrap_extracting|bootstrap_not_ready|host_node_starting|host_node_not_running|stream_syncing|rescanning|redeem_validating|redeem_validation_ok|coinbase_wallets_rebuilt|rescue_plan_loaded|shielding|shielded|returning|verifying|completed_no_wipe|failed|wipe_refused|signing_all|awaiting_broadcast|direct_t3_spend|opid_pool_wait|shielding_batch_[0-9]{1,6}|returning_batch_[0-9]{1,6}|confirming_return_batch_[0-9]{1,6}|shamir_[a-z_]{1,60})$")) then .phase else "unknown" end),
       (if (.updatedAt|type)=="string" and (.updatedAt|test("^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$")) then .updatedAt else "-" end)]|join(" ")
    else empty end' /session/status.json 2>/dev/null || printf 'KEYS %s %s %s unknown -\n' "$(receipt k1)" "$(receipt k2)" "$(receipt k3)"
if [ -s /session/shamir-manifest.json ]; then
  printf 'SHAMIR'
  for slot in k1 k2 k3; do
    if [ -f /run/btcz-shamir-recovery ]; then
      if [ -s "/dev/shm/btcz-shamir/$slot/recovery" ] ||
         { [ ! -L /session/zwallet-public.json ] && [ "$(stat -c '%u:%a' /session/zwallet-public.json 2>/dev/null)" = 0:644 ] &&
           jq -e --arg sid "$sid" '.sessionId==$sid' /session/zwallet-public.json >/dev/null 2>&1; }; then printf ' received'; else printf ' waiting'; fi
    else
      if [ -s "/dev/shm/btcz-shamir/$slot/confirmed" ]; then printf ' saved'; else printf ' waiting'; fi
    fi
  done
  printf '\n'
fi
BTCZ_KEY_STATUS
fi
