"""Local, single-channel room bridge API. No SSH session, wallet or public HTTP routes."""
import contextlib
import json
import os
import pathlib
import re
import socket
import socketserver
import sqlite3
import struct
import threading
import time

ROOMS = ("general", "BP", "ZF", "MG")
EPOCH = 1420070400000
MAX_REQUEST = 32768
def snowflake(value):
    return type(value) is int and 10**16 <= value < 2**64

# Test access remains restricted to explicitly approved user IDs.
def contact_allowed(cfg,req):
    actor=req.get("author")
    if not snowflake(actor) or req.get("room")!="general": return False
    scope=(cfg["guild"],cfg["rooms"]["general"])
    if scope!=(req.get("guild"),req.get("channel")): return False
    return actor in cfg["users"] and cfg.get("contact_role") in cfg["roles"] and req.get("role")==cfg["contact_role"]

def config(path):
    c = json.loads(path.read_text())
    if c.get("enabled") is not True:
        raise ValueError("disabled")
    if not re.fullmatch("[0-9a-f]{32}", c.get("generation", "")):
        raise ValueError("generation")
    if not snowflake(c.get("guild")) or set(c["rooms"]) != set(ROOMS):
        raise ValueError("rooms")
    if c.get("mode")!="single-channel" or any(not snowflake(v) for v in c["rooms"].values()) or len(set(c["rooms"].values())) != 1:
        raise ValueError("channels")
    if not isinstance(c.get("roles"),list) or any(not snowflake(v) or v==c["guild"] for v in c["roles"]):
        raise ValueError("roles")
    if c.get("contact_role") is not None and c["contact_role"] not in c["roles"]: raise ValueError("contact role")
    if not c["users"] or any(not snowflake(v) for v in c["users"]):
        raise ValueError("users")
    if type(c["since"]) is not int or not EPOCH < c["since"] <= int(time.time()*1000)+1000:
        raise ValueError("since")
    if "external_after" in c and (type(c["external_after"]) is not int or c["external_after"] < 0):
        raise ValueError("external cutoff")
    return c

def init(c):
    c.executescript("""
    CREATE TABLE IF NOT EXISTS discord_sync(
      generation TEXT,room TEXT,chat_cursor INTEGER NOT NULL,
      discord_cursor TEXT NOT NULL,pending INTEGER,pending_at INTEGER,
      PRIMARY KEY(generation,room));
    CREATE TABLE IF NOT EXISTS discord_imports(
      source TEXT PRIMARY KEY,message INTEGER UNIQUE NOT NULL);
    CREATE TABLE IF NOT EXISTS discord_read(message INTEGER, actor TEXT, seen INTEGER NOT NULL, PRIMARY KEY(message,actor));
    CREATE TABLE IF NOT EXISTS discord_delivery(message INTEGER PRIMARY KEY, accepted INTEGER NOT NULL);
    CREATE TABLE IF NOT EXISTS discord_replicas(generation TEXT,room TEXT,message INTEGER,discord_id TEXT,PRIMARY KEY(generation,discord_id));
    CREATE INDEX IF NOT EXISTS discord_replicas_message ON discord_replicas(generation,room,message);
    CREATE TABLE IF NOT EXISTS discord_native_sources(generation TEXT,source TEXT,message INTEGER,PRIMARY KEY(generation,source));
    """)
    
def route(c, cfg, req, holders, labels, chain_meta=None, delete_message=None, contact=None):
    if req.get("generation") != cfg["generation"]:
        raise ValueError("configuration changed")
    if req.get("op") == "status":
        return {"ok":True}
    room = req.get("room")
    if room not in ROOMS or req.get("channel") != cfg["rooms"][room] or req.get("guild") != cfg["guild"]:
        raise ValueError("room")
    g = cfg["generation"]
    c.execute("BEGIN IMMEDIATE")
    # Skip all pre-activation history even after a restart. Activation initializes these rows before enabling.
    row = c.execute("SELECT * FROM discord_sync WHERE generation=? AND room=?", (g,room)).fetchone()
    if not row:
        raise ValueError("activation not initialized")
    op = req.get("op")
    if op in ("contact_send","contact_status","contact_refund"):
        if contact is None or not contact_allowed(cfg,req): raise ValueError("contact access")
        return contact(c,cfg,req)
    if op == "state":
        return {"discord":int(row["discord_cursor"]),"chat":row["chat_cursor"]}
    if op == "pull":
        if row["pending"] is not None:
            mid = row["pending"]
        else:
            # Opt-in external imports only after upgrade; never forward private DMs.
            marks = ",".join("?" for _ in holders)
            m = c.execute(f"""SELECT m.id FROM messages m
              WHERE m.room=? AND m.id>? AND (m.user IN ({marks}) OR (m.user='system:funding' AND m.room='general') OR (m.user LIKE 'discord:%' AND EXISTS(SELECT 1 FROM discord_imports WHERE message=m.id)))
              AND m.body<>'' AND NOT EXISTS(SELECT 1 FROM attachments WHERE message=m.id)
              AND NOT EXISTS(SELECT 1 FROM discord_delivery WHERE message=m.id)
              AND (m.id>? OR (NOT EXISTS(SELECT 1 FROM bridge_imports WHERE message=m.id)
              AND NOT EXISTS(SELECT 1 FROM mail_imports WHERE message=m.id)))
              AND NOT EXISTS(SELECT 1 FROM bridge_imports WHERE message=m.id AND (source LIKE 'dm:%' OR auth LIKE 'dm-%'))
              ORDER BY m.id LIMIT 1""",(room,row["chat_cursor"],*holders,cfg.get("external_after",2**63-1))).fetchone()
            if not m:
                return {"message":None}
            mid = m["id"]
            c.execute("UPDATE discord_sync SET pending=?,pending_at=? WHERE generation=? AND room=?",
                      (mid,int(time.time()),g,room))
        m = c.execute("SELECT id,user,body FROM messages WHERE id=? AND room=?",(mid,room)).fetchone()
        if not m:
            if c.execute("SELECT 1 FROM removed_messages WHERE id=? AND room=?",(mid,room)).fetchone():
                return {"message":None,"deleted_pending":mid,"attempt":row["pending_at"]}
            c.execute("UPDATE discord_sync SET chat_cursor=?,pending=NULL,pending_at=NULL WHERE generation=? AND room=?",(mid,g,room))
            return {"message":None}
        origin="Discord" if m["user"].startswith("discord:") else "VPS"
        detail=""
        if m["user"]=="system:funding": origin="System"
        chain=c.execute("SELECT auth FROM bridge_imports WHERE message=?",(mid,)).fetchone()
        if chain:
            origin="Z-Text"
            if mid<=cfg.get("external_after",2**63-1): raise ValueError("external disabled")
            if chain_meta:
                meta=chain_meta(c,mid)
                count=meta.get("chainConfirmations")
                if meta.get("chainState")=="confirmed" and type(count) is int and count>0:
                    detail=f"{count} blockchain confirmations at relay"
                elif meta.get("chainState")=="mempool": detail="Mempool · 0 confirmations"
                elif meta.get("chainState")=="not-seen": detail="Not currently seen on chain"
                else: detail="Blockchain confirmations unavailable"
            detail=(detail+" · " if detail else "")+("Private reply reference" if chain["auth"]=="reply-code" else "Inbox associated; sender not independently verified")
        elif c.execute("SELECT 1 FROM mail_imports WHERE message=?",(mid,)).fetchone():
            origin="Email"; detail="Imported via private reply reference"
            if mid<=cfg.get("external_after",2**63-1): raise ValueError("external disabled")
        return {"message":{"id":mid,"author":"Keybridge" if m["user"]=="system:funding" else labels.get(m["user"],m["user"]),"body":m["body"],"origin":origin,"detail":detail},
                "retry":row["pending"] is not None,"attempt":row["pending_at"]}
    if op == "read":
        mid,actor=req.get("id"),req.get("author")
        if type(mid) is not int or not 0<mid<2**63 or not snowflake(actor) or actor not in cfg["users"]:
            raise ValueError("read")
        if not c.execute("SELECT 1 FROM messages m JOIN discord_delivery d ON d.message=m.id WHERE m.id=? AND m.room=?",(mid,room)).fetchone():
            raise ValueError("not delivered")
        c.execute("INSERT OR IGNORE INTO discord_read VALUES(?,?,?)",(mid,str(actor),int(time.time())))
        return {"ok":True,"id":mid}
    if op == "ack":
        if type(req.get("id")) is not int or req["id"] != row["pending"]:
            raise ValueError("ack")
        c.execute("UPDATE discord_sync SET chat_cursor=?,pending=NULL,pending_at=NULL WHERE generation=? AND room=?",(req["id"],g,room))
        did=req.get("discord_id")
        if did is not None:
            if not snowflake(did): raise ValueError("replica")
            c.execute("INSERT OR IGNORE INTO discord_replicas VALUES(?,?,?,?)",(g,room,req["id"],str(did)))
        if c.execute("SELECT 1 FROM messages WHERE id=? AND room=?",(req["id"],room)).fetchone():
            c.execute("INSERT OR IGNORE INTO discord_delivery(message,accepted) VALUES(?,?)",(req["id"],int(time.time())))
        return {"ok":True}
    if op == "replica_register":
        items=req.get("items")
        if not isinstance(items,list) or len(items)>200: raise ValueError("replicas")
        for item in items:
            r,mid,did=item
            if r not in ROOMS or type(mid) is not int or not 0<mid<2**63 or not snowflake(did):
                raise ValueError("replica")
            if c.execute("""SELECT 1 FROM removed_messages WHERE id=? AND room=?
                UNION SELECT 1 FROM messages m JOIN discord_delivery d ON m.id=d.message WHERE m.id=? AND m.room=?
                UNION SELECT 1 FROM discord_sync WHERE generation=? AND room=? AND pending=?""",(mid,r,mid,r,g,r,mid)).fetchone():
                c.execute("INSERT OR IGNORE INTO discord_replicas VALUES(?,?,?,?)",(g,r,mid,str(did)))
        return {"ok":True}
    if op == "delete_pull":
        return {"items":[dict(x) for x in c.execute("""SELECT r.room,r.message,r.discord_id FROM discord_replicas r
            JOIN removed_messages d ON d.id=r.message AND d.room=r.room WHERE r.generation=? ORDER BY r.message LIMIT 10""",(g,))]}
    if op == "delete_ack":
        mid,did=req.get("id"),req.get("discord_id")
        if type(mid) is not int or not snowflake(did): raise ValueError("delete ack")
        c.execute("""DELETE FROM discord_replicas WHERE generation=? AND room=? AND message=? AND discord_id=?
            AND EXISTS(SELECT 1 FROM removed_messages WHERE id=? AND room=?)""",(g,room,mid,str(did),mid,room))
        return {"ok":True}
    if op == "native_register":
        ids=req.get("ids")
        if not isinstance(ids,list) or len(ids)>200 or any(not snowflake(x) for x in ids): raise ValueError("sources")
        for did in ids:
            if (did >> 22)+EPOCH < cfg.get("since",0): continue
            m=c.execute("""SELECT m.id FROM discord_imports i JOIN messages m ON m.id=i.message
                WHERE i.source=? AND m.user LIKE 'discord:%'""",(str(did),)).fetchone()
            if m: c.execute("INSERT OR IGNORE INTO discord_native_sources VALUES(?,?,?)",(g,str(did),m["id"]))
        return {"ok":True}
    if op == "native_sources":
        # Bounded reconciliation of explicitly identified native messages, never slash interactions.
        after=req.get("after",0)
        if type(after) is not int or after<0: raise ValueError("cursor")
        return {"items":[dict(x) for x in c.execute("""SELECT n.source,n.message FROM discord_native_sources n JOIN messages m ON m.id=n.message
          WHERE n.generation=? AND n.message>? ORDER BY n.message LIMIT 5""",(g,after))]}
    if op == "native_delete":
        did=req.get("id")
        if not snowflake(did) or delete_message is None: raise ValueError("native delete")
        # An actual Discord deletion event proves the source ID is a message, not an interaction.
        # Reconciliation calls must instead have the explicit native-source mapping.
        if req.get("reconcile") and not c.execute("SELECT 1 FROM discord_native_sources WHERE generation=? AND source=?",(g,str(did))).fetchone():
            return {"ok":True,"deleted":False}
        if (did >> 22)+EPOCH < cfg.get("since",0): return {"ok":True,"deleted":False}
        m=c.execute("""SELECT m.id,m.room FROM discord_imports i JOIN messages m ON m.id=i.message
            WHERE i.source=? AND m.user LIKE 'discord:%'""",(str(did),)).fetchone()
        if not m or m["room"] not in ROOMS: return {"ok":True,"deleted":False}
        if c.execute("SELECT 1 FROM discord_replicas WHERE generation=? AND discord_id=?",(g,str(did))).fetchone():
            return {"ok":True,"deleted":False}
        delete_message(c,m["id"])
        c.execute("INSERT INTO operation_audit(actor,action,room,created) VALUES(?,?,?,?)",
                  ("discord-bridge","Discord source removed",m["room"],int(time.time())))
        return {"ok":True,"deleted":True}
    if op in ("reply","native"):
        mid = req.get("id")
        actor = req.get("author")
        body = req.get("body")
        name = req.get("name")
        if not snowflake(mid) or not snowflake(actor) or (op=="reply" and actor not in cfg["users"]) or not isinstance(body,str) or not 1<=len(body.strip())<=(4000 if op=="native" else 2000) or not isinstance(name,str):
            raise ValueError("author or text")
        # Discord interactions can complete out of order. Deduplicate by immutable ID, not a high-water cursor.
        source = str(mid)
        existing=c.execute("SELECT message FROM discord_imports WHERE source=?",(source,)).fetchone()
        if existing:
            return {"ok":True,"id":existing["message"],"duplicate":True}
        parent=None
        if op=="native":
            if (mid >> 22)+EPOCH < cfg.get("since",0):
                raise ValueError("old Discord message")
            parent=req.get("target")
            ds=req.get("target_source")
            if parent is not None and ds is not None: raise ValueError("ambiguous reply")
            if ds is not None:
                if not snowflake(ds): raise ValueError("reference")
                match=c.execute("SELECT m.id,m.room FROM discord_imports i JOIN messages m ON i.message=m.id JOIN discord_delivery d ON d.message=m.id WHERE i.source=?",(str(ds),)).fetchone()
                if match:
                    room,parent=match["room"],match["id"]
                    if room not in ROOMS or not c.execute("SELECT 1 FROM discord_sync WHERE generation=? AND room=?",(g,room)).fetchone():
                        raise ValueError("reference binding")
                elif req.get("require_target"): raise ValueError("unknown reference")
            if parent is not None:
                if type(parent) is not int or not 0<parent<2**63 or not c.execute("SELECT 1 FROM messages m JOIN discord_delivery d ON d.message=m.id WHERE m.id=? AND m.room=?",(parent,room)).fetchone():
                    raise ValueError("unconfirmed parent")
                c.execute("INSERT OR IGNORE INTO discord_read VALUES(?,?,?)",(parent,str(actor),int(time.time())))
        name = " ".join(name.split()).replace("[","").replace("]","")[:64] or str(actor)
        user = "discord:"+str(actor)
        new = c.execute("INSERT INTO messages(room,user,body,created,reply) VALUES(?,?,?,?,?)",
                        (room,user,"["+name+"] "+body.strip(),int(time.time()),parent)).lastrowid
        c.execute("INSERT INTO discord_imports VALUES(?,?)",(source,new))
        if op=="native":
            c.execute("INSERT INTO discord_native_sources VALUES(?,?,?)",(g,source,new))
            # Native text already exists in Discord, so do not echo it back.
            c.execute("INSERT INTO discord_delivery VALUES(?,?)",(new,int(time.time())))
        c.execute("INSERT INTO operation_audit(actor,action,room,created) VALUES(?,?,?,?)",
                  (user,"Discord native message imported" if op=="native" else "Discord slash reply imported",room,int(time.time())))
        return {"ok":True,"id":new,"room":room,"duplicate":False}
    raise ValueError("operation")

def start(db, data, holders, labels, chain_meta=None, delete_message=None, contact=None):
    directory = pathlib.Path(data)/"discord-link"
    if not directory.is_dir(): return
    with contextlib.closing(db()) as c: init(c)
    class Handler(socketserver.StreamRequestHandler):
        def handle(self):
            self.connection.settimeout(5)
            try:
                _,uid,_ = struct.unpack("3i",self.connection.getsockopt(socket.SOL_SOCKET,socket.SO_PEERCRED,12))
                if uid != 10001: return
                raw = self.rfile.readline(MAX_REQUEST+1)
                if not raw.endswith(b"\n") or len(raw)>MAX_REQUEST: raise ValueError("request")
                cfg = config(directory/"config.json")
                with contextlib.closing(db()) as c, c:
                    result = route(c,cfg,json.loads(raw),holders,labels(),chain_meta,delete_message,contact)
            except (ValueError,KeyError,TypeError,OSError,sqlite3.Error):
                result = {"error":"disabled, invalid request or unavailable"}
            self.wfile.write(json.dumps(result,ensure_ascii=True).encode()+b"\n")
    path = directory/"chat.sock"
    if path.exists(): path.unlink()
    server = socketserver.UnixStreamServer(str(path),Handler)
    os.chmod(path,0o666) # confined by 0750 parent, plus SO_PEERCRED
    threading.Thread(target=server.serve_forever,daemon=True).start()
