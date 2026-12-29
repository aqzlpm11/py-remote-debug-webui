const send=type=>chrome.runtime.sendMessage({type});
document.addEventListener("keydown",e=>{
  if(e.key==="Escape")send("deny");
  if(e.key==="Enter")e.preventDefault();
});
const data=await send("preview");
if(!data.ok)window.close();
else{
  document.querySelector("#origin").textContent=data.origin;
  document.querySelector("#length").textContent="默认模型 · 预览共 "+data.text.length+" 字符";
  document.querySelector("pre").textContent=data.text;
  document.querySelector("section").hidden=false;
  for(const b of document.querySelectorAll("button"))b.onclick=()=>send(b.id);
}
