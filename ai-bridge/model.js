export function target(raw){
  const u=new URL(raw);
  if(u.username||u.password||/[?#]/.test(u.href)||
    !(u.protocol==="https:"||u.protocol==="http:"&&["localhost","127.0.0.1"].includes(u.hostname)))throw Error();
  const base=u.href.replace(/\/+$/,"").replace(/(\/chat\/completions)+$/,"");
  return {base,pattern:u.protocol+"//"+u.hostname+"/*"};
}

export class PublicError extends Error {}
export function check(ok,message="请求格式无效"){
  if(!ok)throw new PublicError(message);
}
export function cleanError(e){
  return e instanceof PublicError?e.message:"连接中断或响应格式异常";
}
const fields=(obj,names)=>obj&&typeof obj==="object"&&!Array.isArray(obj)&&Object.keys(obj).every(k=>names.includes(k));
const identifier=x=>typeof x==="string"&&/^[\w-]{1,128}$/.test(x);
export function validate(m){
  check(m.model==="默认模型"&&fields(m,["v","id","type","model","messages","tools"]));
  check(Array.isArray(m.messages)&&m.messages.length>0&&m.messages.length<=80);
  for(const a of m.messages){
    check(fields(a,["role","content","tool_calls","tool_call_id"])&&typeof a.content==="string"&&
      ["system","user","assistant","tool"].includes(a.role));
    if(a.role==="tool"||a.tool_call_id!==undefined)check(a.role==="tool"&&identifier(a.tool_call_id));
    if(a.tool_calls!==undefined){
      check(a.role==="assistant"&&Array.isArray(a.tool_calls)&&a.tool_calls.length<=8);
      for(const c of a.tool_calls)check(fields(c,["id","type","function"])&&identifier(c.id)&&c.type==="function"&&
        fields(c.function,["name","arguments"])&&identifier(c.function.name)&&typeof c.function.arguments==="string");
    }
  }
  if(m.tools!==undefined){
    check(Array.isArray(m.tools)&&m.tools.length<=8);
    for(const t of m.tools){
      check(fields(t,["type","function"])&&t.type==="function"&&fields(t.function,["name","description","parameters"]));
      const f=t.function;
      check(identifier(f.name)&&typeof f.description==="string"&&f.parameters?.type==="object"&&
        !JSON.stringify(f.parameters).includes('"$ref"'));
    }
  }
  return {messages:m.messages,tools:m.tools};
}

// Only expose standard text and function deltas, never provider metadata.
export async function stream(response,emit){
  const errors={401:"模型鉴权失败",403:"模型拒绝访问",429:"模型限流，请稍后重试",400:"参数不兼容，可关闭工具再试"};
  check(response.ok,errors[response.status]||"模型服务请求失败");
  let buffer="",data=[],size=0,finished=false;
  function consume(obj,json=false){
    check(!obj.error,"模型返回错误");
    const choice=obj.choices?.[0];
    if(!choice)return;
    const part=choice.delta??choice.message;
    if(part?.content){
      check(typeof part.content==="string");
      emit("Text",{text:part.content});
    }
    for(const [i,c] of (part?.tool_calls??[]).entries()){
      const {name="",arguments:args=""}=c.function??{};
      check([name,args,c.id??""].every(s=>typeof s==="string")&&Number.isInteger(c.index??i)&&
        (!c.type||c.type==="function"));
      emit("Tool",{index:c.index??i,idPart:c.id??"",name,args});
    }
    if(choice.finish_reason==="length")throw new PublicError("回答达到长度上限，已截断");
    if(choice.finish_reason)check(["stop","tool_calls"].includes(choice.finish_reason),"回答异常终止");
    finished=!!choice.finish_reason||json&&!!part;
  }
  function line(s){
    if(s.startsWith("data:"))data.push(s.slice(5).trimStart());
    if(s||!data.length)return;
    const value=data.join("\n").trim();
    data=[];
    if(value==="[DONE]")return true;
    if(value)consume(JSON.parse(value));
    return finished;
  }
  const json=response.headers.get("content-type")?.includes("json");
  const reader=response.body.pipeThrough(new TextDecoderStream("utf-8",{fatal:true})).getReader();
  try{
    for(;;){
      const {value,done}=await reader.read();
      if(done)break;
      size+=value.length;
      check(size<=2**21,"模型输出过大");
      buffer+=value;
      if(json)continue;
      const lines=buffer.split(/\r\n|\r|\n/);
      buffer=lines.pop();
      if(value.endsWith("\r"))buffer=lines.pop()+"\r";
      for(const s of lines)if(line(s))return;
    }
    if(json)consume(JSON.parse(buffer),true);
    else if(line(buffer.trimEnd())||line(""))return;
    check(finished,"回复中断");
  }finally{reader.cancel().catch(()=>{})}
}
