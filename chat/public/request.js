'use strict';
const form=document.getElementById('request-form');
const result=document.getElementById('request-result');
const submit=form.querySelector('[type="submit"]');
const description=form.elements.description;
const count=document.getElementById('description-count');
const copy=document.getElementById('copy-reference');
let reference='', captchaToken='', captchaCount=0, captchaExpires=0, captchaLoading=false, sending=false;
const captchaImage=document.getElementById('captcha-image');
const captchaAnswer=document.getElementById('captcha-answer');
const captchaRefresh=document.getElementById('captcha-refresh');
const captchaStatus=document.getElementById('captcha-status');
function captchaReady(){return !!captchaToken && Date.now()<captchaExpires && !captchaLoading}
function updateSubmit(){submit.disabled=sending||!captchaReady()||captchaAnswer.value.trim().length!==captchaCount}
captchaAnswer.addEventListener('input',()=>{captchaAnswer.value=captchaAnswer.value.toUpperCase().replace(/[^A-Z0-9]/g,'');updateSubmit()});
async function loadCaptcha(){
  if(captchaLoading||sending)return;
  captchaLoading=true;captchaRefresh.disabled=true;captchaToken='';captchaAnswer.disabled=true;captchaAnswer.value='';captchaImage.hidden=true;captchaStatus.textContent='Preparing a new challenge…';updateSubmit();
  try{
    const r=await fetch('/chat/api/request-challenge',{method:'POST',headers:{'Content-Type':'application/json'},body:'{}',cache:'no-store'});
    const j=await r.json();if(!r.ok)throw Error(j.error||'Verification unavailable');
    if(!/^[a-f0-9]{48}$/.test(j.token)||!Number.isInteger(j.count)||j.count<5||j.count>7||!j.image.startsWith('data:image/png;base64,'))throw Error('Invalid challenge');
    captchaToken=j.token;captchaCount=j.count;captchaExpires=Date.now()+j.expiresIn*1000;
    captchaImage.src=j.image;captchaImage.hidden=false;captchaAnswer.disabled=false;captchaAnswer.maxLength=j.count;captchaAnswer.minLength=j.count;
    captchaStatus.textContent='Enter '+j.count+' diamond-marked characters. Expires in 5 minutes.';
  }catch(e){captchaStatus.textContent=e.message;}
  finally{captchaLoading=false;captchaRefresh.disabled=false;updateSubmit()}
}
captchaRefresh.addEventListener('click',loadCaptcha);
setInterval(()=>{if(captchaToken&&Date.now()>=captchaExpires){captchaToken='';captchaAnswer.disabled=true;captchaStatus.textContent='Challenge expired. Select New challenge.';updateSubmit()}},1000);
loadCaptcha();
function updateCount(){count.textContent=description.value.length+' / 4000'}
description.addEventListener('input',updateCount);
updateCount();
copy.addEventListener('click',async()=>{
  try{await navigator.clipboard.writeText(reference);copy.textContent='Reference copied';}
  catch{copy.textContent='Copy the reference from the confirmation above';}
});
form.onsubmit=async e=>{
  e.preventDefault();
  if(sending||!captchaReady()||captchaAnswer.value.trim().length!==captchaCount)return;
  sending=true;captchaRefresh.disabled=true;updateSubmit();
  copy.hidden=true;
  result.dataset.state='pending';
  result.textContent='Submitting…';
  try{
    const data=Object.fromEntries(new FormData(form));
    data.captcha_token=captchaToken;captchaToken='';
    const r=await fetch('/chat/api/request-submit',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(data)});
    const j=await r.json();
    if(!r.ok)throw Error(j.error||'Unable to submit');
    reference=String(j.reference||'');
    form.reset();
    updateCount();
    result.dataset.state='success';
    result.textContent='Request received. Reference: '+reference+'. Keep this reference for follow-up. Your proposal is pending review.';
    copy.textContent='Copy request reference';
    copy.hidden=!reference;
  }catch(e){
    result.dataset.state='error';
    result.textContent=e.message;
  }finally{sending=false;captchaRefresh.disabled=false;await loadCaptcha();updateSubmit()}
};
