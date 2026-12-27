#!/usr/bin/env python3
import os, sqlite3, json, secrets, time, tempfile
from policy import Config, snowflake
from pathlib import Path
base=Path('/opt/btcz-multisig-chat/data')
directory=base/'discord-link'
env=dict(os.environ)
for line in (Path(__file__).parent/'.env').read_text().splitlines():
    if line.strip() and not line.startswith('#'):
        k,v=line.split('=',1);env[k]=v.strip()
cfg=Config.read(env); role=snowflake(env.get('DISCORD_KEYHOLDER_ROLE_ID',''))
if not cfg.configured or len(cfg.channel_ids)!=1 or role==cfg.guild_id: raise SystemExit('Configure one private channel, explicit users and keyholder role.')
channel=next(iter(cfg.channel_ids)); rooms=('general','BP','ZF','MG')
if (directory/'config.json').exists(): raise SystemExit('Already configured; refusing reset.')
if not directory.is_dir() or not (base/'chat.sqlite').is_file(): raise SystemExit('Start chat first.')
if input('Verified PRIVATE channel and all viewers authorized? Type YES: ')!='YES': raise SystemExit('Cancelled')
now=int(time.time()*1000);gen=secrets.token_hex(16);cursor=str((now-1420070400000)<<22)
with sqlite3.connect(base/'chat.sqlite',timeout=10) as c:
    c.execute('BEGIN IMMEDIATE')
    high=c.execute('SELECT COALESCE(MAX(id),0) FROM messages').fetchone()[0]
    for room in rooms:
        c.execute('INSERT INTO discord_sync(generation,room,chat_cursor,discord_cursor) VALUES(?,?,?,?)',(gen,room,high,cursor))
config=dict(enabled=True,mode='single-channel',guild=cfg.guild_id,rooms=dict.fromkeys(rooms,channel),roles=[role],users=sorted(cfg.user_ids),contact_role=role,generation=gen,since=now,external_after=high)
fd,tmp=tempfile.mkstemp(dir=directory)
try:
    with os.fdopen(fd,'w') as f:json.dump(config,f)
    os.chown(tmp,base.stat().st_uid,10001);os.chmod(tmp,0o640)
    os.link(tmp,directory/'config.json')
finally:os.unlink(tmp)
print('Activated for new messages only.')
