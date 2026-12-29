import test from "node:test";
import assert from "node:assert/strict";
import {target,stream,validate} from "../ai-bridge/model.js";
import {parseCall} from "../scripts/bridge.js";

test("API root and request boundaries",()=>{
  assert.equal(target("https://example.org/proxy/v1/chat/completions/").base,"https://example.org/proxy/v1");
  for(const s of ["http://example.org","https://a:b@example.org","https://example.org?k","https://example.org/#k","file:///x"])
    assert.throws(()=>target(s));
  const chat={model:"默认模型",messages:[{role:"user",content:"hello"}]};
  validate(chat);
  for(const key of ["origin","url","headers","credentials","max_tokens","tools","proxy"])
    assert.throws(()=>validate({...chat,[key]:"bad"}));
  assert.throws(()=>validate({...chat,messages:[{role:"user",content:"?",image_url:"x"}]}));
});
test("split UTF-8, multiline SSE, metadata and finish",async()=>{
  const bytes=new TextEncoder().encode(':beat\r\n\r\ndata: {"choices":\r\ndata: [{"delta":{"content":"你好","reasoning":"private"}}]}\r\n\r\ndata: [DONE]\n\n');
  const events=[];
  await stream(new Response(new ReadableStream({start(c){
    for(const b of bytes)c.enqueue(Uint8Array.of(b));
    c.close();
  }})),(...args)=>events.push(args));
  assert.deepEqual(events,[["Text",{text:"你好"}]]);
});
test("JSON, truncation and sanitized HTTP errors",async()=>{
  const headers={"Content-Type":"application/json"};
  let result;
  await stream(new Response('{"choices":[{"message":{"content":"回答"}}]}',{headers}),(_,d)=>result=d);
  assert.deepEqual(result,{text:"回答"});
  await assert.rejects(stream(new Response("data: "+JSON.stringify({choices:[{delta:{content:"half"}}]})+"\n\n"),()=>{}),/中断/);
  for(const [status,pattern] of [[401,/鉴权/],[429,/限流/],[400,/不兼容/]]){
    await assert.rejects(stream(new Response("sensitive",{status}),()=>{}),pattern);
  }
});
test("read-only complete function calls",()=>{
  const call=(name,args)=>parseCall({id:"c1",function:{name,arguments:args}});
  const valid={file:"pkg/model.py",first:1,last:12};
  assert.deepEqual(call("read_source",JSON.stringify(valid)),valid);
  assert.equal(call("snapshot","{}"),null);
  for(const patch of [{file:"../x.py"},{file:"C:\\x.py"},{first:0},{first:3.2},{last:61},{code:"x"}])
    assert.throws(()=>call("read_source",JSON.stringify({...valid,...patch})));
  assert.throws(()=>call("eval","{}"));
  assert.throws(()=>call("read_source","{"));
});
