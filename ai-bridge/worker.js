import {validate,check,cleanError} from "./model.js";
import {vault,prepare,call} from "./vault.js";

const session=chrome.storage.session, jobs=new Map();
let pages={},pending,probe;
const internal=file=>chrome.runtime.getURL(file+".html");
const save=()=>session.set({pages,windowId:pending?.windowId??null});
const closeWindow=id=>chrome.windows.remove(id).catch(()=>{});
async function recover(){
  const old=await session.get(["pages","windowId"]);
  pages=old.pages||{};
  if(old.windowId!=null){
    const w=await chrome.windows.get(old.windowId,{populate:true}).catch(()=>null);
    if(w?.tabs.some(t=>t.url?.startsWith(internal("confirm")+"#")))await closeWindow(w.id);
    await save();
  }
}
// Serialize decisions and window creation, never network reads or human decisions.
let queue=recover();
function serial(fn){
  const result=queue.then(fn);
  queue=result.catch(()=>{});
  return result;
}
async function hash(s){
  return btoa(String.fromCharCode(...new Uint8Array(await crypto.subtle.digest("SHA-256",new TextEncoder().encode(s)))));
}
async function identity(tabId){
  const f=await chrome.webNavigation.getFrame({tabId,frameId:0}).catch(()=>null);
  check(f?.documentId&&f.documentLifecycle==="active"&&/^https?:\/\//.test(f.url),"请打开普通网页");
  return {tabId,origin:new URL(f.url).origin,path:await hash(f.url),doc:f.documentId};
}
async function verify(p){
  const now=await identity(p.tabId);
  check(now.doc===p.doc&&now.path===p.path,"页面已切换，请重新发送");
}
function state(p){
  const page=pages[p.tabId];
  if(page?.denied.includes(p.origin))return "denied";
  if(page?.allow===p.path)return "allowed";
  return pending?.p.tabId===p.tabId?"waiting":"ask";
}
function entry(p){
  return pages[p.tabId]??={denied:[],times:[]};
}
async function deny(p){
  const page=entry(p);
  if(!page.denied.includes(p.origin))page.denied.push(p.origin);
  delete page.allow;
  await save();
}
function current(j){return jobs.get(j.p.tabId)===j}
async function finish(j,type,error){
  if(!j||!current(j))return;
  jobs.delete(j.p.tabId);
  clearTimeout(j.timer);
  clearInterval(j.keepAlive);
  j.controller.abort();
  j.send(type,{error});
  if(pending===j){
    if(j.windowId!=null)await closeWindow(j.windowId);
    pending=null;
    await save();
  }
}
function start(j,once){
  clearTimeout(j.timer);
  j.timer=setTimeout(()=>serial(()=>finish(j,"Error","模型请求超时，可能已产生费用")),120000);
  // A same-document navigation can leave a Port alive. Recheck the browser's
  // top frame before delivering a batch, including the final batch.
  let batch=[],delivery=Promise.resolve(),scheduled=false;
  function emit(type,data){
    if(!current(j))return;
    batch.push([type,data]);
    if(scheduled)return;
    scheduled=true;
    delivery=delivery.then(async()=>{
      await verify(j.p);
      if(current(j))for(const event of batch)j.send(...event);
      batch=[];
      scheduled=false;
    }).catch(()=>serial(()=>finish(j,"Cancelled","页面已切换")));
  }
  async function end(type,error){
    await delivery;
    return serial(()=>finish(j,type,error));
  }
  call(j.config,j.payload,j.controller.signal,emit,async()=>{
    await verify(j.p);
    check(current(j));
    j.send("Sent",{once});
  }).then(()=>end("Done"),e=>end("Error",cleanError(e)));
}
async function decide(j,choice){
  if(!current(j)||pending!==j)return;
  if(choice==="deny"){
    await deny(j.p);
    return finish(j,"Error","已拒绝，请从扩展图标重新允许询问");
  }
  try{await verify(j.p)}catch{return finish(j,"Cancelled","页面已切换")}
  if(choice==="session")entry(j.p).allow=j.p.path;
  await closeWindow(j.windowId);
  pending=null;
  await save();
  start(j,choice==="once");
}
chrome.windows.onRemoved.addListener(id=>serial(async()=>{
  if(pending?.windowId===id)await decide(pending,"deny");
}));
chrome.tabs.onRemoved.addListener(id=>serial(async()=>{
  if(!pages[id])return;
  await finish(jobs.get(id),"Cancelled");
  delete pages[id];
  await save();
}));
function navigate({frameId,tabId,url,documentId}){
  if(frameId)return;
  serial(async()=>{
    const page=pages[tabId];
    if(!page)return;
    const path=await hash(url),j=jobs.get(tabId);
    if(page.allow&&page.allow!==path){delete page.allow;await save()}
    if(j&&(j.p.doc!==documentId||j.p.path!==path))await finish(j,"Cancelled","页面已切换");
  });
}
for(const event of ["onCommitted","onHistoryStateUpdated","onReferenceFragmentUpdated"])
  chrome.webNavigation[event].addListener(navigate);

chrome.runtime.onConnectExternal.addListener(port=>{
  const s=port.sender;
  if(port.name!=="AI Bridge"||s.id||s.frameId!==0||!s.tab||!s.documentId||
    !/^https?:\/\//.test(s.url)||s.origin!==new URL(s.url).origin)return port.disconnect();
  const tabId=s.tab.id,seen=new Map();
  let closed=false;
  port.onDisconnect.addListener(()=>{
    closed=true;
    serial(()=>{
      const j=jobs.get(tabId);
      if(j?.port===port)return finish(j,"Cancelled");
    });
  });
  port.onMessage.addListener(m=>serial(async()=>{
    const id=m?.id;
    if(typeof id!=="string"||!/^[\w-]{1,96}$/.test(id))return port.disconnect();
    let seq=0;
    function send(type,extra){
      if(!closed)try{port.postMessage({v:1,id,seq:++seq,type,...extra})}catch{closed=true}
    }
    let job;
    try{
      if(closed)return;
      check(m.v===1,"扩展协议版本不兼容");
      const p=await identity(tabId);
      check(p.doc===s.documentId&&p.origin===s.origin,"页面已切换");
      if(m.type!=="Chat")check(Object.keys(m).every(k=>["id","type","v"].includes(k)));
      if(m.type==="Cancel"){
        const j=jobs.get(tabId);
        if(j?.port===port&&j.id===id)return finish(j,"Cancelled","已停止");
        return;
      }
      if(m.type==="Models")return send("Models",{models:["默认模型"]});
      const config=await vault();
      if(m.type==="Status")return send("Status",{configured:!!config,state:state(p),stream:true,tools:true});
      check(m.type==="Chat");
      const raw=JSON.stringify(m);
      check(new TextEncoder().encode(raw).length<=131072,"请求超过 128 KiB");
      const digest=await hash(raw);
      if(seen.has(id)){
        if(seen.get(id)!==digest)send("Conflict",{error:"编号冲突"});
        return;
      }
      check(seen.size<1000,"请重新连接");
      seen.set(id,digest);
      const payload=validate(m),permission=state(p);
      check(config,"请在扩展设置中配置模型");
      check(permission!=="denied","已拒绝，请从扩展图标重新允许询问");
      if(permission!=="allowed"){
        check(!pending,"已有授权窗口，请稍后重试");
        const tab=await chrome.tabs.get(tabId);
        check(tab.active&&(await chrome.windows.get(tab.windowId)).focused,"请切回当前页重试");
      }
      check(!jobs.has(tabId),"当前页已有请求");
      const page=entry(p);
      page.times=page.times.filter(t=>Date.now()-t<60000);
      check(page.times.length<20,"请求频繁，请稍后重试");
      page.times.push(Date.now());
      await save();
      await verify(p);
      if(closed)return;
      // Keep the worker responsive during a bounded consent/stream period only.
      job={p,id,port,send,config,payload,controller:new AbortController(),
        keepAlive:setInterval(()=>chrome.runtime.getPlatformInfo(),20000)};
      jobs.set(tabId,job);
      if(permission==="allowed")return start(job,false);
      pending=job;
      job.nonce=crypto.randomUUID();
      send("Waiting");
      const w=await chrome.windows.create({type:"popup",url:internal("confirm")+"#"+job.nonce,width:530,height:520,focused:true});
      job.windowId=w.id;
      job.confirmTab=w.tabs[0].id;
      await save();
      job.timer=setTimeout(()=>serial(()=>finish(job,"Error","等待确认超时")),180000);
    }catch(e){
      if(job)await finish(job,"Error",cleanError(e));
      else send("Error",{error:cleanError(e)});
    }
  }));
});

async function privateAction(m,s){
  check(s.id===chrome.runtime.id&&(s.frameId===0||(!s.tab&&s.url===internal("menu"))));
  if(s.url===internal("settings")){
    if(m.type==="read"){
      const c=await vault();
      return {url:c?.base,model:c?.model};
    }
    if(m.type==="test"){
      const c=await prepare(m);
      probe?.abort();
      probe=new AbortController();
      return {test:call(c,{messages:[{role:"user",content:"ping"}]},AbortSignal.any([probe.signal,AbortSignal.timeout(25000)]),()=>{})};
    }
    check(["save","clear"].includes(m.type));
    const c=m.type==="save"?await prepare(m):null;
    probe?.abort();
    for(const page of Object.values(pages))delete page.allow;
    await save();
    for(const j of jobs.values())await finish(j,"Cancelled","模型配置已变更");
    await vault(c);
    return {};
  }
  if(s.url===internal("menu")){
    const p=await identity(m.tabId);
    const config=await vault(),status=state(p);
    if(m.type==="inspect")return {...p,state:status,model:config?.model};
    check(config&&p.doc===m.doc&&p.path===m.path&&m.type===status);
    if(status==="waiting")await chrome.windows.update(pending.windowId,{focused:true});
    if(status==="allowed"){
      await deny(p);
      await finish(jobs.get(p.tabId),"Cancelled","授权已撤销");
    }
    if(status==="ask")entry(p).allow=p.path;
    if(status==="denied")entry(p).denied=entry(p).denied.filter(x=>x!==p.origin);
    await save();
    return {};
  }
  const j=pending;
  check(j&&s.tab?.windowId===j.windowId&&s.tab.id===j.confirmTab&&s.url===internal("confirm")+"#"+j.nonce);
  if(m.type==="preview")return {origin:j.p.origin,text:JSON.stringify(j.payload,null,2)};
  check(["once","session","deny"].includes(m.type));
  await decide(j,m.type);
  return {};
}
chrome.runtime.onMessage.addListener((m,s,reply)=>{
  serial(()=>privateAction(m,s)).then(async result=>{
    if(result.test)await result.test;
    reply({ok:true,...result,test:undefined});
  }).catch(e=>reply({error:cleanError(e)}));
  return true;
});
