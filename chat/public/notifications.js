'use strict';
window.BTCZAlerts=(()=>{
 const e=(tag,txt,cls)=>{const n=document.createElement(tag);if(txt!==undefined)n.textContent=txt;if(cls)n.className=cls;return n};
 const read=(k)=>{try{return localStorage.getItem(k)}catch(_){return null}};
 const write=(k,v)=>{try{localStorage.setItem(k,v)}catch(_){}};
 function start({user,api,host,display,onOpen}){
  if(!host||host.dataset.initialized)return;host.dataset.initialized='1';
  const prefix='btcz-alerts-v346:'+user+':', muteKey=prefix+'mute', cursorKey=prefix+'cursor';
  let cursor=read(cursorKey),muted=read(muteKey)==='1',audio=null,busy=false,unread=0,events=[],blink=null,phase=false;
  let previousTitle=document.title, lastSound=0;
  const button=e('button','🔔 Alerts','subtle alert-toggle');button.type='button';
  const panel=e('dialog',undefined,'profile-dialog alerts-dialog'),head=e('h2','Notifications'),mute=e('button',undefined,'subtle'),status=e('p',undefined,'hint'),list=e('div',undefined,'alert-list'),close=e('button','Close','subtle');
  mute.type=close.type='button';host.append(button);document.body.append(panel);panel.append(head,mute,status,list,close);
  function update(){button.textContent=(muted?'🔕':'🔔')+' Alerts'+(unread?' ('+unread+')':'');button.classList.toggle('alert-unread',unread>0);mute.textContent=muted?'Unmute all sounds':'Mute all sounds';mute.setAttribute('aria-pressed',String(muted));status.textContent=muted?'All sounds muted. Visual alerts remain active.':audio?.state==='running'?'Sounds enabled · mentions and request events.':'Click or tap the chat once to enable browser audio.'}
  async function unlock(){if(muted)return;try{const C=window.AudioContext||window.webkitAudioContext;if(!C)return;audio ||= new C();if(audio.state!=='running')await audio.resume();update()}catch(_){}}
  document.addEventListener('pointerdown',unlock,{passive:true});document.addEventListener('keydown',unlock);
  function sound(urgent){if(muted||!audio||audio.state!=='running'||Date.now()-lastSound<1200)return;lastSound=Date.now();try{const t=audio.currentTime;for(let i=0;i<(urgent?2:1);i++){const o=audio.createOscillator(),g=audio.createGain(),start=t+i*.16;o.type='sine';o.frequency.value=i?840:620;g.gain.setValueAtTime(.0001,start);g.gain.exponentialRampToValueAtTime(.10,start+.025);g.gain.exponentialRampToValueAtTime(.0001,start+.12);o.connect(g);g.connect(audio.destination);o.start(start);o.stop(start+.13)}}catch(_){}}
  function stopFlash(){if(blink!==null)clearInterval(blink);blink=null;document.title=previousTitle;phase=false}
  function flash(){if(!unread||!document.hidden&&document.hasFocus())return;document.title='🔔 ('+unread+') BTCZ Chat';if(blink===null)blink=setInterval(()=>{phase=!phase;document.title=phase?'🔔 ('+unread+') BTCZ Chat':previousTitle},850)}
  function show(){list.replaceChildren();if(!events.length)list.append(e('p','No alerts in this session.','hint'));for(const a of events){const b=e('button',undefined,'alert-entry');b.type='button';b.append(e('strong',a.kind==='mention'?'@ Mention · '+display(a.actor)+(a.chainAuth==='inbox-associated'?' · Z-Text unverified':a.chainAuth?' · Z-Text':''):a.detail),e('small',(a.title?a.title+' · ':'')+(a.room||'')+' · '+new Date(a.created*1000).toLocaleString(),'hint'));b.onclick=()=>{panel.close();onOpen(a)};list.append(b)}}
  function acknowledge(){unread=0;stopFlash();update()}
  button.onclick=()=>{acknowledge();show();panel.showModal()};close.onclick=()=>panel.close();
  mute.onclick=async()=>{muted=!muted;write(muteKey,muted?'1':'0');if(!muted)await unlock();update()};
  window.addEventListener('focus',stopFlash);document.addEventListener('visibilitychange',()=>{if(!document.hidden)stopFlash();else flash()});
  window.addEventListener('storage',ev=>{if(ev.key===muteKey){muted=ev.newValue==='1';update()}});
  async function poll(){if(busy)return;busy=true;try{
    const shared=read(cursorKey);if(shared!==null&&(cursor===null||Number(shared)>Number(cursor)))cursor=shared;
    const result=await api('notifications'+(cursor===null?'':'?after='+encodeURIComponent(cursor)));
    cursor=String(result.cursor);write(cursorKey,cursor);
    if(result.events?.length){const newEvents=result.events;events=[...newEvents.slice().reverse(),...events].slice(0,100);unread+=newEvents.length;update();if(panel.open)show();sound(newEvents.some(x=>x.kind==='mention'));flash()}
  }catch(_){}finally{busy=false}}
  update();poll();setInterval(poll,2000);return{poll};
 }
 function mentions(input,candidates,button=null){
  if(!input)return;
  const list=e('div',undefined,'mention-list');list.hidden=true;input.parentNode.insertBefore(list,input);
  let selection=0,match=null,choices=[];
  function hide(){list.hidden=true;match=null;choices=[]}
  function render(){
   const end=input.selectionStart;if(end===null)return hide();
   const before=input.value.slice(0,end),r=before.match(/(?:^|[^\w.@/+-])@([\w.-]*)$/u);
   if(!r)return hide();match={start:end-r[1].length-1,end};
   const q=r[1].toLowerCase();choices=candidates().filter(x=>x.token.toLowerCase().includes(q)||x.name.toLowerCase().includes(q)).slice(0,8);selection=0;
   list.replaceChildren();list.hidden=!choices.length;
   choices.forEach((x,i)=>{const b=e('button',x.name+'  @'+x.token,'mention-choice');b.type='button';b.dataset.index=i;b.onpointerdown=ev=>ev.preventDefault();b.onclick=()=>choose(i);list.append(b)});mark()
  }
  function mark(){[...list.children].forEach((x,i)=>x.classList.toggle('selected',i===selection))}
  function choose(i){if(!match||!choices[i])return;input.setRangeText('@'+choices[i].token+' ',match.start,match.end,'end');input.focus();input.dispatchEvent(new Event('input',{bubbles:true}));hide()}
  input.addEventListener('input',render);input.addEventListener('click',render);
  input.addEventListener('blur',()=>setTimeout(hide,180));
  input.addEventListener('keydown',ev=>{if(list.hidden||!choices.length)return;if(ev.key==='Escape'){hide();ev.preventDefault();ev.stopImmediatePropagation()}else if(ev.key==='ArrowDown'||ev.key==='ArrowUp'){selection=(selection+(ev.key==='ArrowDown'?1:-1)+choices.length)%choices.length;mark();ev.preventDefault();ev.stopImmediatePropagation()}else if(ev.key==='Enter'||ev.key==='Tab'){choose(selection);ev.preventDefault();ev.stopImmediatePropagation()}},true)
  if(button)button.onclick=()=>{input.focus();const start=input.selectionStart??input.value.length;const spacer=start>0&&!/\s/.test(input.value[start-1])?' ':'';input.setRangeText(spacer+'@',start,input.selectionEnd??start,'end');render()};
 }
 return {start,mentions};
})();
