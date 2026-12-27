"""Independent wallet worker. Never expose the RPC to HTTP clients."""
import os, sys, json, urllib.request, urllib.error, base64, time, secrets, re, hashlib, pathlib, fcntl, threading
from decimal import Decimal
from bridge_store import db, init, now, digest, address, clean, redact, parse_reply, inbox_verified

PATH=pathlib.Path(os.getenv('BRIDGE_DATA','/data'))/'bridge.sqlite'
def fp(u):
    with db(PATH) as c:
        r=c.execute('SELECT fp FROM identities WHERE user=? AND seen>?',(u,now()-30)).fetchone()
        return r['fp'] if r else None
def sats(value):
    n=Decimal(str(value))*100000000
    if not n.is_finite() or n!=n.to_integral_value() or n<0: raise ValueError('Invalid RPC amount')
    return int(n)
def btc(n): return float(Decimal(n)/100000000)
NATIVE_FEE=1000
class RPCError(RuntimeError):
    def __init__(self,method,error):
        self.code=error.get('code') if isinstance(error,dict) else None
        message=error.get('message','') if isinstance(error,dict) else ''
        self.reason='invalid-fee' if self.code==-8 and isinstance(message,str) and ('Small transaction amount' in message or 'greater than the sum of outputs' in message) else 'rpc-rejected'
        super().__init__('RPC rejected '+method)

def diagnostic(c,ref,reason):
    c.execute('INSERT OR REPLACE INTO invoice_diagnostics VALUES(?,?,?)',(ref,reason,now()))

def configured_fee():
    # Native BTCZ 2.3.1 default is 1000 zatoshis. Older bridge configs used 10000.
    if int(os.getenv('BRIDGE_FEE_SATS','1000'))!=NATIVE_FEE:
        print('Using native default fee: 1000 sats; legacy/custom BRIDGE_FEE_SATS ignored.',flush=True)
    return NATIVE_FEE

class RPC:
    def __init__(self,host,port,user,password):
        if not re.fullmatch(r'[A-Za-z0-9.-]+',host) or not user or not password: raise ValueError('Missing RPC configuration')
        self.url=f'http://{host}:{int(port)}'
        self.auth='Basic '+base64.b64encode(f'{user}:{password}'.encode()).decode()
    def __call__(self,method,*args):
        req=urllib.request.Request(self.url,data=json.dumps({'jsonrpc':'1.0','id':'bridge','method':method,'params':args}).encode(),headers={'Authorization':self.auth,'Content-Type':'application/json'})
        try:
            with urllib.request.urlopen(req,timeout=90) as response: data=json.load(response,parse_float=Decimal)
        except urllib.error.HTTPError as e:
            try: data=json.loads(e.read(65536),parse_float=Decimal)
            except Exception: raise RuntimeError('RPC HTTP error') from None
            if isinstance(data,dict) and data.get('error'): raise RPCError(method,data['error']) from None
            raise RuntimeError('RPC HTTP error') from None
        if data.get('error'): raise RPCError(method,data['error'])
        return data['result']

def record_payment(ref,coins,pay,conf,review_only=False):
    eligible=[x for x in coins if x.get('address')==pay and x.get('spendable',True)]
    total=sum(sats(x['amount']) for x in eligible)
    confirmed=sum(sats(x['amount']) for x in eligible if x.get('confirmations',0)>=conf)
    txids=sorted({x['txid'].lower() for x in eligible if isinstance(x.get('txid'),str) and re.fullmatch(r'[a-fA-F0-9]{64}',x['txid'])})
    with db(PATH) as c:
        c.execute('BEGIN IMMEDIATE')
        if review_only and not c.execute("SELECT 1 FROM invoices WHERE id=? AND txid IS NULL AND (status='manual-review' OR (status='refund-pending' AND EXISTS(SELECT 1 FROM discord_refunds r WHERE r.id=invoices.id AND r.status IN ('requested','approved'))))",(ref,)).fetchone(): return total,confirmed
        c.execute('INSERT OR REPLACE INTO invoice_payment_tracking VALUES(?,?,?,?,?,?)',
            (ref,total,min((x.get('confirmations',0) for x in eligible),default=None),conf,json.dumps(txids[:30]),now()))
    return total,confirmed

def recovery_check(rpc,r,coins,conf):
    # Historical incident-specific recovery is not part of a fresh deployment.
    raise ValueError("Legacy recovery unavailable in the public distribution")

def allocate_dm(rpc):
    with db(PATH) as c:
        pairs=c.execute("SELECT * FROM dm_pairs").fetchall()
    for p in pairs:
        if fp(p['a'])!=p['afp'] or fp(p['b'])!=p['bfp']: continue
        for u in (p['a'],p['b']):
            with db(PATH) as c:
                if c.execute('SELECT 1 FROM dm_addresses WHERE room=? AND user=?',(p['room'],u)).fetchone(): continue
            addr=rpc('z_getnewaddress','sapling')
            if not address(addr): raise ValueError('Invalid private inbox')
            v=rpc('z_validateaddress',addr)
            if not v.get('isvalid') or v.get('type')!='sapling' or not v.get('ismine'): raise ValueError('Private inbox is not owned')
            with db(PATH) as c:
                c.execute('BEGIN IMMEDIATE')
                if c.execute('SELECT 1 FROM inboxes WHERE address=?',(addr,)).fetchone() or c.execute('SELECT 1 FROM dm_addresses WHERE address=?',(addr,)).fetchone():
                    raise ValueError('Wallet returned a reused address')
                c.execute('INSERT OR IGNORE INTO dm_addresses VALUES(?,?,?)',(p['room'],u,addr))

def dm_note_sats(note):
    for k in ('amount','value'):
        if note.get(k) is not None: return sats(note[k])
    for k in ('amountZat','valueZat'):
        n=note.get(k)
        if type(n) is int and n>=0: return n
    raise ValueError('Missing output amount')

def record_dm(inbox,tx,note,index,chain,confirmations):
    if not re.fullmatch(r'[a-fA-F0-9]{64}',tx): return
    body=memo_body(note)
    if not body: return
    key='dm:'+digest(tx.lower()+':'+inbox['address']+':'+str(index))
    with db(PATH) as c:
        c.execute('BEGIN IMMEDIATE')
        previous=c.execute('SELECT 1 FROM dm_delivery WHERE id=?',(key,)).fetchone()
        if previous:
            c.execute('UPDATE dm_delivery SET chain_state=?,confirmations=? WHERE id=?',(chain,confirmations,key)); return
        match=re.fullmatch(r'BTCZ-DM ([0-9a-f]{32})\n([\s\S]+)',body)
        if not match:
            # A dedicated pair address determines the conversation, not the
            # sender's identity. Plain memos never consume or bypass a code.
            if re.search(r'(?im)^\s*BTCZ-',body): return
            try:
                paid=dm_note_sats(note)
                msg=clean(body,512)
            except (ValueError,ArithmeticError,TypeError): return
            if paid<1: return
            pair=c.execute('SELECT * FROM dm_pairs WHERE room=?',(inbox['room'],)).fetchone()
            if not pair or inbox['user'] not in (pair['a'],pair['b']): return
            ids={pair['a']:pair['afp'],pair['b']:pair['bfp']}
            recipient=inbox['user']
            sender=pair['b'] if recipient==pair['a'] else pair['a']
            for u,f in ids.items():
                if not c.execute('SELECT 1 FROM identities WHERE user=? AND fp=? AND seen>?',(u,f,now()-30)).fetchone(): return
            if not c.execute('SELECT 1 FROM dm_addresses WHERE address=? AND room=? AND user=?',(inbox['address'],inbox['room'],recipient)).fetchone(): return
            c.execute('INSERT INTO dm_delivery VALUES(?,?,?,?,?,?,?,?,?,?,?,?)',
                (key,inbox['room'],sender,recipient,ids[sender],ids[recipient],tx.lower(),'[External Z-Text · unverified] '+redact(msg),'approved',now(),chain,confirmations))
            return
        token_hash=digest(match[1])
        reverse=c.execute('SELECT * FROM dm_return_refs WHERE original=?',(token_hash,)).fetchone()
        shared=c.execute('SELECT * FROM dm_return_refs WHERE hash=?',(token_hash,)).fetchone()
        content=match[2]
        if reverse:
            if not content.endswith(reverse['reply']): return
            content=content[:-len(reverse['reply'])]
        if shared:
            # A return reference is shared with the original sender, so it
            # must never be presented as SSH authentication.
            if not c.execute('SELECT 1 FROM dm_refs WHERE hash=? AND used IS NOT NULL',(shared['original'],)).fetchone(): return
        try:
            msg=clean(content,471)
            paid=dm_note_sats(note)
        except (ValueError,ArithmeticError,TypeError): return
        if msg.startswith('BTCZ-') or '\nBTCZ-DM' in msg: return
        ref=c.execute('SELECT * FROM dm_refs WHERE hash=? AND room=? AND recipient=? AND used IS NULL AND expires>?',(digest(match[1]),inbox['room'],inbox['user'],now())).fetchone()
        if not ref or paid<ref['amount'] or (ref['body_hash'] and ref['body_hash']!=digest(msg)): return
        # Keep invoice outputs exact; direct wallet payments may overpay.
        if paid!=ref['amount'] and c.execute('SELECT 1 FROM dm_payments WHERE refhash=?',(ref['hash'],)).fetchone(): return
        pair=c.execute('SELECT * FROM dm_pairs WHERE room=?',(ref['room'],)).fetchone()
        if not pair or {pair['a'],pair['b']}!={ref['sender'],ref['recipient']}: return
        ids={pair['a']:pair['afp'],pair['b']:pair['bfp']}
        for u,f in ids.items():
            if not c.execute('SELECT 1 FROM identities WHERE user=? AND fp=? AND seen>?',(u,f,now()-30)).fetchone(): return
        if not c.execute('SELECT 1 FROM dm_addresses WHERE address=? AND room=? AND user=?',(inbox['address'],ref['room'],ref['recipient'])).fetchone(): return
        c.execute('INSERT INTO dm_delivery VALUES(?,?,?,?,?,?,?,?,?,?,?,?)',(key,ref['room'],ref['sender'],ref['recipient'],ids[ref['sender']],ids[ref['recipient']],tx.lower(),('[External reply · unverified] ' if shared else '')+redact(msg),'approved',now(),chain,confirmations))
        c.execute('UPDATE dm_refs SET used=? WHERE hash=?',(key,ref['hash']))
        if reverse:
            suffix=reverse['reply'].split('\n')
            addr=suffix[1].removeprefix('BTCZ-DM-RETURN ')
            prefix=suffix[2]+'\n'
            c.execute('INSERT INTO dm_return_delivery VALUES(?,?,?,?)',(key,addr,prefix,ref['expires']))

def process_dm_payments(rpc,amount,fee,conf):
    with db(PATH) as c:
        jobs=c.execute("SELECT * FROM dm_payments WHERE status IN ('allocating','awaiting','partial','confirming','dispatching','submitted') ORDER BY created LIMIT 30").fetchall()
    for r in jobs:
        ref,status=r['id'],r['status']
        def mark(state):
            with db(PATH) as c: c.execute('UPDATE dm_payments SET status=? WHERE id=?',(state,ref))
        if status=='dispatching': mark('manual-review'); continue
        if status=='submitted':
            result=rpc('z_getoperationstatus',[r['opid']])
            if not result: mark('manual-review'); continue
            op=result[0]
            if op.get('status') in ('success','failed','cancelled'):
                tx=op.get('result',{}).get('txid','')
                ok=op['status']=='success' and bool(re.fullmatch(r'[a-fA-F0-9]{64}',tx))
                with db(PATH) as c:
                    c.execute("UPDATE dm_payments SET status=?,txid=?,memo='' WHERE id=?",('sent' if ok else 'manual-review',tx if ok else None,ref))
            continue
        with db(PATH) as c:
            pair=c.execute('SELECT * FROM dm_pairs WHERE room=?',(r['room'],)).fetchone()
            dest=c.execute('SELECT address FROM dm_addresses WHERE room=? AND user=?',(r['room'],r['recipient'])).fetchone()
        if not pair or not dest or {pair['a'],pair['b']}!={r['sender'],r['recipient']} or fp(pair['a'])!=pair['afp'] or fp(pair['b'])!=pair['bfp'] or r['amount']!=amount+fee or r['fee']!=fee or r['required']!=conf: mark('manual-review'); continue
        if status=='allocating':
            pay=rpc('getnewaddress')
            if not isinstance(pay,str) or not re.fullmatch(r't1[1-9A-HJ-NP-Za-km-z]{33}',pay): raise ValueError('Invalid invoice address')
            with db(PATH) as c:
                c.execute('BEGIN IMMEDIATE')
                if c.execute('SELECT 1 FROM invoices WHERE payment=?',(pay,)).fetchone() or c.execute('SELECT 1 FROM dm_payments WHERE payment=?',(pay,)).fetchone(): raise ValueError('Reused invoice address')
                c.execute("UPDATE dm_payments SET payment=?,status='awaiting' WHERE id=?",(pay,ref))
            continue
        pay=r['payment']
        v=rpc('validateaddress',pay)
        if not v.get('isvalid') or not v.get('ismine') or not pay.startswith('t1'): mark('manual-review'); continue
        coins=[x for x in rpc('listunspent',0,9999999,[pay]) if x.get('address')==pay and x.get('spendable') is True]
        total=sum(sats(x['amount']) for x in coins)
        confirmed=sum(sats(x['amount']) for x in coins if x.get('confirmations',0)>=conf)
        with db(PATH) as c:
            c.execute('UPDATE dm_payments SET received=?,confirmed=? WHERE id=?',(total,confirmed,ref))
        if now()-r['created']>86400: mark('manual-review' if total else 'expired'); continue
        if total!=r['amount'] or confirmed!=total:
            mark('manual-review' if total>r['amount'] else 'awaiting' if not total else 'partial' if total<r['amount'] else 'confirming'); continue
        v=rpc('z_validateaddress',dest['address'])
        if not v.get('isvalid') or not v.get('ismine') or v.get('type')!='sapling': mark('manual-review'); continue
        if fp(pair['a'])!=pair['afp'] or fp(pair['b'])!=pair['bfp']: mark('manual-review'); continue
        if not r['memo'].startswith('BTCZ-DM ') or len(r['memo'].encode())>512: mark('manual-review'); continue
        with db(PATH) as c:
            c.execute('BEGIN IMMEDIATE')
            if not c.execute("UPDATE dm_payments SET status='dispatching' WHERE id=? AND status IN ('awaiting','partial','confirming')",(ref,)).rowcount: continue
        try:
            op=rpc('z_sendmany',pay,[{'address':dest['address'],'amount':btc(amount),'memo':r['memo'].encode().hex()}],conf,btc(fee))
            if not isinstance(op,str) or not op.startswith('opid-'): raise ValueError('Unknown operation')
        except Exception: mark('manual-review'); continue
        with db(PATH) as c: c.execute("UPDATE dm_payments SET status='submitted',opid=? WHERE id=?",(op,ref))

def contact_memo(r,token,stamp):
    # Discord contact replies go to the recipient's existing General inbox.
    # Ordinary plain-text arrivals there are inbox-associated, not authenticated.
    # Keep legacy private references for non-Discord callers, and keep the
    # invoice's internal dispatch marker even when no reference is disclosed.
    memo=f"{r['sender']}: {clean(r['body'])}\nReply to {r['inbox']}"
    if re.fullmatch(r'discord:[0-9]{15,22}',r['sender']):
        memo+="\nReply with your message only (shared General chat)."
        until=None
    else:
        memo+=f"\nBTCZ-REPLY {token}\nPut this code on the first line, then your reply."
        until=stamp+30*86400
    if len(memo.encode('utf-8'))>512: raise ValueError('Memo too long')
    return memo,until

def process(rpc,amount,fee,conf):
    stamp=now()
    with db(PATH) as c:
        contacts=c.execute("SELECT * FROM contacts WHERE status='pending' LIMIT 6").fetchall()
    for r in contacts:
        if fp(r['user'])!=r['fp']: continue
        v=rpc('z_validateaddress',r['destination']) if r['destination'] else {}
        valid=bool(v.get('isvalid') and v.get('type')=='sapling' and not v.get('ismine'))
        inbox=r['inbox'] or (rpc('z_getnewaddress','sapling') if valid or not r['destination'] else None)
        if inbox and not address(inbox): raise ValueError('Unexpected wallet address')
        with db(PATH) as c:
            c.execute('BEGIN IMMEDIATE')
            changed=c.execute("UPDATE contacts SET inbox=?,status=? WHERE user=? AND fp=? AND updated=? AND status='pending'",(inbox,'ready' if valid else 'inbox-only' if inbox and not r['destination'] else 'invalid',r['user'],r['fp'],r['updated']))
            if inbox and changed.rowcount:
                if c.execute('SELECT 1 FROM dm_addresses WHERE address=?',(inbox,)).fetchone(): raise ValueError('Wallet reused a conversation inbox')
                old=c.execute('SELECT user,fp,active FROM inboxes WHERE address=?',(inbox,)).fetchone()
                if old and (old['user']!=r['user'] or old['fp']!=r['fp'] or not old['active']): raise ValueError('Wallet repeated a retired or foreign inbox')
                c.execute('INSERT OR IGNORE INTO inboxes VALUES(?,?,?,1)',(inbox,r['user'],r['fp']))
    with db(PATH) as c:
        jobs=c.execute("SELECT i.*,a.id AS recovery_id FROM invoices i LEFT JOIN invoice_recovery a ON a.id=i.id AND a.consumed IS NULL WHERE i.status IN ('allocating','awaiting','partial','confirming','submitted','dispatching') OR (i.status='manual-review' AND a.id IS NOT NULL) ORDER BY i.created LIMIT 100").fetchall()
    for r in jobs:
        ref=r['id']; status=r['status']; recovering=status=='manual-review' and bool(r['recovery_id'])
        job_amount=9001 if recovering else amount
        job_fee=NATIVE_FEE if recovering else fee
        if status=='dispatching':
            # RPC may have accepted a send before the worker died. Never resubmit.
            with db(PATH) as c: c.execute("UPDATE invoices SET status='manual-review' WHERE id=?",(ref,))
            continue
        if status=='submitted':
            result=rpc('z_getoperationstatus',[r['opid']])
            if not result: 
                with db(PATH) as c:
                    c.execute("UPDATE invoices SET status='manual-review' WHERE id=?",(ref,)); diagnostic(c,ref,'operation-unavailable')
                continue
            op=result[0]
            if op.get('status') in ('success','failed','cancelled'):
                tx=op.get('result',{}).get('txid','')
                good=op['status']=='success' and bool(re.fullmatch('[a-fA-F0-9]{64}',tx))
                with db(PATH) as c:
                    c.execute('UPDATE invoices SET status=?,txid=? WHERE id=?',('sent' if good else 'manual-review',tx if good else None,ref))
                    if not good: diagnostic(c,ref,'operation-failed')
            continue
        with db(PATH) as c: contact=c.execute('SELECT * FROM contacts WHERE user=?',(r['recipient'],)).fetchone()
        if not fp(r['sender']) or not fp(r['recipient']): continue
        if (not contact or fp(r['sender'])!=r['sender_fp'] or fp(r['recipient'])!=r['recipient_fp'] or contact['fp']!=r['recipient_fp'] or contact['status']!='ready' or contact['inbox']!=r['inbox'] or contact['destination']!=r['destination'] or r['amount']!=job_amount+job_fee or (not recovering and r['fee']!=fee)):
            with db(PATH) as c:
                c.execute("UPDATE invoices SET status='manual-review' WHERE id=?",(ref,))
                if recovering:
                    c.execute("UPDATE invoice_recovery SET consumed=? WHERE id=? AND consumed IS NULL",(now(),ref)); diagnostic(c,ref,'recovery-contact-changed')
            continue
        if status=='allocating':
            pay=rpc('getnewaddress')
            if not isinstance(pay,str) or not re.fullmatch(r't1[1-9A-HJ-NP-Za-km-z]{33}',pay): raise ValueError('Unexpected transparent address')
            with db(PATH) as c:
                if c.execute('SELECT 1 FROM dm_payments WHERE payment=?',(pay,)).fetchone() or c.execute('SELECT 1 FROM invoices WHERE payment=?',(pay,)).fetchone(): raise ValueError('Wallet reused an invoice address')
                c.execute("UPDATE invoices SET payment=?,status='awaiting' WHERE id=?",(pay,ref))
            continue
        if not recovering and stamp-r['created']>86400:
            with db(PATH) as c: c.execute("UPDATE invoices SET status='expired' WHERE id=?",(ref,))
            continue
        pay=r['payment']
        v=rpc('validateaddress',pay)
        if not v.get('isvalid') or not v.get('ismine') or not pay.startswith('t1'): raise ValueError('Payment address is not owned')
        coins=rpc('listunspent',0,9999999,[pay])
        total,confirmed=record_payment(ref,coins,pay,conf)
        if recovering:
            try: recovery_check(rpc,r,coins,conf)
            except Exception:
                with db(PATH) as c:
                    c.execute('UPDATE invoice_recovery SET consumed=? WHERE id=? AND consumed IS NULL',(now(),ref))
                    diagnostic(c,ref,'recovery-check-failed')
                print('Recovery preflight rejected; no send attempted.',flush=True)
                continue
        if total!=r['amount'] or confirmed!=total:
            state='manual-review' if total>r['amount'] else 'awaiting' if total==0 else 'partial' if total<r['amount'] else 'confirming'
            with db(PATH) as c: c.execute('UPDATE invoices SET status=? WHERE id=?',(state,ref))
            continue
        if fp(r['sender'])!=r['sender_fp'] or fp(r['recipient'])!=r['recipient_fp']: continue
        token=secrets.token_hex(16)
        memo,reply_until=contact_memo(r,token,stamp)
        with db(PATH) as c:
            c.execute('BEGIN IMMEDIATE')
            active=c.execute('SELECT * FROM contacts WHERE user=?',(r['recipient'],)).fetchone()
            if not active or active['status']!='ready' or active['fp']!=r['recipient_fp'] or active['destination']!=r['destination'] or active['inbox']!=r['inbox']: continue
            if recovering:
                if not c.execute('UPDATE invoice_recovery SET consumed=? WHERE id=? AND payment=? AND original_fee=10000 AND consumed IS NULL',(now(),ref,pay)).rowcount: continue
            c.execute("UPDATE invoices SET status='dispatching',fee=?,reply_hash=?,reply_until=? WHERE id=?",(job_fee,digest(token),reply_until,ref))
            c.execute('DELETE FROM invoice_diagnostics WHERE id=?',(ref,))
        try:
            op=rpc('z_sendmany',pay,[{'address':r['destination'],'amount':btc(job_amount),'memo':memo.encode().hex()}],conf,btc(job_fee))
            if not isinstance(op,str) or not op.startswith('opid-'): raise ValueError('Unknown operation')
        except Exception as e:
            reason=e.reason if isinstance(e,RPCError) else 'dispatch-uncertain'
            with db(PATH) as c:
                c.execute("UPDATE invoices SET status='manual-review' WHERE id=?",(ref,)); diagnostic(c,ref,reason)
            print('Payment dispatch:',reason,flush=True)
            continue
        with db(PATH) as c: c.execute("UPDATE invoices SET status='submitted',opid=? WHERE id=?",(op,ref))
    with db(PATH) as c:
        c.execute('INSERT OR REPLACE INTO health VALUES(1,?,?,?,?)',(now(),amount,fee,conf))

def track_sent(rpc):
    # Read-only monitoring, independent from dispatch.
    with db(PATH) as c:
        rows=c.execute("""SELECT i.id,i.txid FROM invoices i
            LEFT JOIN invoice_send_tracking s ON i.id=s.id
            WHERE i.status='sent' AND i.txid IS NOT NULL
            AND (s.updated IS NULL OR s.updated<=? - CASE WHEN s.confirmations>=6 THEN 290 ELSE 0 END)
            ORDER BY COALESCE(s.updated,0) LIMIT 8""",(now()-10,)).fetchall()
    for r in rows:
        if not re.fullmatch(r'[a-fA-F0-9]{64}',r['txid']): continue
        try:
            info=rpc('gettransaction',r['txid'])
            n=info.get('confirmations')
            if type(n) is not int: n=None
        except Exception:
            try:
                n=rpc('getrawtransaction',r['txid'],1).get('confirmations')
                if type(n) is not int: n=None
            except Exception: n=None
        with db(PATH) as c:
            c.execute('INSERT OR REPLACE INTO invoice_send_tracking VALUES(?,?,?)',(r['id'],n,now()))

# Reception is independent of payment processing and never calls spending RPCs.
def memo_body(note):
    raw=note.get('memo','')
    try:
        if isinstance(raw,str) and raw and len(raw)<=1024:
            return clean(bytes.fromhex(raw).rstrip(b'\0').decode('utf-8').replace('\r\n','\n').replace('\r','\n'),512)
        if isinstance(note.get('memoStr'),str):
            return clean(note['memoStr'].replace('\r\n','\n').replace('\r','\n'),512)
    except (ValueError,UnicodeError): pass
    return None

def record_note(inbox,tx,note,index,chain,confirmations):
    if not re.fullmatch(r'[a-fA-F0-9]{64}',tx): return
    body=memo_body(note)
    if not body or body.upper().startswith('BTCZ-DM'): return
    tx=tx.lower()
    raw=note.get('memo','')
    key=digest(tx+':'+inbox['address']+':'+str(index))
    legacy=digest(tx+':'+inbox['address']+':'+str(raw))
    with db(PATH) as c:
        c.execute('BEGIN IMMEDIATE')
        active=c.execute('SELECT 1 FROM inboxes i JOIN identities u ON u.user=i.user AND u.fp=i.fp WHERE i.address=? AND i.user=? AND i.fp=? AND i.active=1 AND u.seen>?',(inbox['address'],inbox['user'],inbox['fp'],now()-30)).fetchone()
        if not active: return
        row=c.execute('SELECT id FROM inbound WHERE id IN (?,?)',(key,legacy)).fetchone()
        if row:
            c.execute('UPDATE inbound SET chain_state=?,confirmations=? WHERE id=?',(chain,confirmations,row['id']))
            return
        contact=c.execute('SELECT * FROM contacts WHERE user=?',(inbox['user'],)).fetchone()
        auth='inbox-verified' if inbox_verified(c,contact,inbox['fp']) else 'inbox-associated'
        control=parse_reply(body)
        status='approved'
        # Rate limit chat traffic, but do not allow a flood to prevent
        # a valid one-time setup challenge from being consumed.
        if control:
            token,body=control
            candidate=c.execute("SELECT id FROM invoices WHERE recipient=? AND recipient_fp=? AND inbox=? AND status='sent' AND reply_hash=? AND reply_until>?",(inbox['user'],inbox['fp'],inbox['address'],digest(token),now())).fetchone()
            direct=c.execute('SELECT hash FROM direct_codes WHERE hash=? AND user=? AND fp=? AND inbox=? AND expires>?',(digest(token),inbox['user'],inbox['fp'],inbox['address'],now())).fetchone()
            if direct:
                c.execute('INSERT OR IGNORE INTO verified_inboxes VALUES(?,?,?,?)',(inbox['user'],inbox['fp'],inbox['address'],now()))
                c.execute('DELETE FROM direct_codes WHERE user=? AND fp=? AND inbox=?',(inbox['user'],inbox['fp'],inbox['address']))
            if candidate:
                c.execute('UPDATE invoices SET reply_hash=NULL WHERE id=?',(candidate['id'],))
            if candidate or direct: auth='reply-code'
            else: body=''; status='control'
            if not body: status='control'
        elif body.startswith('BTCZ-REPLY'):
            # Malformed control frames never enter General or reveal tokens.
            body=''; status='control'
        if status=='approved' and c.execute("SELECT count(*) FROM inbound WHERE user=? AND created>? AND status!='control'",(inbox['user'],now()-60)).fetchone()[0]>=30:
            if not control: return
            body=''; status='control'
        if status=='control' and auth!='reply-code' and c.execute("SELECT count(*) FROM inbound WHERE user=? AND created>? AND status='control'",(inbox['user'],now()-60)).fetchone()[0]>=30: return
        c.execute("INSERT INTO inbound(id,user,fp,txid,body,status,auth,created,chain_state,confirmations) VALUES(?,?,?,?,?,?,?,?,?,?)",(key,inbox['user'],inbox['fp'],tx,redact(body),status,auth,now(),chain,confirmations))

def output_index(note):
    for k in ('output','outindex','outputIndex','outputindex','outIndex','index'):
        n=note.get(k)
        if type(n) is int and n>=0: return n
    return None

def observe_dm(inbox,tx,note,index,chain,confirmations):
    """Wallet-proven receipt, independent of a memo or payment reference."""
    if not isinstance(tx,str) or not re.fullmatch(r'[a-fA-F0-9]{64}',tx): return
    tx=tx.lower()
    try: amount=dm_note_sats(note)
    except (ValueError,ArithmeticError,TypeError): amount=None
    unresolved='dm-unknown:'+digest(tx+':'+inbox['address'])
    key='dm:'+digest(tx+':'+inbox['address']+':'+str(index)) if index is not None else unresolved
    body=memo_body(note)
    issue='missing-output-index' if index is None else 'no-text-memo' if not body else 'amount-unavailable' if amount is None else 'memo-not-imported'
    if index is not None and chain in ('mempool','confirmed'):
        record_dm(inbox,tx,note,index,chain,confirmations)
    stamp=now()
    created=note.get('blocktime') or note.get('time')
    if type(created) is not int or created<=0 or created>stamp: created=stamp
    with db(PATH) as c:
        if index is not None: c.execute('DELETE FROM dm_observations WHERE id=?',(unresolved,))
        elif c.execute("SELECT 1 FROM dm_observations WHERE room=? AND recipient=? AND txid=? AND output_index IS NOT NULL",(inbox['room'],inbox['user'],tx)).fetchone(): return
        c.execute("""INSERT INTO dm_observations VALUES(?,?,?,?,?,?,?,?,?,?,?)
         ON CONFLICT(id) DO UPDATE SET amount=COALESCE(excluded.amount,dm_observations.amount),
           chain_state=excluded.chain_state,confirmations=excluded.confirmations,
           updated=excluded.updated,issue=excluded.issue""",
          (key,inbox['room'],inbox['user'],tx,index,amount,chain,confirmations,created,stamp,issue))

def private_wallet_scan(rpc,private,mempool):
    # Check every permanent pair inbox even if no invoice or reference exists.
    cache={}
    for addr,inbox in private.items():
        count=0
        try:
            try: notes=rpc('z_listreceivedbyaddress',addr,0)
            except RPCError: notes=rpc('z_listreceivedbyaddress',addr,1)
            if not isinstance(notes,list): raise ValueError('Unexpected wallet result')
            for note in notes:
                if not isinstance(note,dict): continue
                tx=note.get('txid','')
                if not isinstance(tx,str) or not re.fullmatch(r'[a-fA-F0-9]{64}',tx): continue
                tx=tx.lower()
                n=note.get('confirmations')
                if type(n) is not int:
                    if tx not in cache:
                        try: cache[tx]=rpc('gettransaction',tx).get('confirmations')
                        except Exception: cache[tx]=None
                    n=cache[tx]
                chain='confirmed' if type(n) is int and n>0 else 'mempool' if tx in mempool else 'not-seen' if type(n) is int else 'unknown'
                observe_dm(inbox,tx,note,output_index(note),chain,n if chain=='confirmed' else 0 if chain=='mempool' else None)
                count+=1
            result='ok'
        except Exception:
            result='error'
        with db(PATH) as c: c.execute('INSERT OR REPLACE INTO dm_scan_state VALUES(?,?,?,?)',(addr,now(),result,count))
    # Recheck tracked receipts missing from the current wallet list, without
    # interpreting a failed RPC as a zero-confirmation transaction.
    with db(PATH) as c:
        rows=c.execute("""SELECT DISTINCT txid FROM dm_observations WHERE updated<? AND chain_state NOT IN ('unknown','not-seen')
                           UNION SELECT DISTINCT txid FROM dm_delivery WHERE created>? AND confirmations IS NULL""",(now()-30,now()-7*86400)).fetchall()
    for row in rows:
        tx=row['txid']
        try:
            n=0 if tx in mempool else rpc('gettransaction',tx).get('confirmations')
            if type(n) is not int: continue
        except Exception: continue
        chain='confirmed' if n>0 else 'mempool' if tx in mempool else 'not-seen'
        n=n if n>0 else 0 if chain=='mempool' else None
        with db(PATH) as c:
            c.execute('UPDATE dm_observations SET chain_state=?,confirmations=?,updated=? WHERE txid=?',(chain,n,now(),tx))
            c.execute('UPDATE dm_delivery SET chain_state=?,confirmations=? WHERE txid=?',(chain,n,tx))

def reception(rpc,scan_confirmed=False):
    with db(PATH) as c:
        inboxes={r['address']:dict(r) for r in c.execute('SELECT i.* FROM inboxes i JOIN identities u ON u.user=i.user AND u.fp=i.fp WHERE i.active=1 AND u.seen>?',(now()-30,))}
        private={r['address']:dict(r) for r in c.execute('SELECT d.* FROM dm_addresses d JOIN dm_pairs p ON p.room=d.room JOIN identities a ON a.user=p.a AND a.fp=p.afp JOIN identities b ON b.user=p.b AND b.fp=p.bfp WHERE a.seen>? AND b.seen>?',(now()-30,now()-30))}
    mempool=rpc('getrawmempool')
    if not isinstance(mempool,list): raise ValueError('Unexpected mempool')
    mempool={tx.lower() for tx in mempool if isinstance(tx,str) and re.fullmatch(r'[a-fA-F0-9]{64}',tx)}
    if scan_confirmed: private_wallet_scan(rpc,private,mempool)
    # Retry not-yet-wallet-visible transactions on later cycles. Rotate through
    # large mempools instead of permanently starving transactions beyond a cap.
    with db(PATH) as c:
        tracked={r['txid'] for r in c.execute("SELECT DISTINCT txid FROM inbound WHERE chain_state='mempool'")}
    pending=sorted(mempool) if private else sorted(mempool-tracked) if inboxes else []
    cursor=getattr(reception,'cursor',0)
    if pending:
        cursor%=len(pending)
        batch=(pending[cursor:]+pending[:cursor])[:100]
        reception.cursor=cursor+len(batch)
    else: batch=[]
    for tx in batch:
        try: view=rpc('z_viewtransaction',tx)
        except Exception: continue
        for note in view.get('outputs',[]) if isinstance(view,dict) else []:
            if not isinstance(note,dict) or note.get('type','sapling')!='sapling': continue
            inbox=inboxes.get(note.get('address')) if note.get('outgoing') is False else None
            index=output_index(note)
            if inbox and index is not None: record_note(inbox,tx,note,index,'mempool',0)
            dm=private.get(note.get('address'))
            if dm: observe_dm(dm,tx,note,index,'mempool',0)
    # A previously visible transaction may disappear (mined, eviction, reorg).
    # A missing mempool entry alone is not evidence of rejection.
    with db(PATH) as c:
        waiting=c.execute("SELECT DISTINCT txid FROM inbound WHERE chain_state IN ('mempool','not-seen')").fetchall()
    for row in waiting:
        tx=row['txid']
        if tx in mempool:
            with db(PATH) as c: c.execute("UPDATE inbound SET chain_state='mempool',confirmations=0 WHERE txid=? AND chain_state='not-seen'",(tx,))
            continue
        try:
            v=rpc('gettransaction',tx)
            n=v.get('confirmations',0)
            if type(n) is not int: n=0
        except Exception: n=0
        with db(PATH) as c:
            c.execute("UPDATE inbound SET chain_state=?,confirmations=? WHERE txid=? AND chain_state IN ('mempool','not-seen')",('confirmed' if n>0 else 'not-seen',min(6,n) if n>0 else None,tx))
    if not scan_confirmed: return
    # Independently recover notes mined while offline (and update confirmations).
    with db(PATH) as c:
        cache={r['txid']:6 for r in c.execute("SELECT DISTINCT txid FROM inbound WHERE chain_state='confirmed' AND confirmations>=6")}
    for addr,inbox in inboxes.items():
        notes=rpc('z_listreceivedbyaddress',addr,1)
        for note in notes:
            tx=note.get('txid','')
            if not isinstance(tx,str) or not re.fullmatch(r'[a-fA-F0-9]{64}',tx): continue
            tx=tx.lower()
            index=output_index(note)
            if index is None: continue
            if tx not in cache:
                try:
                    n=rpc('gettransaction',tx).get('confirmations',1)
                    cache[tx]=min(6,max(1,n)) if type(n) is int else 1
                except Exception: cache[tx]=1
            record_note(inbox,tx,note,index,'confirmed',cache[tx])
    # Recheck recent confirmed transactions for reorgs, including notes that
    # have disappeared from the wallet's confirmed list.
    with db(PATH) as c:
        recent=c.execute("SELECT DISTINCT txid FROM inbound WHERE chain_state='confirmed' AND confirmations<6 AND created>?",(now()-7*86400,)).fetchall()
    for row in recent:
        tx=row['txid']
        if tx in cache: continue
        try:
            n=rpc('gettransaction',tx).get('confirmations',0)
            if type(n) is not int: continue
        except Exception: continue
        state='confirmed' if n>0 else 'mempool' if tx in mempool else 'not-seen'
        with db(PATH) as c: c.execute('UPDATE inbound SET chain_state=?,confirmations=? WHERE txid=?',(state,min(6,n) if n>0 else 0 if state=='mempool' else None,tx))

def receive_loop(rpc,ready):
    last=0; heartbeat=0
    while True:
        try:
            if not ready.is_set():
                time.sleep(1); continue
            scan=now()-last>=15
            reception(rpc,scan)
            if scan: last=now()
            if now()-heartbeat>=5:
                with db(PATH) as c: c.execute('INSERT OR REPLACE INTO receive_health VALUES(1,?)',(now(),))
                heartbeat=now()
        except Exception as e:
            print('Reception cycle unavailable:',type(e).__name__,flush=True)
            with db(PATH) as c: c.execute('DELETE FROM receive_health')
        time.sleep(1)

def track_review(rpc,conf):
    with db(PATH) as c:
        rows=c.execute("SELECT i.id,i.payment FROM invoices i LEFT JOIN invoice_payment_tracking t ON i.id=t.id WHERE (i.status='manual-review' OR (i.status='refund-pending' AND EXISTS(SELECT 1 FROM discord_refunds r WHERE r.id=i.id AND r.status IN ('requested','approved')))) AND i.payment IS NOT NULL AND i.txid IS NULL ORDER BY COALESCE(t.updated,0) LIMIT 8").fetchall()
    for r in rows:
        try:
            coins=rpc('listunspent',0,9999999,[r['payment']])
            record_payment(r['id'],coins,r['payment'],conf,review_only=True)
        except Exception:
            print('Review payment tracking unavailable.',flush=True)

def refund_review(ref,reason):
    with db(PATH) as c:
        c.execute("UPDATE discord_refunds SET status='review',reason=?,updated=? WHERE id=? AND status IN ('approved','broadcasting','broadcasted','refunded')",(reason,now(),ref))

def process_refunds(rpc,conf):
    """Only operator-approved transfers; exactly the confirmed invoice inputs, no change."""
    with db(PATH) as c:
        rows=c.execute("""SELECT r.*,i.payment,i.amount,i.status AS invoice_status,i.opid,i.txid AS original_tx,i.reply_hash,
            EXISTS(SELECT 1 FROM invoice_recovery a WHERE a.id=i.id) AS recovery
            FROM discord_refunds r JOIN invoices i ON i.id=r.id WHERE r.status='approved' ORDER BY r.created LIMIT 4""").fetchall()
    for r in rows:
        ref=r['id']; dest=r['destination']; pay=r['payment']
        try:
            if r['invoice_status']!='refund-pending' or r['opid'] or r['original_tx'] or r['reply_hash'] or r['recovery'] or r['total']<=r['amount'] or r['fee']!=NATIVE_FEE:
                raise ValueError('invoice')
            if not re.fullmatch(r't1[1-9A-HJ-NP-Za-km-z]{33}',dest) or not pay or dest==pay:
                raise ValueError('destination')
            v=rpc('validateaddress',dest); owner=rpc('validateaddress',pay)
            if not v.get('isvalid') or v.get('ismine') or not owner.get('isvalid') or not owner.get('ismine'):
                raise ValueError('destination')
            coins=rpc('listunspent',0,9999999,[pay])
            if not coins or any(x.get('address')!=pay or x.get('spendable') is not True for x in coins):
                raise ValueError('inputs')
            if sum(sats(x['amount']) for x in coins)!=r['total']: raise ValueError('changed amount')
            record_payment(ref,coins,pay,conf)
            if min(x.get('confirmations',0) for x in coins)<conf: continue
            locked={(x['txid'],x['vout']) for x in rpc('listlockunspent')}
            for op in rpc('z_getoperationstatus'):
                params=op.get('params') or {}
                if params.get('fromaddress')==pay or (op.get('status') in ('queued','executing') and not params.get('fromaddress')):
                    raise ValueError('existing operation')
            inputs=[]
            for x in coins:
                tx=x['txid']; n=x['vout']
                if not re.fullmatch(r'[a-fA-F0-9]{64}',tx) or type(n) is not int or n<0 or (tx,n) in locked: raise ValueError('input')
                out=rpc('gettxout',tx,n,True)
                script=(out or {}).get('scriptPubKey') or {}
                if not out or out.get('coinbase') or out.get('confirmations',0)<conf or sats(out['value'])!=sats(x['amount']) or script.get('addresses')!=[pay] or not x.get('scriptPubKey') or script.get('hex')!=x['scriptPubKey']:
                    raise ValueError('input changed')
                inputs.append({'txid':tx,'vout':n})
            expected={(x['txid'],x['vout']) for x in inputs}
            if len(expected)!=len(inputs): raise ValueError('duplicate input')
            net=r['total']-r['fee']
            if net<1000: raise ValueError('dust')
            raw=rpc('createrawtransaction',inputs,{dest:btc(net)})
            signed=rpc('signrawtransaction',raw)
            if signed.get('complete') is not True: raise ValueError('signing')
            raw=signed['hex']; decoded=rpc('decoderawtransaction',raw)
            txid=decoded.get('txid','')
            outs=decoded.get('vout',[]); vin=decoded.get('vin',[])
            if not re.fullmatch(r'[a-fA-F0-9]{64}',txid) or len(vin)!=len(expected) or {(x.get('txid'),x.get('vout')) for x in vin}!=expected or len(outs)!=1 or outs[0].get('scriptPubKey',{}).get('addresses')!=[dest] or sats(outs[0]['value'])!=net or any(decoded.get(k) for k in ('vJoinSplit','vShieldedSpend','vShieldedOutput')) or Decimal(str(decoded.get('valueBalance',0)))!=0:
                raise ValueError('signed transaction mismatch')
        except ValueError:
            refund_review(ref,'preflight-failed'); continue
        except Exception:
            # A transient RPC error before broadcast is safe to retry.
            print('Refund preflight unavailable.',flush=True); continue
        with db(PATH) as c:
            c.execute('BEGIN IMMEDIATE')
            if not c.execute("UPDATE discord_refunds SET status='broadcasting',txid=?,updated=? WHERE id=? AND status='approved'",(txid,now(),ref)).rowcount: continue
        try:
            if rpc('sendrawtransaction',raw)!=txid: raise ValueError('txid mismatch')
        except Exception:
            # Unknown broadcast result: never create or send another transaction.
            refund_review(ref,'broadcast-uncertain'); continue
        with db(PATH) as c:
            c.execute("UPDATE discord_refunds SET status='broadcasted',confirmations=0,updated=? WHERE id=? AND status='broadcasting'",(now(),ref))

def track_refunds(rpc,conf):
    with db(PATH) as c:
        rows=c.execute("SELECT id,txid FROM discord_refunds WHERE txid IS NOT NULL AND (status IN ('broadcasting','broadcasted','review') OR (status='refunded' AND COALESCE(confirmations,0)<6)) ORDER BY updated LIMIT 20").fetchall()
    for r in rows:
        try:
            tx=rpc('gettransaction',r['txid'])
            n=tx.get('confirmations')
            if type(n) is not int: continue
            status='review' if n<0 else 'refunded' if n>=conf else 'broadcasted'
            with db(PATH) as c:
                c.execute("UPDATE discord_refunds SET status=?,confirmations=?,reason=?,updated=? WHERE id=?",(status,n,'chain-conflict' if n<0 else None,now(),r['id']))
                c.execute("UPDATE invoices SET status=? WHERE id=? AND status IN ('refund-pending','refunded')",('refunded' if status=='refunded' else 'refund-pending',r['id']))
        except Exception:
            # No evidence of broadcast is not evidence of failure.
            continue


def tracking_loop(rpc,ready,conf):
    while True:
        if ready.is_set():
            try: track_sent(rpc); track_review(rpc,conf); track_refunds(rpc,conf)
            except Exception as e: print('Confirmation tracking unavailable:',type(e).__name__,flush=True)
        time.sleep(10)

def main():
    if os.getenv('BRIDGE_WALLET_DEDICATED')!='YES': sys.exit('Refusing to start: dedicated bridge wallet must be explicitly confirmed.')
    amount=int(os.getenv('BRIDGE_MESSAGE_SATS','1')); fee=configured_fee(); conf=int(os.getenv('BRIDGE_CONFIRMATIONS','2'))
    if not 1<=amount<=100000 or not 1<=fee<=1000000 or not 1<=conf<=100: sys.exit('Invalid payment parameters')
    rpc=RPC(os.getenv('BRIDGE_RPC_HOST','host.docker.internal'),os.getenv('BRIDGE_RPC_PORT','1979'),os.getenv('BRIDGE_RPC_USER',''),os.getenv('BRIDGE_RPC_PASSWORD',''))
    # Optional independent read-only chain identity check.
    ref=None
    if os.getenv('BRIDGE_REFERENCE_HOST'):
        ref=RPC(os.environ['BRIDGE_REFERENCE_HOST'],os.getenv('BRIDGE_REFERENCE_PORT','1979'),os.getenv('BRIDGE_REFERENCE_USER',''),os.getenv('BRIDGE_REFERENCE_PASSWORD',''))
    os.umask(0o077)
    lock=open(PATH.parent/'worker.lock','a'); fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    init(PATH)
    with db(PATH) as c: c.execute('DELETE FROM health')
    # Start only after the same chain consistency checks used for payment processing.
    receiver=None; ready=threading.Event()
    while True:
        try:
            info=rpc('getblockchaininfo')
            if info.get('chain')!='main' or info.get('blocks',0)<info.get('headers',0)-2: raise ValueError('Wallet node not synchronized')
            if ref:
                h=min(info['blocks'],ref('getblockcount'))
                if rpc('getblockhash',h)!=ref('getblockhash',h): raise ValueError('Reference chain mismatch')
            ready.set()
            if receiver is None:
                receiver=threading.Thread(target=receive_loop,args=(rpc,ready),daemon=True); receiver.start()
                threading.Thread(target=tracking_loop,args=(rpc,ready,conf),daemon=True).start()
            allocate_dm(rpc)
            process(rpc,amount,fee,conf)
            process_dm_payments(rpc,amount,fee,conf)
            process_refunds(rpc,conf)
        except Exception as e:
            # Never log addresses, credentials, memo or remote response.
            ready.clear()
            print('Bridge cycle unavailable:',type(e).__name__,flush=True)
            with db(PATH) as c: c.execute('DELETE FROM health')
        time.sleep(10)
if __name__=='__main__': main()
