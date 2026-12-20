<!doctype html>
<html lang="zh-Hans"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none';style-src 'unsafe-inline';script-src 'unsafe-inline';img-src data:">
<title>跨访谈核对 · 判别实验逐题回放</title>
<style>
:root{color-scheme:light;--ink:#172f34;--soft:#516665;--accent:#116b5d;--line:#d9e1dc;--warm:#945027;--bad:#a12d34}
*{box-sizing:border-box}body{margin:0;background:#f6f6f1;color:var(--ink);font:15px/1.64 -apple-system,BlinkMacSystemFont,"PingFang SC","Microsoft Yahei",sans-serif}main{max-width:1240px;margin:0 auto;padding:30px 36px 50px}header{display:flex;justify-content:space-between;align-items:end;flex-wrap:wrap;gap:8px;padding-bottom:16px}
h1,h2,p{margin:0}h1{font:600 clamp(26px,3vw,35px)/1.4 "Songti SC",serif;letter-spacing:.015em}h2{font-size:18px}small,.muted{font-size:13px;color:var(--soft)}header small{letter-spacing:2px;color:var(--accent)}header p{color:var(--soft)}
nav,.filters{display:flex;align-items:center;flex-wrap:wrap;gap:8px}nav{border-bottom:1px solid var(--line);gap:15px}
button,select{font:inherit;color:inherit;background:white;border:1px solid var(--line);border-radius:6px;cursor:pointer;padding:6px 10px}button:hover,select:hover{background:#e2efe9}button:focus-visible,select:focus-visible{outline:3px solid #38a98e;outline-offset:2px}
nav button{border:0;border-radius:0;border-bottom:3px solid transparent;background:none;padding:9px 5px}nav [aria-pressed=true]{border-color:var(--accent);color:var(--accent);font-weight:600}
#scores{display:flex;flex-wrap:wrap;padding:18px 0;gap:24px}#scores span{font-size:13px;color:var(--soft)}#scores b{display:block;font-variant-numeric:tabular-nums;color:var(--ink);font-size:22px;line-height:1.22}
.workspace{display:grid;grid-template-columns:250px minmax(0,1fr);background:white;border:1px solid var(--line);border-radius:9px;overflow:hidden}
aside{border-right:1px solid var(--line)}#list{max-height:72vh;overflow:auto}
.filters{padding:12px;background:#f1f5f0;border-bottom:1px solid var(--line)}select{font-size:14px;min-width:0;max-width:100%}.filters select{flex:1 1 95px}
#list button{display:block;background:white;border-radius:0;border:none;border-bottom:1px solid #edf0ec;text-align:left;padding:12px 14px;width:100%}#list button[aria-current=true]{background:#e4f2ed;box-shadow:inset 4px 0 var(--accent)}#list button:hover{background:#eef4f0}#list button:focus-visible{outline-offset:-3px}
#list small{display:flex;justify-content:space-between;gap:8px}#list strong{font-weight:500;display:block;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;padding-top:3px}
article{padding:18px 24px;min-width:0}.bar{display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap}
.quotes{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:12px;margin:14px 0}.quotes section{background:#f6f7f4;padding:14px;border-radius:6px}.quotes section:nth-child(2){background:#f0f6f5}
.quotes p{margin:6px 0}mark{color:inherit;background:#ffe7a7;padding:1px 0}
.aux{border-top:1px solid var(--line);margin-top:12px;padding-top:6px;font-size:14px}
.active{color:var(--accent);font-weight:600}.warn{color:var(--warm)}.bad{color:var(--bad)}.detail{margin:8px 0 12px;font-size:14px;color:var(--soft)}
table{width:100%;border-collapse:collapse;text-align:left;font-variant-numeric:tabular-nums;font-size:14px}
th,td{padding:7px 8px;border-bottom:1px solid var(--line);white-space:nowrap}th{font-size:13px;font-weight:500;color:var(--soft)}td:first-child{font-weight:500}
tr.selected{background:#e7f2ee}td button{background:none;color:var(--accent);border:0;padding:2px 0;font-weight:500;text-decoration:underline;text-underline-offset:4px}
.scroller{overflow-x:auto}footer{margin-top:16px;color:var(--soft);font-size:13px}details{margin-top:12px}summary{cursor:pointer;color:var(--accent)}.no{padding:15px}.ref{border-left:3px solid var(--warm);padding-left:10px;margin-bottom:5px}
@media(max-width:925px){main{padding:18px 14px}.workspace{grid-template-columns:210px minmax(0,1fr)}article{padding:14px}#scores{gap:14px}}
@media(max-width:720px){.workspace,.quotes{grid-template-columns:1fr}aside{border:0;border-bottom:1px solid var(--line)}#list{display:flex;max-height:110px;overflow:auto}#list button{width:190px;flex:none}nav{gap:5px}nav button{font-size:14px}#scores b{font-size:18px}.quotes{gap:6px}.filters select{flex:1 1 105px}}
</style></head>
<body><main><header><div><small>PAPERRAG　/　跨访谈核对</small><h1>证据齐了，判断在哪一步退回？</h1></div><p>虚构对照题 · 离线回放 · 2026 年 12 月</p></header>
<nav id="tabs" aria-label="试验组"></nav><div id="scores"></div>
<div class="workspace"><aside><div class="filters"><select id="domain" aria-label="主题"><option>全部主题</option><option>人物</option><option>任职</option><option>阶段</option><option>政策</option></select>
<select id="filter" aria-label="筛选"><option>全部题目</option><option>旧规则误退</option><option>错误定论</option><option>缺证题</option><option>判别偏差</option></select><small id="count"></small></div><div id="list"></div></aside>
<article id="case" aria-live="polite"></article></div>
<footer>分数按当前题组有效回执统计，未完成另记。选中某一行的路线可查看其引用，高亮对应客户端返还的原字。规则原型以整段为输入。题目由制题者先给出参照，未经过真实访谈人工裁决。<details><summary>怎样读这份对照</summary>
<p>综合通过要求结论、身份、依据类别和必要段覆盖都符合预设。待核还要求指出哪一端缺证。现行本机提示只评标签。旧末步使用同一份 Codex 直接回执再跑一次实际校验。轻量检查只处理针对性的冲突。线索协作在请求前另附规则命中。报告不调用网络或读取知识库。</p></details></footer>
</main><script>
const groups=__DATA__;
const $=id=>document.getElementById(id);
const el=s=>String(s??"").replaceAll("&","&amp;").replaceAll("<","&lt;").replaceAll(">","&gt;").replaceAll('"',"&quot;");
const names={shipped:"现行本机提示",native:"规则原型",plain:"Codex 直接",old:"直接＋旧末步",check:"直接＋轻量检查",joint:"线索协作",roles:"角色与补问",audit:"Codex 反例复查",peer:"反重力直接"};
const labels={T:"时间分歧",C:"叙述分歧",N:"可并存",R:"执行差异",U:"待核",X:"未获回执"};
const people={S:"同人",D:"异人","?":"未定","-":"—"};
const side={L:"左",R:"右",B:"两端","-":"—"};
let group="main",current="M1a",method="old";
function bad(x){return Object.values(x.ops).some(o=>!["X","U",x.truth.kind].includes(o.kind))}
function held(x){return x.ops.old?.kind==="U"&&x.truth.kind!=="U"}
function result(x,m,o){
 if(o.kind==="X")return ['未完成','warn'];
 if(held(x)&&m==="old")return ['误退','warn'];
 if(o.kind!==x.truth.kind)return o.kind==="U"?["误退","warn"]:["错判","bad"];
 if(m==="shipped")return ["标签符合","muted"];
 if(o.ok)return ["通过","active"];
 return [o.who!==x.truth.who?"身份":o.reason!==x.truth.reason?"理由":o.side!==x.truth.side?"缺口端":"少引","warn"]
}
function summary(){
 const rows=groups[group].rows;
 $("tabs").innerHTML=Object.entries(groups).map(([k,v])=>`<button data-group="${k}" aria-pressed="${k===group}">${v.label}　${v.rows.length}</button>`).join("");
 let cols=Object.keys(rows[0].ops);
 $("scores").innerHTML=cols.filter(k=>k!=="check").map(k=>`<span>${names[k]}${k==="shipped"?" · 仅标签":""}<b>${rows.filter(x=>x.ops[k].ok).length} / ${rows.filter(x=>x.ops[k].kind!=="X").length}</b>${rows.some(x=>x.ops[k].kind==="X")?("另 "+rows.filter(x=>x.ops[k].kind==="X").length+" 题未完成"):""}</span>`).join("");
}
function ref(o){return o.used?.join(" · ")||"—"}
function paint(){
 const f=$("filter").value,t=$("domain").value;
 const choices=groups[group].rows.filter(x=>(t==="全部主题"||t===x.type)&&({"全部题目":true,"旧规则误退":held(x),"错误定论":bad(x),"缺证题":x.truth.kind==="U","判别偏差":Object.values(x.ops).some(o=>!o.ok)})[f]);
 if(!choices.some(x=>x.key===current))current=choices[0]?.key;
 $("count").textContent=choices.length+" 道符合筛选";
 $("list").innerHTML=choices.map(x=>`<button data-id="${x.key}" aria-current="${x.key===current}"><small><span>${x.key}　${x.type}</span><span class="${held(x)?"warn":""}">${held(x)?"旧规则误退":labels[x.truth.kind]}</span></small><strong>${el(x.text.L)}</strong></button>`).join("");
 const x=choices.find(y=>y.key===current);
 if(!x){$("case").innerHTML='<p class="no">这组没有符合条件的题目。可切换主题或筛选项。</p>';return}
 if(!x.ops[method])method="plain";
 const picked=x.ops[method];
 const quote=k=>{let s=x.text[k],q=picked.spans?.[k];if(!q)return el(s);
 let a=Array.from(s);return el(a.slice(0,q[0]).join(""))+"<mark>"+el(a.slice(...q).join(""))+"</mark>"+el(a.slice(q[1]).join(""))};
 const cols=["L","R"].map(c=>`<section><small>${side[c]}侧主引 · ${x.type==="政策"&&c==="L"?"模拟条款":"访谈"}</small><p>${quote(c)}</p>${Object.keys(x.text).filter(k=>k.startsWith(c)&&k!==c).map(k=>`<div class="aux"><small class="${picked.used?.includes(k)?"active":""}">${k}　${picked.used?.includes(k)?(picked.spans?"已引":"已用"):"未引"}</small><p>${quote(k)}</p></div>`).join("")}</section>`).join("");
 const table=(k,o)=>{const [txt,color]=result(x,k,o);return `<tr class="${k===method?"selected":""}"><td>${k?`<button data-arm="${k}">${names[k]}</button>`:"预设参照"}</td><td>${labels[o.kind]}</td><td>${o.disagree?"原判 · ":""}${el(o.reason||"—")}</td><td>${people[o.who]||"—"}</td><td>${side[o.side]||"—"}</td><td>${el(ref(o))}</td><td class="${color}">${k?txt:"—"}</td></tr>`};
 let why=picked.why||picked.issues?.join("。")||"高亮只核对逐字位置。需结合整句检查否定、问句和例外所指。";
 $("case").innerHTML=`<div class="bar"><h2>${x.key}　${x.type}</h2><small>正在查看　${names[method]}</small></div>
 <div class="quotes">${cols}</div><p class="ref">${el(why)}</p><p class="detail">${x.ops.old?.disagree?"直接意见与旧规则不一致，原结果转待核。原判断仍可查看。":"点击路线名称，核对每份意见用到了哪句话。"}</p><div class="scroller"><table><thead><tr><th>路线</th><th>结论</th><th>依据</th><th>身份</th><th>缺口</th><th>补证</th><th>核对</th></tr></thead><tbody>${table("",x.truth)}${Object.entries(x.ops).map(([k,o])=>table(k,o)).join("")}</tbody></table></div>`;
}
document.addEventListener("click",ev=>{const b=ev.target.closest("button");if(!b)return;const d=b.dataset;if(d.group){group=d.group;current="";method=group==="challenge"||group==="silent"?"plain":"old";$("domain").selectedIndex=0;$("filter").selectedIndex=0;summary()}if(d.id)current=d.id;if(d.arm)method=d.arm;paint()});
$("domain").onchange=$("filter").onchange=()=>{current="";paint()};summary();paint();
</script></body></html>
