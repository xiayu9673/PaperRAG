<!DOCTYPE html>
<html lang="zh-CN">
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<title>同一句话，换一份证据 · 跨访谈语义实验</title>
<style>
:root{--paper:#f7f5f0;--surface:#fff;--ink:#242c2b;--muted:#645f57;--line:#dbd7ce;--teal:#0f766e;--soft:#e1efeb;--amber:#8c4c17;--warm:#faebd5;--mist:#f0eee8;--sky:#365779}
*{box-sizing:border-box}body{background:var(--paper);color:var(--ink);max-width:1340px;margin:0 auto;padding:26px clamp(16px,4vw,54px);font:15px/1.7 system-ui,-apple-system,"PingFang SC",sans-serif;font-variant-numeric:tabular-nums;overflow-wrap:anywhere}
button,select{border:1px solid var(--line);background:var(--surface);color:inherit;font:inherit;border-radius:6px;padding:7px 12px;cursor:pointer}button:focus-visible,select:focus-visible,summary:focus-visible{outline:3px solid var(--sky);outline-offset:2px}button:hover{border-color:var(--teal)}button[aria-pressed=true]{background:var(--teal);color:var(--surface);border-color:var(--teal)}
h1,h2,h3,p{margin:0}h1{font:600 clamp(24px,3vw,32px)/1.4 "Songti SC",serif;margin:4px 0 6px}h2{font-size:18px}h3{font-size:15px}p{margin-top:5px}
small,.muted,summary{font-size:13px;color:var(--muted)}header>small{letter-spacing:.11em;color:var(--teal);font-weight:650}header{border-bottom:1px solid var(--line);padding-bottom:17px}
nav,.tools,.bar{display:flex;align-items:center;flex-wrap:wrap;gap:8px}nav{padding:16px 0 10px}nav button{background:transparent;border-color:transparent}#explain{font-size:14px;color:var(--muted);min-height:27px}
.tools{margin:12px 0 20px}#item{flex:1;min-width:200px;max-width:100%;text-overflow:ellipsis}#state{margin-left:auto}
.sheet{background:var(--surface);border:1px solid var(--line);border-radius:10px;padding:18px 23px}.bar{justify-content:space-between}.bar strong{color:var(--teal);font-weight:600}#versions{display:flex;gap:6px;flex-wrap:wrap}
.side{display:grid;grid-template-columns:1fr 1fr;gap:0;margin:14px 0 0;border-top:1px solid var(--line)}
.side section{padding:16px 18px;background:var(--paper);min-width:0}.side section+section{background:var(--soft)}
.quote{font:500 18px/1.8 "Songti SC",serif;margin-top:4px}.evidence{margin-top:13px;border-top:1px dashed var(--line);padding-top:11px;font-size:14px}mark{background:var(--warm);color:var(--amber);padding:1px 0}
.route{margin:10px 0 0;display:grid;grid-template-columns:1fr 1fr;gap:16px}.route>div{border-left:3px solid var(--line);padding-left:12px}.route>div.chosen{border-color:var(--teal)}
#basis{margin:12px 0 16px;color:var(--muted);font-size:13px}.list{border-top:1px solid var(--line)}
.row{display:grid;grid-template-columns:minmax(143px,19%) minmax(96px,14%) minmax(0,1fr);gap:16px;padding:12px 3px;align-items:start;border-bottom:1px solid var(--line)}
.row button{font-size:14px;padding:3px 8px;text-align:left;justify-self:start}.row b{font-size:14px;line-height:1.5}.row .reason{min-width:0;white-space:normal;overflow-wrap:anywhere;font-size:14px}.row>*{min-width:0}.reason small{display:inline-block;margin-left:8px}.match{color:var(--teal)}.miss{color:var(--amber)}
details{margin-top:14px}summary{cursor:pointer;color:var(--teal)}footer{padding:15px 0;font-size:13px;color:var(--muted)}
@media(max-width:900px){body{padding:18px 21px}.sheet{padding:15px}nav{gap:4px}nav button{padding:6px 10px}.side section{padding:13px}.quote{font-size:17px}}
@media(max-width:640px){body{padding:14px}.side,.route{grid-template-columns:1fr}.row{grid-template-columns:repeat(2,minmax(0,1fr));gap:5px}.reason{grid-column:1/-1}.tools #item{order:3;flex-basis:100%}.bar{gap:10px}#state{margin:0}}
</style>
<header><small>PAPERRAG　/　跨访谈语义实验　·　离线回放</small><h1>同一句话，换一份证据</h1>
<p>先对读两端原话，再看判读为何不同。全部为虚构材料，参照由实验设计者预设。</p></header>
<nav id="nav" aria-label="实验分组"></nav>
<div id="explain"></div>
<div class="tools"><select id="domain" aria-label="问题类型"><option value="">全部类型</option><option value="人">人物和名称</option><option value="事">事件和口径</option><option value="规">政策范围</option></select>
<select id="item" aria-label="对照题"></select><button id="prev">上一题</button><span id="state"></span><button id="next">下一题</button></div>
<main class="sheet">
<div class="bar"><h2 id="subtitle"></h2><div id="versions"></div><strong id="ref"></strong></div>
<div id="facts" class="side"></div><div id="extra"></div>
<p id="basis"></p><div class="list" id="scores"></div>
<details id="rep"><summary>查看交换顺序后的两家独立判断</summary><div id="repeat"></div></details>
</main>
<footer>主判使用 Codex 配置。深绿色标明与预设一致，棕色表示不同。待核需要查证，不等于已排除。回放还原引用方向，原协议在无需提示时不提供理由。没有投票裁决或自动改稿。</footer>
<script type="application/json" id="data">__PAYLOAD__</script>
<script>
"use strict";
const el=k=>document.getElementById(k), all=JSON.parse(el('data').textContent);
const modes={bad:"P3 八个错例",F:"同句换证",Z:"补证选择",K:"依据复核",D:"直接判断",P:"P3 全部"};
const why={K:"另设 12 道复核题。选「回指补证」可核对实际引用的段号以及有没有漏掉命题时指定的必要信息。",bad:"上轮本机漏报 3 对、误报 5 对。下方逐一对比原规则与本轮模型判读。",P:"保留原题的 38 对参照。局部语义有争议的题仍按原标准计分。",F:"保持两句原话不变，切换补证甲、乙、丙，核对主体、阶段或适用范围如何改变判断。",D:"这 12 道题只靠主句即可判读。检查增加结构化要求是否引入额外的待核。",Z:"每题最多两条获准补证。对照相邻段、按目录选读、全部读入和追加短提示。"};
const domains={人:"人物和名称",事:"事件和口径",规:"政策范围"};
const types={N:"无需提示",T:"时间分歧",C:"叙述分歧",R:"规定与执行",U:"依据不足",A:"机构异称",V:"人地名异写","!":"未通过核验"};
const labels={anchors:"回指补证",plain0:"原判读 · 仅主句",structured0:"结构化 · 仅主句",local:"本机规则",plain:"原判读",structured:"结构化判读",bare:"仅主句",near:"相邻段",select:"助手选一段",bounded:"全部获准补证",bounded_guard:"全部＋短提示"};
const safe=s=>String(s??'').replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
function paint(text,q){
 const n=q?text.indexOf(q):-1;if(n<0)return safe(text);
 return safe(text.slice(0,n))+"<mark>"+safe(q)+"</mark>"+safe(text.slice(n+q.length));
}
let view="F",items=[],idx=0,variant="y",show="structured";
function add(parent,name,selected,run){const b=document.createElement("button");b.textContent=name;b.setAttribute("aria-pressed",String(selected));b.onclick=run;parent.append(b)}
function chooseMode(k){
 view=k;idx=0;variant="y";show=k==="Z"?"bounded_guard":k==="K"?"anchors":"structured";el("nav").replaceChildren();
 for(const [id,text]of Object.entries(modes))add(el("nav"),text,k===id,()=>chooseMode(id));
 el("explain").textContent=why[k];el("domain").value="";filter();
}
function filter(){
 const d=el("domain").value;
 items=Object.keys(all).sort().filter(k=>(view==="bad"?all[k].prior:k[0]===view)&&(view!=="F"||k.endsWith("y"))&&(!d||all[k].domain===d));
 idx=0;el("item").replaceChildren(...items.map((k,i)=>new Option(k.slice(0,3)+"　"+all[k].text[0].slice(0,31),i)));render();
}
function rows(node,obj,ref,peer=false){
 node.replaceChildren();
 for(const [id,r]of Object.entries(obj)){
  const title=peer?(id.startsWith('codex')?"Codex":"反重力")+" · "+(id.endsWith("plain")?"原判读":"结构化"):labels[id];
  const entry=document.createElement("div");entry.className="row";
  add(entry,title,show===id,()=>{show=id;render();node.querySelector('[aria-pressed=true]')?.focus({preventScroll:true})});
  const b=document.createElement("b");b.textContent=r.label.split("+").map(k=>types[k]||k).join("、");b.className=r.label===ref?"match":"miss";entry.append(b);
  const detail=document.createElement("div");detail.className="reason";detail.textContent=r.why||"";
  if(r.ask){let flag=document.createElement("small");flag.textContent="建议补证";detail.append(flag)}
  entry.append(detail);node.append(entry);
 }
}
function render(){
 const stub=items[idx]; if(!stub){el("state").textContent="无匹配";document.querySelector("main").hidden=true;return}
 document.querySelector("main").hidden=false;
 const k=view==="F"?stub.slice(0,3)+variant:stub;const d=all[k];el('item').value=String(idx);el("state").textContent=(idx+1)+" / "+items.length;
 el('subtitle').textContent=k.slice(0,3)+"　"+domains[d.domain];
 el("ref").textContent="预设参照　"+types[d.expect];el('versions').replaceChildren();
 if(view==="F")for(const [v,n]of Object.entries({y:"补证甲",n:"补证乙",u:"补证丙"}))add(el("versions"),n,v===variant,()=>{variant=v;render();el('versions').querySelector('[aria-pressed=true]')?.focus({preventScroll:true})});
 if(!d.rows[show]&&!d.peers[show])show=Object.keys(d.rows).at(-1);
 const v=d.rows[show]||d.peers[show];
 const used=view==="F"&&!show.endsWith("0");
 el("facts").innerHTML=d.text.map((t,i)=>'<section><small>'+(d.policy&&i===1?"政策材料":i?"访谈乙":"访谈甲")+(d.date&&(i||view==="D")?"　"+safe(d.date):"")+'</small><div class="quote">'+paint(t,v.quotes?.[i])+'</div>'+(d.ctx[i]?'<div class="evidence"><small>'+(used?"本轮补证":"未提供给这一轮")+'</small><p>'+paint(d.ctx[i],v.context?.[i])+'</p></div>':'')+'</section>').join('');
 const scope=show==="near"?[0]:show==="select"?[d.pick]:(show.startsWith("bounded")||show==="anchors")?[0,1]:[];
 el("extra").innerHTML=!d.options?"":'<div class="route">'+d.options.map(([head,t],i)=>'<div class="'+(scope.includes(i)?"chosen":"")+'"><small>'+(i?"其他段":"相邻段")+" · "+safe(head)+" · "+(scope.includes(i)?"本轮已读":"本轮未读")+(show==="anchors"&&v.used?.includes(String(i+1))?" · 已引用":"")+'</small><p>'+safe(t)+'</p></div>').join("")+'</div>';
 let tip=v.quotes?"浅棕色为所选判读实际返回的逐字引文。":"所选判读没有单独返回短引。";
 if(show==="anchors")tip+="　"+["预设仅凭主句即可判断","预设至少核对相邻段","预设至少核对另一段","预设需要两段合看"][Number(d.need)]+"。";
 if(k==="Z11"||k==="Z17")tip+="　选一段得到了预设标签，但没读到"+(k==="Z11"?"当地如何定义动工日。":"本条生效日。");
 if(k==="P11")tip+="　请留意按日计酬、当日领取与月底才看到钱的区别。";
 if(k==="F04n")tip+="　这道题的指代存在歧义，两份证据对户别的说明详略不同。";
 el("basis").textContent=tip+" 点击下方方法名可切换。";
 rows(el("scores"),d.rows,d.expect);el("rep").hidden=!Object.keys(d.peers).length;rows(el("repeat"),d.peers,d.expect,true);
}
el("domain").onchange=filter;el("item").onchange=()=>{idx=Number(el("item").value);render()};
el("prev").onclick=()=>{if(items.length){idx=(idx+items.length-1)%items.length;render()}};
el("next").onclick=()=>{if(items.length){idx=(idx+1)%items.length;render()}};
chooseMode("F");
</script></html>
