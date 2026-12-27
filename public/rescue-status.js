(() => {
  'use strict';
  const el=id=>document.getElementById(id);
  const put=(id,v)=>el(id).textContent=v??'—';
  const token=/^#live=([a-f0-9]{64})$/.exec(location.hash)?.[1];
  if(token) history.replaceState(null,'',location.pathname+location.search);
  const done=new Set(['completed','completed_no_wipe','shamir_recovery_complete','shamir_backup_verified']);
  const failed=new Set(['failed','wipe_refused','broadcast_failed']);
  const modes={coinbase_production:'Coinbase rescue',t3_transparent_spendable:'Transparent multisig',verify_backup:'Verify Z wallet backup',recover_wallet:'Recover Z wallet'};
  const human=x=>typeof x==='string'?x.replaceAll('_',' ').replace(/^./,c=>c.toUpperCase()):'—';
  const fmt=x=>typeof x==='number'?x.toLocaleString('en-US',{maximumFractionDigits:8})+' BTCZ':'—';
  function heart(alive){const h=el('nodeHeart');h.classList.toggle('alive',alive);h.textContent=alive?'♥':'♡';h.title=alive?'Rescue bitcoinzd running':'Rescue node not confirmed';h.setAttribute('aria-label',h.title);}
  function proofLabel(p){
    if(/^shielding_batch_\d+$/.test(p.phase))return 'Shield · batch '+p.phase.split('_').pop();
    if(/^returning_batch_\d+$/.test(p.phase))return 'Return to source · batch '+p.phase.split('_').pop();
    if(p.phase?.startsWith('return'))return 'Return to source';
    if(p.phase?.startsWith('shield'))return 'Shield transaction';
    return 'Transaction';
  }
  function renderProof(p){
    const row=document.createElement('article');row.className='proof';
    const head=document.createElement('div');head.className='proof-head';
    const title=document.createElement('strong');title.textContent=proofLabel(p);
    const state=document.createElement('span');state.textContent=Number.isInteger(p.confirmations)?p.confirmations+' confirmations recorded':'TXID recorded · verify on explorer';
    head.append(title,state);
    const id=document.createElement('div');id.className='txid';id.textContent=p.txid;
    const actions=document.createElement('div');actions.className='proof-actions';
    const copy=document.createElement('button');copy.type='button';copy.textContent='Copy TXID';
    copy.addEventListener('click',async()=>{try{await navigator.clipboard.writeText(p.txid);copy.textContent='Copied';}catch{copy.textContent='Select TXID to copy';}});
    const link=document.createElement('a');link.href='https://explorer.example.invalid/tx/'+p.txid;link.target='_blank';link.rel='noopener noreferrer';link.textContent='View on explorer ↗';
    actions.append(copy,link);row.append(head,id);
    if(typeof p.amount==='number'||p.destination){const detail=document.createElement('p');detail.className='muted';detail.textContent=[typeof p.amount==='number'?fmt(p.amount):null,p.destination].filter(Boolean).join(' · ');row.append(detail);}
    row.append(actions);return row;
  }
  let proofKey='',busy=false,heartTimer;
  function render(s){
    clearTimeout(heartTimer);heart(s.nodeAlive===true&&s.docker!=='removed');
    heartTimer=setTimeout(()=>heart(false),Math.min(6000,Math.max(0,(25-(s.nodeSampleAge??25))*1000)));
    const status=el('status'),phase=s.phase;
    let label=phase==='idle'?'No active transaction':phase==='shamir_backup_verified'?'Backup verified · no transfer':phase==='broadcasted'?'Broadcast · verify on chain':done.has(phase)?'Completed':human(phase);
    if(s.deploymentFailed)label='Deployment failed';
    status.textContent=label;status.className='pill '+(done.has(phase)?'ok':failed.has(phase)||s.deploymentFailed?'error':phase==='idle'?'':'wait');
    put('operation',s.operation);el('operation').hidden=!s.operation;
    put('amount',fmt(s.amount));put('quorum',s.required&&s.total?s.required+' of '+s.total:'—');
    put('mode',[s.stream,modes[s.mode]||human(s.mode)].filter(v=>v&&v!=='—').join(' / ')||'—');
    put('source',s.source);put('destination',s.mode==='verify_backup'?'No transfer':s.destination);put('session',s.sessionId);
    put('docker',s.docker==='removed'?'Removed':human(s.docker));
    const port=s.signingPort;
    const valid=Number.isInteger(port)&&port>0&&port<=65535;
    put('signingPort',valid?'TCP '+port+' · keyholder@'+location.hostname:s.docker==='removed'?'Closed (container removed)':'Not reported');
    el('sshCommandRow').hidden=el('relayNote').hidden=!valid;
    put('sshCommand',valid?'ssh -tt -o IdentitiesOnly=yes -i ~/.ssh/YOUR_KEY -p '+port+' keyholder@'+location.hostname:'');
    const states=s.keyholders||{},keys=['k1','k2','k3'];const count=keys.filter(k=>states[k]==='received').length;
    put('keyCount',s.sessionId?count+' / 3 reported':'—');
    el('signers').replaceChildren(...keys.map(k=>{const d=document.createElement('div');d.className='signer '+(states[k]||'');const b=document.createElement('strong');b.textContent=k.toUpperCase();const a=document.createElement('span');a.textContent=s.sessionId?human(states[k]||'waiting'):'—';d.append(b,a);return d;}));
    const backup=s.shamir?.backup||0,recovery=s.shamir?.recovery||0;
    put('shamir','Shamir backup: '+backup+'/3 · Recovery: '+recovery+'/3');el('shamir').hidden=!(backup||recovery||['verify_backup','recover_wallet'].includes(s.mode));
    const proofs=(s.receipts||[]).filter(p=>/^[a-f0-9]{64}$/.test(p.txid));put('proofCount',proofs.length+' TXID'+(proofs.length===1?'':'s'));el('emptyProof').hidden=proofs.length>0;
    const key=JSON.stringify([s.sessionId,proofs]);if(key!==proofKey){el('proofs').replaceChildren(...proofs.map(renderProof));proofKey=key;}
    put('connection','Status received · '+new Date().toLocaleTimeString());
  }
  async function poll(){
    if(busy)return;busy=true;
    try{
      const r=await fetch('/api/rescue/summary',{cache:'no-store',headers:token?{Authorization:'Bearer '+token}:{},signal:AbortSignal.timeout(6000)});
      if(r.status===409){render({phase:'unknown',receipts:[]});put('connection','Private session no longer current. Open Home.');return;}
      if(!r.ok)throw Error('status unavailable');
      render(await r.json());
    }catch{heart(false);put('connection','Connection unavailable · last received status');}
    finally{busy=false;}
  }
  const healthLabels={ready:'Ready',syncing:'Syncing',rpc_wait:'RPC waiting',stopped:'Stopped',unavailable:'Unavailable'};
  function service(id,value){
    const state=value?.state||'unavailable',badge=el(id+'State');
    badge.textContent=healthLabels[state]||'Unavailable';
    badge.className='pill '+(state==='ready'?'ok':state==='stopped'||state==='unavailable'?'error':'wait');
    const height=Number.isInteger(value?.blocks)?value.blocks.toLocaleString('en-US')+' blocks'+(Number.isInteger(value.headers)?' / '+value.headers.toLocaleString('en-US'):'')+(typeof value.percent==='number'?' · '+value.percent.toFixed(2)+'%':''):'Height unavailable';
    put(id+'Height',height);
    put(id+'Port',Number.isInteger(value?.port)?'RPC '+value.port+' · internal':'RPC port unavailable');
  }
  let infraBusy=false;
  async function pollInfrastructure(){
    if(infraBusy)return;infraBusy=true;
    try{
      const r=await fetch('/api/rescue/infrastructure',{cache:'no-store',signal:AbortSignal.timeout(8000)});
      if(!r.ok)throw Error();
      const s=await r.json();service('template',s.template);service('reference',s.reference);
      put('wgPort',Number.isInteger(s.wireguardPort)?'UDP '+s.wireguardPort+' · configured':'—');
      put('infraUpdated',s.checkedAt?'Checked '+new Date(s.checkedAt).toLocaleTimeString():'Checked');
    }catch{service('template',null);service('reference',null);put('wgPort','—');put('infraUpdated','Check unavailable');}
    finally{infraBusy=false;}
  }
  el('copySSH').addEventListener('click',async()=>{try{await navigator.clipboard.writeText(el('sshCommand').textContent);el('copySSH').textContent='Copied';setTimeout(()=>el('copySSH').textContent='Copy SSH',1800);}catch{el('copySSH').textContent='Select command';}});
  poll();setInterval(poll,3000);
  pollInfrastructure();setInterval(pollInfrastructure,15000);
})();
