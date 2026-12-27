#!/usr/bin/env python3
"""Read deployment events, never print arbitrary child output."""
import datetime
import math
import ipaddress
import os
import re
import select
import shutil
import signal
import sys
import time
import json
import termios
import textwrap
import subprocess
import importlib.util
_web_spec=importlib.util.spec_from_file_location("rescue_live_web",os.path.join(os.path.dirname(os.path.abspath(__file__)),"rescue_live_web.py"))
web_live=importlib.util.module_from_spec(_web_spec)
_web_spec.loader.exec_module(web_live)

STEPS = ("Select stream", "Mode / Rescue Z wallet", "Select dedicated host",
         "Verify WireGuard / SSH", "Prepare transaction plan",
         "Build host package", "Deploy over WireGuard", "Start rescue / relay")
EVENTS = (
    ("RESCUE_IMAGE_SOURCE_UNREADABLE", "Rescue image source missing or unreadable"),
    ("RESCUE_IMAGE_COPY_FAILED", "Rescue image copy failed"),
    ("RESCUE_IMAGE_COPY_INVALID", "Rescue image copy validation failed"),
    ("SSH: OK", "Authenticated SSH connected"),
    ("Docker: missing", "Docker is missing on host"),
    ("RPC_RESCAN_IN_PROGRESS", "Waiting for coordinator RPC"),
    ("SYNC_BOOTSTRAP_OK", "Host directories prepared"),
    ("PARAMS_TRANSFER_SIZE_BYTES=", "Transferring proving parameters"),
    ("BOOTSTRAP_IDENTITY_START", "Identifying blockchain snapshot"),
    ("BOOTSTRAP_VERIFY_START", "Verifying blockchain snapshot SHA256"),
    ("BOOTSTRAP_UPLOAD_COMPLETE", "Snapshot uploaded; extracting"),
    ("BOOTSTRAP_REMOTE_CACHE_READY", "Blockchain snapshot installed"),
    ("BOOTSTRAP_HOST_TAR_BUILD_START", "Packing host blockchain archive"),
    ("BOOTSTRAP_HOST_TAR_BUILD_OK", "Host blockchain archive packed"),
    ("Starting dedicated rescue Docker", "Building and starting Docker"),
    ("BOOTSTRAP_HOST_TAR_V259", "Preparing Docker blockchain archive"),
    ("BOOTSTRAP_DOCKER_STREAM_EXTRACT_START", "Extracting blockchain into Docker"),
    ("BOOTSTRAP_DOCKER_STREAM_EXTRACT_OK", "Docker blockchain extraction complete"),
    ("HOST_DOCKER_BITCOINZD_OK", "Rescue daemon ready"),
    ("HOST_PACKAGE_STARTED", "Rescue host started"),
    ("ZCASH_PARAMS_REUSE_OK", "Parameters verified - cache reused"),
    ("PARAMS_SYNC_OK", "Parameter transfer and checksum complete"),
    ("WAIT_TEMPLATE_RPC_HEIGHT", "Waiting for template RPC"),
    ("WAIT_TEMPLATE_FULL_SYNC", "Synchronizing template blockchain"),
    ("DAEMON_SYNCING", "Synchronizing template blockchain"),
    ("TEMPLATE_FULL_SYNC_OK", "Template blockchain synchronized"),
    ("BOOTSTRAP_REBUILD_REQUIRED", "Blockchain snapshot needs refresh"),
    ("BOOTSTRAP_KEYHOLDER_CACHE_REUSE_OK", "Host blockchain cache reused"),
    ("BOOTSTRAP_REMOTE_CACHE_REUSE_OK", "Host blockchain cache reused"),
    ("BOOTSTRAP_REUSE_OK", "Blockchain snapshot within limits"),
    ("Creating coherent local template snapshot", "Creating blockchain snapshot"),
    ("Stopping ONLY", "Stopping template daemon for snapshot"),
    ("Packing HTTPS bootstrap", "Packing blockchain snapshot"),
    ("BOOTSTRAP_CREATED_OK", "Blockchain snapshot packed"),
    ("HTTPS_TEMPLATE_BOOTSTRAP_DOWNLOAD_START", "Downloading blockchain snapshot"),
    ("Template cache missing; trying HTTPS", "Downloading blockchain snapshot"),
    ("Downloading HTTPS template bootstrap", "Downloading blockchain snapshot"),
    ("HTTPS_TEMPLATE_BOOTSTRAP_DOWNLOAD_OK", "Download complete; extracting snapshot"),
    ("HTTPS_TEMPLATE_BOOTSTRAP_OK", "Blockchain snapshot installed"),
    ("TEMPLATE_SYNC_OK", "Blockchain template ready"),
    ("REMOTE_LAYOUT_RESET_OK", "Rescue directory prepared"),
    ("BOOTSTRAP_OK", "Remote host prepared"),
    ("DEPLOY_OK", "Package extracted"),
    ("Starting VPS signing relay", "Starting signing relay"),
    ("RELAY_OK", "Signing relay started"),
)

# Initial estimates, in seconds, for each actual wizard operation. These
# are seed budgets, not measured durations or guarantees. The active budget
# is replaced by measured transfer ETA as soon as telemetry arrives.
TASKS = (
    ("Checking authenticated SSH", 8),
    ("Preparing transaction plan", 30),
    ("Preparing blockchain and parameters", 240),
    ("Building rescue package", 25),
    ("Preparing remote layout", 15),
    ("Uploading and extracting package", 60),
    ("Starting Docker and signing relay", 120),
)
HINTS = (
    "Authorized stream and transaction scope",
    "Coinbase or transparent rescue mode",
    "Dedicated host identity; credentials hidden",
    "Authenticated SSH over WireGuard",
    "Coordinator UTXO scan and plan validation",
    "Parameter checks, chain cache, package build",
    "Archive transfer, extraction and permissions",
    "Docker build, blockchain extraction, RPC and relay",
)
def eta_seconds(value):
    if not value: return None
    if ":" in value:
        n = 0
        for field in value.split(":"): n = n*60+int(field)
        return n
    matches = re.findall(r"(\d+)([hms])", value)
    if matches: return sum(int(v)*{"h":3600,"m":60,"s":1}[u] for v,u in matches)
    return None

def gauge(pct, width=20):
    filled = min(width, max(0, int(pct*width/100)))
    return "["+"#"*filled+"-"*(width-filled)+f"] {pct:5.1f}%"

def safe_state_path():
    return os.environ.get("BTCZ_DASHBOARD_STATE", "")

def load_state():
    try:
        with open(safe_state_path()) as f: return json.load(f)
    except (OSError, ValueError): return {}

def store_state(state):
    path = safe_state_path()
    if not path: return
    try:
        fd = os.open(path+".tmp", os.O_WRONLY|os.O_CREAT|os.O_TRUNC,0o600)
        with os.fdopen(fd,"w") as f:
            os.fchmod(f.fileno(),0o600)
            json.dump(state,f)
        os.replace(path+".tmp",path)
    except OSError: pass

def duration(sec):
    return str(datetime.timedelta(seconds=max(0, int(sec))))

def mib(n):
    return f"{n / 1048576:,.1f} MiB"

# Strictly typed telemetry; remote output is never rendered verbatim.
PROC_NAMES = frozenset("bitcoinzd bitcoinz-cli sshd sshd-session bash sh dash python3 python node tini sleep tar dd cat jq flock timeout curl wget rescue-watchdog entrypoint.sh write-status.sh enter-privkey.sh other".split())
KEY_STATES = frozenset(("authorized", "connected", "received", "disconnected", "unknown"))
PHASES = frozenset("ready_for_keys waiting_keys keys_ready importing_keys preparing_datadir bootstrap_extracting bootstrap_not_ready host_node_starting host_node_not_running stream_syncing rescanning redeem_validating redeem_validation_ok coinbase_wallets_rebuilt rescue_plan_loaded shielding shielded returning verifying completed_no_wipe failed wipe_refused signing_all awaiting_broadcast direct_t3_spend opid_pool_wait unknown".split())

def parse_telemetry(raw):
    result = {"processes": []}
    def nums(fields):
        if not all(re.fullmatch(r"[0-9]{1,18}(?:\.[0-9]{1,6})?", x) for x in fields):
            raise ValueError
        return [float(x) for x in fields]
    for line in raw[:16384].splitlines():
        try:
            kind, *a = line.split()
            sizes = {"CPU":1, "RAM":2, "LOAD":3, "DISK":2, "IO":3, "DOCKER":2}
            if kind in sizes and len(a)==sizes[kind]:
                result[kind] = nums(a)
            elif kind=="IO_SCOPE" and a in (["device"],["host-disks"]):
                result[kind]=a[0]
            elif kind in ("ETH","WG") and len(a)==4 and re.fullmatch(r"[A-Za-z0-9_.-]{1,15}",a[0]):
                result[kind] = [a[0], *nums(a[1:])]
            elif kind=="CONTAINER" and len(a)==1 and a[0] in ("running","stopped","absent","unavailable"):
                result[kind]=a[0]
            elif kind=="NODE" and len(a)==1 and a[0] in ("running","stopped","unavailable"):
                result[kind]=a[0]
            elif kind=="PROC" and len(a)==4 and len(result["processes"])<12:
                pid,cpu,rss=nums(a[:3])
                if pid.is_integer() and 0<pid<2**31:
                    result["processes"].append((int(pid),cpu,rss,a[3] if a[3] in PROC_NAMES else "other"))
            elif kind=="SHAMIR" and len(a)==3 and all(x in ("saved","received","waiting") for x in a):
                result[kind]=a
            elif kind=="KEYS" and len(a)==5 and all(x in KEY_STATES for x in a[:3]):
                if a[3] not in PHASES and not re.fullmatch(r"(?:(?:shielding|returning|confirming_return)_batch_[0-9]{1,6}|shamir_[a-z_]{1,60})",a[3]):
                    a[3]="unknown"
                if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z",a[4]):
                    a[4]="-"
                result[kind]=a
        except (ValueError, OverflowError):
            continue
    return result if "CPU" in result or "CONTAINER" in result else {}

class HostSampler:
    def __init__(self, d):
        self.d=d
        self.enabled=bool(d.stage>=5 and d.host and d.wg_ip!="-" and d.ssh_user!="-" and os.environ.get("BTCZ_DASHBOARD_TELEMETRY")=="1")
        self.proc=None
        self.next=0
        self.deadline=0
    def stop(self):
        if self.proc is not None:
            try: os.killpg(self.proc.pid, signal.SIGKILL)
            except ProcessLookupError: pass
            self.proc.communicate()
            self.proc=None
    def tick(self):
        if not self.enabled: return
        now=time.monotonic()
        if self.proc is not None:
            if self.proc.poll() is not None:
                raw,_=self.proc.communicate()
                data=parse_telemetry(raw.decode("utf-8","replace")) if self.proc.returncode==0 else {}
                if self.d.reattached and data.get("CONTAINER")=="running" and "NODE" not in data:
                    # Host resources are useful, but never attribute another session's
                    # container/processes to the pinned rescue.
                    for k in ("DOCKER","processes","KEYS","SHAMIR"): data.pop(k,None)
                    data["CONTAINER"]="unavailable"
                if data:
                    self.d.record_host_sample(data,now)
                if self.d.reattached:
                    self.d.resume_observed=True
                self.d.host_error=not bool(data)
                self.proc=None
                self.next=now+5
            elif now>=self.deadline:
                self.stop()
                self.d.host_error=True
                if self.d.reattached: self.d.resume_observed=True
                self.next=now+5
        elif now>=self.next:
            env={**os.environ, "BTCZ_DEDICATED_HOST_ID":self.d.host,
                 "BTCZ_DEDICATED_HOST_WG_IP":self.d.wg_ip,
                 "BTCZ_DEDICATED_HOST_USER":self.d.ssh_user}
            script=os.path.join(os.path.dirname(os.path.abspath(__file__)),"remote-host-orchestrator.sh")
            try:
                self.proc=subprocess.Popen([script,"telemetry",self.d.session_id if self.d.reattached else os.environ.get("BTCZ_DASHBOARD_SESSION","")],
                    stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,
                    env=env,start_new_session=True)
                self.deadline=now+22
            except OSError:
                self.d.host_error=True
                if self.d.reattached: self.d.resume_observed=True
                self.next=now+5

class Dashboard:
    def __init__(self, stage, title, stream, elapsed):
        self.stage, self.title = stage, title
        self.host_sample={}
        self.host_sample_at=0
        self.host_history=[]
        self.host_error=False
        self.cluster=False
        self.cluster_enabled=os.environ.get("BTCZ_DASHBOARD_TELEMETRY")=="1"
        self.standalone=False
        self.reattached=False
        self.resume_host=""
        self.resume_cleaned=False
        self.resume_observed=False
        self.replay=None
        self.replay_state="INTERRUPTED"
        self.replay_elapsed=0
        self.setup_rows=None
        self.setup_prompt=""
        self.setup_cursor=1
        self.setup_page=0
        self.setup_pages=1
        self.stream = re.sub(r"[^A-Za-z0-9_-]", "", stream)[:20]
        self.start = time.monotonic() - elapsed
        self.task_start = time.monotonic()
        self.status = title
        self.progress = ""
        self.bytes_total = 0
        self.detail = ""
        self.events = []
        self.last_line = ""
        self.last_plain = 0
        self.phase_start = self.task_start
        self.transfer_pct = None
        self.transfer_eta = None
        self.transfer_at = self.task_start
        self.transfer_bytes = None
        self.rate = None
        self.expanded = stage
        self.focus = stage
        self.key_buffer = b""
        self.rate_samples = {}
        self.resume_offset = 0
        self.bootstrap_confirmed = None
        self.retry_cause = ""
        self.paused_estimate = None
        self.checksum = "-"
        self.page = 0
        self.transfer_history = []
        self.layer_id = None
        self.detail_cache = {}
        self.metrics = {}
        self.state = load_state()
        if not isinstance(self.state,dict): self.state = {}
        self.mode = os.environ.get("BTCZ_DASHBOARD_MODE","")
        if self.mode not in ("coinbase_production","t3_transparent_spendable"): self.mode = "-"
        self.host = re.sub(r"[^A-Za-z0-9_-]", "", os.environ.get("BTCZ_DASHBOARD_HOST",""))[:24]
        raw_ip = os.environ.get("BTCZ_DASHBOARD_WG_IP","")
        try: self.wg_ip = str(ipaddress.ip_address(raw_ip))
        except ValueError: self.wg_ip = "-"
        raw_user = os.environ.get("BTCZ_DASHBOARD_SSH_USER","")
        self.ssh_user = raw_user if re.fullmatch(r"[a-zA-Z0-9_-]{1,32}",raw_user) else "-"
        self.config_t3 = address(os.environ.get("BTCZ_DASHBOARD_T3",""),"t3")
        raw_holders = os.environ.get("BTCZ_DASHBOARD_HOLDERS","")
        self.holders = [x.strip() for x in raw_holders.upper().split(",") if re.fullmatch(r"[A-Z0-9_]{1,32}",x.strip())][:3]
        self.quorum = re.sub(r"[^0-9/]", "", os.environ.get("BTCZ_DASHBOARD_QUORUM",""))[:12]

    def phase(self, label):
        if label != self.status:
            if self.transfer_pct is not None:
                self.transfer_history.append(self.status+": "+self.progress+" "+self.detail)
                self.transfer_history = self.transfer_history[-4:]
            self.status = label
            self.progress = self.detail = ""
            self.bytes_total = 0
            self.transfer_pct = self.transfer_eta = self.transfer_bytes = self.rate = None
            self.phase_start = time.monotonic()
            self.rate_samples.clear()
            self.events = (self.events + [label])[-3:]

    def meter(self, pct, eta=None, rate=None, count=None):
        self.transfer_pct = min(100, max(0, float(pct)))
        self.transfer_eta = eta
        self.transfer_at = time.monotonic()
        self.rate, self.transfer_bytes = rate, count
        # Sample only reported rates, never invent values during stalls.
        if rate:
            m=re.fullmatch(r"(\d+(?:\.\d+)?)\s*([kKMGT]?)(i?)B/s",rate)
            if m:
                power={"":0,"K":1,"M":2,"G":3,"T":4}[m[2].upper()]
                bps=float(m[1])*(1024 if m[3] else 1000)**power
                sec=int(self.transfer_at)
                self.rate_samples[sec]=bps
                self.rate_samples={k:v for k,v in self.rate_samples.items() if k>=sec-59}
        self.progress = gauge(self.transfer_pct)
        self.detail = " | ".join(x for x in (
            (mib(count)+" / "+mib(self.bytes_total)) if count is not None and self.bytes_total else
            ("Total "+mib(self.bytes_total)) if self.bytes_total else "",
            rate or "", "ETA "+duration(eta) if eta is not None else "") if x)

    def remaining(self, now=None):
        now = time.monotonic() if now is None else now
        elapsed = max(0, now-self.task_start)
        phase_age = max(0, now-self.phase_start)
        index = next((i for i,(label,_) in enumerate(TASKS) if label == self.title), None)
        if index is None: index = {4:0,5:1,6:2,7:5,8:6}.get(self.stage,2)
        budget = TASKS[index][1]
        future = sum(v for _,v in TASKS[index+1:])
        active = max(5, budget-elapsed, elapsed*0.15)
        # Cache hits skip estimated upload/extraction; active transfer ETA
        # replaces the initial budget. Unknown stalls extend it instead of
        # automatically counting down to zero.
        if self.status in ("Host blockchain cache reused","Blockchain template ready","Signing relay started"):
            active = 5
        elif self.transfer_eta is not None:
            age = max(0, now-self.transfer_at)
            active = max(5, self.transfer_eta-age, age*.5)
            # Follow-up work: checksum, possible blockchain transfer, extraction,
            # validation/relay. These are still estimates.
            active += 80 if self.status == "Transferring proving parameters" else 35
        elif self.status in ("Snapshot uploaded; extracting","Download complete; extracting snapshot",
                             "Package uploaded; extracting","Extracting blockchain into Docker"):
            active = max(10, 45-phase_age, phase_age*.25)
        return max(1, active+future)

    def estimate_paused(self, now=None):
        now=time.monotonic() if now is None else now
        return (self.reattached and self.replay_state in ("INTERRUPTED","FAILED")) or self.paused_estimate is not None or (
            self.status=="Uploading blockchain snapshot" and self.transfer_eta is not None
            and now-self.transfer_at>5)

    def overall(self, now=None):
        now = time.monotonic() if now is None else now
        if self.reattached: return self.replay or (0.0, 0)
        if self.standalone: return 100.0, 0
        if self.paused_estimate is not None:
            return self.paused_estimate
        if self.estimate_paused(now):
            now=self.transfer_at
        elapsed = max(0, now-self.start)
        remaining = self.remaining(now)
        return min(99.0, 100*elapsed/(elapsed+remaining)), remaining

    def save(self):
        if self.stage < 4: return
        key = str(self.stage)
        prev = self.state.get(key,{})
        seconds = round(time.monotonic()-self.task_start)
        self.state[key] = {**prev, "seconds": int(prev.get("seconds",0))+seconds,
                           "status": self.status, "progress":self.progress, "detail":self.detail,
                           "transfers": (prev.get("transfers",[])+self.transfer_history)[-4:],
                           "events": (prev.get("events",[])+self.events)[-6:],
                           "metrics": {**prev.get("metrics",{}), **self.metrics}}
        store_state(self.state)

    def velocity_graph(self, now, width, uni):
        # Actual per-second samples only; gaps stay blank. Scale to the peak
        # in the visible window (reported rate, not independently measured).
        end=int(now)
        width=max(1,min(60,width))
        seconds=[self.rate_samples.get(t) for t in range(end-59,end+1)]
        values=[]
        for i in range(width):
            bucket=[v for v in seconds[i*60//width:(i+1)*60//width] if v is not None]
            values.append(sum(bucket)/len(bucket) if bucket else None)
        peak=max((v for v in values if v is not None),default=0)
        chars="▁▂▃▄▅▆▇█" if uni else "._-+ox#@"
        return "".join("·" if uni and v is None else " " if v is None else chars[min(7,int(v/peak*7)) if peak else 0] for v in values)

    def step_seconds(self, i, now):
        prev=self.state.get(str(i),{}).get("seconds")
        if self.standalone: return prev if isinstance(prev,(int,float)) else None
        if i==self.stage: return (prev or 0)+max(0,now-self.task_start)
        return prev if i<self.stage and isinstance(prev,(int,float)) else None

    def handle_keys(self, keys):
        # Preserve incomplete CSI/SS3 arrows across reads, without interpreting
        # digits inside escape sequences as step shortcuts.
        data=self.key_buffer+keys
        self.key_buffer=b""
        while data:
            if data.startswith(b"\x1b"):
                if len(data)==1: self.key_buffer=data; break
                if data[1:2] in (b"[",b"O"):
                    match=re.match(rb"\x1b(?:\[|O)[0-9;?]*([@-~])",data)
                    if not match:
                        if len(data)<16 and re.fullmatch(rb"\x1b(?:\[|O)[0-9;?]*",data):
                            self.key_buffer=data; break
                        data=data[2:]; continue
                    key=match[1]
                    data=data[match.end():]
                    if key in (b"A",b"B"):
                        self.focus=max(1,min(8,self.focus+(-1 if key==b"A" else 1)))
                    elif key in (b"C",b"D"): self.page+=1 if key==b"C" else -1
                    continue
                data=data[1:]; continue
            key,data=data[0],data[1:]
            if key in (77,109) and self.cluster_enabled:
                self.cluster=not self.cluster
                self.page=0
            elif 49<=key<=56:
                self.focus=key-48
                self.expanded=None if self.expanded==self.focus else self.focus
                self.page=0
            elif key in (10,13):
                self.expanded=None if self.expanded==self.focus else self.focus
                self.page=0
            elif key in (78,110,80,112): self.page+=1 if key in (78,110) else -1
            elif key in (74,106,75,107,70,102,76,108):
                if key in (70,102): self.page=0
                elif key in (76,108): self.page=-1000000000
                else: self.page+=10 if key in (74,106) else -10

    def details(self, compact=False):
        step = self.expanded
        if not step: return []
        if step == 1:
            identity = self.state.get("1",{}).get("plan",[])
            base = identity or [f"Configured T3: {self.config_t3}","T1 addresses available after plan validation"]
            return [*base, f"Stream: {self.stream or '-'}",
                    "Configured keyholders (not T1 ownership proof): "+(", ".join(self.holders) or "-")]
        if step == 2:
            return [f"02: Mode {self.mode} | configured quorum {self.quorum or '-'}", *self.state.get("2",{}).get("plan",[])]
        if step == 3: return [f"03: Dedicated host {self.host or '-'} | credentials hidden",
                               f"WireGuard IP (private session): {self.wg_ip}",
                               f"SSH account: {self.ssh_user}"]
        if step == 4:
            connection=[f"Host: {self.host or '-'}", f"WireGuard IP (private session): {self.wg_ip}", f"SSH account: {self.ssh_user}", f"Deploy key file: data/wireguard/deploy/{self.host}_deploy" if self.host else "Deploy key: pending"]
        else: connection=[]
        if step == self.stage:
            if compact:
                prev=self.state.get(str(step),{})
                metrics={**prev.get("metrics",{}),**self.metrics}
                return list(dict.fromkeys([f"{step:02d}: {HINTS[step-1]}",
                    *connection, *metrics.values(),
                    *([f"SHA256: {self.checksum}"] if self.checksum!="-" else []),
                    *prev.get("transfers",[]), *self.transfer_history,
                    *(event for event in prev.get("events",[])+self.events if event!=self.status)]))
            return [f"{step:02d}: {HINTS[step-1]}", self.status,
                    self.progress or "No measured percentage for this phase",
                    self.detail or ("Phase elapsed: "+duration(time.monotonic()-self.phase_start)),
                    *self.metrics.values(), *self.transfer_history, *self.events]
        prev = self.state.get(str(step),{})
        if prev:
            return [*connection,*prev.get("plan",[]), *prev.get("metrics",{}).values(), f"{step:02d}: {HINTS[step-1]}",
                    f"Observed duration {duration(prev.get('seconds',0))} | {prev.get('status','')}", *prev.get("transfers",[]), *prev.get("events",[]), prev.get("progress",""),prev.get("detail","")]
        return [f"{step:02d}: {HINTS[step-1]}", "Waiting for measurements" if step>self.stage else "Completed - no additional telemetry"]


    def feed(self, line):
        # Only fixed event labels and numeric captures may reach the display.
        line = line.strip()
        if not line:
            return
        layout_errors={"HOST_LAYOUT_CONTAINER_PRESENT":"Existing rescue container",
                       "HOST_LAYOUT_PLAN_PRESENT":"Existing rescue plan",
                       "HOST_LAYOUT_CONTENT_PRESENT":"Existing host package content"}
        if line in layout_errors:
            self.metrics["layout_error"]=layout_errors[line]
            self.phase(layout_errors[line])
            return
        if line=="HOST_REUSE_RESET_OK":
            self.phase("Previous inactive Rescue cleaned")
            return
        if line=="HOST_LAYOUT_READY":
            self.phase("Dedicated host layout ready")
            return
        if line.startswith("SSH: OK"):
            self.metrics["ssh"]="SSH authentication: successful"
        if line.startswith("WireGuard ICMP ping: skipped"):
            self.metrics["wg"]="WireGuard check: authenticated SSH (no ICMP requirement)"
        m=re.match(r"Docker version (\d+(?:\.\d+){1,3})\b",line)
        if m: self.metrics["docker"]="Docker version: "+m[1]
        m=re.match(r"Docker Compose version v?(\d+(?:\.\d+){1,3})\b",line,re.I)
        if m: self.metrics["compose"]="Docker Compose: "+m[1]
        if self.stage==4:
            m=re.fullmatch(r"\S+\s+(\d+(?:\.\d+)?[KMGTPE]?)\s+(\d+(?:\.\d+)?[KMGTPE]?)\s+(\d+(?:\.\d+)?[KMGTPE]?)\s+(\d{1,3}%)\s+/",line)
            if m: self.metrics["disk"]=f"Root disk: total {m[1]} | used {m[2]} | free {m[3]} | {m[4]}"
        if line.startswith("HOST_DEFAULT_ROUTE_OK:"):
            self.metrics["route"]="Dedicated host default route: validated"
        if line.startswith("BOOTSTRAP_CACHE_CHECK "):
            fields=dict(re.findall(r"\b(current|cached|delta|age_seconds|max_delta|max_age)=(\d{1,15}|unknown)\b",line))
            if fields:
                self.metrics["cache_heights"]=f"Cache heights: node {fields.get('current','-')} | cached {fields.get('cached','-')} | delta {fields.get('delta','-')}"
                self.metrics["cache_age"]=f"Cache age {fields.get('age_seconds','-')} s | limits {fields.get('max_delta','-')} blocks / {fields.get('max_age','-')} s"
        if line.startswith("TEMPLATE_RPC_HEIGHT_OK"):
            m=re.search(r"\bheight=(\d{1,12})\b",line)
            if m: self.metrics["template_height"]="Template RPC height: "+m[1]
        if line.startswith("HOST_DOCKER_BITCOINZD_OK"):
            fields=dict(re.findall(r"\b(height|expected_bootstrap_height|peers)=(\d{1,12})\b",line))
            if fields: self.metrics["daemon"]=f"Rescue node: height {fields.get('height','-')} | expected {fields.get('expected_bootstrap_height','-')} | peers {fields.get('peers','-')}"
        m=re.fullmatch(r"Public signing relay: keyholder@multisig\.example\.invalid -p (\d{1,5})",line)
        if m and 1<=int(m[1])<=65535: self.metrics["relay"]="Signing relay TCP port: "+m[1]
        if line.startswith("BOOTSTRAP_IDENTITY_START"):
            self.checksum="Pending"
            self.resume_offset=0
            self.bootstrap_confirmed=None
            self.retry_cause=""
            self.paused_estimate=(0.0,0)
        elif line.startswith("BOOTSTRAP_VERIFY_START"):
            self.checksum="Verifying"
            self.paused_estimate=None
        elif line.startswith("BOOTSTRAP_UPLOAD_COMPLETE") and self.checksum=="Verifying": self.checksum="Verified"
        elif line.startswith("ERROR: blockchain snapshot SHA256 mismatch"): self.checksum="FAILED"
        for prefix, label in EVENTS:
            if line.startswith(prefix):
                self.phase(label)
                break
        if line.startswith("PARAMS_TRANSFER_SIZE_BYTES="):
            m = re.fullmatch(r"PARAMS_TRANSFER_SIZE_BYTES=(\d{1,15})", line)
            if m:
                self.bytes_total = int(m[1])
                self.progress = "Total: " + mib(self.bytes_total)
        if line.startswith(("WAIT_TEMPLATE_FULL_SYNC", "TEMPLATE_FULL_SYNC_OK")):
            fields = dict(re.findall(r"\b(blocks|headers|remaining|connections)=(\d{1,12})\b", line))
            if fields:
                self.progress = "  ".join(f"{k}: {v}" for k, v in fields.items())
        if line.startswith("RPC_RESCAN_IN_PROGRESS"):
            m = re.search(r"attempt (\d{1,3}/\d{1,3}) http=(\d{3})", line)
            if m:
                self.progress = f"Retry {m[1]} | HTTP {m[2]}"
        if self.stage==8 and (line.startswith("#") or " Downloading " in line):
            layer = re.search(r"(?:sha256:)?([0-9a-f]{12,64})",line)
            ratio = re.search(r"(\d+(?:\.\d+)?)\s*([kKMGT]?i?B)\s*/\s*(\d+(?:\.\d+)?)\s*([kKMGT]?i?B)",line)
            if layer and ratio:
                def size(n,u):
                    power = {"K":1,"M":2,"G":3,"T":4}.get(u[0].upper(),0)
                    return float(n)*(1024 if "i" in u else 1000)**power
                count,total=size(ratio[1],ratio[2]),size(ratio[3],ratio[4])
                if total>0:
                    if layer[1]!=self.layer_id:
                        self.phase("Docker image layer download")
                        self.phase_start = time.monotonic()
                        self.layer_id = layer[1]
                    self.bytes_total = int(total)
                    self.meter(100*count/total,None,None,int(count))
                    return
        m = re.fullmatch(r"BTCZ_HOST_STREAM_SIZE_BYTES=(\d{1,15})",line)
        if m:
            self.phase("Extracting blockchain into Docker")
            self.bytes_total = int(m[1])
            self.meter(0)
            return
        if self.status == "Extracting blockchain into Docker":
            m = re.match(r"(\d{1,15}) bytes.*copied,\s*(\d+(?:\.\d+)?)(?:\s*)s,\s*(\d+(?:\.\d+)?\s*[kKMGT]?B/s)",line)
            if m and self.bytes_total:
                count,elapsed = int(m[1]),float(m[2])
                rate = count/max(elapsed,.001)
                self.meter(100*count/self.bytes_total,max(0,(self.bytes_total-count)/rate) if count else None,m[3],count)
                return
        m = re.fullmatch(r"BTCZ_COPY_START kind=(bootstrap|package) total=(\d{1,15})", line)
        if m:
            self.phase("Uploading blockchain snapshot" if m[1]=="bootstrap" else "Uploading rescue package")
            self.bytes_total = int(m[2])
            if m[1]=="bootstrap": self.paused_estimate=(0.0,0)
            self.meter(0)
            return
        m = re.fullmatch(r"BTCZ_COPY_COMPLETE kind=(bootstrap|package)", line)
        if m:
            self.paused_estimate=None
            self.phase("Snapshot uploaded; extracting" if m[1]=="bootstrap" else "Package uploaded; extracting")
            return
        m = re.fullmatch(r"BTCZ_BOOTSTRAP_RESUME bytes=(\d{1,15}) total=(\d{1,15})",line)
        if m:
            count,total = map(int,m.groups())
            if 0 <= count <= total and total:
                self.phase("Uploading blockchain snapshot")
                self.bytes_total = total
                self.meter(100*count/total,None,None,count)
                self.resume_offset=count
                self.bootstrap_confirmed=count
                self.retry_cause=""
                self.metrics.pop("bootstrap_retry_reason",None)
                self.metrics["bootstrap_resume"] = "Resuming from "+mib(count)
                self.detail += " | Resume" if count else ""
            return
        m = re.fullmatch(r"BTCZ_BOOTSTRAP_TRANSFER bytes=(\d{1,15}) total=(\d{1,15}) sent=(\d{1,15}) elapsed_ms=(\d{1,12})",line)
        if m:
            count,total,sent,ms = map(int,m.groups())
            if 0 <= sent <= count <= total and total:
                self.phase("Uploading blockchain snapshot")
                self.bytes_total = total
                rate = sent*1000/max(ms,1)
                if sent and ms: self.paused_estimate=None
                self.meter(100*count/total,(total-count)/rate if rate else None,mib(rate)+"/s" if rate else None,count)
            return
        if line=="BOOTSTRAP_LEGACY_RECEIVER_STOPPED":
            self.metrics["bootstrap_repair"]="Stalled legacy receiver stopped; checking lock"
            return
        retry_causes={
            "BOOTSTRAP_LOCK_BUSY":"Previous receiver still holds lock",
            "BOOTSTRAP_RECEIVER_TIMEOUT":"No complete chunk before receiver timeout",
            "BOOTSTRAP_RECEIVER_SHORT":"Connection closed before full snapshot",
            "BOOTSTRAP_RECEIVER_IO_ERROR":"Receiver storage or stream error",
            "BOOTSTRAP_RECEIVER_TOOLS_MISSING":"Receiver missing timeout or dd",
            "BOOTSTRAP_PROBE_FAILED":"Could not read remote resume offset",
        }
        if line in retry_causes:
            if line!="BOOTSTRAP_PROBE_FAILED" or not self.retry_cause:
                self.retry_cause=retry_causes[line]
            self.metrics["bootstrap_retry_reason"]=self.retry_cause
            return
        m = re.fullmatch(r"BTCZ_BOOTSTRAP_RETRY attempt=(\d{1,4}) max=(\d{1,4}) delay=(\d{1,4})",line)
        if m:
            if self.paused_estimate is None: self.paused_estimate=self.overall()
            self.phase("Blockchain connection interrupted; reconnecting")
            self.progress = f"Retry {m[1]}/{m[2]} | wait {m[3]} s"
            self.detail=self.retry_cause or "Waiting for authenticated receiver"
            return
        m = re.fullmatch(r"BTCZ_TRANSFER bytes=(\d{1,15}) total=(\d{1,15}) elapsed_ms=(\d{1,12})", line)
        if m and self.status == "Transferring proving parameters":
            count,total,ms = map(int,m.groups())
            self.bytes_total = total
            rate = count*1000/max(ms,1)
            eta = max(0,(total-count)/rate) if count and ms else None
            self.meter(100*count/max(1,total),eta,mib(rate)+"/s" if count else None,count)
            return
        if self.status == "Downloading blockchain snapshot":
            m = re.match(r"Length:\s*(\d{1,15})",line)
            if m: self.bytes_total = int(m[1])
        if self.status in ("Transferring proving parameters", "Downloading blockchain snapshot",
                           "Uploading blockchain snapshot", "Uploading rescue package"):
            m = re.search(r"(?<![\d.])(\d{1,3}(?:\.\d+)?)%", line)
            if m and float(m[1]) <= 100:
                pct = float(m[1])
                rate = re.search(r"\b\d+(?:\.\d+)?\s*[kKMGT]i?B/s\b", line)
                eta = re.search(r"ETA\s+(\d+:\d{2}(?::\d{2})?)", line)
                if not eta: eta = re.search(r"(\d+:\d{2}(?::\d{2})?)\s+ETA",line)
                seconds = eta_seconds(eta[1]) if eta else None
                if seconds is None and self.status=="Downloading blockchain snapshot":
                    tail = re.search(r"\b((?:\d+[hms]\s*){1,3})\s*$",line)
                    if tail: seconds = eta_seconds(tail[1])
                    if not rate:
                        wget_rate = re.search(r"\b(\d+(?:\.\d+)?[KMG])(?:\s+|$)",line)
                        if wget_rate: rate = wget_rate

                # If only a percentage is available, derive an average ETA
                # from progress over the current transfer, not a countdown guess.
                if seconds is None and 0 < pct < 100:
                    age = time.monotonic()-self.phase_start
                    if age >= 2: seconds = age*(100-pct)/pct
                self.meter(pct,seconds,((rate[0]+"/s") if rate and not rate[0].endswith("/s") else rate[0]) if rate else None,
                           int(self.bytes_total*pct/100) if self.bytes_total else None)
        if line.startswith(("ERROR:", "ERROR ", "START_BLOCKED", "START_HOST_MISSING")) or "Permission denied" in line:
            label = "Permission denied" if "Permission denied" in line else "Operation reported an error"
            self.phase(label)

    def record_host_sample(self, data, now):
        self.host_sample=data
        self.host_sample_at=now
        self.host_history.append((now,{k: tuple(data[k][1:3]) for k in ("ETH","WG") if k in data}))
        self.host_history=[x for x in self.host_history[-24:] if now-x[0]<=180]

    def frame(self, width, height):
        width = max(20, min(width-1, 132))
        inner = width-4
        uni = "UTF" in (sys.stderr.encoding or "").upper()
        h, v = ("─", "│") if uni else ("-", "|")
        tl,tr,bl,br,ml,mr = ("╭","╮","╰","╯","├","┤") if uni else ("+","+","+","+","+","+")
        green,cyan,yellow,dim,red,reset = ("\x1b[92m","\x1b[96m","\x1b[93m","\x1b[90m","\x1b[91m","\x1b[0m")
        bold = "\x1b[1m"
        now = time.monotonic()
        pct, remaining = self.overall(now)
        def edge(l,r): return l+h*(width-2)+r
        def paint(parts, size):
            if isinstance(parts,str): parts=[(parts,"")]
            out, left = [],size
            for value,color in parts:
                if left<=0: break
                value=value[:left]
                out.append(color+value+reset if color else value)
                left-=len(value)
            return "".join(out)+" "*max(0,left)
        def row(parts): return v+" "+paint(parts,inner)+" "+v
        def align(left,right,size,color=""):
            right=right[:size]
            return [(left[:max(0,size-len(right)-1)].ljust(max(0,size-len(right))),color),(right,color)]
        def bar(pct,size,recovered=0):
            suffix=f" {pct:5.1f}%"
            n=max(1,size-len(suffix)-2)
            used=min(n,max(0,int(pct*n/100)))
            saved=min(used,max(0,int(recovered*n/100)))
            full,empty=("█","░") if uni else ("#","-")
            partial=""
            if uni and used<n:
                eighths=min(7,max(0,int((pct*n/100-used)*8)))
                if eighths>0: partial="▏▎▍▌▋▊▉"[eighths-1]
            return [("[",dim),(full*saved,cyan),(full*(used-saved),green),(partial,green),
                    (empty*(n-used-len(partial)),dim),("]",dim),(suffix,green)]
        # A heartbeat means a recently observed bitcoinzd process in this session,
        # not simply an open SSH terminal or a running Docker container.
        node_alive=web_live.node_alive(self,now)
        beat=node_alive and int((now-self.start)*2)%2==0
        heart=("♥" if beat else "♡") if uni else ("<3" if not node_alive or beat else "  ")
        title="BTCZ MULTISIG RESCUE   [ "+self.replay_state+" ]" if self.reattached else "BTCZ MULTISIG RESCUE   [ LIVE ]"
        lines=[edge(tl,tr),row([(title[:inner-len(heart)].ljust(inner-len(heart)),cyan+bold),(heart,red if node_alive else dim)])]
        lines.append(row(align(f"Stream {self.stream or '-'}  |  Host {self.host or '-'}",
                                   "Elapsed "+duration(self.replay_elapsed if self.reattached else now-self.start),inner)))
        if self.setup_rows is not None:
            lines.append(row(align("SETUP / CONFIGURATION","ETA after setup",inner,cyan)))
            lines.append(row([("Deployment estimate available after preparation",dim)]))
        else:
            lines.append(row(align("TOTAL EST.  /  DEPLOYMENT","ETA paused" if self.estimate_paused(now) else "ETA "+duration(remaining),inner,cyan)))
        if self.setup_rows is not None:
            pass
        elif self.estimate_paused(now) and pct==0:
            lines.append(row([("Waiting for measured transfer speed",dim)]))
        else:
            lines.append(row(bar(pct,inner)))
        # Keep the verified relay endpoint visible in both post-deployment views.
        if self.standalone and not getattr(self,"resume_cleaned",False):
            relay=self.state.get("8",{}).get("metrics",{}).get("relay","")
            match=re.fullmatch(r"Signing relay TCP port: ([0-9]{1,5})",relay)
            if match and 1<=int(match[1])<=65535:
                lines.append(row([(f"{'LAST REPORTED ' if self.reattached else ''}KEYHOLDER SSH PORT: {match[1]}  |  keyholder@multisig.example.invalid",green+bold)]))
                command=f"ssh -tt -o IdentitiesOnly=yes -i ~/.ssh/YOUR_KEY -p {match[1]} keyholder@multisig.example.invalid"
                for i in range(0,len(command),inner):lines.append(row(command[i:i+inner]))
            else:
                lines.append(row([("Signing relay port not reported; verify relay before connecting",yellow)]))
        plan=self.state.get("5",{}).get("plan",[])
        if height>=26 and len(plan)>=2 and not self.cluster and self.setup_rows is None:
            lines.append(row(plan[0]))
            lines.append(row(plan[1]))
            if height>=30:
                fee=next((x for x in plan if x.startswith("Estimated fee: ") and x.endswith(" sat")),"Estimated fee: -")
                auth=[]
                for slot in ("K1","K2","K3"):
                    value=next((x.split(" | ",1)[0].rsplit(": ",1)[-1] for x in plan if x.startswith(f"SSH {slot} authorized: ")),"-")
                    auth.append(slot+" "+value)
                if height>=32 or inner>=95:
                    lines.append(row(align(fee,"Plan SSH auth: "+" / ".join(auth),inner)))
                else:
                    lines.append(row(fee))
        lines.append(edge(ml,mr))
        def cluster_panels(full=False):
            data=self.host_sample
            age=max(0,now-self.host_sample_at)
            if getattr(self,"resume_cleaned",False):
                return [[("Rescue host cleanup recorded; live monitoring ended",dim)]]
            if not data or age>25 or self.host_error:
                message=("Host telemetry stale / disconnected | last sample "+duration(age)+" ago" if data
                         else "Host telemetry unavailable; retrying" if self.host_error else "Waiting for first host sample")
                return [[(message,yellow)]]
            def utilization(k):
                val=data.get(k)
                return 100*val[0]/val[1] if val and val[1]>0 else None
            def capacity(k,scale):
                val=data.get(k)
                return f"{val[0]/scale:.1f} / {val[1]/scale:.1f} GiB" if val and val[1]>0 else "Capacity unavailable"
            def rate(x):
                return f"{x/1048576:.2f} MiB/s"
            def meter(value,size,accent):
                if value is None: return [("N/A",dim)]
                value=max(0,min(100,value))
                suffix=f" {value:5.1f}%"
                n=max(1,size-len(suffix))
                extent=value*n/100
                count=int(extent)
                fraction=int((extent-count)*8)
                partial="▏▎▍▌▋▊▉"[fraction-1] if uni and count<n and fraction else ""
                tone=red if value>=90 else yellow if value>=75 else accent
                return [((("█" if uni else "#")*count)+partial,tone),
                        ((("░" if uni else "-")*(n-count-len(partial))),dim),(suffix,tone+bold)]
            def join_cells(cells):
                out=[]
                count=len(cells)
                w=(inner-3*(count-1))//count
                for i,cell in enumerate(cells):
                    if i: out.append((" "+v+" ",dim))
                    if isinstance(cell,str): cell=[(cell,"")]
                    n=w if i<count-1 else inner-3*(count-1)-(count-1)*w
                    rest=n
                    for txt,col in cell:
                        txt=txt[:max(0,rest)]
                        out.append((txt,col));rest-=len(txt)
                    out.append((" "*max(0,rest),""))
                return out
            def section(name, info=""):
                return align(name,info,inner,"\x1b[48;5;236m"+cyan+bold)
            cpu=data.get("CPU",[None])[0]
            ram,disk=utilization("RAM"),utilization("DISK")
            load="/".join(f"{x:.2f}" for x in data.get("LOAD",[])) or "N/A"
            io=data.get("IO")
            scope="host disks / peak busy" if data.get("IO_SCOPE")=="host-disks" else "backing device"
            state=data.get("CONTAINER","unavailable")
            state_color=green if state=="running" else yellow if state in ("absent","stopped") else dim
            state_label={"running":"RUNNING","absent":"NOT DEPLOYED","stopped":"STOPPED","unavailable":"UNAVAILABLE"}[state]
            docker=data.get("DOCKER")
            keys=data.get("KEYS") if state=="running" else None
            colors={"received":green,"connected":cyan,"authorized":yellow,"disconnected":red,"unknown":dim}
            key_cells=[]
            for i in range(3):
                value=keys[i] if keys else "unknown"
                label=value.upper() if keys else "WAITING" if state=="absent" else "N/A"
                key_cells.append([(f"K{i+1}: ",cyan),(label,colors[value]+bold)])
            def net_line(k):
                val=data.get(k)
                if not val: return [(k+"  N/A",dim)]
                name,rx,tx,speed=val
                rx_arrow,tx_arrow=("↓","↑") if uni else ("R","T")
                return [(f"{k} {name}  ",cyan),(f"{rx_arrow} {rate(rx)}",green),
                        ("   ",""),(f"{tx_arrow} {rate(tx)}",cyan),
                        (f"   link {min(100,100*max(rx,tx)*8/(speed*1e6)):.1f}%" if speed else "",dim)]
            def graph(k,idx):
                val=data.get(k)
                if not val: return ""
                samples=[(t,values.get(k,(None,None))[idx]) for t,values in self.host_history
                         if now-t<=180][-20:]
                if not samples: return ""
                maximum=max([x for _,x in samples if x is not None]+[1])
                chars="▁▂▃▄▅▆▇█" if uni else "._-~=+*#"
                out=[]
                previous=None
                for t,x in samples:
                    if previous is not None and t-previous>22: out.append(" ")
                    out.append(" " if x is None else chars[min(7,int(x/max(1,maximum)*7))])
                    previous=t
                return "".join(out)[-24:]
            if not full:
                if inner>=90:
                    w=(inner-6)//3
                    top=join_cells([[(label+" ",cyan+bold),*meter(value,w-len(label)-1,col)]
                         for label,value,col in (("CPU",cpu,green),("RAM",ram,cyan),("DISK",disk,green))])
                else:
                    top=[(f"CPU {cpu:.1f}%  " if cpu is not None else "CPU N/A  ",green),
                         (f"RAM {ram:.1f}%  " if ram is not None else "RAM N/A  ",cyan),
                         (f"DISK {disk:.1f}%" if disk is not None else "DISK N/A",green)]
                second=net_line("ETH")
                if io and inner>=90: second += [("   |   I/O ",dim),(f"{io[2]:.1f}% busy",yellow if io[2]>=75 else green)]
                keyline=[("RESCUE ",cyan),(state_label,state_color+bold),("  |  ","")]
                for i,c in enumerate(key_cells):
                    if i:keyline.append(("  ",""))
                    keyline.extend(c)
                backups=data.get("SHAMIR")
                if backups:
                    return [top,second,keyline,[("SHAMIR 3/3  ",cyan+bold),("  |  ".join(f"K{i+1}: {state_value.upper()}" for i,state_value in enumerate(backups)),green)]]
                return [top,second,keyline]
            items=[section("HOST RESOURCES","sample "+duration(age)+" ago")]
            resources=[("CPU",cpu,green,"Load 1/5/15: "+load),
                       ("RAM",ram,cyan,capacity("RAM",1048576)),
                       ("DISK",disk,green,capacity("DISK",1073741824))]
            if inner>=90:
                w=(inner-6)//3
                items += [join_cells([[(label,cyan+bold)] for label,_,_,_ in resources]),
                          join_cells([meter(value,w,col) for _,value,col,_ in resources]),
                          join_cells([[(hint,dim)] for _,_,_,hint in resources])]
            else:
                for label,value,col,hint in resources:
                    items.append([(label.ljust(5),cyan+bold),*meter(value,max(12,inner//2-5),col),("  "+hint,dim)])
            storage=[[(("STORAGE I/O  /  "+scope) if io else "STORAGE I/O",cyan+bold)]]
            if io:
                storage += [[("READ  ",cyan),(rate(io[0]),green),("  WRITE  ",cyan),(rate(io[1]),green)],
                            [("BUSY  ",cyan),*meter(io[2],min(42,inner//2-9 if inner>=90 else inner-6),green)]]
            else: storage += [[("No measurable backing device",dim)]]
            network=[[( "NETWORK  /  RX & TX (relative traces)",cyan+bold)]]
            for k in ("ETH","WG"):
                network.append(net_line(k))
                rx,tx=graph(k,0),graph(k,1)
                if rx or tx: network.append([("   RX ",dim),(rx,green),("   TX ",dim),(tx,cyan)])
            if inner>=110:
                items.append(section("I/O & CONNECTIVITY","measured rates"))
                for j in range(max(len(storage),len(network))):
                    items.append(join_cells([storage[j] if j<len(storage) else [],network[j] if j<len(network) else []]))
            else:
                items.append(section("I/O & CONNECTIVITY"))
                items.extend(storage+network)
            items += [section("KEYHOLDERS  /  SESSION","reported status")]
            if inner>=75: items.append(join_cells(key_cells))
            else: items.extend(key_cells)
            if keys:
                items += [[("Phase  ",cyan),(keys[3],green),("   Updated "+keys[4],dim)]]
            else:
                items += [[("Waiting for deployment" if state=="absent" else "No matching session status",dim)]]
            backups=data.get("SHAMIR")
            if backups:
                items += [section("SHAMIR BACKUP / RECOVERY","3 of 3 required"),
                          join_cells([[(f"K{i+1}: ",cyan),(state_value.upper(),green if state_value!="waiting" else yellow)] for i,state_value in enumerate(backups)])]
            items += [section("RESCUE CONTAINER",state_label)]
            if docker:
                items += [[("CPU ",cyan),(f"{docker[0]:.1f}%",green+bold),("   RAM ",cyan),(f"{docker[1]:.1f}%",green+bold)]]
            if state=="running":
                items.append([("PID       CPU(avg)   RSS MiB    PROCESS",cyan+bold)])
                for pid,pcpu,rss,name in data.get("processes",[]):
                    items.append([(f"{pid:<9} ",dim),(f"{pcpu:>7.1f}% ",yellow if pcpu>=75 else green),
                                  (f"{rss/1024:>9.1f}    ",""),(name,cyan if name=="bitcoinzd" else "")])
                if not data.get("processes"):items.append([("Process list unavailable",dim)])
            else: items.append([("Process list will appear when Docker is running" if state=="absent" else "Process list unavailable",dim)])
            return items
        if getattr(self,"return_cleaned",False):
            lines.append(row([("RESCUE COMPLETE | FUNDS RETURNED",green+bold)]))
            lines.append(row("Original source T3 | confirmed | Z balance zero"))
            lines.append(row("Rescue Docker stopped and removed"))
            lines.append(row("Q: return to hub"))
            lines.append(edge(bl,br))
            return "\n".join(lines)
        if self.cluster:
            lines.append(row(align("RESCUE HOST CLUSTER  /  LIVE","M workflow | Q exit" if self.standalone else "M workflow",inner,cyan+bold)))
            detail_rows=cluster_panels(True)
            size=max(1,height-len(lines)-4)
            pages=max(1,(len(detail_rows)+size-1)//size)
            self.page=pages-1 if self.page==-1000000000 else self.page%pages
            lines.extend(row(x) for x in detail_rows[self.page*size:(self.page+1)*size])
            lines.extend([edge(ml,mr),row(f"Page {self.page+1}/{pages} | N/P pages | "+("M workflow | Q exit" if self.standalone else "M workflow")),edge(bl,br)])
            return "\n".join(lines[:height-1])
        def step_parts(i,size,short=False):
            state="DONE" if (self.standalone and not self.reattached) or i<self.stage else "ACTIVE" if i==self.stage else "WAIT"
            if self.reattached:
                state="DONE" if self.replay_state=="DEPLOYED" or i<self.stage else self.replay_state if i==self.stage else "WAIT"
            error=self.status in ("Permission denied","Operation reported an error")
            if i==self.stage and error: state="ERROR"
            color=green if state=="DONE" else red if state in ("ERROR","FAILED") else yellow if i==self.stage else dim
            marker=">" if i==self.focus else "+" if i==self.expanded else " "
            short_names=("Stream","Mode","Host","WG / SSH","Tx plan","Build pkg","Deploy","Start / relay")
            label=f"{marker}{i}  {(short_names if short else STEPS)[i-1]}"
            tag=f"[{state}]"
            seconds=self.step_seconds(i,now)
            if size>=48 and seconds is not None:
                tag=duration(seconds)+" "+tag
            return align(label,tag,size,color)
        if self.setup_rows is not None:
            # Same frame, workflow and header as deployment; form input is local
            # to the terminal and is never sent to web telemetry or state.json.
            left=(inner-3)//2
            right=inner-left-3
            for i in range(1,5):
                lines.append(v+" "+paint(step_parts(i,left,left<39),left)+" "+v+" "+
                             paint(step_parts(i+4,right,right<39),right)+" "+v)
            lines.append(edge(ml,mr))
            lines.append(row([(f"STEP {self.stage}/8  /  {STEPS[self.stage-1]}",cyan+bold)]))
            def wrap_setup(value):
                value="".join(c for c in str(value) if 32<=ord(c)<127)
                return textwrap.wrap(value,inner,break_long_words=True,break_on_hyphens=False) or [""]
            content=[part for item in self.setup_rows for part in wrap_setup(item)]
            prompt=wrap_setup(self.setup_prompt)
            # Page instead of hiding any source/destination, address, URL or fee.
            budget=max(1,height-1-len(lines)-max(1,len(prompt))-3)
            self.setup_pages=max(1,(len(content)+budget-1)//budget)
            self.setup_page=min(self.setup_page,self.setup_pages-1)
            lines[-1]=row(align(f"STEP {self.stage}/8  /  {STEPS[self.stage-1]}",
                               f"{self.setup_page+1}/{self.setup_pages}",inner,cyan+bold))
            lines.extend(row(x) for x in content[self.setup_page*budget:(self.setup_page+1)*budget])
            if self.setup_page<self.setup_pages-1:
                prompt=["ENTER: next page  |  P: previous"]
            lines.extend(row([(x,yellow+bold)]) for x in prompt)
            self.setup_cursor=len(lines)+1
            lines.append(row([("> ",cyan+bold)]))
            lines.append(edge(bl,br))
            return "\n".join(lines)
        def operation_rows(size):
            color=red if self.status in ("Permission denied","Operation reported an error") else yellow
            if self.reattached:
                rows=[[(self.status,color+bold)], "Read-only session monitor",
                      "Last reported deployment progress", "Coordinator phase: "+self.coordinator_phase]
                if self.transfer_pct is not None:
                    rows.extend([bar(self.transfer_pct,size),self.detail])
                if self.coordinator_phase=="shamir_backup_verified":
                    rows.append("Shamir 3/3 verified - no transaction")
                elif self.coordinator_phase=="shamir_recovery_complete":
                    rows.append("Recovered funds returned; confirmations and zero balance verified")
                elif self.coordinator_phase=="shamir_backup_verified_funded":
                    rows.append("Shamir 3/3 verified - funded wallet retained")
                rows.append("Q: exit without stopping rescue")
                return rows
            if self.standalone:
                keys=self.host_sample.get("KEYS") if self.host_sample and now-self.host_sample_at<=25 and not self.host_error else None
                if keys and keys[3] in ("shamir_backup_verified","shamir_backup_verified_funded"):
                    return [[("Shamir 3/3 verified",green+bold)], "No transaction broadcast", "Funded wallet retained" if keys[3].endswith("_funded") else "Zero balance - cleanup eligible", "Q: return to hub"]
                return [[("Deployment complete",green+bold)],"Waiting for rescue phase / keyholders" if not keys else "Rescue phase: "+keys[3],"K1: "+keys[0]+" | K2: "+keys[1]+" | K3: "+keys[2] if keys else "No current keyholder sample","Deployment complete does not mean funds returned."]
            rows=[[(self.status,color+bold)]]
            if self.transfer_pct is not None:
                recovered=100*self.resume_offset/self.bytes_total if self.status=="Uploading blockchain snapshot" and self.bytes_total else 0
                rows.append(bar(self.transfer_pct,size,recovered))
                if self.transfer_bytes is not None and self.bytes_total:
                    rows.append(f"{mib(self.transfer_bytes)} / {mib(self.bytes_total)}")
                    rows.append(align("Remaining "+mib(max(0,self.bytes_total-self.transfer_bytes)),
                                      "ETA "+(duration(self.transfer_eta) if self.transfer_eta is not None else "-"),size))
                else:
                    rows.append(f"Total: {mib(self.bytes_total)}" if self.bytes_total else "Total bytes unavailable")
                    rows.append("ETA "+(duration(self.transfer_eta) if self.transfer_eta is not None else "-"))
                age=max(0,now-self.transfer_at)
                rows.append(align("Rate "+(self.rate or "-"),"Data "+duration(age)+" ago",size,cyan))
                if self.status=="Uploading blockchain snapshot":
                    rows.append(f"Resume {mib(self.resume_offset)} | Sent {mib(max(0,(self.transfer_bytes or 0)-self.resume_offset))}")
                graph=self.velocity_graph(now,max(8,min(60,size-19)),uni)
                rows.append([("Rate 60s ",dim),(graph,green),(" · gap" if uni else " (gaps)",dim)] if self.rate_samples else "Rate history: awaiting samples")
                rows.append("SHA256: "+self.checksum if self.status=="Uploading blockchain snapshot" else "Phase "+duration(now-self.phase_start))
            else:
                rows.append(self.progress or "Working - no measured percentage")
                rows.append(self.detail or "Phase "+duration(now-self.phase_start))
                if self.status=="Blockchain connection interrupted; reconnecting":
                    rows.append("Last confirmed resume offset: "+(mib(self.bootstrap_confirmed) if self.bootstrap_confirmed is not None else "unknown"))
                if self.checksum!="-" and self.stage==6: rows.append("SHA256: "+self.checksum)
                for key in ("template_height","cache_heights","daemon","relay"):
                    if key in self.metrics: rows.append(self.metrics[key])
            return rows
        if inner>=90 and height>=22:
            left=min(52,max(43,inner*43//100))
            right=inner-left-3
            def split(a,b): return v+" "+paint(a,left)+" "+v+" "+paint(b,right)+" "+v
            lines.append(split([("WORKFLOW",cyan+bold)],[("CURRENT OPERATION",cyan+bold)]))
            ops=operation_rows(right)
            for i in range(1,9):
                lines.append(split(step_parts(i,left),ops[i-1] if i<=len(ops) else ""))
        else:
            # Two compact columns preserve every step even in an 80x24 tty.
            left=(inner-3)//2
            right=inner-left-3
            for i in range(1,5):
                lines.append(v+" "+paint(step_parts(i,left,True),left)+" "+v+" "+
                             paint(step_parts(i+4,right,True),right)+" "+v)
            lines.append(edge(ml,mr))
            ops=operation_rows(inner)
            if self.transfer_pct is not None and len(ops)>=5:
                ops[3]=align("Rate "+(self.rate or "-"),"ETA "+(duration(self.transfer_eta) if self.transfer_eta is not None else "-"),inner,cyan)
                ops[4]=align("Remaining "+mib(max(0,self.bytes_total-self.transfer_bytes)) if self.transfer_bytes is not None and self.bytes_total else "Data age", "Data "+duration(now-self.transfer_at)+" ago",inner)
            budget=max(2,height-len(lines)-6)
            if self.expanded and self.expanded!=self.stage:
                budget=min(budget,4)
            # Do not sacrifice the details header and the footer to telemetry.
            lines.extend(row(op) for op in ops[:budget])
        lines.append(edge(ml,mr))
        if self.cluster_enabled and height-len(lines)>=9:
            lines.append(row([("RESCUE HOST CLUSTER  [M expand]",cyan+bold)]))
            lines.extend(row(x) for x in cluster_panels())
            lines.append(edge(ml,mr))
        cache_key=(self.expanded,inner)
        detail_rows=self.detail_cache.get(cache_key)
        if detail_rows is None or self.expanded==self.stage:
            detail_items=self.details(compact=True)
            if self.expanded==self.stage:
                visible_text="\n".join(re.sub(r"\x1b\[[0-9;]*m","",line) for line in lines)
                detail_items=[x for x in detail_items if x not in visible_text
                              and not (x.startswith("Resuming from ") and "Resume " in visible_text)]
            detail_rows=[x[i:i+inner] for x in detail_items if x for i in range(0,len(x),inner)]
            if self.expanded!=self.stage:
                if len(self.detail_cache)>=12: self.detail_cache.clear()
                self.detail_cache[cache_key]=detail_rows
        available=height-1-len(lines)-2 # footer and bottom frame
        if available>=1:
            if self.expanded and detail_rows:
                size=max(1,available-1)
                pages=max(1,(len(detail_rows)+size-1)//size)
                self.page=pages-1 if self.page==-1000000000 else self.page%pages
                seconds=self.step_seconds(self.expanded,now)
                label=f"DETAILS {self.expanded} | {self.page+1}/{pages}"
                if seconds is not None: label+=" | "+duration(seconds)
                lines.append(row(align(label,STEPS[self.expanded-1],inner,cyan)))
                if available>1:
                    lines.extend(row(x) for x in detail_rows[self.page*size:(self.page+1)*size])
            else:
                lines.append(row("Select an item to inspect its details",dim))
        footer="1-8 select | Up/Down + Enter | Left/Right or N/P | J/K 10 | F/L ends"
        if inner<len(footer): footer="1-8 | Up/Down/Enter | Left/Right | N/P | J/K F/L"
        if self.cluster_enabled: footer=("Q exit | " if self.standalone else "")+"M cluster | "+footer
        lines=lines[:max(0,height-3)]
        lines.extend([row([(footer,dim)]),edge(bl,br)])
        return "\n".join(lines)


def read_current_metadata():
    reader=os.path.join(os.path.dirname(os.path.abspath(__file__)),"rescue-session-read-root.py")
    try:
        cmd=[reader,"view"] if os.geteuid()==0 else ["sudo","-n",reader,"view"]
        return json.loads(subprocess.check_output(cmd,stderr=subprocess.DEVNULL,timeout=5))
    except (OSError,ValueError,subprocess.SubprocessError):
        return {}

def refresh_reattached(d):
    """Reattach to the pinned plan, with read-only authorized host telemetry."""
    current = read_current_metadata()
    if not isinstance(current,dict) or current.get("sessionId") != d.session_id:
        return False
    plan = mapping(current.get("plan"))
    if plan.get("sessionId") != d.session_id or plan.get("stream") != d.stream:
        return False
    st = current.get("status")
    st = st if isinstance(st,dict) and st.get("sessionId")==d.session_id else {}
    phase=st.get("phase","unknown")
    d.return_cleaned=plan.get("zwalletMode")=="return" and phase=="shamir_recovery_complete" and st.get("hostCleaned") is True
    d.coordinator_phase=phase if isinstance(phase,str) and re.fullmatch(r"[a-zA-Z0-9_]{1,64}",phase) else "unknown"
    snap=web_live.read(web_live.root() / (d.session_id+".json"))
    if not isinstance(snap,dict) or snap.get("sessionId")!=d.session_id:
        snap={}
    def numeric(k,default,maximum):
        val=snap.get(k)
        return val if type(val) in (int,float) and math.isfinite(val) and 0<=val<=maximum else default
    age=max(0,time.time()-numeric("updatedAt",0,time.time()+30))
    d.replay_state=("FAILED" if snap.get("failed") is True else "DEPLOYED" if snap.get("completed") is True and snap.get("stage")==8
                    else "ACTIVE" if snap.get("active") is True and age<=25 else "INTERRUPTED")
    prev=d.stage
    d.stage=int(numeric("stage",5,8)) if numeric("stage",5,8)>=5 else 5
    if d.replay_state=="DEPLOYED": d.stage=8
    if prev!=d.stage:
        d.focus=d.expanded=d.stage
    d.replay=(numeric("totalPct",0,100),numeric("eta",0,864000))
    if d.replay_state!="DEPLOYED" and d.replay[0]>=100: d.replay=(99.0,d.replay[1])
    d.replay_elapsed=numeric("elapsed",0,31536000)
    label=snap.get("operation","")
    d.status=label if isinstance(label,str) and re.fullmatch(r"[A-Za-z0-9 ()/;:.,_+%=-]{1,120}",label) else "No deployment snapshot available"
    host=current.get("dedicatedHost")
    host=host if isinstance(host,str) and re.fullmatch(r"[A-Z0-9_]{1,32}",host) else ""
    if d.resume_host and host and host!=d.resume_host:
        return False
    d.resume_host=host or d.resume_host
    d.resume_cleaned=current.get("hostCleaned") is True or st.get("hostCleaned") is True
    d.resume_authorized=bool(host and not d.resume_cleaned)
    d.host=host or d.resume_host or re.sub(r"[^A-Za-z0-9_-]","",str(snap.get("host") or ""))[:24]
    d.wg_ip="10.99.0.2" if d.resume_authorized else "-"
    user=snap.get("sshUser") if snap.get("host")==host else None
    d.ssh_user=(user if isinstance(user,str) and re.fullmatch(r"[A-Za-z0-9_-]{1,32}",user) else "btcz-rescue") if d.resume_authorized else "-"
    if not d.resume_authorized:
        d.host_sample={}; d.host_sample_at=0; d.host_error=True
        d.resume_observed=False
    d.mode=one_of(plan.get("rescueMode"),("coinbase_production","t3_transparent_spendable"))
    identity,policy,rows,_=public_plan_details(plan)
    d.state={"1":{"plan":identity},"2":{"plan":policy},"5":{"plan":rows}}
    relay=mapping(mapping(snap.get("details")).get("8")).get("relay")
    if snap.get("host")==host and isinstance(relay,str) and re.fullmatch(r"Signing relay TCP port: [0-9]{1,5}",relay):
        d.state["8"]={"metrics":{"relay":relay}}
    d.detail_cache.clear()
    d.transfer_pct=numeric("transferPct",None,100)
    d.transfer_bytes=numeric("transferBytes",None,2**53-1)
    d.bytes_total=numeric("totalBytes",0,2**53-1)
    d.detail=(mib(d.transfer_bytes)+" / "+mib(d.bytes_total)) if d.transfer_bytes is not None and d.bytes_total else ""
    d.progress=gauge(d.transfer_pct) if d.transfer_pct is not None else ""
    # Never replace a current measurement with the stale deployment snapshot.
    # HostSampler will fetch a fresh sample on this reattached connection.
    return True

def monitor():
    reattach=sys.argv[1]=="--reattach"
    standalone=sys.argv[1] in ("--cluster","--monitor","--reattach")
    stage, title, stream, elapsed = ("8","Rescue monitoring",sys.argv[2],sys.argv[3] if len(sys.argv)>3 else "0") if standalone else sys.argv[1:5]
    d = Dashboard(int(stage), title, stream, int(elapsed))
    d.standalone=standalone
    d.cluster=sys.argv[1]=="--cluster"
    d.reattached=reattach
    if reattach:
        d.session_id=os.environ.get("BTCZ_DASHBOARD_SESSION","")
        d.coordinator_phase="unknown"
        if not web_live.SESSION.fullmatch(d.session_id) or not refresh_reattached(d):
            print("Current session unavailable or changed. Return to hub.",file=sys.stderr)
            return
    sampler=HostSampler(d)
    # stderr retains the SSH tty even when stdin is the event pipe.
    out = sys.stderr
    cols, rows = shutil.get_terminal_size((80, 24))
    try: cols, rows = os.get_terminal_size(out.fileno())
    except OSError: pass
    live = out.isatty() and os.environ.get("TERM", "dumb") != "dumb" and cols >= 55 and rows >= 21
    if standalone and not live:
        print("Interactive terminal required for cluster monitoring",file=out)
        return
    last_web=0
    last_refresh=0
    def draw(force=False):
        nonlocal last_web,last_refresh
        if reattach:
            if time.monotonic()-last_refresh>=2:
                if not refresh_reattached(d): raise KeyboardInterrupt
                last_refresh=time.monotonic()
            sampler.enabled=bool(d.resume_authorized and d.cluster_enabled)
            if sampler.enabled: sampler.tick()
            else: sampler.stop()
        elif live or os.environ.get("BTCZ_DASHBOARD_WEB_ID"):
            if standalone and time.monotonic()-last_refresh>=2:
                pinned=os.environ.get("BTCZ_DASHBOARD_SESSION","")
                meta=read_current_metadata()
                if isinstance(meta,dict) and meta.get("sessionId")==pinned and pinned:
                    plan=mapping(meta.get("plan")); st=mapping(meta.get("status"))
                    d.return_cleaned=plan.get("zwalletMode")=="return" and st.get("sessionId")==pinned and st.get("phase")=="shamir_recovery_complete" and st.get("hostCleaned") is True
                last_refresh=time.monotonic()
            if not getattr(d,"return_cleaned",False): sampler.tick()
        if time.monotonic()-last_web>=2:
            if reattach: web_live.publish_resume(d)
            else: web_live.publish(d)
            last_web=time.monotonic()
        if live:
            try: c, r = os.get_terminal_size(out.fileno())
            except OSError: c, r = cols, rows
            if c >= 55 and r >= 21:
                out.write("\x1b[H" + d.frame(c, r).replace("\n","\x1b[K\n") + "\x1b[K\x1b[J")
            else:
                out.write("\x1b[H\x1b[2J" + d.status[:max(1,c-1)])
            out.flush()
        else:
            pct, left = d.overall()
            estimate=f"TOTAL EST {pct:.1f}% ETA paused" if d.estimate_paused() else f"TOTAL EST {pct:.1f}% ETA {duration(left)}"
            msg = estimate+" | " + d.status + (" | " + d.progress if d.progress else "") + (" | " + d.detail if d.detail else "")
            now = time.monotonic()
            if force or (msg != d.last_line and now-d.last_plain >= 1) or now-d.last_plain >= 15:
                print(f"[{stage}/8] {duration(now-d.start)}  {msg}", file=out, flush=True)
                d.last_line, d.last_plain = msg, now
    continuous = live and os.environ.get("BTCZ_DASHBOARD_CONTINUOUS")=="1"
    if live: out.write(("" if continuous else "\x1b[?1049h")+"\x1b[?25l")
    tty = None
    saved_tty = None
    if live:
        try:
            tty = os.open("/dev/tty", os.O_RDONLY | os.O_NONBLOCK)
            saved_tty = termios.tcgetattr(tty)
            attrs = termios.tcgetattr(tty)
            attrs[3] &= ~(termios.ICANON | termios.ECHO)
            attrs[6][termios.VMIN] = 0
            attrs[6][termios.VTIME] = 0
            termios.tcsetattr(tty, termios.TCSANOW,attrs)
        except (OSError, termios.error):
            if tty is not None: os.close(tty)
            tty = None
    if standalone and tty is None:
        if live: out.write("\x1b[?25h"+("" if continuous else "\x1b[?1049l")); out.flush()
        print("Interactive terminal input unavailable",file=out)
        return
    buf = b""
    def interrupted(signum, frame):
        raise KeyboardInterrupt
    signal.signal(signal.SIGTERM, interrupted)
    try:
        draw(True)
        next_draw = time.monotonic()+(.5 if live else 1)
        while True:
            fds = ([] if standalone else [sys.stdin.fileno()]) + ([tty] if tty is not None else [])
            ready, _, _ = select.select(fds, [], [], max(0, next_draw-time.monotonic()))
            if tty is not None and tty in ready:
                try: keys = os.read(tty, 64)
                except BlockingIOError: keys = b""
                if standalone:
                    if b"q" in keys.lower(): break

                d.handle_keys(keys)
                draw(True)
            if not standalone and sys.stdin.fileno() in ready:
                chunk = os.read(sys.stdin.fileno(), 16384)
                if not chunk: break
                parts = re.split(b"[\r\n]", buf+chunk)
                buf = parts.pop()[-16384:]
                for part in parts: d.feed(part.decode("utf-8", "replace"))
            if time.monotonic() >= next_draw:
                draw()
                next_draw = time.monotonic()+(.5 if live else 1)
        if buf: d.feed(buf.decode("utf-8", "replace"))
    except KeyboardInterrupt:
        pass
    finally:
        if tty is not None:
            try: termios.tcsetattr(tty,termios.TCSANOW,saved_tty)
            except (OSError,termios.error): pass
            finally: os.close(tty)
        sampler.stop()
        if not reattach: web_live.publish(d,active=False)
        if not standalone: d.save()
        if live: out.write("\x1b[?25h"+("" if continuous else "\x1b[?1049l"))
        out.flush()
    if not standalone and not continuous: print(f"[{stage}/8] {title}: {d.status} ({duration(time.monotonic()-d.task_start)})", file=out)

# Strict field allowlist: no arbitrary response strings, credentials, wallet
# artifacts, SSH key comments, tokens, reset PINs or debug data.
def mapping(value):
    return value if isinstance(value, dict) else {}

def array(value):
    return value if isinstance(value, list) else []

def number(value):
    if type(value) is int: return str(value)
    if type(value) is float and math.isfinite(value):
        return str(value)
    return "-"

def btc(value):
    if type(value) in (int,float) and (type(value) is int or math.isfinite(value)):
        return f"{value:.8f}".rstrip("0").rstrip(".") or "0"
    return "-"

def flag(value):
    return "yes" if value is True else "no" if value is False else "-"

def one_of(value, allowed):
    return value if isinstance(value,str) and value in allowed else "-"

def hex_field(value, pattern):
    return value if isinstance(value,str) and re.fullmatch(pattern,value,re.ASCII) else "-"

def address(value, prefix=None):
    if not isinstance(value,str): return "-"
    if prefix in ("t1","t3"):
        pattern = prefix + r"[1-9A-HJ-NP-Za-km-z]{20,64}"
    else:
        pattern = r"(?:t[13][1-9A-HJ-NP-Za-km-z]{20,64}|z[A-Za-z0-9]{20,255})"
    return value if re.fullmatch(pattern,value,re.ASCII) else "-"

PUBKEY_PATTERN = r"(?:(?:02|03)[0-9a-fA-F]{64}|04[0-9a-fA-F]{128})"

def verified_public_script(p):
    """Accept only standard multisig structure; reject extra script data."""
    script = p.get("redeemScript")
    if not isinstance(script,str) or not re.fullmatch(r"[0-9a-fA-F]{2,1024}",script) or len(script)%2:
        return "-"
    try:
        raw = bytes.fromhex(script)
        required,total = p.get("required"),p.get("total")
        if type(required) is not int or type(total) is not int or not 1 <= required <= total == 3:
            return "-"
        if raw[0] != 0x50+required or raw[-2:] != bytes((0x50+total,0xae)):
            return "-"
        pos, keys = 1, []
        while pos < len(raw)-2:
            size = raw[pos]; pos += 1
            key = raw[pos:pos+size].hex()
            if size not in (33,65) or not re.fullmatch(PUBKEY_PATTERN,key):
                return "-"
            keys.append(key); pos+=size
        if pos != len(raw)-2 or len(keys)!=total:
            return "-"
        expected = array(p.get("pubkeys"))
        if expected and keys != [str(x).lower() for x in expected]:
            return "-"
        return script
    except (ValueError,IndexError,TypeError):
        return "-"

def public_plan_details(p):
    coin = mapping(p.get("coinbasePlan"))
    fee = mapping(p.get("feePolicy"))
    preview = mapping(p.get("transactionPreview"))
    policy = mapping(p.get("transactionPolicy"))
    est = mapping(fee.get("utxoEstimate")) or mapping(preview.get("utxoEstimate"))
    decoded = mapping(p.get("redeemDecoded"))
    source = address(p.get("t3Source"),"t3")
    destination = address(p.get("t3Return") or policy.get("destination"))
    mode = one_of(p.get("rescueMode"),("coinbase_production","t3_transparent_spendable"))
    req, total = number(p.get("required")), number(p.get("total"))
    identity = [f"Source T3: {source}"]
    # Exact RPC order, not a claim that the SSH slot or a named holder owns it.
    addresses = array(decoded.get("addresses"))
    for i in range(3):
        v = address(addresses[i],"t1") if i<len(addresses) else "-"
        identity.append(f"Redeem T1 #{i+1}: {v}" if v!="-" else f"Redeem T1 #{i+1}: unavailable from RPC")
    identity += [f"Return / destination: {destination}", f"On-chain quorum: {req}-of-{total}",
                 f"Decoded P2SH: {address(decoded.get('p2sh'),'t3')}"]
    pubs = array(p.get("pubkeys"))
    for i,k in enumerate(pubs[:3],1):
        identity.append(f"Redeem public key #{i}: {hex_field(k,PUBKEY_PATTERN)}")
    script = verified_public_script(p)
    identity.append("Redeem script (public hex): "+script)
    if script!="-" and len(pubs)==3:
        identity.append("Redeem ASM: "+req+" "+" ".join(hex_field(k,PUBKEY_PATTERN) for k in pubs)+" "+total+" OP_CHECKMULTISIG")
    detected = coin.get("totalDetectedCoinbaseUtxos",est.get("inputCount",preview.get("estimatedInputCount")))
    selected = coin.get("totalSelectedCoinbaseUtxos",est.get("selectedInputCount",preview.get("selectedInputCount")))
    selected_amt = coin.get("totalAmount",est.get("selectedAmount"))
    batches = array(coin.get("batches"))
    direct = array(p.get("directSpendUtxos"))
    if selected is None and direct: selected = len(direct)
    if selected_amt is None and direct and all(type(mapping(u).get("satoshis")) is int for u in direct):
        selected_amt = sum(mapping(u)["satoshis"] for u in direct)/100000000
    n_batches = coin.get("expectedBatchCount")
    txbytes = fee.get("estimatedTxBytes",est.get("estimatedBytes",preview.get("estimatedTxBytes")))
    overview = [f"UTXOs: {number(selected)} selected / {number(detected)} detected | batches: {number(n_batches)}",
                f"Selected amount: {btc(selected_amt)} BTCZ | estimated tx bytes: {number(txbytes)}"]
    requested = fee.get("requestedAmountBtcz",policy.get("requestedAmountBtcz"))
    returned = "all minus auto fee" if fee.get("returnAllMinusFee") is True else btc(requested)+" BTCZ"
    policy_rows = [
        f"Mode: {mode} | on-chain quorum {req}-of-{total}",
        f"Destination type: {one_of(policy.get('destinationType'),('t1','t3','z'))}",
        f"Return locked to source: {flag(policy.get('returnLockedToSource'))}",
        f"Canopy locked return: {flag(policy.get('canopyLockedReturn'))}",
        f"Requested return: {returned}",
        f"Fee rate: {number(fee.get('feeRateSatByte',preview.get('feeRateSatByte')))} sat/byte",
        f"Minimum auto fee: {btc(fee.get('minAutoFeeBtcz',preview.get('minAutoFeeBtcz')))} BTCZ",
        f"Maximum fee: {btc(fee.get('maxFeeBtcz',preview.get('maxFeeBtcz')))} BTCZ",
        f"Estimated fee: {btc(preview.get('estimatedFeeBtcz',est.get('feeBtcz')))} BTCZ",
        f"Estimated fee: {number(preview.get('estimatedFeeSats',est.get('estimatedFeeSats')))} sat",
        f"Minimum relay fee: {btc(fee.get('minRelayFeeBtczPerKb'))} BTCZ/kB",
        f"Fee mode: {one_of(fee.get('feeMode'),('auto-minimum-capped-by-estimated-bytes',))}",
        f"Estimated outputs: {number(est.get('estimatedOutputCount'))} | estimated return bytes: {number(fee.get('estimatedReturnBytes'))}",
        f"UTXO selection: {one_of(coin.get('selectionMode',est.get('selectionMode')),('first','first_only','all','manual'))}",
        f"Selection complete: {flag(est.get('selectionComplete'))}",
        f"Direct spend likely: {flag(preview.get('directSpendLikely'))}",
        f"Scan from height: {number(p.get('scanFromHeight',preview.get('scanFromHeight')))}",
        f"Current block at planning: {number(preview.get('currentBlock'))}",
        f"Expiry blocks: {number(preview.get('expiryBlocks'))} | expiry height: {number(preview.get('expiryheight'))}",
        f"Max tx bytes: {number(coin.get('maxBytes',est.get('maxTxBytes')))} | hard limit: {number(coin.get('hardLimitBytes'))}",
    ]
    if p.get("zwalletMode")=="return":
        policy_rows.insert(0,"SHAMIR RECOVERY RETURN - existing Z wallet -> original T3 only; no T1 keys")
    elif p.get("zwalletMode")=="verify":
        policy_rows.insert(0,"SHAMIR BACKUP VERIFICATION ONLY - no T1 keys, no transaction")
    elif mode=="coinbase_production":
        policy_rows.append("Planned route: T3 -> temporary Z -> return destination")
    elif preview.get("directSpendLikely") is True:
        policy_rows.append("Planned route: direct transparent spend (no temporary Z)")
    elif mode=="t3_transparent_spendable":
        policy_rows.append("Planned route: temporary Z fallback")
    session = hex_field(p.get("sessionId"),r"rescue-[0-9]{1,20}-[0-9a-fA-F]{8}")
    created = hex_field(p.get("createdAt"),r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?Z")
    rows = overview + identity + policy_rows + [
        "Plan hash: "+hex_field(p.get("planHash"),r"[0-9a-fA-F]{64}"),
        "Session: "+session, "Created (UTC): "+created,
        f"Selected satoshis: {number(coin.get('totalSatoshis',est.get('selectedSatoshis')))}",
        f"Coinbase inputs detected: {number(coin.get('totalDetectedCoinbaseUtxos',est.get('coinbaseCount')))}",
        f"Estimated source amount: {btc(fee.get('estimatedSourceAmountBtcz'))} BTCZ",
        f"Selected heights: {number(est.get('selectedFirstHeight',est.get('firstHeight')))} - {number(est.get('selectedLastHeight',est.get('lastHeight')))}",
        "SSH authorization (not a BTCZ signing receipt):",
    ]
    ssh = mapping(p.get("ssh"))
    custom = mapping(p.get("customSshQuorum"))
    rows.append("Custom SSH quorum: "+flag(custom.get("enabled") if custom else False))
    for slot in ("k1","k2","k3"):
        k = mapping(ssh.get(slot))
        fp = hex_field(k.get("fingerprint"),r"(?:[0-9a-fA-F]{64}|SHA256:[A-Za-z0-9+/]{43}={0,1})")
        rows += [f"SSH {slot.upper()} authorized: {flag(k.get('authorized'))} | {one_of(k.get('type'),('ssh-ed25519','ssh-rsa','ecdsa-sha2-nistp256','ecdsa-sha2-nistp384','ecdsa-sha2-nistp521'))}",
                 f"SSH {slot.upper()} public fingerprint: {fp}"]
    def add_utxo(u, index):
        u = mapping(u)
        rows.append(f"UTXO {index}: {hex_field(u.get('txid'),r'[0-9a-fA-F]{64}')}:{number(u.get('vout'))}")
        rows.append(f"  {btc(u.get('amount'))} BTCZ | sats {number(u.get('satoshis'))} | height {number(u.get('height'))} | conf {number(u.get('confirmations'))}")
        rows.append(f"  coinbase: {flag(u.get('coinbase'))} | spendable: {flag(u.get('spendable'))} | input bytes: {number(u.get('estimatedInputBytes'))}")
        script = hex_field(u.get("scriptPubKey"),r"(?:a914[0-9a-fA-F]{40}87|76a914[0-9a-fA-F]{40}88ac)")
        if script!="-": rows.append("  scriptPubKey: "+script)
        method = one_of(u.get("coinbaseClassifierMethod"),(
            "getaddressutxos-flag","getrawtransaction-vin-coinbase","getblock-verbosity2-vin-coinbase",
            "getblock-first-txid","raw-failed-no-height","classification-failed","unknown"))
        if method!="-": rows.append("  Coinbase classification: "+method)
    idx = 0
    for i,b in enumerate(batches,1):
        b = mapping(b)
        rows.append(f"Batch {i}: inputs {number(b.get('inputCount'))} | amount {btc(b.get('amount'))} BTCZ | est. {number(b.get('estimatedBytes'))} bytes")
        rows.append(f"  heights {number(b.get('firstHeight'))} - {number(b.get('lastHeight'))} | limit {number(b.get('limit'))} | sats {number(b.get('satoshis'))}")
        for u in array(b.get("utxos")):
            idx+=1; add_utxo(u,idx)
    if direct:
        rows.append("Selected transparent inputs:")
        for i,u in enumerate(direct,1): add_utxo(u,i)
    if not idx and not direct:
        rows.append("Individual selected inputs unavailable in accepted plan.")
    return identity, policy_rows, rows, overview

def summary(path):
    with open(path) as f:
        j = json.load(f)
    if j.get("ok") is not True or not isinstance(j.get("plan"),dict):
        raise ValueError("Plan not accepted")
    web_live.bind_session(j.get("sessionId") or j["plan"].get("sessionId") or "")
    identity, policy, rows, overview = public_plan_details(j["plan"])
    if os.environ.get("BTCZ_DASHBOARD_CONTINUOUS")!="1":
        print("+----------------------------------------------------------+")
        print("| TRANSACTION PLAN                                        |")
        print("+----------------------------------------------------------+")
        for line in overview + identity[:6]: print("  "+line)
        print("+----------------------------------------------------------+")
    state = load_state()
    if isinstance(state,dict):
        state.setdefault("1",{})["plan"] = identity
        state.setdefault("2",{})["plan"] = policy
        state.setdefault("5",{})["plan"] = rows
        store_state(state)

def setup_screen():
    stage, stream, elapsed = sys.argv[2:5]
    prompt, *rows = sys.stdin.read().splitlines()
    d=Dashboard(int(stage), "Configuration", stream, int(elapsed))
    d.setup_rows=rows
    d.setup_prompt=prompt
    out=sys.stderr
    with open("/dev/tty","r",encoding="utf-8",errors="replace") as tty:
        while True:
            cols,height=os.get_terminal_size(out.fileno())
            if cols<55 or height<21:
                out.write("\x1b[H\x1b[2J"+"\n".join("".join(c for c in line if 32<=ord(c)<127) for line in rows+[prompt])+"\n> ")
                out.write("\x1b[?25h"); out.flush()
                return
            frame=d.frame(cols,height)
            out.write("\x1b[H"+frame.replace("\n","\x1b[K\n")+"\x1b[K\x1b[J"+
                      f"\x1b[{d.setup_cursor};5H\x1b[?25h")
            out.flush()
            if d.setup_page>=d.setup_pages-1: return
            response=tty.readline()
            if not response: raise SystemExit(1)
            if response.strip().lower()=="p": d.setup_page=max(0,d.setup_page-1)
            else: d.setup_page+=1

if __name__ == "__main__":
    if sys.argv[1] == "--setup":
        setup_screen()
    elif sys.argv[1] == "--web-init":
        web_live.init()
    elif sys.argv[1] == "--web-finish":
        web_live.finish(int(sys.argv[2]),int(sys.argv[3]))
    elif sys.argv[1] == "--summary":
        try: summary(sys.argv[2])
        except (OSError, ValueError, TypeError, AttributeError):
            print("ERROR: unable to read accepted transaction plan", file=sys.stderr)
            sys.exit(1)
    else:
        monitor()
