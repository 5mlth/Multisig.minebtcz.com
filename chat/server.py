import unicodedata, shutil, threading, http.server, os, pathlib, json, sqlite3, time, secrets, re, hashlib, urllib.parse
import ssl, smtplib, struct, zlib, html, imaplib, tempfile, contextlib
from email.parser import BytesParser
from email import policy as email_policy
from html.parser import HTMLParser
from email.message import EmailMessage
from identity import HOLDERS, ROOMS, fingerprint, roles
import bridge_store as bridge
import guest
import discord_api
ROOT=pathlib.Path(__file__).resolve().parent
DATA=pathlib.Path(os.getenv('CHAT_DATA',ROOT/'data'))
TICKETS=pathlib.Path(os.getenv('CHAT_TICKETS',ROOT/'tickets'))
KEYS=os.getenv('CHAT_KEYS','/keys')
CONFIG=os.getenv('CHAT_STREAM_CONFIG','/streams.env')
LABEL_CONFIG=pathlib.Path(os.getenv('CHAT_HOLDER_LABELS',str(pathlib.Path(CONFIG).with_name('holders.json'))))
ORIGIN=os.getenv('CHAT_ORIGIN','https://multisig.example.invalid').rstrip('/')
MAIL_DOMAIN=os.getenv('CHAT_MAIL_DOMAIN','').strip().lower()
COOKIE_SECURE=os.getenv('CHAT_LOCAL_TEST')!='1'
DATA.mkdir(exist_ok=True,parents=True); TICKETS.mkdir(exist_ok=True,parents=True)
BRIDGE_DIR=DATA/'bridge'; BRIDGE_DIR.mkdir(exist_ok=True,mode=0o700)
BRIDGE_DB=BRIDGE_DIR/'bridge.sqlite'
bridge.init(BRIDGE_DB)
ATTACHMENTS=DATA/'attachments'; ATTACHMENTS.mkdir(exist_ok=True,mode=0o700)
FILE_TTL=max(60,int(os.getenv('CHAT_FILE_TTL_SECONDS','604800')))
MIN_FREE=max(0,int(os.getenv('CHAT_MIN_FREE_BYTES','1073741824')))
MAX_STORAGE=max(1,int(os.getenv('CHAT_ATTACHMENT_QUOTA_BYTES','20000000000')))
upload_lock=threading.Lock()
PRESENCE_WINDOW=40
DM_LIMIT=15
DM_STORAGE=max(1,min(1000000000,int(os.getenv('CHAT_DM_QUOTA_BYTES','1000000000'))))
def dm_room(a,b):
    return 'dm-%d-%d'%tuple(sorted((HOLDERS[a],HOLDERS[b])))
def dm_rooms(user):
    return {dm_room(user,peer):peer for peer in HOLDERS if peer!=user}
def allowed_room(room,user):
    return isinstance(room,str) and (room in ROOMS or room in dm_rooms(user))
def dm_count(c):
    return c.execute("SELECT count(DISTINCT room) FROM messages WHERE room LIKE 'dm-%'").fetchone()[0]
def room_available(c,room):
    return room in ROOMS or c.execute('SELECT 1 FROM messages WHERE room=? LIMIT 1',(room,)).fetchone() or dm_count(c)<DM_LIMIT
def storage_scope(room):
    return ("m.room IN (?,?,?,?)",ROOMS) if room in ROOMS else ("m.room=?",(room,))
def quota(room):
    return MAX_STORAGE if room in ROOMS else DM_STORAGE

TRASH_TTL=30*86400
REQUEST_ROOMS=('inbox','spam','trash')+ROOMS
REQUEST_SALT=secrets.token_bytes(32)
MAIL_MAX_AGE=7*86400
MAIL_MAX_ATTEMPTS=6
EMERGENCY_PRESETS={
    'urgent':'Please contact the keyholder team as soon as possible.',
    'security':'An urgent security matter requires your attention. Please check the private chat.',
    'signing':'Your participation is requested for an urgent multisig discussion or signature review.',
    'availability':'Please confirm your availability and reconnect with the keyholder team.',
}


# Funding intake anti-abuse: local raster challenge, persistent bounded windows.
import base64, hmac, random, math, ipaddress
CAPTCHA_TTL=300
CAPTCHA_STYLE='/* Keybridge 037 – public funding captcha only */\n.request-page .captcha-image{margin:12px 0;max-width:320px;border-radius:10px;overflow:hidden}\n.request-page .captcha-image img{display:block;width:100%;height:auto}\n.request-page .captcha-image img[hidden]{display:none}\n.request-page .captcha-actions{display:flex;align-items:flex-end;gap:12px;flex-wrap:wrap}\n.request-page .captcha-actions label{flex:1 1 160px;max-width:260px}\n.request-page #captcha-answer{font-family:monospace;letter-spacing:.25em;font-size:1.15rem}\n.request-page #captcha-status{min-height:1.3em;color:var(--muted,#9eb0c5);font-size:.9rem}\n.request-page .funding-submit:disabled{opacity:.55;cursor:not-allowed}\n'
CAPTCHA_GLYPHS={
    'A':('01110','10001','10001','11111','10001','10001','10001'),
    'C':('01111','10000','10000','10000','10000','10000','01111'),
    'E':('11111','10000','10000','11110','10000','10000','11111'),
    'F':('11111','10000','10000','11110','10000','10000','10000'),
    'H':('10001','10001','10001','11111','10001','10001','10001'),
    'J':('00111','00010','00010','00010','10010','10010','01100'),
    'K':('10001','10010','10100','11000','10100','10010','10001'),
    'M':('10001','11011','10101','10101','10001','10001','10001'),
    'N':('10001','11001','10101','10011','10001','10001','10001'),
    'P':('11110','10001','10001','11110','10000','10000','10000'),
    'R':('11110','10001','10001','11110','10100','10010','10001'),
    'T':('11111','00100','00100','00100','00100','00100','00100'),
    'U':('10001','10001','10001','10001','10001','10001','01110'),
    'V':('10001','10001','10001','10001','10001','01010','00100'),
    'W':('10001','10001','10001','10101','10101','11011','10001'),
    'X':('10001','10001','01010','00100','01010','10001','10001'),
    'Y':('10001','10001','01010','00100','00100','00100','00100'),
    '3':('11110','00001','00001','01110','00001','00001','11110'),
    '4':('10010','10010','10010','11111','00010','00010','00010'),
    '6':('01110','10000','10000','11110','10001','10001','01110'),
    '7':('11111','00001','00010','00100','01000','01000','01000'),
    '9':('01110','10001','10001','01111','00001','00001','01110'),
}
CAPTCHA_ALPHABET=tuple(CAPTCHA_GLYPHS)
def funding_schema(c):
    c.executescript("""
    CREATE TABLE IF NOT EXISTS funding_guard_secret(id INTEGER PRIMARY KEY CHECK(id=1),key BLOB NOT NULL);
    CREATE TABLE IF NOT EXISTS funding_guard_events(kind TEXT NOT NULL,ip TEXT NOT NULL,created INTEGER NOT NULL);
    CREATE INDEX IF NOT EXISTS funding_guard_events_kind_time ON funding_guard_events(kind,created);
    CREATE INDEX IF NOT EXISTS funding_guard_events_ip_time ON funding_guard_events(kind,ip,created);
    CREATE TABLE IF NOT EXISTS funding_challenges(token TEXT PRIMARY KEY,ip TEXT NOT NULL,answer TEXT NOT NULL,expires INTEGER NOT NULL);
    CREATE INDEX IF NOT EXISTS funding_challenges_expires ON funding_challenges(expires);
    CREATE TABLE IF NOT EXISTS funding_duplicates(digest TEXT PRIMARY KEY,created INTEGER NOT NULL);
    """)
    c.execute('INSERT OR IGNORE INTO funding_guard_secret VALUES(1,?)',(secrets.token_bytes(32),))
    if c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='requests'").fetchone():
        # Backfill duplicate fingerprints for recent proposals from earlier releases.
        key=funding_key(c)
        for row in c.execute('SELECT stream,destination,description,created FROM requests WHERE created>?',(int(time.time())-7*86400,)):
            fp=funding_duplicate_key(key,row[0],{'destination':row[1],'description':row[2]})
            c.execute('INSERT OR IGNORE INTO funding_duplicates VALUES(?,?)',(fp,row[3]))
def funding_key(c):
    return bytes(c.execute('SELECT key FROM funding_guard_secret WHERE id=1').fetchone()[0])
def funding_hash(key,kind,value):
    return hmac.new(key,(kind+'\0'+value).encode(),hashlib.sha256).hexdigest()
def funding_docker_gateway():
    # Docker publishes this service on host loopback; the host's nginx proxy can
    # arrive at the container from its Docker gateway rather than 127.0.0.1.
    if not pathlib.Path('/.dockerenv').exists(): return None
    try:
        for entry in pathlib.Path('/proc/net/route').read_text().splitlines()[1:]:
            cols=entry.split()
            if len(cols)>=8 and cols[1]=='00000000' and int(cols[3],16)&2:
                return ipaddress.IPv4Address(struct.pack('<I',int(cols[2],16)))
    except (OSError,ValueError): pass
    return None
FUNDING_DOCKER_GATEWAY=funding_docker_gateway()
def funding_ip(handler,key):
    # Only host loopback or the Docker gateway is trusted to overwrite X-Real-IP.
    # The compose listener must remain bound to host loopback.
    remote=ipaddress.ip_address(handler.client_address[0])
    ip=remote
    if remote.is_loopback or remote==FUNDING_DOCKER_GATEWAY:
        try: ip=ipaddress.ip_address(handler.headers.get('X-Real-IP',''))
        except ValueError: pass
    if isinstance(ip,ipaddress.IPv6Address) and ip.ipv4_mapped:ip=ip.ipv4_mapped
    # Group rotating IPv6 addresses within the same /64.
    val=str(ipaddress.ip_network(str(ip)+'/64',strict=False)) if ip.version==6 else str(ip)
    return funding_hash(key,'ip',val)
def funding_prune(c,stamp):
    c.execute('DELETE FROM funding_challenges WHERE expires<=?',(stamp,))
    c.execute('DELETE FROM funding_guard_events WHERE created<=?',(stamp-86400,))
    c.execute('DELETE FROM funding_duplicates WHERE created<=?',(stamp-7*86400,))
def funding_count(c,kind,stamp,window,ip=None):
    if ip is None:return c.execute('SELECT count(*) FROM funding_guard_events WHERE kind=? AND created>?',(kind,stamp-window)).fetchone()[0]
    return c.execute('SELECT count(*) FROM funding_guard_events WHERE kind=? AND ip=? AND created>?',(kind,ip,stamp-window)).fetchone()[0]
def funding_event(c,kind,ip,stamp):
    c.execute('INSERT INTO funding_guard_events VALUES(?,?,?)',(kind,ip,stamp))
def funding_png(chars,selected):
    # Render PNG pixels on the server. No SVG text, answer, or target list in the client payload.
    w,h=320,164
    rng=random.Random(secrets.randbits(128))
    bg=(239,244,248); pixels=bytearray(bg*(w*h))
    def put(x,y,col):
        if 0<=x<w and 0<=y<h:
            p=(y*w+x)*3;pixels[p:p+3]=bytes(col)
    def disk(x,y,r,col):
        for dy in range(-r,r+1):
            for dx in range(-r,r+1):
                if dx*dx+dy*dy<=r*r:put(x+dx,y+dy,col)
    def line(x,y,xx,yy,col,r=1):
        n=max(abs(xx-x),abs(yy-y),1)
        for j in range(n+1):disk(round(x+(xx-x)*j/n),round(y+(yy-y)*j/n),r,col)
    for i in range(8):
        x0=8+(i%4)*78;y0=4+(i//4)*79
        for y in range(y0,y0+72):
            for x in range(x0,x0+70):
                shade=rng.randint(-8,6);put(x,y,tuple(max(0,min(255,z+shade)) for z in (224,233,240)))
        angle=rng.uniform(-.18,.18);co=math.cos(angle);si=math.sin(angle)
        glyph=CAPTCHA_GLYPHS[chars[i]]
        cx=x0+35+rng.randint(-4,4);cy=y0+29+rng.randint(-2,2)
        col=rng.choice([(20,40,65),(33,53,76),(35,52,72)])
        for gy,row in enumerate(glyph):
            for gx,bit in enumerate(row):
                if bit=='1':
                    for dy in range(6):
                        for dx in range(6):
                            xx=(gx-2.5)*6+dx;yy=(gy-3.5)*6+dy
                            put(round(cx+co*xx-si*yy+1.7*math.sin(yy/8+i)),round(cy+si*xx+co*yy),col)
        # Light interference over glyphs, kept away from the marker.
        for j in range(2):
            line(x0+3,y0+rng.randint(12,45),x0+66,y0+rng.randint(12,45),(150,174,192),0)
        for j in range(40):
            put(x0+rng.randrange(3,67),y0+rng.randrange(4,53),rng.choice([(120,151,172),(255,255,255)]))
        cx=x0+35;cy=y0+60
        if i in selected:
            for yy in range(-7,8):
                for xx in range(-7,8):
                    if abs(xx)+abs(yy)<=7:put(cx+xx,cy+yy,(148,87,8))
        else:
            disk(cx,cy,6,(94,111,128));disk(cx,cy,3,(224,233,240))
    def chunk(typ,data):
        return struct.pack('!I',len(data))+typ+data+struct.pack('!I',zlib.crc32(typ+data)&0xffffffff)
    raw=b''.join(b'\x00'+pixels[y*w*3:(y+1)*w*3] for y in range(h))
    return b'\x89PNG\r\n\x1a\n'+chunk(b'IHDR',struct.pack('!2I5B',w,h,8,2,0,0,0))+chunk(b'IDAT',zlib.compress(raw,6))+chunk(b'IEND',b'')
def funding_create(c,ip,stamp,key):
    funding_prune(c,stamp)
    if funding_count(c,'challenge',stamp,600,ip)>=12 or funding_count(c,'challenge',stamp,600)>=300 or funding_count(c,'challenge',stamp,86400)>=3000:
        return None
    funding_event(c,'challenge',ip,stamp)
    n=min(7,5+funding_count(c,'failure',stamp,600,ip)//2)
    chars=[secrets.choice(CAPTCHA_ALPHABET) for _ in range(8)]
    rng=random.SystemRandom();selected=sorted(rng.sample(range(8),n))
    answer=''.join(chars[i] for i in selected)
    token=secrets.token_hex(24)
    c.execute('INSERT INTO funding_challenges VALUES(?,?,?,?)',(token,ip,funding_hash(key,'answer',token+answer),stamp+CAPTCHA_TTL))
    return token,chars,selected
def funding_validate(c,ip,stamp,key,d):
    funding_prune(c,stamp)
    if funding_count(c,'attempt',stamp,600,ip)>=8 or funding_count(c,'attempt',stamp,600)>=180 or funding_count(c,'attempt',stamp,86400)>=2000:
        return 429,'Too many verification attempts. Wait 10 minutes.'
    funding_event(c,'attempt',ip,stamp)
    token=d.get('captcha_token'); answer=d.get('captcha_answer')
    row=None
    if isinstance(token,str) and re.fullmatch('[a-f0-9]{48}',token):
        row=c.execute('SELECT * FROM funding_challenges WHERE token=? AND ip=?',(token,ip)).fetchone()
        if row:c.execute('DELETE FROM funding_challenges WHERE token=?',(token,))
    if not row or not isinstance(answer,str) or not re.fullmatch('[A-Za-z0-9]{5,7}',answer.strip()) or not hmac.compare_digest(row['answer'],funding_hash(key,'answer',token+answer.strip().upper())):
        funding_event(c,'failure',ip,stamp)
        return 400,'Incorrect or expired verification. Please solve a new challenge.'
    return 200,''
def funding_duplicate_key(key,stream,values):
    # Exact duplicate descriptions, insensitive to case, Unicode composition and punctuation.
    normalized=''.join(ch for ch in unicodedata.normalize('NFKC',values['description']).casefold() if ch.isalnum())
    if not normalized:normalized=unicodedata.normalize('NFKC',values['description']).strip().casefold()
    return funding_hash(key,'proposal',stream+'\0'+values['destination'].strip()+'\0'+normalized)


def db():
    c=sqlite3.connect(DATA/'chat.sqlite',timeout=10)
    c.row_factory=sqlite3.Row
    return c
with db() as c:
    funding_schema(c)
    c.executescript('''PRAGMA journal_mode=WAL;
    CREATE TABLE IF NOT EXISTS sessions(token TEXT PRIMARY KEY,user TEXT NOT NULL,fp TEXT NOT NULL,expires INTEGER NOT NULL);
    CREATE TABLE IF NOT EXISTS presence_starts(user TEXT PRIMARY KEY,since INTEGER NOT NULL);
    CREATE TABLE IF NOT EXISTS requests(id TEXT PRIMARY KEY,stream TEXT NOT NULL,room TEXT NOT NULL,name TEXT NOT NULL,contact TEXT NOT NULL,title TEXT NOT NULL,amount TEXT NOT NULL,destination TEXT NOT NULL,description TEXT NOT NULL,created INTEGER NOT NULL,updated INTEGER NOT NULL,ip_hash TEXT NOT NULL);
    CREATE INDEX IF NOT EXISTS request_room ON requests(room,updated);
    CREATE INDEX IF NOT EXISTS request_created ON requests(created);
    CREATE TABLE IF NOT EXISTS request_votes(request TEXT NOT NULL,user TEXT NOT NULL,vote TEXT NOT NULL,updated INTEGER NOT NULL,PRIMARY KEY(request,user));
    CREATE TABLE IF NOT EXISTS request_moves(id INTEGER PRIMARY KEY AUTOINCREMENT,request TEXT NOT NULL,user TEXT NOT NULL,old_room TEXT NOT NULL,new_room TEXT NOT NULL,created INTEGER NOT NULL);
    CREATE TABLE IF NOT EXISTS emergency_contacts(user TEXT PRIMARY KEY,email TEXT NOT NULL,fp TEXT NOT NULL,notify INTEGER NOT NULL,updated INTEGER NOT NULL);
    CREATE TABLE IF NOT EXISTS contact_challenges(user TEXT PRIMARY KEY,email TEXT NOT NULL,fp TEXT NOT NULL,salt TEXT NOT NULL,digest TEXT NOT NULL,expires INTEGER NOT NULL,attempts INTEGER NOT NULL);
    CREATE TABLE IF NOT EXISTS contact_code_sends(user TEXT NOT NULL,created INTEGER NOT NULL);
    CREATE TABLE IF NOT EXISTS mail_authorizations(request TEXT PRIMARY KEY,user TEXT NOT NULL,created INTEGER NOT NULL);
    CREATE TABLE IF NOT EXISTS mail_outbox(request TEXT NOT NULL,user TEXT NOT NULL,status TEXT NOT NULL,attempts INTEGER NOT NULL,next_try INTEGER NOT NULL,updated INTEGER NOT NULL,PRIMARY KEY(request,user));
    CREATE INDEX IF NOT EXISTS mail_pending ON mail_outbox(status,next_try);
    CREATE TABLE IF NOT EXISTS emergency_outbox(id TEXT PRIMARY KEY,sender TEXT NOT NULL,recipient TEXT NOT NULL,created INTEGER NOT NULL,status TEXT NOT NULL,attempts INTEGER NOT NULL,next_try INTEGER NOT NULL,updated INTEGER NOT NULL);
    CREATE INDEX IF NOT EXISTS emergency_pending ON emergency_outbox(status,next_try);
    CREATE TABLE IF NOT EXISTS discord_contact_jobs(ref TEXT PRIMARY KEY,scope TEXT NOT NULL,sender TEXT NOT NULL,method TEXT NOT NULL,created INTEGER NOT NULL);
    CREATE INDEX IF NOT EXISTS discord_contact_recent ON discord_contact_jobs(method,created);
    CREATE TABLE IF NOT EXISTS profiles(user TEXT PRIMARY KEY,display TEXT NOT NULL,normalized TEXT NOT NULL UNIQUE);
    CREATE TABLE IF NOT EXISTS presence(user TEXT PRIMARY KEY,seen INTEGER NOT NULL);
    CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY AUTOINCREMENT,room TEXT NOT NULL,user TEXT NOT NULL,body TEXT NOT NULL,created INTEGER NOT NULL,reply INTEGER);
    CREATE INDEX IF NOT EXISTS msg_room ON messages(room,id);
    CREATE TABLE IF NOT EXISTS reactions(message INTEGER,user TEXT,emoji TEXT,PRIMARY KEY(message,user,emoji));
    CREATE TABLE IF NOT EXISTS attachments(message INTEGER PRIMARY KEY,blob TEXT UNIQUE NOT NULL,name TEXT NOT NULL,size INTEGER NOT NULL,expires INTEGER NOT NULL);
    CREATE INDEX IF NOT EXISTS attachments_expiry ON attachments(expires);
    CREATE TABLE IF NOT EXISTS pins(message INTEGER PRIMARY KEY,user TEXT NOT NULL,created INTEGER NOT NULL);
    CREATE TABLE IF NOT EXISTS removed_messages(id INTEGER PRIMARY KEY,room TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS reads(user TEXT,room TEXT,last INTEGER,PRIMARY KEY(user,room));
    CREATE TABLE IF NOT EXISTS message_receipts(message INTEGER NOT NULL,user TEXT NOT NULL,revision INTEGER NOT NULL,received INTEGER NOT NULL,seen INTEGER,PRIMARY KEY(message,user));
    CREATE TABLE IF NOT EXISTS discord_delivery(message INTEGER PRIMARY KEY,accepted INTEGER NOT NULL);
    CREATE TABLE IF NOT EXISTS discord_imports(source TEXT PRIMARY KEY,message INTEGER UNIQUE NOT NULL);
    CREATE TABLE IF NOT EXISTS public_requests(request TEXT PRIMARY KEY,token TEXT NOT NULL UNIQUE,title TEXT NOT NULL,summary TEXT NOT NULL,published INTEGER NOT NULL);
    CREATE TABLE IF NOT EXISTS bridge_imports(source TEXT PRIMARY KEY,message INTEGER UNIQUE,txid TEXT NOT NULL,auth TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS mail_reply_tokens(token_hash TEXT PRIMARY KEY,ref TEXT NOT NULL,user TEXT NOT NULL,fp TEXT NOT NULL,email_hash TEXT NOT NULL,expires INTEGER NOT NULL);
    CREATE TABLE IF NOT EXISTS mail_imports(ref TEXT PRIMARY KEY,message INTEGER UNIQUE NOT NULL,created INTEGER NOT NULL);
    CREATE TABLE IF NOT EXISTS mail_reply_cursor(mailbox TEXT PRIMARY KEY,validity INTEGER NOT NULL,last_uid INTEGER NOT NULL);
    CREATE TABLE IF NOT EXISTS bridge_email_jobs(id TEXT PRIMARY KEY,status TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS operation_audit(id INTEGER PRIMARY KEY AUTOINCREMENT,actor TEXT NOT NULL,action TEXT NOT NULL,room TEXT NOT NULL,created INTEGER NOT NULL);
    CREATE TABLE IF NOT EXISTS avatars(user TEXT PRIMARY KEY,choice TEXT NOT NULL,image BLOB);
    ''')
    guest.init(c)
    c.executescript("""
    CREATE TABLE IF NOT EXISTS chat_alerts(id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL, target TEXT, actor TEXT, room TEXT NOT NULL, message INTEGER, request TEXT, detail TEXT NOT NULL, created INTEGER NOT NULL);
    CREATE INDEX IF NOT EXISTS chat_alert_target ON chat_alerts(target,id);
    CREATE UNIQUE INDEX IF NOT EXISTS chat_alert_mention_once ON chat_alerts(target,message) WHERE kind='mention';
    CREATE TRIGGER IF NOT EXISTS alert_request_new AFTER INSERT ON requests BEGIN
      INSERT INTO chat_alerts(kind,room,request,detail,created) VALUES('request',NEW.room,NEW.id,'New funding request',strftime('%s','now'));
    END;
    CREATE TRIGGER IF NOT EXISTS alert_request_move AFTER INSERT ON request_moves BEGIN
      INSERT INTO chat_alerts(kind,actor,room,request,detail,created) VALUES('request',NEW.user,NEW.new_room,NEW.request,'Request moved: '||NEW.old_room||' → '||NEW.new_room,strftime('%s','now'));
    END;
    CREATE TRIGGER IF NOT EXISTS alert_vote_insert AFTER INSERT ON request_votes BEGIN
      INSERT INTO chat_alerts(kind,actor,room,request,detail,created) SELECT 'request',NEW.user,room,NEW.request,'Vote: '||NEW.vote,strftime('%s','now') FROM requests WHERE id=NEW.request;
    END;
    CREATE TRIGGER IF NOT EXISTS alert_vote_update AFTER UPDATE ON request_votes WHEN OLD.vote<>NEW.vote BEGIN
      INSERT INTO chat_alerts(kind,actor,room,request,detail,created) SELECT 'request',NEW.user,room,NEW.request,'Vote changed: '||NEW.vote,strftime('%s','now') FROM requests WHERE id=NEW.request;
    END;
    CREATE TRIGGER IF NOT EXISTS alert_publish AFTER INSERT ON public_requests BEGIN
      INSERT INTO chat_alerts(kind,room,request,detail,created) SELECT 'request',room,NEW.request,'Public approval published',strftime('%s','now') FROM requests WHERE id=NEW.request;
    END;
    CREATE TRIGGER IF NOT EXISTS alert_publish_update AFTER UPDATE ON public_requests WHEN OLD.title<>NEW.title OR OLD.summary<>NEW.summary BEGIN
      INSERT INTO chat_alerts(kind,room,request,detail,created) SELECT 'request',room,NEW.request,'Public approval updated',strftime('%s','now') FROM requests WHERE id=NEW.request;
    END;
    CREATE TRIGGER IF NOT EXISTS alert_unpublish AFTER DELETE ON public_requests BEGIN
      INSERT INTO chat_alerts(kind,room,request,detail,created) SELECT 'request',room,OLD.request,'Public approval removed',strftime('%s','now') FROM requests WHERE id=OLD.request;
    END;
    CREATE TRIGGER IF NOT EXISTS alert_notice AFTER INSERT ON mail_authorizations BEGIN
      INSERT INTO chat_alerts(kind,actor,room,request,detail,created) SELECT 'request',NEW.user,room,NEW.request,'Request email authorized',strftime('%s','now') FROM requests WHERE id=NEW.request;
    END;
    CREATE TRIGGER IF NOT EXISTS alert_mail_status AFTER UPDATE ON mail_outbox WHEN OLD.status<>NEW.status AND NEW.status IN ('sent','failed') BEGIN
      INSERT INTO chat_alerts(kind,room,request,detail,created) SELECT 'request',room,NEW.request,'Request email: '||NEW.status,strftime('%s','now') FROM requests WHERE id=NEW.request;
    END;
    CREATE TRIGGER IF NOT EXISTS alert_request_delete AFTER DELETE ON requests BEGIN
      INSERT INTO chat_alerts(kind,room,request,detail,created) VALUES('request','trash',OLD.id,'Request permanently deleted',strftime('%s','now'));
    END;
    """)
    if 'revision' not in {r['name'] for r in c.execute('PRAGMA table_info(messages)')}:
        c.execute('ALTER TABLE messages ADD COLUMN revision INTEGER NOT NULL DEFAULT 0')
    if 'edited' not in {r['name'] for r in c.execute('PRAGMA table_info(messages)')}:
        c.execute('ALTER TABLE messages ADD COLUMN edited INTEGER')
    c.execute('CREATE INDEX IF NOT EXISTS msg_edited ON messages(room,id) WHERE edited IS NOT NULL')
    if 'verified' not in {r['name'] for r in c.execute('PRAGMA table_info(emergency_contacts)')}:
        c.execute('ALTER TABLE emergency_contacts ADD COLUMN verified INTEGER NOT NULL DEFAULT 0')
    if 'message' not in {r['name'] for r in c.execute('PRAGMA table_info(emergency_outbox)')}:
        c.execute("ALTER TABLE emergency_outbox ADD COLUMN message TEXT NOT NULL DEFAULT 'Please contact the keyholder team as soon as possible.'")
    # Initialize relay tables before any janitor or deletion, even if Discord is paused.
    discord_api.init(c)
def valid_email(raw):
    if not isinstance(raw,str) or len(raw)>254 or not raw.isascii(): return False
    if not re.fullmatch(r"[A-Za-z0-9._+%\-]+@[A-Za-z0-9.\-]+",raw): return False
    local,domain=raw.rsplit('@',1)
    if len(local)>64 or local.startswith('.') or local.endswith('.') or '..' in local: return False
    labels=domain.split('.')
    return len(labels)>=2 and all(re.fullmatch(r'[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?',x) for x in labels)
def smtp_config():
    host=os.getenv('CHAT_SMTP_HOST','').strip()
    mode=os.getenv('CHAT_SMTP_MODE','starttls').lower()
    sender=os.getenv('CHAT_SMTP_FROM','')
    username=os.getenv('CHAT_SMTP_USER','')
    password=os.getenv('CHAT_SMTP_PASSWORD','')
    try: port=int(os.getenv('CHAT_SMTP_PORT','587'))
    except ValueError: return None
    if not host or mode not in ('starttls','ssl') or not 1<=port<=65535 or not valid_email(sender) or sender.rsplit('@',1)[1].lower()!=MAIL_DOMAIN or bool(username)!=bool(password): return None
    return host,port,mode,sender,username,password
def contact_status(row,user):
    if not row:return 'missing'
    if fingerprint(KEYS,user)!=row['fp']:return 'reconfirm'
    return 'current' if row['verified'] else 'unverified'
def notice_status(c,rid):
    authorization=c.execute('SELECT user,created FROM mail_authorizations WHERE request=?',(rid,)).fetchone()
    if not authorization:return None
    recipients=[dict(r) for r in c.execute('SELECT user,status,attempts,updated FROM mail_outbox WHERE request=? ORDER BY user',(rid,))]
    return {'authorizedBy':authorization['user'],'authorizedAt':authorization['created'],'recipients':recipients}
def send_notice(config,recipient,stream,rid,user):
    host,port,mode,sender,username,password=config
    msg=EmailMessage()
    msg['From']='BitcoinZ Multisig <'+sender+'>'
    msg['To']=recipient
    msg['Subject']='BTCZ '+stream+' funding request #'+rid
    msg['Message-ID']='<'+rid+'.k'+str(HOLDERS[user])+'@'+MAIL_DOMAIN+'>'
    msg.set_content('A keyholder has authorized an email notice for a funding request.\n\nStream: '+stream+'\nReference: '+rid+'\n\nReview the request in the private Keyholder Chat: '+ORIGIN+'/chat/\nAuthenticate via the SSH Keyholder Hub, option 9.\n\nThis notification is not a transaction approval or signature. Never share private keys or Shamir fragments by email.')
    deliver_mail(config,msg,recipient)
def send_contact_code(config,address,code):
    msg=EmailMessage()
    msg['From']='BitcoinZ Multisig <'+config[3]+'>'
    msg['To']=address
    msg['Subject']='BTCZ emergency contact verification'
    msg.set_content('Your emergency contact verification code: '+code+'\n\nEnter this code in Contacts in your authenticated Keyholder Chat. It expires in 10 minutes. Do not share this code with anyone. If you did not request it, ignore this message.')
    deliver_mail(config,msg,address)
# Incoming emergency email replies, isolated from the wallet and mail sender.
REPLY_TTL=7*86400
REPLY_MAX_BYTES=256*1024
REPLY_PATTERN=re.compile(r'<btcz\.reply\.([0-9a-f]{64})@'+re.escape(MAIL_DOMAIN)+r'>',re.I)
MAIL_ADDRESS_PATTERN=re.compile(r'[A-Za-z0-9._+%\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}',re.I)
reply_health=0
reply_error=False

def mail_reply_config():
    host=os.getenv('CHAT_IMAP_HOST','').strip()
    user=os.getenv('CHAT_IMAP_USER','')
    password=os.getenv('CHAT_IMAP_PASSWORD','')
    mailbox=os.getenv('CHAT_IMAP_MAILBOX','INBOX')
    smtp=smtp_config()
    address=os.getenv('CHAT_IMAP_REPLY_TO','').strip() or (smtp[3] if smtp else '')
    try: port=int(os.getenv('CHAT_IMAP_PORT','993'))
    except ValueError:return None
    if not host or not user or not password or not smtp or not valid_email(address) or not 1<=port<=65535 or not re.fullmatch(r'[A-Za-z0-9._ /-]{1,100}',mailbox):return None
    return host,port,user,password,mailbox,address

def reply_status():
    if not mail_reply_config():return 'not-configured'
    return 'error' if reply_error else 'online' if now()-reply_health<120 else 'connecting'

def reply_hash(value):
    return hashlib.sha256(value.encode('utf-8')).hexdigest()

def issue_mail_reply(ref,recipient,address):
    config=mail_reply_config()
    if not config:return None
    with db() as c:
        c.execute('BEGIN IMMEDIATE')
        row=c.execute('SELECT * FROM emergency_contacts WHERE user=?',(recipient,)).fetchone()
        if contact_status(row,recipient)!='current' or row['email'].casefold()!=address.casefold():return None
        token=secrets.token_hex(32)
        c.execute('DELETE FROM mail_reply_tokens WHERE expires<?',(now(),))
        c.execute('INSERT INTO mail_reply_tokens VALUES(?,?,?,?,?,?)',(reply_hash(token),ref,recipient,row['fp'],reply_hash(address.casefold()),now()+REPLY_TTL))
    return '<btcz.reply.'+token+'@'+MAIL_DOMAIN+'>',config[5]

class ReplyHTML(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True);self.parts=[];self.cut=False;self.skip=0
    def handle_starttag(self,tag,attrs):
        a=dict(attrs);marker=(a.get('class') or '')+' '+(a.get('id') or '')
        if tag=='blockquote' or re.search(r'gmail_quote|gmail_attr|divRplyFwdMsg|replyForward|moz-cite-prefix|yahoo_quoted|protonmail_quote|AppleMailSignature|gmail_signature',marker,re.I):
            self.cut=True
        if tag in ('script','style','head'):self.skip+=1
        if tag in ('br','p','div','li','tr') and not self.skip and not self.cut:self.parts.append('\n')
    def handle_endtag(self,tag):
        if tag in ('script','style','head') and self.skip:self.skip-=1
        if tag in ('p','div','li','tr') and not self.skip and not self.cut:self.parts.append('\n')
    def handle_data(self,data):
        if not self.skip and not self.cut:self.parts.append(data)

def plain_reply(msg):
    # Prefer plain text; HTML-only replies may be converted to text, never rendered as HTML.
    part=msg.get_body(preferencelist=('plain','html'))
    if part is None or part.get_content_disposition()=='attachment':return '' 
    try: raw=part.get_content()
    except (LookupError,UnicodeError,ValueError):return ''
    if not isinstance(raw,str):return ''
    if part.get_content_type()=='text/html':
        parser=ReplyHTML();parser.feed(raw);parser.close();raw=''.join(parser.parts)
    lines=[]
    for line in raw.replace('\r\n','\n').replace('\r','\n').split('\n'):
        t=line.strip()
        if t.startswith('>') or t=='--' or re.match(r'^(?:On .{1,300}wrote:|Le .{1,300}a écrit\s*:|[-_]{3,}|From\s*:|De\s*:|Sent\s*:|Envoyé\s*:|BTCZ-REPLY-BOUNDARY|Reply directly to this email)',t,re.I):break
        if re.match(r'^(?:Sent from my|Envoyé de mon|Envoyé depuis mon)',t,re.I):break
        lines.append(line)
    body='\n'.join(lines).strip()
    # Strip address strings and reply credentials even if a mail client includes them.
    body=REPLY_PATTERN.sub('[private reference]',body)
    body=re.sub(r'btcz\.reply\.[0-9a-f]{64}', '[private reference]',body,flags=re.I)
    body=re.sub(r'(?i)\bBTCZ-REPLY\s+[0-9a-f]{32,64}\b','[private reference]',body)
    body=MAIL_ADDRESS_PATTERN.sub('[private email]',body)
    body=''.join(ch for ch in body if ch in '\n\t' or not unicodedata.category(ch).startswith('C')).strip()
    return body[:5000].strip()

def import_mail_reply(raw):
    if not isinstance(raw,bytes) or len(raw)>REPLY_MAX_BYTES:return False
    try:
        msg=BytesParser(policy=email_policy.default).parsebytes(raw)
        if msg.defects or len(msg.get_all('From',[]))!=1 or len(msg.get_all('In-Reply-To',[]))!=1:return False
        if str(msg.get('Auto-Submitted','no')).strip().lower()!='no' or msg.get('List-Id') or msg.get('Precedence','').lower() in ('bulk','list','junk'):return False
        if msg.get_content_type() in ('multipart/report','message/delivery-status','message/disposition-notification'):return False
        sender=msg['From']
        if sender.defects or len(sender.addresses)!=1:return False
        address=sender.addresses[0].addr_spec
        if not valid_email(address):return False
        match=REPLY_PATTERN.fullmatch(str(msg['In-Reply-To']).strip())
        if not match:return False
        body=plain_reply(msg)
        if not body:return False
        digest=reply_hash(match.group(1).lower())
    except (ValueError,TypeError,AttributeError,LookupError,UnicodeError,AssertionError):return False
    with db() as c:
        c.execute('BEGIN IMMEDIATE')
        token=c.execute('SELECT * FROM mail_reply_tokens WHERE token_hash=? AND expires>=?',(digest,now())).fetchone()
        if not token or token['user'] not in HOLDERS or token['email_hash']!=reply_hash(address.casefold()):return False
        contact=c.execute('SELECT * FROM emergency_contacts WHERE user=?',(token['user'],)).fetchone()
        if contact_status(contact,token['user'])!='current' or contact['fp']!=token['fp'] or contact['email'].casefold()!=address.casefold():return False
        if c.execute('SELECT 1 FROM mail_imports WHERE ref=?',(token['ref'],)).fetchone():return False
        mid=c.execute('INSERT INTO messages(room,user,body,created,reply) VALUES(?,?,?,?,NULL)',('general',token['user'],body,now())).lastrowid
        c.execute('INSERT INTO mail_imports VALUES(?,?,?)',(token['ref'],mid,now()))
        emit_mentions(c,mid,token['user'],'general',body)
    return True

def poll_mail_replies():
    global reply_health
    cfg=mail_reply_config()
    if not cfg:return
    host,port,user,password,mailbox,address=cfg
    key=reply_hash(host+'\0'+str(port)+'\0'+user+'\0'+mailbox)
    with imaplib.IMAP4_SSL(host,port,ssl_context=ssl.create_default_context(),timeout=15) as client:
        client.login(user,password)
        typ,_=client.select('"'+mailbox+'"',readonly=True)
        if typ!='OK':raise OSError('Cannot select reply mailbox')
        _,values=client.response('UIDVALIDITY')
        validity=int(values[0])
        with db() as c:
            row=c.execute('SELECT validity,last_uid FROM mail_reply_cursor WHERE mailbox=?',(key,)).fetchone()
        last=row['last_uid'] if row and row['validity']==validity else 0
        typ,result=client.uid('SEARCH',None,'UID',str(last+1)+':*','HEADER','In-Reply-To','"btcz.reply."')
        if typ!='OK':raise OSError('IMAP search failed')
        ids=sorted(set(int(i) for i in result[0].split() if int(i)>last))
        for uid in ids[:30]:
            typ,parts=client.uid('FETCH',str(uid),'(RFC822.SIZE)')
            if typ!='OK':raise OSError('IMAP size check failed')
            size=next((re.search(rb'RFC822.SIZE (\d+)',p) for p in parts if isinstance(p,bytes) and re.search(rb'RFC822.SIZE (\d+)',p)),None)
            if size and int(size.group(1))<=REPLY_MAX_BYTES:
                typ,parts=client.uid('FETCH',str(uid),'(BODY.PEEK[])')
                if typ!='OK':raise OSError('IMAP fetch failed')
                raw=next((p[1] for p in parts if isinstance(p,tuple) and isinstance(p[1],bytes)),None)
                if raw is not None:import_mail_reply(raw)
            with db() as c:
                c.execute('INSERT INTO mail_reply_cursor VALUES(?,?,?) ON CONFLICT(mailbox) DO UPDATE SET validity=excluded.validity,last_uid=excluded.last_uid',(key,validity,uid))
        reply_health=now()

def reply_worker():
    global reply_error
    while True:
        try:poll_mail_replies();reply_error=False
        except (OSError,imaplib.IMAP4.error,sqlite3.Error,ValueError,TypeError,IndexError,UnicodeError):reply_error=True
        time.sleep(15)

def send_emergency(config,recipient,sender_user,recipient_user,ref,message):
    sender=config[3]
    msg=EmailMessage()
    msg['From']='BitcoinZ Multisig <'+sender+'>'
    msg['To']=recipient
    msg['Subject']='BTCZ Keyholder emergency contact notice'
    reply=issue_mail_reply(ref,recipient_user,recipient)
    msg['Message-ID']=reply[0] if reply else '<emergency.'+ref+'@'+MAIL_DOMAIN+'>'
    if reply:msg['Reply-To']=reply[1]
    if sender_user in HOLDERS: description='Keyholder '+sender_user+' (K'+str(HOLDERS[sender_user])+')'
    elif re.fullmatch(r'discord:[0-9]{17,20}',sender_user): description='Authorized Discord contact ('+sender_user+')'
    else: raise ValueError('Unknown emergency sender')
    msg.set_content(description+' is requesting urgent contact.\n\nMessage:\n'+message+'\n\nPlease authenticate via SSH and open the private Keyholder Chat: '+ORIGIN+'/chat/\n\nThis is a manually authorized contact notice, not a payment request. Do not send wallet keys, SSH private keys or Shamir fragments by email.')
    if reply:
        msg.set_content('Reply directly to this email. Your first reply will be published in General (visible to keyholders and invited guests) under your registered nickname. Do not include secrets or personal information. The private reply reference expires in 7 days.\n\nBTCZ-REPLY-BOUNDARY\n'+msg.get_content())
    deliver_mail(config,msg,recipient)
def deliver_mail(config,msg,recipient):
    host,port,mode,sender,username,password=config
    context=ssl.create_default_context()
    conn=smtplib.SMTP_SSL(host,port,timeout=10,context=context) if mode=='ssl' else smtplib.SMTP(host,port,timeout=10)
    with conn:
        if mode=='starttls':
            conn.ehlo();conn.starttls(context=context);conn.ehlo()
        if username:conn.login(username,password)
        conn.send_message(msg,from_addr=sender,to_addrs=[recipient])
def process_mail_once():
    config=smtp_config()
    if not config:return False
    stamp=now()
    with db() as c:
        c.execute('BEGIN IMMEDIATE')
        c.execute("UPDATE mail_outbox SET status='failed',updated=? WHERE status='pending' AND attempts>=?",(stamp,MAIL_MAX_ATTEMPTS))
        c.execute("UPDATE mail_outbox SET status='failed',updated=? WHERE status='pending' AND request IN (SELECT request FROM mail_authorizations WHERE created<=?)",(stamp,stamp-MAIL_MAX_AGE))
        row=c.execute("SELECT m.*,r.stream,r.room,a.created AS authorized_at FROM mail_outbox m JOIN requests r ON r.id=m.request JOIN mail_authorizations a ON a.request=m.request WHERE m.status='pending' AND m.next_try<=? ORDER BY m.next_try LIMIT 1",(stamp,)).fetchone()
        if not row:return False
        contact=c.execute('SELECT * FROM emergency_contacts WHERE user=?',(row['user'],)).fetchone()
        if row['room']=='trash' or row['user'] not in roles(CONFIG).get(row['stream'],set()) or contact_status(contact,row['user'])!='current' or not contact['notify']:
            c.execute("UPDATE mail_outbox SET status='skipped',updated=? WHERE request=? AND user=?",(stamp,row['request'],row['user']))
            return True
        # Reserve the attempt persistently; if the process crashes after transmission, SMTP may retry it.
        attempts=row['attempts']+1
        c.execute('UPDATE mail_outbox SET attempts=?,next_try=?,updated=? WHERE request=? AND user=?',(attempts,stamp+min(3600,60*2**(attempts-1)),stamp,row['request'],row['user']))
        email_address=contact['email']
    try:
        send_notice(config,email_address,row['stream'],row['request'],row['user'])
        status='sent'
    except (OSError,smtplib.SMTPException,ValueError):
        status='failed' if attempts>=MAIL_MAX_ATTEMPTS else 'pending'
    with db() as c:
        c.execute('UPDATE mail_outbox SET status=?,updated=? WHERE request=? AND user=?',(status,now(),row['request'],row['user']))
    return True
def process_emergency_once():
    config=smtp_config()
    if not config:return False
    stamp=now()
    with db() as c:
        c.execute('BEGIN IMMEDIATE')
        c.execute("UPDATE emergency_outbox SET status='failed',updated=? WHERE status='pending' AND (attempts>=? OR created<=?)",(stamp,MAIL_MAX_ATTEMPTS,stamp-MAIL_MAX_AGE))
        c.execute("DELETE FROM emergency_outbox WHERE status!='pending' AND created<=?",(stamp-30*86400,))
        row=c.execute("SELECT * FROM emergency_outbox WHERE status='pending' AND next_try<=? ORDER BY next_try LIMIT 1",(stamp,)).fetchone()
        if not row:return False
        contact=c.execute('SELECT * FROM emergency_contacts WHERE user=?',(row['recipient'],)).fetchone()
        if contact_status(contact,row['recipient'])!='current':
            c.execute("UPDATE emergency_outbox SET status='skipped',updated=? WHERE id=?",(stamp,row['id']))
            return True
        attempts=row['attempts']+1
        c.execute('UPDATE emergency_outbox SET attempts=?,next_try=?,updated=? WHERE id=?',(attempts,stamp+min(3600,60*2**(attempts-1)),stamp,row['id']))
        address=contact['email']
    try:
        send_emergency(config,address,row['sender'],row['recipient'],row['id'],row['message'])
        status='sent'
    except (OSError,smtplib.SMTPException,ValueError):
        status='failed' if attempts>=MAIL_MAX_ATTEMPTS else 'pending'
    with db() as c:
        c.execute('UPDATE emergency_outbox SET status=?,updated=? WHERE id=?',(status,now(),row['id']))
    return True
def guest_names():
    with db() as c: return {r['user']:r['name'] for r in c.execute('SELECT user,name FROM guests')}
def bridge_users():
    with db() as c: return {**HOLDERS,**{r['user']:None for r in c.execute('SELECT user FROM guests WHERE active=1 AND joined IS NOT NULL')}}
def mention_targets(c,body,room,author):
    # Resolve aliases only when unique; never match email domains or URL paths.
    aliases={}
    def alias(name,user):
        if isinstance(name,str) and re.fullmatch(r'[\w.-]{1,64}',name):
            aliases.setdefault(name.casefold(),set()).add(user)
    profiles={r['user']:r['display'] for r in c.execute('SELECT user,display FROM profiles')}
    labels=holder_labels()
    for user,slot in HOLDERS.items():
        if not allowed_room(room,user): continue
        alias(user,user); alias('K'+str(slot),user); alias(labels.get(user),user); alias(profiles.get(user),user)
    if room=='general':
        for r in c.execute('SELECT user,name FROM guests WHERE active=1 AND joined IS NOT NULL'):
            alias(r['user'],r['user']); alias(r['name'],r['user'])
    result=set()
    for match in re.finditer(r'(?<![\w.@/+-])@([\w.-]{1,64})(?![\w-])',body):
        token=match[1].rstrip('.').casefold()
        users=aliases.get(token,set())
        if len(users)==1: result.update(users)
    return result-{author}

def emit_mentions(c,mid,author,room,body):
    for target in mention_targets(c,body,room,author):
        c.execute("INSERT OR IGNORE INTO chat_alerts(kind,target,actor,room,message,detail,created) VALUES('mention',?,?,?,?,?,?)",(target,author,room,mid,'You were mentioned',now()))

def get_alerts(c,user,after,guest_row=None):
    high=c.execute("SELECT seq FROM sqlite_sequence WHERE name='chat_alerts'").fetchone()
    high=high[0] if high else 0
    if after is None or after>high: return {'cursor':high,'events':[]}
    # Advance across unrelated entries without exposing their contents.
    boundary=min(high,after+500)
    if guest_row:
        rows=c.execute("SELECT * FROM chat_alerts WHERE id>? AND id<=? AND target=? AND kind='mention' AND room='general' AND message>=? ORDER BY id",(after,boundary,user,guest_row['first_message'])).fetchall()
    else:
        rows=c.execute("SELECT * FROM chat_alerts WHERE id>? AND id<=? AND (kind='request' OR (kind='mention' AND target=?)) ORDER BY id",(after,boundary,user)).fetchall()
    result=[]
    for r in rows:
        if r['kind']=='mention':
            if not guest_row and not allowed_room(r['room'],user): continue
            if not c.execute('SELECT 1 FROM messages WHERE id=? AND room=?',(r['message'],r['room'])).fetchone(): continue
        # Resolve current request room to avoid landing in stale channels.
        data=dict(r)
        if r['kind']=='mention':
            source=c.execute('SELECT auth FROM bridge_imports WHERE message=?',(r['message'],)).fetchone()
            if source: data['chainAuth']=source['auth']
        if r['request']:
            req=c.execute('SELECT room,title FROM requests WHERE id=?',(r['request'],)).fetchone()
            if req: data['room']=req['room']; data['title']=req['title']
        result.append(data)
    return {'cursor':boundary,'events':result}

def alert_cursor(url):
    val=urllib.parse.parse_qs(url.query).get('after',[None])[0]
    if val is None: return None
    n=int(val)
    if not 0<=n<=9223372036854775807: raise ValueError()
    return n

def bridge_fp(user):
    if user in HOLDERS: return fingerprint(KEYS,user)
    with db() as c:
        r=c.execute('SELECT fp FROM guests WHERE user=? AND active=1 AND joined IS NOT NULL',(user,)).fetchone()
        return r['fp'] if r else None
def chain_meta(c,mid):
    chain=c.execute('SELECT source,txid,auth FROM bridge_imports WHERE message=?',(mid,)).fetchone()
    if not chain:
        return {'origin':'email','emailAuth':'reply-reference'} if c.execute('SELECT 1 FROM mail_imports WHERE message=?',(mid,)).fetchone() else {}
    with bridge.db(BRIDGE_DB) as b:
        status=b.execute('SELECT chain_state,confirmations FROM '+('dm_delivery' if chain['source'].startswith('dm:') else 'inbound')+' WHERE id=?',(chain['source'],)).fetchone()
    return {'origin':'blockchain','chainTxid':chain['txid'],'chainAuth':chain['auth'],'chainState':status['chain_state'] if status else 'legacy','chainConfirmations':status['confirmations'] if status else None}
def bridge_email_ok(target):
    if target not in HOLDERS: return False
    with db() as c:
        return bool(smtp_config() and contact_status(c.execute('SELECT * FROM emergency_contacts WHERE user=?',(target,)).fetchone(),target)=='current')
def hide_legacy_bridge_codes():
    # Remove only old bridge control-message copies from chat. Keep the
    # bridge_imports deduplication record and original blockchain note.
    with db() as c:
        c.execute('BEGIN IMMEDIATE')
        rows=c.execute("SELECT m.id,m.body FROM messages m JOIN bridge_imports i ON i.message=m.id WHERE m.room='general' AND m.body LIKE 'BTCZ-REPLY%'").fetchall()
        for r in rows:
            if bridge.is_code_only(r['body']): delete_message(c,r['id'])

def emergency_rate(c,sender,recipient,stamp):
    rows=c.execute('SELECT created FROM emergency_outbox WHERE recipient=? AND created>? ORDER BY created DESC LIMIT 3',(recipient,stamp-3600)).fetchall()
    pair=c.execute('SELECT max(created) FROM emergency_outbox WHERE sender=? AND recipient=? AND created>?',(sender,recipient,stamp-900)).fetchone()[0]
    retry=max(pair+900 if pair is not None else 0,rows[-1][0]+3600 if len(rows)==3 else 0)
    return {'used':len(rows),'limit':3,'retryAt':retry}


# Contact authorization is separate from room relay and never grants SSH access.
def discord_contact(c,cfg,req):
    import discord_api
    actor=req.get('author')
    if not discord_api.contact_allowed(cfg,req): raise ValueError('contact access')
    sender='discord:'+str(actor)
    stamp=now()
    scope=str(cfg['guild'])+':'+str(cfg['rooms']['general'])
    fp=hashlib.sha256(('discord-contact:'+scope+':'+sender).encode()).hexdigest()
    c.execute('CREATE TABLE IF NOT EXISTS discord_contact_jobs(ref TEXT PRIMARY KEY,scope TEXT NOT NULL,sender TEXT NOT NULL,method TEXT NOT NULL,created INTEGER NOT NULL)')
    def refundable(b,ref):
        return b.execute("""SELECT i.id,p.received,p.confirmations,p.required FROM invoices i
            JOIN invoice_payment_tracking p ON p.id=i.id
            WHERE i.id=? AND i.sender=? AND i.sender_fp=? AND i.status='manual-review'
            AND i.payment IS NOT NULL AND i.opid IS NULL AND i.txid IS NULL AND i.reply_hash IS NULL
            AND p.received>i.amount AND p.received>=2000 AND p.updated>=?
            AND NOT EXISTS(SELECT 1 FROM invoice_recovery a WHERE a.id=i.id)
            AND NOT EXISTS(SELECT 1 FROM discord_refunds r WHERE r.id=i.id)""",(ref,sender,fp,stamp-90)).fetchone()
    def state(ref):
        job=c.execute('SELECT method FROM discord_contact_jobs WHERE ref=? AND scope=? AND sender=?',(ref,scope,sender)).fetchone()
        if not job: return {'state':'unknown','ref':ref}
        if job['method']=='email':
            row=c.execute('SELECT status FROM emergency_outbox WHERE id=?',(ref,)).fetchone()
            return {'state':row['status'] if row else 'unknown','ref':ref,'method':'email','replied':bool(c.execute('SELECT 1 FROM mail_imports WHERE ref=?',(ref,)).fetchone())}
        with bridge.db(BRIDGE_DB) as b:
            row=b.execute("""SELECT i.status,i.payment,i.amount,i.txid,i.created,p.received,p.confirmations,p.required,s.confirmations AS send_confirmations FROM invoices i LEFT JOIN invoice_payment_tracking p ON p.id=i.id LEFT JOIN invoice_send_tracking s ON s.id=i.id WHERE i.id=? AND i.sender=? AND i.sender_fp=?""",(ref,sender,fp)).fetchone()
            if not row: return {'state':'unknown','ref':ref}
            result=dict(row); result['state']=result.pop('status'); result.update(ref=ref,method='ztext')
            if result['state']=='awaiting' and stamp>=result['created']+86400: result['state']='expired'
            if result['state']!='awaiting' or result['received'] not in (None,0): result.pop('payment',None)
            refund=b.execute('SELECT destination,total,fee,status,txid,confirmations,reason FROM discord_refunds WHERE id=?',(ref,)).fetchone()
            if refund:
                result.update(state='refund-'+refund['status'],refund=dict(refund))
            elif refundable(b,ref):
                result.update(refund_eligible=True,refund_fee=1000)
            return result
    if req['op'] in ('contact_status','contact_refund'):
        ref=req.get('ref','')
        if not isinstance(ref,str) or not re.fullmatch('[a-f0-9]{32}',ref): raise ValueError('reference')
        if req['op']=='contact_refund':
            dest=req.get('destination')
            total=req.get('total')
            if not isinstance(dest,str) or not re.fullmatch(r't1[1-9A-HJ-NP-Za-km-z]{33}',dest) or type(total) is not int: raise ValueError('refund details')
            if not c.execute("SELECT 1 FROM discord_contact_jobs WHERE ref=? AND scope=? AND sender=? AND method='ztext'",(ref,scope,sender)).fetchone(): raise ValueError('refund owner')
            with bridge.db(BRIDGE_DB) as b:
                b.execute('BEGIN IMMEDIATE')
                old=b.execute('SELECT destination,total FROM discord_refunds WHERE id=?',(ref,)).fetchone()
                if old:
                    if old['destination']!=dest or old['total']!=total: raise ValueError('refund already requested')
                else:
                    r=refundable(b,ref)
                    if not r or r['received']!=total: raise ValueError('refund quote changed')
                    b.execute("INSERT INTO discord_refunds(id,destination,total,fee,status,created,updated) VALUES(?,?,?,1000,'requested',?,?)",(ref,dest,total,stamp,stamp))
                    b.execute("UPDATE invoices SET status='refund-pending' WHERE id=? AND status='manual-review'",(ref,))
        return state(ref)
    nonce=req.get('id')
    if not discord_api.snowflake(nonce): raise ValueError('interaction')
    ref=hashlib.sha256(('discord-contact:'+scope+':'+str(nonce)).encode()).hexdigest()[:32]
    existing=c.execute('SELECT 1 FROM discord_contact_jobs WHERE ref=?',(ref,)).fetchone()
    if existing: return state(ref)
    method=req.get('method')
    target=next((u for u,n in HOLDERS.items() if type(req.get('slot')) is int and n==req['slot']),None)
    if not target or method not in ('email','ztext'): raise ValueError('contact')
    preset=req.get('preset')
    if not isinstance(preset,str): raise ValueError('preset')
    raw=req.get('body') if preset=='custom' else EMERGENCY_PRESETS.get(preset)
    if not isinstance(raw,str) or not raw.strip() or len(raw)>1000 or any(unicodedata.category(ch).startswith('C') and ch not in '\n\t' for ch in raw): raise ValueError('message')
    body=bridge.clean(raw) if method=='ztext' else raw.strip()
    if method=='email':
        contact=c.execute('SELECT * FROM emergency_contacts WHERE user=?',(target,)).fetchone()
        if not smtp_config() or contact_status(contact,target)!='current': return {'state':'contact-unavailable','ref':ref}
        if emergency_rate(c,sender,target,stamp)['retryAt']>stamp: return {'state':'rate-limited','ref':ref}
        c.execute('INSERT INTO emergency_outbox(id,sender,recipient,created,status,attempts,next_try,updated,message) VALUES(?,?,?,?,?,?,?,?,?)',(ref,sender,target,stamp,'pending',0,stamp,stamp,body))
    else:
        target_fp=bridge_fp(target)
        with bridge.db(BRIDGE_DB) as b:
            b.execute('BEGIN IMMEDIATE')
            old=b.execute('SELECT sender,sender_fp FROM invoices WHERE id=?',(ref,)).fetchone()
            if old:
                if old['sender']!=sender or old['sender_fp']!=fp: raise ValueError('invoice identity')
            else:
                if b.execute("SELECT 1 FROM invoices WHERE sender=? AND sender_fp!=? AND status IN ('allocating','awaiting','partial','confirming','dispatching','submitted','manual-review') AND created>?",(sender,fp,stamp-30*86400)).fetchone(): return {'state':'previous-invoice-active','ref':ref}
                row=b.execute('SELECT * FROM contacts WHERE user=?',(target,)).fetchone()
                h=b.execute('SELECT * FROM health WHERE id=1').fetchone()
                if not bridge.current(row,target_fp): return {'state':'contact-unavailable','ref':ref}
                if not h or stamp-h['seen']>=90: return {'state':'worker-offline','ref':ref}
                if b.execute('SELECT count(*) FROM invoices WHERE sender=? AND created>?',(sender,stamp-3600)).fetchone()[0]>=6 or b.execute('SELECT count(*) FROM invoices WHERE recipient=? AND created>?',(target,stamp-3600)).fetchone()[0]>=6: return {'state':'rate-limited','ref':ref}
                b.execute('INSERT INTO invoices(id,sender,sender_fp,recipient,recipient_fp,destination,inbox,body,email,created,status,amount,fee,email_state) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)',(ref,sender,fp,target,row['fp'],row['destination'],row['inbox'],body,0,stamp,'allocating',h['amount']+h['fee'],h['fee'],'none'))
    c.execute('INSERT INTO discord_contact_jobs VALUES(?,?,?,?,?)',(ref,scope,sender,method,stamp))
    audit_event(c,sender,'Discord emergency contact queued')
    return state(ref)


def bridge_sync():
    identities=[(u,bridge_fp(u),now()) for u in bridge_users()]
    with db() as c:
        jobs=c.execute("SELECT DISTINCT scope,sender FROM discord_contact_jobs WHERE method='ztext' AND created>?",(now()-30*86400,)).fetchall()
    with bridge.db(BRIDGE_DB) as b:
        for j in jobs:
            fp=hashlib.sha256(('discord-contact:'+j['scope']+':'+j['sender']).encode()).hexdigest()
            if b.execute("SELECT 1 FROM invoices WHERE sender=? AND sender_fp=? AND status IN ('allocating','awaiting','partial','confirming','dispatching','submitted','manual-review')",(j['sender'],fp)).fetchone():
                identities.append((j['sender'],fp,now()))
        b.execute('DELETE FROM identities')
        b.executemany('INSERT OR REPLACE INTO identities VALUES(?,?,?)',identities)
        inbound=b.execute("SELECT * FROM inbound WHERE status='approved' LIMIT 100").fetchall()
        emails=b.execute("SELECT * FROM invoices WHERE status='sent' AND email_state='waiting' LIMIT 100").fetchall()
        queued=b.execute("SELECT id FROM invoices WHERE email_state='queued' LIMIT 100").fetchall()
    for r in inbound:
        if bridge.is_code_only(r['body']):
            with bridge.db(BRIDGE_DB) as b: b.execute("UPDATE inbound SET status='control' WHERE id=?",(r['id'],))
            continue
        if bridge_fp(r['user'])!=r['fp']: 
            with bridge.db(BRIDGE_DB) as b: b.execute("UPDATE inbound SET status='dismissed' WHERE id=?",(r['id'],))
            continue
        with db() as c:
            c.execute('BEGIN IMMEDIATE')
            if not c.execute('SELECT 1 FROM bridge_imports WHERE source=?',(r['id'],)).fetchone():
                mid=c.execute('INSERT INTO messages(room,user,body,created,reply) VALUES(?,?,?,?,NULL)',('general',r['user'],bridge.redact(r['body']),r['created'])).lastrowid
                c.execute('INSERT INTO bridge_imports VALUES(?,?,?,?)',(r['id'],mid,r['txid'],r['auth']))
                emit_mentions(c,mid,r['user'],'general',r['body'])
        with bridge.db(BRIDGE_DB) as b: b.execute("UPDATE inbound SET status='imported' WHERE id=?",(r['id'],))
    with bridge.db(BRIDGE_DB) as b:
        private=b.execute("SELECT * FROM dm_delivery WHERE status='approved' ORDER BY created LIMIT 100").fetchall()
    for r in private:
        valid=(r['user'] in HOLDERS and r['peer'] in HOLDERS and r['user']!=r['peer'] and r['room']==dm_room(r['user'],r['peer']) and bridge_fp(r['user'])==r['fp'] and bridge_fp(r['peer'])==r['peer_fp'])
        if valid:
            with db() as c:
                c.execute('BEGIN IMMEDIATE')
                if not c.execute('SELECT 1 FROM bridge_imports WHERE source=?',(r['id'],)).fetchone():
                    mid=c.execute('INSERT INTO messages(room,user,body,created,reply) VALUES(?,?,?,?,NULL)',(r['room'],r['user'],r['body'],r['created'])).lastrowid
                    c.execute('INSERT INTO bridge_imports VALUES(?,?,?,?)',(r['id'],mid,r['txid'],'dm-external' if r['body'].startswith('[External Z-Text · unverified] ') else 'dm-return-code' if r['body'].startswith('[External reply · unverified] ') else 'dm-reply-code'))
        with bridge.db(BRIDGE_DB) as b: b.execute("UPDATE dm_delivery SET status=? WHERE id=?",('imported' if valid else 'dismissed',r['id']))
    for r in emails:
        stamp=now()
        with db() as c:
            c.execute('BEGIN IMMEDIATE')
            seen=c.execute('SELECT status FROM bridge_email_jobs WHERE id=?',(r['id'],)).fetchone()
            if seen: status=seen['status']
            else:
                contact=c.execute('SELECT * FROM emergency_contacts WHERE user=?',(r['recipient'],)).fetchone()
                ok=(r['sender'] in HOLDERS and r['recipient'] in HOLDERS and bridge_fp(r['sender'])==r['sender_fp'] and bridge_fp(r['recipient'])==r['recipient_fp'] and contact_status(contact,r['recipient'])=='current' and smtp_config())
                limited=emergency_rate(c,r['sender'],r['recipient'],stamp)['retryAt']>stamp
                status='queued' if ok and not limited else 'skipped'
                if status=='queued':
                    c.execute('INSERT INTO emergency_outbox(id,sender,recipient,created,status,attempts,next_try,updated,message) VALUES(?,?,?,?,?,?,?,?,?)',(r['id'],r['sender'],r['recipient'],stamp,'pending',0,stamp,stamp,r['body']))
                c.execute('INSERT INTO bridge_email_jobs VALUES(?,?)',(r['id'],status))
        with bridge.db(BRIDGE_DB) as b: b.execute('UPDATE invoices SET email_state=? WHERE id=?',(status,r['id']))
    for r in queued:
        with db() as c: job=c.execute('SELECT status FROM emergency_outbox WHERE id=?',(r['id'],)).fetchone()
        if job and job['status']!='pending':
            with bridge.db(BRIDGE_DB) as b: b.execute('UPDATE invoices SET email_state=? WHERE id=?',(job['status'],r['id']))

def bridge_worker():
    while True:
        try: bridge_sync()
        except (sqlite3.Error,OSError,ValueError): pass
        time.sleep(1)
def mail_worker():
    while True:
        try:
            urgent=process_emergency_once()
            funding=process_mail_once()
            worked=urgent or funding
        except (sqlite3.Error,OSError):worked=False
        time.sleep(.5 if worked else 5)
def holder_labels():
    try:
        data=json.loads(LABEL_CONFIG.read_text())
        if isinstance(data,dict) and set(data)==set(HOLDERS) and all(isinstance(x,str) and 1<=len(x)<=64 and not any(unicodedata.category(ch).startswith('C') for ch in x) for x in data.values()): return data
    except (OSError,ValueError): pass
    return {u:u for u in HOLDERS}
def raster_mime(path,size):
    if size<12 or size>32*1024*1024: return None
    try:
        with path.open('rb') as f: h=f.read(32)
    except OSError: return None
    if h.startswith(b'\x89PNG\r\n\x1a\n') and h[12:16]==b'IHDR' and len(h)>=24:
        w=int.from_bytes(h[16:20],'big'); ht=int.from_bytes(h[20:24],'big')
        return 'image/png' if w and ht and w*ht<=48_000_000 else None
    if h.startswith(b'\xff\xd8\xff'): return 'image/jpeg'
    if h[:6] in (b'GIF87a',b'GIF89a'):
        w=int.from_bytes(h[6:8],'little');ht=int.from_bytes(h[8:10],'little')
        return 'image/gif' if w and ht and w*ht<=48_000_000 else None
    if h[:4]==b'RIFF' and h[8:12]==b'WEBP' and h[12:16] in (b'VP8 ',b'VP8L',b'VP8X'): return 'image/webp'
    return None

AVATAR_MAX=15000
def clean_avatar(raw):
    # Only small, canonical, static RGB/RGBA PNGs. Strip all metadata and reject unknown critical chunks.
    sig=b'\x89PNG\r\n\x1a\n'
    if not raw.startswith(sig) or len(raw)>AVATAR_MAX: raise ValueError()
    pos=8; header=None; parts=[]; ended=False
    while pos+12<=len(raw):
        n=int.from_bytes(raw[pos:pos+4],'big'); kind=raw[pos+4:pos+8]; end=pos+12+n
        if end>len(raw): raise ValueError()
        data=raw[pos+8:pos+8+n]
        if zlib.crc32(kind+data)!=int.from_bytes(raw[end-4:end],'big'): raise ValueError()
        if header is None and kind!=b'IHDR': raise ValueError()
        if kind==b'IHDR':
            if header is not None or n!=13: raise ValueError()
            w,h,depth,color,comp,filt,inter=struct.unpack('>IIBBBBB',data)
            if w!=h or not 32<=w<=128 or depth!=8 or color not in (2,6) or any((comp,filt,inter)): raise ValueError()
            header=data
        elif kind==b'IDAT': parts.append(data)
        elif kind==b'IEND':
            if n or end!=len(raw): raise ValueError()
            ended=True;break
        elif not kind[0]&32: raise ValueError()
        pos=end
    if not ended or not parts: raise ValueError()
    stride=w*(4 if color==6 else 3)+1; wanted=h*stride
    dec=zlib.decompressobj()
    pixels=dec.decompress(b''.join(parts),wanted+1)
    if len(pixels)!=wanted or not dec.eof or dec.unused_data or dec.unconsumed_tail or any(pixels[i]>4 for i in range(0,wanted,stride)): raise ValueError()
    def chunk(kind,data): return struct.pack('>I',len(data))+kind+data+struct.pack('>I',zlib.crc32(kind+data))
    return sig+chunk(b'IHDR',header)+chunk(b'IDAT',zlib.compress(pixels))+chunk(b'IEND',b'')
def approved_request(c,row):
    if not row or row['room']!=row['stream']: return False
    eligible=roles(CONFIG).get(row['stream'],set())
    votes={r['user']:r['vote'] for r in c.execute('SELECT user,vote FROM request_votes WHERE request=?',(row['id'],))}
    return bool(eligible) and all(votes.get(u)=='approve' for u in eligible)
def receipt_users(room,author):
    return [u for u in HOLDERS if u!=author and allowed_room(room,u)]
def receipt_counts(c,room,start):
    return {r['message']:{'received':r['received'],'seen':r['seen']} for r in c.execute(
        'SELECT r.message,count(*) received,count(r.seen) seen FROM message_receipts r JOIN messages m ON m.id=r.message AND m.revision=r.revision WHERE m.room=? AND m.id>=? GROUP BY r.message',(room,start))}
def now(): return int(time.time())
def delete_message(c,mid):
    msg=c.execute('SELECT room FROM messages WHERE id=?',(mid,)).fetchone()
    if not msg: return
    attachment=c.execute('SELECT blob FROM attachments WHERE message=?',(mid,)).fetchone()
    if attachment:
        if not re.fullmatch(r'[a-f0-9]{48}',attachment['blob']): raise OSError('Invalid attachment record')
        (ATTACHMENTS/attachment['blob']).unlink(missing_ok=True)
    c.execute('INSERT OR IGNORE INTO removed_messages VALUES(?,?)',(mid,msg['room']))
    c.execute('DELETE FROM discord_read WHERE message=?',(mid,))
    c.execute('DELETE FROM discord_delivery WHERE message=?',(mid,))
    c.execute('DELETE FROM message_receipts WHERE message=?',(mid,))
    c.execute('DELETE FROM reactions WHERE message=?',(mid,))
    c.execute('DELETE FROM pins WHERE message=?',(mid,))
    c.execute('DELETE FROM attachments WHERE message=?',(mid,))
    c.execute('DELETE FROM messages WHERE id=?',(mid,))
def delete_attachment(c,row):
    delete_message(c,row['message'])
def purge_expired():
    with db() as c:
        c.execute('BEGIN IMMEDIATE')
        for row in c.execute('SELECT * FROM attachments WHERE expires<=? AND message NOT IN (SELECT message FROM pins) ORDER BY message',(now(),)).fetchall():
            try: delete_attachment(c,row)
            except OSError: pass
def text_usage(c,room):
    return 0 if room in ROOMS else c.execute('SELECT COALESCE(sum(length(CAST(body AS BLOB))),0) FROM messages WHERE room=?',(room,)).fetchone()[0]
def attachment_usage(c,room='general'):
    clause,args=storage_scope(room)
    return text_usage(c,room)+c.execute('SELECT COALESCE(sum(a.size),0) FROM attachments a JOIN messages m ON m.id=a.message WHERE '+clause,args).fetchone()[0]
def pinned_bytes(c,room='general'):
    clause,args=storage_scope(room)
    return text_usage(c,room)+c.execute('SELECT COALESCE(sum(a.size),0) FROM attachments a JOIN messages m ON m.id=a.message JOIN pins p ON p.message=a.message WHERE '+clause,args).fetchone()[0]
def make_space(c,size,room):
    # Evict only within the current storage scope; private rooms never evict each other or shared attachments.
    cap=quota(room)
    if pinned_bytes(c,room)+size>cap: raise OSError('Pinned attachments occupy the remaining storage')
    used=attachment_usage(c,room)
    clause,args=storage_scope(room)
    for row in c.execute('SELECT a.* FROM attachments a JOIN messages m ON m.id=a.message WHERE '+clause+' AND a.message NOT IN (SELECT message FROM pins) ORDER BY a.message',args).fetchall():
        if used+size<=cap: break
        delete_attachment(c,row);used-=row['size']
    if used+size>cap: raise OSError('Unable to clear attachment storage')
def purge_request_trash():
    with db() as c:
        c.execute('BEGIN IMMEDIATE')
        expired=c.execute("SELECT id FROM requests WHERE room='trash' AND updated<=?",(now()-TRASH_TTL,)).fetchall()
        for row in expired:
            rid=row['id']
            c.execute('DELETE FROM request_votes WHERE request=?',(rid,))
            c.execute('DELETE FROM request_moves WHERE request=?',(rid,))
            c.execute('DELETE FROM mail_outbox WHERE request=?',(rid,))
            c.execute('DELETE FROM mail_authorizations WHERE request=?',(rid,))
            c.execute('DELETE FROM public_requests WHERE request=?',(rid,))
            c.execute('DELETE FROM requests WHERE id=?',(rid,))
def janitor():
    while True:
        try:
            purge_expired()
            purge_request_trash()
            with db() as c: c.execute('DELETE FROM chat_alerts WHERE created<?',(now()-14*86400,))
            for p in TICKETS.iterdir():
                if p.is_file() and time.time()-p.stat().st_mtime>600: p.unlink(missing_ok=True)
        except (OSError,sqlite3.Error): pass
        time.sleep(30)

def digest(token): return hashlib.sha256(token.encode()).hexdigest()
def session_token(raw):
    m=re.search(r'(?:^|;\s*)btcz_chat=([A-Za-z0-9_-]{43})(?:;|$)',raw or '')
    return m[1] if m else None
def redeem(token):
    if not isinstance(token,str) or not re.fullmatch(r'[A-Za-z0-9_-]{43}',token): return None
    try:
        # Atomic claim prevents simultaneous reuse.
        p=TICKETS/token; claim=TICKETS/('used-'+secrets.token_hex(16))
        p.rename(claim)
        try: ticket=json.loads(claim.read_text())
        finally: claim.unlink(missing_ok=True)
        user=ticket['user']; fp=ticket['fp']
        if user not in HOLDERS or ticket['expires']<now() or not fp or fingerprint(KEYS,user)!=fp: return None
        s=secrets.token_urlsafe(32)
        with db() as c:
            c.execute('DELETE FROM sessions WHERE expires<?',(now(),))
            c.execute('INSERT INTO sessions VALUES(?,?,?,?)',(digest(s),user,fp,now()+86400))
        return s
    except (OSError,ValueError,KeyError,TypeError): return None
# V360: read-only operations dashboard, permission-scoped search and local snapshots.
smtp_probe=('checking',0)
backup_probe=('checking',0)
def audit_event(c,user,action,room='private'):
    c.execute('INSERT INTO operation_audit(actor,action,room,created) VALUES(?,?,?,?)',(user,action,room,now()))

def audit_history(c,user):
    scope=(*ROOMS,*dm_rooms(user),'inbox','spam','trash')
    return [dict(x) for x in c.execute('SELECT actor,action,room,created FROM operation_audit WHERE actor=? OR room IN ('+','.join('?' for _ in scope)+') ORDER BY id DESC LIMIT 100',(user,*scope))]

def search_messages(c,user,q):
    term=q.get('q',[''])[0].strip()
    selected=q.get('room',[''])[0]
    author=q.get('author',[''])[0]
    if len(term)>200 or len(author)>100:raise ValueError()
    scope=(*ROOMS,*dm_rooms(user)) if not selected else (selected,)
    if any(not allowed_room(x,user) for x in scope):raise ValueError()
    start=int(q.get('start',['0'])[0]); end=int(q.get('end',['9223372036854775807'])[0])
    before=int(q.get('before',['9223372036854775807'])[0])
    if not 0<=start<end<=9223372036854775807 or not 1<=before<=9223372036854775807:raise ValueError()
    if not(term or author or start or end<9223372036854775807):raise ValueError()
    c.create_function('fold',1,lambda t:t.casefold())
    where='room IN ('+','.join('?' for _ in scope)+') AND created>=? AND created<? AND id<?'
    args=[*scope,start,end,before]
    if author:where+=' AND user=?';args.append(author)
    if term:where+=' AND instr(fold(body),?)>0';args.append(term.casefold())
    result=[dict(x) for x in c.execute('SELECT id,room,user,created,body FROM messages WHERE '+where+' ORDER BY id DESC LIMIT 41',args)]
    return {'messages':result[:40],'more':len(result)>40}

def advance_read_marker(c,user,room):
    # Do not skip unread messages when opening the latest page or a search result.
    last=c.execute('SELECT coalesce((SELECT last FROM reads WHERE user=? AND room=?),0)',(user,room)).fetchone()[0]
    first=c.execute("""SELECT min(m.id) FROM messages m WHERE m.room=? AND m.id>? AND m.user<>?
        AND NOT EXISTS(SELECT 1 FROM message_receipts r WHERE r.message=m.id AND r.user=? AND r.revision=m.revision AND r.seen IS NOT NULL)""",(room,last,user,user)).fetchone()[0]
    upto=c.execute('SELECT max(id) FROM messages WHERE room=? AND id>? AND id<?',(room,last,first if first is not None else 9223372036854775807)).fetchone()[0]
    if upto is not None:c.execute('INSERT INTO reads VALUES(?,?,?) ON CONFLICT(user,room) DO UPDATE SET last=max(last,excluded.last)',(user,room,upto))

def email_tracking(c,user):
    emergency=[dict(x) for x in c.execute("""SELECT 'Emergency notice' AS kind, e.sender,e.recipient,e.status,e.attempts,e.created,e.updated,
      EXISTS(SELECT 1 FROM mail_imports i WHERE i.ref=e.id) AS replied FROM emergency_outbox e
      WHERE e.sender=? OR e.recipient=? ORDER BY e.created DESC LIMIT 60""",(user,user))]
    funding=[dict(x) for x in c.execute("""SELECT 'Funding notice' AS kind,a.user AS sender,m.user AS recipient,m.status,m.attempts,a.created,m.updated,0 AS replied
      FROM mail_outbox m JOIN mail_authorizations a ON a.request=m.request WHERE a.user=? OR m.user=? ORDER BY a.created DESC LIMIT 60""",(user,user))]
    return sorted(emergency+funding,key=lambda x:x['created'],reverse=True)[:60]

def check_smtp():
    cfg=smtp_config()
    if not cfg:return 'not-configured'
    h,p,mode,_,u,pw=cfg
    ctx=ssl.create_default_context()
    with (smtplib.SMTP_SSL(h,p,timeout=10,context=ctx) if mode=='ssl' else smtplib.SMTP(h,p,timeout=10)) as conn:
        conn.ehlo()
        if mode=='starttls':conn.starttls(context=ctx);conn.ehlo()
        if u:conn.login(u,pw)
        if conn.noop()[0]!=250:raise OSError('SMTP NOOP failed')
    return 'online'

def smtp_monitor():
    global smtp_probe
    while True:
        try:smtp_probe=(check_smtp(),now())
        except (OSError,smtplib.SMTPException,ValueError):smtp_probe=('error',now())
        time.sleep(90)

def snapshot_chat():
    folder=DATA/'backups'
    folder.mkdir(mode=0o700,exist_ok=True)
    if folder.is_symlink() or not folder.is_dir():raise OSError('Unsafe snapshot directory')
    folder.chmod(0o700)
    target=folder/('chat-'+time.strftime('%Y-%m-%d',time.gmtime())+'.sqlite')
    if target.is_symlink():raise OSError('Unsafe snapshot path')
    if target.exists():
        with contextlib.closing(sqlite3.connect(target.as_uri()+'?mode=ro',uri=True)) as dst:
            if dst.execute('PRAGMA quick_check').fetchone()[0]!='ok':raise OSError('Invalid snapshot')
        return int(target.stat().st_mtime)
    with contextlib.closing(db()) as src:
        size=src.execute('PRAGMA page_count').fetchone()[0]*src.execute('PRAGMA page_size').fetchone()[0]
        if shutil.disk_usage(folder).free<MIN_FREE+size*3:raise OSError('Insufficient free space')
        fd,tmp=tempfile.mkstemp(prefix='.snapshot-',dir=folder);os.close(fd)
        try:
            with contextlib.closing(sqlite3.connect(tmp)) as dst:
                src.backup(dst,pages=128,sleep=.05)
                dst.execute('PRAGMA journal_mode=DELETE')
                dst.execute('PRAGMA secure_delete=ON')
                with dst:
                    for table in ('sessions','guest_sessions','guest_invites','contact_challenges','mail_reply_tokens','presence','presence_starts'):
                        dst.execute('DELETE FROM '+table)
                if dst.execute('PRAGMA quick_check').fetchone()[0]!='ok':raise OSError('Invalid snapshot')
            with open(tmp,'rb') as f:os.fsync(f.fileno())
            os.replace(tmp,target)
        finally:
            pathlib.Path(tmp).unlink(missing_ok=True)
    backups=sorted((x for x in folder.glob('chat-*.sqlite') if re.fullmatch(r'chat-\d{4}-\d{2}-\d{2}\.sqlite',x.name) and not x.is_symlink()),reverse=True)
    for old in backups[7:]:old.unlink()
    return int(target.stat().st_mtime)

def backup_monitor():
    global backup_probe
    while True:
        try:backup_probe=('online',snapshot_chat())
        except (OSError,sqlite3.Error,ValueError):backup_probe=('error',now())
        time.sleep(300)

def service_status():
    stamp=now()
    def age_status(value,limit):return 'online' if value and 0<=stamp-value<limit else 'stale' if value else 'checking'
    with bridge.db(BRIDGE_DB) as c:
        h=c.execute('SELECT seen FROM health WHERE id=1').fetchone()
        rx=c.execute('SELECT seen FROM receive_health WHERE id=1').fetchone()
    b=h[0] if h else 0; n=rx[0] if rx else 0
    sp,st=smtp_probe; bp,bt=backup_probe
    return {'services':[
      {'name':'Chat API','status':'online','detail':'Authenticated API responding','checked':stamp},
      {'name':'BitcoinZ node','status':age_status(n,30),'detail':'Wallet RPC / reception heartbeat (indirect; not a sync check)','checked':n},
      {'name':'Z-Text bridge','status':age_status(b,90),'detail':'Dispatch worker heartbeat','checked':b},
      {'name':'SMTP','status':sp if st and stamp-st<180 else 'checking','detail':'TLS / authentication / NOOP; no email sent','checked':st},
      {'name':'IMAP','status':reply_status(),'detail':'Reply mailbox polling','checked':reply_health},
      {'name':'Chat backup','status':bp if bp!='online' or stamp-bt<172800 else 'stale','detail':'Local SQLite snapshot · 7 daily copies','checked':bt}
    ]}

class Handler(http.server.BaseHTTPRequestHandler):
    server_version='BTCZChat'
    def log_message(self, format,*args): pass
    def send(self,status,data,ctype='application/json',cookie=None):
        if isinstance(data,(dict,list)): data=json.dumps(data,ensure_ascii=False).encode()
        if isinstance(data,str): data=data.encode()
        self.send_response(status); self.send_header('Content-Type',ctype)
        self.send_header('Content-Length',str(len(data))); self.send_header('Cache-Control','no-store')
        self.send_header('X-Content-Type-Options','nosniff'); self.send_header('Referrer-Policy','no-referrer')
        self.send_header('X-Frame-Options','DENY')
        self.send_header('Content-Security-Policy',"default-src 'self'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self' data:; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
        if cookie is not None: self.send_header('Set-Cookie',cookie)
        self.end_headers(); self.wfile.write(data)
    def err(self,n,msg): self.send(n,{'error':msg})
    def user(self):
        s=session_token(self.headers.get('Cookie'))
        if not s: return None
        with db() as c:
            c.execute('BEGIN IMMEDIATE')
            row=c.execute('SELECT * FROM sessions WHERE token=? AND expires>?',(digest(s),now())).fetchone()
            if row and row['user'] in HOLDERS and fingerprint(KEYS,row['user'])==row['fp']:
                stamp=now()
                previous=c.execute('SELECT seen FROM presence WHERE user=?',(row['user'],)).fetchone()
                if not previous or stamp-previous['seen']>=PRESENCE_WINDOW:
                    c.execute('INSERT INTO presence_starts VALUES(?,?) ON CONFLICT(user) DO UPDATE SET since=excluded.since',(row['user'],stamp))
                else:
                    c.execute('INSERT OR IGNORE INTO presence_starts VALUES(?,?)',(row['user'],stamp))
                c.execute('INSERT INTO presence VALUES(?,?) ON CONFLICT(user) DO UPDATE SET seen=excluded.seen',(row['user'],stamp))
                self.auth_fingerprint=row['fp']
                return row['user']
        return None
    def body(self):
        if self.headers.get('Content-Type','').split(';')[0]!='application/json': raise ValueError()
        size=int(self.headers.get('Content-Length','0'))
        if not 0<size<=16000: raise ValueError()
        data=json.loads(self.rfile.read(size))
        if not isinstance(data,dict): raise ValueError()
        return data
    def guest_get(self,p):
        with db() as c:
            g=guest.auth(c,self.headers.get('Cookie'))
            if not g: return self.err(401,'Guest invitation required')
            if p=='/chat/api/guest/notifications':
                try: return self.send(200,get_alerts(c,g['user'],alert_cursor(urllib.parse.urlsplit(self.path)),g))
                except ValueError: return self.err(400,'Invalid cursor')
            if p=='/chat/api/guest/state':
                names=holder_labels()
                names.update({r['user']:r['display'] for r in c.execute('SELECT user,display FROM profiles')})
                names.update({r['user']:r['name']+' · Guest' for r in c.execute('SELECT user,name FROM guests')})
                result=[]
                for r in reversed(c.execute("SELECT id,user,body,created FROM messages WHERE room='general' AND id>=? AND NOT EXISTS(SELECT 1 FROM attachments a WHERE a.message=messages.id) ORDER BY id DESC LIMIT 150",(g['first_message'],)).fetchall()):
                    item=dict(r); item['name']='Keybridge' if r['user']=='system:funding' else names.get(r['user'],r['user']); item.update(chain_meta(c,r['id'])); result.append(item)
                return self.send(200,{'user':g['user'],'name':g['name'],'messages':result,'mentionPeople':[{'id':u,'name':names.get(u,u)} for u in bridge_users()]})
        if p=='/chat/api/guest/bridge':
            data=bridge.state(BRIDGE_DB,g['user'],g['fp'],bridge_users(),bridge_fp)
            names=holder_labels(); names.update(guest_names())
            for contact in data['contacts']: contact['name']=names.get(contact['user'],contact['user'])
            for inv in data['invoices']: inv['name']=names.get(inv['recipient'],inv['recipient'])
            return self.send(200,data)
        return self.err(404,'Guest route not found')
    def guest_post(self,p,d,attrs):
        if p=='/chat/api/guest/login':
            with db() as c:
                c.execute('BEGIN IMMEDIATE')
                session=guest.redeem(c,d.get('invite'))
            if not session: return self.err(403,'Invalid or expired invitation')
            return self.send(200,{'ok':True},cookie='btcz_guest='+session+attrs+'; Max-Age=2592000')
        with db() as c:
            c.execute('BEGIN IMMEDIATE')
            g=guest.auth(c,self.headers.get('Cookie'))
            if not g: return self.err(401,'Guest invitation required')
            if p=='/chat/api/guest/logout':
                m=re.search(r'(?:^|;\s*)btcz_guest=([A-Za-z0-9_-]{43})(?:;|$)',self.headers.get('Cookie') or '')
                if m: c.execute('DELETE FROM guest_sessions WHERE token=?',(guest.digest(m[1]),))
                return self.send(200,{'ok':True},cookie='btcz_guest='+attrs+'; Max-Age=0')
            if p=='/chat/api/guest/send':
                try: body=bridge.clean(d.get('body'),2000)
                except (ValueError,UnicodeError): return self.err(400,'Invalid message')
                if c.execute('SELECT count(*) FROM messages WHERE user=? AND created>?',(g['user'],now()-60)).fetchone()[0]>=20: return self.err(429,'Slow down')
                mid=c.execute("INSERT INTO messages(room,user,body,created,reply) VALUES('general',?,?,?,NULL)",(g['user'],body,now())).lastrowid
                emit_mentions(c,mid,g['user'],'general',body)
                return self.send(200,{'ok':True})
        if p in ('/chat/api/guest/bridge/contact','/chat/api/guest/bridge/invoice','/chat/api/guest/bridge/inbound','/chat/api/guest/bridge/code'):
            # No emergency e-mail from guest accounts, no signer methods.
            if d.get('email'): return self.err(403,'Guest email notices are disabled')
            try: return self.send(200,bridge.mutate(BRIDGE_DB,g['user'],g['fp'],p.rsplit('/',1)[-1],d,bridge_users(),bridge_fp,lambda u:False))
            except (ValueError,UnicodeError) as e: return self.err(400,str(e))
        return self.err(404,'Guest route not found')
    def do_GET(self):
        url=urllib.parse.urlsplit(self.path); p=url.path
        if p=='/chat': self.send_response(308); self.send_header('Location','/chat/'); self.end_headers(); return
        assets={'/chat/':'index.html','/chat/app.js':'app.js','/chat/style.css':'style.css','/chat/request':'request.html','/chat/request.js':'request.js','/chat/guest':'guest.html','/chat/guest.js':'guest.js','/chat/notifications.js':'notifications.js'}
        if p=='/chat/request-captcha.css': return self.send(200,CAPTCHA_STYLE,'text/css; charset=utf-8')
        if p in assets:
            f=ROOT/'public'/assets[p]; self.send(200,f.read_bytes(),{'html':'text/html; charset=utf-8','js':'application/javascript; charset=utf-8','css':'text/css; charset=utf-8'}[f.suffix[1:]]); return
        if p=='/chat/approved':
            token=urllib.parse.parse_qs(url.query).get('ref',[''])[0]
            if not re.fullmatch(r'[a-f0-9]{32}',token): return self.err(404,'Publication unavailable')
            with db() as c:
                pub=c.execute('SELECT * FROM public_requests WHERE token=?',(token,)).fetchone()
                row=c.execute('SELECT * FROM requests WHERE id=?',(pub['request'],)).fetchone() if pub else None
                if not approved_request(c,row): return self.err(404,'Publication unavailable')
            esc=html.escape
            return self.send(200,'<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta name="robots" content="noindex"><title>Approved BitcoinZ funding request</title><link rel="stylesheet" href="/chat/style.css?v=341"></head><body class="public-approval"><main><a href="/chat/request">BitcoinZ funding requests</a><p class="public-approved-label">Approved funding request</p><h1>'+esc(pub['title'])+'</h1><p class="public-amount">'+esc(row['amount'])+' BTCZ</p><p>Stream: '+esc(row['stream'])+' · Published '+time.strftime('%Y-%m-%d',time.gmtime(pub['published']))+' UTC</p><div class="public-summary">'+esc(pub['summary'])+'</div><p class="hint">Approval of a funding request is not proof of payment or transaction execution.</p></main></body></html>','text/html; charset=utf-8')
        if p.startswith('/chat/api/guest/'): return self.guest_get(p)
        if not p.startswith('/chat/api/'): return self.err(404,'Not found')
        user=self.user()
        if not user: return self.err(401,'SSH login required')
        if p in ('/chat/api/services','/chat/api/search','/chat/api/audit','/chat/api/email-tracking'):
            try:
                with contextlib.closing(db()) as c:
                    if p.endswith('/services'):result=service_status()
                    elif p.endswith('/search'):result=search_messages(c,user,urllib.parse.parse_qs(url.query))
                    elif p.endswith('/audit'):result={'events':audit_history(c,user)}
                    else:result={'items':email_tracking(c,user)}
                return self.send(200,result)
            except (ValueError,OverflowError):return self.err(400,'Invalid search filter')
            except sqlite3.Error:return self.err(503,'Service information unavailable')
        if p=='/chat/api/notifications':
            try:
                with db() as c: return self.send(200,get_alerts(c,user,alert_cursor(url)))
            except ValueError: return self.err(400,'Invalid cursor')
        if p=='/chat/api/dm-ztext':
            room=urllib.parse.parse_qs(url.query).get('room',[''])[0]
            if user not in HOLDERS or room not in dm_rooms(user) or self.auth_fingerprint!=bridge_fp(user): return self.err(403,'Private conversation required')
            try: return self.send(200,bridge.dm_state(BRIDGE_DB,room,user,dm_rooms(user)[room],bridge_fp))
            except ValueError as e: return self.err(400,str(e))
            except sqlite3.Error: return self.err(503,'Bridge storage unavailable')
        if p=='/chat/api/bridge':
            return self.send(200,bridge.state(BRIDGE_DB,user,self.auth_fingerprint,bridge_users(),bridge_fp))
        if p=='/chat/api/state':
            with db() as c:
                seen={r['user']:r['seen'] for r in c.execute('SELECT * FROM presence')}
                starts={r['user']:r['since'] for r in c.execute('SELECT * FROM presence_starts')}
                counts={r['room']:r['n'] for r in c.execute('SELECT room,count(*) n FROM requests GROUP BY room')}
                contacts={r['user']:r for r in c.execute('SELECT * FROM emergency_contacts')}
                own_contact=contacts.get(user)
                names={r['user']:r['display'] for r in c.execute('SELECT * FROM profiles')}
                avatars={r['user']:r['choice'] for r in c.execute('SELECT user,choice FROM avatars')}
                unread={}; firstUnread={}
                for room in (*ROOMS,*dm_rooms(user)):
                    info=c.execute('SELECT count(*),min(id) FROM messages WHERE room=? AND id>COALESCE((SELECT last FROM reads WHERE user=? AND room=?),0) AND user<>?',(room,user,room,user)).fetchone()
                    unread[room],firstUnread[room]=info
                dms=[{'room':r,'peer':peer,'active':bool(c.execute('SELECT 1 FROM messages WHERE room=? LIMIT 1',(r,)).fetchone()),'storageUsed':attachment_usage(c,r),'unread':unread[r]} for r,peer in dm_rooms(user).items()]
                dm_used=dm_count(c); shared_used=attachment_usage(c)
            rs=roles(CONFIG); labels=holder_labels()
            return self.send(200,{'fileExpirySeconds':FILE_TTL,'storageUsed':shared_used,'storageLimit':MAX_STORAGE,'directMessages':dms,'directActiveCount':dm_used,'directLimit':DM_LIMIT,'directStorageLimit':DM_STORAGE,'user':user,'guests':guest_names(),'activeGuests':[u for u in bridge_users() if u not in HOLDERS],'holders':[{'id':u,'display':names.get(u,labels[u]),'defaultDisplay':labels[u],'slot':n,'avatar':avatars.get(u,'preset-'+str(n-1)),'seen':seen.get(u,0),'online':now()-seen.get(u,0)<PRESENCE_WINDOW,'onlineSince':starts.get(u,seen.get(u,0)),'streams':[r for r in rs if u in rs[r]],'emergencyContactActive':contact_status(contacts.get(u),u)=='current','emergencyContactStatus':contact_status(contacts.get(u),u)} for u,n in HOLDERS.items()],'unread':unread,'firstUnread':firstUnread,'requestCounts':counts,'serverTime':now(),'emergencyContactStatus':contact_status(own_contact,user),'smtpConfigured':bool(smtp_config())})
        if p=='/chat/api/avatar':
            target=urllib.parse.parse_qs(url.query).get('user',[''])[0]
            if target not in HOLDERS: return self.err(404,'Avatar not found')
            with db() as c:
                row=c.execute('SELECT image FROM avatars WHERE user=?',(target,)).fetchone()
            if not row or not row['image']: return self.err(404,'Avatar not found')
            return self.send(200,row['image'],'image/png')
        if p=='/chat/api/receipts':
            try: mid=int(urllib.parse.parse_qs(url.query).get('id',[''])[0])
            except ValueError: return self.err(400,'Invalid message')
            if not 1<=mid<=9223372036854775807: return self.err(400,'Invalid message')
            with db() as c:
                msg=c.execute('SELECT room,user,revision FROM messages WHERE id=?',(mid,)).fetchone()
                if not msg or not allowed_room(msg['room'],user): return self.err(404,'Message not found')
                records={r['user']:dict(r) for r in c.execute('SELECT user,received,seen FROM message_receipts WHERE message=? AND revision=?',(mid,msg['revision']))}
                receipts=[records.get(u,{'user':u,'received':None,'seen':None}) for u in receipt_users(msg['room'],msg['user'])]
            return self.send(200,{'id':mid,'revision':msg['revision'],'receipts':receipts})
        if p=='/chat/api/contacts':
            with db() as c:
                contacts={r['user']:r for r in c.execute('SELECT * FROM emergency_contacts')}
                stamp=now()
                rates={u:emergency_rate(c,user,u,stamp) for u in HOLDERS if u!=user}
                recent=[dict(r) for r in c.execute('SELECT recipient,status,created,updated FROM emergency_outbox WHERE sender=? ORDER BY created DESC LIMIT 10',(user,))]
            # Never serialize another keyholder's email or fingerprint.
            result=[]
            for u in HOLDERS:
                row=contacts.get(u)
                item={'user':u,'status':contact_status(row,u)}
                if u==user:item.update(email=row['email'] if row else '',notify=bool(row['notify']) if row else False,updated=row['updated'] if row else 0)
                if u!=user:item['emailRate']=rates[u]
                result.append(item)
            return self.send(200,{'serverTime':stamp,'contacts':result,'smtpConfigured':bool(smtp_config()),'emailReplyStatus':reply_status(),'emergencyNotices':recent})
        if p=='/chat/api/requests':
            q=urllib.parse.parse_qs(url.query); room=q.get('room',[''])[0]
            if room not in REQUEST_ROOMS: return self.err(400,'Invalid request room')
            try: offset=int(q.get('offset',['0'])[0])
            except ValueError: return self.err(400,'Invalid offset')
            if not 0<=offset<=100000: return self.err(400,'Invalid offset')
            rs=roles(CONFIG)
            with db() as c:
                result=[]
                for row in c.execute('SELECT * FROM requests WHERE room=? ORDER BY created DESC,id DESC LIMIT 51 OFFSET ?',(room,offset)).fetchall():
                    item={k:row[k] for k in row.keys() if k!='ip_hash'}
                    votes=[dict(v) for v in c.execute('SELECT user,vote,updated FROM request_votes WHERE request=? ORDER BY user',(row['id'],))]
                    allowed=sorted(rs.get(row['stream'],set()))
                    active={v['user']:v['vote'] for v in votes if v['user'] in allowed}
                    item.update(votes=votes,authorized=allowed,status='rejected' if 'reject' in active.values() else 'approved' if allowed and all(active.get(u)=='approve' for u in allowed) else 'pending')
                    if row['room']=='trash': item['deleteAt']=row['updated']+TRASH_TTL
                    publication=c.execute('SELECT token,title,summary FROM public_requests WHERE request=?',(row['id'],)).fetchone() if item['status']=='approved' and row['room']==row['stream'] else None
                    item['publicShare']=dict(publication) if publication else None
                    item['history']=[dict(v) for v in c.execute('SELECT user,old_room,new_room,created FROM request_moves WHERE request=? ORDER BY id DESC LIMIT 20',(row['id'],))]
                    item['mailNotice']=notice_status(c,row['id'])
                    result.append(item)
            return self.send(200,{'requests':result[:50],'more':len(result)>50})
        if p in ('/chat/api/file','/chat/api/preview'):
            try: mid=int(urllib.parse.parse_qs(url.query).get('id',['0'])[0])
            except ValueError: return self.err(400,'Invalid attachment')
            with db() as c: a=c.execute('SELECT a.*,p.message AS pinned,m.room FROM attachments a JOIN messages m ON m.id=a.message LEFT JOIN pins p ON a.message=p.message WHERE a.message=?',(mid,)).fetchone()
            if not a or not allowed_room(a['room'],user): return self.err(404,'Attachment not found')
            if a['expires']<=now() and not a['pinned']: return self.err(410,'Attachment expired')
            if not re.fullmatch(r'[a-f0-9]{48}',a['blob']): return self.err(404,'Attachment not found')
            try: f=(ATTACHMENTS/a['blob']).open('rb')
            except OSError: return self.err(404,'Attachment unavailable')
            with f:
                size=a['size']; start=0; end=size-1; status=200
                preview=p=='/chat/api/preview'
                mime=raster_mime(ATTACHMENTS/a['blob'],size) if preview else 'application/octet-stream'
                if not mime: return self.err(415,'Inline preview unavailable for this file')
                ran=self.headers.get('Range')
                if ran:
                    m=re.fullmatch(r'bytes=(\d+)-(\d*)',ran)
                    if not m or size==0:
                        self.send_response(416);self.send_header('Content-Range',f'bytes */{size}');self.end_headers();return
                    start=int(m[1]);end=min(int(m[2]),size-1) if m[2] else size-1
                    if start>end:
                        self.send_response(416);self.send_header('Content-Range',f'bytes */{size}');self.end_headers();return
                    status=206
                self.send_response(status)
                self.send_header('Content-Type',mime)
                self.send_header('Content-Disposition',("inline" if preview else "attachment")+"; filename=download; filename*=UTF-8''"+urllib.parse.quote(a['name'],safe=''))
                self.send_header('Content-Length',str(max(0,end-start+1)))
                self.send_header('Cache-Control','no-store');self.send_header('X-Content-Type-Options','nosniff');self.send_header('Content-Security-Policy',"default-src 'none'; sandbox")
                self.send_header('Accept-Ranges','bytes')
                if status==206: self.send_header('Content-Range',f'bytes {start}-{end}/{size}')
                self.end_headers()
                f.seek(start);remaining=max(0,end-start+1)
                try:
                    while remaining:
                        chunk=f.read(min(1024*1024,remaining))
                        if not chunk: break
                        self.wfile.write(chunk);remaining-=len(chunk)
                except (OSError,ConnectionError): pass
            return
        if p=='/chat/api/messages':
            q=urllib.parse.parse_qs(url.query); room=q.get('room',[''])[0]
            if not allowed_room(room,user): return self.err(404,'Room not found')
            try: before=int(q.get('before',['9223372036854775807'])[0]); known_from=int(q.get('known_from',['9223372036854775807'])[0])
            except ValueError: return self.err(400,'Invalid cursor')
            with db() as c:
                if 'after' in q:
                    try:after=int(q['after'][0])
                    except ValueError:return self.err(400,'Invalid cursor')
                    if not 0<=after<9223372036854775807:return self.err(400,'Invalid cursor')
                    rows=list(reversed(c.execute('SELECT * FROM messages WHERE room=? AND id>? ORDER BY id LIMIT 100',(room,after)).fetchall()))
                else:rows=c.execute('SELECT * FROM messages WHERE room=? AND id<? ORDER BY id DESC LIMIT 100',(room,before)).fetchall()
                pinned_rows=c.execute('SELECT m.* FROM messages m JOIN pins p ON p.message=m.id WHERE m.room=? ORDER BY p.created DESC,m.id DESC',(room,)).fetchall()
                result=[]; pinned=[]
                for row,is_pinned_list in [(r,False) for r in reversed(rows)]+[(r,True) for r in pinned_rows]:
                    d=dict(row)
                    d.update(chain_meta(c,row['id']))
                    imported=c.execute('SELECT 1 FROM discord_imports WHERE message=?',(row['id'],)).fetchone()
                    if imported: d.update(origin='discord',discordReceived=row['created'])
                    delivered=c.execute('SELECT accepted FROM discord_delivery WHERE message=?',(row['id'],)).fetchone()
                    if delivered:
                        d['discordAccepted']=delivered['accepted']
                        d['discordReadCount']=c.execute('SELECT count(*) FROM discord_read WHERE message=?',(row['id'],)).fetchone()[0]
                    pin=c.execute('SELECT user,created FROM pins WHERE message=?',(row['id'],)).fetchone()
                    d['pin']=dict(pin) if pin else None
                    a=c.execute('SELECT name,size,expires,blob FROM attachments WHERE message=?',(row['id'],)).fetchone()
                    if a:
                        d['file']={'name':a['name'],'size':a['size'],'expires':a['expires'],'expired':a['expires']<=now() and not pin,'image':bool(raster_mime(ATTACHMENTS/a['blob'],a['size']))}
                    d['reactions']=[dict(x) for x in c.execute('SELECT user,emoji FROM reactions WHERE message=?',(row['id'],))]
                    (pinned if is_pinned_list else result).append(d)
                removed=[r['id'] for r in c.execute('SELECT id FROM removed_messages WHERE room=? AND id>=?',(room,known_from))]
                # Older messages already loaded by this client must reflect edits too.
                edits=[dict(r) for r in c.execute('SELECT id,body,edited,revision FROM messages WHERE room=? AND id>=? AND id<? AND edited IS NOT NULL',(room,known_from,rows[-1]['id'] if rows else before))]
                counts=receipt_counts(c,room,min(known_from,rows[-1]['id'] if rows else before))
            return self.send(200,{'messages':result,'removed':removed,'pinned':pinned,'edits':edits,'receiptCounts':counts})
        self.err(404,'Not found')
    def upload(self,user):
        # One upload at a time; bound memory and protect free disk space, not file size.
        if self.headers.get('Content-Type','').split(';')[0]!='application/octet-stream': return self.err(400,'Invalid upload content type')
        try: size=int(self.headers.get('Content-Length','-1'))
        except ValueError: return self.err(411,'Content length required')
        if size<0: return self.err(411,'Content length required')
        room=urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query).get('room',[''])[0]
        name=urllib.parse.unquote(self.headers.get('X-File-Name',''))
        name=name.replace('\\','/').split('/')[-1]
        if not allowed_room(room,user) or not name or len(name)>255 or any(ord(c)<32 or ord(c)==127 for c in name): return self.err(400,'Invalid attachment name or room')
        if not upload_lock.acquire(blocking=False): return self.err(429,'An attachment is being uploaded. Try again shortly.')
        blob=secrets.token_hex(24); tmp=ATTACHMENTS/(blob+'.part'); stored=ATTACHMENTS/blob
        try:
            purge_expired()
            with db() as c:
                if not room_available(c,room):return self.err(409,'All six private conversations are occupied')
                protected=pinned_bytes(c,room)
            if size>quota(room)-protected: return self.err(507,'The file exceeds this storage quota after pinned attachments are reserved')
            if size>shutil.disk_usage(ATTACHMENTS).free-MIN_FREE: return self.err(507,'Insufficient free disk space')
            self.connection.settimeout(120)
            remaining=size
            with tmp.open('xb') as f:
                while remaining:
                    if shutil.disk_usage(ATTACHMENTS).free<MIN_FREE+min(remaining,1024*1024): raise OSError('Disk reserve reached')
                    chunk=self.rfile.read(min(1024*1024,remaining))
                    if not chunk: raise OSError('Interrupted upload')
                    f.write(chunk);remaining-=len(chunk)
                f.flush();os.fsync(f.fileno())
            # Auth must still be valid before publishing, including key rotation.
            if self.user()!=user: return self.err(401,'SSH session expired during upload')
            # Reserve the room and quota atomically with publication. No other chat can take the slot mid-upload.
            tmp.rename(stored)
            try:
                with db() as c:
                    c.execute('BEGIN IMMEDIATE')
                    if not room_available(c,room):
                        stored.unlink(missing_ok=True)
                        return self.err(409,'All six private conversations are occupied')
                    make_space(c,size,room)
                    row=c.execute('INSERT INTO messages(room,user,body,created,reply) VALUES(?,?,?,?,NULL)',(room,user,'',now()))
                    c.execute('INSERT INTO attachments VALUES(?,?,?,?,?)',(row.lastrowid,blob,name,size,now()+FILE_TTL))
            except Exception:
                stored.unlink(missing_ok=True);raise
            return self.send(200,{'ok':True})
        except (OSError,sqlite3.Error):
            try: return self.err(507,'Upload interrupted or storage unavailable')
            except OSError: return
        finally:
            tmp.unlink(missing_ok=True);upload_lock.release()
    def do_POST(self):
        if self.headers.get('Origin')!=ORIGIN: return self.err(403,'Origin rejected')
        p=urllib.parse.urlsplit(self.path).path
        if p=='/chat/api/upload':
            user=self.user()
            if not user: return self.err(401,'SSH login required')
            return self.upload(user)
        if p=='/chat/api/avatar':
            user=self.user()
            if not user: return self.err(401,'SSH login required')
            if self.headers.get('Content-Type')!='image/png': return self.err(400,'PNG required')
            try:
                size=int(self.headers.get('Content-Length','0'))
                if not 0<size<=AVATAR_MAX: raise ValueError()
                image=clean_avatar(self.rfile.read(size))
            except (ValueError,zlib.error,struct.error): return self.err(400,'Invalid small square PNG')
            choice='custom-'+hashlib.sha256(image).hexdigest()
            with db() as c:
                c.execute('INSERT INTO avatars VALUES(?,?,?) ON CONFLICT(user) DO UPDATE SET choice=excluded.choice,image=excluded.image',(user,choice,image))
                audit_event(c,user,'Updated avatar')
            return self.send(200,{'avatar':choice})
        try: d=self.body()
        except (ValueError,TypeError): return self.err(400,'Invalid request')
        attrs='; Path=/chat/; HttpOnly; SameSite=Strict'+('; Secure' if COOKIE_SECURE else '')
        if p.startswith('/chat/api/guest/'): return self.guest_post(p,d,attrs)
        if p=='/chat/api/login':
            s=redeem(d.get('ticket'))
            if not s: return self.err(403,'Invalid or expired link. Reconnect to SSH.')
            return self.send(200,{'ok':True},cookie='btcz_chat='+s+attrs+'; Max-Age=86400')
        if p=='/chat/api/request-challenge':
            stamp=now()
            with db() as c:
                c.execute('BEGIN IMMEDIATE')
                key=funding_key(c);ip=funding_ip(self,key)
                challenge=funding_create(c,ip,stamp,key)
            if not challenge:return self.err(429,'Too many challenges. Wait 10 minutes.')
            token,chars,selected=challenge
            return self.send(200,{'token':token,'count':len(selected),'expiresIn':CAPTCHA_TTL,'image':'data:image/png;base64,'+base64.b64encode(funding_png(chars,selected)).decode('ascii')})
        if p=='/chat/api/request-submit':
            # Consume the challenge even if form validation fails. No client-side bypass.
            stamp=now()
            with db() as c:
                c.execute('BEGIN IMMEDIATE')
                key=funding_key(c);ip=funding_ip(self,key)
                status,reason=funding_validate(c,ip,stamp,key,d)
            if status!=200:return self.err(status,reason)
            if d.get('website'): return self.err(400,'Invalid request')
            limits={'name':100,'contact':200,'title':120,'destination':160,'description':4000}
            values={}
            for k,limit in limits.items():
                v=d.get(k,'')
                if not isinstance(v,str) or len(v)>limit: return self.err(400,'Invalid '+k)
                v=v.strip()
                if k!='contact' and not v: return self.err(400,'Missing '+k)
                if any(unicodedata.category(ch).startswith('C') and ch not in '\r\n\t' for ch in v): return self.err(400,'Invalid '+k)
                values[k]=v
            stream=d.get('stream'); amount=d.get('amount')
            if stream not in ROOMS[1:] or not isinstance(amount,str) or not re.fullmatch(r'[0-9]{1,10}(?:\.[0-9]{1,8})?',amount) or not 0<float(amount)<=21000000000:
                return self.err(400,'Invalid stream or BTCZ amount')
            # The loopback-only proxy overwrites X-Real-IP; global ceiling also applies.
            legacy_ip=self.headers.get('X-Real-IP',self.client_address[0])
            iphash=hashlib.sha256(REQUEST_SALT+legacy_ip.encode()).hexdigest()
            stamp=now(); rid=secrets.token_hex(8)
            with db() as c:
                c.execute('BEGIN IMMEDIATE')
                # The independent accepted-event log is not reset by deleting requests or restarting.
                if funding_count(c,'accepted',stamp,86400)>=60 or funding_count(c,'accepted',stamp,3600,ip)>=3 or c.execute('SELECT count(*) FROM requests WHERE created>?',(stamp-86400,)).fetchone()[0]>=60 or c.execute('SELECT count(*) FROM requests WHERE ip_hash=? AND created>?',(iphash,stamp-3600)).fetchone()[0]>=3:
                    return self.err(429,'Too many requests. Try again later.')
                fp=funding_duplicate_key(key,stream,values)
                if c.execute('SELECT 1 FROM funding_duplicates WHERE digest=? AND created>?',(fp,stamp-7*86400)).fetchone():
                    return self.err(409,'A matching proposal was already submitted recently. Please do not resubmit.')
                if c.execute('SELECT count(*) FROM requests WHERE room=?',('inbox',)).fetchone()[0]>=500:
                    return self.err(503,'Request inbox is full. Try again later.')
                c.execute('INSERT INTO requests VALUES(?,?,?,?,?,?,?,?,?,?,?,?)',(rid,stream,'inbox',values['name'],values['contact'],values['title'],amount,values['destination'],values['description'],stamp,stamp,iphash))
                # One server-authored notice per accepted request, in the same atomic transaction.
                c.execute('INSERT INTO messages(room,user,body,created,reply) VALUES(?,?,?,?,NULL)',('general','system:funding','New funding request submitted for '+stream+' · Pending review.',stamp))
                funding_event(c,'accepted',ip,stamp)
                c.execute('INSERT INTO funding_duplicates VALUES(?,?) ON CONFLICT(digest) DO UPDATE SET created=excluded.created',(fp,stamp))
            return self.send(201,{'reference':rid})
        user=self.user()
        if not user: return self.err(401,'SSH login required')
        if p.startswith('/chat/api/dm-ztext/'):
            room=d.get('room')
            if user not in HOLDERS or not isinstance(room,str) or room not in dm_rooms(user) or self.auth_fingerprint!=bridge_fp(user): return self.err(403,'Private conversation required')
            try: return self.send(200,bridge.dm_mutate(BRIDGE_DB,room,user,dm_rooms(user)[room],bridge_fp,p.rsplit('/',1)[-1],d.get('body'),d.get('includeReturn',False),d.get('includeReference',True)))
            except (ValueError,UnicodeError) as e: return self.err(400,str(e))
            except sqlite3.Error: return self.err(503,'Bridge storage unavailable')
        if p.startswith('/chat/api/bridge/'):
            try:
                result=bridge.mutate(BRIDGE_DB,user,self.auth_fingerprint,p.rsplit('/',1)[-1],d,bridge_users(),bridge_fp,bridge_email_ok)
                return self.send(200,result)
            except (ValueError,UnicodeError) as e: return self.err(400,str(e))
            except sqlite3.Error: return self.err(503,'Bridge storage unavailable')
        if p in ('/chat/api/request-publish','/chat/api/request-unpublish'):
            rid=d.get('id')
            if not isinstance(rid,str) or not re.fullmatch(r'[a-f0-9]{16}',rid): return self.err(400,'Invalid reference')
            with db() as c:
                c.execute('BEGIN IMMEDIATE')
                row=c.execute('SELECT * FROM requests WHERE id=?',(rid,)).fetchone()
                if not row: return self.err(404,'Request not found')
                if user not in roles(CONFIG).get(row['stream'],set()): return self.err(403,'Only authorized stream keyholders can publish')
                if p.endswith('-unpublish'):
                    c.execute('DELETE FROM public_requests WHERE request=?',(rid,))
                    audit_event(c,user,'Unpublished approval',row['stream'])
                    return self.send(200,{'ok':True})
                if not approved_request(c,row): return self.err(409,'Request must be approved in its dedicated stream')
                title=d.get('title'); summary=d.get('summary')
                if not isinstance(title,str) or not isinstance(summary,str) or not 1<=len(title.strip())<=120 or not 1<=len(summary.strip())<=3000: return self.err(400,'Invalid public text')
                for value in (title,summary):
                    if any(unicodedata.category(ch).startswith('C') and ch not in '\n\t' for ch in value): return self.err(400,'Invalid public text')
                    if re.search(r'[\w.+-]+@[\w.-]+\.[a-zA-Z]{2,}',value): return self.err(400,'Do not include email addresses in public text')
                token=secrets.token_hex(16)
                c.execute('INSERT INTO public_requests VALUES(?,?,?,?,?) ON CONFLICT(request) DO UPDATE SET title=excluded.title,summary=excluded.summary,published=excluded.published',(rid,token,title.strip(),summary.strip(),now()))
                audit_event(c,user,'Published approval',row['stream'])
                token=c.execute('SELECT token FROM public_requests WHERE request=?',(rid,)).fetchone()['token']
            return self.send(200,{'token':token})
        if p=='/chat/api/avatar-choice':
            choice=d.get('avatar')
            if not isinstance(choice,str) or not re.fullmatch(r'preset-(?:[0-9]|[12][0-9]|3[0-5])',choice): return self.err(400,'Invalid avatar')
            with db() as c:
                c.execute('INSERT INTO avatars VALUES(?,?,NULL) ON CONFLICT(user) DO UPDATE SET choice=excluded.choice,image=NULL',(user,choice))
                audit_event(c,user,'Updated avatar')
            return self.send(200,{'avatar':choice})
        if p=='/chat/api/receipts':
            room=d.get('room'); items=d.get('items')
            if not allowed_room(room,user) or not isinstance(items,list) or not 1<=len(items)<=100: return self.err(400,'Invalid receipts')
            for item in items:
                if not isinstance(item,list) or len(item)!=3 or type(item[0]) is not int or not 1<=item[0]<=9223372036854775807 or type(item[1]) is not int or not 0<=item[1]<=9223372036854775807 or type(item[2]) is not bool: return self.err(400,'Invalid receipt')
            accepted=[]
            with db() as c:
                c.execute('BEGIN IMMEDIATE')
                stamp=now()
                for mid,rev,seen in items:
                    m=c.execute('SELECT user,revision FROM messages WHERE id=? AND room=?',(mid,room)).fetchone()
                    if not m or m['user']==user or m['revision']!=rev: continue
                    c.execute('INSERT INTO message_receipts VALUES(?,?,?,?,?) ON CONFLICT(message,user) DO UPDATE SET seen=coalesce(message_receipts.seen,excluded.seen)',(mid,user,rev,stamp,stamp if seen else None))
                    accepted.append(mid)
                advance_read_marker(c,user,room)
            return self.send(200,{'accepted':accepted})
        if p=='/chat/api/contact':
            email=d.get('email'); notify=d.get('notify')
            if not isinstance(email,str) or not isinstance(notify,bool):return self.err(400,'Invalid contact')
            email=email.strip()
            if email and not valid_email(email):return self.err(400,'Enter a valid email address')
            fp=getattr(self,'auth_fingerprint',None)
            if not fp or fingerprint(KEYS,user)!=fp:return self.err(401,'Reconnect after SSH key rotation')
            with db() as c:
                c.execute('BEGIN IMMEDIATE')
                old=c.execute('SELECT * FROM emergency_contacts WHERE user=?',(user,)).fetchone()
                same=bool(old and old['email']==email and old['fp']==fp)
                if not same:c.execute('DELETE FROM contact_challenges WHERE user=?',(user,))
                if not email:c.execute('DELETE FROM emergency_contacts WHERE user=?',(user,))
                else:c.execute('INSERT INTO emergency_contacts(user,email,fp,notify,updated,verified) VALUES(?,?,?,?,?,?) ON CONFLICT(user) DO UPDATE SET email=excluded.email,fp=excluded.fp,notify=excluded.notify,updated=excluded.updated,verified=excluded.verified',(user,email,fp,int(notify),now(),old['verified'] if same else 0))
                audit_event(c,user,'Updated emergency contact')
            return self.send(200,{'ok':True})
        if p=='/chat/api/contact-send-code':
            config=smtp_config()
            if not config:return self.err(503,'SMTP delivery is not configured')
            stamp=now()
            fp=getattr(self,'auth_fingerprint',None)
            code=''.join(secrets.choice('ABCDEFGHJKLMNPQRSTUVWXYZ23456789') for _ in range(10))
            salt=secrets.token_hex(16); code_digest=hashlib.sha256((salt+code).encode()).hexdigest()
            with db() as c:
                c.execute('BEGIN IMMEDIATE')
                row=c.execute('SELECT * FROM emergency_contacts WHERE user=?',(user,)).fetchone()
                if not row or not fp or row['fp']!=fp or fingerprint(KEYS,user)!=fp:return self.err(409,'Save your email with your current SSH identity first')
                if row['verified']:return self.err(409,'This email is already verified')
                c.execute('DELETE FROM contact_code_sends WHERE created<=?',(stamp-3600,))
                c.execute('DELETE FROM contact_challenges WHERE expires<=?',(stamp,))
                recent=c.execute('SELECT created FROM contact_code_sends WHERE user=? ORDER BY created DESC',(user,)).fetchall()
                if len(recent)>=5 or (recent and recent[0]['created']>stamp-60):return self.err(429,'Please wait before requesting another verification code')
                c.execute('INSERT INTO contact_code_sends VALUES(?,?)',(user,stamp))
                c.execute('INSERT OR REPLACE INTO contact_challenges VALUES(?,?,?,?,?,?,?)',(user,row['email'],fp,salt,code_digest,stamp+600,0))
                address=row['email']
            try:send_contact_code(config,address,code)
            except (OSError,smtplib.SMTPException,ValueError):
                with db() as c:c.execute('DELETE FROM contact_challenges WHERE user=? AND digest=?',(user,code_digest))
                return self.err(502,'Unable to send code. Try again later.')
            return self.send(200,{'ok':True})
        if p=='/chat/api/contact-verify':
            code=d.get('code')
            if not isinstance(code,str):return self.err(400,'Invalid verification code')
            code=code.strip().upper()
            if not re.fullmatch(r'[A-HJ-NP-Z2-9]{10}',code):return self.err(400,'Enter the 10-character code')
            fp=getattr(self,'auth_fingerprint',None)
            with db() as c:
                c.execute('BEGIN IMMEDIATE')
                row=c.execute('SELECT * FROM emergency_contacts WHERE user=?',(user,)).fetchone()
                challenge=c.execute('SELECT * FROM contact_challenges WHERE user=?',(user,)).fetchone()
                if not row or not challenge or not fp or row['fp']!=fp or fingerprint(KEYS,user)!=fp or challenge['fp']!=fp or challenge['email']!=row['email'] or challenge['expires']<=now() or challenge['attempts']>=5:
                    return self.err(409,'No valid code. Request a new one.')
                code_digest=hashlib.sha256((challenge['salt']+code).encode()).hexdigest()
                if not secrets.compare_digest(code_digest,challenge['digest']):
                    c.execute('UPDATE contact_challenges SET attempts=attempts+1 WHERE user=?',(user,))
                    return self.err(400,'Incorrect code')
                c.execute('UPDATE emergency_contacts SET verified=1,updated=? WHERE user=?',(now(),user))
                c.execute('DELETE FROM contact_challenges WHERE user=?',(user,))
                audit_event(c,user,'Verified emergency contact')
            return self.send(200,{'ok':True})
        if p=='/chat/api/emergency-notify':
            target=d.get('user')
            if not isinstance(target,str) or target not in HOLDERS or target==user:return self.err(400,'Choose another keyholder')
            preset=d.get('preset','urgent')
            if not isinstance(preset,str):return self.err(400,'Invalid message type')
            message=d.get('message') if preset=='custom' else EMERGENCY_PRESETS.get(preset)
            if not isinstance(message,str) or not message.strip() or len(message)>1000 or any(unicodedata.category(ch).startswith('C') and ch not in '\n\r\t' for ch in message):return self.err(400,'Enter an emergency message of 1–1000 characters')
            message=message.strip()
            if not smtp_config():return self.err(503,'SMTP delivery is not configured')
            stamp=now()
            with db() as c:
                c.execute('BEGIN IMMEDIATE')
                contact=c.execute('SELECT * FROM emergency_contacts WHERE user=?',(target,)).fetchone()
                if contact_status(contact,target)!='current':return self.err(409,'Emergency contact is not verified for the current SSH key')
                rate=emergency_rate(c,user,target,stamp)
                if rate['retryAt']>stamp:
                    return self.send(429,{'error':'Email anti-flood limit reached. Please wait before retrying.','emailRate':rate,'serverTime':stamp})
                c.execute('INSERT INTO emergency_outbox(id,sender,recipient,created,status,attempts,next_try,updated,message) VALUES(?,?,?,?,?,?,?,?,?)',(secrets.token_hex(8),user,target,stamp,'pending',0,stamp,stamp,message))
                audit_event(c,user,'Queued emergency email')
            return self.send(200,{'ok':True})
        if p=='/chat/api/request-notify':
            rid=d.get('id')
            if not isinstance(rid,str) or not re.fullmatch(r'[a-f0-9]{16}',rid):return self.err(400,'Invalid reference')
            if not smtp_config():return self.err(503,'SMTP delivery is not configured')
            with db() as c:
                c.execute('BEGIN IMMEDIATE')
                request=c.execute('SELECT stream,room FROM requests WHERE id=?',(rid,)).fetchone()
                if not request:return self.err(404,'Request not found')
                if request['room']=='trash':return self.err(409,'Restore this request before notifying')
                if notice_status(c,rid):return self.err(409,'Email notice already authorized')
                recipients=[r['user'] for r in c.execute('SELECT * FROM emergency_contacts WHERE notify=1') if r['user'] in roles(CONFIG).get(request['stream'],set()) and contact_status(r,r['user'])=='current']
                if not recipients:return self.err(409,'No eligible stream contacts have enabled email notices')
                stamp=now()
                c.execute('INSERT INTO mail_authorizations VALUES(?,?,?)',(rid,user,stamp))
                c.executemany('INSERT INTO mail_outbox VALUES(?,?,?,?,?,?)',[(rid,u,'pending',0,stamp,stamp) for u in recipients])
                audit_event(c,user,'Authorized funding notice',request['room'])
            return self.send(200,{'ok':True,'queued':len(recipients)})
        if p in ('/chat/api/request-move','/chat/api/request-vote'):
            rid=d.get('id')
            if not isinstance(rid,str) or not re.fullmatch(r'[a-f0-9]{16}',rid): return self.err(400,'Invalid reference')
            with db() as c:
                c.execute('BEGIN IMMEDIATE')
                row=c.execute('SELECT * FROM requests WHERE id=?',(rid,)).fetchone()
                if not row: return self.err(404,'Request not found')
                if p.endswith('-move'):
                    target=d.get('room')
                    if target not in ('inbox','general','spam','trash',row['stream']): return self.err(400,'Choose the dedicated stream or General, Inbox, Spam or Trash')
                    if target!=row['room']:
                        c.execute('UPDATE requests SET room=?,updated=? WHERE id=?',(target,now(),rid))
                        if target!=row['stream']: c.execute('DELETE FROM public_requests WHERE request=?',(rid,))
                        c.execute('INSERT INTO request_moves(request,user,old_room,new_room,created) VALUES(?,?,?,?,?)',(rid,user,row['room'],target,now()))
                        audit_event(c,user,'Moved funding request: '+row['room']+' → '+target,target)
                else:
                    vote=d.get('vote')
                    if vote not in ('approve','reject'): return self.err(400,'Invalid vote')
                    if row['room']!=row['stream'] or user not in roles(CONFIG).get(row['stream'],set()): return self.err(403,'Only authorized stream keyholders may vote in the dedicated stream')
                    c.execute('INSERT INTO request_votes VALUES(?,?,?,?) ON CONFLICT(request,user) DO UPDATE SET vote=excluded.vote,updated=excluded.updated',(rid,user,vote,now()))
                    c.execute('UPDATE requests SET updated=? WHERE id=?',(now(),rid))
                    if vote=='reject': c.execute('DELETE FROM public_requests WHERE request=?',(rid,))
                    audit_event(c,user,'Funding vote: '+vote,row['stream'])
            return self.send(200,{'ok':True})
        if p=='/chat/api/logout':
            with db() as c: c.execute('DELETE FROM sessions WHERE token=?',(digest(session_token(self.headers.get('Cookie'))),))
            return self.send(200,{'ok':True},cookie='btcz_chat='+attrs+'; Max-Age=0')
        if p=='/chat/api/send':
            room=d.get('room'); body=d.get('body'); reply=d.get('reply')
            if not allowed_room(room,user) or not isinstance(body,str) or not 1<=len(body.strip())<=5000: return self.err(400,'Invalid message')
            with db() as c:
                c.execute('BEGIN IMMEDIATE')
                if not room_available(c,room):return self.err(409,'All six private conversations are occupied')
                if c.execute('SELECT count(*) FROM messages WHERE user=? AND created>=?',(user,now()-9)).fetchone()[0]>=10: return self.err(429,'Slow down')
                if reply is not None and (not isinstance(reply,int) or not c.execute('SELECT 1 FROM messages WHERE id=? AND room=?',(reply,room)).fetchone()): return self.err(400,'Invalid reply')
                if room not in ROOMS and attachment_usage(c,room)+len(body.strip().encode('utf-8'))>DM_STORAGE:return self.err(507,'Private conversation storage is full; remove an attachment or your own messages')
                mid=c.execute('INSERT INTO messages(room,user,body,created,reply) VALUES(?,?,?,?,?)',(room,user,body.strip(),now(),reply)).lastrowid
                emit_mentions(c,mid,user,room,body.strip())
            return self.send(200,{'ok':True})
        if p=='/chat/api/edit-message':
            mid=d.get('id'); body=d.get('body')
            if type(mid) is not int or not 1<=mid<=9223372036854775807: return self.err(400,'Invalid message ID')
            if not isinstance(body,str) or not 1<=len(body.strip())<=5000: return self.err(400,'Invalid message')
            body=body.strip()
            try: size=len(body.encode('utf-8'))
            except UnicodeEncodeError: return self.err(400,'Invalid message')
            with db() as c:
                c.execute('BEGIN IMMEDIATE')
                msg=c.execute('SELECT user,room,body,edited FROM messages WHERE id=?',(mid,)).fetchone()
                if not msg or not allowed_room(msg['room'],user): return self.err(404,'Message not found')
                if msg['user']!=user: return self.err(403,'Only the original author can edit this message')
                if c.execute('SELECT 1 FROM bridge_imports WHERE message=?',(mid,)).fetchone() or c.execute('SELECT 1 FROM mail_imports WHERE message=?',(mid,)).fetchone(): return self.err(400,'Imported messages cannot be edited')
                if c.execute('SELECT 1 FROM attachments WHERE message=?',(mid,)).fetchone(): return self.err(400,'Attachments cannot be edited')
                if body==msg['body']: return self.send(200,{'ok':True,'id':mid,'body':body,'edited':msg['edited']})
                if msg['room'] not in ROOMS and attachment_usage(c,msg['room'])-len(msg['body'].encode('utf-8'))+size>DM_STORAGE:
                    return self.err(507,'Private conversation storage is full')
                stamp=now()
                c.execute('UPDATE messages SET body=?,edited=?,revision=revision+1 WHERE id=?',(body,stamp,mid))
                c.execute('DELETE FROM message_receipts WHERE message=?',(mid,))
                emit_mentions(c,mid,user,msg['room'],body)
                audit_event(c,user,'Edited message',msg['room'])
            return self.send(200,{'ok':True,'id':mid,'body':body,'edited':stamp})
        if p=='/chat/api/delete-message':
            mid=d.get('id')
            if type(mid) is not int or not 1<=mid<=9223372036854775807: return self.err(400,'Invalid message ID')
            # Author comes from the stored message and authenticated SSH session, never the request body.
            try:
                with db() as c:
                    c.execute('BEGIN IMMEDIATE')
                    msg=c.execute('SELECT user,room FROM messages WHERE id=?',(mid,)).fetchone()
                    if not msg or not allowed_room(msg['room'],user): return self.err(404,'Message not found')
                    if msg['user']!=user: return self.err(403,'Only the original author can delete this message')
                    delete_message(c,mid)
                    audit_event(c,user,'Deleted message',msg['room'])
            except OSError:
                return self.err(507,'Could not remove attachment. Please retry.')
            return self.send(200,{'ok':True})
        if p=='/chat/api/read':
            room=d.get('room'); last=d.get('last')
            if not allowed_room(room,user) or not isinstance(last,int): return self.err(400,'Invalid read marker')
            with db() as c:
                if last and not c.execute('SELECT 1 FROM messages WHERE room=? AND id=? UNION SELECT 1 FROM removed_messages WHERE room=? AND id=?',(room,last,room,last)).fetchone(): return self.err(400,'Invalid marker')
                c.execute('INSERT INTO reads VALUES(?,?,?) ON CONFLICT(user,room) DO UPDATE SET last=max(last,excluded.last)',(user,room,last))
            return self.send(200,{'ok':True})
        if p=='/chat/api/profile':
            raw=d.get('display')
            if not isinstance(raw,str) or len(raw)>100 or any(unicodedata.category(ch).startswith('C') for ch in raw):
                return self.err(400,'Invalid display name')
            name=' '.join(unicodedata.normalize('NFKC',raw).split())
            if len(name)>32 or (name and (not any(ch.isalnum() for ch in name) or any(not (unicodedata.category(ch)[0] in 'LMN' or ch in " ._-'") for ch in name))):
                return self.err(400,'Use 1–32 characters: letters, numbers, spaces, dots, hyphens or underscores')
            normalized=name.casefold()
            labels=holder_labels()
            reserved={u.casefold() for u in HOLDERS if u!=user}|{f'k{n}' for n in HOLDERS.values()}|{unicodedata.normalize('NFKC',label).casefold() for u,label in labels.items() if u!=user}
            if normalized in reserved: return self.err(409,'This name is reserved for a keyholder identity')
            try:
                with db() as c:
                    if not name or normalized==user.casefold(): c.execute('DELETE FROM profiles WHERE user=?',(user,))
                    else: c.execute('INSERT INTO profiles VALUES(?,?,?) ON CONFLICT(user) DO UPDATE SET display=excluded.display,normalized=excluded.normalized',(user,name,normalized))
                    audit_event(c,user,'Updated display name')
            except sqlite3.IntegrityError: return self.err(409,'Display name already in use')
            return self.send(200,{'ok':True,'display':name if name and normalized!=user.casefold() else labels[user]})
        if p=='/chat/api/pin':
            mid=d.get('id'); pin=d.get('pin')
            if not isinstance(mid,int) or not isinstance(pin,bool): return self.err(400,'Invalid pin request')
            with db() as c:
                c.execute('BEGIN IMMEDIATE')
                msg=c.execute('SELECT room FROM messages WHERE id=?',(mid,)).fetchone()
                if not msg or not allowed_room(msg['room'],user): return self.err(404,'Message not found')
                existing=c.execute('SELECT 1 FROM pins WHERE message=?',(mid,)).fetchone()
                if pin and not existing:
                    a=c.execute('SELECT expires FROM attachments WHERE message=?',(mid,)).fetchone()
                    if a and a['expires']<=now(): return self.err(410,'File has expired')
                    c.execute('INSERT INTO pins VALUES(?,?,?)',(mid,user,now()))
                    audit_event(c,user,'Pinned message',msg['room'])
                elif not pin and existing:
                    c.execute('DELETE FROM pins WHERE message=?',(mid,))
                    audit_event(c,user,'Unpinned message',msg['room'])
                    c.execute('UPDATE attachments SET expires=? WHERE message=?',(now()+FILE_TTL,mid))
            return self.send(200,{'ok':True})
        if p=='/chat/api/react':
            mid=d.get('id'); emoji=d.get('emoji')
            if not isinstance(mid,int) or emoji not in ('👍','❤️','😂','🎉','🔥','👀','✅','🚀','🙏','🤝'): return self.err(400,'Invalid reaction')
            with db() as c:
                c.execute('BEGIN IMMEDIATE')
                msg=c.execute('SELECT room FROM messages WHERE id=?',(mid,)).fetchone()
                if not msg or not allowed_room(msg['room'],user): return self.err(404,'Message not found')
                if c.execute('SELECT 1 FROM reactions WHERE message=? AND user=? AND emoji=?',(mid,user,emoji)).fetchone(): c.execute('DELETE FROM reactions WHERE message=? AND user=? AND emoji=?',(mid,user,emoji))
                else: c.execute('INSERT INTO reactions VALUES(?,?,?)',(mid,user,emoji))
            return self.send(200,{'ok':True})
        self.err(404,'Not found')
if __name__=='__main__':
    # Clean interrupted transfers left after a process crash.
    for p in ATTACHMENTS.glob('*.part'): p.unlink(missing_ok=True)
    with db() as c:
        known={r['blob'] for r in c.execute('SELECT blob FROM attachments')}
    for p in ATTACHMENTS.iterdir():
        if re.fullmatch(r'[a-f0-9]{48}',p.name) and p.name not in known: p.unlink(missing_ok=True)
    hide_legacy_bridge_codes()
    threading.Thread(target=janitor,daemon=True).start()
    threading.Thread(target=mail_worker,daemon=True).start()
    threading.Thread(target=reply_worker,daemon=True).start()
    threading.Thread(target=bridge_worker,daemon=True).start()
    threading.Thread(target=smtp_monitor,daemon=True).start()
    threading.Thread(target=backup_monitor,daemon=True).start()
    import discord_api
    try: discord_api.start(db, DATA, HOLDERS, holder_labels, chain_meta, delete_message, discord_contact)
    except (OSError, sqlite3.Error): print("Discord link unavailable; main chat remains active.", flush=True)
    http.server.ThreadingHTTPServer(('0.0.0.0',int(os.getenv('PORT','3010'))),Handler).serve_forever()
