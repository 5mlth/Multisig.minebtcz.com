"""Chat-only guests. Never alter identity.py, SSH users or signer roles."""
import hashlib, re, secrets, time, sqlite3

def now(): return int(time.time())
def digest(s): return hashlib.sha256(s.encode()).hexdigest()

def init(c):
    c.executescript("""
    CREATE TABLE IF NOT EXISTS guests(user TEXT PRIMARY KEY, name TEXT NOT NULL, normalized TEXT UNIQUE NOT NULL, fp TEXT NOT NULL, active INTEGER NOT NULL, joined INTEGER, first_message INTEGER);
    CREATE TABLE IF NOT EXISTS guest_invites(token TEXT PRIMARY KEY, user TEXT NOT NULL, expires INTEGER NOT NULL);
    CREATE TABLE IF NOT EXISTS guest_sessions(token TEXT PRIMARY KEY, user TEXT NOT NULL, fp TEXT NOT NULL, expires INTEGER NOT NULL);
    """)

def issue(c,name,ttl=86400):
    if not isinstance(name,str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 ._-]{0,31}",name): raise ValueError('Use 1–32 letters, digits, spaces, dots, underscores or hyphens')
    if not 60<=ttl<=7*86400: raise ValueError('Invitation duration must be 60 seconds to 7 days')
    if c.execute('SELECT count(*) FROM guests WHERE active=1').fetchone()[0]>=100: raise ValueError('Guest limit reached')
    user='guest-'+secrets.token_hex(8); token=secrets.token_urlsafe(32)
    c.execute('INSERT INTO guests VALUES(?,?,?,?,1,NULL,NULL)',(user,name,name.casefold(),secrets.token_hex(32)))
    c.execute('INSERT INTO guest_invites VALUES(?,?,?)',(digest(token),user,now()+ttl))
    return user,token

def reissue(c,user,ttl=86400):
    if not 60<=ttl<=7*86400: raise ValueError('Invalid duration')
    if not c.execute('SELECT 1 FROM guests WHERE user=? AND active=1',(user,)).fetchone(): raise ValueError('Guest unavailable')
    token=secrets.token_urlsafe(32)
    c.execute('DELETE FROM guest_invites WHERE user=?',(user,))
    c.execute('DELETE FROM guest_sessions WHERE user=?',(user,))
    c.execute('INSERT INTO guest_invites VALUES(?,?,?)',(digest(token),user,now()+ttl))
    return token

def redeem(c,token):
    if not isinstance(token,str) or not re.fullmatch(r'[A-Za-z0-9_-]{43}',token): return None
    row=c.execute('SELECT g.* FROM guest_invites i JOIN guests g ON g.user=i.user WHERE i.token=? AND i.expires>? AND g.active=1',(digest(token),now())).fetchone()
    if not row:return None
    c.execute('DELETE FROM guest_invites WHERE token=?',(digest(token),))
    c.execute('UPDATE guests SET joined=COALESCE(joined,?), first_message=COALESCE(first_message,(SELECT COALESCE(max(id),0)+1 FROM messages)) WHERE user=?',(now(),row['user']))
    session=secrets.token_urlsafe(32)
    c.execute('DELETE FROM guest_sessions WHERE expires<=?',(now(),))
    c.execute('INSERT INTO guest_sessions VALUES(?,?,?,?)',(digest(session),row['user'],row['fp'],now()+30*86400))
    return session

def auth(c,raw):
    m=re.search(r'(?:^|;\s*)btcz_guest=([A-Za-z0-9_-]{43})(?:;|$)',raw or '')
    if not m:return None
    return c.execute('SELECT g.* FROM guest_sessions s JOIN guests g ON g.user=s.user AND g.fp=s.fp WHERE s.token=? AND s.expires>? AND g.active=1 AND g.joined IS NOT NULL',(digest(m[1]),now())).fetchone()

def revoke(c,user):
    if not c.execute('UPDATE guests SET active=0 WHERE user=? AND active=1',(user,)).rowcount: raise ValueError('Guest unavailable')
    c.execute('DELETE FROM guest_invites WHERE user=?',(user,))
    c.execute('DELETE FROM guest_sessions WHERE user=?',(user,))
