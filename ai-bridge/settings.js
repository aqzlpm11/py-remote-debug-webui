import {target} from "./model.js";
const el=id=>document.getElementById(id);
const result=document.querySelector("[role=status]");
const send=m=>chrome.runtime.sendMessage(m);
async function load(){
  const c=await send({type:"read"});
  el("url").value=c.url||"";
  el("model").value=c.model||"";
  el("secret").value="";
  el("secret").placeholder=c.url?"已配置":"请输入 API Key";
  el("url").oninput=()=>{
    el("secret").value="";
    el("secret").placeholder="地址已编辑，如已更换请填写新密钥";
  };
  if(c.error)result.textContent=c.error;
}
for(const type of ["save","test","clear"])el(type).onclick=async()=>{
  const url=el("url").value.trim(),model=el("model").value.trim(),secret=el("secret").value.trim();
  result.textContent="处理中…";
  try{
    if(type!=="clear"&&!await chrome.permissions.request({origins:[target(url).pattern]})){
      result.textContent="未授予模型站点权限";return;
    }
    const r=await send({type,url,model,secret});
    if(r.ok&&type!=="test")await load();
    result.textContent=r.error||{save:"已保存",test:"连接成功",clear:"已清除"}[type];
  }catch{result.textContent="请检查地址和扩展连接，仅支持 HTTPS 或本机回环 HTTP"}
};
load();
