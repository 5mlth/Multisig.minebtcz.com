'use strict';
const $=id=>document.getElementById(id), make=(tag,cls,txt)=>{const e=document.createElement(tag);if(cls)e.className=cls;if(txt!==undefined)e.textContent=txt;return e};
const rooms={general:['# General','Updates and general discussion'],BP:['BP · BitcoinZ Project','Development and infrastructure'],ZF:['ZF · Z Foundation','Foundation and community'],MG:['MG · Marketing','Promotion and adoption'],inbox:['Requests','New funding proposals for review'],spam:['Spam','Filtered funding proposals'],trash:['Trash','Removed funding proposals · permanently deleted after 30 days']};
const isDM=r=>typeof r==='string'&&/^dm-[1-6]-[1-6]$/.test(r);
const direct=r=>state?.directMessages?.find(d=>d.room===r);
const roomTitle=r=>isDM(r)?'🔒 '+display(direct(r)?.peer):rooms[r][0];
const roomDesc=r=>isDM(r)?'Private conversation · two keyholders':rooms[r][1];
const drafts=new Map();
const requestOnly=r=>['inbox','spam','trash'].includes(r);
let requestRows=[],requestOffset=0,requestMore=false,requestRender='';
let room='general', state=null, rows=[], pinned=[], reply=null, busy=false, lastRender='', historyBefore=null, historyMode=false;
async function api(path,data){const opt=data===undefined?{}:{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(data)};let r=await fetch('/chat/api/'+path,opt);let j=await r.json();if(!r.ok){if(r.status===401){$('app').hidden=true;$('login').hidden=false;$('login-status').textContent='Session expired. Open a new link from SSH.';}const error=Error(j.error||'Request failed');error.data=j;error.status=r.status;throw error}return j}
function role(user){if(user==='system:funding')return ['observer','System'];if(user?.startsWith('discord:'))return ['observer','Discord · external'];if(state?.guests?.[user])return ['observer','Guest'];if(isDM(room))return ['private','Private'];let h=state.holders.find(h=>h.id===user);return room==='general'||requestOnly(room)?['general','Keyholder']:h?.streams.includes(room)?['signer','Authorized signer']:['observer','Observer']}
function holder(u){return state?.holders.find(h=>h.id===u)}
function display(u){if(u==='system:funding')return 'Keybridge';if(u?.startsWith('discord:'))return 'Discord · '+u.slice(8);if(state?.guests?.[u])return state.guests[u]+' · Guest';const h=holder(u);return h&&h.display&&h.display!==u?h.display+' · '+u+' · K'+h.slot:u+(h?' · K'+h.slot:'')}
const presetCache=new Map();
const avatarColors=['#2378a8','#b64c35','#21865f','#8654bd','#b78c22','#bb4681'];
function presetImage(index){
 if(presetCache.has(index))return presetCache.get(index);
 const c=document.createElement('canvas');c.width=c.height=128;const x=c.getContext('2d');const color=avatarColors[index%6],shape=(Math.floor(index/6)+index%6)%6;
 const g=x.createLinearGradient(0,0,128,128);g.addColorStop(0,color);g.addColorStop(1,'#111b32');x.fillStyle=g;x.fillRect(0,0,128,128);
 x.strokeStyle='#ffffff35';x.lineWidth=2;for(let i=-128;i<256;i+=24){x.beginPath();x.moveTo(i,0);x.lineTo(i+128,128);x.stroke()}
 x.fillStyle='#e7f2ff';x.strokeStyle='#e7f2ff';x.lineWidth=8;x.lineJoin='round';x.lineCap='round';
 x.beginPath();
 if(shape===0){x.moveTo(64,18);x.lineTo(107,43);x.lineTo(98,85);x.lineTo(64,109);x.lineTo(30,85);x.lineTo(21,43);x.closePath();x.fill()}
 else if(shape===1){x.arc(64,64,41,0,Math.PI*2);x.stroke();x.beginPath();x.moveTo(64,35);x.lineTo(94,87);x.lineTo(34,87);x.closePath();x.fill()}
 else if(shape===2){for(let i=0;i<10;i++){let a=-Math.PI/2+i*Math.PI/5,r=i%2?20:43;x.lineTo(64+Math.cos(a)*r,64+Math.sin(a)*r)}x.closePath();x.fill()}
 else if(shape===3){x.moveTo(64,17);x.lineTo(109,64);x.lineTo(64,111);x.lineTo(19,64);x.closePath();x.stroke();x.fillRect(48,48,32,32)}
 else if(shape===4){x.roundRect(25,38,78,61,16);x.fill();x.beginPath();x.moveTo(64,37);x.lineTo(64,23);x.stroke();x.fillStyle=color;for(let i of [45,83]){x.beginPath();x.arc(i,62,8,0,7);x.fill()}x.fillRect(47,82,34,5)}
 else {x.moveTo(22,30);x.lineTo(64,43);x.lineTo(106,30);x.lineTo(98,87);x.lineTo(64,108);x.lineTo(30,87);x.closePath();x.stroke();x.fillRect(43,59,42,15)}
 if(shape===0){x.fillStyle=color;x.beginPath();for(let i=0;i<6;i++){let a=Math.PI/3*i;x.lineTo(64+Math.cos(a)*23,64+Math.sin(a)*23)}x.closePath();x.fill()}
 const url=c.toDataURL('image/png');presetCache.set(index,url);return url;
}
function avatarImage(h){let choice=h?.avatar||'preset-'+((h?.slot||1)-1);let img=make('img','avatar-image');img.alt='';img.src=choice.startsWith('custom-')?'/chat/api/avatar?user='+encodeURIComponent(h.id)+'&v='+encodeURIComponent(choice):presetImage(Number(choice.slice(7)));return img}
function avatar(h){let el=make('div','avatar'+(h?.online?' online':''));el.title=h?display(h.id):'Keyholder';el.append(avatarImage(h));return el}
let receiptCounts={},reported=new Map(),receiptBusy=false,receiptRoom=null;
function receiptButton(m){let counts=receiptCounts[m.id]||{},total=isDM(room)?1:messageSource(m)==='discord'?6:5;let b=action('✓ '+(counts.received||0),()=>openReceipts(m.id));b.className='receipt-button'+(counts.seen?' has-seen':'');b.title=(counts.received||0)+' received · '+(counts.seen||0)+'/'+total+' read — view details';b.setAttribute('aria-label',b.title);return b}
let receiptId=null;
async function openReceipts(id){receiptId=id;$('receipt-list').textContent='Loading…';$('receipt-dialog').showModal();await loadReceipts(id)}
async function loadReceipts(id){try{let j=await api('receipts?id='+id);if(!$('receipt-dialog').open||receiptId!==id)return;let list=$('receipt-list');list.replaceChildren();for(let r of j.receipts){let line=make('div','receipt-row'),info=make('div');info.append(make('strong','',display(r.user)));info.append(make('small','',r.received?'Received: '+new Date(r.received*1000).toLocaleString():'Not received'));info.append(make('small',r.seen?'read-time':'',r.seen?'Read: '+new Date(r.seen*1000).toLocaleString():'Not read'));line.append(avatar(holder(r.user)),info);list.append(line)}}catch(e){$('receipt-list').textContent=e.message}}
function syncReceipts(){
 if(receiptBusy||!state||requestOnly(room)||$('app').hidden)return;
 const current=room,wrap=document.querySelector('.messages-wrap'),bounds=wrap.getBoundingClientRect(),active=document.visibilityState==='visible'&&document.hasFocus()&&!document.querySelector('dialog[open]')&&!$('app').dataset.drawer;
 const visible=new Set();if(active)for(let el of $('messages').querySelectorAll('[data-message-id]')){let r=el.querySelector('.bubble').getBoundingClientRect();if(Math.min(r.bottom,bounds.bottom,innerHeight)-Math.max(r.top,bounds.top,0)>=Math.min(24,r.height/2))visible.add(Number(el.dataset.messageId))}
 if(receiptRoom!==current){reported.clear();receiptRoom=current}
 let items=[];for(let m of [...rows].sort((a,b)=>Number(visible.has(b.id))-Number(visible.has(a.id)))){if(m.user===state.user)continue;let k=m.id+':'+m.revision,seen=visible.has(m.id);if(reported.get(k)===true||(!seen&&reported.has(k)))continue;items.push([m.id,m.revision,seen]);if(items.length===100)break}
 if(!items.length)return;receiptBusy=true;api('receipts',{room:current,items}).then(j=>{if(room===current&&receiptRoom===current){let accepted=new Set(j.accepted);for(let [id,rev,seen] of items)if(accepted.has(id))reported.set(id+':'+rev,seen)}}).catch(()=>{}).finally(()=>{receiptBusy=false});
}
$('receipt-close').onclick=()=>$('receipt-dialog').close();
let avatarBusy=false;
function renderAvatarPicker(){let h=holder(state.user),grid=$('avatar-grid');$('avatar-current').replaceChildren(avatar(h));grid.replaceChildren();for(let i=0;i<36;i++){let choice='preset-'+i,b=action('',()=>saveAvatarChoice(choice));b.className='avatar-option';b.title='Avatar '+(i+1);b.setAttribute('aria-label',b.title);b.setAttribute('aria-pressed',String(h.avatar===choice));b.append(avatarImage({...h,avatar:choice}));grid.append(b)}}
async function saveAvatarChoice(choice){if(avatarBusy)return;avatarBusy=true;try{let j=await api('avatar-choice',{avatar:choice});holder(state.user).avatar=j.avatar;lastRender='';showState();render();renderAvatarPicker();$('avatar-status').textContent='Avatar saved.'}catch(e){$('avatar-status').textContent=e.message}finally{avatarBusy=false}}
$('avatar-upload').onclick=()=>$('avatar-file').click();
$('avatar-file').onchange=async()=>{let f=$('avatar-file').files[0];$('avatar-file').value='';if(!f||avatarBusy)return;avatarBusy=true;try{if(!['image/jpeg','image/png','image/webp','image/gif'].includes(f.type)||f.size>10*1024*1024)throw Error('Choose a PNG, JPEG, WebP or GIF under 10 MB.');let bitmap=await createImageBitmap(f);let blob;try{let l=Math.min(bitmap.width,bitmap.height);if(!l||bitmap.width*bitmap.height>48000000)throw Error('Image too large');for(let size of [128,96,64,48,32]){let c=document.createElement('canvas');c.width=c.height=size;let ctx=c.getContext('2d');ctx.drawImage(bitmap,(bitmap.width-l)/2,(bitmap.height-l)/2,l,l,0,0,size,size);blob=await new Promise(resolve=>c.toBlob(resolve,'image/png'));if(blob&&blob.size<=15000)break}}finally{bitmap.close()}if(!blob||blob.size>15000)throw Error('Image could not be resized');let r=await fetch('/chat/api/avatar',{method:'POST',headers:{'Content-Type':'image/png'},body:blob});let j=await r.json();if(!r.ok)throw Error(j.error||'Upload failed');holder(state.user).avatar=j.avatar;lastRender='';showState();render();renderAvatarPicker();$('avatar-status').textContent='Your photo is saved.'}catch(e){$('avatar-status').textContent=e.message}finally{avatarBusy=false}};

function contactName(h,tag='strong',withVerified=true){let el=make(tag,'nickname-colored',display(h.id));el.style.color=nicknameColor(h,h.id);if(withVerified&&h.emergencyContactActive){let check=contactIcon('email',true,'Verified emergency contact');el.append(' ',check)}return el}
function bytes(n){return n>=1e9?(n/1e9).toFixed(2)+' GB':n>=1e6?(n/1e6).toFixed(1)+' MB':n>=1e3?(n/1e3).toFixed(1)+' KB':n+' B'}
function showState(){$('dm-z-open').hidden=!isDM(room)||!holder(state.user);let reminder=$('contact-reminder'),status=state.emergencyContactStatus;reminder.hidden=status==='current';$('contact-reminder-text').textContent=status==='reconfirm'?'Please reconfirm your emergency email after SSH key rotation.':status==='unverified'?'Verify your emergency email to activate your contact.':'Emergency contact email is strongly recommended.';$('contact-reminder-open').textContent=status==='reconfirm'?'Reconfirm':status==='unverified'?'Verify email':'Add email';renderDMList();let d=direct(room),cap=d?state.directStorageLimit:state.storageLimit,used=d?d.storageUsed:state.storageUsed;let quota=$('dm-quota');quota.hidden=!d;if(d)quota.textContent=bytes(used)+' / '+bytes(cap)+' private storage · '+(d.active?'Active conversation':state.directActiveCount>=state.directLimit?'No available conversation slot':'Start by sending a message');let storage=$('storage');storage.replaceChildren(make('div','',bytes(used)+' / '+bytes(cap)+(d?' private':' shared')));let track=make('progress');track.max=cap;track.value=used;storage.append(track,make('small','','Attachments expire after '+(state.fileExpirySeconds/86400).toFixed(1)+' days'));const me=state.holders.find(h=>h.id===state.user);$('identity').replaceChildren(avatar(me),contactName(me,'span'));$('online-count').textContent=(d?state.holders.filter(h=>h.online&&(h.id===state.user||h.id===d.peer)).length+' / 2':state.holders.filter(h=>h.online).length+' / 6');let memberScroll=$('members').scrollLeft;$('members').replaceChildren();let sorted=d?state.holders.filter(h=>h.id===state.user||h.id===d.peer):[...state.holders];if(!d&&room!=='general')sorted.sort((a,b)=>Number(b.streams.includes(room))-Number(a.streams.includes(room)));for(let h of sorted){let box=make('div','member'),info=make('div');let [cls,label]=role(h.id);info.append(contactName(h,'strong',false),make('small','',presenceLabel(h)),make('span','role '+cls,label),contactStatusBadges(h.id,h.id===state.user?state.emergencyContactStatus:(h.emergencyContactStatus||(h.emergencyContactActive?'current':'missing'))));box.append(avatar(h),info);$('members').append(box)}if(room==='general')for(const id of state.activeGuests||[]){let box=make('div','member'),info=make('div');info.append(contactName({id,avatar:'preset-23'}),make('span','role observer','Guest · General only'));box.append(avatar({id,avatar:'preset-23'}),info);$('members').append(box)}$('members').scrollLeft=memberScroll;maybeRefreshContactStatuses();for(let r of Object.keys(rooms))$('unread-'+r).textContent=requestOnly(r)?(state.requestCounts?.[r]||''):r!==room&&state.unread[r]?state.unread[r]:'';let [cls,label]=role(state.user);$('role-banner').replaceChildren(make('span','role '+cls,label),document.createTextNode(d?'  · Only you and '+display(d.peer):room==='general'?'  · Keyholders and invited guests':requestOnly(room)?'  · All six keyholders':'  · All members can discuss. Signing authority comes from the existing Multisig configuration.'))}
function age(seconds){let n=Math.max(0,seconds);if(n<60)return n+'s';if(n<3600)return Math.floor(n/60)+'m';if(n<86400)return Math.floor(n/3600)+'h '+Math.floor(n%3600/60)+'m';return Math.floor(n/86400)+'d '+Math.floor(n%86400/3600)+'h'}
function presenceLabel(h){return h.online?'Online · '+age((state.serverTime||Date.now()/1000)-(h.onlineSince||h.seen)):h.seen?'Seen '+age((state.serverTime||Date.now()/1000)-h.seen)+' ago':'Never seen'}
function setReply(m){reply=m;$('reply').hidden=false;$('reply').replaceChildren(make('span','','Reply to '+display(m.user)+': '+m.body.slice(0,100)));let x=make('button','','×');x.onclick=()=>{reply=null;$('reply').hidden=true};$('reply').append(x);$('message').focus()}
const reactionList=['👍','❤️','😂','🎉','🔥','👀','✅','🚀','🙏','🤝'];
function action(label,fn){let b=make('button','',label);b.type='button';b.onclick=fn;return b}
// Never interpret message text as HTML or create non-HTTP(S) links.
function appendMentionText(node,text){
 const pattern=/(?<![\w.@/+-])@([\w.-]{1,64})/gu;let last=0;
 for(const m of text.matchAll(pattern)){
  const token=m[1].replace(/\.+$/,'');if(!token)continue;
  node.append(document.createTextNode(text.slice(last,m.index)));
  node.append(make('span','mention-mark','@'+token));last=m.index+token.length+1;
 }
 node.append(document.createTextNode(text.slice(last)));
}
function appendLinkedText(node,text){
  const pattern=/https?:\/\/[^\s<>"'`\u0000-\u001f\u007f]+/gi;
  let end=0;
  for(const match of text.matchAll(pattern)){
    let raw=match[0],url=raw.replace(/[.,!?;:]+$/,'');
    for(const [open,close] of [['(',')'],['[',']'],['{','}']]){
      while(url.endsWith(close)&&url.split(close).length>url.split(open).length)url=url.slice(0,-1);
    }
    appendMentionText(node,text.slice(end,match.index));
    let parsed;
    try{parsed=new URL(url)}catch{}
    if(parsed&&['http:','https:'].includes(parsed.protocol)&&parsed.hostname){
      let a=make('a','message-link',url);
      a.href=parsed.href;a.target='_blank';a.rel='noopener noreferrer';a.referrerPolicy='no-referrer';
      node.append(a,document.createTextNode(raw.slice(url.length)));
    }else node.append(document.createTextNode(raw));
    end=match.index+raw.length;
  }
  appendMentionText(node,text.slice(end));
}
let editing=null;
function editButton(m){let b=action('Edit',()=>openEdit(m));b.className='edit-message';return b}
function openEdit(m){
  if(!state||m.user!==state.user||m.file)return;
  editing={id:m.id,room};
  $('edit-text').value=m.body;
  $('edit-error').textContent='';
  $('edit-save').disabled=false;
  $('edit-dialog').showModal();
  $('edit-text').focus();
}
$('edit-cancel').onclick=()=>$('edit-dialog').close();
$('edit-dialog').addEventListener('close',()=>{editing=null});
$('edit-form').onsubmit=async e=>{
  e.preventDefault();
  const current=editing,body=$('edit-text').value.trim();
  if(!current||!body||$('edit-save').disabled)return;
  $('edit-save').disabled=true;$('edit-error').textContent='';
  try{
    const result=await api('edit-message',{id:current.id,body});
    if(room===current.room){
      for(const m of [...rows,...pinned])if(m.id===result.id){m.body=result.body;m.edited=result.edited}
      lastRender='';render();
    }
    if(editing===current)$('edit-dialog').close();
    await refresh();
  }catch(e){if(editing===current)$('edit-error').textContent=e.message}
  finally{if(editing===current)$('edit-save').disabled=false}
};
function imagePreview(m){let a=make('a','image-preview');a.href='/chat/api/preview?id='+m.id;a.target='_blank';a.rel='noopener noreferrer';let img=make('img','chat-image');img.src=a.href;img.alt=m.file.name;img.loading='lazy';img.decoding='async';img.onerror=()=>a.remove();a.append(img);return a}
// A single viewport-level popover avoids clipping at the chat scroll boundary.
let activeMessageMenu=null;
function closeMessageMenu(focus=false){
  if(!activeMessageMenu)return;
  const {anchor,panel}=activeMessageMenu;activeMessageMenu=null;
  anchor.setAttribute('aria-expanded','false');panel.remove();
  if(focus&&anchor.isConnected)anchor.focus({preventScroll:true});
}
function positionMessageMenu(){
  if(!activeMessageMenu)return;
  const {anchor,panel}=activeMessageMenu;
  if(!anchor.isConnected){closeMessageMenu();return}
  const r=anchor.getBoundingClientRect(),wrap=anchor.closest('.messages-wrap')?.getBoundingClientRect();
  if(wrap&&(r.bottom<wrap.top||r.top>wrap.bottom)){closeMessageMenu();return}
  const vw=document.documentElement.clientWidth,vh=window.innerHeight;
  panel.style.maxHeight=Math.max(80,vh-16)+'px';
  const h=panel.offsetHeight,w=panel.offsetWidth;
  panel.style.left=Math.max(8,Math.min(r.right-w,vw-w-8))+'px';
  panel.style.top=Math.max(8,Math.min(r.bottom+5+h<=vh-8?r.bottom+5:r.top-h-5,vh-h-8))+'px';
}
function openMessageMenu(anchor,m,mode='actions',focus=true){
  closeMessageMenu();
  const panel=make('div','message-menu'+(mode==='reactions'?' reaction-menu':''));
  panel.setAttribute('role','group');panel.setAttribute('aria-label',mode==='reactions'?'Choose reaction':'Message actions');
  activeMessageMenu={anchor,panel,id:m.id,mode,room};
  anchor.setAttribute('aria-expanded','true');
  const add=(label,fn,cls='')=>{const b=action(label,()=>{closeMessageMenu();fn()});if(cls)b.className=cls;panel.append(b);return b};
  if(mode==='reactions'){
    const back=action('‹ Back',()=>openMessageMenu(anchor,m));back.className='reaction-back';panel.append(back);
    for(const e of reactionList)add(e,()=>react(m.id,e));
  }else{
    add('Reply',()=>setReply(m));
    add(m.pin?'Unpin':'Pin',()=>togglePin(m));
    panel.append(action('React',()=>openMessageMenu(anchor,m,'reactions')));
    if(m.user===state.user){
      if(!m.file&&!m.origin)add('Edit',()=>openEdit(m),'edit-message');
      add('Delete',()=>deleteOwnMessage(m),'delete-message');
    }
    if(m.origin==='blockchain'&&m.user!==state.user)add('Z-Reply',()=>openBridge(m.user));
  }
  document.body.append(panel);positionMessageMenu();
  if(focus&&activeMessageMenu)panel.querySelector('button')?.focus({preventScroll:true});
}
document.addEventListener('pointerdown',e=>{if(activeMessageMenu&&!activeMessageMenu.panel.contains(e.target)&&!activeMessageMenu.anchor.contains(e.target))closeMessageMenu()});
document.addEventListener('keydown',e=>{
  if(!activeMessageMenu)return;
  if(e.key==='Escape'){e.preventDefault();closeMessageMenu(true)}
  else if(['ArrowDown','ArrowUp'].includes(e.key)&&activeMessageMenu.panel.contains(document.activeElement)){
    const items=[...activeMessageMenu.panel.querySelectorAll('button')],i=items.indexOf(document.activeElement);
    e.preventDefault();items[(i+(e.key==='ArrowDown'?1:items.length-1))%items.length]?.focus()
  }
});
document.addEventListener('scroll',positionMessageMenu,true);
window.addEventListener('resize',positionMessageMenu);
// Stable colors follow the permanent keyholder slot, not the display name.
const keyholderNicknameColors=['#ff9b88','#78d7ff','#86e7a8','#bda6ff','#ffda79','#ff9fce'];
function nicknameColor(h,user){
  if(user==='system:funding')return '#a8cfff';
  const slot=Number(h?.slot);
  if(Number.isInteger(slot)&&slot>=1&&slot<=6)return keyholderNicknameColors[slot-1];
  // Invited guests retain a stable accent across refreshes and nickname changes.
  let hash=0;for(const c of String(user))hash=(Math.imul(hash,31)+c.codePointAt(0))>>>0;
  return ['#a5e0df','#d7c1a4','#aed0ff','#cde6a3','#e7b7d8','#c5d0df'][hash%6];
}
// Message provenance is separate from identity verification and read receipts.
let activeOriginStatus=null;
function closeOriginStatus(){
  if(!activeOriginStatus)return;
  const current=activeOriginStatus;activeOriginStatus=null;
  current.close();
}
function messageSource(m){
  if(m.origin==='discord'||m.user?.startsWith('discord:'))return 'discord';
  if(m.origin==='email')return 'email';
  if(m.origin==='blockchain')return 'ztext';
  return 'vps';
}
function discordAuthor(m){
  return /^\[([^\]\r\n]{1,64})\] /.exec(m.body||'')?.[1]||'Discord user';
}
function messageOriginIndicator(m){
  const email=m.origin==='email';
  const confirmed=!email&&m.chainState==='confirmed'&&Number.isInteger(m.chainConfirmations)&&m.chainConfirmations>0;
  const chain=confirmed?('Confirmed · '+m.chainConfirmations+' confirmation'+(m.chainConfirmations===1?'':'s')):
    m.chainState==='mempool'?'Mempool · 0 confirmations':m.chainState==='not-seen'?'Not currently seen':'Confirmation status unavailable';
  const auth=m.chainAuth==='dm-external'?'Private inbox · Sender not verified':m.chainAuth==='dm-return-code'?'Shared return reference · Sender not verified':m.chainAuth==='dm-reply-code'?'Private reply reference (not wallet ownership)':m.chainAuth==='reply-code'?'Reply code':m.chainAuth==='owner-approved'?'Owner approved':m.chainAuth==='inbox-verified'?'Verified inbox · Shielded message':'Shielded message';
  const label=email?'Email reply · linked to verified contact by private reply reference':
    'Z-Text · '+chain+' · '+auth+(m.chainAuth==='reply-code'||m.chainAuth==='owner-approved'?'':' · External memo · Sender not independently authenticated');
  return compactOriginIndicator(label,email?'email origin-email':confirmed?'shield contact-ready':'shield contact-muted');
}
function discordOriginIndicator(m){
  const fromDiscord=messageSource(m)==='discord';
  const accepted=Boolean(m.discordAccepted);
  const n=Number.isInteger(m.discordReadCount)&&m.discordReadCount>0?m.discordReadCount:0;
  let label=fromDiscord?'Discord · Received by VPS chat (not an SSH identity)':'Discord relay';
  if(accepted)label+=' · Accepted by Discord '+new Date(m.discordAccepted*1000).toLocaleString()+' · '+(n?n+' explicit read acknowledgement'+(n===1?'':'s'):'No explicit read acknowledgement');
  return compactOriginIndicator(label,'discord origin-discord',accepted?(n?'✓✓ '+n:'✓'):'');
}
function compactOriginIndicator(label,iconClass,receipt=''){
  const wrapper=make('span','message-origin-indicator'+(receipt?' has-transport-receipt':''));
  const button=make('button','message-origin-trigger');
  button.type='button';button.setAttribute('aria-label',label);button.setAttribute('aria-expanded','false');
  const icon=make('span','contact-icon contact-icon-'+iconClass);
  icon.setAttribute('aria-hidden','true');button.append(icon);
  if(receipt){const mark=make('span','transport-receipt-mark',receipt);mark.setAttribute('aria-hidden','true');button.append(mark)}
  wrapper.append(button);
  let tooltip=null,pinned=false;
  function show(){
    if(tooltip)return;
    closeOriginStatus();
    tooltip=make('span','message-origin-tooltip',label);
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
/* Keybridge reply arrow v0.2.9 */
function replyOriginButton(m){
  const id=Number(m.reply), original=rows.find(x=>x.id===id);
  const isDiscord=original&&messageSource(original)==='discord';
  const preview=original?(isDiscord?(original.body||'').replace(/^\[[^\]\r\n]{1,64}\] /,''):(original.body||'')):'';
  const title=original?((isDiscord?discordAuthor(original):display(original.user))+': '+preview.slice(0,160)):'Original message #'+id;
  const b=action('↰',()=>jumpReplyOrigin(room,id));
  // Only a small arrow is rendered; the original preview is available on hover/focus.
  b.className='reply-origin-arrow';
  b.title=title;b.setAttribute('aria-label','Go to original: '+title);
  return b;
}
let replyJumpSequence=0;
async function jumpReplyOrigin(target,id){
  if(!Number.isSafeInteger(id)||id<=0||room!==target)return;
  const selection=++replyJumpSequence, priorHistory=historySeq;
  const locate=()=>document.querySelector('[data-message-id="'+id+'"]');
  const focusOriginal=el=>{
    el.scrollIntoView({block:'center',behavior:matchMedia('(prefers-reduced-motion: reduce)').matches?'instant':'smooth'});
    el.classList.add('reply-origin-highlight');
    setTimeout(()=>el.classList.remove('reply-origin-highlight'),1800);
  };
  let el=locate();if(el){focusOriginal(el);return}
  try{
    const j=await api('messages?room='+encodeURIComponent(target)+'&after='+(id-1));
    if(room!==target||selection!==replyJumpSequence||priorHistory!==historySeq)return;
    const found=j.messages.some(x=>x.id===id);
    if(!found){$('notice').textContent='Original message is no longer available.';return}
    historySeq++;historyMode=true;rows=j.messages;pinned=j.pinned||[];receiptCounts=j.receiptCounts||{};
    lastRender='';$('older').hidden=true;render();updateHistoryControls();syncReceipts();
    el=locate();if(el)focusOriginal(el);
  }catch(e){
    if(room===target&&selection===replyJumpSequence)$('notice').textContent='Original message unavailable.';
  }
}

function render(forceBottom=false){let key=JSON.stringify([room,rows,pinned,receiptCounts,state.holders.map(h=>[h.id,h.display,h.streams,h.avatar,h.online,h.slot]),state.guests]);if(lastRender===key)return;lastRender=key;closeOriginStatus();renderPins();let wrap=document.querySelector('.messages-wrap'), bottom=wrap.scrollHeight-wrap.clientHeight-wrap.scrollTop<90, previousScroll=wrap.scrollTop, target=$('messages');const restore=activeMessageMenu&&activeMessageMenu.room===room?{id:activeMessageMenu.id,mode:activeMessageMenu.mode,focused:activeMessageMenu.panel.contains(document.activeElement)?document.activeElement.textContent:null}:null;closeMessageMenu();let restoreAnchor=null,restoreMessage=null;target.replaceChildren();if(!rows.length)target.append(make('p','empty','No messages yet. Start the conversation.'));let day='',previousAuthor=null;for(let m of rows){let date=new Date(m.created*1000),label=date.toLocaleDateString();if(day!==label){target.append(make('div','day',label));day=label;previousAuthor=null}const external=m.chainAuth==='dm-external',authorKey=external?'external:'+m.user:m.user;const continued=previousAuthor===authorKey;previousAuthor=authorKey;let h=state.holders.find(h=>h.id===m.user)||(state.guests?.[m.user]?{id:m.user,avatar:'preset-23'}:null), msg=make('div','msg'+(m.user===state.user&&!external?' mine':'')+(continued?' message-continuation':' message-group-start')), main=make('div','msg-main'), meta=make('div','meta'), [cl,r]=role(m.user);const fromDiscord=messageSource(m)==='discord';let name=make('strong','author-name',external?'External Z-Text':fromDiscord?discordAuthor(m):display(m.user));name.title=external?'Sender not verified':display(m.user);name.style.color=nicknameColor(h,m.user);let details=make('div','author-details'),time=make('time','message-time',date.toLocaleTimeString([],{hour:'2-digit',minute:'2-digit',hourCycle:'h23'}));time.dateTime=date.toISOString();time.title=(external?'External Z-Text':display(m.user))+' · '+date.toLocaleString();time.setAttribute('aria-label',time.title);if(!continued){details.append(make('span','role '+cl,external?'UNVERIFIED':r));meta.append(name,details)}if(m.origin==='blockchain')msg.classList.add('chain-message');if(m.origin==='email')msg.classList.add('email-message');if(fromDiscord)msg.classList.add('discord-message');msg.dataset.messageId=m.id;let bubble=make('div','bubble'),body=make('div','message-body');if(m.reply){bubble.classList.add('has-inline-reply','reply-arrow-row');bubble.append(replyOriginButton(m))}if(m.body)appendLinkedText(body,external?m.body.replace(/^\[External Z-Text · unverified\] /,''):fromDiscord?m.body.replace(/^\[[^\]\r\n]{1,64}\] /,''):m.body);if(m.file){let box=make('div','attachment');box.append(make('strong','','📎 '+m.file.name),make('small','',bytes(m.file.size)+' · '+(m.pin?'Pinned · no expiration':m.file.expired?'Expired':'Expires '+new Date(m.file.expires*1000).toLocaleString())));if(!m.file.expired){if(m.file.image)box.append(imagePreview(m));let a=make('a','download','Download file');a.href='/chat/api/file?id='+m.id;a.download=m.file.name;box.append(a)}else box.append(make('span','expired','File deleted'));body.append(box)}let controls=make('div','message-tools'),menuButton=action('···',()=>{if(activeMessageMenu?.anchor===menuButton)closeMessageMenu(true);else openMessageMenu(menuButton,m)});menuButton.className='message-more';menuButton.textContent='…';menuButton.title='Message actions';menuButton.setAttribute('aria-label','Message actions');menuButton.setAttribute('aria-expanded','false');if(m.origin==='blockchain'||m.origin==='email')controls.append(messageOriginIndicator(m));if(fromDiscord||m.discordAccepted)controls.append(discordOriginIndicator(m));if(messageSource(m)!=='vps'||m.discordAccepted)bubble.classList.add('has-channel-indicator');controls.append(receiptButton(m),menuButton);bubble.append(body,controls);let content=make('div','message-content');content.append(bubble);let counts=new Map();for(let r of m.reactions)counts.set(r.emoji,(counts.get(r.emoji)||0)+1);if(counts.size){let reactions=make('div','message-reactions');for(let [e,count] of counts){let b=action(e+' '+count,()=>react(m.id,e));b.className='reaction';reactions.append(b)}content.append(reactions)}if(restore?.id===m.id){restoreAnchor=menuButton;restoreMessage=m}if(m.edited){let edited=make('span','edited-label','Edited');edited.title=new Date(m.edited*1000).toLocaleString();meta.append(edited)}if(m.pin)meta.append(make('span','pin-label','📌 Pinned'));main.append(meta,content,time);const avatarCell=continued||external?make('div','avatar-placeholder'):m.user==='system:funding'?make('div','avatar discord-avatar','📋'):fromDiscord?make('div','avatar discord-avatar','D'):avatar(h);if(continued)avatarCell.setAttribute('aria-hidden','true');msg.append(avatarCell,main);target.append(msg)}if(bottom||forceBottom)wrap.scrollTop=wrap.scrollHeight;else wrap.scrollTop=previousScroll;if(restoreAnchor){openMessageMenu(restoreAnchor,restoreMessage,restore.mode,false);if(restore.focused!==null&&activeMessageMenu)[...activeMessageMenu.panel.querySelectorAll('button')].find(b=>b.textContent===restore.focused)?.focus({preventScroll:true})}}
function deleteButton(m){let b=action('Delete',()=>deleteOwnMessage(m));b.className='delete-message';return b}
async function deleteOwnMessage(m){if(!state||m.user!==state.user)return;const originalRoom=room;if(!confirm('Delete this message for everyone?'+(m.file?' Its attachment will also be deleted.':'')+(m.pin?' It will be removed from pinned messages.':'')+' This cannot be undone.'))return;try{await api('delete-message',{id:m.id});rows=rows.filter(x=>x.id!==m.id);pinned=pinned.filter(x=>x.id!==m.id);if(reply?.id===m.id){reply=null;$('reply').hidden=true}lastRender='';if(room===originalRoom&&!requestOnly(room))render();await refresh()}catch(e){$('notice').textContent=e.message}}
async function togglePin(m){try{await api('pin',{id:m.id,pin:!m.pin});await refresh()}catch(e){$('notice').textContent=e.message}}
function renderPins(){let panel=$('pinned-panel'),list=$('pinned-list');panel.hidden=false;$('pinned-title').textContent='📌 Pinned messages ('+pinned.length+')';list.replaceChildren();if(!pinned.length)list.append(make('p','empty-pin','No pinned messages in this room.'));for(let m of pinned){let box=make('div','pin-item'),info=make('div');let title=make('strong','',''+display(m.user)+' · ');if(m.file)title.append(document.createTextNode(m.file.name));else appendLinkedText(title,m.body);info.append(title,make('small','','Pinned by '+display(m.pin.user)+(m.edited?' · Edited':'')));if(m.file){if(m.file.image&&!m.file.expired)info.append(imagePreview(m));let a=make('a','download','Download · '+bytes(m.file.size));a.href='/chat/api/file?id='+m.id;a.download=m.file.name;info.append(a)}let controls=make('div','pin-controls');controls.append(action('Unpin',()=>togglePin(m)));if(m.user===state.user){if(!m.file&&!m.origin)controls.append(editButton(m));controls.append(deleteButton(m))}box.append(info,controls);list.append(box)}}
async function react(id,emoji){try{await api('react',{id,emoji});await refresh()}catch(e){$('notice').textContent=e.message}}
function renderRequests(){let panel=$('request-panel'),list=$('request-list'),only=requestOnly(room);panel.hidden=!only&&!requestRows.length;panel.classList.toggle('request-only',only);if(only)panel.open=true;$('request-title').textContent='Funding requests ('+(state.requestCounts?.[room]||0)+')';$('request-more').hidden=!requestMore;let key=JSON.stringify([room,requestRows,state.user,state.smtpConfigured]);if(key===requestRender)return;requestRender=key;list.replaceChildren();if(!requestRows.length){list.append(make('p','empty','No funding requests.'));return}for(let q of requestRows){let card=make('article','request-card'),heading=make('div','request-heading');heading.append(make('strong','',q.title),make('span','request-status '+q.status,q.status));card.append(heading,make('div','request-ref',q.stream+' · #'+q.id+' · '+new Date(q.created*1000).toLocaleDateString()),make('div','request-amount',q.amount+' BTCZ'));if(q.deleteAt)card.append(make('p','trash-expiry','Permanently deleted '+new Date(q.deleteAt*1000).toLocaleString()));for(let [label,value] of [['Submitted by',q.name],['Contact',q.contact],['Recipient',q.destination],['Purpose',q.description]]){if(!value)continue;let field=make('div','request-field');field.append(make('small','',label),make('div','',value));card.append(field)}let votes=make('div','request-votes');for(let u of q.authorized){let v=q.votes.find(v=>v.user===u);votes.append(make('span','vote '+(v?.vote||'pending'),display(u)+': '+(v?.vote||'pending')))}if(!q.authorized.length)votes.append(make('span','vote pending','No authorized signer configured'));card.append(votes);let controls=make('div','request-controls');if(q.room===q.stream&&q.authorized.includes(state.user)){for(let v of ['approve','reject']){let b=action(v==='approve'?'Approve':'Reject',()=>requestAction('request-vote',{id:q.id,vote:v}));b.className='vote-button '+v;controls.append(b)}}let sel=make('select');sel.setAttribute('aria-label','Move request');let placeholder=make('option','','Move to…');placeholder.value='';sel.append(placeholder);for(let [r,label] of [['inbox','Requests'],[q.stream,q.stream+' stream'],['general','General'],['spam','Spam'],['trash','Trash']]){if(r===q.room)continue;let o=make('option','',label);o.value=r;sel.append(o)}sel.onchange=()=>{let dest=sel.value;if(dest&&confirm('Move request to '+rooms[dest][0]+'?'))requestAction('request-move',{id:q.id,room:dest});else sel.value=''};controls.append(sel);card.append(controls);if(q.status==='approved'&&q.room===q.stream){let share=make('div','public-share-controls');if(q.publicShare){let link=location.origin+'/chat/approved?ref='+q.publicShare.token;let a=make('a','message-link','View public approval');a.href=link;a.target='_blank';a.rel='noopener noreferrer';share.append(a,action('Copy share link',()=>copyPublicLink(link)));if(q.authorized.includes(state.user))share.append(action('Unpublish',()=>{if(confirm('Remove this public approval link?'))requestAction('request-unpublish',{id:q.id})}))}else if(q.authorized.includes(state.user))share.append(action('Create public share link',()=>openPublish(q)));card.append(share)}let notice=make('div','mail-notice');if(q.mailNotice){notice.append(make('small','','Email authorized by '+display(q.mailNotice.authorizedBy)+' · '+new Date(q.mailNotice.authorizedAt*1000).toLocaleString()));for(let r of q.mailNotice.recipients)notice.append(make('span','vote '+(r.status==='sent'?'approve':r.status==='failed'?'reject':'pending'),display(r.user)+': '+r.status))}else if(q.room!=='trash'){let b=action('Authorize email notice',()=>{let warning=q.room==='spam'?'This request is in Spam. ':'';if(confirm(warning+'Authorize one email notice for the opted-in signers of '+q.stream+'?'))requestAction('request-notify',{id:q.id})});b.className='notify-button';b.disabled=!state.smtpConfigured;notice.append(b);if(!state.smtpConfigured)notice.append(make('small','','SMTP not configured'));}card.append(notice);let history=make('details','request-history');history.append(make('summary','','Routing history'));for(let h of q.history)history.append(make('p','',display(h.user)+' · '+h.old_room+' → '+h.new_room+' · '+new Date(h.created*1000).toLocaleString()));card.append(history);list.append(card)}}
async function requestAction(path,data){try{await api(path,data);requestOffset=0;requestRender='';await refresh()}catch(e){alert(e.message)}}
$('request-more').onclick=async()=>{let current=room;try{let j=await api('requests?room='+encodeURIComponent(current)+'&offset='+requestRows.length);if(current!==room)return;let ids=new Set(requestRows.map(q=>q.id));requestRows.push(...j.requests.filter(q=>!ids.has(q.id)));requestMore=j.more;requestOffset=requestRows.length;renderRequests()}catch(e){alert(e.message)}};
async function refresh(){if(busy)return;busy=true;let current=room;try{state=await api('state');let req=isDM(current)?{requests:[],more:false}:await api('requests?room='+encodeURIComponent(current));if(current!==room)return;let mapRequests=new Map(req.requests.map(q=>[q.id,q]));if(requestOffset>50){for(let offset=50;offset<requestOffset&&offset<=100000;offset+=50){let more=await api('requests?room='+encodeURIComponent(current)+'&offset='+offset);if(current!==room)return;for(let q of more.requests)mapRequests.set(q.id,q);req.more=more.more;if(!more.more)break}}requestRows=[...mapRequests.values()];requestMore=req.more;renderRequests();updateHistoryControls();if(requestOnly(current)){showState();$('connection').textContent='Connected';$('connection').parentElement.classList.remove('reconnecting');return}if(historyMode){showState();$('connection').textContent='Connected';$('connection').parentElement.classList.remove('reconnecting');syncReceipts();return}let j=await api('messages?room='+encodeURIComponent(current)+'&known_from='+(rows[0]?.id||9223372036854775000));if(current!==room||historyMode)return;let map=new Map(rows.map(m=>[m.id,m]));pinned=j.pinned||[];let pinMap=new Map(pinned.map(m=>[m.id,m.pin]));for(let m of map.values())m.pin=pinMap.get(m.id)||null;for(let id of j.removed||[]){map.delete(id);if(reply?.id===id){reply=null;$('reply').hidden=true}}for(let m of j.edits||[]){let old=map.get(m.id);if(old){old.body=m.body;old.edited=m.edited;old.revision=m.revision}}for(let m of j.messages)map.set(m.id,m);rows=[...map.values()].sort((a,b)=>a.id-b.id);receiptCounts=j.receiptCounts||{};$('older').hidden=j.messages.length<100&&rows.length<=100;showState();render();$('connection').textContent='Connected';$('connection').parentElement.classList.remove('reconnecting');syncReceipts();if($('receipt-dialog').open&&receiptId!==null)loadReceipts(receiptId);updateHistoryControls()}catch(e){$('connection').textContent='Reconnecting';$('connection').parentElement.classList.add('reconnecting');$('service-open').querySelector('i').dataset.status='error';$('notice').textContent=e.message}finally{busy=false}}
function switchRoom(r){if(r!==room&&$('dm-z-dialog').open)$('dm-z-dialog').close();if(room===r)return;if(!rooms[r]&&!direct(r))return;closeMessageMenu();drafts.set(room,$('message').value);room=r;historyMode=false;historySeq++;updateHistoryControls();$('message').value=drafts.get(r)||'';$('message').dispatchEvent(new Event('chat-draft-change'));$('emoji-panel').hidden=true;rows=[];pinned=[];receiptCounts={};reported.clear();receiptRoom=r;requestRows=[];requestOffset=0;requestRender='';$('request-list').replaceChildren();$('request-panel').open=requestOnly(r);$('request-panel').hidden=!requestOnly(r);document.querySelector('.messages-wrap').hidden=requestOnly(r);document.querySelector('.composer-wrap').hidden=requestOnly(r);$('pinned-panel').hidden=requestOnly(r);if(!requestOnly(r))renderPins();reply=null;historyBefore=null;$('reply').hidden=true;$('messages').replaceChildren();$('notice').textContent='';$('room-title').textContent=roomTitle(r);$('room-desc').textContent=roomDesc(r);$('message').placeholder=isDM(r)?'Message '+display(direct(r).peer):'Message #'+r.toLowerCase();document.querySelectorAll('.room').forEach(b=>b.classList.toggle('active',(b.dataset.room===r)||(b.id==='dm-open'&&isDM(r))));lastRender='';if(state)showState();refresh()}
document.querySelectorAll('.room[data-room]').forEach(b=>b.onclick=()=>switchRoom(b.dataset.room));
function renderDMList(){if(!state)return;let ds=state.directMessages||[],unread=ds.reduce((sum,d)=>sum+(d.room===room?0:d.unread),0);$('dm-unread').textContent=unread||'';$('dm-capacity').textContent=state.directActiveCount+' / '+state.directLimit+' active conversations across the workspace · 1 GB each';let list=$('dm-list');if(!$('dm-dialog').open)return;let key=JSON.stringify(ds.map(d=>[d.room,d.peer,d.active,d.unread,d.storageUsed,display(d.peer),holder(d.peer)?.online,holder(d.peer)?.avatar]).concat([state.directActiveCount]));if(list.dataset.key===key)return;list.dataset.key=key;list.replaceChildren();for(let d of [...ds].sort((a,b)=>Number(b.active)-Number(a.active)||b.unread-a.unread)){let b=action('',()=>{$('dm-dialog').close();switchRoom(d.room)});b.className='dm-choice';let h=holder(d.peer),info=make('div','dm-info');info.append(contactName(h),make('small','',d.active?bytes(d.storageUsed)+' used':state.directActiveCount>=state.directLimit?'No free slot':'Start private conversation'));b.append(avatar(h),info);if(d.unread)b.append(make('b','dm-badge',String(d.unread)));b.disabled=!d.active&&state.directActiveCount>=state.directLimit;list.append(b)}}
$('dm-open').onclick=()=>{$('dm-dialog').showModal();renderDMList()};
$('dm-close').onclick=()=>$('dm-dialog').close();

$('older').onclick=async()=>{if(!rows.length)return;let current=room;let wrap=document.querySelector('.messages-wrap'),height=wrap.scrollHeight;try{let j=await api('messages?room='+room+'&before='+rows[0].id);if(current!==room||historyMode)return;rows=[...j.messages,...rows];Object.assign(receiptCounts,j.receiptCounts||{});lastRender='';render();wrap.scrollTop+=wrap.scrollHeight-height;$('older').hidden=j.messages.length<100}catch(e){$('notice').textContent=e.message}};
$('composer').onsubmit=async e=>{e.preventDefault();let body=$('message').value.trim(),target=room;if(!body)return;try{await api('send',{room:target,body,reply:reply?.id??null});if(room!==target&&drafts.get(target)?.trim()===body)drafts.delete(target);if(room===target&&$('message').value.trim()===body){$('message').value='';$('message').dispatchEvent(new Event('chat-draft-change'));drafts.delete(target);reply=null;$('reply').hidden=true;$('notice').textContent='';}if(room===target&&historyMode){historyMode=false;rows=[];lastRender='';updateHistoryControls()}await refresh();document.querySelector('.messages-wrap').scrollTop=1e9}catch(e){$('notice').textContent=e.message}};
$('message').onkeydown=e=>{if(e.key==='Enter'&&!e.shiftKey&&!e.isComposing){e.preventDefault();$('composer').requestSubmit()}};
let emergencyZContacts=new Set(),zContactReady=new Map(),zContactVerified=new Map(),zContactRegistration=new Map(),zBridgeOnline=null,zStatusFetched=0,zStatusSequence=0,zPollBusy=false,contactDirectorySnapshot=null;
function txExplorerLink(txid,label){
  if(typeof txid!=='string'||! /^[a-f0-9]{64}$/i.test(txid))return null;
  const a=make('a','message-link',label+' ↗');a.href='https://explorer.example.invalid/tx/'+txid.toLowerCase();a.target='_blank';a.rel='noopener noreferrer';a.referrerPolicy='no-referrer';return a;
}
function paymentTracking(box,x,data){
  const done=['submitted','sent','dispatching'].includes(x.status);
  const required=x.payment_required||data.confirmations;
  const n=x.payment_confirmations;
  const stale=(!data.online||!x.payment_updated||Date.now()/1000-x.payment_updated>90)&&!done;
  let pay=x.received==null?(done?'Payment accepted · count not recorded':x.status==='confirming'?'Payment detected · count unavailable':'Payment confirmations pending'):
    x.received===0?'Waiting for transparent payment':
    'Payment · '+(Number.isInteger(n)?n:'?')+(required?'/'+required:'')+' confirmations';
  if(x.received!=null&&x.received!==x.amount)pay+=' · '+bridgeAmount(x.received)+' / '+bridgeAmount(x.amount)+' BTCZ';
  if(stale&&x.payment_updated)pay+=' · last known';
  if(done&&x.payment_updated)pay+=' · at dispatch';
  box.append(make('div','tracking-status '+(!stale&&(done||(x.received===x.amount&&Number.isInteger(n)&&required&&n>=required))?'tracking-ok':'tracking-wait'),pay));
  for(const [idx,tx] of (x.payment_txids||[]).entries()){
    const a=txExplorerLink(tx,'Payment TX '+(idx+1));if(a)box.append(a);
  }
  const c=x.send_confirmations;
  const sendStale=!data.online||!x.send_updated||Date.now()/1000-x.send_updated>90;
  let status=x.status==='sent'?(c==null?'Broadcast · confirmation count unavailable':c<0?'Transaction conflict · review required':c===0?'Broadcast · 0 confirmations':'Confirmed · '+c+' confirmations'):(x.status==='dispatching'||x.status==='submitted'?'Sending Z-Message…':x.status==='manual-review'?'Manual review required':x.status==='expired'?'Invoice expired':'Waiting for payment');
  if(x.status==='sent'&&c!=null&&sendStale)status+=' · last known';
  box.append(make('div','tracking-status '+(x.status==='sent'&&!sendStale&&c>0?'tracking-ok':'tracking-wait'),'Z-Message · '+status));
  const reasons={'invalid-fee':'Fee rejected by wallet','rpc-rejected':'Wallet RPC rejected the send','dispatch-uncertain':'Send outcome uncertain','operation-unavailable':'Wallet operation unavailable','operation-failed':'Wallet operation failed','recovery-check-failed':'Recovery preflight refused','recovery-contact-changed':'Contact changed'};
  if(x.status==='manual-review')box.append(make('p','hint',(reasons[x.review_reason]||'Operator review required')+' · Do not pay again.'));
  const a=txExplorerLink(x.txid,'Z-Message TX');if(a)box.append(a);
}
function renderContactPayments(data){
  const host=$('contact-payments');if(!host)return;
  host.replaceChildren(make('h3','','Your Z-Text payments'));
  if(!data){host.append(make('p','hint','Confirmation status unavailable'));return;}
  if(!data.invoices?.length){host.append(make('p','hint','No payments created.'));return;}
  for(const x of data.invoices)host.append(compactPaymentRow(x,data));
}
// A single link per invoice: prefer the outgoing shielded transaction,
// otherwise use the first valid transparent payment TX. Full details remain in Z-Text Bridge.
function compactPaymentRow(x,data){
  const send=txExplorerLink(x.txid,'Z-Message TX');
  const payment=(Array.isArray(x.payment_txids)?x.payment_txids:[]).map(tx=>txExplorerLink(tx,'Payment TX')).find(Boolean);
  const link=send||payment;
  const name=display(x.recipient),date=new Date(x.created*1000);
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
  const row=link||make('div');
  row.className='contact-payment-line'+(link?' contact-payment-link':'');
  const detail=name+' · '+date.toLocaleString()+' · '+status+(link?' · Open '+(send?'Z-Message':'payment')+' transaction in explorer':' · No transaction available');
  row.title=detail;row.setAttribute('aria-label',detail);
  row.replaceChildren(make('span','contact-payment-name',name),make('span','contact-payment-date',date.toLocaleDateString(undefined,{month:'short',day:'numeric'})+' '+date.toLocaleTimeString(undefined,{hour:'2-digit',minute:'2-digit'})),make('span','contact-payment-state '+tone,status));
  if(link)row.append(make('span','contact-payment-arrow','↗'));
  return row;
}
/* Keybridge contact icons v0.3.5 */
function contactIcon(kind,status,title){
  const tone=status===true||status==='ready'?'contact-ready':status==='pending'?'contact-pending':'contact-muted';
  const icon=make('span','contact-icon contact-icon-'+kind+' '+tone);
  icon.title=title;icon.setAttribute('aria-label',title);icon.setAttribute('role','img');return icon;
}
function contactStatusBadges(user,emailStatus){
  const strip=make('div','contact-badges');strip.dataset.contactUser=user;strip.dataset.emailStatus=emailStatus;
  const emailCurrent=emailStatus==='current',emailPending=['unverified','reconfirm'].includes(emailStatus);
  const email=contactIcon('email',emailCurrent?'ready':emailPending?'pending':'missing',emailCurrent?'Emergency email verified for the current SSH identity':emailStatus==='unverified'?'Email registered · verification code required':emailStatus==='reconfirm'?'Email registered · reverification required after SSH key change':'No emergency email registered');
  const known=zContactReady.has(user),ready=zContactReady.get(user)===true,verified=zContactVerified.get(user)===true,registration=zContactRegistration.get(user);
  let tone='missing',title='No Z-Text contact registered';
  if(zBridgeOnline===null||!known){title='Z-Text status unavailable'}
  else if(ready){tone='ready';title='Z-Text destination ready · '+(verified?'private inbox verified':'private inbox not verified')+(zBridgeOnline?'':' · bridge offline')}
  else if(verified){tone='ready';title='Private inbox verified · no outgoing contact destination'+(zBridgeOnline?'':' · bridge offline')}
  else if(registration&&registration!=='missing'){
    tone='pending';title=registration==='reconfirm'?'Z-Text registered · reconfirm after SSH key change':registration==='invalid'?'Z-Text registered · invalid destination':registration==='inbox-only'?'Private inbox created · verification pending':'Z-Text registered · setup pending';
  }
  const z=contactIcon('shield',tone,title);
  strip.append(email,z);return strip;
}
function rememberBridgeContactStatuses(data){
  const old=JSON.stringify([zBridgeOnline,[...zContactReady],[...zContactVerified],[...zContactRegistration]]);
  zBridgeOnline=data?!!data.online:null;
  zContactReady=new Map(data?.contacts?.map(c=>[c.user,!!c.ready])||[]);
  zContactVerified=new Map(data?.contacts?.map(c=>[c.user,!!c.verified])||[]);
  zContactRegistration=new Map(data?.contacts?.map(c=>[c.user,c.registration])||[]);
  emergencyZContacts=new Set(zBridgeOnline?[...zContactReady].filter(([,ready])=>ready).map(([user])=>user):[]);
  zStatusFetched=Date.now();
  if($('contacts-dialog').open)renderContactPayments(data);
  for(const strip of $('members').querySelectorAll('.contact-badges')){
    strip.replaceChildren(...contactStatusBadges(strip.dataset.contactUser,strip.dataset.emailStatus).children);
  }
  if($('contacts-dialog').open&&contactDirectorySnapshot&&old!==JSON.stringify([zBridgeOnline,[...zContactReady],[...zContactVerified],[...zContactRegistration]]))renderContacts(contactDirectorySnapshot,false);
}
async function getBridgeWithContactStatuses(){
  const seq=++zStatusSequence;
  try{const data=await api('bridge');if(seq===zStatusSequence)rememberBridgeContactStatuses(data);return data}
  catch(e){if(seq===zStatusSequence)rememberBridgeContactStatuses(null);throw e}
}
function maybeRefreshContactStatuses(){
  if(!state||$('app').hidden||document.visibilityState==='hidden'||zPollBusy||Date.now()-zStatusFetched<($('contacts-dialog').open?10000:20000)||$('bridge-dialog').open)return;
  zPollBusy=true;
  const directory=$('contacts-dialog').open?api('contacts').then(data=>{if($('contacts-dialog').open)renderContacts(data,false)}).catch(()=>{}):Promise.resolve();
  Promise.all([getBridgeWithContactStatuses().catch(()=>{}),directory]).finally(()=>{zPollBusy=false});
}

function renderContacts(data,prefill){if(contactDirectorySnapshot!==data)rememberEmergencyRates(data);contactDirectorySnapshot=data;let mine=data.contacts.find(c=>c.user===state.user),list=$('contacts-list');let verification=$('contact-verification');verification.hidden=mine?.status!=='unverified';$('contact-send-code').disabled=!data.smtpConfigured;if(prefill){$('contact-code').value='';$('contact-email').value=mine?.email||'';$('contact-notify').checked=mine?.email?mine.notify:true}list.replaceChildren();for(let c of data.contacts){let row=make('div','contact-row'),info=make('div');info.className='contact-person';info.append(contactName({...holder(c.user),id:c.user},'strong',false),contactStatusBadges(c.user,c.status));row.append(avatar(holder(c.user)),info);if(c.user!==state.user&&(c.status==='current'||emergencyZContacts.has(c.user))){let b=action('Emergency notice',()=>composeEmergency(c.user));b.className='emergency-button';b.disabled=!(data.smtpConfigured&&c.status==='current')&&!emergencyZContacts.has(c.user);row.append(b)}list.append(row)}let recent=$('emergency-history');recent.replaceChildren();if(data.emergencyNotices?.length){recent.append(make('strong','','Your recent emergency notices'));for(let n of data.emergencyNotices)recent.append(make('p','hint',display(n.recipient)+' · '+mailStatus(n)+' · '+new Date(n.created*1000).toLocaleString()))}$('smtp-status').textContent=data.smtpConfigured?'SMTP configured · delivery occurs only after manual approval.':'Email delivery is not configured yet. Emergency contacts remain registered.';if(data.emailReplyStatus)$('smtp-status').textContent+=' · Email replies: '+(data.emailReplyStatus==='online'?'online — first reply to General':data.emailReplyStatus==='connecting'?'waiting for IMAP connection':data.emailReplyStatus==='error'?'connection error':'not configured');}
async function openContacts(){if(!state)return;$('contact-status').textContent='';$('contacts-dialog').showModal();$('contact-form').hidden=true;try{let [data,z]=await Promise.all([api('contacts'),getBridgeWithContactStatuses().catch(()=>null)]);renderContacts(data,true);$('contact-form').hidden=false}catch(e){$('contact-status').textContent=e.message;$('contacts-list').replaceChildren(make('p','hint',e.message))}}
$('contacts').onclick=openContacts;$('contact-reminder-open').onclick=openContacts;$('contacts-close').onclick=()=>$('contacts-dialog').close();
$('contact-form').onsubmit=async e=>{e.preventDefault();let button=e.currentTarget.querySelector('button[type=submit]');button.disabled=true;try{await api('contact',{email:$('contact-email').value,notify:$('contact-notify').checked});renderContacts(await api('contacts'),true);$('contact-status').textContent='Contact saved. If not yet verified, request a code below.';await refresh()}catch(e){$('contact-status').textContent=e.message}finally{button.disabled=false}};
$('profile').onclick=()=>{const h=holder(state.user);$('profile-identity').textContent='Multisig name: '+h.defaultDisplay+' · SSH identity: '+state.user+' · K'+h.slot;$('profile-name').value=h.display===h.defaultDisplay?'':h.display;$('profile-error').textContent='';$('profile-dialog').showModal();$('avatar-status').textContent='';renderAvatarPicker()};
$('profile-cancel').onclick=()=>$('profile-dialog').close();
$('profile-form').onsubmit=async e=>{e.preventDefault();try{await api('profile',{display:$('profile-name').value});$('profile-dialog').close();await refresh()}catch(e){$('profile-error').textContent=e.message}};
$('logout').onclick=async()=>{await api('logout',{});location.reload()};
let transfer=null;
$('attach').onclick=()=>{if(!transfer)$('file-input').click()};
$('file-input').onchange=()=>{let f=$('file-input').files[0];$('file-input').value='';uploadFile(f)};
function uploadFile(f){if(!f)return;if(transfer){$('notice').textContent='A file is already being uploaded.';return}if(state&&f.size>(isDM(room)?state.directStorageLimit:state.storageLimit)){$('notice').textContent='This file exceeds the conversation storage quota.';return}let target=room;if(!confirm('Share '+f.name+' ('+bytes(f.size)+') in '+roomTitle(target)+'? The file expires automatically. Older file messages may be deleted to make room.'))return;let xhr=new XMLHttpRequest();transfer=xhr;$('transfer').hidden=false;$('transfer-name').textContent=f.name;$('transfer-progress').value=0; xhr.open('POST','/chat/api/upload?room='+encodeURIComponent(target));xhr.setRequestHeader('Content-Type','application/octet-stream');xhr.setRequestHeader('X-File-Name',encodeURIComponent(f.name));xhr.upload.onprogress=e=>{if(e.lengthComputable)$('transfer-progress').value=e.loaded/e.total*100;};const finish=()=>{transfer=null;$('transfer').hidden=true;refresh()};xhr.onload=()=>{if(xhr.status>=200&&xhr.status<300){$('notice').textContent='File shared';}else{try{$('notice').textContent=JSON.parse(xhr.responseText).error}catch(e){$('notice').textContent='Upload failed'}}finish()};xhr.onerror=()=>{$('notice').textContent='Upload interrupted';finish()};xhr.onabort=()=>{$('notice').textContent='Upload cancelled';finish()};xhr.send(f)};
$('message').addEventListener('paste',e=>{const item=[...(e.clipboardData?.items||[])].find(i=>i.kind==='file'&&i.type.startsWith('image/'));if(!item)return;const image=item.getAsFile();if(!image)return;e.preventDefault();const ext={'image/png':'png','image/jpeg':'jpg','image/webp':'webp','image/gif':'gif'}[image.type]||'bin';const stamp=new Date().toISOString().replace(/[:.]/g,'-');uploadFile(new File([image],'screenshot-'+stamp+'.'+ext,{type:image.type}));});
$('transfer-cancel').onclick=()=>transfer?.abort();
const categories={smile:'😀 😃 😄 😁 😆 😅 😂 🤣 😊 😇 🙂 🙃 😉 😌 😍 🥰 😘 😋 😜 🤪 🤔 🤨 😐 😑 😶 😏 😒 🙄 😬 🤥 😴 😪 😮 😱 😨 😰 😢 😭 😤 😡 🤬 🤯 🥳 😎 🤓 🧐 🤩 🤗 🤫 🫡 🫠 🥹',hands:'👍 👎 👏 🙌 🤝 🙏 👊 ✊ 🤞 ✌️ 🤟 👌 🤌 👋 🤚 🖐️ ✋ 🫶 💪 👀 👁️',hearts:'❤️ 🧡 💛 💚 💙 💜 🖤 🤍 🤎 💔 ❤️‍🔥 💖 💕',symbols:'✅ ❌ ⚠️ 🔒 🔓 🔑 💡 🔥 🎉 🚀 ⭐ 💯 💬 📣 📌 📎 📝 🗳️ 💰 💸 🪙 📈 📉 🖥️ 💻 🛠️ ⚙️ 🌍 🌎 🌏 🛰️ ⛓️ 🛡️ ⏳ 🕐 🤖',nature:'🐶 🐱 🐭 🐹 🐰 🦊 🐻 🐼 🐨 🐯 🦁 🐮 🐸 🐵 🐔 🐧 🦉 🦋 🐝 🌻 🌷 🌲 🌈 ☀️ 🌙 ⚡ ❄️',food:'🍎 🍇 🍓 🍒 🍍 🥑 🍔 🍟 🍕 🌮 🍣 🍦 🍰 ☕ 🍵 🥤 🍿',flags:'🇨🇦 🇺🇸 🇬🇧 🇫🇷 🇩🇪 🇪🇸 🇵🇹 🇧🇷 🇮🇹 🇵🇱 🇺🇦 🇯🇵 🇰🇷 🇨🇳'};
const emojiWords={'🚀':'rocket launch','😂':'laugh joy','👍':'thumb up yes','😭':'cry sad','❤️':'heart love','🔥':'fire','✅':'check approve','❌':'cross reject','🎉':'party celebrate','👀':'eyes look','🤝':'handshake','🙏':'pray thanks'};
function picker(){let q=$('emoji-search').value.trim().toLowerCase();$('emojis').replaceChildren();for(let [cat,list] of Object.entries(categories))for(let e of list.split(' '))if(!q||cat.includes(q)||(emojiWords[e]||'').includes(q)||e===q){let b=action(e,()=>{let inp=$('message');inp.setRangeText(e,inp.selectionStart,inp.selectionEnd,'end');inp.focus()});$('emojis').append(b)}}
$('emoji').onclick=()=>{$('emoji-panel').hidden=!$('emoji-panel').hidden;if(!$('emoji-panel').hidden){picker();$('emoji-search').focus()}};$('emoji-search').oninput=picker;
(async()=>{let frag=new URLSearchParams(location.hash.slice(1));let ticket=frag.get('ticket');if(ticket){history.replaceState(null,'',location.pathname);try{await api('login',{ticket})}catch(e){$('login-status').textContent=e.message;return}}try{state=await api('state');$('app').hidden=false;startAlerts();$('login').hidden=true;await refresh();setInterval(refresh,2000);setInterval(syncReceipts,700);const slot=frag.get('kbContact'),method=frag.get('kbMethod');if(/^[1-6]$/.test(slot||'')&&['email','ztext'].includes(method)){history.replaceState(null,'',location.pathname);const target=state.holders.find(h=>h.slot===Number(slot));if(target&&target.id!==state.user){await composeEmergency(target.id,method)}else{$('notice').textContent='Choose another keyholder in Contacts.'}}}catch(e){$('login-status').textContent='Open a fresh Keyholder Chat link from your authenticated SSH hub.'}})();

$('contact-send-code').onclick=async()=>{let b=$('contact-send-code');b.disabled=true;try{await api('contact-send-code',{});$('contact-status').textContent='Verification code sent. Check your inbox or Spam.';$('contact-code').focus()}catch(e){$('contact-status').textContent=e.message}finally{b.disabled=!state.smtpConfigured}};
$('contact-code-form').onsubmit=async e=>{e.preventDefault();let b=e.currentTarget.querySelector('button[type=submit]');b.disabled=true;try{await api('contact-verify',{code:$('contact-code').value});renderContacts(await api('contacts'),true);$('contact-status').textContent='Emergency contact verified.';await refresh()}catch(e){$('contact-status').textContent=e.message}finally{b.disabled=false}};

const emergencyPresets={urgent:'Please contact the keyholder team as soon as possible.',security:'An urgent security matter requires your attention. Please check the private chat.',signing:'Your participation is requested for an urgent multisig discussion or signature review.',availability:'Please confirm your availability and reconnect with the keyholder team.'};
let emergencyTarget=null,emergencyBusy=false;
const emergencyRates=new Map();
function rememberEmergencyRates(data){
  const offset=Number(data.serverTime)-Date.now()/1000;
  if(!Number.isFinite(offset))return;
  for(const c of data.contacts||[])if(c.emailRate)emergencyRates.set(c.user,{...c.emailRate,offset});
}
function waitSeconds(rate,clock=Date.now()/1000){return rate?Math.max(0,Math.ceil(rate.retryAt-clock-rate.offset)):0}
function clockLabel(seconds){return String(Math.floor(seconds/60)).padStart(2,'0')+':'+String(seconds%60).padStart(2,'0')}
function memoBytes(message){return new TextEncoder().encode(message.trim()).length}
function updateEmergencyControls(){
  if(!$('emergency-dialog').open)return;
  const message=$('emergency-message').value,email=$('emergency-email').checked,z=$('emergency-z').checked;
  const chars=[...message].length,bytes=memoBytes(message),bad=!message.trim()||chars>1000||(z&&bytes>280);
  const count=$('emergency-count');
  count.textContent=(email||!z?'Email · '+chars+' / 1000 characters':'')+(email&&z?' · ':'')+(z?'Z-Message · '+bytes+' / 280 UTF-8 bytes (512-byte total memo)':'');
  count.classList.toggle('limit-over',bad);
  const rate=emergencyRates.get(emergencyTarget),wait=waitSeconds(rate),rateEl=$('emergency-rate');
  rateEl.hidden=$('emergency-email').disabled;
  rateEl.textContent=rate?'Email anti-flood · '+rate.used+' / '+rate.limit+' notices in last hour · '+(wait?'Next email in '+clockLabel(wait):'Ready'):'Email quota unavailable · checked on submit.';
  rateEl.classList.toggle('limit-over',wait>0);
  if(!wait&&$('emergency-error').textContent==='Email anti-flood limit reached. Please wait before retrying.')$('emergency-error').textContent='';
  $('emergency-payment-hint').hidden=!z;
  $('emergency-form').querySelector('button[type=submit]').disabled=emergencyBusy||bad||(!email&&!z)||(email&&wait>0);
}
async function composeEmergency(user,method=null){
  emergencyTarget=user;$('emergency-title').textContent='Emergency notice · '+display(user);$('emergency-preset').value='urgent';$('emergency-message').value=emergencyPresets.urgent;$('emergency-message').readOnly=true;$('emergency-error').textContent='';if(method){$('emergency-preset').value='custom';$('emergency-message').value='';$('emergency-message').readOnly=false;}
  const emailAvailable=!!(state.smtpConfigured&&holder(user)?.emergencyContactActive);$('emergency-email').checked=emailAvailable&&method!=='ztext';$('emergency-email').disabled=!emailAvailable;$('emergency-z').checked=false;$('emergency-z').disabled=true;$('emergency-dialog').showModal();updateEmergencyControls();
  api('contacts').then(data=>{if(emergencyTarget===user&&$('emergency-dialog').open){renderContacts(data,false);updateEmergencyControls()}}).catch(()=>{if(emergencyTarget===user)$('emergency-rate').textContent='Email quota unavailable; checked on submit.'});
  try{let z=await getBridgeWithContactStatuses();if(emergencyTarget===user&&$('emergency-dialog').open){let ready=z.online&&z.contacts.some(c=>c.user===user&&c.ready);$('emergency-z').disabled=!ready;$('emergency-z').checked=ready&&method!=='email';updateEmergencyControls();if(method==='ztext'&&!ready)$('emergency-error').textContent='Z-Text contact unavailable.';if(method==='email'&&!emailAvailable)$('emergency-error').textContent='Verified email unavailable.';}}catch(e){}
}
$('emergency-preset').onchange=()=>{let preset=$('emergency-preset').value;$('emergency-message').readOnly=preset!=='custom';$('emergency-message').value=emergencyPresets[preset]||'';updateEmergencyControls();if(preset==='custom')$('emergency-message').focus()};
$('emergency-message').oninput=updateEmergencyControls;
$('emergency-email').onchange=updateEmergencyControls;$('emergency-z').onchange=updateEmergencyControls;
$('emergency-cancel').onclick=()=>$('emergency-dialog').close();
setInterval(updateEmergencyControls,1000);
$('emergency-form').onsubmit=async e=>{
  e.preventDefault();if(!emergencyTarget||emergencyBusy)return;updateEmergencyControls();
  if(e.currentTarget.querySelector('button[type=submit]').disabled)return;
  const email=$('emergency-email').checked,z=$('emergency-z').checked,target=emergencyTarget;
  if(!confirm((z?'Create a transparent payment invoice for ':'Authorize email notice to ')+display(target)+'?'))return;
  emergencyBusy=true;updateEmergencyControls();
  try{if(z){await api('bridge/invoice',{user:target,body:$('emergency-message').value,email});$('emergency-dialog').close();if($('contacts-dialog').open)$('contacts-dialog').close();await openBridge(target)}
  else{await api('emergency-notify',{user:target,preset:$('emergency-preset').value,message:$('emergency-message').value});$('emergency-dialog').close();$('contact-status').textContent='Emergency notice authorized and queued.';renderContacts(await api('contacts'),false)}}
  catch(e){if(e.data?.emailRate)rememberEmergencyRates({serverTime:e.data.serverTime,contacts:[{user:target,emailRate:e.data.emailRate}]});$('emergency-error').textContent=e.message}
  finally{emergencyBusy=false;updateEmergencyControls()}
};

let publishTarget=null;
function copyPublicLink(url){if(navigator.clipboard)navigator.clipboard.writeText(url).then(()=>{$('notice').textContent='Public link copied.';alert('Public link copied.')}).catch(()=>prompt('Copy public link:',url));else prompt('Copy public link:',url)}
function openPublish(q){publishTarget=q.id;$('publish-title').value='';$('publish-summary').value='';$('publish-error').textContent='';$('publish-dialog').showModal()}
$('publish-cancel').onclick=()=>$('publish-dialog').close();
$('publish-form').onsubmit=async e=>{e.preventDefault();if(!publishTarget||!confirm('Publish this title, summary, stream and amount to the public internet?'))return;let b=e.currentTarget.querySelector('button[type=submit]');b.disabled=true;try{let j=await api('request-publish',{id:publishTarget,title:$('publish-title').value,summary:$('publish-summary').value});$('publish-dialog').close();requestRender='';await refresh();copyPublicLink(location.origin+'/chat/approved?ref='+j.token)}catch(e){$('publish-error').textContent=e.message}finally{b.disabled=false}};

let bridgeState=null,bridgeSendBusy=false;
function updateBridgeCount(){
  const body=$('bridge-body').value,bytes=memoBytes(body),count=$('bridge-count');
  count.textContent=bytes+' / 280 UTF-8 bytes · 512-byte total memo';
  count.classList.toggle('limit-over',bytes>280);
  $('bridge-send').querySelector('button[type=submit]').disabled=bridgeSendBusy||!bridgeState?.online||!$('bridge-target').value||!body.trim()||bytes>280;
}
$('bridge-body').oninput=updateBridgeCount;
function copyBridge(value){if(navigator.clipboard)navigator.clipboard.writeText(value).then(()=>{$('bridge-status').textContent='Copied.'}).catch(()=>prompt('Copy:',value));else prompt('Copy:',value)}
function bridgeAmount(sats){return (sats/100000000).toFixed(8)}
// Keep history compact; the primary link opens the transaction and the separate
// toggle exposes all details. A new unpaid invoice is expanded for payment.
function bridgePaymentDetails(x,data){
  const box=make('div','bridge-payment-details');
  box.append(make('p','hint',new Date(x.created*1000).toLocaleString()+' · '+bridgeAmount(x.amount)+' BTCZ (fee '+bridgeAmount(x.fee)+')'));
  paymentTracking(box,x,data);
  if(bridgeInvoicePayable(x)){
    const a=make('input');a.readOnly=true;a.value=x.payment;
    box.append(a,action('Copy transparent address',()=>copyBridge(x.payment)),action('Copy exact amount',()=>copyBridge(bridgeAmount(x.amount))));
    const link=make('a','message-link','Open payment in wallet');link.href='bitcoinz:'+x.payment+'?amount='+bridgeAmount(x.amount);
    box.append(link,make('p','tracking-status tracking-wait','⚠ Use a native BTCZ wallet, not TipBot. Z-Text can send as little as 1 satoshi (0.00000001 BTCZ); pay the exact invoice total without rounding.'),make('p','hint','Pay once only. Partial or excess amounts may require manual review.'));
  }
  if(['confirming','partial'].includes(x.status))box.append(make('p','hint','Payment detected. Do not pay again.'));
  if(x.status==='expired'&&(x.received>0||x.payment_txids?.length))box.append(make('p','hint','Expired payment · Do not pay again. Contact the operator.'));
  if(x.email_state&&x.email_state!=='none')box.append(make('small','hint','Email: '+x.email_state));
  return box;
}
function bridgeInvoicePayable(x){
  return Boolean(x.payment&&x.status==='awaiting'&&(x.received==null||x.received===0)&&!x.payment_txids?.length);
}
function renderBridgePayments(host,data){
  const previous=new Map(Array.from(host.children).filter(e=>e.dataset.invoiceId).map(e=>[e.dataset.invoiceId,{expanded:e.dataset.expanded==='true',payable:e.dataset.payable==='true'}]));
  let rows=[];
  for(const x of data.invoices||[]){
    const item=make('div','bridge-payment-item');item.dataset.invoiceId=x.id;
    const head=make('div','bridge-payment-head'),row=compactPaymentRow(x,data);
    const toggle=make('button','subtle bridge-payment-toggle','⌄');toggle.type='button';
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
  if(!rows.length)rows.push(make('p','hint','No payments created.'));
  host.replaceChildren(...rows);
}
async function openBridge(target){if(!state)return;if(!$('bridge-dialog').open)$('bridge-dialog').showModal();await refreshBridge(true,target)}
async function refreshBridge(prefill=false,target){
 if(!$('bridge-dialog').open)return;
 try{
  let data=await getBridgeWithContactStatuses();bridgeState=data;
  $('bridge-status').textContent=data.online?'Wallet online · '+data.confirmations+' payment confirmations · '+(data.receiving?'mempool reception online':'mempool reception pending'):'Bridge offline · payments and sends are disabled until configured';
  if(prefill)$('bridge-destination').value=data.own?.destination||'';
  let inbox=$('bridge-inbox');inbox.replaceChildren();
  if(data.own?.inbox){
    let field=make('input');field.readOnly=true;field.value=data.own.inbox;
    inbox.append(make('h3','','Private reply inbox'),make('p','hint','Save this private address in Z-Text. Do not share it publicly.'),field,action('Copy inbox address',()=>copyBridge(field.value)));
    if(data.own.verified){
      inbox.append(make('p','contact-ready','✓ Inbox verified · No further setup code needed'),make('p','hint','Send plain messages directly to this inbox. The blockchain does not authenticate the sender of each note.'));
    }else{
      inbox.append(make('p','hint','Verify once: send the code by itself, or add an optional message on a new line. The code will not appear in General.'),action('Create verification code',async()=>{try{const result=await api('bridge/code',{});prompt('Send this code to your private inbox. A message on a new line is optional. Valid once for 24 hours.',result.prefix)}catch(e){$('bridge-status').textContent=e.message}}));
    }
  }
  else if(data.own)inbox.append(make('p','hint','Address status: '+data.own.status));
  let select=$('bridge-target'),previous=target||select.value;
  let available=data.contacts.filter(c=>c.ready&&c.user!==state.user);let key=JSON.stringify(available);
  if(select.dataset.key!==key){select.replaceChildren();for(let c of available){let o=make('option','',display(c.user));o.value=c.user;select.append(o)}select.dataset.key=key}
  if(available.some(c=>c.user===previous))select.value=previous;
  updateBridgeCount(); $('bridge-email').disabled=!!state.guests?.[select.value]; if($('bridge-email').disabled)$('bridge-email').checked=false;
  renderBridgePayments($('bridge-payments'),data);
  let incoming=$('bridge-incoming');incoming.replaceChildren();if(!data.inbound.length)incoming.append(make('p','hint','No notes waiting for review.'));
  for(let m of data.inbound){let box=make('div','bridge-card');box.append(make('p','',m.body),make('small','bridge-tx',m.txid),action('Approve in General',async()=>{if(confirm('Publish this note under your identity in General?'))await bridgeAction('inbound',{id:m.id,decision:'approve'})}),action('Dismiss',()=>bridgeAction('inbound',{id:m.id,decision:'dismiss'})));const explorer=txExplorerLink(m.txid,'View note transaction');if(explorer)box.append(explorer);incoming.append(box)}
 }catch(e){bridgeState=null;updateBridgeCount();$('bridge-status').textContent=e.message}
}
async function bridgeAction(path,data){try{await api('bridge/'+path,data);await refreshBridge(true)}catch(e){$('bridge-status').textContent=e.message}}
$('bridge-open').onclick=()=>openBridge();
$('bridge-close').onclick=()=>$('bridge-dialog').close();
$('bridge-contact').onsubmit=e=>{e.preventDefault();bridgeAction('contact',{destination:$('bridge-destination').value.trim()})};
$('bridge-rotate').onclick=()=>{if(confirm('Replace the private reply inbox? Old replies will no longer be imported.'))bridgeAction('contact',{destination:$('bridge-destination').value.trim(),rotate:true})};
$('bridge-target').onchange=()=>{ $('bridge-email').disabled=!!state.guests?.[$('bridge-target').value]; if($('bridge-email').disabled)$('bridge-email').checked=false; updateBridgeCount(); };
$('bridge-disable').onclick=()=>{if(confirm('Disable this inbox? New notes will not be imported.'))bridgeAction('contact',{destination:'',disable:true})};
$('bridge-send').onsubmit=async e=>{e.preventDefault();updateBridgeCount();if(e.currentTarget.querySelector('button[type=submit]').disabled)return;bridgeSendBusy=true;updateBridgeCount();try{await api('bridge/invoice',{user:$('bridge-target').value,body:$('bridge-body').value,email:$('bridge-email').checked});$('bridge-body').value='';await refreshBridge()}catch(e){$('bridge-status').textContent=e.message}finally{bridgeSendBusy=false;updateBridgeCount()}};
setInterval(()=>{if($('bridge-dialog').open)refreshBridge()},10000);

function mentionPeople(){
 if(!state)return [];
 let people=state.holders.filter(h=>h.id!==state.user&&(!isDM(room)||h.id===direct(room)?.peer)).map(h=>({name:display(h.id),token:/^[\w.-]+$/.test(h.id)?h.id:'K'+h.slot}));
 if(room==='general')for(const id of state.activeGuests||[])people.push({name:display(id),token:id});
 return people;
}
function startAlerts(){
 BTCZAlerts.start({user:state.user,api,host:$('alert-host'),display,onOpen:a=>{switchRoom(a.room);if(a.kind==='request')$('request-panel').open=true;if(a.message)setTimeout(()=>document.querySelector('[data-message-id="'+a.message+'"]')?.scrollIntoView({block:'center'}),650)}});
 BTCZAlerts.mentions($('message'),mentionPeople,$('mention-open'));
 BTCZAlerts.mentions($('edit-text'),mentionPeople);
}

// Mobile navigation, independent from chat/RPC state.
(()=>{
 const app=$('app'), main=app.querySelector('.main'), left=$('channel-drawer'), right=$('member-drawer');
 const channels=$('mobile-channels'), members=$('mobile-members'), backdrop=$('mobile-backdrop'), info=$('mobile-room-info');
 const mq=matchMedia('(max-width:850px)');
 const moving=['contacts','connection','contact-reminder','role-banner','dm-quota','pinned-panel'].map(id=>{
  const el=id==='connection'?$(id).closest('.live'):$(id);
  const home=document.createComment('desktop '+id);el.before(home);return {el,home};
 });
 let side='',opener=null,touch=null,nearBottom=true;
 const wrap=app.querySelector('.messages-wrap'), input=$('message');
 function openDrawer(next='',restore=true){
  if(!mq.matches)next='';
  if(side===next&&next)return;
  if(next){opener=next==='channels'?channels:members;closeMessageMenu();if(document.activeElement===input)input.blur()}
  const old=side;side=next;app.dataset.drawer=next;
  backdrop.hidden=!next;channels.setAttribute('aria-expanded',String(next==='channels'));members.setAttribute('aria-expanded',String(next==='members'));
  left.inert=mq.matches&&next!=='channels';right.inert=mq.matches&&next!=='members';main.inert=!!next;
  if(next)(next==='channels'?left:right).querySelector('[data-drawer-close]').focus({preventScroll:true});
  else if(old&&restore&&mq.matches&&!document.querySelector('dialog[open]'))opener?.focus({preventScroll:true});
 }
 function sizing(){
  if(!mq.matches){app.style.removeProperty('--mobile-chat-height');input.style.removeProperty('height');return}
  const v=window.visualViewport;
  if(v&&v.scale===1)app.style.setProperty('--mobile-chat-height',Math.floor(v.height)+'px');
  else app.style.removeProperty('--mobile-chat-height');
  input.style.height='36px';input.style.height=Math.min(112,Math.max(36,input.scrollHeight))+'px';
  if(nearBottom&&!wrap.hidden)requestAnimationFrame(()=>{if(nearBottom)wrap.scrollTop=wrap.scrollHeight});
 }
 function layout(){
  openDrawer('',false);
  for(const {el,home} of moving){if(mq.matches)info.append(el);else home.after(el)}
  sizing();
 }
 channels.addEventListener('click',()=>openDrawer(side==='channels'?'':'channels'));
 members.addEventListener('click',()=>openDrawer(side==='members'?'':'members'));
 backdrop.addEventListener('click',()=>openDrawer());
 app.querySelectorAll('[data-drawer-close]').forEach(b=>b.addEventListener('click',()=>openDrawer()));
 // Close after existing room/dialog handlers run; preserve their original behavior.
 app.addEventListener('click',e=>{if(side&&e.target.closest('#rooms .room,#rooms .new-request,#profile,#logout,#contacts,#contact-reminder-open'))openDrawer('',false)});
 document.addEventListener('keydown',e=>{if(e.key==='Escape'&&side&&!document.querySelector('dialog[open]')){e.preventDefault();openDrawer()}});
 // Edge gestures complement explicit buttons; vertical scrolling and text selection stay native.
 app.addEventListener('touchstart',e=>{if(!mq.matches||e.touches.length!==1||e.target.closest('input,textarea,select,button,a,dialog,.message-menu')){touch=null;return}const t=e.touches[0];touch={x:t.clientX,y:t.clientY,side}}, {passive:true});
 app.addEventListener('touchend',e=>{if(!touch||!e.changedTouches.length)return;const t=e.changedTouches[0],dx=t.clientX-touch.x,dy=t.clientY-touch.y,at=touch;touch=null;if(Math.abs(dx)<65||Math.abs(dx)<Math.abs(dy)*1.7)return;if(at.side==='channels'&&dx<0||at.side==='members'&&dx>0)openDrawer();else if(!at.side&&at.x<28&&dx>0)openDrawer('channels');else if(!at.side&&at.x>app.clientWidth-28&&dx<0)openDrawer('members')},{passive:true});
 app.addEventListener('touchcancel',()=>{touch=null},{passive:true});
 wrap.addEventListener('scroll',()=>{nearBottom=wrap.scrollHeight-wrap.clientHeight-wrap.scrollTop<90},{passive:true});
 input.addEventListener('input',sizing);input.addEventListener('chat-draft-change',sizing);input.addEventListener('focus',sizing);
 $('composer').addEventListener('submit',()=>setTimeout(sizing,350));
 window.visualViewport?.addEventListener('resize',sizing);
 window.addEventListener('resize',sizing);mq.addEventListener('change',layout);
 const unread=$('mobile-unread');function updateUnread(){const count=[...$('rooms').querySelectorAll('b')].filter(x=>!['unread-inbox','unread-spam','unread-trash'].includes(x.id)).reduce((n,b)=>n+(Number(b.textContent)||0),0);unread.textContent=count>99?'99+':String(count);unread.hidden=!count}
 new MutationObserver(updateUnread).observe($('rooms'),{subtree:true,childList:true,characterData:true});
 layout();updateUnread();
})();

// V360 operations toolbar: independent, read-only background status.
let opsTab='services',opsSequence=0,servicesBusy=false,searchSeq=0,searchParams=null,historySeq=0;
const statusNames={'online':'Online','checking':'Checking…','connecting':'Connecting…','stale':'Heartbeat stale','error':'Error','not-configured':'Not configured'};
function mailStatus(n){return n.replied?'Reply received':n.status==='sent'?'Accepted by SMTP':n.status==='pending'?(n.attempts?'Retry pending':'Queued'):n.status==='failed'?'Failed':n.status==='skipped'?'Skipped':n.status}
function opsTime(t){return t?new Date(t*1000).toLocaleString():'—'}
function opsRow(title,detail,tag,kind){let line=make('div','ops-row'),info=make('div','ops-info');info.append(make('strong','',title));if(detail)info.append(make('small','',detail));line.append(info);if(tag){let badge=make('span','ops-status',tag);badge.dataset.status=kind||'checking';line.append(badge)}return line}
function renderServices(data){let list=$('ops-list');list.replaceChildren();for(let s of data.services)list.append(opsRow(s.name,s.detail+' · '+opsTime(s.checked),statusNames[s.status]||s.status,s.status))}
async function fetchServices(){if(!state||$('app').hidden||servicesBusy||document.hidden)return;servicesBusy=true;try{let data=await api('services');let statuses=data.services.map(s=>s.status),status=statuses.every(s=>s==='online')?'online':statuses.some(s=>['error','stale'].includes(s))?'error':'checking';let b=$('service-open');b.querySelector('i').dataset.status=status;b.title='Service status · '+data.services.filter(s=>s.status==='online').length+'/'+statuses.length+' online';b.setAttribute('aria-label',b.title);if($('ops-dialog').open&&opsTab==='services')renderServices(data)}catch(e){$('service-open').querySelector('i').dataset.status='error';if($('ops-dialog').open&&opsTab==='services')$('ops-list').textContent=e.message}finally{servicesBusy=false}}
async function openOps(tab){opsTab=tab;let seq=++opsSequence;$('ops-dialog').querySelectorAll('[data-ops]').forEach(b=>b.setAttribute('aria-pressed',String(b.dataset.ops===tab)));$('ops-dialog').querySelector('h2').textContent=tab==='services'?'Service status':tab==='audit'?'Activity audit':'Email history';if(!$('ops-dialog').open)$('ops-dialog').showModal();let list=$('ops-list');list.textContent='Loading…';try{let data=await api(tab);if(seq!==opsSequence||!$('ops-dialog').open)return;if(tab==='services'){renderServices(data);return}list.replaceChildren();if(tab==='audit'){list.append(make('p','hint','Successful actions recorded by this chat version. Private actions are visible only to their owner or DM participants. Not a wallet audit.'));for(let e of data.events)list.append(opsRow(display(e.actor)+' · '+e.action,(e.room==='private'?'Private':roomTitle(e.room))+' · '+opsTime(e.created)));if(!data.events.length)list.append(make('p','hint','No recorded actions yet.'))}else{list.append(make('p','hint','Accepted means the SMTP relay accepted the message, not proof of final delivery. Reply received means a reply was imported.'));for(let n of data.items)list.append(opsRow(n.kind+' · '+display(n.sender)+' → '+display(n.recipient),opsTime(n.updated)+' · '+n.attempts+' attempt'+(n.attempts===1?'':'s'),mailStatus(n),n.replied||n.status==='sent'?'online':n.status==='failed'?'error':'checking'));if(!data.items.length)list.append(make('p','hint','No email history.'))}}catch(e){if(seq===opsSequence)list.textContent=e.message}}
$('service-open').onclick=()=>openOps('services');$('ops-close').onclick=()=>$('ops-dialog').close();$('ops-dialog').querySelectorAll('[data-ops]').forEach(b=>b.onclick=()=>openOps(b.dataset.ops));setInterval(fetchServices,15000);setTimeout(fetchServices,2000);
function searchOption(select,value,label){const o=make('option','',label);o.value=value;select.append(o)}
$('chat-search').onclick=()=>{if(!state)return;const r=$('search-room'),a=$('search-author');r.replaceChildren();a.replaceChildren();searchOption(r,'','All accessible conversations');for(let id of ['general','BP','ZF','MG',...(state.directMessages||[]).map(x=>x.room)])searchOption(r,id,roomTitle(id));searchOption(a,'','All members');for(let h of state.holders)searchOption(a,h.id,display(h.id));for(let u of Object.keys(state.guests||{}))searchOption(a,u,display(u));$('search-dialog').showModal();$('search-query').focus()};
$('search-close').onclick=()=>$('search-dialog').close();
async function runSearch(more=false){let seq=++searchSeq,list=$('search-results');if(!more){let q=$('search-query').value.trim(),r=$('search-room').value,a=$('search-author').value,start=$('search-start').value,end=$('search-end').value;searchParams=new URLSearchParams();if(q)searchParams.set('q',q);if(r)searchParams.set('room',r);if(a)searchParams.set('author',a);if(start)searchParams.set('start',String(Math.floor(new Date(start+'T00:00:00').getTime()/1000)));if(end){let date=new Date(end+'T00:00:00');date.setDate(date.getDate()+1);searchParams.set('end',String(Math.floor(date.getTime()/1000)))}if(!q&&!a&&!start&&!end){list.textContent='Enter words, a member or a date.';$('search-more').hidden=true;return}list.textContent='Searching…'}else if(!searchParams)return;$('search-more').hidden=true;try{let data=await api('search?'+searchParams);if(seq!==searchSeq||!$('search-dialog').open)return;if(!more)list.replaceChildren();if(!data.messages.length&&!more)list.textContent='No matching messages.';for(let m of data.messages){let b=action('',()=>{$('search-dialog').close();openHistory(m.room,m.id)});b.className='search-result';b.append(make('strong','',display(m.user)+' · '+roomTitle(m.room)),make('small','',opsTime(m.created)),make('span','',m.body.length>280?m.body.slice(0,280)+'…':m.body||'Attachment'));list.append(b)}if(data.more){searchParams.set('before',String(data.messages.at(-1).id));$('search-more').hidden=false}}catch(e){if(seq===searchSeq)list.textContent=e.message}}
$('search-form').onsubmit=e=>{e.preventDefault();runSearch()};$('search-more').onclick=()=>runSearch(true);
function updateHistoryControls(){let unread=state?.firstUnread?.[room],count=state?.unread?.[room]||0;let b=$('unread-jump');b.hidden=!unread||requestOnly(room)||historyMode;b.textContent=count+' unread · Jump ↑';$('history-latest').hidden=!historyMode;$('history-next').hidden=!historyMode||rows.length<100;$('history-controls').hidden=requestOnly(room)||(!historyMode&&!unread)}
async function openHistory(target,id){if(!id)return;if(room!==target)switchRoom(target);let seq=++historySeq;historyMode=true;updateHistoryControls();try{let j=await api('messages?room='+encodeURIComponent(target)+'&after='+Math.max(0,id-1));if(room!==target||seq!==historySeq||!historyMode)return;if(!j.messages.length){$('notice').textContent='No newer messages in this conversation.';return}rows=j.messages;pinned=j.pinned||[];receiptCounts=j.receiptCounts||{};lastRender='';$('older').hidden=true;render();document.querySelector('.messages-wrap').scrollTop=0;document.querySelector('[data-message-id="'+id+'"]')?.scrollIntoView({block:'start'});updateHistoryControls();syncReceipts()}catch(e){if(seq===historySeq){historyMode=false;updateHistoryControls();$('notice').textContent=e.message;refresh()}}}
$('unread-jump').onclick=()=>{let id=state?.firstUnread?.[room];if(!id)return;let el=document.querySelector('[data-message-id="'+id+'"]');if(el)el.scrollIntoView({block:'start'});else openHistory(room,id)};
$('history-next').onclick=()=>{if(rows.length)openHistory(room,rows.at(-1).id+1)};
$('history-latest').onclick=()=>{historySeq++;historyMode=false;rows=[];lastRender='';updateHistoryControls();refresh()};

// V364: one private pair, two transaction routes. No wallet key is sent to the web server.
let dmZRoom=null,dmZState=null,dmZBusy=false,dmZSequence=0,dmZRefreshBusy=false;
const dmZDialog=$('dm-z-dialog');
function dmZCopy(value){if(navigator.clipboard)navigator.clipboard.writeText(value).then(()=>$('dm-z-status').textContent='Copied.').catch(()=>prompt('Copy:',value));else prompt('Copy:',value)}
function dmZAction(label,fn){const b=make('button','subtle',label);b.type='button';b.onclick=fn;return b}
function dmZField(box,label,value){
  const field=make('textarea','dm-z-value');field.rows=2;field.readOnly=true;field.value=value;field.setAttribute('aria-label',label);
  box.append(make('p','hint',label),field,dmZAction('Copy '+label.toLowerCase(),()=>dmZCopy(value)));
}
function dmZCount(){
  const direct=$('dm-z-mode').value==='payment',ret=$('dm-z-return').checked,ref=$('dm-z-ref').checked;
  $('dm-z-ref-row').hidden=!direct||ret;
  const bytes=new TextEncoder().encode($('dm-z-body').value.trim()).length,limit=ret?(dmZState?.returnLimit||336):(!direct||ref)?(dmZState?.limit||471):512;
  $('dm-z-count').textContent=bytes+' / '+limit+' UTF-8 bytes · 512-byte memo';
  $('dm-z-count').classList.toggle('limit-over',bytes>limit);
  const a=dmZState?.amount,f=dmZState?.fee;
  $('dm-z-cost').textContent=Number.isInteger(a)&&Number.isInteger(f)?(direct?bridgeAmount(a)+' BTCZ minimum + wallet network fee (normally '+bridgeAmount(f)+' BTCZ)':bridgeAmount(a+f)+' BTCZ exact invoice + your wallet network fee'):'';
  $('dm-z-submit').disabled=dmZBusy||!dmZState?.online||!dmZState?.destination||!dmZState?.own||!bytes||bytes>limit;
  $('dm-z-reply').disabled=dmZBusy||!dmZState?.online||!dmZState?.destination;
  $('dm-z-copy-address').disabled=!dmZState?.destination;
}
function dmZRender(){
  const d=dmZState;
  $('dm-z-create').hidden=!!d.created;
  $('dm-z-create').disabled=dmZBusy;
  $('dm-z-controls').hidden=!d.created;
  $('dm-z-status').textContent=!d.created?'The first use creates two dedicated shielded inboxes.':!d.own||!d.destination?'Preparing permanent inboxes…':!d.online?'Z-Text temporarily offline.':'Private inboxes ready.';
  const out=$('dm-z-history');out.replaceChildren();
  for(const p of d.payments||[]){
    const line=make('div','dm-z-history-line');
    line.append(make('span','',new Date(p.created*1000).toLocaleString()+' · Transparent · '+p.status));
    if(p.payment&&['awaiting','partial','confirming'].includes(p.status)){
      line.append(make('span','hint',bridgeAmount(p.received)+' / '+bridgeAmount(p.amount)+' BTCZ'),dmZAction('Payment details',()=>dmZTransparent(p)));
    }
    if(p.status==='manual-review')line.append(make('span','hint','Operator review required · Do not pay again.'));
    out.append(line);
  }
  for(const r of d.history||[]){
    const line=make('div','dm-z-history-line');
    const chain=r.chain_state==='confirmed'?r.confirmations+' conf.':r.chain_state==='mempool'?'Mempool':r.chain_state==='unknown'?'Confirmation unknown':'Not currently seen';
    const delivery=({imported:'In chat',approved:'Import pending',dismissed:'Not imported', 'no-text-memo':'No text memo','missing-output-index':'Output index unavailable','amount-unavailable':'Amount unavailable','memo-not-imported':'Memo not imported'})[r.delivery_status]||'Import status unknown';
    const stale=r.updated&&Date.now()/1000-r.updated>60;
    line.append(make('span','',r.direction==='incoming'?'Your inbox':'Peer inbox'),make('span','hint',new Date(r.created*1000).toLocaleString()),make('span',r.chain_state==='confirmed'&&!stale?'approve':'hint',chain+(stale?' · last known':'')),make('span','hint',Number.isInteger(r.amount)?bridgeAmount(r.amount)+' BTCZ · '+delivery:delivery));
    const link=txExplorerLink(r.txid,'TX');if(link)line.append(link);out.append(line);
  }
  if(!(d.history||[]).length&&!(d.payments||[]).length)out.append(make('p','hint','No wallet transaction detected yet. Do not pay again if your wallet already sent it.'));
  for(const q of d.scans||[]){
    const label=q.direction==='incoming'?'Your inbox':'Peer inbox';
    const scan=q.checked?new Date(q.checked*1000).toLocaleTimeString():'pending';
    out.append(make('div','hint',label+' · Wallet scan '+scan+' · '+(q.result==='ok'?q.n+' wallet outputs':q.result==='error'?'RPC scan failed':'Waiting for bridge')+(q.checked&&Date.now()/1000-q.checked>60?' · stale':'')));
  }
  const returns=$('dm-z-returns');returns.replaceChildren();
  for(const r of d.returns||[]){
    const row=make('div','dm-z-history-line');row.append(make('span','hint','Private return reference · '+new Date(r.created*1000).toLocaleString()),dmZAction('Reply from wallet',()=>dmZDirect({address:r.address,amount:r.amount,memo:r.prefix},true)));returns.append(row);
  }
  dmZCount();
}
async function dmZRefresh(){
  if(!dmZDialog.open||dmZRefreshBusy)return;
  const seq=dmZSequence,r=dmZRoom;dmZRefreshBusy=true;
  try{const data=await api('dm-ztext?room='+encodeURIComponent(r));if(seq===dmZSequence&&dmZDialog.open){dmZState=data;dmZRender()}}
  catch(e){if(seq===dmZSequence&&dmZDialog.open){dmZState=null;$('dm-z-status').textContent=e.message;$('dm-z-controls').hidden=true;$('dm-z-create').hidden=true}}
  finally{dmZRefreshBusy=false}
}
function dmZTransparent(p){
  const box=$('dm-z-payment');box.replaceChildren(make('h3','','Transparent payment'));
  if(!p?.payment){box.append(make('p','hint','Preparing invoice. Open Payment details below when ready.'));return}
  dmZField(box,'Payment address',p.payment);
  dmZField(box,'Exact amount',bridgeAmount(p.amount));
  box.append(make('p','tracking-status tracking-wait','⚠ Use a native BTCZ wallet, not TipBot. Z-Text can send as little as 1 satoshi (0.00000001 BTCZ); pay the exact invoice total without rounding.'));
  box.append(make('p','hint','Pay once. The bridge sends the shielded memo after '+p.required+' payment confirmations. Do not pay again if a transaction is already pending.'));
}
function dmZDirect(p,reply){
  const box=$('dm-z-payment');box.replaceChildren(make('h3','',reply?'Private reply reference':'Shielded direct payment'));
  dmZField(box,'Recipient shielded address',p.address);
  dmZField(box,'Minimum output amount',bridgeAmount(p.amount));
  dmZField(box,reply?'Memo prefix':'Complete memo',p.memo);
  box.append(make('p','hint',reply?'In your Z-Text wallet, put your own reply after the prefix on a new line. One use, expires in 7 days.':p.plain?'Send once with this simple memo. It will appear in the private conversation, marked as an external message. The network fee is separate.':'Send once with this exact memo from your own shielded wallet. One use, expires in 7 days. The network fee is paid separately by your wallet.'));
  if(!reply){
    const src=make('input','dm-z-value');src.placeholder='Your own zs spending address (optional CLI)';src.setAttribute('aria-label','Your own shielded spending address');
    const cmd=make('textarea','dm-z-value');cmd.readOnly=true;cmd.rows=3;cmd.setAttribute('aria-label','z_sendmany command');
    const memoHex=Array.from(new TextEncoder().encode(p.memo),b=>b.toString(16).padStart(2,'0')).join('');
    const update=()=>{cmd.value=/^zs1[023456789acdefghjklmnpqrstuvwxyz]{75}$/.test(src.value.trim())?'bitcoinz-cli z_sendmany '+src.value.trim()+" '[{\"address\":\""+p.address+"\",\"amount\":"+bridgeAmount(p.amount)+",\"memo\":\""+memoHex+"\"}]' 1 "+bridgeAmount(p.fee):'';};
    src.oninput=update;
    box.append(src,cmd,dmZAction('Copy z_sendmany command',()=>{if(cmd.value)dmZCopy(cmd.value)}));
  }
}
async function dmZMutate(action){
  if(dmZBusy||!dmZDialog.open)return;
  const seq=dmZSequence,r=dmZRoom;dmZBusy=true;dmZCount();
  try{
    const result=await api('dm-ztext/'+action,{room:r,body:$('dm-z-body').value,includeReturn:$('dm-z-return').checked,includeReference:$('dm-z-ref').checked});
    if(seq!==dmZSequence||!dmZDialog.open)return;
    if(action==='payment'||action==='reply')dmZDirect(result,action==='reply');
    if(action==='transparent')dmZTransparent(null);
    await dmZRefresh();
  }catch(e){if(seq===dmZSequence&&dmZDialog.open)$('dm-z-status').textContent=e.message}
  finally{dmZBusy=false;dmZCount()}
}
$('dm-z-open').onclick=()=>{
  if(!isDM(room)||!holder(state?.user))return;
  dmZRoom=room;dmZSequence++;dmZState=null;$('dm-z-title').textContent='Private Z-Text · '+display(direct(room)?.peer);
  $('dm-z-create').hidden=true;$('dm-z-controls').hidden=true;$('dm-z-payment').replaceChildren();$('dm-z-body').value='';$('dm-z-return').checked=false;$('dm-z-ref').checked=false;$('dm-z-mode').value='payment';$('dm-z-status').textContent='Loading…';dmZDialog.showModal();dmZRefresh();
};
$('dm-z-create').onclick=()=>dmZMutate('create');
$('dm-z-close').onclick=()=>dmZDialog.close();
dmZDialog.addEventListener('close',()=>{dmZSequence++;dmZRoom=null;dmZState=null;$('dm-z-payment').replaceChildren();$('dm-z-body').value=''});
$('dm-z-body').oninput=dmZCount;
$('dm-z-return').onchange=dmZCount;
$('dm-z-ref').onchange=dmZCount;
$('dm-z-copy-address').onclick=()=>{if(dmZState?.destination)dmZCopy(dmZState.destination)};
$('dm-z-mode').onchange=dmZCount;
$('dm-z-reply').onclick=()=>dmZMutate('reply');
$('dm-z-form').onsubmit=e=>{e.preventDefault();if(!$('dm-z-submit').disabled)dmZMutate($('dm-z-mode').value)};
setInterval(dmZRefresh,5000);
