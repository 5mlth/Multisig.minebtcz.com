const $ = (id) => document.getElementById(id);
let lastStatus = null;

function pill(el, text, cls='') { if (!el) return; el.textContent = text || '-'; el.className = 'pill ' + cls; }
function esc(s){return String(s ?? '').replace(/[&<>'"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;',"'":'&#39;','"':'&quot;'}[c]));}
async function api(path, opts={}){
  const r = await fetch(path, {headers:{'Content-Type':'application/json'}, cache:'no-store', ...opts});
  const txt = await r.text(); let data; try{data=JSON.parse(txt)}catch{data={raw:txt}}
  if(!r.ok) throw new Error(data.error || data.raw || r.statusText);
  return data;
}
function phaseClass(phase){
  if(['broadcasted','completed','completed_no_wipe'].includes(phase)) return 'ok';
  if(phase === 'debug_retained') return 'danger';
  if(['failed','start_failed','broadcast_failed','coinbase_missing','wipe_refused'].includes(phase)) return 'danger';
  if(['idle','prepared','ssh_start_authorized','start_requested','ready_for_keys','preparing_node','shielding','returning','verifying','coinbase_wallets_rebuilt','redeem_validating','redeem_validation_ok','rescue_plan_loaded','waiting_keys','keys_ready','starting_local_offline_daemon','direct_fast_creating_raw','signing_all','direct_fast_decoding','awaiting_broadcast','direct_fast_final_hex_ready','direct_fast_signed'].includes(phase)) return 'warn';
  return '';
}
function fpLines(plan){
  const c = plan?.customSshQuorum;
  if(c?.enabled && Array.isArray(c.keys) && c.keys.length){
    return c.keys.map((k,i)=>`${k.slot || 'K'+(i+1)}: ${k.fingerprint || '-'} ${k.comment ? '('+k.comment+')':''}`).join('\n');
  }
  const ssh = plan?.ssh || {};
  return ['k1','k2','k3'].map(k=>`${k.toUpperCase()}: ${ssh[k]?.fingerprint || '-'} ${ssh[k]?.masked ? '· '+ssh[k].masked : ''}`).join('\n');
}
function keyholderLine(st){
  const k = st?.keyholders || {};
  return ['k1','k2','k3'].map(x=>{ const v=['received','connected','disconnected','authorized'].includes(k[x])?k[x]:'unknown'; return `${x.toUpperCase()}=${v === 'received' ? '✅ received' : v}`; }).join(' · ');
}
function essential(status, plan, data){
  const out = [];
  out.push(`phase: ${status.phase || '-'}`);
  out.push(`docker: ${status.docker || '-'}`);
  if(status.container) out.push(`container: ${status.container}`);
  if(status.sshPort) out.push(`rescue ssh: ssh -tt -o IdentitiesOnly=yes -i ~/.ssh/btcz_rescue_keyholder -p ${status.sshPort} keyholder@${location.hostname}`);
  if(status.startAuthorization?.ok || status.startAuthorization?.auth?.ok) out.push(`start auth: ok`);
  if(status.debugRetained) out.push(`debug retained: ${status.debugReason || 'true'}`);
  if(status.purgeAllowed) out.push('purge: allowed from SSH jail option 4');
  if(status.error) out.push(`error: ${status.error}`);
  if(status.broadcastError?.error) out.push(`broadcast error: ${status.broadcastError.error}`);
  if(status.txids?.length) out.push(`txid: ${status.txids.map(t=>t.txid).join(', ')}`);
  if(status.opids?.length) out.push('opids:\n' + status.opids.map(o => `  ${o.status || '-'} · ${o.type || '-'} · ${o.batchId || '-'} · ${o.opid}`).join('\n'));
  if(status.broadcastBy) out.push(`broadcast by: ${status.broadcastBy}`);
  if(status.remoteDocker?.statusLine) out.push(`host docker: ${status.remoteDocker.statusLine}`);
  const dbg = status.debugFiles || {};

  if(data?.network?.currentHeight) out.push(`height: ${data.network.currentHeight}`);
  return out.join('\n');
}
function generalMessage(status, plan){
  const phase = status.phase || 'idle';
  if(!plan) return 'Aucun rescue préparé. Prépare un plan ou utilise le SSH jail keyholder.';
  if(phase === 'prepared') return 'Plan prêt. Autorise START avec le SSH jail keyholder, puis appuie sur START Docker Rescue.';
  if(phase === 'ssh_start_authorized') return 'START autorisé par SSH. Tu peux appuyer sur START Docker Rescue.';
  if(phase === 'start_requested') return 'START demandé. Le controller démarre le Docker rescue en arrière-plan.';
  if(phase === 'ready_for_keys' || phase === 'waiting_keys') return 'Docker rescue prêt. En attente des clés privées BTCZ des keyholders.';
  if(phase === 'keys_ready') return 'Les 3 clés sont reçues. Import privkeys/redeemScript et reconstruction addmultisigaddress.';
  if(phase === 'host_node_starting') return 'Démarrage bitcoinzd dans le host docker; attente RPC local.';
  if(phase === 'host_node_not_running') return 'ERREUR: bitcoinzd ne répond pas dans le host docker.';
  if(phase === 'opid_pool_wait') return 'Attente: un opid zcash/BTCZ est encore queued/executing dans le pool.';
  if(phase === 'starting_local_offline_daemon') return 'Daemon local éphémère en démarrage.';
  if(phase === 'direct_fast_creating_raw') return 'Création du raw hex local avec bitcoinz-cli.';
  if(phase === 'signing_all') return 'Signature 3-of-3 en cours avec les clés reçues.';
  if(phase === 'direct_fast_decoding' || phase === 'direct_fast_signed' || phase === 'direct_fast_final_hex_ready') return 'Hex final signé prêt. Vérifie puis broadcast.';
  if(phase === 'awaiting_broadcast') return 'Hex final signé prêt. En attente du broadcast par le contrôleur RPC.';
  if(phase === 'coinbase_wallets_rebuilt') return 'Coinbase production : 3 wallets rebuilt/importés, validation redeem en cours.';
  if(phase === 'redeem_validating') return 'Coinbase production : décodage du redeemscript original et validation des wallets.';
  if(phase === 'redeem_validation_ok') return 'Coinbase production : redeem original validé, plan prêt à exécuter.';
  if(phase === 'rescue_plan_loaded') return 'Coinbase production : plan coordinateur chargé, aucun scan UTXO dans le rescue.';
  if(String(phase).startsWith('shielding_batch_')) return 'Coinbase production : z_shieldcoinbase batch en cours.';
  if(String(phase).startsWith('returning_batch_')) return 'Coinbase production : retour du batch vers la T3 originale.';
  if(phase === 'shielding') return 'Coinbase production : z_shieldcoinbase en cours vers z-temp.';
  if(phase === 'returning') return 'Retour z_sendmany vers la T3 officielle en cours.';
  if(phase === 'broadcasted') return 'Broadcast réussi.';
  if(phase === 'completed_no_wipe') return 'Coinbase production terminée avec succès. Le conteneur est gardé ouvert pour diagnostic; le cleanup reste volontairement en attente.';
  if(phase === 'completed') return 'Rescue terminé avec succès et conteneur nettoyé.';
  if(phase === 'debug_retained') return `DEBUG RETAINED: ${status.debugReason || 'terminal failure'} — container gardé ouvert pour diagnostic. Utilise le SSH jail option 4 pour purge safe.`;
  if(String(phase).includes('failed') || phase === 'coinbase_missing') return 'Erreur détectée. Lis le log essentiel ci-dessous.';
  return 'Rescue actif. Surveille le statut général.';
}

// Presentation only: use fresh host telemetry for the same session, never for authorization.
function displayRescueStatus(data){
  const st=data.status||{}, live=data.liveDashboard, sid=data.current?.sessionId;
  if(!sid || live?.sessionId!==sid || typeof live.hostSampleAge!=='number' || live.hostSampleAge>25 || live.hostSampleAge<0) return st;
  const keys=live.hostSample?.KEYS;
  if(!Array.isArray(keys)||keys.length!==5) return st;
  const keyholders={...st.keyholders};
  ['k1','k2','k3'].forEach((k,i)=>{
    if(keys[i]==='received'||(keyholders[k]!=='received'&&['authorized','connected','disconnected'].includes(keys[i]))) keyholders[k]=keys[i];
  });
  const terminal=['completed','completed_no_wipe','debug_retained','failed','wipe_refused','broadcasted'].includes(st.phase);
  return {...st,keyholders,phase:!terminal&&keys[3]&&keys[3]!=='unknown'?keys[3]:st.phase};
}

function renderCoinbaseProductionFlow(status, plan){
  if(!plan || plan.rescueMode !== 'coinbase_production') return '-';
  const logs = Array.isArray(status.terminalLog) ? status.terminalLog : [];
  const ev = new Set(logs.map(x => x.event));
  const phase = status.phase || '';
  const opids = Array.isArray(status.opids) ? status.opids : [];
  const completedSuccess = ['completed_no_wipe','completed'].includes(phase) || ev.has('coinbase_production_complete');
  const retainedSuccess = phase === 'completed_no_wipe' || (completedSuccess && status.debugRetained === true);
  const kh = status.keyholders || {};
  const keyCountRaw = ['k1','k2','k3'].filter(k => String(kh[k]||'').includes('received')).length;
  const keyCount = keyCountRaw;
  const batchPhase = /^(shielding|returning)_batch_(\d+)$/.exec(phase);
  const batchNo = batchPhase ? Number(batchPhase[2]) : 0;
  const planLoaded = completedSuccess || !!batchPhase || ['rescue_plan_loaded','verifying'].includes(phase) || ev.has('rescue_plan_loaded');
  const validated = planLoaded || phase==='redeem_validation_ok' || ev.has('redeem_validation_ok');
  const imported = validated || phase==='coinbase_wallets_rebuilt' || ev.has('coinbase_wallets_rebuilt');
  const keysCollected = imported || keyCount===3 || ['keys_ready','importing_keys','redeem_validating','rescanning'].includes(phase) || ev.has('keys_ready');
  const cp = plan.coinbasePlan || {};
  const rd = plan.redeemDecoded || {};
  const check = (done, active=false) => done ? '[✓]' : (active ? '[⟳]' : '[ ]');
  const hasBatchComplete = completedSuccess || ev.has('coinbase_batch_complete');
  const lines = [];
  lines.push(`${check(true)} 1. Coordinator preflight analysis`);
  lines.push(`     Stream selected: ${plan.stream || plan.streamId || '-'}`);
  lines.push(`     Source T3 verified: ${plan.t3Source || '-'}`);
  lines.push(`     Coinbase UTXOs scanned by coordinator: ${cp.totalDetectedCoinbaseUtxos ?? '-'}`);
  lines.push(`     Total amount planned: ${cp.totalAmount ?? '-'} BTCZ`);
  lines.push('');
  lines.push(`${check(!!cp.expectedBatchCount)} 2. Coordinator transaction planning`);
  lines.push(`     Max 2 MB consensus batches built: ${cp.expectedBatchCount || 0}`);
  (cp.batches || []).slice(0,8).forEach(b => lines.push(`     Batch ${b.batchId || b.batchIndex}: ${b.inputCount} UTXO · ${b.estimatedBytes} bytes · ${b.amount} BTCZ`));
  if((cp.batches || []).length > 8) lines.push(`     ... ${cp.batches.length-8} more batch(es)`);
  lines.push('');
  lines.push(`${check(true)} 3. Coordinator rescue package generation`);
  lines.push('     coinbase-utxos.json');
  lines.push('     rescue-plan.json');
  lines.push(`     expected batch count: ${cp.expectedBatchCount || 0}`);
  lines.push(`     expected destination T3: ${plan.t3Return || plan.t3Source || '-'}`);
  lines.push('');
  lines.push(`${check(['prepared','ssh_start_authorized','start_requested'].includes(phase) || status.docker)} 4. Rescue package finalized`);
  lines.push('     Bootstrap selected/rebuilt');
  lines.push('     Deployment package ready');
  lines.push('');
  lines.push(`${check(status.docker && status.docker !== 'stopped', phase === 'start_requested')} 5. Host creation / deploy / bootstrap ready`);
  lines.push('');
  lines.push(`${check(keysCollected, ['ready_for_keys','waiting_keys'].includes(phase))} 6. Waiting keyholders K1/K2/K3`);
  lines.push(`     K1: ${kh.k1 || '-'}`);
  lines.push(`     K2: ${kh.k2 || '-'}`);
  lines.push(`     K3: ${kh.k3 || '-'}`);
  if(keysCollected && keyCount<3) lines.push('     Quorum reached by reported flow; individual receipts unavailable.');
  lines.push('');
  lines.push(`${check(keysCollected)} 7. 3/3 privkeys received`);
  lines.push(`${check(imported, ['importing_keys','redeem_validating','rescanning'].includes(phase))} 7.1 Import privkeys → rebuild multisig → rescan`);
  lines.push('');
  lines.push(`${check(imported || validated || phase==='rescanning', phase === 'redeem_validating')} 8. Decoding original redeemscript`);
  lines.push(`     reqSigs: ${rd.reqSigs ?? plan.required ?? '-'}`);
  lines.push(`     totalKeys: ${rd.totalKeys ?? plan.total ?? '-'}`);
  lines.push(`     Expected T3: ${rd.p2sh || plan.t3Source || '-'}`);
  lines.push('');
  lines.push(`${check(validated, phase === 'redeem_validating')} 9. Verifying imported wallets`);
  lines.push('     Wallet match required: 3/3');
  lines.push('     Stream T3 must be ismine=true, iswatchonly=false');
  lines.push('');
  lines.push(`${check(validated)} 10. Redeem validation OK`);
  lines.push(`      Stream: ${plan.stream || plan.streamId || '-'}`);
  lines.push(`      Quorum: ${plan.required || '-'}-of-${plan.total || '-'}`);
  lines.push('');
  lines.push(`${check(planLoaded || hasBatchComplete)} 11. Rescue plan loaded`);
  lines.push(`      Planned batches: ${cp.expectedBatchCount || 0}`);
  lines.push(`      Planned amount: ${cp.totalAmount ?? '-'} BTCZ`);
  (cp.batches || []).forEach((b, i) => lines.push(`${check(completedSuccess || phase==='verifying' || batchNo>i+1 || (batchPhase?.[1]==='returning' && batchNo===i+1), phase === 'shielding_batch_'+(i+1))} ${12+i}. Executing shield batch ${b.batchId || ('#'+(i+1))}`));
  const base = 12 + (cp.batches || []).length;
  lines.push(`${check(completedSuccess || ev.has('coinbase_production_complete'), String(phase).startsWith('returning_batch_'))} ${base}. Returning funds to original T3`);
  if(status.opids?.length){
    lines.push('');
    lines.push('OPID ledger:');
    status.opids.forEach(o => lines.push(`     ${o.status || '-'} · ${o.type || '-'} · ${o.batchId || '-'} · ${o.opid}`));
  }
  lines.push(`${check(completedSuccess || ev.has('coinbase_production_complete'))} ${base+1}. Temporary Zwallet balance = 0`);
  const dockerStopped = ['stopped','destroyed','removed'].includes(String(status.docker || '').toLowerCase());
  const cleanupDone = phase === 'completed' && dockerStopped;
  lines.push(`${check(cleanupDone, retainedSuccess)} ${base+2}. Cleanup / destroy docker`);
  if (retainedSuccess) lines.push('      Pending: container intentionally retained for diagnostics');
  lines.push(`${check(completedSuccess)} ${base+3}. Complete`);
  return lines.join('\n');
}

let refreshing=false;
async function refreshStatus(){
  if(refreshing)return;
  refreshing=true;
  try{
    const data = await api('/api/rescue/status?_=' + Date.now(), {signal:AbortSignal.timeout(10000)});
    lastStatus = data;
    const st = data.status || {};
    const plan = data.current?.plan || null;
    const phase = st.phase || 'idle';
    const visiblePhase=displayRescueStatus(data).phase||phase;
    pill($('generalState'), visiblePhase, phaseClass(visiblePhase));
    $('sessionId').textContent = data.current?.sessionId || st.sessionId || '-';
    $('streamMode').textContent = plan ? `${plan.stream || plan.streamId || '-'} / ${plan.rescueMode || '-'}` : '-';
    $('source').textContent = plan?.t3Source || '-';
    $('destination').textContent = plan?.transactionPolicy?.destination || plan?.t3Return || '-';
    const displayed=displayRescueStatus(data);
    $('keyholders').textContent = keyholderLine(displayed);
    const n = data?.network || {};
    $('nodeStatus').textContent = n?.rpcOk ? `RPC OK · ${n.currentHeight || n.blocks || '-'} blocks` : `RPC ERR ${n.rpcError || ''}`;
    const d = data?.daemon || {};
    if ($('templateDaemonStatus')) {
      if (d?.running && d?.rpcOk) {
        const pct = d.percent ?? ((Number(d.verificationProgress || 0))*100).toFixed(2);
        const synced = Number(d.blocks || 0) >= Number(d.headers || 0) && !d.initialBlockDownload;
        $('templateDaemonStatus').textContent = synced
          ? `TEMPLATE READY · blockchain synchronized · ${d.blocks || '-'} / ${d.headers || '-'} · ${pct}%`
          : `DAEMON SYNCING · blockchain synchronization in progress · ${d.blocks || '-'} / ${d.headers || '-'} · ${pct}%`;
      } else if (d?.running) {
        $('templateDaemonStatus').textContent = 'DAEMON SYNCING · blockchain synchronization in progress';
      } else $('templateDaemonStatus').textContent = `${(d.status || 'stopped').toUpperCase()}${d.error ? ' · '+d.error : ''}`;
    }
    const hd = data?.hostDocker || st?.remoteDocker || null;
    if ($('dockerHostStatus')) $('dockerHostStatus').textContent = hd?.docker ? `${hd.docker}${hd.container ? ' · '+hd.container : ''}${hd.ports ? ' · '+hd.ports : ''}` : (st?.docker ? `${st.docker}${st.container ? ' · '+st.container : ''}${st.sshPort ? ' · ssh:'+st.sshPort : ''}` : '-');
    $('generalMessage').textContent = generalMessage(displayed, plan);
    $('fingerprints').innerHTML = `<pre style="margin:0;max-height:none">${esc(fpLines(plan))}</pre>`;
    $('essentialLog').textContent = essential(displayed, plan, data);
    if ($('coinbaseFlowBox')) $('coinbaseFlowBox').textContent = renderCoinbaseProductionFlow(displayed, plan);

    const dbg = st?.debugFiles || {};
    const signedObjToText = (obj) => {
      if (!obj) return '-';
      const hex = obj.hex || obj.signedHex || obj.finalHex || '';
      const complete = obj.complete;
      const errs = Array.isArray(obj.errors) && obj.errors.length ? '\nerrors: ' + JSON.stringify(obj.errors) : '';
      if (hex) return `complete: ${complete === undefined ? '-' : complete}\nbytes: ${Math.floor(String(hex).length/2)}\nhex: ${hex}${errs}`;
      try { return JSON.stringify(obj, null, 2); } catch { return String(obj); }
    };
    if ($('signedK1Box')) $('signedK1Box').textContent = signedObjToText(dbg.directSignedK1);
    if ($('signedK2Box')) $('signedK2Box').textContent = signedObjToText(dbg.directSignedK2);
    if ($('signedK3Box')) $('signedK3Box').textContent = signedObjToText(dbg.directSignedK3);
    if ($('rawHexBox')) $('rawHexBox').textContent = dbg.directRawHex || '-';

    const finalHex = st?.debugFiles?.directFinalHex || data?.finalHex || ''; // v192 fallback from top-level API
    if ($('finalHexBox')) $('finalHexBox').textContent = finalHex || '-';
    if ($('copyFinalHexBtn')) $('copyFinalHexBtn').disabled = !finalHex;
    if ($('broadcastBtn')) $('broadcastBtn').disabled = !finalHex;
    if ($('broadcastMsg')) {
      if (st?.txids?.length) $('broadcastMsg').textContent = 'Broadcast réussi: ' + st.txids.map(t=>t.txid).join(', ');
      else if (st?.broadcastError?.error) $('broadcastMsg').textContent = 'Broadcast error: ' + st.broadcastError.error;
      else if (finalHex) $('broadcastMsg').textContent = 'Hex final prêt (' + Math.floor(finalHex.length/2) + ' bytes).';
      else $('broadcastMsg').textContent = 'Le hex final apparaît ici quand les 3 signatures sont complètes.';
    }
    $('startBtn').disabled = !(plan && ['ssh_start_authorized','prepared','start_requested'].includes(phase) && ['ssh_start_authorized','prepared','start_requested'].includes(visiblePhase));
    window.rescueHD?.renderPublic(data);
  }catch(e){
    window.rescueHD?.renderPublicError();
    pill($('generalState'), 'error', 'danger');
    $('generalMessage').textContent = e.message;
  }finally{refreshing=false;}
}
$('prepareBtn').addEventListener('click', async()=>{
  if(window.rescueHD?.mismatch())return;
  $('prepareMsg').textContent = 'Préparation...';
  try{
    const body = {
      rescueMode: $('rescueMode').value,
      t3Source: $('t3Source').value.trim(),
      redeemScript: $('redeemScript').value.trim(),
      returnDestination: $('t3ReturnInput').value.trim(),
      returnAmountBtcz: $('returnAmountBtcz').value.trim(),
      feeRateSatByte: $('feeRateSatByte').value.trim() || '1',
      maxFeeBtcz: '0.001',
      minAutoFeeBtcz: $('rescueMode').value === 'coinbase_production' ? '0.0001' : '0',
      scanFromHeight: Number($('scanFromHeight').value || 0),
      expiryBlocks: Number($('expiryBlocks').value || 500),
      coinbaseSelectionMode: $('coinbaseSelectionMode') ? $('coinbaseSelectionMode').value : 'first',
      ssh: {k1:'ssh-ed25519 placeholder1 placeholder-k1', k2:'ssh-ed25519 placeholder2 placeholder-k2', k3:'ssh-ed25519 placeholder3 placeholder-k3'}
    };
    const data = await api('/api/rescue/prepare',{method:'POST',body:JSON.stringify(body)});
    $('prepareMsg').textContent = `Plan prêt: ${data.sessionId || data.plan?.sessionId || '-'} · ${data.plan?.planHash || '-'}`;
    await refreshStatus();
  }catch(e){ $('prepareMsg').textContent = 'Erreur: ' + e.message; }
});
$('startBtn').addEventListener('click', async()=>{
  if(window.rescueHD?.mismatch())return;
  const plan = lastStatus?.current?.plan;
  const msg = `START Docker Rescue\n\nSession: ${lastStatus?.current?.sessionId || '-'}\nMode: ${plan?.rescueMode || '-'}\nSource: ${plan?.t3Source || '-'}\nDestination: ${plan?.transactionPolicy?.destination || plan?.t3Return || '-'}\n\nFingerprints:\n${fpLines(plan)}\n\nAssure-toi que les fingerprints sont bons avant START.`;
  if(!confirm(msg)) return;
  try{ const data = await api('/api/rescue/start',{method:'POST',body:JSON.stringify({})}); $('prepareMsg').textContent = `START demandé: ${data.sessionId}`; await refreshStatus(); }
  catch(e){ $('prepareMsg').textContent = 'Erreur START: ' + e.message; }
});

if ($('copyFinalHexBtn')) $('copyFinalHexBtn').addEventListener('click', async()=>{
  if(window.rescueHD?.mismatch())return;
  const hex = lastStatus?.status?.debugFiles?.directFinalHex || lastStatus?.finalHex || '';
  if (!hex) return;
  try { await navigator.clipboard.writeText(hex); $('broadcastMsg').textContent = 'Final hex copié.'; }
  catch { $('broadcastMsg').textContent = 'Copie impossible automatiquement. Sélectionne le hex manuellement.'; }
});
if ($('broadcastBtn')) $('broadcastBtn').addEventListener('click', async()=>{
  if(window.rescueHD?.mismatch())return;
  const hex = lastStatus?.status?.debugFiles?.directFinalHex || lastStatus?.finalHex || '';
  if (!hex) return;
  if(!confirm('Broadcast le final hex signé maintenant via le RPC original synchronisé?')) return;
  $('broadcastMsg').textContent = 'Broadcast en cours...';
  try{
    const data = await api('/api/rescue/broadcast',{method:'POST',body:JSON.stringify({})});
    $('broadcastMsg').textContent = data?.txids?.length ? ('Broadcast OK: ' + data.txids.map(t=>t.txid).join(', ')) : 'Broadcast demandé.';
    await refreshStatus();
  }catch(e){ $('broadcastMsg').textContent = 'Erreur broadcast: ' + e.message; await refreshStatus(); }
});

setInterval(refreshStatus, 2500);
refreshStatus();
