import {target,check,stream} from "./model.js";

const database=new Promise((resolve,reject)=>{
  const req=indexedDB.open("model",1);
  req.onupgradeneeded=()=>req.result.createObjectStore("config");
  req.onsuccess=()=>resolve(req.result);
  req.onerror=()=>reject(Error());
});
export async function vault(value){
  const db=await database;
  return new Promise((resolve,reject)=>{
    const tx=db.transaction("config",value===undefined?"readonly":"readwrite");
    const store=tx.objectStore("config");
    const req=value===undefined?store.get(1):value?store.put(value,1):store.delete(1);
    tx.oncomplete=()=>resolve(req.result);
    tx.onabort=()=>reject(Error());
  });
}
export async function prepare({url,model,secret}){
  const {base}=target(url);
  check(model&&model.length<=200,"请填写模型名称");
  if(!secret){
    const old=await vault();
    check(old?.base===base,"请为此地址填写新的 API Key");
    return {...old,model};
  }
  check(/^[!-~]{1,4096}$/.test(secret),"密钥格式无效");
  const key=await crypto.subtle.generateKey({name:"AES-GCM",length:256},false,["encrypt","decrypt"]);
  const iv=crypto.getRandomValues(new Uint8Array(12));
  const encrypted=await crypto.subtle.encrypt({name:"AES-GCM",iv},key,new TextEncoder().encode(secret));
  return {base,model,key,iv,encrypted};
}
export async function call(config,payload,signal,emit,start){
  const {key,iv,encrypted,model,base}=config;
  check(await chrome.permissions.contains({origins:[target(base).pattern]}),"缺少模型站点权限，请重新保存设置");
  const secret=new TextDecoder().decode(await crypto.subtle.decrypt({name:"AES-GCM",iv},key,encrypted));
  if(start)await start();
  signal.throwIfAborted();
  const response=await fetch(base+"/chat/completions",{
    method:"POST",redirect:"error",credentials:"omit",referrerPolicy:"no-referrer",cache:"no-store",signal,
    headers:{"Content-Type":"application/json",Authorization:"Bearer "+secret},
    body:JSON.stringify({...payload,model,stream:true,max_tokens:start?4096:8})
  });
  await stream(response,emit);
}
