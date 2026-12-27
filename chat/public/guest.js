'use strict';
const $=id=>document.getElementById(id), el=(tag,text,cls)=>{const x=document.createElement(tag);if(text!==undefined)x.textContent=text;if(cls)x.className=cls;return x;};
let people=[], me=null, busy=false,last='',zbusy=false;
async function api(route,data){const r=await fetch('/chat/api/guest/'+route,data===undefined?{}:{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(data)});const d=await r.json();if(!r.ok){if(r.status===401){$('g-app').hidden=true;me=null;}throw Error(d.error||'Request failed')}return d}
function error(e){$('g-status').textContent=e.message}
const originMake=(tag,cls,text)=>el(tag,text,cls);
// Message provenance is separate from identity verification and read receipts.
let activeOriginStatus=null;
function closeOriginStatus(){
  if(!activeOriginStatus)return;
  const current=activeOriginStatus;activeOriginStatus=null;
  current.close();
}
function messageOriginIndicator(m){
  const email=m.origin==='email';
  const confirmed=!email&&m.chainState==='confirmed'&&Number.isInteger(m.chainConfirmations)&&m.chainConfirmations>0;
  const chain=confirmed?('Confirmed · '+m.chainConfirmations+' confirmation'+(m.chainConfirmations===1?'':'s')):
    m.chainState==='mempool'?'Mempool · 0 confirmations':m.chainState==='not-seen'?'Not currently seen':'Confirmation status unavailable';
  const auth=m.chainAuth==='reply-code'?'Reply code':m.chainAuth==='owner-approved'?'Owner approved':m.chainAuth==='inbox-verified'?'Verified inbox · Shielded message':'Shielded message';
  const label=email?'Email reply · linked to verified contact by private reply reference':
    'Z-Text · '+chain+' · '+auth+(m.chainAuth==='reply-code'||m.chainAuth==='owner-approved'?'':' · External memo · Sender not independently authenticated');
  const wrapper=originMake('span','message-origin-indicator');
  const button=originMake('button','message-origin-trigger');
  button.type='button';button.setAttribute('aria-label',label);button.setAttribute('aria-expanded','false');
  const icon=originMake('span','contact-icon contact-icon-'+(email?'email origin-email':confirmed?'shield contact-ready':'shield contact-muted'));
  icon.setAttribute('aria-hidden','true');button.append(icon);wrapper.append(button);
  let tooltip=null,pinned=false;
  function show(){
    if(tooltip)return;
    closeOriginStatus();
    tooltip=originMake('span','message-origin-tooltip',label);
    tooltip.setAttribute('role','tooltip');document.body.append(tooltip);
    button.setAttribute('aria-expanded','true');
    const a=button.getBoundingClientRect(),t=tooltip.getBoundingClientRect();
    const w=document.documentElement.clientWidth,h=window.innerHeight;
    tooltip.style.left=Math.max(8,Math.min(a.left,w-t.width-8))+'px';
    tooltip.style.top=Math.max(8,Math.min(a.top>=t.height+12?a.top-t.height-6:a.bottom+6,h-t.height-8))+'px';
    activeOriginStatus={wrapper,close:()=>{tooltip?.remove();tooltip=null;pinned=false;button.setAttribute('aria-expanded','false')}};
  }
  function hide(){if(activeOriginStatus?.wrapper===wrapper)closeOriginStatus()}
  button.onpointerenter=e=>{if(e.pointerType!=='touch')show()};
  button.onpointerleave=()=>{if(!pinned&&document.activeElement!==button)hide()};
  button.onfocus=show;button.onblur=hide;
  button.onclick=()=>{if(pinned){hide()}else{show();pinned=true}};
  button.onkeydown=e=>{if(e.key==='Escape'){e.preventDefault();hide()}};
  return wrapper;
}
document.addEventListener('pointerdown',e=>{if(activeOriginStatus&&!activeOriginStatus.wrapper.contains(e.target))closeOriginStatus()});
document.addEventListener('scroll',closeOriginStatus,true);
window.addEventListener('resize',closeOriginStatus);
async function refresh(){if(busy||!me)return;busy=true;try{const d=await api('state');people=d.mentionPeople||[];$('g-app').hidden=false;const k=JSON.stringify(d.messages);if(k!==last){last=k;closeOriginStatus();const box=$('g-messages'),bottom=box.scrollHeight-box.clientHeight-box.scrollTop<70;box.replaceChildren();for(const m of d.messages){const item=el('article',undefined,'guest-message');const header=el('div',undefined,'guest-message-header'),tools=el('div',undefined,'guest-message-tools');header.append(el('strong',m.name));if(m.origin==='blockchain'||m.origin==='email')tools.append(messageOriginIndicator(m));tools.append(el('small',new Date(m.created*1000).toLocaleString(),'hint'));header.append(tools);item.append(header);item.append(el('p',m.body));box.append(item)}if(bottom)box.scrollTop=box.scrollHeight;}}catch(e){error(e)}finally{busy=false}}
function copy(value){if(navigator.clipboard)navigator.clipboard.writeText(value).catch(()=>prompt('Copy:',value));else prompt('Copy:',value)}
function copyButton(label,value){const b=el('button',label,'subtle');b.type='button';b.onclick=()=>copy(value);return b}
const fmt=n=>(n/1e8).toFixed(8);
function txExplorerLink(txid,label){
  if(typeof txid!=='string'||! /^[a-f0-9]{64}$/i.test(txid))return null;
  const a=el('a',label+' ↗','message-link');a.href='https://explorer.example.invalid/tx/'+txid.toLowerCase();a.target='_blank';a.rel='noopener noreferrer';a.referrerPolicy='no-referrer';return a;
}
function paymentTracking(box,x,data){
  const done=['submitted','sent','dispatching'].includes(x.status);
  const required=x.payment_required||data.confirmations;
  const n=x.payment_confirmations;
  const stale=(!data.online||!x.payment_updated||Date.now()/1000-x.payment_updated>90)&&!done;
  let pay=x.received==null?(done?'Payment accepted · count not recorded':x.status==='confirming'?'Payment detected · count unavailable':'Payment confirmations pending'):
    x.received===0?'Waiting for transparent payment':
    'Payment · '+(Number.isInteger(n)?n:'?')+(required?'/'+required:'')+' confirmations';
  if(x.received!=null&&x.received!==x.amount)pay+=' · '+fmt(x.received)+' / '+fmt(x.amount)+' BTCZ';
  if(stale&&x.payment_updated)pay+=' · last known';
  if(done&&x.payment_updated)pay+=' · at dispatch';
  box.append(el('div',pay,'tracking-status '+(!stale&&(done||(x.received===x.amount&&Number.isInteger(n)&&required&&n>=required))?'tracking-ok':'tracking-wait')));
  for(const [idx,tx] of (x.payment_txids||[]).entries()){
    const a=txExplorerLink(tx,'Payment TX '+(idx+1));if(a)box.append(a);
  }
  const c=x.send_confirmations;
  const sendStale=!data.online||!x.send_updated||Date.now()/1000-x.send_updated>90;
  let status=x.status==='sent'?(c==null?'Broadcast · confirmation count unavailable':c<0?'Transaction conflict · review required':c===0?'Broadcast · 0 confirmations':'Confirmed · '+c+' confirmations'):(x.status==='dispatching'||x.status==='submitted'?'Sending Z-Message…':x.status==='manual-review'?'Manual review required':x.status==='expired'?'Invoice expired':'Waiting for payment');
  if(x.status==='sent'&&c!=null&&sendStale)status+=' · last known';
  box.append(el('div','Z-Message · '+status,'tracking-status '+(x.status==='sent'&&!sendStale&&c>0?'tracking-ok':'tracking-wait')));
  const reasons={'invalid-fee':'Fee rejected by wallet','rpc-rejected':'Wallet RPC rejected the send','dispatch-uncertain':'Send outcome uncertain','operation-unavailable':'Wallet operation unavailable','operation-failed':'Wallet operation failed','recovery-check-failed':'Recovery preflight refused','recovery-contact-changed':'Contact changed'};
  if(x.status==='manual-review')box.append(el('p',(reasons[x.review_reason]||'Operator review required')+' · Do not pay again.','hint'));
  const a=txExplorerLink(x.txid,'Z-Message TX');if(a)box.append(a);
}

function compactPaymentRow(x,data){
  const send=txExplorerLink(x.txid,'Z-Message TX');
  const payment=(Array.isArray(x.payment_txids)?x.payment_txids:[]).map(tx=>txExplorerLink(tx,'Payment TX')).find(Boolean);
  const link=send||payment;
  const name=x.name||x.recipient,date=new Date(x.created*1000);
  const c=x.send_confirmations,n=x.payment_confirmations,required=x.payment_required||data.confirmations;
  const stale=!data.online||!x.send_updated||Date.now()/1000-x.send_updated>90;
  const payStale=!data.online||!x.payment_updated||Date.now()/1000-x.payment_updated>90;
  let status='Waiting for payment',tone='tracking-wait';
  if(x.status==='manual-review'||(x.status==='sent'&&Number.isInteger(c)&&c<0))status='Review · do not repay';
  else if(x.status==='sent'){
    if(Number.isInteger(c)&&c>0){status=c+' conf.'+(stale?' · last known':'');if(!stale)tone='tracking-ok'}
    else status=c===0?'Broadcast · 0 conf.':'Broadcast · conf. unknown';
  }else if(['dispatching','submitted'].includes(x.status))status='Sending Z-Message';
  else if(x.status==='allocating')status='Preparing payment';
  else if(x.status==='expired')status=(x.received>0||payment)?'Expired · do not repay':'Expired';
  else if(x.status==='partial')status='Partial · do not repay';
  else if(x.received>0||x.status==='confirming'||payment){
    status='Payment · '+(Number.isInteger(n)?n:'?')+(required?'/'+required:'')+' conf.'+(payStale?' · last known':'');
  }
  const row=link||originMake('div');
  row.className='contact-payment-line'+(link?' contact-payment-link':'');
  const detail=name+' · '+date.toLocaleString()+' · '+status+(link?' · Open '+(send?'Z-Message':'payment')+' transaction in explorer':' · No transaction available');
  row.title=detail;row.setAttribute('aria-label',detail);
  row.replaceChildren(originMake('span','contact-payment-name',name),originMake('span','contact-payment-date',date.toLocaleDateString(undefined,{month:'short',day:'numeric'})+' '+date.toLocaleTimeString(undefined,{hour:'2-digit',minute:'2-digit'})),originMake('span','contact-payment-state '+tone,status));
  if(link)row.append(originMake('span','contact-payment-arrow','↗'));
  return row;
}
// Keep history compact; the primary link opens the transaction and the separate
// toggle exposes all details. A new unpaid invoice is expanded for payment.
function bridgePaymentDetails(x,data){
  const box=originMake('div','bridge-payment-details');
  box.append(originMake('p','hint',new Date(x.created*1000).toLocaleString()+' · '+fmt(x.amount)+' BTCZ (fee '+fmt(x.fee)+')'));
  paymentTracking(box,x,data);
  if(bridgeInvoicePayable(x)){
    const a=originMake('input');a.readOnly=true;a.value=x.payment;
    box.append(a,copyButton('Copy transparent payment address',x.payment),copyButton('Copy exact amount',fmt(x.amount)));
    const link=originMake('a','message-link','Open payment in wallet');link.href='bitcoinz:'+x.payment+'?amount='+fmt(x.amount);
    box.append(link,originMake('p','hint','Pay once only. Partial or excess amounts may require manual review.'));
  }
  if(['confirming','partial'].includes(x.status))box.append(originMake('p','hint','Payment detected. Do not pay again.'));
  if(x.status==='expired'&&(x.received>0||x.payment_txids?.length))box.append(originMake('p','hint','Expired payment · Do not pay again. Contact the operator.'));
  if(x.email_state&&x.email_state!=='none')box.append(originMake('small','hint','Email: '+x.email_state));
  return box;
}
function bridgeInvoicePayable(x){
  return Boolean(x.payment&&x.status==='awaiting'&&(x.received==null||x.received===0)&&!x.payment_txids?.length);
}
function renderBridgePayments(host,data){
  const previous=new Map(Array.from(host.children).filter(e=>e.dataset.invoiceId).map(e=>[e.dataset.invoiceId,{expanded:e.dataset.expanded==='true',payable:e.dataset.payable==='true'}]));
  let rows=[];
  for(const x of data.invoices||[]){
    const item=originMake('div','bridge-payment-item');item.dataset.invoiceId=x.id;
    const head=originMake('div','bridge-payment-head'),row=compactPaymentRow(x,data);
    const toggle=originMake('button','subtle bridge-payment-toggle','⌄');toggle.type='button';
    toggle.setAttribute('aria-label','Payment details');
    const details=bridgePaymentDetails(x,data);
    const id=String(x.id);details.id=host.id+'-details-'+id;
    toggle.setAttribute('aria-controls',details.id);
    const setExpanded=open=>{
      item.dataset.expanded=String(open);details.hidden=!open;
      toggle.setAttribute('aria-expanded',String(open));
      toggle.textContent=open?'⌃':'⌄';
    };
    const payable=bridgeInvoicePayable(x),old=previous.get(id);item.dataset.payable=String(payable);
    setExpanded(old&&old.payable===payable?old.expanded:payable);
    toggle.onclick=()=>setExpanded(details.hidden);
    head.append(row,toggle);item.append(head,details);rows.push(item);
  }
  if(!rows.length)rows.push(originMake('p','hint','No payments created.'));
  host.replaceChildren(...rows);
}
async function zrefresh(prefill=false){if(zbusy||!me||!$('g-z').open)return;zbusy=true;try{const z=await api('bridge');if(prefill)$('g-dest').value=z.own?.destination||'';const inbox=$('g-inbox');inbox.replaceChildren(el('p',z.online?(z.receiving?'Bridge and mempool online':'Bridge online · reception pending'):'Bridge offline','hint'));if(z.own?.inbox){const field=el('input');field.readOnly=true;field.value=z.own.inbox;const code=el('button','Create one-time verification code','subtle');code.onclick=async()=>{try{const r=await api('bridge/code',{});prompt('Send this code to your private inbox. A message on a new line is optional. Valid once for 24 hours.',r.prefix)}catch(e){error(e)}};inbox.append(field,copyButton('Copy private inbox',field.value),z.own.verified?el('p','✓ Inbox verified · No further setup code needed','hint'):code)}else inbox.append(el('p','Inbox: '+(z.own?.status||'not created'),'hint'));const select=$('g-target'),old=select.value;select.replaceChildren();for(const c of z.contacts.filter(c=>c.ready&&c.user!==me)){const o=el('option',c.name);o.value=c.user;select.append(o)}if([...select.options].some(o=>o.value===old))select.value=old;$('g-invoice').querySelector('button').disabled=!z.online||!select.options.length;renderBridgePayments($('g-payments'),z)}catch(e){error(e)}finally{zbusy=false}}
async function zaction(route,data){try{await api('bridge/'+route,data);await zrefresh(true)}catch(e){error(e)}}
$('g-send').onsubmit=async e=>{e.preventDefault();try{await api('send',{body:$('g-body').value});$('g-body').value='';await refresh()}catch(e){error(e)}};
$('g-contact').onsubmit=e=>{e.preventDefault();zaction('contact',{destination:$('g-dest').value.trim()})};
$('g-rotate').onclick=()=>{if(confirm('Renew your inbox? Old addresses will no longer be imported.'))zaction('contact',{destination:$('g-dest').value.trim(),rotate:true})};
$('g-disable').onclick=()=>{if(confirm('Disable inbox?'))zaction('contact',{destination:'',disable:true})};
$('g-invoice').onsubmit=async e=>{e.preventDefault();const b=e.currentTarget.querySelector('button');b.disabled=true;try{await api('bridge/invoice',{user:$('g-target').value,body:$('g-zbody').value,email:false});$('g-zbody').value='';await zrefresh()}catch(e){error(e)}finally{b.disabled=false}};
$('g-z').ontoggle=()=>{if($('g-z').open)zrefresh(true)};
$('g-logout').onclick=async()=>{try{await api('logout',{});location.reload()}catch(e){error(e)}};
(async()=>{try{const invite=new URLSearchParams(location.hash.slice(1)).get('invite');if(invite){history.replaceState(null,'',location.pathname);await api('login',{invite})}const d=await api('state');me=d.user;people=d.mentionPeople||[];BTCZAlerts.start({user:me,api,host:$('g-alert-host'),display:u=>people.find(p=>p.id===u)?.name||u,onOpen:()=>{$('g-messages').scrollTop=$('g-messages').scrollHeight}});BTCZAlerts.mentions($('g-body'),()=>people.filter(p=>p.id!==me).map(p=>({name:p.name,token:p.id})),$('g-mention'));$('g-name').textContent=d.name+' · Guest';$('g-status').textContent='General access only · no signing or funding controls';$('g-app').hidden=false;await refresh();setInterval(refresh,2000);setInterval(()=>zrefresh(),5000)}catch(e){error(e)}})();
