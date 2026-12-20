<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<title>跨访谈一致性检查 · PaperRAG 对照实验</title>
<style>
:root{--paper:#f6f5ef;--sheet:#fffefa;--ink:#1e302e;--dim:#566661;--line:#d8dfd8;--dark:#164f49;--teal:#146e65;--tint:#e5f3ee;--ochre:#8d4419;--warm:#fff0d9}
*{box-sizing:border-box}body{margin:0;color:var(--ink);background:var(--paper);font:14px/1.7 -apple-system,BlinkMacSystemFont,"PingFang SC","Microsoft YaHei",sans-serif;font-variant-numeric:tabular-nums}
main{max-width:1220px;margin:auto;padding:30px clamp(12px,3vw,36px) 64px}header{border-top:4px solid var(--dark);padding:16px 0 8px}
h1,h2,h3,p{margin:0}h1,h2{font-family:"Songti SC","STSong",serif}h1{font-size:clamp(26px,3vw,34px);line-height:1.35;margin:8px 0}h2{font-size:22px}h3{font-size:16px}b{font-weight:600}
p{margin:6px 0}small,.sub{color:var(--dim);font-size:13px}label{color:var(--dim);font-size:13px}
button,select,input{font:inherit;color:var(--ink);border:1px solid var(--line);background:var(--sheet);border-radius:7px;padding:7px 11px;max-width:100%;min-width:0}button,select,summary{cursor:pointer}
button:hover,button[aria-pressed=true]{color:var(--dark);background:var(--tint);border-color:var(--teal)}
:focus-visible{outline:2px solid var(--teal);outline-offset:2px}summary{color:var(--teal)}
.bar,.line{display:flex;align-items:center;gap:8px;flex-wrap:wrap}.bar{justify-content:space-between}nav{margin:12px 0 14px}
nav button[aria-pressed=true]{background:var(--dark);color:white;border-color:var(--dark)}
.over{padding:12px 18px;border-left:3px solid var(--teal);background:var(--tint);margin:8px 0 16px;line-height:1.8}
table{width:100%;border-collapse:collapse;white-space:nowrap;text-align:right}th,td{padding:9px 13px;border-bottom:1px solid var(--line)}
table td:first-child,th:first-child{text-align:left}thead{font-size:13px;color:var(--dim)}th{font-weight:500}
td button{padding:0;border:0;background:transparent;border-radius:0;text-align:left;color:var(--teal)}
tbody tr:last-child td{border-bottom:none}tr.active,tr.active button{color:var(--dark);background:var(--tint);font-weight:600}
.scroller{overflow:auto;background:var(--sheet);border:1px solid var(--line);border-radius:10px;margin:10px 0}
.meter{display:inline-block;vertical-align:middle;width:78px;border-radius:2px;height:6px;background:#d9e5de;margin-right:8px;overflow:hidden}
.meter i{height:100%;display:block;background:var(--teal)}.warn{color:var(--ochre)}
.block{margin-top:24px}.toolbar{margin:10px 0 12px}.toolbar input{flex:1;min-width:145px}.toolbar select{max-width:240px}
.board{display:grid;grid-template-columns:minmax(210px,26%) minmax(0,1fr);background:var(--sheet);border:1px solid var(--line);border-radius:12px;overflow:hidden}
aside{border-right:1px solid var(--line);padding:12px 8px}
#queue{overflow:auto;max-height:610px;scrollbar-width:thin;padding:3px}#queue button{display:block;text-align:left;border:1px solid transparent;padding:9px 10px;width:100%;margin-bottom:4px;background:none}
#queue button[aria-pressed=true],#queue button:hover{background:var(--tint);color:var(--dark);border-color:#c9e1d7}
#queue small{display:block;font-size:12px}#queue strong{display:block;max-width:100%;white-space:nowrap;text-overflow:ellipsis;overflow:hidden}
article{padding:18px 22px;min-width:0;overflow-wrap:anywhere}.pair{display:grid;grid-template-columns:1fr 1fr;margin:12px 0;border-block:1px solid var(--line)}
.pair>div{padding:12px 16px;background:#f5f3ec;min-width:0}.pair>div+div{background:#ecf4f1}
blockquote{margin:5px 0 0;font-size:17px;line-height:1.9;white-space:pre-wrap}mark{background:#ffdd9e;color:#3e331e;padding:1px 0;border-radius:2px}
.op{display:grid;grid-template-columns:minmax(134px,29%) 110px minmax(0,1fr);gap:6px 14px;padding:10px 0;border-bottom:1px solid var(--line);font-size:13px}
.op button{padding:0 5px;background:none;border:0;text-align:left;color:var(--dark);font-weight:500}.op.selected button{background:var(--tint);font-weight:600}
.op:last-child{border:none}.tag{align-self:start;color:var(--teal);font-weight:600}.tag.diff{color:var(--ochre)}
#count{padding:3px 12px}#findings{margin-top:10px}.shortcuts{gap:4px;margin:8px 0 14px}.shortcuts button{font-size:13px;padding:5px 10px}
footer{border-top:1px solid var(--line);margin-top:22px;padding-top:13px;color:var(--dim)}
@media(max-width:820px){.board{display:block}aside{border-right:0;border-bottom:1px solid var(--line)}#queue{max-height:164px}article{padding:14px}.toolbar select{max-width:100%}.op{grid-template-columns:1fr auto}.op>div{grid-column:1/-1}th,td{padding:8px}}
@media(max-width:600px){.pair{display:block}nav button{font-size:13px;padding:6px 9px}.meter{width:40px}blockquote{font-size:16px}.toolbar>*{flex:1 1 45%}}
@media print{main{padding:8px}.board{display:block}aside,nav,.toolbar,.shortcuts{display:none}.scroller{overflow:visible}td,th{padding:4px;font-size:11px}}
</style></head>
<body><main>
<header><div class="bar"><b>PaperRAG　/　田野资料质量</b><small>2026.12.20　·　合成访谈　·　离线回放</small></div>
<h1>跨访谈一致性检查</h1>
<p>从不同访谈中找到可比的两句话，再判断差别来自哪儿。选一条路径，查看它找到了什么、漏掉了什么，以及两端的原话。</p></header>
<nav id="nav" class="line" aria-label="试验面板"></nav>
<div id="lead" class="over"></div>
<div class="bar"><h2>同题对照</h2><span id="scope" class="sub"></span></div>
<div class="scroller"><table><thead><tr><th>选择路径</th><th>候选对</th><th>入选目标</th><th>正确命中 / 目标</th><th>误提</th><th>时间及冲突</th><th>外发正文字数</th><th>调用</th><th>累计秒</th></tr></thead><tbody id="stats"></tbody></table></div>
<p class="sub" id="budget"></p>
<details><summary>怎样看这张表</summary>
<p>入选目标计入判读的应提示对。正确命中须两端配对、类型和逐字定位都通过。时间及冲突只看事件时间与实质冲突。误提包括把无需提示的关系送核、错类和不可核验的引用。</p>
<p>本机初筛按综合得分为每段选最接近的一条，取并集并保留词表命中。自主配对由模型先读匿名材料，自行请求回读，再从取回的原话逐对判读。双方候选并集和向量前 2 是追加探索。未入选的配对没有得到该路径的复核。</p>
<p>外发正文字数按各次请求累加，含重试，不含提示词、编号和词表。秒数为客户端调用累计值，未计本机准备，共享的发现请求分别计入相应路径。并发下不能直接解释为用户等待时间或账单，原生路径的“—”表示不调用外部服务。</p></details>
<section class="block" id="compare"><div class="bar"><h2>逐对核验</h2><label><input type="checkbox" id="ref" checked> 标出预设核对词</label></div>
<div class="line shortcuts" id="examples"><small>看例子</small>
<button data-code="02:186~979">试餐收费</button><button data-code="05:379~518">司机与随车人</button><button data-code="05:502~512">相对年份</button>
<button data-code="06:272~618">改口后的数量</button><button data-code="09:292~634">抽号月份</button><button data-code="12:297~942">引文边界</button>
</div>
<div class="line toolbar">
<select id="project" aria-label="项目"></select>
<select id="kind" aria-label="提示类别"></select>
<select id="filter" aria-label="对照状态"><option value="diff">有分歧或漏误</option><option value="all">所有记录</option><option value="miss">所选路径漏项或错类</option><option value="false">所选路径误提</option><option value="drop">发现时漏掉</option><option value="bounds">短引未覆盖核对词</option><option value="hard">易误判的阴性对</option><option value="bg">背景组合</option></select>
<input type="search" id="query" placeholder="检索原话、编号或理由" aria-label="检索"><button id="reset">清除筛选</button></div>
<div class="board"><aside><div id="count" aria-live="polite" class="sub"></div><div id="queue"></div></aside><article id="detail" tabindex="-1"></article></div>
</section>
<footer><b>判断边界</b>　同音、同名、相似或先后发生，不足以推断同一身份或同一事件。规定与口述落差只供核对。本页只展示预设对和至少一条路径选取的背景对。未穷举标注所有背景组合。换序轮和压力同题不能当作新增样本。模型标识为请求配置，客户端未独立回报实际服务端型号。</footer>
</main>
<script id="bundle" type="application/json">__PANEL_DATA__</script>
<script>
"use strict";
const $=id=>document.getElementById(id),esc=s=>String(s??"").replaceAll("&","&amp;").replaceAll("<","&lt;").replaceAll(">","&gt;").replaceAll('"',"&quot;");
const {data,labels,methods,panels}=JSON.parse($("bundle").textContent);
let section="主试验",mode="codex-1-agent",chosen="02:186~979",db,arms,tables,items;
const intro={
"主试验":"Codex 自主配对命中 53 / 54。本机为每段选一条近邻再交模型复核，命中 50 / 54。选材阶段漏掉的 3 对关系，模型没有机会看到这两段被放在一起。每段选两条向量近邻补齐候选，仍漏 1 对。",
"压力同题":"仅比较主试验中较难的 4 项，包含一个完全无需提示的项目。Codex 与 Neon High 自主配对分别命中 22 和 21 对。两个模型接收同一份本机候选时各命中 20 对。",
"追加同主题":"另造 4 组同主题材料。自主配对与双方候选并集均命中 32 / 32。每段选两条向量近邻同样命中 32 对，另多送核两对。原生规则在密集同主题材料中误提 15 对。"};
function choose(name){
 section=name;
 const [key,paths,tail]=panels[section];db=data[key];arms=paths;mode=section==="追加同主题"?"agent":"codex-1-agent";
 tables=Object.fromEntries(arms.map(m=>[m,db.metrics[m+tail]]));
 $("nav").innerHTML=Object.keys(panels).map(n=>`<button aria-pressed="${section===n}" data-nav="${n}">${n}</button>`).join("");
 $("lead").textContent=intro[section];
 const groups=Object.entries(db.projects).filter(([p])=>!tail || +p>=5);
 $("project").replaceChildren(new Option("全部项目",""),...groups.map(([p,v])=>new Option(p+" · "+v.topic,p)));
 $("kind").replaceChildren(new Option("全部参照类型",""),...Object.entries(labels).map(([k,v])=>new Option(v,k)));
 items=groups.flatMap(([p,g])=>Object.entries(g.items).map(([k,r])=>({...r,k,p,id:p+":"+k,topic:g.topic,terms:g.terms})))
   .filter(t=>t.preset||arms.some(m=>t.obs[m]?.considered));
 chosen=section==="主试验"?"02:186~979":tail?"05:379~518":"09:292~634";
 $("filter").value="diff";$("query").value="";
 render();
}
function render(){
 const z=tables[mode],v=z.work;
 $("scope").textContent=`${z.projects} 个项目　·　${z.universe.toLocaleString()} 个可比较组合　·　${z.n} 个应提示对`;
 $("stats").innerHTML=arms.map(m=>{
  const r=tables[m],x=r.work;
  return `<tr class="${m===mode?"active":""}" data-method="${m}"><td><button aria-pressed="${m===mode}">${methods[m]}</button></td>
  <td>${r.candidates}</td><td>${r.proposed}</td><td><span class="meter"><i style="width:${100*r.tp/r.n}%"></i></span><b>${r.tp} / ${r.n}</b></td>
  <td class="${r.fp?"warn":""}">${r.fp}</td><td>${r.critical_ok} / ${r.critical}</td><td>${x.chars.toLocaleString()}</td><td>${x.requests}</td><td>${x.seconds?x.seconds.toFixed(1):"—"}</td></tr>`;
 }).join("");
 $("budget").textContent=`${methods[mode]}　·　召回 ${(100*z.recall).toFixed(1)}%　·　精确率 ${(100*z.precision).toFixed(1)}%　·　选材漏 ${z.lost_before} 对　·　选中后漏或错 ${z.lost_after} 对　·　外发涉及 ${v.unique} 个不同单元　·　失败重试 ${v.bad} 次`;
 listing();
}

function hit(t,m){return t.obs[m]?.valid||"N"}
function judge(t,m){
 const v=hit(t,m),r=t.gold.label,obs=t.obs[m];
 if(!obs.considered)return r==="N"?"未入选":"选材漏掉";
 if(!obs.output)return r==="N"?"无需提示":"判读漏掉";
 if(!obs.output.valid)return "引文无效";
 if(v!==r)return r==="N"?"误提":"错类";
 return "命中";
}
function listing(){
 const k=$("filter").value,query=$("query").value.trim();
 const filtered=items.filter(t=>{
   if($("project").value&&$("project").value!==t.p)return false;
   if($("kind").value&&$("kind").value!==t.gold.label)return false;
   const ref=t.gold.label,x=hit(t,mode),cur=t.obs[mode];
   if(query&&![t.id,t.topic,t.gold.why,...t.sides.map(s=>s.text),...arms.map(m=>t.obs[m]?.output?.why||"")].some(s=>s.includes(query)))return false;
   return {diff:arms.some(m=>hit(t,m)!==ref),all:true,miss:ref!=="N"&&ref!==x,false:x!=="N"&&ref!==x,
   drop:ref!=="N"&&!cur.considered,bounds:ref!=="N"&&ref===x&&!cur.output?.exact_focus,hard:t.preset&&ref==="N",bg:!t.preset}[k]
 });
 if(!filtered.some(t=>t.id===chosen))chosen=filtered[0]?.id;
 $("count").textContent=filtered.length+" 对 · "+methods[mode];
 $("queue").innerHTML=filtered.map(t=>`<button aria-pressed="${t.id===chosen}" data-pair="${t.id}"><small>${esc(t.topic)} · ${judge(t,mode)}</small><strong>${t.sides[0].text.length>17?esc(t.sides[0].text.slice(0,16))+"…":esc(t.sides[0].text)}</strong></button>`).join("");
 const btn=$("queue").querySelector('[aria-pressed=true]');
 if(btn){
  const list=$("queue");const delta=btn.getBoundingClientRect().top-list.getBoundingClientRect().top;
  if(delta<0||delta+btn.offsetHeight>list.clientHeight)list.scrollTop+=delta-10;
 }
 detail(filtered.find(t=>t.id===chosen));
}
function paint(s,a,b){
 if(a==null||b==null||b<=a)return esc(s);
 const v=Array.from(s);
 return esc(v.slice(0,a).join(""))+"<mark>"+esc(v.slice(a,b).join(""))+"</mark>"+esc(v.slice(b).join(""));
}
function detailside(t,s,j){
 let q=t.gold.span[s.id],i=s.text.indexOf(q);
 const e=t.obs[mode].output?.ends[j],gold=$("ref").checked;
 const text=gold?(q&&i>=0?paint(s.text,Array.from(s.text.slice(0,i)).length,Array.from(s.text.slice(0,i+q.length)).length):esc(s.text)):paint(s.text,e?.start,e?.stop);
 return `<div><b>${"PQ".includes(s.doc)?"政策档案":"访谈确认稿"} ${s.doc}</b>　<small>${s.id}</small><blockquote>${text}</blockquote><small>${esc(s.location)}</small></div>`;
}
function detail(t){
 const box=$("detail");
 if(!t){box.innerHTML="<h3>没有符合条件的记录</h3><p>清除筛选后可查看当前面板的全部预设和候选关系。</p>";return}
 const current=t.obs[mode];
 box.innerHTML=`<div class="bar"><h3>${esc(t.topic)} · ${labels[t.gold.label]}</h3><span class="sub">${t.id}</span></div>
 <div class="pair">${t.sides.map((s,i)=>detailside(t,s,i)).join("")}</div>
 <p><b>参照依据</b>　${esc(t.gold.why)}</p><div class="sub">本项目词表　${esc(t.terms.map(x=>x.join(" → ")).join("，"))}　·　${$("ref").checked?"标示预设核对词":current.output?"标示所选路径的实际引文":"此路径没有引文"}</div>
 <div id="findings">${arms.map(m=>{
  const x=t.obs[m],o=x.output;
  const note=o?o.why:x.considered?"核对后未提示。":"此路径未将两段配对。";
  return `<div class="op ${m===mode?"selected":""}"><button data-select="${m}">${methods[m]}</button><span class="tag ${hit(t,m)!==t.gold.label?"diff":""}">${judge(t,m)}${o?" · "+labels[o.label]:""}</span><div>${esc(note)}${o?`<details><summary>两端原引${t.preset&&hit(t,m)===t.gold.label&&!o.exact_focus?" · 未覆盖全部核对词":""}</summary>${o.ends.map(e=>`<p>${e.key}　${esc(e.quote)} <small>${e.ok?`[${e.start}, ${e.stop})`:"无法定位"}</small></p>`).join("")}</details>`:""}</div></div>`
 }).join("")}</div>
 <small>左右顺序只为回查。引文位置从 0 开始，不含终点。未入选与核对后未提示分开记录。</small>`;
}
$("nav").onclick=e=>{if(e.target.dataset.nav)choose(e.target.dataset.nav)};
$("stats").onclick=e=>{const key=e.target.closest('tr')?.dataset.method;if(key){mode=key;render()}};
$("detail").onclick=e=>{if(e.target.dataset.select){mode=e.target.dataset.select;render()}};
$("queue").onclick=e=>{const b=e.target.closest("button");if(b){chosen=b.dataset.pair;listing();$("detail").focus({preventScroll:true})}};
for(const id of ["project","kind","filter","ref"])$(id).onchange=listing;
$("query").oninput=listing;
$("reset").onclick=()=>{$("project").value=$("kind").value=$("query").value="";$("filter").value="all";listing()};
$("examples").onclick=e=>{
 const key=e.target.dataset.code;if(!key)return;
 choose(+key.slice(0,2)>=9?"追加同主题":key.startsWith("05:")||key.startsWith("06:")?"压力同题":"主试验");
 $("filter").value="all";$("query").value=key;chosen=key;listing();
};
choose("主试验");
</script></body></html>
