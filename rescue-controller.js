const express = require('express');
const fs = require('fs');
const path = require('path');
const { spawnSync, spawn } = require('child_process');

const app = express();
app.use(express.json({ limit: '1mb' }));

const PORT = Number(process.env.CONTROLLER_PORT || 3099);
const BASE = process.env.RESCUE_BASE || '/app/data/rescue';
const IMAGE = process.env.RESCUE_IMAGE || 'btcz-rescue-image:local';
const BTCZ_BIN_HOST_DIR = process.env.BTCZ_BIN_HOST_DIR || '/root/btcz-bin';
const BTCZ_BIN_TARGET_DIR = process.env.BTCZ_BIN_TARGET_DIR || '/app/btcz-bin';
const BTCZ_PARAMS_HOST_DIR = process.env.BTCZ_PARAMS_HOST_DIR || '/root/.zcash-params';
const BTCZ_NODE_DATADIR = process.env.BTCZ_NODE_DATADIR || '/home/node/.bitcoinz';
const BTCZ_NODE_RPC_HOST = process.env.BTCZ_NODE_RPC_HOST || process.env.BTCZ_RPC_HOST || 'host.docker.internal';
const BTCZ_NODE_RPC_PORT = String(process.env.BTCZ_NODE_RPC_PORT || process.env.BTCZ_RPC_PORT || '1979');
const BTCZ_TEMPLATE_RPC_HOST = process.env.BTCZ_TEMPLATE_RPC_HOST || '127.0.0.1';
const BTCZ_TEMPLATE_RPC_PORT = String(process.env.BTCZ_TEMPLATE_RPC_PORT || '1979');
const BTCZ_PARAMS_TARGET_DIR = process.env.BTCZ_PARAMS_TARGET_DIR || '/app/params';
const RESCUE_BASE_HOST_DIR = process.env.RESCUE_BASE_HOST_DIR || '/opt/btcz-multisig-docker/data/rescue';
const BTCZ_TEMPLATE_HOST_DIR = process.env.BTCZ_TEMPLATE_HOST_DIR || '/root/.bitcoinz-template';
const BTCZ_TEMPLATE_TARGET_DIR = process.env.BTCZ_TEMPLATE_TARGET_DIR || '/app/.bitcoinz-template';
const BTCZ_BINARY_SOURCE_ZD = process.env.BTCZ_BINARY_SOURCE_ZD || '/host-binaries/bitcoinzd';
const BTCZ_BINARY_SOURCE_CLI = process.env.BTCZ_BINARY_SOURCE_CLI || '/host-binaries/bitcoinz-cli';
const SSH_PORT_BIND = process.env.RESCUE_SSH_BIND || '0.0.0.0';
const SSH_PORT_BASE = Number(process.env.RESCUE_SSH_PORT_BASE || 22210);
// During active testing we keep failed rescue containers for logs.
// Set RESCUE_AUTO_REMOVE=1 later for production once the flow is fully validated.
const RESCUE_AUTO_REMOVE = String(process.env.RESCUE_AUTO_REMOVE || '0') === '1';

function j(...p){ return path.join(BASE, ...p); }
function readJson(file, fallback){ try { return JSON.parse(fs.readFileSync(file,'utf8')); } catch { return fallback; } }
function writeJson(file, obj){ fs.mkdirSync(path.dirname(file), {recursive:true}); fs.writeFileSync(file, JSON.stringify(obj,null,2)); }
function statusPatch(patch){ const f=j('status.json'); const cur=readJson(f,{}); writeJson(f,{...cur,...patch,updatedAt:new Date().toISOString()}); }
function statusPatchSession(sessionDir, patch){
  const f = path.join(sessionDir, 'status.json');
  const cur = readJson(f, {});
  writeJson(f, { ...cur, ...patch, updatedAt: new Date().toISOString() });
  try { fs.chmodSync(f, 0o666); } catch {}
}
function safeSession(id){ if(!/^rescue-[0-9]+-[0-9a-f]{8}$/.test(String(id||''))) throw new Error('invalid sessionId'); return id; }
function sh(cmd,args,opts={}){ const r=spawnSync(cmd,args,{encoding:'utf8',...opts}); if(r.status!==0) throw new Error(`${cmd} ${args.join(' ')} failed: ${r.stderr||r.stdout}`); return r.stdout.trim(); }
function dockerSafe(cmd,args,opts={}){
  const r = spawnSync(cmd,args,{encoding:'utf8',...opts});
  return { ok: r.status === 0, status: r.status, stdout: r.stdout || '', stderr: r.stderr || '' };
}
function dockerLogs(name, tail='200'){
  const r = dockerSafe('docker',['logs',name,`--tail=${tail}`]);
  return (r.stdout + r.stderr).trim();
}
function inspectValue(name, fmt){
  const r = dockerSafe('docker',['inspect','-f',fmt,name]);
  return r.ok ? String(r.stdout || '').trim() : '';
}
function rescuePin(){ return String(Math.floor(100000 + Math.random()*900000)); }

function stopTemplateDaemonForRescue(){
  // v71: no always-on template container.  The host RPC daemon must stay up for
  // decodescript, status, and broadcast.  Rescue containers mount the template
  // chain read-only when needed.
  return {ok:true, stopped:false, reason:'v71 host RPC mode: no template container to stop'};
}

function startTemplateSyncAfterRescue(){
  return {ok:true, started:false, reason:'v71 host RPC mode: template sync container not used'};
}



function fileSha256(file){
  try { return sh('sha256sum',[file]).split(/\s+/)[0]; } catch { return ''; }
}
function binaryStatus(){
  const zd = path.join(BTCZ_BIN_TARGET_DIR, 'bitcoinzd');
  const cli = path.join(BTCZ_BIN_TARGET_DIR, 'bitcoinz-cli');
  const st = {
    targetDir: BTCZ_BIN_TARGET_DIR,
    hostDirForDocker: BTCZ_BIN_HOST_DIR,
    sources: { bitcoinzd: BTCZ_BINARY_SOURCE_ZD, bitcoinzCli: BTCZ_BINARY_SOURCE_CLI },
    bitcoinzd: { path: zd, exists: fs.existsSync(zd), executable: false, sha256: '', version: '' },
    bitcoinzCli: { path: cli, exists: fs.existsSync(cli), executable: false, sha256: '', version: '' }
  };
  for (const [key, file] of [['bitcoinzd', zd], ['bitcoinzCli', cli]]) {
    try { fs.accessSync(file, fs.constants.X_OK); st[key].executable = true; } catch {}
    if (st[key].exists) st[key].sha256 = fileSha256(file);
    try { st[key].version = sh(file, ['--version']).split('\n').slice(0,3).join('\n'); } catch (e) { if (st[key].exists) st[key].versionError = e.message; }
  }
  st.ok = st.bitcoinzd.exists && st.bitcoinzd.executable && st.bitcoinzCli.exists && st.bitcoinzCli.executable && !!BTCZ_BIN_HOST_DIR;
  return st;
}

function paramsStatus(){
  let files = [];
  try { files = fs.readdirSync(BTCZ_PARAMS_TARGET_DIR).filter(f => !f.startsWith('.')); } catch {}
  const requiredHints = ['sapling-spend.params','sapling-output.params'];
  const st = {
    targetDir: BTCZ_PARAMS_TARGET_DIR,
    hostDirForDocker: BTCZ_PARAMS_HOST_DIR,
    exists: fs.existsSync(BTCZ_PARAMS_TARGET_DIR),
    files,
    fileCount: files.length,
    hasSaplingSpend: files.includes('sapling-spend.params'),
    hasSaplingOutput: files.includes('sapling-output.params')
  };
  st.ok = st.exists && st.fileCount > 0 && !!BTCZ_PARAMS_HOST_DIR;
  return st;
}
function ensureParamsReady(){
  const ps = paramsStatus();
  if (!ps.ok) throw new Error('BTCZ/Zcash params not ready. Copy /root/.zcash-params into the controller/host cache or set BTCZ_PARAMS_HOST_DIR. Do not use /home/node params for rescue signing.');
  return ps;
}

function ensureBinariesReady(){
  const bs = binaryStatus();
  if (!bs.ok) throw new Error('BTCZ binaries not ready. Run /api/controller/binaries/update or bin/update-binaries-host.sh, and set BTCZ_BIN_HOST_DIR to the host btcz-bin path.');
  return bs;
}
function planLockId(plan){ return String(plan?.t3Source || 'unknown').replace(/[^0-9A-Za-z_-]/g,'_'); }
function lockFileFor(plan){ return j('locks', `${planLockId(plan)}.lock.json`); }
function assertNoActiveLock(plan){
  fs.mkdirSync(j('locks'), {recursive:true});
  const lf = lockFileFor(plan);
  if (!fs.existsSync(lf)) return;
  const lock = readJson(lf, null);
  if (lock?.container) {
    const r = spawnSync('docker',['inspect','-f','{{.State.Running}}',lock.container],{encoding:'utf8'});
    if (r.status === 0 && String(r.stdout).trim() === 'true') throw new Error(`rescue already running for this t3/stream: ${lock.container}`);
  }
  try { fs.unlinkSync(lf); } catch {}
}

app.post('/api/controller/start', (req,res)=>{
  try{
    const sessionId=safeSession(req.body.sessionId);
    const sessionDir=j('sessions',sessionId);
    const hostSessionDir=path.join(RESCUE_BASE_HOST_DIR,'sessions',sessionId);
    if(!fs.existsSync(path.join(sessionDir,'plan.json'))) throw new Error('plan.json missing');
    const plan = readJson(path.join(sessionDir,'plan.json'), null);
    if (['coinbase_production','coinbase_rescue'].includes(plan?.rescueMode))
      return res.status(409).json({error:'dedicated_host_required'});

    ensureBinariesReady();
    ensureParamsReady();
    assertNoActiveLock(plan);
    const port = SSH_PORT_BASE + (Math.abs([...sessionId].reduce((a,c)=>a+c.charCodeAt(0),0)) % 2000);
    const name = `btcz-rescue-${sessionId}`.slice(0,63);
    const pin = rescuePin();
    fs.mkdirSync(sessionDir, {recursive:true});
    fs.writeFileSync(path.join(sessionDir,'reset.pin'), pin + '\n', {mode:0o600});
    const txPolicy = plan?.transactionPolicy || null;
    const txPreview = plan?.transactionPreview || null;
    const baseRuntimeStatus = {
      phase:'preparing_node', docker:'starting', sessionId, container:name, sshPort:port, sshBind:SSH_PORT_BIND,
      sshPublicEndpoint:`${SSH_PORT_BIND}:${port}`, pinSet:true, transactionPolicy:txPolicy, transactionPreview:txPreview,
      keyholders:{k1:'authorized',k2:'authorized',k3:'authorized'}
    };
    statusPatch(baseRuntimeStatus);
    statusPatchSession(sessionDir, baseRuntimeStatus);

    // Stop any stale container with same name.
    spawnSync('docker',['rm','-f',name],{encoding:'utf8'});

    const directFast = !!(plan?.transactionPreview?.directSpendLikely) && Number(plan?.feePolicy?.utxoEstimate?.coinbaseCount || 0) === 0 && Array.isArray(plan?.directSpendUtxos) && plan.directSpendUtxos.length > 0;
    // v71: host RPC mode. Rescue no longer depends on a persistent template-sync container.
    const templateStop = directFast
      ? { ok:true, stopped:false, reason:'direct transparent fast path: template daemon not needed, left running' }
      : stopTemplateDaemonForRescue();
    statusPatchSession(sessionDir, { templateHandoff: templateStop, directFast });

    const args = [
      'run','-d',
      ...(RESCUE_AUTO_REMOVE ? ['--rm'] : []),
      '--name',name,
      '--label',`btcz.rescue.session=${sessionId}`,
      '--label',`btcz.rescue.t3=${planLockId(plan)}`,
      '--network','bridge',
      '--add-host','host.docker.internal:host-gateway',
      // Do not drop all Linux capabilities while testing SSH jail: sshd must be able to create
      // the keyholder login session and switch users. We still disable privilege escalation.
      '--security-opt','no-new-privileges:true',
      '-p',`${SSH_PORT_BIND}:${port}:22`,
      '-v',`${hostSessionDir}:/session`,
      '-v',`${BTCZ_TEMPLATE_HOST_DIR}:/template:ro`,
      '-e',`SESSION_ID=${sessionId}`,
      '-e','SESSION_DIR=/session',
      '-e','BTCZ_DATADIR=/root/.bitcoinz-template', '-e',`RESCUE_DIRECT_FAST=${directFast ? '1' : '0'}`,
      '-e',`BTCZ_RPC_PROTOCOL=${process.env.BTCZ_RPC_PROTOCOL || 'http'}`,
      '-e',`BTCZ_RPC_HOST=${process.env.BTCZ_NODE_RPC_HOST || process.env.BTCZ_RPC_HOST || 'host.docker.internal'}`,
      '-e',`BTCZ_RPC_PORT=${process.env.BTCZ_RPC_PORT || '1979'}`,
      '-e',`BTCZ_RPC_USER=${process.env.BTCZ_RPC_USER || ''}`,
      '-e',`BTCZ_RPC_PASSWORD=${process.env.BTCZ_RPC_PASSWORD || ''}`
    ];
    if (BTCZ_BIN_HOST_DIR) {
      args.push('-v', `${BTCZ_BIN_HOST_DIR}:/btcz-bin:ro`);
      // Compatibility: older scripts may still call bitcoinzd/bitcoinz-cli from PATH.
      args.push('-e', 'BTCZD=/btcz-bin/bitcoinzd', '-e', 'BTCZ_CLI=/btcz-bin/bitcoinz-cli');
    }
    if (BTCZ_PARAMS_HOST_DIR) args.push('-v', `${BTCZ_PARAMS_HOST_DIR}:/root/.zcash-params:ro`);
    args.push(IMAGE);

    console.log('Starting rescue Docker:', args.join(' '));
    const run = dockerSafe('docker', args);
    if (!run.ok) {
      const msg = `docker run failed: ${run.stderr || run.stdout}`;
      console.error(msg);
      throw new Error(msg);
    }

    // Give entrypoint/sshd a few seconds to fail fast if something is wrong.
    let running = false;
    let state = '';
    for (let i=0; i<10; i++) {
      state = inspectValue(name, '{{.State.Status}}');
      running = state === 'running';
      if (running) break;
      Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, 500);
    }

    const ports = inspectValue(name, '{{json .NetworkSettings.Ports}}');
    const publicPort = inspectValue(name, `{{(index (index .NetworkSettings.Ports "22/tcp") 0).HostIp}}:{{(index (index .NetworkSettings.Ports "22/tcp") 0).HostPort}}`);
    const logsTail = dockerLogs(name, '120');

    if (!running) {
      throw new Error(`rescue container did not stay running; state=${state}; logs=${logsTail}`);
    }

    if (!ports || !ports.includes(String(port))) {
      throw new Error(`rescue SSH port was not published. Expected ${SSH_PORT_BIND}:${port}->22/tcp. inspect ports=${ports}. logs=${logsTail}`);
    }

    writeJson(lockFileFor(plan), { sessionId, t3: plan?.t3Source || '', container: name, startedAt: new Date().toISOString(), planHash: plan?.planHash || '', sshPort: port, sshBind: SSH_PORT_BIND, autoRemove: RESCUE_AUTO_REMOVE });
    const runningRuntimeStatus = {
      phase:'preparing_node', docker:'running', sessionId, container:name, sshPort:port, sshBind:SSH_PORT_BIND,
      sshPublicEndpoint:publicPort, pinSet:true, transactionPolicy:txPolicy, transactionPreview:txPreview,
      keyholders:{k1:'authorized',k2:'authorized',k3:'authorized'}, binaries:binaryStatus(), params:paramsStatus()
    };
    statusPatch(runningRuntimeStatus);
    statusPatchSession(sessionDir, runningRuntimeStatus);
    res.json({ok:true,sessionId,container:name,sshPort:port,sshBind:SSH_PORT_BIND,sshPublicEndpoint:publicPort,resetPin:pin,autoRemove:RESCUE_AUTO_REMOVE,directFast});
  }catch(err){ statusPatch({phase:'start_failed',docker:'error',error:err.message}); res.status(500).json({error:err.message}); }
});



const safeKillMonitors = new Set();
function removeLocksForContainer(containerName){
  try {
    const dir = j('locks');
    if (!fs.existsSync(dir)) return;
    for (const file of fs.readdirSync(dir)) {
      const full = path.join(dir, file);
      const lock = readJson(full, null);
      if (lock && lock.container === containerName) {
        try { fs.unlinkSync(full); } catch {}
      }
    }
  } catch {}

}

function scrubSessionSensitiveState(sessionId, containerName){
  const sessionDir = j('sessions', sessionId);
  // Host-side cleanup: never keep SSH pubkeys, reset PIN, BTCZ privkeys, or active plan secrets after reset/safe-kill.
  try { fs.rmSync(path.join(sessionDir, 'reset.pin'), {force:true}); } catch {}
  for (const k of ['k1','k2','k3']) {
    try { fs.writeFileSync(path.join(sessionDir, 'ssh', k, 'authorized_keys'), '', {mode:0o600}); } catch {}
    try { fs.rmSync(path.join(sessionDir, 'inbox', k, 'privkey'), {force:true}); } catch {}
  }
  const planFile = path.join(sessionDir, 'plan.json');
  const plan = readJson(planFile, null);
  if (plan) {
    const scrubbed = {
      ...plan,
      t3Source: '',
      t3Return: '',
      redeemScript: '',
      pubkeys: [],
      ssh: {},
      scrubbedAt: new Date().toISOString(),
      scrubbedReason: 'reset/safe-kill completed'
    };
    try { writeJson(planFile, scrubbed); } catch {}
  }
  const currentFile = j('current-session.json');
  const current = readJson(currentFile, null);
  if (current?.sessionId === sessionId) {
    try { fs.rmSync(currentFile, {force:true}); } catch {}
  }
  statusPatch({
    phase:'idle',
    docker:'removed',
    container: containerName || '',
    sessionId: '',
    sshPort: '',
    sshBind: '',
    sshPublicEndpoint: '',
    pinSet:false,
    keyholders:{k1:'-', k2:'-', k3:'-'},
    planHash:'',
    scrubbed:true,
    scrubbedAt:new Date().toISOString()
  });
}
function startSafeKillMonitor(sessionId, containerName){
  const key = `${sessionId}:${containerName}`;
  if (safeKillMonitors.has(key)) return;
  safeKillMonitors.add(key);
  const sessionDir = j('sessions', sessionId);
  const shutdownFile = path.join(sessionDir, 'shutdown.json');
  const started = Date.now();
  const timer = setInterval(() => {
    try {
      const shutdown = readJson(shutdownFile, null);
      const state = String(shutdown?.state || '');
      const safe = shutdown?.safe === true || shutdown?.safe === 'true';
      const ageMs = Date.now() - started;

      // Only the container's safe-kill script is allowed to declare safe=true/killed.
      // Once that happens, the controller performs the actual docker rm -f so test
      // containers do not remain running/exited forever when RESCUE_AUTO_REMOVE=0.
      if (safe && (state === 'killed' || state === 'safe_to_kill')) {
        const rm = dockerSafe('docker', ['rm','-f',containerName]);
        const patched = {
          ...(shutdown || {}),
          state: 'killed',
          safe: true,
          message: rm.ok
            ? 'Safe Kill completed. Docker container removed by controller.'
            : `Safe Kill reached safe state, but docker rm failed: ${rm.stderr || rm.stdout}`,
          containerRemoved: rm.ok,
          removedAt: new Date().toISOString()
        };
        writeJson(shutdownFile, patched);
        statusPatch({phase:'killed', docker: rm.ok ? 'removed' : 'remove_error', container:containerName, shutdown:patched});
        if (rm.ok) {
          removeLocksForContainer(containerName);
          scrubSessionSensitiveState(sessionId, containerName);
          const sessSt = readJson(path.join(sessionDir, 'status.json'), {});
          const handoff = sessSt.templateHandoff || {};
          if (handoff.stopped) {
            const restart = startTemplateSyncAfterRescue();
            statusPatch({templateRestartAfterRescue: restart});
          } else {
            statusPatch({templateRestartAfterRescue: {ok:true, started:false, reason:'template was not stopped for this rescue'}});
          }
        }
        clearInterval(timer);
        safeKillMonitors.delete(key);
        return;
      }

      // Keep monitor from living forever in controller memory. The container may still
      // keep waiting safely; a later Safe Kill request can restart the monitor.
      if (ageMs > 8 * 60 * 60 * 1000) {
        clearInterval(timer);
        safeKillMonitors.delete(key);
      }
    } catch (e) {
      console.error('safe-kill monitor error:', e.message);
    }
  }, 5000);
  timer.unref?.();
}

function validateResetPin(sessionId, pin) {
  const sessionDir = j('sessions', sessionId);
  const expected = fs.readFileSync(path.join(sessionDir,'reset.pin'),'utf8').trim();
  if (!pin || String(pin).trim() !== expected) throw new Error('invalid rescue reset PIN');
  return sessionDir;
}

app.post('/api/controller/safe-kill', (req,res)=>{
  try{
    const sessionId=safeSession(req.body.sessionId);
    const pin=String(req.body.pin||'').trim();
    const sessionDir=validateResetPin(sessionId, pin);
    const st=readJson(j('status.json'),{});
    const name=st.container || `btcz-rescue-${sessionId}`.slice(0,63);

    // Do NOT force-remove the container. Ask the container to drain safely:
    // - freeze actions
    // - wait z operations
    // - wait z-temp balance returns to zero
    // - stop only when safe.
    const r = spawnSync('docker', ['exec','-d',name,'/rescue/bin/safe-kill.sh'], {encoding:'utf8'});
    if (r.status !== 0) throw new Error(`safe-kill request failed: ${r.stderr || r.stdout}`);

    const shutdown = {
      requested: true,
      state: 'shutdown_requested',
      message: 'Safe Kill requested. Waiting for safe state before stopping Docker.',
      safe: false,
      requestedAt: new Date().toISOString()
    };
    writeJson(path.join(sessionDir, 'shutdown.json'), shutdown);
    statusPatch({phase:'shutdown_requested',docker:'running',container:name,shutdown});
    startSafeKillMonitor(sessionId, name);
    res.json({ok:true,container:name,shutdown});
  }catch(err){ res.status(400).json({ok:false,error:err.message}); }
});

// Backward-compatible endpoint name: old UI calls /kill, but it now means SAFE KILL.
app.post('/api/controller/kill', (req,res)=>{
  try{
    const sessionId=safeSession(req.body.sessionId);
    const pin=String(req.body.pin||'').trim();
    const sessionDir=validateResetPin(sessionId, pin);
    const st=readJson(j('status.json'),{});
    const name=st.container || `btcz-rescue-${sessionId}`.slice(0,63);
    const r = spawnSync('docker', ['exec','-d',name,'/rescue/bin/safe-kill.sh'], {encoding:'utf8'});
    if (r.status !== 0) throw new Error(`safe-kill request failed: ${r.stderr || r.stdout}`);
    const shutdown = { requested:true, state:'shutdown_requested', message:'Safe Kill requested. Waiting for safe state before stopping Docker.', safe:false, requestedAt:new Date().toISOString() };
    writeJson(path.join(sessionDir, 'shutdown.json'), shutdown);
    statusPatch({phase:'shutdown_requested',docker:'running',container:name,shutdown});
    startSafeKillMonitor(sessionId, name);
    res.json({ok:true,container:name,shutdown});
  }catch(err){ res.status(400).json({ok:false,error:err.message}); }
});


// v127: purge a rescue container retained explicitly for debugging.  This is
// not a transaction action.  It only removes the debug container/session after
// a terminal failure such as zero_spendable_balance.
app.post('/api/controller/purge-debug', (req,res)=>{
  try{
    const sessionId=safeSession(req.body.sessionId);
    const sessionDir=j('sessions', sessionId);
    const st=readJson(path.join(sessionDir,'status.json'),{});
    const retained=readJson(path.join(sessionDir,'debug-retained.json'),null);
    if (retained?.purgeAllowed !== true && st.purgeAllowed !== true) throw new Error('purge not authorized by rescue status');
    if (!retained?.debugRetained && st.phase !== 'debug_retained') throw new Error('session is not marked debug_retained');
    const name=String(st.container || `btcz-rescue-${sessionId}`.slice(0,63));
    let dockerResult={ok:true, skipped:true};
    if (name) dockerResult=dockerSafe('docker',['rm','-f',name]);
    scrubSessionSensitiveState(sessionId, name);
    try { fs.rmSync(sessionDir, {recursive:true, force:true}); } catch {}
    res.json({ok:true, sessionId, container:name, docker:dockerResult, purged:true});
  }catch(err){ res.status(400).json({ok:false,error:err.message}); }
});

app.post('/api/controller/template-sync', (req,res)=>{
  try{
    ensureBinariesReady();
    ensureParamsReady();
    const daemon = templateDaemonStatus();
    statusPatch({templateSync:'host_rpc_mode', daemon, binaries:binaryStatus(), params:paramsStatus(), templateSyncCheckedAt:new Date().toISOString()});
    res.json({ok:true, started:false, mode:'host_rpc', daemon});
  }catch(err){ statusPatch({templateSync:'error',error:err.message}); res.status(500).json({error:err.message}); }
});



function parseBtczReindexProgressFromText(text){
  const src = String(text || '');
  const lines = src.split(/\r?\n/).filter(l => /UpdateTip:/.test(l) && /progress=/.test(l));
  if (!lines.length) return null;
  const line = lines[lines.length - 1];
  const grab = (re) => { const m = line.match(re); return m ? m[1] : null; };
  const progressRaw = Number(grab(/progress=([0-9.]+)/));
  const height = Number(grab(/height=([0-9]+)/));
  const tx = Number(grab(/\btx=([0-9]+)/));
  const cache = grab(/cache=([^\s]+)/);
  const date = grab(/date=([0-9\-:]+)/);
  const log2Work = grab(/log2_work=([0-9.]+)/);
  const percent = Number.isFinite(progressRaw) ? Number((progressRaw * 100).toFixed(4)) : null;
  return {
    active: true,
    source: 'debug.log UpdateTip',
    status: percent !== null && percent < 95 ? 'full_reindex_or_replay' : 'syncing',
    progressRaw: Number.isFinite(progressRaw) ? progressRaw : null,
    percent,
    height: Number.isFinite(height) ? height : null,
    tx: Number.isFinite(tx) ? tx : null,
    cache,
    date,
    log2Work,
    lastLine: line
  };
}

function readTemplateDebugProgress(){
  const chunks = [];
  for (const file of [
    path.join(BTCZ_TEMPLATE_HOST_DIR,'debug.log'),
    path.join(BTCZ_TEMPLATE_TARGET_DIR,'debug.log')
  ]) {
    try { chunks.push(fs.readFileSync(file,'utf8').split('\n').slice(-600).join('\n')); } catch {}
  }
  return parseBtczReindexProgressFromText(chunks.join('\n'));
}

function templateDaemonStatus(readOnly=false){
  // v188: this is ONLY the rescue template daemon status. Do not read the
  // node/explorer RPC here. The node RPC is reported separately by the WebUI.
  const out = {
    kind: 'template-daemon',
    source: 'template-daemon',
    container: process.env.BTCZ_TEMPLATE_CONTAINER || 'btcz-template-sync',
    running: false,
    exists: fs.existsSync(BTCZ_TEMPLATE_TARGET_DIR) || fs.existsSync(BTCZ_TEMPLATE_HOST_DIR),
    datadir: BTCZ_TEMPLATE_TARGET_DIR,
    rpcHost: BTCZ_TEMPLATE_RPC_HOST,
    rpcPort: BTCZ_TEMPLATE_RPC_PORT,
    rpcOk: false,
    status: 'stopped'
  };
  try {
    // Prefer explicit template container if it exists.
    const cname = out.container;
    const insp = dockerSafe('docker', ['inspect','-f','{{.State.Running}}', cname],readOnly?{timeout:2000}:{});
    if (insp.ok) {
      out.exists = true;
      out.running = String(insp.stdout || '').trim() === 'true';
      // v193: the template daemon is part of the base infrastructure and must
      // stay live.  If a bootstrap/snapshot left it stopped, try one safe
      // docker start here before reporting status. This never touches the node
      // RPC/broadcast daemon.
      // v283: build-chain-bootstrap-root.sh creates this lock before stopping
      // btcz-template-sync. The status endpoint is polled continuously by the WebUI;
      // without the lock, v193 auto-start races the LevelDB snapshot and corrupts its
      // consistency window. The lock is on the shared ./data bind mount.
      const maintenanceLock = process.env.BTCZ_TEMPLATE_MAINTENANCE_LOCK || '/app/data/template-maintenance.lock';
      const maintenanceActive = fs.existsSync(maintenanceLock);
      out.maintenanceLock = maintenanceActive;
      if (!readOnly && !out.running && process.env.BTCZ_TEMPLATE_AUTOSTART !== '0' && !maintenanceActive) {
        const st = dockerSafe('docker', ['start', cname]);
        out.autostartAttempted = true;
        out.autostartOk = st.ok;
        const insp2 = dockerSafe('docker', ['inspect','-f','{{.State.Running}}', cname]);
        out.running = insp2.ok && String(insp2.stdout || '').trim() === 'true';
      } else if (!out.running && maintenanceActive) {
        out.autostartSuppressed = true;
        out.autostartReason = 'V283 template snapshot maintenance lock active';
      }
      out.status = out.running ? 'running' : 'stopped';
      if (out.running) {
        const exec = dockerSafe('docker', ['exec', cname, 'sh', '-lc', 'bitcoinz-cli getblockchaininfo 2>/dev/null || /btcz-bin/bitcoinz-cli getblockchaininfo 2>/dev/null || true'],readOnly?{timeout:3000}:{});
        const raw = String(exec.stdout || '').trim();
        if (raw.startsWith('{')) {
          const bc = JSON.parse(raw);
          out.rpcOk = true;
          out.blocks = bc.blocks;
          out.headers = bc.headers;
          out.initialBlockDownload = bc.initialblockdownload;
          out.verificationProgress = bc.verificationprogress;
          out.chain = bc.chain;
          return out;
        }
        out.error = (exec.stderr || exec.stdout || '').trim() || 'DAEMON SYNCING · blockchain synchronization in progress';
      }
    }

    // Monitoring must not start the template or substitute a local daemon.
    if (readOnly) {
      if (!insp.ok) { out.status='unavailable'; }
      return out;
    }
    // If no template container is running, optionally test a local template
    // daemon by datadir only. This still never uses the node RPC host.
    const cli = path.join(BTCZ_BIN_TARGET_DIR, 'bitcoinz-cli');
    if (fs.existsSync(cli)) {
      const args = [`-datadir=${BTCZ_TEMPLATE_TARGET_DIR}`, 'getblockchaininfo'];
      const info = spawnSync(cli, args, { encoding:'utf8', timeout: 5000 });
      if (info.status === 0 && String(info.stdout || '').trim().startsWith('{')) {
        const bc = JSON.parse(info.stdout);
        out.running = true;
        out.status = 'running';
        out.rpcOk = true;
        out.blocks = bc.blocks;
        out.headers = bc.headers;
        out.initialBlockDownload = bc.initialblockdownload;
        out.verificationProgress = bc.verificationprogress;
        out.chain = bc.chain;
        return out;
      }
      if (!out.error) out.error = (info.stderr || info.stdout || '').trim();
    } else {
      out.error = `bitcoinz-cli missing at ${cli}`;
    }
    const rp = readTemplateDebugProgress();
    if (rp) {
      out.reindexProgress = rp;
      out.blocks = rp.height ?? out.blocks;
      out.progressPercent = rp.percent;
    }
  } catch (e) { out.error = e.message; }
  return out;
}

app.get('/api/controller/template-daemon/status',(req,res)=>{
  try { res.json({ok:true, daemon: templateDaemonStatus(req.query.readonly==='1')}); }
  catch(err){ res.status(500).json({error:err.message}); }
});


app.get('/api/controller/params/status',(req,res)=>{
  try { res.json({ok:true,params:paramsStatus()}); }
  catch(err){ res.status(500).json({error:err.message}); }
});

app.get('/api/controller/binaries/status',(req,res)=>{
  try { res.json({ok:true,binaries:binaryStatus()}); }
  catch(err){ res.status(500).json({error:err.message}); }
});

app.post('/api/controller/binaries/update',(req,res)=>{
  try{
    const script = process.env.UPDATE_BINARIES_SCRIPT || '/app/bin/update-binaries-controller.sh';
    const out = sh(script, [], {env:{...process.env, BTCZ_BIN_TARGET_DIR, BTCZ_BINARY_SOURCE_ZD, BTCZ_BINARY_SOURCE_CLI}});
    const bs = binaryStatus();
    statusPatch({binaries:bs});
    res.json({ok:true,output:out,binaries:bs});
  }catch(err){ statusPatch({binaryUpdate:'error',error:err.message}); res.status(500).json({error:err.message}); }
});

app.get('/health',(req,res)=>res.json({ok:true,time:new Date().toISOString()}));
app.listen(PORT,'0.0.0.0',()=>console.log(`btcz rescue controller listening on ${PORT}`));
