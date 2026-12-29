const el=id=>document.getElementById(id);
el("settings").onclick=()=>chrome.runtime.openOptionsPage();
const [tab]=await chrome.tabs.query({active:true,currentWindow:true});
const data=await chrome.runtime.sendMessage({type:"inspect",tabId:tab.id});
el("origin").textContent=data.origin||data.error;
if(data.model){
  const [label,action]={
    ask:["尚未授权","本次会话允许"],waiting:["正在询问","查看授权请求"],
    allowed:["会话已授权","撤销授权"],denied:["已拒绝","重新允许询问"]
  }[data.state];
  el("model").textContent="默认模型 · "+data.model+" · "+label;
  el("act").textContent=action;
  el("act").hidden=false;
  el("act").onclick=async()=>{
    const result=await chrome.runtime.sendMessage({...data,type:data.state});
    if(result.ok)window.close();
    else document.querySelector("[role=status]").textContent=result.error;
  };
}else if(data.ok)el("model").textContent="尚未配置";
