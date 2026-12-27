'use strict';
// Read-only public projection. No credentials, raw hex, logs, OPIDs or host metrics.
const txid = v => typeof v === 'string' && /^[a-f0-9]{64}$/i.test(v) ? v.toLowerCase() : null;
const label = v => typeof v === 'string' && /^[a-z0-9_-]{1,80}$/i.test(v) ? v : null;
const address = v => typeof v === 'string' && /^(?:t[13][1-9A-HJ-NP-Za-km-z]{25,60}|zs1[a-z0-9]{50,100})$/.test(v) ? v : null;
const number = v => typeof v === 'number' && Number.isFinite(v) && v >= 0 ? v : null;
const terminal = new Set(['completed_no_wipe','completed','shamir_recovery_complete','shamir_backup_verified','broadcasted','failed','wipe_refused','broadcast_failed']);
const keys = ['k1','k2','k3'];
function receipts(...groups) {
  const map = new Map();
  for (const group of groups) for (const entry of Array.isArray(group)?group:[]) {
    const id=txid(entry?.txid);
    if(!id) continue;
    const old=map.get(id)||{txid:id};
    const phase=label(entry.phase);
    const confirmations=Number.isSafeInteger(entry.confirmations)&&entry.confirmations>=0?entry.confirmations:null;
    const detectedAt=typeof entry.detectedAt==='string' && /^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$/.test(entry.detectedAt)?entry.detectedAt:null;
    map.set(id,{...old,...(phase?{phase}:{}),...(confirmations!==null?{confirmations}:{}),...(detectedAt?{detectedAt}:{}),...(number(entry.amount)!==null?{amount:entry.amount}:{}),...(address(entry.destination)?{destination:entry.destination}:{})});
  }
  return Array.from(map.values()).sort((a,b)=>{
    const rank=x=>x.phase?.startsWith('shield')?0:x.phase?.startsWith('return')?1:2;
    return rank(a)-rank(b)||(a.detectedAt||'').localeCompare(b.detectedAt||'');
  });
}
function summarize({sid,plan={},status={},safe={},archive=[],broadcast=[],cleaned={},live=null,relayPort=null}) {
  if(!sid) return {sessionId:null,phase:'idle',receipts:[],nodeAlive:false};
  if(plan?.sessionId!==sid) plan={};
  if(status?.sessionId!==sid) status={};
  if(safe?.sessionId!==sid) safe={};
  if(live?.sessionId!==sid) live=null;
  const removed=cleaned?.sessionId===sid||status.hostCleaned===true||['removed','destroyed'].includes(status.docker);
  // The durable local terminal result wins over transient or older telemetry.
  const durable=terminal.has(status.phase)?status:terminal.has(safe.phase)?safe:
    Date.parse(safe.updatedAt)>Date.parse(status.updatedAt||'1970-01-01')?safe:status;
  const fresh=live&&number(live.hostSampleAge)!==null&&live.hostSampleAge<=25&&!removed;
  const reported=fresh?live.hostSample?.KEYS:null;
  const phase=(plan.rescueMode==='t3_transparent_spendable' && receipts(broadcast).length && !terminal.has(durable.phase))?'broadcasted':label(durable.phase)||'unknown';
  const returnProof=[status,safe].map(s=>s.returnVerification).filter(v=>v?.sessionId===sid&&v.zeroBalance===true&&txid(v.txid)&&Number.isSafeInteger(v.confirmations)&&v.confirmations>=2).map(v=>({...v,phase:'returning'}));
  const proof=receipts(archive,status.txids,safe.txids,broadcast,returnProof);
  const finished=terminal.has(phase);
  const livePhase=!finished&&reported&&reported[3]!=='unknown'?label(reported[3]):null;
  const deploying=!finished&&!livePhase&&live?.active&&live.completed!==true&&live.failed!==true&&phase==='unknown';
  const docker=removed?'removed':label(fresh?live.hostSample?.CONTAINER||durable.docker:durable.docker);
  const validPort=p=>/^[0-9]{1,5}$/.test(String(p??''))&&Number(p)>=1&&Number(p)<=65535?Number(p):null;
  const signingPort=!removed&&!finished&&!live?.failed&&['running','remote_running'].includes(docker)?validPort(relayPort)||validPort(durable.sshPort):null;
  const allowedState=v=>['received','connected','authorized','disconnected'].includes(v)?v:'waiting';
  const keyholders=Object.fromEntries(keys.map((k,i)=>{
    const values=[status.keyholders?.[k],safe.keyholders?.[k],reported?.[i]];
    return [k,values.includes('received')?'received':allowedState(reported?.[i]||durable.keyholders?.[k])];
  }));
  const est=plan.transactionPreview?.utxoEstimate||plan.feePolicy?.utxoEstimate||{};
  const shamir={backup:keys.filter(k=>status.shamirBackup?.backupConfirmed?.[k]===true||safe.shamirBackup?.backupConfirmed?.[k]===true).length,
    recovery:keys.filter(k=>status.shamirBackup?.recoveryReceived?.[k]===true||safe.shamirBackup?.recoveryReceived?.[k]===true).length};
  return {sessionId:sid,stream:label(plan.stream||plan.streamId||live?.stream),mode:label(plan.zwalletMode==='verify'?'verify_backup':plan.zwalletMode==='return'?'recover_wallet':plan.rescueMode),
    source:address(plan.t3Source),destination:plan.zwalletMode==='verify'?null:address(plan.transactionPolicy?.destination||plan.t3Return||plan.t3Source),
    amount:plan.zwalletMode==='return'?null:number(plan.coinbasePlan?.totalAmount??est.selectedAmount??est.amount),required:number(plan.required),total:number(plan.total),keyholders,shamir,
    phase:deploying?'deploying':livePhase||phase,docker,signingPort,
    nodeAlive:!!(fresh&&live.nodeAlive===true),nodeSampleAge:fresh?live.hostSampleAge:null,operation:!finished&&live?.active?live.operation:null,
    deploymentFailed:!finished&&live?.failed===true,receipts:proof,updatedAt:durable.updatedAt||null};
}
module.exports={summarize,receipts};
