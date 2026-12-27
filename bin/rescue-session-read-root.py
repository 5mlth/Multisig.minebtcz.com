#!/usr/bin/python3 -I
"""Read only fixed current-session metadata; never read inbox, wallet, PIN or Shamir files."""
import io, json, os, pathlib, re, stat, sys, tarfile
BASE = pathlib.Path(__file__).resolve().parents[1] / "data" / "rescue"
SID = re.compile(r"rescue-[0-9]+-[a-f0-9]{8}")
PHASE = re.compile(r"[A-Za-z0-9_]{1,64}")
def get_bytes(path):
    # Root-controlled ancestors only, no symbolic links or untrusted writable directories.
    for parent in (path.parent, *path.parent.parents):
        s = parent.lstat()
        if not stat.S_ISDIR(s.st_mode) or s.st_uid != 0 or s.st_mode & 0o022:
            raise ValueError("unsafe metadata parent")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as f:
        s = os.fstat(f.fileno())
        if not stat.S_ISREG(s.st_mode) or s.st_uid != 0 or s.st_mode & 0o022 or s.st_size > 64*1024*1024:
            raise ValueError("unsafe metadata")
        return f.read(64*1024*1024+1)
def get(path): return json.loads(get_bytes(path))
def current(pointer=None):
    if pointer is None: pointer = get(BASE/"current-session.json")
    sid = pointer.get("sessionId","")
    if not SID.fullmatch(sid): raise ValueError("invalid current session")
    folder = BASE/"sessions"/sid
    plan = get(folder/"plan.json")
    if plan != pointer.get("plan") or plan.get("sessionId") != sid or plan.get("scrubbedAt"):
        raise ValueError("current plan mismatch")
    return sid,folder,plan
def view(sid,folder,plan):
    try: status=get(BASE/"status.json")
    except FileNotFoundError: status={}
    if plan.get("zwalletMode") in ("verify","return"):
        try: host=get(folder/"status.json")
        except FileNotFoundError: host={}
        if host.get("sessionId")==sid:
            status=host
    phase=status.get("phase","unknown") if status.get("sessionId")==sid else "unknown"
    # Read only the host bound to this exact authorized plan.
    host=""
    try:
        auth=get(folder/"start-authorized.json")
        if (auth.get("sessionId")==sid and auth.get("stream")==plan.get("stream") and auth.get("ok") is True
            and isinstance(auth.get("dedicatedHost"),str) and re.fullmatch(r"[A-Z0-9_]{1,32}",auth["dedicatedHost"])):
            host=auth["dedicatedHost"]
    except (OSError,ValueError,AttributeError):
        pass
    cleaned=False
    try:
        clean=get(folder/"host-cleaned.json")
        cleaned=clean.get("sessionId")==sid
    except (OSError,ValueError,AttributeError):
        pass
    # No SSH tokens, raw plan, PIN or private fields in the monitoring projection.
    summary={k:plan[k] for k in ("sessionId","stream","rescueMode","zwalletMode","t3Source","t3Return","required","total","redeemDecoded","redeemScript","pubkeys","coinbasePlan","directSpendUtxos","feePolicy","transactionPreview","transactionPolicy") if k in plan}
    return {"sessionId":sid,"dedicatedHost":host,"hostCleaned":cleaned,"plan":summary,"status":{"sessionId":sid,"phase":phase if isinstance(phase,str) and PHASE.fullmatch(phase) else "unknown","hostCleaned":status.get("hostCleaned") is True and status.get("sessionId")==sid}}
def package(sid,folder,plan):
    auth=get(folder/"start-authorized.json")
    if auth.get("sessionId")!=sid or auth.get("ok") is not True or auth.get("stream")!=plan.get("stream") or not re.fullmatch(r"[A-Z0-9_]+",auth.get("dedicatedHost","")):
        raise ValueError("dedicated host authorization missing")
    data={"plan.json":get_bytes(folder/"plan.json"),"plan.hash":get_bytes(folder/"plan.hash"),"start-authorized.json":get_bytes(folder/"start-authorized.json")}
    if data["plan.hash"].decode().strip()!=plan.get("planHash") or json.loads(data["plan.json"])!=plan:
        raise ValueError("plan hash or content changed")
    for slot in ("k1","k2","k3","keyholder"):
        name="ssh/"+slot+"/authorized_keys"
        data[name]=get_bytes(folder/name)
        lines=data[name].decode().splitlines()
        if not lines or any(not re.fullmatch(r"(ssh-ed25519|ssh-rsa|ecdsa-sha2-nistp(?:256|384|521)) [A-Za-z0-9+/=]+(?: [^\r\n]*)?",line) for line in lines):
            raise ValueError("invalid SSH public key")
    # Verify pointer again before releasing a package. No newest-session fallback.
    if current()[0]!=sid: raise ValueError("session changed")
    with tarfile.open(fileobj=sys.stdout.buffer, mode="w|") as tar:
        for name,content in data.items():
            info=tarfile.TarInfo(name); info.size=len(content); info.mode=0o600
            tar.addfile(info,io.BytesIO(content))
def wg_host():
    """Return the authorized host until verified terminal cleanup; no secrets."""
    try:
        pointer=get(BASE/"current-session.json")
    except FileNotFoundError:
        return ""
    sid=pointer.get("sessionId","")
    if not SID.fullmatch(sid): raise ValueError("invalid current session")
    folder=BASE/"sessions"/sid
    try: auth=get(folder/"start-authorized.json")
    except FileNotFoundError: return ""
    host=auth.get("dedicatedHost","")
    if not host and auth.get("sessionId")==sid and auth.get("ok") is True: return ""
    if auth.get("sessionId")!=sid or auth.get("ok") is not True or not re.fullmatch(r"[A-Z0-9_]{1,32}",host):
        raise ValueError("invalid dedicated host authorization")
    # Never unpin just because the authorization TTL elapsed or Docker stopped.
    try:
        state=get(folder/"status.json")
        clean=get(folder/"host-cleaned.json")
    except FileNotFoundError:
        return host
    if state.get("sessionId")==sid and state.get("phase") in ("completed","completed_no_wipe","shamir_recovery_complete","shamir_backup_verified") and clean.get("sessionId")==sid:
        return ""
    return host

def wg_settled():
    # Only accept the current plan's durable cleanup and its exact link generation.
    try:
        pointer=get(BASE/"current-session.json")
        sid=pointer.get("sessionId","")
        if not SID.fullmatch(sid): raise ValueError("invalid session")
        folder=BASE/"sessions"/sid
        if wg_host(): return ""
        auth=get(folder/"start-authorized.json")
        state=get(folder/"status.json")
        clean=get(folder/"host-cleaned.json")
        host=auth.get("dedicatedHost","")
        nonce=clean.get("linkGeneration","")
        if (auth.get("sessionId")==sid and auth.get("ok") is True
            and re.fullmatch(r"[A-Z0-9_]{1,32}",host)
            and clean.get("sessionId")==sid and clean.get("linkHost")==host
            and state.get("sessionId")==sid and state.get("phase") in ("completed","completed_no_wipe","shamir_recovery_complete","shamir_backup_verified")
            and re.fullmatch(r"[a-f0-9]{32}",nonce)):
            return host+" "+nonce
    except FileNotFoundError: pass
    return ""

def main():
    if os.geteuid()!=0 or len(sys.argv)!=2: raise ValueError("invalid invocation")
    action=sys.argv[1]
    if action=="probe": print("BTCZ_SESSION_READER_OK"); return
    if action=="wg-host": print(wg_host()); return
    if action=="wg-settled": print(wg_settled()); return
    if action not in ("view","package"): raise ValueError("invalid operation")
    if action=="view":
        try: pointer=get(BASE/"current-session.json")
        except FileNotFoundError:
            print(json.dumps({"sessionId":None,"plan":None,"status":{"phase":"idle"}})); return
        sid,folder,plan=current(pointer)
        print(json.dumps(view(sid,folder,plan)))
    else: package(*current())
if __name__=="__main__":
    try: main()
    except (OSError,ValueError,TypeError,KeyError,AttributeError):
        print("RESCUE_METADATA_UNAVAILABLE: current plan missing, inconsistent or inaccessible",file=sys.stderr)
        sys.exit(1)
