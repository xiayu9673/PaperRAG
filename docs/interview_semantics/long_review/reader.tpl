<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none';script-src 'unsafe-inline';style-src 'unsafe-inline';base-uri 'none';form-action 'none'">
<title>跨访谈长稿复核 · 五项偏差</title>
<style>
:root{--bg:#f7f5f0;--ink:#262b29;--dim:#645f56;--edge:#dcd8cd;--paper:white;--green:#12665d;--mint:#e3f0eb;--rust:#975117}
*{box-sizing:border-box}body{background:var(--bg);color:var(--ink);font:15px/1.65 system-ui,"PingFang SC",sans-serif;max-width:1150px;margin:auto;padding:25px;overflow-wrap:anywhere;font-variant-numeric:tabular-nums}
h1,h2,p{margin:0}h1{font:600 30px/1.6 "Songti SC",serif}h2{font-size:18px}small,footer{font-size:13px;color:var(--dim)}
header b{color:var(--green);letter-spacing:.1em;font-size:13px}nav,.bar,.pick{display:flex;align-items:center;gap:8px;flex-wrap:wrap}
nav{border-top:1px solid var(--edge);margin:17px 0 14px;padding-top:14px}button,select{font:inherit;color:inherit;cursor:pointer;border:1px solid var(--edge);border-radius:6px;padding:6px 12px;background:var(--paper);max-width:100%}
button[aria-pressed=true]{background:var(--green);color:white;border-color:var(--green)}:focus-visible{outline:3px solid #3b668c;outline-offset:3px}
main{border:1px solid var(--edge);background:var(--paper);padding:19px 22px;border-radius:10px}
.bar,.pick{justify-content:space-between}.pair{display:grid;grid-template-columns:1fr 1fr;gap:1px;margin:16px 0}
section{background:var(--bg);padding:15px 17px;min-width:0}section+section{background:var(--mint)}article{font:500 18px/1.7 "Songti SC",serif;margin:6px 0}
.cue{border-top:1px solid var(--edge);margin-top:14px;padding-top:9px}.read{display:grid;grid-template-columns:130px 148px minmax(0,1fr);padding:11px 0;border-top:1px solid var(--edge);gap:10px}.read span{font-size:14px}.ok{color:var(--green)}.different{color:var(--rust)}.pick{margin:12px 0}select{flex:1;min-width:150px}summary{cursor:pointer;color:var(--green);margin-top:10px}footer{margin-top:14px}#note{margin:8px 0 14px}details p{margin:9px 0}
@media(max-width:720px){body,main{padding:13px}.pair{grid-template-columns:1fr}.read{grid-template-columns:1fr 1fr;gap:3px}.read span{grid-column:1/-1}h1{font-size:25px}button{padding:6px 9px}select{flex-basis:100%}}
</style>
<header><b>PAPERRAG　/　长稿复核</b><h1>五项偏差，补证后怎样判断</h1><p>6 份合成访谈 · 2 份模拟政策 · 25 对难例。所有文字均为虚构，未使用人工终稿。</p><p id="stats"></p></header>
<nav id="groups" aria-label="选择问题"></nav>
<div class="pick"><select id="case" aria-label="选择题目"></select><button id="previous">上一对</button><button id="next">下一对</button></div>
<main>
<div class="bar"><h2 id="heading"></h2><b id="gold" class="ok"></b></div>
<div class="pair" id="pair"></div><div id="scores"></div>
<div class="bar"><b>能否找到两段指定依据</b><div id="modes"></div></div>
<p id="note"></p><small>切换布局只改变下方取证统计。上方判断固定展示原始初筛，以及通过本机接口依次关联指定左、右补证时的结果。目录可选不等于已经读到。</small>
<details id="alternates"><summary>查看措辞对照</summary><div id="examples"></div></details>
</main>
<footer>未提示可能来自检索或判断遗漏。初筛按无提示计入无需报警的对照；明确待核另计。自动选段使用原有两条名额，建议回读最多六条。模拟撤权布局只测可见范围，页面为完整虚构题库的离线复核副本，不能借此判断真实访谈准确率。</footer>
<script type="application/json" id="data">@@DATA@@</script><script>
"use strict";
const $=id=>document.getElementById(id),data=JSON.parse($("data").textContent),labels={N:"可并存或排除",U:"待核",R:"制度与执行",C:"叙述分歧",T:"时间分歧",A:"机构异称",V:"名称异写"};
const esc=x=>String(x).replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
let family="身份与退休",current=0,mode="near",list=[];
function menu(id,options,active,handler){
 const node=$(id);node.replaceChildren();Object.entries(options).forEach(([k,title])=>{const b=document.createElement('button');b.textContent=title;b.setAttribute("aria-pressed",String(active===k));b.onclick=()=>{handler(k);node.querySelector('[aria-pressed=true]')?.focus({preventScroll:true})};node.append(b)})}
function choose(name){family=name;current=0;list=data.rows.filter(r=>r.family===name);
 menu("groups",Object.fromEntries(data.rows.map(r=>[r.family,r.family])),family,choose);
 $("case").replaceChildren(...list.map((r,i)=>new Option((i?"变体 "+i:"原错例")+"　"+r.primary[0],i)));draw()}
function draw(){
 const r=list[current];$("case").value=current;$("heading").textContent=r.key+"　"+r.family;$("gold").textContent="预设参照　"+labels[r.gold];
 $("pair").innerHTML=r.primary.map((s,i)=>'<section><small>'+(i?(r.policy?'右侧政策':'右侧访谈'):'左侧访谈')+' · '+esc(r.where[i])+'</small><article>'+esc(s)+'</article><div class="cue"><small>指定补证</small><p>'+esc(r.support[i])+'</p></div></section>').join("");
 const scores=[["本机初筛",r.screen.join("+")||"-",r.before],["只关联左侧",r.change.left.kind,r.change.left.why],["两侧都关联",r.change.both.kind,r.change.both.why]];
 $("scores").innerHTML=scores.map(([t,k,why])=>'<div class="read"><strong>'+t+'</strong><b class="'+((k==="-"?"N":k)===r.gold?"ok":"different")+'">'+(k==="-"?"未提示":k.split("+").map(z=>labels[z]).join("、"))+'</b><span>'+esc(why)+'</span></div>').join("");
 menu("modes",{near:"相邻",far:"远距",withheld:"不选右侧补证"},mode,k=>{mode=k;draw()});
 const a=r.access[mode],s=x=>x.length===2?"两侧都在":x.length===1?x[0]==="L"?"仅左":"仅右":"均未包含";
 $("note").textContent=(mode==="withheld"?"右侧未获准":("距主句 "+a.distance.join(" / ")+" 段"))+"　·　自动带入 "+s(a.bounded)+"　·　可选目录 "+s(a.directory)+"　·　建议回读 "+s(a.suggestions);
 $("alternates").hidden=!r.wording.length;$("examples").innerHTML=r.wording.map((q,i)=>'<p><b>'+(i?"措辞 "+i:"原句")+'</b>　'+esc(q.body.join(" ／ "))+'　<strong>'+esc(q.labels.map(k=>labels[k]).join("、")||"未提示")+'</strong></p>').join("")
}
$("stats").textContent="与预设严格一致的对数　初筛 "+data.stats[0]+"　·　只关联一侧 "+data.stats[1]+"　·　两侧都关联 "+data.stats[2];
$("case").onchange=e=>{current=Number(e.target.value);draw()};
$("next").onclick=()=>{current=(current+1)%list.length;draw()};
$("previous").onclick=()=>{current=(current+list.length-1)%list.length;draw()};
choose(family);
</script></html>
