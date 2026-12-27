'use strict';
// Only numerical health values and configured port numbers; never RPC hosts,
// credentials, internal IPs, raw controller diagnostics or Docker metadata.
const int=v=>Number.isSafeInteger(v)&&v>=0?v:null;
const port=v=>/^[0-9]{1,5}$/.test(String(v??''))&&Number(v)>0&&Number(v)<=65535?Number(v):null;
function chain(v,template=false){
  if(!v||typeof v!=='object')return {state:'unavailable',blocks:null,headers:null,percent:null};
  const blocks=int(v.blocks),headers=int(v.headers);
  const rpc=template?v.rpcOk===true:blocks!==null;
  const percent=rpc&&headers>0&&blocks!==null?Math.min(100,Math.floor(blocks/headers*10000)/100):null;
  const synced=rpc&&headers>0&&blocks>=headers&&v.initialBlockDownload!==true&&v.initialblockdownload!==true;
  const state=template&&v.status==='unavailable'?'unavailable':template&&!v.running?'stopped':!rpc?(template?'rpc_wait':'unavailable'):synced?'ready':'syncing';
  return {state,blocks:rpc?blocks:null,headers:rpc?headers:null,percent};
}
function projectInfrastructure({template,reference,templatePort,referencePort,wireguardPort}){
  return {template:{...chain(template,true),port:port(template?.rpcPort)||port(templatePort)},reference:{...chain(reference),port:port(referencePort)},
    wireguardPort:port(wireguardPort),checkedAt:new Date().toISOString()};
}
function createInfrastructureCache(probe,{ttl=15000,clock=Date.now}={}){
  let cache=null,at=0,pending=null;
  return async()=>{
    if(cache&&clock()-at<ttl)return cache;
    if(pending)return pending;
    pending=Promise.resolve().then(probe).then(value=>{cache=value;at=clock();return value;}).finally(()=>{pending=null;});
    return pending;
  };
}
module.exports={projectInfrastructure,createInfrastructureCache};
