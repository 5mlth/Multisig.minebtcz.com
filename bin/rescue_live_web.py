"""Read-only dashboard snapshots, private on disk and projected by the API."""
import hashlib
import json
import os
import re
import secrets
import stat
import tempfile
import time
from pathlib import Path

TTL = 24 * 3600
ROOT = Path(__file__).resolve().parents[1] / "data" / "ssh-portal" / "live-dashboard"
SESSION = re.compile(r"rescue-[0-9]+-[0-9a-f]{8}")

def root():
    return ROOT

def read(path):
    try:
        with open(path, encoding="utf8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}

def write(path, payload):
    fd, temp = tempfile.mkstemp(prefix=".live-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf8") as f:
            json.dump(payload, f, allow_nan=False, separators=(",", ":"))
        os.replace(temp, path)
    finally:
        try: os.unlink(temp)
        except FileNotFoundError: pass

def persist(f, payload):
    write(f, payload)
    session=payload.get("sessionId","")
    if SESSION.fullmatch(session):
        # Session-indexed snapshot is private on disk. Only the public projection
        # is served by the status route, never this file itself.
        write(root() / (session+".json"), payload)

def init():
    dest = root()
    dest.mkdir(mode=0o700, exist_ok=True)
    if dest.is_symlink() or dest.stat().st_uid != os.geteuid() or stat.S_IMODE(dest.stat().st_mode) != 0o700:
        raise OSError("invalid private dashboard directory")
    now = time.time()
    for f in dest.iterdir():
        try:
            if re.fullmatch(r"(?:[a-f0-9]{64}|rescue-[0-9]+-[a-f0-9]{8}(?:\.telemetry)?)\.json",f.name) and not f.is_symlink() and f.stat().st_mtime < now-TTL:
                f.unlink()
        except OSError: pass
    token = secrets.token_hex(32)
    digest = hashlib.sha256(token.encode()).hexdigest()
    write(dest / (digest + ".json"), {"createdAt":now,"updatedAt":now,"active":False,"stage":3})
    # Printed only to the already authenticated SSH wizard. Token is never stored.
    print(digest,token)

def existing():
    digest = os.environ.get("BTCZ_DASHBOARD_WEB_ID","")
    if not re.fullmatch(r"[a-f0-9]{64}",digest):
        return None, {}
    f = root() / (digest + ".json")
    old = read(f)
    if not isinstance(old,dict) or not isinstance(old.get("createdAt"),(int,float)) or time.time()-old["createdAt"]>TTL:
        return None, {}
    return f,old

def node_alive(d, now):
    """A fresh explicit observation of bitcoinzd in this Rescue container."""
    return (not d.host_error and not getattr(d, "return_cleaned", False)
            and d.host_sample.get("CONTAINER") == "running"
            and d.host_sample.get("NODE") == "running"
            and 0 <= now - d.host_sample_at <= 25)

def publish(d, active=True):
    try:
        f,old=existing()
        if not f:return
        now=time.monotonic()
        pct,eta=d.overall(now)
        session=os.environ.get("BTCZ_DASHBOARD_SESSION","")
        if not SESSION.fullmatch(session):session=old.get("sessionId","")
        # Refuse cross-session association if the active plan changed.
        if old.get("sessionId") and session!=old["sessionId"]:return
        value={"createdAt":old["createdAt"],"updatedAt":time.time(),"active":active,
               "sessionId":session,"stream":d.stream,"mode":d.mode,"host":d.host,"stage":d.stage,
               "sshUser":getattr(d,"ssh_user","-"),
               "operation":d.status[:120],"elapsed":max(0,int(now-d.start)),
               "totalPct":round(pct,2),"eta":round(eta),"paused":d.estimate_paused(now),
               "transferPct":d.transfer_pct,"transferBytes":d.transfer_bytes,"totalBytes":d.bytes_total,
               "resumeBytes":d.resume_offset,"rate":d.rate,"transferEta":d.transfer_eta,
               "checksum":d.checksum,"nodeAlive":node_alive(d, now),"hostSample":d.host_sample if not d.host_error and not getattr(d,"return_cleaned",False) and 0<=now-d.host_sample_at<=25 else {},
               "hostSampleAge":max(0,now-d.host_sample_at) if d.host_sample_at else None,
               "completed":False,"failed":False,"details":{}}
        for stage in range(4,9):
            saved=d.state.get(str(stage),{})
            metrics={**saved.get("metrics",{}), **(d.metrics if stage==d.stage else {})}
            value["details"][str(stage)]={k:v for k,v in metrics.items() if k in ("ssh","wg","docker","compose","disk","route","cache_heights","cache_age","template_height","daemon","relay","bootstrap_resume","bootstrap_repair","bootstrap_retry_reason","layout_error")}
        if d.standalone:value["details"]=old.get("details",{})
        if d.standalone:
            for field in ("stream","mode","host"):
                if old.get(field):value[field]=old[field]
        if d.standalone:
            # Standalone monitor must not reset a completed deployment.
            for k in ("stage","operation","elapsed","totalPct","eta","paused","completed","failed","transferPct","transferBytes","totalBytes","resumeBytes","rate","transferEta","checksum"):
                if k in old:value[k]=old[k]
        elif old.get("stage")==d.stage and not value["hostSample"] and old.get("hostSample") and old.get("hostSampleAge") is not None:
            age=old["hostSampleAge"]+max(0,time.time()-old["updatedAt"])
            if age<=25 and not d.host_error and not getattr(d,"return_cleaned",False):value.update(hostSample=old["hostSample"],hostSampleAge=age)
        persist(f,value)
    except (OSError,ValueError,TypeError,AttributeError):
        pass  # Dashboard transport is optional and must never affect rescue.

def publish_resume(d):
    """Update only sanitized telemetry; never rewrite the transaction/deployment snapshot."""
    try:
        sid=d.session_id
        if not SESSION.fullmatch(sid): return
        base=read(root()/(sid+".json"))
        if base.get("sessionId")!=sid or not isinstance(base.get("createdAt"),(int,float)): return
        if not d.resume_observed and not d.resume_cleaned: return
        now=time.monotonic()
        fresh=d.resume_authorized and not d.host_error and not d.resume_cleaned and 0<=now-d.host_sample_at<=25
        value={"sessionId":sid,"createdAt":base["createdAt"],"updatedAt":time.time(),
               "hostSample":d.host_sample if fresh else {},
               "hostSampleAge":max(0,now-d.host_sample_at) if fresh else None,
               "nodeAlive":bool(fresh and node_alive(d,now))}
        write(root()/(sid+".telemetry.json"),value)
    except (OSError,ValueError,TypeError,AttributeError):
        pass

def bind_session(session):
    try:
        f,old=existing()
        if f and SESSION.fullmatch(session) and not old.get("sessionId"):
            old["sessionId"]=session
            persist(f,old)
    except (OSError,ValueError,TypeError):pass

def finish(stage,rc):
    try:
        f,old=existing()
        if not f:return
        if old.get("hostSampleAge") is not None:
            old["hostSampleAge"] += max(0,time.time()-old["updatedAt"])
        old.update(active=False,stage=stage,updatedAt=time.time(),failed=rc!=0)
        if stage==8 and rc==0:
            old.update(completed=True,totalPct=100,eta=0,paused=False,operation="Deployment complete")
        elif rc!=0:
            previous=old.get("operation","")
            if not isinstance(previous,str) or not re.fullmatch(r"[A-Za-z0-9 ()/;:.,_+%=-]{1,80}",previous):
                previous="Unknown deployment phase"
            old["operation"]=f"Operation failed (exit {rc}): {previous}"[:120]
            old["paused"]=True
        persist(f,old)
    except (OSError,ValueError,TypeError):pass
