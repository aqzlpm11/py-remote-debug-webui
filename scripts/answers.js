// Render only known Markdown tokens. Never inject model HTML, SVG, URLs or handlers.
import {Lexer} from "./vendor/markdown.js";

function add(parent,tag,text=""){
  const el=document.createElement(tag);
  el.textContent=text;
  parent.append(el);
  return el;
}
function locationOf(m){
  const line=Number(m[2]),end=Number(m[3]||line);
  if(m[1].startsWith("/")||m[1].split("/").includes("..")||end<line||end-line>=200)return null;
  return {file:m[1],line,highlight:[line,end]};
}
const reference=/([\p{L}\p{N}_./-]+\.py):([1-9]\d{0,6})(?:[-–]([1-9]\d{0,6}))?(?!\d)/gu;

function inline(parent,text,open){
  let pos=0;
  for(const m of text.matchAll(reference)){
    const spot=locationOf(m);
    if(!spot)continue;
    parent.append(text.slice(pos,m.index));
    add(parent,"button",m[0]).onclick=()=>open(spot);
    pos=m.index+m[0].length;
  }
  parent.append(text.slice(pos));
}

export function renderAnswer(parent,text,open){
  const tags={paragraph:"p",strong:"b",em:"em",del:"del",blockquote:"blockquote",list_item:"li"};
  function write(el,tokens){
    for(const t of tokens){
      if(t.type==="space")continue;
      if(t.type==="code"){
        const block=add(el,"pre",t.text);
        if(t.lang?.trim().toLowerCase()==="mermaid")diagram(block,t.text,open);
      }else if(t.type==="table"){
        const table=add(el,"table");
        for(const cells of [t.header,...t.rows]){
          const row=add(table,"tr");
          for(const cell of cells)write(add(row,cell.header?"th":"td"),cell.tokens);
        }
      }else if(t.type==="list")write(add(el,t.ordered?"ol":"ul"),t.items);
      else if(t.type==="heading")write(add(el,"h4"),t.tokens);
      else if(t.type==="br"||t.type==="hr")add(el,t.type);
      else if(t.type==="codespan")inline(add(el,"code"),t.text,open);
      else if(t.type==="html"||t.type==="image")el.append(t.raw);
      else if(t.tokens)write(tags[t.type]?add(el,tags[t.type]):el,t.tokens);
      else inline(el,t.text??t.raw,open);
    }
  }
  const out=document.createDocumentFragment();
  write(out,Lexer.lex(text,{gfm:true,breaks:true}));
  parent.replaceChildren(out);
}

function svg(parent,tag,attributes,text=""){
  const el=document.createElementNS("http://www.w3.org/2000/svg",tag);
  for(const [key,value] of Object.entries(attributes))el.setAttribute(key,value);
  el.textContent=text;
  parent.append(el);
  return el;
}
let serial=0;
async function diagram(block,source,open){
  try{
    if(!/^\s*(graph|flowchart)\s+(LR|TD|TB|BT|RL)\b/i.test(source)||
        source.length>5000||/^\s*(click|subgraph|end\b|%%\{)/mi.test(source))throw Error();
    const {parseMermaid,Graph,layout}=await import("./vendor/diagram.js");
    if(!block.isConnected)return;
    const parsed=parseMermaid(source);
    if(!parsed.nodes.size||parsed.nodes.size>40||parsed.edges.length>72)throw Error();
    const graph=new Graph({multigraph:true});
    graph.setGraph({rankdir:parsed.direction==="TD"?"TB":parsed.direction,nodesep:24,ranksep:38,marginx:10,marginy:10});
    const ctx=document.createElement("canvas").getContext("2d");
    ctx.font='14px "Segoe UI","Microsoft YaHei",sans-serif';
    const width=s=>Math.ceil(ctx.measureText(s).width);
    for(const node of parsed.nodes.values()){
      const ref=node.label.matchAll(reference).next().value;
      const spot=ref&&locationOf(ref);
      const match=spot?ref[0]:"";
      const lines=[];
      for(const part of node.label.replace(match,"").trim().split("\n")){
        let line="";
        for(const ch of part){
          if(width(line+ch)>245){lines.push(line);line=""}
          line+=ch;
        }
        if(line)lines.push(line);
      }
      if(spot)lines.push(match);
      if(!lines.length)lines.push(node.id);
      graph.setNode("n"+node.id,{...node,lines,spot,width:Math.max(105,...lines.map(width))+26,height:lines.length*20+22});
    }
    parsed.edges.forEach((e,i)=>{
      graph.setEdge("n"+e.source,"n"+e.target,{...e,width:e.label?width(e.label)+10:0,height:e.label?18:0},String(i));
    });
    layout(graph);
    const {width:w,height:h}=graph.graph();
    const fig=document.createElement("figure");
    fig.className="flow";
    const canvas=svg(fig,"svg",{class:"chart",viewBox:"0 0 "+w+" "+h,role:"group","aria-label":"数据流图"});
    const arrow="arrow"+(++serial);
    const marker=svg(svg(canvas,"defs",{}),"marker",{id:arrow,viewBox:"0 0 10 10",refX:10,refY:5,markerWidth:6,markerHeight:6,orient:"auto-start-reverse"});
    svg(marker,"path",{d:"M0,0 L10,5 L0,10 Z",fill:"#66839b"});
    for(const id of graph.edges()){
      const edge=graph.edge(id);
      const path=svg(canvas,"polyline",{points:edge.points.map(p=>p.x+","+p.y).join(" "),fill:"none",stroke:"#66839b","stroke-width":edge.style==="thick"?3:1.7});
      if(edge.style==="dotted")path.setAttribute("stroke-dasharray","4 3");
      if(edge.hasArrowEnd)path.setAttribute("marker-end","url(#"+arrow+")");
      if(edge.hasArrowStart)path.setAttribute("marker-start","url(#"+arrow+")");
      if(edge.label)svg(canvas,"text",{x:edge.x,y:edge.y+4,class:"edgeLabel"},edge.label);
    }
    for(const id of graph.nodes()){
      const n=graph.node(id);
      const g=svg(canvas,"g",{transform:"translate("+n.x+" "+n.y+")"});
      svg(g,"title",{},n.label);
      const choice=n.shape==="diamond";
      svg(g,"rect",{x:-n.width/2,y:-n.height/2,width:n.width,height:n.height,
        rx:n.shape==="stadium"?n.height/2:9,fill:choice?"#fff6dc":n.spot?"#e6f6f2":"#f3f7fb",
        stroke:choice?"#c19843":n.spot?"#5fac9b":"#abbfd0"});
      n.lines.forEach((s,i)=>svg(g,"text",{x:0,y:5+(i-(n.lines.length-1)/2)*20,
        class:n.spot&&i===n.lines.length-1?"sourceRef":""},s));
      if(n.spot){
        g.setAttribute("role","button");g.setAttribute("tabindex","0");
        g.onclick=()=>{canvas.closest("dialog")?.close();open(n.spot)};
        g.onkeydown=e=>{if(e.key==="Enter"||e.key===" "){e.preventDefault();g.onclick()}};
      }
    }
    const zoom=add(fig,"button","放大流程图");
    zoom.onclick=()=>{
      const dialog=add(document.body,"dialog");
      dialog.className="flow full";
      add(dialog,"button","关闭 · Esc").onclick=()=>dialog.close();
      const actual=add(dialog,"button","原始大小");
      dialog.style.setProperty("--chart-width",w+"px");
      actual.onclick=()=>{actual.textContent=dialog.classList.toggle("actual")?"适应窗口":"原始大小"};
      const area=add(dialog,"div");
      area.append(canvas);
      dialog.onclose=()=>{fig.prepend(canvas);dialog.remove()};
      dialog.showModal();
    };
    const thread=block.closest(".chatLog");
    const atEnd=thread.scrollHeight-thread.scrollTop-thread.clientHeight<8;
    block.replaceWith(fig);
    if(atEnd)thread.scrollTop=thread.scrollHeight;
  }catch{
    block.title="此流程图无法绘制，已保留原文";
  }
}
