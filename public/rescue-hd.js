(() => {
  'use strict';
  const el=id=>document.getElementById(id), put=(id,v)=>el(id).textContent=v??'—';
  const num=x=>typeof x==='number'&&Number.isFinite(x)&&x>=0;
  const fmt=(x,d=1)=>num(x)?x.toLocaleString('en-US',{maximumFractionDigits:d,minimumFractionDigits:d}):'—';
  const pct=x=>num(x)?fmt(x)+'%':'—';
  const ratio=a=>a&&a[1]>0?100*a[0]/a[1]:null;
  const mib=x=>num(x)?fmt(x/1048576)+' MiB':'—';
  const gib=x=>num(x)?fmt(x/1073741824)+' GiB':'—';
  const speed=x=>num(x)?mib(x)+'/s':'—';
  const dur=x=>num(x)?[Math.floor(x/3600),Math.floor(x%3600/60),Math.floor(x%60)].map(v=>String(v).padStart(2,'0')).join(':'):'—';
  const width=(id,x)=>el(id).style.width=(num(x)?Math.min(100,x):0)+'%';
  const badge=(id,value,cls='')=>{put(id,value);el(id).className='pill '+cls;};
  const steps=['Select stream','Select rescue mode','Select dedicated host','Verify WireGuard / SSH','Prepare transaction plan','Build host package','Deploy over WireGuard','Start rescue / relay'];
  const tokenMatch=/^#live=([a-f0-9]{64})$/.exec(location.hash);
  let token=tokenMatch?.[1]||null, sample=null, publicData=null, publicOk=false, history=[], lastSampleAt=null, sampleReceivedAt=0, busy=false, expired=false;
  if(token) historyReplace();
  function historyReplace(){try{window.history.replaceState(null,'',location.pathname+location.search);}catch{}}
  const expanded=new Set();
  function workflow(s){
    el('workflow').replaceChildren(...steps.map((name,i)=>{
      const n=i+1, li=document.createElement('li');
      const state=!s?'unknown':n<s.stage||s.completed?'done':n===s.stage?s.failed?'failed':s.active?'active':'paused':'wait';
      li.className=state;
      for(const [cls,value] of [['step-num',String(n).padStart(2,'0')],['step-title',name],['step-state',state==='unknown'?'—':state.toUpperCase()]]){
        const p=document.createElement('span');p.className=cls;p.textContent=value;li.append(p);
      }
      const details=[...(s?.details?.[n]||[])];
      const plan=publicOk&&!mismatch()?publicData?.current?.plan:null;
      if(n===1&&plan)details.push('Source T3: '+plan.t3Source,...(plan.redeemDecoded?.addresses||[]).map((a,i)=>'T1 '+(i+1)+': '+a),'Return: '+(plan.t3Return||'—'));
      if(n===2&&plan)details.push('Mode: '+plan.rescueMode,'Expiry blocks: '+(plan.transactionPreview?.expiryBlocks??'—'),'Fee rate: '+(plan.feePolicy?.feeRateSatByte??'—')+' sat/byte');
      if(n===3&&s?.host)details.push('Host: '+s.host);
      if(n===5&&plan)details.push('Estimated transaction: '+(plan.transactionPreview?.estimatedTxBytes??'—')+' bytes','Batches: '+(plan.coinbasePlan?.expectedBatchCount??'—'));
      if(details.length){const box=document.createElement('details'), summary=document.createElement('summary');summary.textContent='Details';box.open=expanded.has(n);summary.addEventListener('click',()=>{if(box.open)expanded.delete(n);else expanded.add(n);});box.append(summary);details.forEach(t=>{const p=document.createElement('div');p.textContent=t;box.append(p);});li.append(box);}
      return li;
    }));
  }
  function gauge(id,p,detail){
    put(id+'Value',pct(p));put(id+'Detail',detail);
    el(id+'Gauge').style.setProperty('--pct',(num(p)?Math.min(100,p)*.75:0)+'%');
  }
  function renderHost(h={},age=null){
    badge('sampleAge',num(age)&&age<=25?'SAMPLE '+Math.floor(age)+'s AGO':'NO FRESH SAMPLE',num(age)&&age<=25?'ok':'');
    gauge('cpu',h.CPU?.[0],'Load 1 / 5 / 15: '+(h.LOAD?.map(x=>fmt(x,2)).join(' / ')||'—'));
    gauge('ram',ratio(h.RAM),h.RAM?fmt(h.RAM[0]/1048576)+' / '+fmt(h.RAM[1]/1048576)+' GiB':'—');
    gauge('disk',ratio(h.DISK),h.DISK?gib(h.DISK[0])+' / '+gib(h.DISK[1]):'—');
    put('ioScope',h.IO_SCOPE==='host-disks'?'Host disks / peak busy':h.IO_SCOPE==='device'?'Backing device':'');
    put('ioRead',speed(h.IO?.[0]));put('ioWrite',speed(h.IO?.[1]));put('ioBusy',pct(h.IO?.[2]));width('ioBar',h.IO?.[2]);
    put('ethName',h.ETH?.[0]||'');put('ethRates',h.ETH?speed(h.ETH[1])+' / '+speed(h.ETH[2]):'—');
    const ethLoad=h.ETH&&h.ETH[3]>0?Math.min(100,100*Math.max(h.ETH[1],h.ETH[2])*8/(h.ETH[3]*1e6)):null;
    put('ethLoad',pct(ethLoad));width('ethBar',ethLoad);
    put('wgRates',h.WG?speed(h.WG[1])+' / '+speed(h.WG[2]):'—');
    if(h.ETH&&num(age)){
      const at=Math.round(Date.now()/1000-age);
      if(lastSampleAt===null||at>lastSampleAt+1){history.push(h.ETH[1]);history=history.slice(-30);lastSampleAt=at;}
    }else{history=[];lastSampleAt=null;}
    const max=Math.max(1,...history);
    el('networkGraph').replaceChildren(...history.map(v=>{const x=document.createElement('i');x.style.height=(v/max*100)+'%';x.title=speed(v);return x;}));
    const state=h.CONTAINER;
    badge('containerState',state?state.toUpperCase():'UNAVAILABLE',state==='running'?'ok':state==='absent'?'warn':'');
    put('dockerUsage',h.DOCKER?pct(h.DOCKER[0])+' / '+pct(h.DOCKER[1]):'—');
    const rows=(h.processes||[]).map(a=>{const tr=document.createElement('tr');[a[0],pct(a[1]),fmt(a[2]/1024),a[3]].forEach(v=>{const td=document.createElement('td');td.textContent=v;tr.append(td);});return tr;});
    if(!rows.length){const tr=document.createElement('tr'),td=document.createElement('td');td.colSpan=4;td.textContent=!token?'Process list available through the private SSH link':state==='absent'?'Waiting for deployment':'No process sample';tr.append(td);rows.push(tr);}
    el('processRows').replaceChildren(...rows);
  }
  function renderKeys(h){
    const p=publicData?.status, keys=h?.KEYS;
    const usePublic=publicOk&&(!token||sample?.sessionId&&sample.sessionId===sessionId());
    const states=['k1','k2','k3'].map((k,i)=>{
      const old=usePublic?p?.keyholders?.[k]:null, fresh=keys?.[i];
      return old==='received'||fresh==='received'?'received':fresh&&fresh!=='unknown'?fresh:old||'unknown';
    });
    const allowed=['authorized','connected','received','disconnected','unknown'];
    el('holderCards').replaceChildren(...[0,1,2].map(i=>{
      const state=allowed.includes(states[i])?states[i]:'unknown';
      const div=document.createElement('div');div.className='holder';
      const label=document.createElement('strong');label.textContent='K'+(i+1);
      const b=document.createElement('span');b.className='pill '+(state==='received'?'ok':state==='connected'||state==='authorized'?'warn':'');b.textContent=state.toUpperCase();div.append(label,b);return div;
    }));
    badge('keyCount',states.every(x=>x==='unknown')?'RECEIPTS UNKNOWN':states.filter(x=>x==='received').length+'/3 RECEIVED');
    const backup=usePublic?p?.shamirBackup:null;
    const shamir=h?.SHAMIR||(backup?['k1','k2','k3'].map(k=>backup.recoveryReceived?.[k]?'received':backup.backupConfirmed?.[k]?'saved':'waiting'):null);
    put('shamirStatus',shamir?shamir.map((x,i)=>'K'+(i+1)+' '+x.toUpperCase()).join(' · '):'—');
    put('holderPhase',keys?.[3]||(usePublic?p?.phase:null)||'—');
    put('holderUpdated',keys?.[4]||(usePublic?'Public status · last poll':'—'));
  }
  function sessionId(){return publicData?.current?.sessionId||publicData?.status?.sessionId||null;}
  function mismatch(){return !!token&&(!sample?.sessionId||!publicOk||sample.sessionId!==sessionId());}
  function nodeHeartbeatAlive(s, currentId, receivedAt, now, statusOk, cleaned){
    return !!(statusOk && !cleaned && currentId && s?.sessionId===currentId &&
      s.nodeAlive===true && num(s.hostSampleAge) && num(receivedAt) &&
      now>=receivedAt && s.hostSampleAge+(now-receivedAt)/1000<=25);
  }
  function renderNodeHeart(){
    const heart=el('nodeHeart');
    if(!heart)return;
    const st=publicData?.status||{};
    const cleaned=st.hostCleaned===true||['removed','destroyed'].includes(st.docker);
    const alive=nodeHeartbeatAlive(sample,sessionId(),sampleReceivedAt,performance.now(),publicOk,cleaned);
    heart.classList.toggle('alive',alive);
    heart.textContent=alive?'♥':'♡';
    const label=alive?'Rescue bitcoinzd running':'Rescue node not confirmed';
    heart.title=label;heart.setAttribute('aria-label',label);
  }
  function lockActions(){
    if(mismatch()) ['prepareBtn','startBtn','broadcastBtn','copyFinalHexBtn'].forEach(id=>el(id).disabled=true);
    else if(publicOk) {
      el('prepareBtn').disabled=false;
      const p=publicData.current?.plan, st=publicData.status||{}, hex=st.debugFiles?.directFinalHex||publicData.finalHex||'';
      el('startBtn').disabled=!(p&&['ssh_start_authorized','prepared','start_requested'].includes(st.phase));
      el('broadcastBtn').disabled=el('copyFinalHexBtn').disabled=!hex;
    }
  }
  function render(){
    const s=sample, h=s?.hostSample||{};
    renderNodeHeart();
    if(token){
      el('privateNotice').className='notice private';
      put('privateNotice',s?(mismatch()?'Private deployment: '+(s.sessionId||'waiting for plan')+' · Public session differs or is unavailable; controls locked.':'Private deployment: '+s.sessionId+' · Read-only monitoring link'):'Waiting for private telemetry…');
      badge('liveBadge',s?.active?'PRIVATE LIVE':s?.completed?'DEPLOYED':s?.failed?'FAILED':'PRIVATE · WAIT',s?.active?'ok':s?.failed?'danger':'warn');
      if(expired){put('privateNotice','Private link unavailable or expired. Reopen the SSH jail link.');badge('liveBadge','UNAVAILABLE','warn');}
    }else{badge('liveBadge',s?.active?'PUBLIC LIVE':s?.completed?'DEPLOYED':s?.failed?'FAILED':'PUBLIC STATUS',s?.active?'ok':s?.failed?'danger':'');put('privateNotice',s?'Public live status · host details and process IDs remain private.':'Waiting for deployment telemetry from the current session.');}
    put('liveStream',s?[s.stream,s.host].filter(Boolean).join(' / '):'—');
    put('totalPct',fmt(s?.totalPct));width('totalBar',s?.totalPct);
    put('elapsed',dur(s?.elapsed));put('totalEta',s?.paused?'Paused':dur(s?.eta));
    put('liveOperation',s?.operation?(s.active||s.completed||s.failed?s.operation:s.operation+' · last reported'):'—');
    workflow(s);
    put('transferPct',pct(s?.transferPct));put('transferSize',s?.totalBytes?mib(s.transferBytes)+' / '+mib(s.totalBytes):'—');
    const resumed=s?.totalBytes&&num(s.resumeBytes)&&num(s.transferBytes)?Math.min(s.resumeBytes,s.transferBytes):null;
    width('transferResume',num(resumed)?100*resumed/s.totalBytes:0);
    width('transferSent',s?.totalBytes&&num(s.transferBytes)?Math.max(0,100*(s.transferBytes-(resumed||0))/s.totalBytes):0);
    put('resumeSize',num(resumed)?mib(resumed)+' / '+mib(s.transferBytes-resumed):'—');
    put('transferRate',s?.rate||'—');put('transferEta',s?.paused?'Paused':dur(s?.transferEta));
    badge('checksum','SHA256 '+(s?.checksum||'—'),s?.checksum==='Verified'?'ok':s?.checksum==='FAILED'?'danger':'');
    renderHost(h,s?.hostSampleAge);renderKeys(h);
    const p=publicOk&&!mismatch()?publicData?.current?.plan:null, cp=p?.coinbasePlan||{}, est=p?.transactionPreview?.utxoEstimate||p?.feePolicy?.utxoEstimate||{};
    put('planAmount',cp.totalAmount!=null?String(cp.totalAmount):est.selectedAmount!=null?String(est.selectedAmount):'—');
    put('planUtxos',cp.totalSelectedCoinbaseUtxos!=null?cp.totalSelectedCoinbaseUtxos+' / '+(cp.totalDetectedCoinbaseUtxos??'—'):'—');
    put('planBatches',cp.expectedBatchCount??'—');put('planQuorum',p?.required&&p?.total?p.required+' of '+p.total:'—');
    put('planFee',num(p?.transactionPreview?.estimatedFeeSats)?p.transactionPreview.estimatedFeeSats+' sat':'—');
    lockActions();
  }
  async function poll(){
    if(!token||busy||expired)return;
    busy=true;
    try{
      const requestAt=performance.now();
      const r=await fetch('/api/rescue/live-dashboard',{headers:{Authorization:'Bearer '+token},cache:'no-store',signal:AbortSignal.timeout(7000)});
      if(!r.ok){sample=null;render();if(r.status===404||r.status===401){expired=true;put('privateNotice','Private link unavailable or expired. Reopen the SSH jail link.');el('privateNotice').className='notice';badge('liveBadge','UNAVAILABLE','warn');lockActions();return;}throw Error('request failed');}
      sample=await r.json();sampleReceivedAt=requestAt;render();
    }catch{sample=null;render();put('privateNotice','Private telemetry disconnected. Retrying…');}
    finally{busy=false;}
  }
  window.rescueHD={renderPublic(data){publicData=data;publicOk=true;if(!token){const live=data.liveDashboard;sample=live?.sessionId===sessionId()?live:null;sampleReceivedAt=performance.now();}render();},renderPublicError(){publicOk=false;if(!token)sample=null;render();['startBtn','broadcastBtn','copyFinalHexBtn'].forEach(id=>el(id).disabled=true);},mismatch};
  render();poll();setInterval(poll,3000);setInterval(renderNodeHeart,500);
})();
