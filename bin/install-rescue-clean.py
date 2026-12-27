#!/usr/bin/env python3
"""Explicit installation cleanup, not a runtime session reset."""
import json, os, pathlib, re, shutil, subprocess, sys, hashlib, signal, fcntl, pwd, time
P = pathlib.Path(__file__).resolve().parents[1]
R = P / 'data/rescue'
SID = re.compile(r'rescue-[0-9]+-[a-f0-9]{8}')
HEX = re.compile(r'[a-f0-9]{64}')
CONFIRM = 'PURGE_RESCUE_SESSIONS'

def run(*args, **kw):
    return subprocess.run(args, check=True, **kw)
def output(*args):
    return run(*args, stdout=subprocess.PIPE, text=True).stdout.strip()
def read(p):
    return json.loads(p.read_text())
def rm(p):
    if p.is_symlink() or p.is_file(): p.unlink()
    elif p.is_dir(): shutil.rmtree(p)
def clear(p, keep=()):
    if p.is_symlink(): raise ValueError(f'Unexpected symlink: {p}')
    if p.is_dir():
        for entry in p.iterdir():
            if entry.name not in keep: rm(entry)
def schema(b, stream, t3):
    if (set(b) != set('commitments destination height planDigest planHash session stream threshold version zAddress'.split())
        or stream not in ('BP','ZF','MG') or b['stream'] != stream or b['destination'] != t3
        or not re.fullmatch(r't3[A-Za-z0-9]+', t3) or b['version'] != 306 or b['threshold'] != 3
        or not SID.fullmatch(b['session']) or not HEX.fullmatch(b['planHash']) or not HEX.fullmatch(b['planDigest'])
        or type(b['height']) != int or b['height'] < 0 or b['height'] > 2**53-1
        or not re.fullmatch(r'z[A-Za-z0-9]{20,200}', b['zAddress'])
        or set(b['commitments']) != {'k1','k2','k3'} or not all(HEX.fullmatch(x) for x in b['commitments'].values())):
        raise ValueError('Invalid public wallet record; purge refused.')
    return b
def register(root, raw_plan, record):
    plan = json.loads(raw_plan); sid = plan['sessionId']
    if set(record) != {'backup','sessionId'} or record['sessionId'] != sid or not SID.fullmatch(sid) or plan['rescueMode'] != 'coinbase_production':
        raise ValueError('Public wallet session mismatch')
    b = schema(record['backup'],plan['stream'],plan['t3Source'])
    folder = root/'zwallets'
    folder.mkdir(mode=0o700,exist_ok=True)
    dest = folder/(plan['stream']+'.json')
    prior = schema(read(dest),plan['stream'],plan['t3Source']) if dest.exists() else None
    if plan.get('zwalletBackup'):
        if schema(plan['zwalletBackup'],plan['stream'],plan['t3Source']) != b or (prior is not None and prior != b):
            raise ValueError('Reused wallet commitment mismatch')
    elif b['session'] != sid or b['planHash'] != plan['planHash'] or b['planDigest'] != hashlib.sha256(raw_plan).hexdigest() or (prior and prior != b):
        raise ValueError('New wallet commitment mismatch')
    if not prior:
        tmp = folder/('.install-'+sid+'.tmp')
        with tmp.open('x') as f:
            os.fchmod(f.fileno(),0o600); json.dump(b,f); f.flush(); os.fsync(f.fileno())
        os.link(tmp,dest); tmp.unlink()
        fd=os.open(folder,os.O_DIRECTORY)
        try: os.fsync(fd)
        finally: os.close(fd)

def ssh_for(host):
    key=P/'data/wireguard/deploy'/f'{host}_deploy'
    if not key.is_file(): raise ValueError(f'Missing deploy key for {host}')
    os.chmod(key,0o600)
    ip='10.99.0.2'
    user=os.environ.get('BTCZ_DEDICATED_HOST_USER','btcz-rescue')
    if not re.fullmatch(r'[A-Za-z0-9_.-]+',user) or not re.fullmatch(r'[0-9.]+',ip): raise ValueError('Invalid SSH target')
    # Use the jail's already recorded host identity when available.
    jail=os.environ.get('WG_JAIL_USER','btcz-rescue-start')
    known=pathlib.Path('/home')/jail/'.ssh/known_hosts'
    opts=['ssh','-o','BatchMode=yes','-o','IdentitiesOnly=yes','-o','StrictHostKeyChecking=yes','-o','ConnectTimeout=8','-o','ServerAliveInterval=5','-o','ServerAliveCountMax=3','-i',str(key)]
    # Reuse the old IP trust only when the existing installation has no per-host alias.
    alias='btcz-rescue-'+host
    known_files=[k for k in (known,pathlib.Path('/root/.ssh/known_hosts')) if k.is_file()]
    if known_files:
        opts+=['-o','UserKnownHostsFile='+' '.join(str(k) for k in known_files)]
    if any(subprocess.run(['ssh-keygen','-F',alias,'-f',str(k)],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL).returncode==0 for k in known_files):
        opts+=['-o','HostKeyAlias='+alias,'-o','CheckHostIP=no']

    return opts+[f'{user}@{ip}']

def close_jail_and_lock():
    # The installer holds maintenance admission lock fd 7. fd 8 is shared
    # with restart.sh, so the exclusive lock survives this process.
    for fd, name in ((7,'btcz-rescue-maintenance.lock'),(8,'btcz-rescue-install.lock')):
        actual=os.fstat(fd)
        expected=os.stat('/run/lock/'+name)
        if (actual.st_dev,actual.st_ino)!=(expected.st_dev,expected.st_ino):
            raise ValueError('Run cleanup through install.sh or restart.sh')
    fcntl.flock(7,fcntl.LOCK_EX|fcntl.LOCK_NB)
    # Only dedicated forced-command accounts, not root or the login user's
    # personal SSH session. Refuse system IDs or aliased accounts.
    accounts={'btcz-rescue-start','btcz-rescue-test',
              os.environ.get('BTCZ_START_GATE_USER','btcz-rescue-start'),
              os.environ.get('BTCZ_TEST_GATE_USER','btcz-rescue-test'),
              os.environ.get('WG_JAIL_USER','btcz-rescue-start')}
    uids=set()
    for name in accounts:
        if not re.fullmatch(r'btcz-[a-z0-9_-]+',name):
            raise ValueError('Unsafe jail account: '+name)
        try: user=pwd.getpwnam(name)
        except KeyError: continue
        if user.pw_uid < 1000 or user.pw_uid == 65534 or any(x.pw_uid==user.pw_uid and x.pw_name not in accounts for x in pwd.getpwall()):
            raise ValueError('Unsafe jail UID: '+name)
        uids.add(user.pw_uid)
    for sig in ('TERM','KILL'):
        for uid in uids:
            result=subprocess.run(['pkill','-'+sig,'-u',str(uid)])
            if result.returncode not in (0,1): raise ValueError('Could not close jail processes')
        if sig=='TERM' and uids: time.sleep(1)
    # Root helpers may still be finishing. Don't kill an unrelated root
    # process or delete state while any remaining operation holds the lock.
    deadline=time.monotonic()+15
    while True:
        try:
            fcntl.flock(8,fcntl.LOCK_EX|fcntl.LOCK_NB)
            break
        except BlockingIOError:
            if time.monotonic()>=deadline:
                raise ValueError('Coordinator operation still running; no session data deleted.')
            time.sleep(.2)
    print('COORDINATOR_SSH_JAIL_CLOSED',flush=True)

def ensure_cleanup_tunnel(host):
    # If the session reader refuses stale metadata, do not switch peers or
    # loosen SSH verification. A verified existing tunnel needs no restart.
    script=str(P/'bin/wireguard-lifecycle.sh')
    env={**os.environ,'BTCZ_MULTISIG_DIR':str(P)}
    if subprocess.run([script,'verify-active',host],env=env).returncode==0:
        print('Using existing verified WireGuard peer: '+host,flush=True)
        return False
    if subprocess.run([script,'start',host],env=env).returncode!=0:
        # Only reconnect the same persisted identity, never another peer.
        run(script,'install-reconnect',host,env=env)
    run(script,'verify-active',host,env=env)
    return True


def wait_cleanup_ssh(ssh, host, attempts=6, reloaded=False):
    # The VPS has no static endpoint for the selected host. After a tunnel
    # restart, the host's authenticated keepalive must arrive first.
    transient=('no route to host','connection timed out','operation timed out',
               'network is unreachable','connection refused','connection reset')
    if reloaded:
        print('Waiting 5 seconds for WireGuard before SSH verification...',flush=True)
        time.sleep(5)
    for attempt in range(attempts):
        result=subprocess.run([*ssh,'true'],stdout=subprocess.DEVNULL,
                              stderr=subprocess.PIPE,text=True)
        if result.returncode==0:
            print('RESCUE_HOST_SSH_READY: '+host,flush=True)
            return
        err=result.stderr.strip()
        if result.returncode!=255 or not any(x in err.lower() for x in transient):
            raise ValueError('Authenticated SSH refused for '+host+': '+err)
        if attempt+1 < attempts:
            print(f'Waiting for {host} WireGuard/SSH ({attempt+1}/{attempts}): {err}',flush=True)
            time.sleep(5)
    raise ValueError('Rescue host '+host+' unreachable after retries; check WireGuard handshake and compare VPS public key with the host peer. No session purge performed. '+err+'\nTo update the VPS without purging sessions: ./install.sh --preserve-sessions. Re-run ./install.sh when the host is reachable.')

def preserve_remote_record(ssh):
    # Read exact public files from the session bind mount; docker exec races
    # with restart loops and is not necessary even when Docker is stopped.
    base='/opt/btcz-rescue-host/current/session'
    rec=output(*ssh, 'set -eu; p='+base+'/zwallet-public.json; if [ -e "$p" ]; then test -f "$p"; test -r "$p"; cat "$p"; fi')
    if not rec:
        print("No remote public wallet record to import; existing registry retained.",flush=True)
        return
    obj=json.loads(rec); sid=obj['sessionId']
    if set(obj)!={'sessionId','backup'} or not SID.fullmatch(sid): raise ValueError('Invalid remote public record')
    b=obj['backup']; stream=b['stream']
    schema(b,stream,b['destination'])
    plan=next((x for x in [R/'sessions'/sid/'plan.json',*R.glob('quarantine/'+sid+'-*/session/plan.json')] if x.is_file()),None)
    if plan is not None:
        register(R,plan.read_bytes(),obj)
        return
    # A previously registered, exact public commitment needs no old plan.
    # Never replace it with a different record.
    prior=R/'zwallets'/(stream+'.json')
    if prior.is_file():
        if schema(read(prior),stream,b['destination']) != b:
            raise ValueError('Remote public wallet commitment differs from registry; purge refused.')
        print('REMOTE_PUBLIC_WALLET_ALREADY_REGISTERED',flush=True)
        return
    # If the coordinator already lost its plan, the authenticated dedicated
    # host's exact plan can validate a new commitment. Preserve only metadata.
    raw=run(*ssh,'set -eu; p='+base+'/plan.json; test -f "$p"; cat "$p"',stdout=subprocess.PIPE).stdout
    register(R,raw,obj)
    print('REMOTE_PUBLIC_WALLET_RECOVERED_FROM_HOST_PLAN',flush=True)


def main():
    if os.geteuid()!=0: raise ValueError('Run install as root')
    # Never follow alternate rescue directory paths.
    for x in (P/'data',R,R/'zwallets',R/'sessions',P/'data/packages',P/'data/wireguard',P/'data/ssh-portal'):
        if x.is_symlink(): raise ValueError(f'Unexpected symlink: {x}')
    R.mkdir(mode=0o700,parents=True,exist_ok=True)
    hosts=set()
    for f in list(R.glob('sessions/*/start-authorized.json'))+list(R.glob('quarantine/*/session/start-authorized.json')):
        h=read(f).get('dedicatedHost')
        if h:
            if not re.fullmatch(r'[A-Z0-9_]+',h): raise ValueError('Invalid host ID')
            hosts.add(h)
    # Registered keys are not sessions. Prefer actual session associations.
    hostfile=P/'data/wireguard/hosts.json'
    registered=set(read(hostfile)) if hostfile.exists() else set()
    if any(not re.fullmatch(r'[A-Z0-9_]{1,32}',h) for h in registered|hosts): raise ValueError('Invalid registered host ID')
    registered.update(f.stem for f in (P/'data/wireguard/hosts').glob('*.pub') if f.is_file() and not f.is_symlink())
    if any(not re.fullmatch(r'[A-Z0-9_]{1,32}',h) for h in registered): raise ValueError('Invalid registered host ID')
    if len(hosts)>1: raise ValueError('Real session records refer to multiple hosts; cleanup requires verifying each host separately.')
    active=P/'data/wireguard/active-host'
    if active.is_symlink(): raise ValueError('Unexpected active-host symlink')
    selected=active.read_text().strip() if active.is_file() else ''
    if hosts and selected and selected not in hosts:
        raise ValueError('Active peer and session host disagree; refusing remote cleanup.')
    if not hosts and registered:
        chosen=os.environ.get('BTCZ_INSTALL_HOST_ID','') or selected
        if not chosen and len(registered)==1: chosen=next(iter(registered))
        if not chosen and sys.stdin.isatty():
            print('Registered hosts (only one can be active): '+', '.join(sorted(registered)),flush=True)
            chosen=input('Host to verify and clean: ').strip().upper()
        if selected and chosen != selected: raise ValueError('Selected host differs from active peer.')
        if chosen not in registered: raise ValueError('Select the actual host using BTCZ_INSTALL_HOST_ID. Other registered keys are inactive.')
        hosts.add(chosen)
    if hosts and not hosts.issubset(registered): raise ValueError('Session host is not registered; refusing cleanup.')
    if selected and selected not in registered: raise ValueError('Active host is not registered; refusing cleanup.')
    print('INSTALL CLEAN: all Rescue sessions, packages, logs and dedicated runtime volumes. Blockchain cache, WireGuard keys and public wallet registry retained. Active peer and jail sessions reset.',flush=True)
    if hosts: print('Dedicated host: '+next(iter(hosts)),flush=True)
    print('This deletes old Rescue sessions and their runtime wallets, even if interrupted. Confirm funds are returned OR the complete 3/3 Shamir backup is independently saved and recoverable. Legacy wallets may have no backup.',flush=True)
    if os.environ.get('BTCZ_INSTALL_CONFIRM') != CONFIRM:
        if not sys.stdin.isatty() or input('Confirm safe session cleanup? [y/N]: ').strip().lower() not in ('y', 'yes', 'o', 'oui'):
            raise ValueError('Cleanup cancelled before deleting sessions')
    close_jail_and_lock()
    # Verify connectivity before stopping the coordinator: a network failure
    # should not leave the services stopped before cleanup even began.
    if hosts:
        host=next(iter(hosts)); ssh=ssh_for(host)
        reloaded=ensure_cleanup_tunnel(host)
        wait_cleanup_ssh(ssh,host,reloaded=reloaded)
    local=output('docker','ps','-a','--filter','label=btcz.rescue.session','--format','{{.Names}}')
    for name in local.splitlines():
        if not re.fullmatch(r'btcz-rescue-rescue-[0-9]+-[a-f0-9]{8}',name): raise ValueError('Unexpected local Rescue container')
    # Validate public metadata before stopping services. It is written atomically,
    # and does not require a running remote container.
    for f in list(R.glob('sessions/*/zwallet-public.json'))+list(R.glob('quarantine/*/session/zwallet-public.json')):
        register(R,(f.parent/'plan.json').read_bytes(),read(f))
    if hosts:
        preserve_remote_record(ssh)
    # Stop only the two coordinator services; restart.sh will rebuild them.
    run('docker','compose','stop','btcz-multisig','btcz-rescue-controller',cwd=P)
    if hosts:
        try:
            result=run(*ssh,'bash -s -- '+CONFIRM,input=(P/'bin/install-rescue-host-clean.sh').read_bytes(),stdout=subprocess.PIPE)
            msg=result.stdout.decode(errors='replace')
            print(msg,end='',flush=True)
            if 'HOST_INSTALL_RESCUE_CLEAN' not in msg.splitlines():
                raise ValueError('Dedicated host did not confirm complete cleanup; coordinator metadata retained.')
        except Exception:
            # Avoid leaving the main services down when the remote cleanup
            # fails. Preserve metadata for an explicit installer retry.
            try: run('docker','compose','start','btcz-multisig','btcz-rescue-controller',cwd=P)
            except Exception: pass
            raise
    for name in local.splitlines():
        run('docker','stop','-t','60',name); run('docker','rm','-v',name)
    # Stop only verified rescue port forwarding processes, never trust stale pidfiles.
    deploy=str(P/'data/wireguard/deploy')+'/'
    for proc in pathlib.Path('/proc').glob('[0-9]*'):
        try:
            args=(proc/'cmdline').read_bytes().decode().split('\0')
            if pathlib.Path(os.readlink(proc/'exe')).name=='ssh' and any(a.startswith(deploy) and a.endswith('_deploy') for a in args) and any(re.fullmatch(r'0\.0\.0\.0:[0-9]+:127\.0\.0\.1:2222',a) for a in args):
                os.kill(int(proc.name),signal.SIGTERM)
        except (FileNotFoundError,ProcessLookupError,PermissionError,UnicodeError): pass
    # Reset the tunnel only AFTER the verified remote cleanup, before
    # deleting the host/session association. No peer selection on this path.
    run(str(P/'bin/wireguard-lifecycle.sh'),'install-idle',env={**os.environ,'BTCZ_MULTISIG_DIR':str(P)})
    clear(R,('zwallets',))
    clear(P/'data/packages')
    clear(P/'data/ssh-portal')
    for d in ('relays','locks','tokens','staging','runtime'): clear(P/'data/wireguard'/d)
    for d in (P/'dist').glob('btcz-dedicated-host-*'): rm(d)
    print('COORDINATOR_INSTALL_RESCUE_CLEAN',flush=True)

if __name__=='__main__':
    try: main()
    except Exception as e:
        print('INSTALL CLEAN FAILED: '+str(e),file=sys.stderr); sys.exit(1)
