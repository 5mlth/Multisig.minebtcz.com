'use strict';
const fs = require('fs');
const path = require('path');
const crypto = require('crypto');
const TTL = 86400;
const number = x => typeof x === 'number' && Number.isFinite(x) && x >= 0 && x <= Number.MAX_SAFE_INTEGER;
const safe = (x, re) => typeof x === 'string' && re.test(x) ? x : null;
const key = x => safe(x,/^(authorized|connected|received|disconnected|unknown)$/);
function project(s, now) {
  if (!s || !number(s.createdAt) || !number(s.updatedAt) || s.createdAt > now + 30 || now - s.createdAt > TTL) return null;
  const out = {};
  for (const k of ['stage','elapsed','totalPct','eta','transferPct','transferBytes','totalBytes','resumeBytes','transferEta']) out[k] = number(s[k]) ? s[k] : null;
  for (const k of ['paused','completed','failed']) out[k] = s[k] === true;
  out.age = Math.max(0, now-s.updatedAt);
  out.active = s.active === true && out.age <= 25;
  out.sessionId = safe(s.sessionId,/^rescue-[0-9]+-[a-f0-9]{8}$/);
  for (const k of ['stream','mode','host']) out[k] = safe(s[k],/^[A-Za-z0-9_-]{1,64}$/);
  out.operation = safe(s.operation,/^[A-Za-z0-9 ()/;:.,_+%=-]{1,120}$/);
  out.checksum = safe(s.checksum,/^(Pending|Verifying|Verified|FAILED|-)$/);
  out.rate = safe(s.rate,/^[0-9.,]+\s*(?:[kKMGT]?(?:i)?B|[KMG])\/s$/);
  out.details={};
  for (let i=4;i<=8;i++) {
    const m=s.details?.[i]||{};out.details[i]=Object.entries(m).filter(([k,v])=>/^(ssh|wg|docker|compose|disk|route|cache_heights|cache_age|template_height|daemon|relay|bootstrap_resume|bootstrap_repair|bootstrap_retry_reason|layout_error)$/.test(k)&&safe(v,/^[A-Za-z0-9 ()/;:.,_+%|=-]{1,160}$/)).map(([,v])=>v);
  }
  out.hostSampleAge = number(s.hostSampleAge) ? s.hostSampleAge+out.age : null;
  const h = s.hostSample || {};
  const p = out.hostSample = {};
  out.nodeAlive = false;
  if (out.hostSampleAge !== null && out.hostSampleAge <= 25) {
    for (const [k,len] of Object.entries({CPU:1,RAM:2,LOAD:3,DISK:2,IO:3,DOCKER:2})) {
      if (Array.isArray(h[k]) && h[k].length === len && h[k].every(number)) p[k] = h[k];
    }
    for (const k of ['ETH','WG']) {
      const a=h[k]; if(Array.isArray(a)&&a.length===4&&safe(a[0],/^[A-Za-z0-9_.-]{1,15}$/)&&a.slice(1).every(number)) p[k]=a;
    }
    p.IO_SCOPE=safe(h.IO_SCOPE,/^(device|host-disks)$/);
    p.CONTAINER=safe(h.CONTAINER,/^(running|stopped|absent|unavailable)$/);
    // Never infer a running node from container state, process names or template RPC.
    out.nodeAlive = !!out.sessionId && s.nodeAlive === true &&
      p.CONTAINER === 'running' && h.NODE === 'running';
    const names=new Set('bitcoinzd bitcoinz-cli sshd sshd-session bash sh dash python3 python node tini sleep tar dd cat jq flock timeout curl wget rescue-watchdog entrypoint.sh write-status.sh enter-privkey.sh other'.split(' '));
    p.processes=Array.isArray(h.processes)?h.processes.slice(0,12).filter(a=>Array.isArray(a)&&a.length===4&&a.slice(0,3).every(number)&&Number.isInteger(a[0])&&a[0]>0&&a[0]<2**31).map(a=>[...a.slice(0,3),names.has(a[3])?a[3]:'other']):[];
    if(Array.isArray(h.SHAMIR)&&h.SHAMIR.length===3&&h.SHAMIR.every(x=>['saved','received','waiting'].includes(x))) p.SHAMIR=h.SHAMIR;
    if(Array.isArray(h.KEYS)&&h.KEYS.length===5&&h.KEYS.slice(0,3).every(key)) p.KEYS=[...h.KEYS.slice(0,3),safe(h.KEYS[3],/^(ready_for_keys|waiting_keys|keys_ready|importing_keys|preparing_datadir|bootstrap_extracting|bootstrap_not_ready|host_node_starting|host_node_not_running|stream_syncing|rescanning|redeem_validating|redeem_validation_ok|coinbase_wallets_rebuilt|rescue_plan_loaded|shielding|shielded|returning|verifying|completed_no_wipe|failed|wipe_refused|signing_all|awaiting_broadcast|direct_t3_spend|opid_pool_wait|unknown|shamir_[a-z_]{1,60}|(?:shielding|returning|confirming_return)_batch_[0-9]{1,6})$/)||'unknown',safe(h.KEYS[4],/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$/)];
  }
  return out;
}
function readSnapshot(root, name, now) {
  let fd;
  try {
    if (!fs.lstatSync(root).isDirectory()) return null;
    fd=fs.openSync(path.join(root,name+'.json'),fs.constants.O_RDONLY|fs.constants.O_NOFOLLOW|fs.constants.O_NONBLOCK);
    const st=fs.fstatSync(fd);
    if(!st.isFile()||st.size>65536||(st.mode&0o077)!==0) return null;
    const bytes=Buffer.alloc(65537);
    const n=fs.readSync(fd,bytes,0,bytes.length,0);
    if(n>65536) return null;
    return project(JSON.parse(bytes.subarray(0,n).toString('utf8')),now);
  } catch { return null; } finally { if(fd!==undefined)fs.closeSync(fd); }
}
function withResumeTelemetry(root, snapshot, now) {
  if (!snapshot?.sessionId) return snapshot;
  const latest=readSnapshot(root,snapshot.sessionId+'.telemetry',now);
  if (!latest || latest.sessionId!==snapshot.sessionId || latest.age>25 || latest.age>snapshot.age) return snapshot;
  // Reattachment can update only the live host fields, not the deployment or bearer token.
  return {...snapshot,hostSample:latest.hostSample,hostSampleAge:latest.hostSampleAge,nodeAlive:latest.nodeAlive};
}
function readLiveDashboard(root, token, now=Date.now()/1000) {
  if (!safe(token,/^[a-f0-9]{64}$/)) return null;
  const digest=crypto.createHash('sha256').update(token).digest('hex');
  return withResumeTelemetry(root,readSnapshot(root,digest,now),now);
}
function readPublicDashboard(root, session, now=Date.now()/1000) {
  if(!safe(session,/^rescue-[0-9]+-[a-f0-9]{8}$/))return null;
  const s=withResumeTelemetry(root,readSnapshot(root,session,now),now);
  if(!s||s.sessionId!==session)return null;
  const h=s.hostSample||{}, publicHost={};
  for(const k of ['CPU','RAM','DISK','LOAD','IO','DOCKER','CONTAINER','KEYS','SHAMIR']) if(h[k]!=null)publicHost[k]=h[k];
  // Public network throughput only, never real interface names, addresses or ports.
  for(const k of ['ETH','WG'])if(h[k])publicHost[k]=[k,...h[k].slice(1)];
  // Limit keyholder telemetry to state labels (no extra error/diagnostic text).
  if(publicHost.KEYS)publicHost.KEYS=[...publicHost.KEYS.slice(0,3),publicHost.KEYS[3],publicHost.KEYS[4]];
  const {stage,elapsed,totalPct,eta,transferPct,transferBytes,totalBytes,resumeBytes,rate,transferEta,checksum,paused,completed,failed,age,active,stream,mode,hostSampleAge}=s;
  // Operations originate from curated wizard labels; omit all arbitrary details.
  const operation=s.failed?"Operation failed":new Set(["Authenticated SSH connected", "Blockchain connection interrupted; reconnecting", "Blockchain snapshot installed", "Blockchain snapshot needs refresh", "Blockchain snapshot packed", "Blockchain snapshot within limits", "Blockchain template ready", "Building and starting Docker", "Building rescue package", "Checking authenticated SSH", "Creating blockchain snapshot", "Deployment complete", "Docker blockchain extraction complete", "Docker image layer download", "Docker is missing on host", "Download complete; extracting snapshot", "Downloading blockchain snapshot", "Extracting blockchain into Docker", "Host blockchain archive packed", "Host blockchain cache reused", "Host directories prepared", "Identifying blockchain snapshot", "Operation failed", "Operation reported an error", "Package extracted", "Package uploaded; extracting", "Packing blockchain snapshot", "Packing host blockchain archive", "Parameter transfer and checksum complete", "Parameters verified - cache reused", "Permission denied", "Preparing Docker blockchain archive", "Preparing blockchain and parameters", "Preparing remote layout", "Preparing transaction plan", "Remote host prepared", "Rescue daemon ready", "Rescue directory prepared", "Rescue host started", "Rescue monitoring", "Signing relay started", "Snapshot uploaded; extracting", "Starting Docker and signing relay", "Starting signing relay", "Stopping template daemon for snapshot", "Synchronizing template blockchain", "Template blockchain synchronized", "Transferring proving parameters", "Uploading and extracting package", "Uploading blockchain snapshot", "Uploading rescue package", "Verifying blockchain snapshot SHA256", "Waiting for coordinator RPC", "Waiting for template RPC"]).has(s.operation)?s.operation:null;
  return {sessionId:session,stage,elapsed,totalPct,eta,transferPct,transferBytes,totalBytes,resumeBytes,rate,transferEta,checksum,paused,completed,failed,age,active,stream,mode,operation,hostSampleAge,nodeAlive:s.nodeAlive,hostSample:publicHost};
}
// The compact status can expose only the explicitly reported public signing port.
function readSigningRelayPort(root,session,now=Date.now()/1000) {
  if(!safe(session,/^rescue-[0-9]+-[a-f0-9]{8}$/)) return null;
  const s=readSnapshot(root,session,now);
  if(!s || s.sessionId!==session || s.failed) return null;
  const line=s.details?.[8]?.find(v=>/^Signing relay TCP port: [0-9]{1,5}$/.test(v));
  const port=Number(line?.split(': ')[1]);
  return Number.isInteger(port)&&port>=1&&port<=65535?port:null;
}
module.exports={readLiveDashboard,readPublicDashboard,readSigningRelayPort,project};
