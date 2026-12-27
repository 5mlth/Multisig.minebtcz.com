"""Private bridge queue. No wallet RPC is available to the web process."""
import sqlite3, time, secrets, re, hashlib, unicodedata, json
from contextlib import contextmanager

def now(): return int(time.time())
def digest(s): return hashlib.sha256(s.encode()).hexdigest()
def clean(s,limit=280):
    if not isinstance(s,str): raise ValueError('Invalid message')
    s=s.strip()
    if not s or len(s.encode('utf-8'))>limit or any(unicodedata.category(c).startswith('C') and c not in '\n\t' for c in s):
        raise ValueError(f'Message must contain 1–{limit} UTF-8 bytes')
    return s
# Control memos must never become chat messages. Accept a wrapped prefix and
# CRLF, but require the exact 128-bit hexadecimal token.
def parse_reply(s):
    m=re.fullmatch(r'BTCZ-REPLY[ \t\n]+([a-fA-F0-9]{32})(?:[ \t]*\n([\s\S]*))?',s.strip())
    return (m[1].lower(),(m[2] or '').strip()) if m else None

def is_code_only(s):
    return bool(re.fullmatch(r'BTCZ-REPLY\s+(?:[0-9a-fA-F]{32}|\[private code\])',s.strip()))

def inbox_verified(c,row,fp):
    return bool(row and fp and row['fp']==fp and row['inbox'] and row['status'] in ('ready','inbox-only') and c.execute(
        'SELECT 1 FROM verified_inboxes v JOIN inboxes i ON i.address=v.inbox AND i.user=v.user AND i.fp=v.fp WHERE v.user=? AND v.fp=? AND v.inbox=? AND i.active=1',
        (row['user'],fp,row['inbox'])).fetchone())

def address(s):
    return isinstance(s,str) and bool(re.fullmatch(r'zs1[023456789acdefghjklmnpqrstuvwxyz]{75}',s))
def redact(s):
    s=re.sub(r'(?i)zs1[023456789acdefghjklmnpqrstuvwxyz]{75}', '[private address]',s)
    return re.sub(r'(?i)\b[0-9a-f]{32}\b','[private code]',s)

@contextmanager
def db(path):
    c=sqlite3.connect(path,timeout=10); c.row_factory=sqlite3.Row
    try:
        with c: yield c
    finally: c.close()

def init(path):
    with db(path) as c:
        c.executescript("""
        PRAGMA journal_mode=WAL;
        CREATE TABLE IF NOT EXISTS contacts(user TEXT PRIMARY KEY, fp TEXT NOT NULL, destination TEXT NOT NULL, inbox TEXT, status TEXT NOT NULL, updated INTEGER NOT NULL, challenge TEXT);
        CREATE TABLE IF NOT EXISTS invoices(id TEXT PRIMARY KEY,sender TEXT NOT NULL,sender_fp TEXT NOT NULL,recipient TEXT NOT NULL,recipient_fp TEXT NOT NULL,destination TEXT NOT NULL,inbox TEXT NOT NULL,body TEXT NOT NULL,email INTEGER NOT NULL,created INTEGER NOT NULL,status TEXT NOT NULL,payment TEXT,amount INTEGER NOT NULL,fee INTEGER NOT NULL,opid TEXT,txid TEXT,reply_hash TEXT,reply_until INTEGER,email_state TEXT NOT NULL DEFAULT 'none');
        CREATE TABLE IF NOT EXISTS inbound(id TEXT PRIMARY KEY,user TEXT NOT NULL,fp TEXT NOT NULL,txid TEXT NOT NULL,body TEXT NOT NULL,status TEXT NOT NULL,auth TEXT,created INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS identities(user TEXT PRIMARY KEY,fp TEXT,seen INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS health(id INTEGER PRIMARY KEY CHECK(id=1),seen INTEGER NOT NULL,amount INTEGER NOT NULL,fee INTEGER NOT NULL,confirmations INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS inboxes(address TEXT PRIMARY KEY,user TEXT NOT NULL,fp TEXT NOT NULL,active INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS receive_health(id INTEGER PRIMARY KEY CHECK(id=1),seen INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS direct_codes(hash TEXT PRIMARY KEY,user TEXT NOT NULL,fp TEXT NOT NULL,inbox TEXT NOT NULL,expires INTEGER NOT NULL,created INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS verified_inboxes(user TEXT NOT NULL,fp TEXT NOT NULL,inbox TEXT NOT NULL,verified INTEGER NOT NULL,PRIMARY KEY(user,fp,inbox));
        CREATE TABLE IF NOT EXISTS bridge_migrations(name TEXT PRIMARY KEY);
        CREATE TABLE IF NOT EXISTS invoice_payment_tracking(id TEXT PRIMARY KEY,received INTEGER NOT NULL,confirmations INTEGER,required INTEGER NOT NULL,txids TEXT NOT NULL,updated INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS invoice_recovery(id TEXT PRIMARY KEY, payment TEXT NOT NULL, original_fee INTEGER NOT NULL, approved INTEGER NOT NULL, consumed INTEGER);
        CREATE TABLE IF NOT EXISTS discord_refunds(id TEXT PRIMARY KEY,destination TEXT NOT NULL,total INTEGER NOT NULL,fee INTEGER NOT NULL,status TEXT NOT NULL,created INTEGER NOT NULL,updated INTEGER NOT NULL,txid TEXT,confirmations INTEGER,reason TEXT);
        CREATE TABLE IF NOT EXISTS invoice_diagnostics(id TEXT PRIMARY KEY, reason TEXT NOT NULL, updated INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS invoice_send_tracking(id TEXT PRIMARY KEY,confirmations INTEGER,updated INTEGER NOT NULL);
        """)
        dm_init(c)
        cols={r['name'] for r in c.execute('PRAGMA table_info(inbound)')}
        if 'chain_state' not in cols: c.execute("ALTER TABLE inbound ADD COLUMN chain_state TEXT NOT NULL DEFAULT 'legacy'")
        if 'confirmations' not in cols: c.execute("ALTER TABLE inbound ADD COLUMN confirmations INTEGER")
        c.execute('CREATE INDEX IF NOT EXISTS inbound_txid ON inbound(txid)')
        # Existing codes may already have appeared in screenshots or been
        # received as code-only memos. Require a fresh private challenge.
        migrated=c.execute("INSERT OR IGNORE INTO bridge_migrations VALUES('one-time-inbox-verification')").rowcount
        if migrated:
            c.execute('DELETE FROM direct_codes')
            for row in c.execute("SELECT id,body FROM inbound WHERE body LIKE 'BTCZ-REPLY%'").fetchall():
                if is_code_only(row['body']): c.execute("UPDATE inbound SET status='control',body='' WHERE id=?",(row['id'],))

def current(row,fp):
    return bool(row and fp and row['fp']==fp and row['status']=='ready' and row['inbox'])

def private_invoices(c,user,fp):
    rows=c.execute("""SELECT i.id,i.recipient,i.created,i.status,i.payment,i.amount,i.fee,i.txid,i.email_state,
        p.received,p.confirmations AS payment_confirmations,p.required AS payment_required,p.txids AS payment_txids,p.updated AS payment_updated,
        s.confirmations AS send_confirmations,s.updated AS send_updated,d.reason AS review_reason
        FROM invoices i LEFT JOIN invoice_payment_tracking p ON p.id=i.id
        LEFT JOIN invoice_send_tracking s ON s.id=i.id
        LEFT JOIN invoice_diagnostics d ON d.id=i.id
        WHERE i.sender=? AND i.sender_fp=? ORDER BY i.created DESC LIMIT 30""",(user,fp))
    for row in rows:
        r=dict(row)
        r['payment_txids']=json.loads(r['payment_txids'] or '[]')
        yield r

def contact_registration(row,fp):
    # Report only public status flags; never expose another holder's address.
    if not row or row['status']=='disabled': return 'missing'
    if not (row['destination'] or row['inbox'] or row['status']=='pending'): return 'missing'
    if not fp or row['fp']!=fp: return 'reconfirm'
    if row['status']=='invalid': return 'invalid'
    if row['status']=='inbox-only': return 'inbox-only'
    return 'registered'

def state(path,user,fp,holders,get_fp):
    with db(path) as c:
        h=c.execute('SELECT * FROM health WHERE id=1').fetchone()
        rx=c.execute('SELECT seen FROM receive_health WHERE id=1').fetchone()
        own=c.execute('SELECT * FROM contacts WHERE user=? AND fp=?',(user,fp)).fetchone()
        contacts={r['user']:r for r in c.execute('SELECT * FROM contacts')}
        return {'online':bool(h and now()-h['seen']<90),'receiving':bool(rx and now()-rx['seen']<30),'confirmations':h['confirmations'] if h else None,
                'own':{**{k:own[k] for k in ('destination','inbox','status')},'verified':inbox_verified(c,own,fp)} if own else None,
                'contacts':[{'user':u,'ready':current(contacts.get(u),get_fp(u)),'verified':inbox_verified(c,contacts.get(u),get_fp(u)),'registration':contact_registration(contacts.get(u),get_fp(u))} for u in holders],
                'invoices':list(private_invoices(c,user,fp)),
                'inbound':[dict(r) for r in c.execute("SELECT id,txid,body,created FROM inbound WHERE user=? AND fp=? AND status='quarantine' ORDER BY created DESC LIMIT 50",(user,fp))]}

def mutate(path,user,fp,route,d,holders,get_fp,email_ok):
    stamp=now()
    with db(path) as c:
        c.execute('BEGIN IMMEDIATE')
        if route=='contact':
            dest=d.get('destination','')
            if not isinstance(dest,str) or (dest and not address(dest)): raise ValueError('Enter a BitcoinZ Sapling zs address')
            old=c.execute('SELECT * FROM contacts WHERE user=?',(user,)).fetchone()
            if old and old['fp']==fp and old['destination']==dest and old['status'] in ('pending','ready','inbox-only') and not d.get('rotate') and not d.get('disable'): return {'ok':True}
            if old and stamp-old['updated']<30: raise ValueError('Wait 30 seconds before updating again')
            disable=d.get('disable') is True
            keep=old['inbox'] if old and old['fp']==fp and not disable and not d.get('rotate') and old['status']!='disabled' else None
            if not keep:
                c.execute('UPDATE inboxes SET active=0 WHERE user=?',(user,))
                c.execute('DELETE FROM direct_codes WHERE user=?',(user,))
                c.execute('DELETE FROM verified_inboxes WHERE user=?',(user,))
            c.execute('INSERT OR REPLACE INTO contacts(user,fp,destination,inbox,status,updated) VALUES(?,?,?,?,?,?)',(user,fp,dest,keep,'disabled' if disable else 'pending',stamp))
            return {'ok':True}
        if route=='code':
            row=c.execute("SELECT * FROM contacts WHERE user=? AND fp=? AND inbox IS NOT NULL AND status!='disabled'",(user,fp)).fetchone()
            if not row: raise ValueError('Create your private inbox first')
            if inbox_verified(c,row,fp): raise ValueError('This private inbox is already verified')
            c.execute('DELETE FROM direct_codes WHERE expires<=?',(stamp,))
            if c.execute('SELECT count(*) FROM direct_codes WHERE user=? AND created>?',(user,stamp-3600)).fetchone()[0]>=10: raise ValueError('Code limit reached')
            token=secrets.token_hex(16)
            c.execute('INSERT INTO direct_codes VALUES(?,?,?,?,?,?)',(digest(token),user,fp,row['inbox'],stamp+86400,stamp))
            return {'prefix':'BTCZ-REPLY '+token,'expires':stamp+86400}
        if route=='invoice':
            target=d.get('user'); email=d.get('email',False)
            if not isinstance(target,str) or target not in holders or target==user or type(email) is not bool: raise ValueError('Invalid recipient')
            body=clean(d.get('body'))
            if email and not email_ok(target): raise ValueError('Recipient email is unavailable')
            row=c.execute('SELECT * FROM contacts WHERE user=?',(target,)).fetchone()
            if not current(row,get_fp(target)): raise ValueError('Recipient has no active Z contact')
            h=c.execute('SELECT * FROM health WHERE id=1').fetchone()
            if not h or stamp-h['seen']>=90: raise ValueError('Bridge is offline')
            if c.execute('SELECT count(*) FROM invoices WHERE sender=? AND created>?',(user,stamp-3600)).fetchone()[0]>=6 or c.execute('SELECT count(*) FROM invoices WHERE recipient=? AND created>?',(target,stamp-3600)).fetchone()[0]>=6: raise ValueError('Hourly limit reached')
            ref=secrets.token_hex(16)
            c.execute('INSERT INTO invoices(id,sender,sender_fp,recipient,recipient_fp,destination,inbox,body,email,created,status,amount,fee,email_state) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)',(ref,user,fp,target,row['fp'],row['destination'],row['inbox'],body,email,stamp,'allocating',h['amount']+h['fee'],h['fee'],'waiting' if email else 'none'))
            return {'id':ref}
        if route=='inbound':
            ref=d.get('id'); decision=d.get('decision')
            if not isinstance(ref,str) or decision not in ('approve','dismiss'): raise ValueError('Invalid decision')
            r=c.execute("UPDATE inbound SET status=?,auth=? WHERE id=? AND user=? AND fp=? AND status='quarantine'",('approved' if decision=='approve' else 'dismissed','owner-approved' if decision=='approve' else None,ref,user,fp))
            if not r.rowcount: raise ValueError('Message unavailable')
            return {'ok':True}
        raise ValueError('Unknown action')

# One permanent pair of private receiving addresses; no automatic spending.
DM_PREFIX='BTCZ-DM '
DM_BYTES=512-len(DM_PREFIX)-32-1
DM_TTL=7*86400
DM_RETURN_MARK='\nBTCZ-DM-RETURN '
DM_RETURN_BYTES=DM_BYTES-len(DM_RETURN_MARK)-78-1-len(DM_PREFIX)-32

def dm_init(c):
    c.executescript("""
    CREATE TABLE IF NOT EXISTS dm_pairs(room TEXT PRIMARY KEY,a TEXT NOT NULL,b TEXT NOT NULL,afp TEXT NOT NULL,bfp TEXT NOT NULL,created INTEGER NOT NULL);
    CREATE TABLE IF NOT EXISTS dm_addresses(room TEXT NOT NULL,user TEXT NOT NULL,address TEXT NOT NULL UNIQUE,PRIMARY KEY(room,user));
    CREATE TABLE IF NOT EXISTS dm_refs(hash TEXT PRIMARY KEY,room TEXT NOT NULL,sender TEXT NOT NULL,recipient TEXT NOT NULL,created INTEGER NOT NULL,expires INTEGER NOT NULL,amount INTEGER NOT NULL,body_hash TEXT,used TEXT);
    CREATE TABLE IF NOT EXISTS dm_payments(id TEXT PRIMARY KEY,refhash TEXT NOT NULL UNIQUE,room TEXT NOT NULL,sender TEXT NOT NULL,recipient TEXT NOT NULL,memo TEXT NOT NULL,amount INTEGER NOT NULL,fee INTEGER NOT NULL,required INTEGER NOT NULL,created INTEGER NOT NULL,status TEXT NOT NULL,payment TEXT UNIQUE,received INTEGER NOT NULL DEFAULT 0,confirmed INTEGER NOT NULL DEFAULT 0,opid TEXT,txid TEXT);
    CREATE TABLE IF NOT EXISTS dm_return_refs(hash TEXT PRIMARY KEY,original TEXT NOT NULL UNIQUE,reply TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS dm_return_delivery(id TEXT PRIMARY KEY,address TEXT NOT NULL,prefix TEXT NOT NULL,expires INTEGER NOT NULL);
    CREATE INDEX IF NOT EXISTS dm_refs_room ON dm_refs(room,sender,created);
    CREATE TABLE IF NOT EXISTS dm_observations(id TEXT PRIMARY KEY,room TEXT NOT NULL,recipient TEXT NOT NULL,txid TEXT NOT NULL,output_index INTEGER,amount INTEGER,chain_state TEXT NOT NULL,confirmations INTEGER,created INTEGER NOT NULL,updated INTEGER NOT NULL,issue TEXT NOT NULL);
    CREATE INDEX IF NOT EXISTS dm_observations_room ON dm_observations(room,created);
    CREATE TABLE IF NOT EXISTS dm_scan_state(address TEXT PRIMARY KEY,checked INTEGER NOT NULL,result TEXT NOT NULL,n INTEGER NOT NULL);
    CREATE TABLE IF NOT EXISTS dm_delivery(id TEXT PRIMARY KEY,room TEXT NOT NULL,user TEXT NOT NULL,peer TEXT NOT NULL,fp TEXT NOT NULL,peer_fp TEXT NOT NULL,txid TEXT NOT NULL,body TEXT NOT NULL,status TEXT NOT NULL,created INTEGER NOT NULL,chain_state TEXT NOT NULL,confirmations INTEGER);
    """)

def dm_pair(c,room,user,peer,get_fp,create=False):
    a,b=sorted((user,peer))
    afp,bfp=get_fp(a),get_fp(b)
    if not afp or not bfp: raise ValueError('Both SSH identities must be registered')
    row=c.execute('SELECT * FROM dm_pairs WHERE room=?',(room,)).fetchone()
    if row and (row['a'],row['b'],row['afp'],row['bfp'])!=(a,b,afp,bfp):
        raise ValueError('Private inbox locked after SSH key rotation. Operator review required.')
    if not row and create:
        c.execute('INSERT INTO dm_pairs VALUES(?,?,?,?,?,?)',(room,a,b,afp,bfp,now()))
        row=c.execute('SELECT * FROM dm_pairs WHERE room=?',(room,)).fetchone()
    return row

def dm_state(path,room,user,peer,get_fp):
    with db(path) as c:
        pair=dm_pair(c,room,user,peer,get_fp)
        addresses={r['user']:r['address'] for r in c.execute('SELECT * FROM dm_addresses WHERE room=?',(room,))} if pair else {}
        h=c.execute('SELECT * FROM health WHERE id=1').fetchone()
        rx=c.execute('SELECT * FROM receive_health WHERE id=1').fetchone()
        online=bool(h and rx and now()-h['seen']<90 and now()-rx['seen']<30)
        history=[dict(r) for r in c.execute("""
            SELECT o.created,o.amount,o.txid,o.chain_state,o.confirmations,o.updated  AS updated,
                   o.recipient,COALESCE(d.status,o.issue) AS delivery_status
            FROM dm_observations o LEFT JOIN dm_delivery d ON d.id=o.id WHERE o.room=?
            UNION ALL
            SELECT d.created,NULL,d.txid,d.chain_state,d.confirmations,NULL,d.peer,d.status
            FROM dm_delivery d WHERE d.room=? AND NOT EXISTS(SELECT 1 FROM dm_observations o WHERE o.id=d.id)
            ORDER BY created DESC LIMIT 30""",(room,room))] if pair else []
        for item in history:
            item['direction']='incoming' if item.pop('recipient')==user else 'peer-inbox'
        scans=[]
        for who,addr in addresses.items():
            row=c.execute('SELECT checked,result,n FROM dm_scan_state WHERE address=?',(addr,)).fetchone()
            scans.append({'direction':'incoming' if who==user else 'peer-inbox',**(dict(row) if row else {'checked':None,'result':'waiting','n':0})})
        returns=[dict(r) for r in c.execute('SELECT x.address,x.prefix,x.expires,d.created,r.amount FROM dm_return_delivery x JOIN dm_delivery d ON d.id=x.id JOIN dm_refs r ON r.used=d.id WHERE d.room=? AND d.peer=? AND x.expires>? ORDER BY d.created DESC LIMIT 10',(room,user,now()))]
        payments=[dict(r) for r in c.execute('SELECT id,created,amount,fee,required,status,payment,received,confirmed,txid FROM dm_payments WHERE room=? AND sender=? ORDER BY created DESC LIMIT 15',(room,user))]
        return {'returns':returns,'returnLimit':DM_RETURN_BYTES,'payments':payments,'created':bool(pair),'own':addresses.get(user),'destination':addresses.get(peer),'online':online,
                'amount':h['amount'] if h else None,'fee':h['fee'] if h else None,'limit':DM_BYTES,'history':history,'scans':scans}

def dm_mutate(path,room,user,peer,get_fp,route,body=None,include_return=False,include_reference=True):
    with db(path) as c:
        c.execute('BEGIN IMMEDIATE')
        pair=dm_pair(c,room,user,peer,get_fp,create=route=='create')
        if route=='create': return {'ok':True}
        if not pair: raise ValueError('Create the private inbox first')
        h=c.execute('SELECT * FROM health WHERE id=1').fetchone()
        rx=c.execute('SELECT * FROM receive_health WHERE id=1').fetchone()
        if not h or not rx or now()-h['seen']>=90 or now()-rx['seen']>=30: raise ValueError('Z-Text is offline')
        dest=c.execute('SELECT address FROM dm_addresses WHERE room=? AND user=?',(room,peer)).fetchone()
        if not dest or not c.execute('SELECT 1 FROM dm_addresses WHERE room=? AND user=?',(room,user)).fetchone(): raise ValueError('Private inbox is being prepared')
        if route not in ('payment','reply','transparent'): raise ValueError('Invalid action')
        if type(include_return) is not bool or type(include_reference) is not bool: raise ValueError('Invalid memo option')
        if route=='payment' and not include_return and not include_reference:
            body=clean(body,512)
            if re.search(r'(?im)^\s*BTCZ-',body): raise ValueError('Reserved message prefix')
            return {'address':dest['address'],'amount':h['amount'],'fee':h['fee'],'memo':body,'expires':None,'limit':512,'plain':True}
        count=c.execute('SELECT count(*) FROM dm_refs WHERE room=? AND sender=? AND created>?',(room,user,now()-60)).fetchone()[0]
        if count>=5: raise ValueError('Wait a minute before creating another reference')
        if type(include_return) is not bool: raise ValueError('Invalid return option')
        if route=='reply': include_return=False
        body=clean(body,DM_RETURN_BYTES if include_return else DM_BYTES) if route in ('payment','transparent') else None
        if body and re.search(r'(?im)^\s*BTCZ-',body): raise ValueError('Reserved message prefix')
        token=secrets.token_hex(16); stamp=now()
        prefix=DM_PREFIX+token+'\n'
        c.execute('INSERT INTO dm_refs VALUES(?,?,?,?,?,?,?,?,NULL)',(digest(token),room,user,peer,stamp,stamp+DM_TTL,h['amount'],digest(body) if body else None))
        suffix=''
        if include_return:
            own=c.execute('SELECT address FROM dm_addresses WHERE room=? AND user=?',(room,user)).fetchone()['address']
            reverse=secrets.token_hex(16)
            c.execute('INSERT INTO dm_refs VALUES(?,?,?,?,?,?,?,?,NULL)',(digest(reverse),room,peer,user,stamp,stamp+DM_TTL,h['amount'],None))
            suffix=DM_RETURN_MARK+own+'\n'+DM_PREFIX+reverse
            c.execute('INSERT INTO dm_return_refs VALUES(?,?,?)',(digest(reverse),digest(token),suffix))
        if route=='transparent':
            if c.execute("SELECT 1 FROM dm_payments WHERE room=? AND sender=? AND status IN ('allocating','awaiting','partial','confirming','dispatching','submitted','manual-review')",(room,user)).fetchone():
                raise ValueError('Resolve the previous transparent payment first')
            ref=secrets.token_hex(16)
            c.execute("INSERT INTO dm_payments(id,refhash,room,sender,recipient,memo,amount,fee,required,created,status) VALUES(?,?,?,?,?,?,?,?,?,?,?)",(ref,digest(token),room,user,peer,prefix+body+suffix,h['amount']+h['fee'],h['fee'],h['confirmations'],stamp,'allocating'))
            return {'id':ref}
        return {'address':dest['address'],'amount':h['amount'],'fee':h['fee'],'memo':prefix+(body or '')+suffix,'expires':stamp+DM_TTL,'limit':DM_BYTES}
