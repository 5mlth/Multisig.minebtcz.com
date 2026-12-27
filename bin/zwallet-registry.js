// Public recovery commitments only. Never accept or store share tokens or spending keys.
const fs=require('fs'), path=require('path'), crypto=require('crypto');
const SID=/^rescue-[0-9]+-[a-f0-9]{8}$/, HEX=/^[a-f0-9]{64}$/;
const slots=['k1','k2','k3'];
function schema(b,stream,t3){
  if(!b||typeof b!=='object'||Array.isArray(b)||Object.keys(b).sort().join(',')!=='commitments,destination,height,planDigest,planHash,session,stream,threshold,version,zAddress') throw Error('invalid public Z wallet record');
  if(!['BP','ZF','MG'].includes(stream)||b.stream!==stream||b.destination!==t3||!/^t3[A-Za-z0-9]+$/.test(t3)||b.version!==306||b.threshold!==3||typeof b.session!=='string'||typeof b.planHash!=='string'||typeof b.planDigest!=='string'||!SID.test(b.session)||!HEX.test(b.planHash)||!HEX.test(b.planDigest)||!Number.isSafeInteger(b.height)||b.height<0||typeof b.zAddress!=='string'||!/^z[A-Za-z0-9]{20,200}$/.test(b.zAddress)) throw Error('invalid public Z wallet binding');
  if(!b.commitments||typeof b.commitments!=='object'||Array.isArray(b.commitments)||Object.keys(b.commitments).sort().join(',')!==slots.join(',')||slots.some(k=>typeof b.commitments[k]!=='string'||!HEX.test(b.commitments[k]))) throw Error('invalid public Z wallet commitments');
  return {session:b.session,planHash:b.planHash,planDigest:b.planDigest,destination:b.destination,version:306,threshold:3,height:b.height,zAddress:b.zAddress,stream:b.stream,commitments:Object.fromEntries(slots.map(k=>[k,b.commitments[k]]))};
}
function readRecord(root,stream,t3){
  if(!['BP','ZF','MG'].includes(stream)) throw Error('unsupported stream');
  const f=path.join(root,'zwallets',stream+'.json');
  if(!fs.existsSync(f)) return null;
  return schema(JSON.parse(fs.readFileSync(f,'utf8')),stream,t3);
}
// A supplied offline manifest is a candidate, not a verified wallet. The
// authenticated rescue host must independently prove all three shares first.
function chooseBackup(root,stream,t3,mode,manifest){
  const prior=readRecord(root,stream,t3);
  const fail=(code)=>{const e=Error(code);e.code=code;throw e;};
  let supplied=null;
  if(manifest!==undefined){
    if(!['reuse','verify','return'].includes(mode)) fail('ZWALLET_MANIFEST_NOT_ALLOWED');
    try{supplied=schema(manifest,stream,t3);}catch{fail('ZWALLET_MANIFEST_INVALID');}
    if(prior&&JSON.stringify(prior)!==JSON.stringify(supplied)) fail('ZWALLET_MANIFEST_MISMATCH');
  }
  if(mode==='new'&&prior) fail('ZWALLET_ALREADY_REGISTERED');
  const backup=supplied||prior;
  if(['verify','return'].includes(mode)&&!backup) fail('ZWALLET_PUBLIC_BACKUP_REQUIRED');
  return backup;
}
function register(root,sid){
  if(!SID.test(sid)) throw Error('invalid session');
  const dir=path.join(root,'sessions',sid), f=path.join(dir,'zwallet-public.json');
  if(!fs.existsSync(f)) return null;
  const raw=fs.readFileSync(path.join(dir,'plan.json')),plan=JSON.parse(raw);
  const r=JSON.parse(fs.readFileSync(f,'utf8'));
  if(!r||Object.keys(r).sort().join(',')!=='backup,sessionId'||r.sessionId!==sid||plan.sessionId!==sid||plan.rescueMode!=='coinbase_production') throw Error('public record session mismatch');
  const b=schema(r.backup,plan.stream,plan.t3Source);
  const previous=readRecord(root,plan.stream,plan.t3Source);
  if(plan.zwalletBackup){
    if(JSON.stringify(schema(plan.zwalletBackup,plan.stream,plan.t3Source))!==JSON.stringify(b)||(previous&&JSON.stringify(previous)!==JSON.stringify(b))) throw Error('reuse public record mismatch');
  } else {
    if(b.session!==sid||b.planHash!==plan.planHash||b.planDigest!==crypto.createHash('sha256').update(raw).digest('hex')) throw Error('new public record mismatch');
    if(previous&&JSON.stringify(previous)!==JSON.stringify(b)) throw Error('Z wallet replacement refused');
  }
  if(!previous){
    const dest=path.join(root,'zwallets');fs.mkdirSync(dest,{recursive:true,mode:0o700});
    const tmp=path.join(dest,'.'+plan.stream+'-'+sid+'.tmp');
    const fd=fs.openSync(tmp,'wx',0o600); try{fs.writeFileSync(fd,JSON.stringify(b));fs.fsyncSync(fd);}finally{fs.closeSync(fd);}
    try{fs.linkSync(tmp,path.join(dest,plan.stream+'.json'));const d=fs.openSync(dest,'r');try{fs.fsyncSync(d);}finally{fs.closeSync(d);}}finally{fs.unlinkSync(tmp);}
  }
  return b;
}
module.exports={schema,readRecord,chooseBackup,register};
