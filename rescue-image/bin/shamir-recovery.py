#!/usr/bin/env python3
"""BTCZ v303: session-bound 3-of-3 Shamir backup. Never log secret input."""
import base64, hashlib, hmac, json, os, pathlib, re, secrets, subprocess, sys, tempfile, time
import urllib.request
import stat
S = pathlib.Path(os.environ.get("SESSION_DIR", "/session"))
R = pathlib.Path(os.environ.get("BTCZ_SHAMIR_RAM", "/dev/shm/btcz-shamir"))
D = pathlib.Path(os.environ.get("BTCZ_DATADIR", "/root/.bitcoinz"))
M = S / "shamir-manifest.json"
GATE = pathlib.Path("/run/btcz-zwallet-ready")
SLOTS = ("k1", "k2", "k3")
def sha(x): return hashlib.sha256(x).hexdigest()
def canonical(x): return json.dumps(x, sort_keys=True, separators=(",", ":")).encode()
def read(p): return json.loads(p.read_text())
def atom(p, b, mode=0o600):
    fd, name = tempfile.mkstemp(dir=p.parent)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(b); f.flush(); os.fsync(f.fileno())
        os.chmod(name, mode); os.replace(name, p)
        fd = os.open(p.parent, os.O_RDONLY)
        try: os.fsync(fd)
        finally: os.close(fd)
    finally:
        if os.path.exists(name): os.unlink(name)
def mul(a,b):
    out=0
    while b:
        if b&1: out^=a
        a=(a<<1)^ (0x11b if a&128 else 0); b>>=1
    return out
def inv(a):
    if not a: raise ValueError()
    out=1
    for _ in range(254): out=mul(out,a)
    return out
def split(secret):
    a,b=secrets.token_bytes(len(secret)),secrets.token_bytes(len(secret))
    return [bytes(v^mul(x,u)^mul(mul(x,x),w) for v,u,w in zip(secret,a,b)) for x in (1,2,3)]
def combine(parts):
    if set(parts)!={1,2,3} or len({len(v) for v in parts.values()})!=1: raise ValueError()
    weights={x:mul(mul(y,z),inv(mul(x^y,x^z))) for x in parts for y,z in [tuple(i for i in parts if i!=x)]}
    return bytes(mul(weights[1],a)^mul(weights[2],b)^mul(weights[3],c) for a,b,c in zip(parts[1],parts[2],parts[3]))
def plan():
    raw=(S/"plan.json").read_bytes(); p=json.loads(raw)
    t=p["t3Source"]; h=p["planHash"]
    if p.get("rescueMode") not in ("coinbase_production","coinbase_rescue") or not re.fullmatch(r"t3[A-Za-z0-9]+",t) or not re.fullmatch(r"[a-fA-F0-9]{64}",h): raise ValueError()
    if p.get("t3Return",t)!=t or p["transactionPolicy"]["destination"]!=t or p["transactionPolicy"].get("returnLockedToSource") is not True: raise ValueError()
    if (S/"plan.hash").read_text().strip()!=h or p.get("redeemDecoded",{}).get("reqSigs")!=3 or p.get("redeemDecoded",{}).get("totalKeys")!=3: raise ValueError()
    return {"session":p["sessionId"],"planHash":h,"planDigest":sha(raw),"destination":t}
def validate_backup(b, stream, dest):
    if not isinstance(b,dict) or set(b)!={"session","planHash","planDigest","destination","version","threshold","height","zAddress","stream","commitments"}: raise ValueError()
    if b["stream"]!=stream or b["destination"]!=dest or b["version"]!=306 or b["threshold"]!=3: raise ValueError()
    if not re.fullmatch(r"rescue-[0-9]+-[a-f0-9]{8}",b["session"]): raise ValueError()
    if any(not re.fullmatch(r"[a-f0-9]{64}",b[k]) for k in ("planHash","planDigest")): raise ValueError()
    if type(b["height"]) is not int or b["height"]<0 or not re.fullmatch(r"z[A-Za-z0-9]{20,200}",b["zAddress"]): raise ValueError()
    if set(b["commitments"])!=set(SLOTS) or any(not re.fullmatch(r"[a-f0-9]{64}",v) for v in b["commitments"].values()): raise ValueError()
    return b
def manifest():
    m=read(M)
    if any(m.get(k)!=v for k,v in plan().items()) or m.get("threshold")!=3: raise ValueError()
    if m.get("version")==306:
        p=read(S/"plan.json"); b=validate_backup(m["backup"],p["stream"],p["t3Source"])
        if m["zAddress"]!=b["zAddress"] or m["commitments"]!=b["commitments"] or m["height"]!=b["height"] or m["kind"] not in ("new","reuse"): raise ValueError()
        if m["kind"]=="reuse" and b!=p.get("zwalletBackup"): raise ValueError()
        if m["kind"]=="new" and (p.get("zwalletBackup") or b["session"]!=p["sessionId"] or b["planDigest"]!=plan()["planDigest"] or b["planHash"]!=p["planHash"]): raise ValueError()
    elif m.get("version")!=303 or set(m["commitments"])!=set(SLOTS): raise ValueError()
    return m
def token(meta, slot, part):
    obj={**meta,"slot":slot,"share":base64.urlsafe_b64encode(part).decode()}
    return "BTCZ303."+base64.urlsafe_b64encode(canonical(obj)).decode()
def verify(t,slot,m):
    m=m.get("backup",m)
    if len(t)>8192 or not t.startswith("BTCZ303.") or not hmac.compare_digest(sha(t.encode()),m["commitments"][slot]): raise ValueError()
    obj=json.loads(base64.b64decode(t[8:],altchars=b"-_",validate=True))
    if obj.pop("slot")!=slot: raise ValueError()
    part=base64.b64decode(obj.pop("share"),altchars=b"-_",validate=True)
    if obj!={k:v for k,v in m.items() if k!="commitments"} or not 32<=len(part)<=512: raise ValueError()
    return part
def cli(method,*args):
    r=subprocess.run([os.environ.get("BTCZ_CLI","/btcz-bin/bitcoinz-cli"),"-datadir="+str(D),method,*map(str,args)],stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,check=True,timeout=1800)
    s=r.stdout.decode().strip()
    try:
        from decimal import Decimal
        return json.loads(s,parse_float=Decimal)
    except ValueError:return s
def import_secret(key,height):
    # Use loopback cookie RPC so the reconstructed key never enters argv.
    cookie=(D/".cookie").read_bytes().strip()
    req=urllib.request.Request("http://127.0.0.1:1979/",data=canonical({"jsonrpc":"1.0","id":"recovery","method":"z_importkey","params":[key,"yes",height]}),headers={"Authorization":"Basic "+base64.b64encode(cookie).decode(),"Content-Type":"application/json"})
    with urllib.request.urlopen(req,timeout=7200) as f: result=json.load(f)
    if result.get("error"): raise ValueError()
    return result["result"]
def init():
    import pwd
    user=pwd.getpwnam(os.environ.get("SSH_KEYHOLDER_USER","keyholder"))
    R.mkdir(mode=0o700,exist_ok=True); os.chown(R,user.pw_uid,user.pw_gid)
    for slot in SLOTS:
        d=R/slot; d.mkdir(mode=0o700,exist_ok=True); os.chown(d,user.pw_uid,user.pw_gid)
def provision():
    if M.exists(): raise ValueError()
    meta={**plan(),"version":303,"threshold":3,"height":int(cli("getblockcount"))}
    z=cli("z_getnewaddress","sapling")
    if not isinstance(z,str) or not z.startswith("z"): raise ValueError()
    key=cli("z_exportkey",z)
    if not isinstance(key,str) or not 32<=len(key)<=512: raise ValueError()
    meta["zAddress"]=z
    tokens={s:token(meta,s,p) for s,p in zip(SLOTS,split(key.encode()))}
    for s,t in tokens.items():
        p=R/s/"offer"; atom(p,t.encode()); st=(R/s).stat(); os.chown(p,st.st_uid,st.st_gid)
    atom(M,canonical({**meta,"commitments":{s:sha(t.encode()) for s,t in tokens.items()}}),0o644)
def prepare_reusable():
    if M.exists(): raise ValueError()
    p=read(S/"plan.json"); stream=p["stream"]; binding=plan()
    if stream not in ("BP","ZF","MG"): raise ValueError()
    b=p.get("zwalletBackup")
    if b:
        b=validate_backup(b,stream,p["t3Source"]); kind="reuse"
        if p.get("zwalletMode") not in ("reuse","verify","return"): raise ValueError()
    else:
        if p.get("zwalletMode","reuse") not in ("reuse","new"): raise ValueError()
        meta={**binding,"version":306,"threshold":3,"height":int(cli("getblockcount")),"stream":stream}
        z=cli("z_getnewaddress","sapling")
        if not isinstance(z,str) or not re.fullmatch(r"z[A-Za-z0-9]{20,200}",z): raise ValueError()
        key=cli("z_exportkey",z)
        if not isinstance(key,str) or not 32<=len(key)<=512: raise ValueError()
        meta["zAddress"]=z
        tokens={s:token(meta,s,part) for s,part in zip(SLOTS,split(key.encode()))}
        for slot,t in tokens.items():
            path=R/slot/"offer"; atom(path,t.encode()); st=(R/slot).stat(); os.chown(path,st.st_uid,st.st_gid)
        b=validate_backup({**meta,"commitments":{slot:sha(t.encode()) for slot,t in tokens.items()}},stream,p["t3Source"])
        kind="new"
    m={**binding,"version":306,"threshold":3,"kind":kind,"zAddress":b["zAddress"],"height":b["height"],"commitments":b["commitments"],"backup":b}
    atom(M,canonical(m),0o644)
def confirmed(m,filename):
    try:
        for s in SLOTS:
            t=(R/s/filename).read_text()
            if filename=="recovery": verify(t,s,m)
            elif not hmac.compare_digest(t,m["commitments"][s]): return False
        return True
    except (OSError,ValueError,KeyError): return False
def slot_ready(slot):
    if slot not in SLOTS: return False
    m=manifest()
    try:
        if hmac.compare_digest((R/slot/"confirmed").read_text(),m["commitments"][slot]):
            return True
    except OSError: pass
    if m.get("kind")=="reuse":
        try:
            verify((R/slot/"recovery").read_text(),slot,m)
            return True
        except (OSError,ValueError,KeyError): pass
    return False
def unlock_reusable():
    if read(S/"plan.json").get("zwalletMode") in ("verify","return"): raise ValueError()
    m=manifest()
    if m.get("version")!=306: raise ValueError()
    if m["kind"]=="reuse":
        if not confirmed(m,"recovery"): raise ValueError()
        recover_key(keep_receipts=True)
    elif not confirmed(m,"confirmed"): raise ValueError()
    # Refuse a stale or funded previous Z wallet: never silently sweep funds
    # from an earlier session into a new plan.
    info=cli("getblockchaininfo")
    if info["blocks"]!=info["headers"] or info.get("initialblockdownload",False) or float(info.get("verificationprogress",0))<0.999 or int(cli("getconnectioncount"))<=0: raise ValueError()
    from decimal import Decimal
    if Decimal(str(cli("z_getbalance",m["zAddress"],0)))!=0 or Decimal(str(cli("z_getbalance",m["zAddress"],2)))!=0: raise ValueError()
    atom(S/"zwallet-public.json",canonical({"sessionId":m["session"],"backup":m["backup"]}),0o644)
    for slot in SLOTS:
        for name in ("offer","recovery"):
            (R/slot/name).unlink(missing_ok=True)
        # Confirmations are public commitments only.
        atom(R/slot/"confirmed",m["commitments"][slot].encode(),0o644)
    atom(GATE,m["planDigest"].encode(),0o444)
def verify_only():
    p=read(S/"plan.json")
    m=manifest()
    if p.get("zwalletMode")!="verify" or m.get("kind")!="reuse" or m.get("version")!=306:
        raise ValueError()
    if not confirmed(m,"recovery"): raise ValueError()
    recover_key()
    # No T1 gate and no transaction RPC, regardless of wallet balance.
    info=cli("getblockchaininfo")
    if info["blocks"]!=info["headers"] or info.get("initialblockdownload",False) or float(info.get("verificationprogress",0))<0.999 or int(cli("getconnectioncount"))<=0: raise ValueError()
    from decimal import Decimal
    balances=[Decimal(str(cli("z_getbalance",m["zAddress"],n))) for n in (0,2)]
    if any(not b.is_finite() or b<0 for b in balances): raise ValueError()
    atom(S/"zwallet-public.json",canonical({"sessionId":m["session"],"backup":m["backup"]}),0o644)
    # Preserve a funded/unconfirmed wallet. Never automatically return or purge funds.
    return 0 if all(b==0 for b in balances) else 3
# Separate spending path. No T1 keys, no coinbase UTXO selection, no retry
# of an uncertain broadcast. Journal is fsynced before the sole send RPC.
def return_only():
    from decimal import Decimal, ROUND_CEILING
    p=read(S/"plan.json")
    m=manifest()
    dest=p["t3Source"]; z=m["zAddress"]
    journal=S/"shamir-return-intent.json"
    proof=S/"shamir-return-result.json"
    if p.get("zwalletMode")!="return" or m.get("kind")!="reuse" or m.get("version")!=306:
        raise ValueError()
    if p.get("t3Return")!=dest or p.get("zwalletBackup",{}).get("destination")!=dest or p["transactionPolicy"].get("source")!=dest or p["feePolicy"].get("returnAllMinusFee") is not True or p["coinbasePlan"]["batches"]!=[]:
        raise ValueError()
    if any(os.path.lexists(x) for x in (journal,proof,S/"shamir-settled")):
        raise ValueError()
    if not confirmed(m,"recovery"): raise ValueError()
    recover_key()
    atom(S/"zwallet-public.json",canonical({"sessionId":m["session"],"backup":m["backup"]}),0o644)
    def synced():
        info=cli("getblockchaininfo")
        return info["blocks"]==info["headers"] and not info.get("initialblockdownload",False) and float(info.get("verificationprogress",0))>=0.999 and int(cli("getconnectioncount"))>0
    def money(v):
        d=Decimal(str(v))
        if not d.is_finite() or d<0 or d!=d.quantize(Decimal("0.00000001")): raise ValueError()
        return d
    def idle():
        ops=cli("z_getoperationstatus")
        return isinstance(ops,list) and all(isinstance(o,dict) and o.get("status") in ("success","failed","cancelled") for o in ops)
    def status(phase):
        subprocess.run(["/rescue/bin/write-status.sh",phase,"running"],check=False,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    status("shamir_return_waiting_balance")
    for _ in range(720):
        if synced() and idle():
            b0,b2=(money(cli("z_getbalance",z,n)) for n in (0,2))
            if b0==b2 and b2>0: break
        time.sleep(10)
    else: return 3
    policy=p["feePolicy"]
    rate=Decimal(str(policy["feeRateSatByte"]))
    cap=money(policy["maxFeeBtcz"])
    floor=money(policy.get("minAutoFeeBtcz",0))
    relay=money(policy.get("minRelayFeeBtczPerKb",0))
    if not rate.is_finite() or rate<1 or not 0<cap<=Decimal("0.001"): raise ValueError()
    unit=Decimal("0.00000001")
    fee=max(unit,floor,rate*2500*unit,relay*Decimal("2.5")).quantize(unit,rounding=ROUND_CEILING)
    if fee>cap or b2<=fee: raise ValueError()
    amount=b2-fee
    if not synced() or not idle() or any(money(cli("z_getbalance",z,n))!=b2 for n in (0,2)): raise ValueError()
    rec={"sessionId":m["session"],"planDigest":m["planDigest"],"destination":dest,"amount":format(amount,"f"),"fee":format(fee,"f")}
    # Exclusive lock prevents overlapping watchdog instances from sending twice.
    fd=os.open(journal,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
    with os.fdopen(fd,"wb") as f:
        f.write(canonical(rec)); f.flush(); os.fsync(f.fileno())
    fd=os.open(S,os.O_RDONLY)
    try: os.fsync(fd)
    finally: os.close(fd)
    status("shamir_return_sending")
    outputs='[{"address":'+json.dumps(dest)+',"amount":'+format(amount,"f")+'}]'
    op=cli("z_sendmany",z,outputs,2,format(fee,"f"))
    if not isinstance(op,str) or not re.fullmatch(r"opid-[a-fA-F0-9-]+",op): raise ValueError()
    rec["opid"]=op
    atom(journal,canonical(rec))
    for _ in range(720):
        ops=cli("z_getoperationstatus",json.dumps([op]))
        if not isinstance(ops,list) or len(ops)!=1 or ops[0].get("id")!=op: raise ValueError()
        state=ops[0].get("status")
        if state=="success": break
        if state not in ("queued","executing"): raise ValueError()
        time.sleep(10)
    else: raise ValueError()
    tx=ops[0]["result"]["txid"]
    if not isinstance(tx,str) or not re.fullmatch(r"[a-f0-9]{64}",tx): raise ValueError()
    rec["txid"]=tx
    atom(journal,canonical(rec))
    status("shamir_return_confirming")
    for _ in range(720):
        txinfo=cli("gettransaction",tx)
        conf=txinfo.get("confirmations",0)
        if type(conf) is not int or conf<0: raise ValueError()
        if conf>=2 and synced(): break
        time.sleep(10)
    else: raise ValueError()
    decoded=cli("decoderawtransaction",txinfo["hex"])
    if decoded.get("txid")!=tx: raise ValueError()
    positive=[o for o in decoded["vout"] if money(o["value"])>0]
    if len(positive)!=1 or money(positive[0]["value"])!=amount: raise ValueError()
    script=positive[0]["scriptPubKey"]
    if script.get("addresses",[script.get("address")])!=[dest]: raise ValueError()
    if not synced() or not idle() or any(money(cli("z_getbalance",z,n))!=0 for n in (0,2)): raise ValueError()
    rec.update(confirmations=conf,zeroBalance=True)
    atom(proof,canonical(rec),0o644)
    atom(S/"shamir-settled",canonical({"sessionId":m["session"],"txid":tx}))
    return 0

def prompt(slot,recovery=False):
    m=manifest()
    if not recovery:
        t=(R/slot/"offer").read_text(); verify(t,slot,m)
        print("\n  SHAMIR BACKUP 3/3 | "+slot.upper()+" | SAVE OFFLINE")
        print("  Temporary Z address: "+m["zAddress"])
        print("  Keep this fragment separately. Never share it in chat or email.")
        print("\n"+t+"\n",flush=True)
        print("  Public recovery manifest (save separately): "+base64.urlsafe_b64encode(canonical(m.get("backup",m))).decode(),flush=True)
        print("  Paste your saved fragment back to prove the copy is correct.",flush=True)
    else:
        print("\n  RECOVERY | Paste your original saved Shamir fragment. No T1 key.",flush=True)
    # caller has disabled echo. No getpass fallback or input logging.
    t=sys.stdin.readline(8194).strip()
    verify(t,slot,m)
    if recovery: atom(R/slot/"recovery",t.encode())
    else: atom(R/slot/"confirmed",sha(t.encode()).encode())
    print("  Fragment validated for "+slot.upper()+".",flush=True)
def gate_verified(m):
    try:
        st=GATE.lstat()
        return (stat.S_ISREG(st.st_mode) and st.st_uid==0 and
                stat.S_IMODE(st.st_mode)==0o444 and
                hmac.compare_digest(GATE.read_text(),m["planDigest"]))
    except (OSError,ValueError): return False
def pending_key(slot):
    try:
        st=(R/slot/"privkey").lstat()
        return stat.S_ISREG(st.st_mode) and stat.S_IMODE(st.st_mode)==0o600 and st.st_size>=21
    except OSError: return False
def ready():
    if read(S/"plan.json").get("zwalletMode","new") not in ("new","reuse"): return False
    if (S/"shutdown.requested").exists(): return False
    if pathlib.Path("/run/btcz-shamir-hold").exists() or pathlib.Path("/run/btcz-shamir-recovery").exists(): return False
    m=manifest()
    if m.get("version")!=306 or not gate_verified(m): return False
    return confirmed(m,"confirmed") and all(pending_key(s) for s in SLOTS)
def recover_key(keep_receipts=False):
    m=manifest()
    parts={i:verify((R/s/"recovery").read_text(),s,m) for i,s in enumerate(SLOTS,1)}
    key=combine(parts).decode()
    # Import then independently verify that the exact backed-up address is owned.
    result=import_secret(key,max(0,int(m["height"])-100))
    if isinstance(result,dict) and result.get("address")!=m["zAddress"]: raise ValueError()
    if cli("z_exportkey",m["zAddress"])!=key: raise ValueError()
    for s in SLOTS:
        if keep_receipts:
            atom(R/s/"confirmed",m["commitments"][s].encode(),0o644)
        (R/s/"recovery").unlink()
def dedicated_host():
    marker = pathlib.Path("/run/btcz-dedicated-rescue-host")
    try:
        st=marker.lstat()
        return stat.S_ISREG(st.st_mode) and st.st_uid==0 and not (st.st_mode & 0o222)
    except OSError: return False
def main():
    if not dedicated_host(): raise ValueError("dedicated host required")
    command=sys.argv[1]
    if command not in ("offer","submit","slot-ready") and os.geteuid()!=0: raise ValueError()
    if command=="init": init()
    elif command=="provision": provision()
    elif command=="prepare-reusable": prepare_reusable()
    elif command=="fragments-ready":
        m=manifest(); return 0 if confirmed(m,"recovery" if m.get("kind")=="reuse" else "confirmed") else 1
    elif command=="unlock-reusable": unlock_reusable()
    elif command=="verify-only": return verify_only()
    elif command=="return-only": return return_only()
    elif command=="offer": prompt(sys.argv[2])
    elif command=="submit": prompt(sys.argv[2],True)
    elif command=="slot-ready": return 0 if slot_ready(sys.argv[2]) else 1
    elif command=="ready": return 0 if ready() else 1
    elif command=="recover-key": recover_key()
    else: raise ValueError()
    return 0
if __name__=="__main__":
    try: sys.exit(main())
    except Exception:
        print("Shamir operation refused or unavailable.",file=sys.stderr)
        sys.exit(1)
