"""Run inside the existing chat container; operator-only."""
import argparse, os, sqlite3, pathlib, guest
from identity import HOLDERS
p=argparse.ArgumentParser(); sub=p.add_subparsers(dest='cmd',required=True)
a=sub.add_parser('invite'); a.add_argument('name'); a.add_argument('--hours',type=int,default=24)
a=sub.add_parser('reissue'); a.add_argument('id'); a.add_argument('--hours',type=int,default=24)
a=sub.add_parser('revoke'); a.add_argument('id')
sub.add_parser('list')
args=p.parse_args(); root=pathlib.Path(os.getenv('CHAT_DATA',pathlib.Path(__file__).resolve().parent/'data'))
c=sqlite3.connect(root/'chat.sqlite',timeout=10); c.row_factory=sqlite3.Row
guest.init(c)
origin=os.getenv('CHAT_ORIGIN') or pathlib.Path('/opt/btcz-multisig-chat/config/public-url').read_text().strip()
try:
    with c:
        c.execute('BEGIN IMMEDIATE')
        if args.cmd=='invite':
            if args.name.casefold() in {u.casefold() for u in HOLDERS} or args.name.casefold() in {f'k{n}' for n in HOLDERS.values()}: raise ValueError('Reserved keyholder identity')
            ident,token=guest.issue(c,args.name,args.hours*3600)
            print('Guest ID:',ident)
            print('Single-use invitation:',origin+'/chat/guest#invite='+token)
        elif args.cmd=='reissue':
            token=guest.reissue(c,args.id,args.hours*3600)
            print('Single-use invitation:',origin+'/chat/guest#invite='+token)
        elif args.cmd=='revoke': guest.revoke(c,args.id); print('Revoked:',args.id)
        else:
            for row in c.execute('SELECT user,name,active,joined FROM guests ORDER BY name'):
                print(row['user'],row['name'],'active' if row['active'] else 'revoked','joined' if row['joined'] else 'invited')
except (ValueError,sqlite3.IntegrityError) as e:
    raise SystemExit('Guest administration: '+str(e))
