#!/usr/bin/env python3
"""Root operator: review a pending refund, approve only after verifying payer ownership."""
import os, sqlite3, re, sys, pathlib, time
if os.geteuid()!=0: sys.exit('Run as root.')
p=pathlib.Path('/opt/btcz-multisig-chat/data/bridge/bridge.sqlite')
if not p.is_file(): sys.exit('Database missing.')
def money(n): return f'{n//100000000}.{n%100000000:08d}'
c=sqlite3.connect(p.as_uri()+'?mode=rw',uri=True,timeout=10); c.row_factory=sqlite3.Row
if len(sys.argv)==1:
    for r in c.execute("SELECT id,status,total,fee FROM discord_refunds ORDER BY created DESC LIMIT 100"):
        print(r['id'],r['status'],money(r['total']-r['fee']),'BTCZ')
    sys.exit(0)
if len(sys.argv)!=2 or not re.fullmatch('[a-f0-9]{32}',sys.argv[1]): sys.exit('Usage: refund-approve.py [reference]')
ref=sys.argv[1]
r=c.execute("""SELECT r.*,i.sender,i.payment,i.status AS invoice_status,p.txids,p.received,p.confirmations,p.required
    FROM discord_refunds r JOIN invoices i ON i.id=r.id LEFT JOIN invoice_payment_tracking p ON p.id=r.id WHERE r.id=?""",(ref,)).fetchone()
if not r or r['status']!='requested' or r['invoice_status']!='refund-pending': sys.exit('No pending request.')
print('Discord requester:',r['sender'],'\nOriginal deposit address:',r['payment'],'\nPayment transactions:',r['txids'],'\nReceived:',money(r['total']),'BTCZ\nFee:',money(r['fee']),'BTCZ\nRefund:',money(r['total']-r['fee']),'BTCZ\nDestination:',r['destination'],'\nPayment confirmations:',r['confirmations'],'/',r['required'])
print('Independently verify the payer and their control of the refund address. Do not approve an unrelated payer or changed deposit.')
if input('Type APPROVE '+ref+' to authorize this exact refund: ')!='APPROVE '+ref: sys.exit('Not approved.')
with c:
    c.execute('BEGIN IMMEDIATE')
    if not c.execute("""UPDATE discord_refunds SET status='approved',updated=? WHERE id=? AND status='requested' AND destination=? AND total=? AND fee=? AND EXISTS (SELECT 1 FROM invoices i JOIN invoice_payment_tracking p ON p.id=i.id WHERE i.id=discord_refunds.id AND i.status='refund-pending' AND p.received=discord_refunds.total AND p.updated>=?)""",(int(time.time()),ref,r['destination'],r['total'],r['fee'],int(time.time())-90)).rowcount: sys.exit('Request changed or payment tracking stale; no approval.')
print('Approved. Worker will verify and wait for confirmations before broadcasting.')
