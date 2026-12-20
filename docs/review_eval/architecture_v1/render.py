"""Render the saved, fully synthetic trial as a self-contained offline report."""
import json
from .protocol import ROOT, read

PAGE = r"""<!doctype html>
<html lang="zh-CN"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<title>访谈稿清洗评测 · 四种评审架构</title>
<style>
:root{--paper:#f7f5f0;--ink:#1c1917;--muted:#635e57;--blue:#305777;--warm:#923913;--line:#dedad2;--green:#096858;--tint:#eaf1f5}
*{box-sizing:border-box}
body{margin:0;color:var(--ink);background:var(--paper);font:14px/1.6 -apple-system,"PingFang SC","Microsoft YaHei",sans-serif;font-variant-numeric:tabular-nums}
main{max-width:1160px;margin:auto;padding:26px 32px 70px}
header,.row{display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:10px}
h1{font-size:24px;margin:8px 0} h2{font-size:17px;margin:8px 0}
small,header,.note{color:var(--muted);font-size:13px}
p{margin:6px 0 12px}
button,input,select{font:inherit;color:inherit;border:1px solid #aca89f;background:white;border-radius:6px;padding:5px 10px;max-width:100%;min-width:0}
button,select,summary{cursor:pointer}
button:hover{background:var(--tint)}button:focus-visible,input:focus-visible,select:focus-visible,summary:focus-visible{outline:2px solid var(--blue);outline-offset:2px}
button[aria-pressed=true]{background:var(--blue);border-color:var(--blue);color:white}
.bar{display:flex;gap:7px;flex-wrap:wrap;align-items:center;margin:10px 0}
#finding{border-left:3px solid var(--green);padding:5px 14px;margin:12px 0;color:#204f48;background:#ebf2ee}
.box{background:white;border:1px solid var(--line);border-radius:10px;overflow:hidden}
table{width:100%;border-collapse:collapse;text-align:right}
th,td{padding:9px 14px;vertical-align:middle;border-bottom:1px solid var(--line)}
th{font-weight:500;color:var(--muted);background:#f1efe9}
tr:last-child td{border-bottom:0}td:first-child,th:first-child{text-align:left}td:first-child{font-weight:600}td:nth-child(2){color:var(--blue);font-weight:600}
#options{margin-top:16px}#explore{display:grid;grid-template-columns:32% 1fr}
#list{overflow:auto;max-height:570px;border-right:1px solid var(--line)}
#list button{width:100%;text-align:left;border:0;border-radius:0;padding:12px 15px;border-bottom:1px solid var(--line)}
#list button.on{background:var(--tint);box-shadow:inset 3px 0 var(--blue)}
#list button:focus-visible{outline-offset:-2px}
#list span{display:block;text-overflow:ellipsis;white-space:nowrap;overflow:hidden}
#detail{padding:16px 21px;min-width:0;overflow-wrap:anywhere}
#detail .quote{font:16px/1.75 "Songti SC",serif}
#detail .field{display:grid;grid-template-columns:60px 1fr;margin:8px 0;gap:8px}
#detail .key{color:var(--muted);font-size:13px}
#detail section{border-top:1px solid var(--line);margin-top:14px;padding-top:10px}
#detail .vote{display:grid;grid-template-columns:115px 1fr;gap:10px;margin:6px 0}
.bad{color:var(--warm);font-weight:600}
code{color:var(--blue);font:13px/1.5 monospace}
hr{border:0;border-top:1px solid var(--line);margin:18px 0}
summary{color:var(--blue)}
@media(max-width:790px){main{padding:16px}th,td{padding:7px 5px;font-size:12px}#explore{grid-template-columns:1fr}#list{max-height:175px;border-bottom:1px solid var(--line);border-right:0}#detail{padding:14px}.row{gap:4px}}
@media(max-width:540px){main{padding:12px}#detail .vote{grid-template-columns:88px 1fr}h1{font-size:20px}#matrix{overflow-x:auto}table{min-width:490px}}
</style></head>
<body><main>
<header><strong>PaperRAG　/　访谈清洗研究</strong><span>2026 年 12 月 20 日　·　合成文本　·　离线回放</span></header>
<h1>哪种评审能发现访谈原话被改坏？</h1>
<p class="note">比较评审器能否识别问题。题目有预设答案，无真实录音和独立人工双标。模型判得对，不代表能把真实访谈改对。</p>
<div class="row"><div class="bar" id="sets"><button data-set="主试验">主试验 160</button><button data-set="压力试验">压力试验 48</button><button data-set="回放">本机回放 18</button></div>
<div class="bar"><select id="round" aria-label="轮次"><option value="0">首轮</option><option value="1">换序复测</option></select>
<select id="metric" aria-label="指标"><option value="r">命中 / 应检出</option><option value="p">精确率</option><option value="f">F1</option><option value="fn">漏判数</option><option value="fp">误报数</option></select></div></div>
<div id="finding"></div>
<div class="box" id="matrix"><table><thead><tr><th>评审架构</th><th>整段全对</th><th>漏改 M</th><th>过度纠错 O</th><th>原话损伤 P</th><th>模型段次</th></tr></thead><tbody id="body"></tbody></table></div>
<p class="note">P 是 O 中损害原意或关键互动线索的部分。每段可能有多个标签。整段全对要求标签集合完全一致。模型段次含复核，未计本机规则。</p>
<details><summary>查看试验配置与限制</summary>
<p>单模型为 GPT-6.3-Astra（Codex 指定）。交叉评审由它与 Claude Opus 5.5 独立评审，分歧交 Claude Sonnet 5.5 后按标签多数决定。混合评测先看规则与 GPT，两者不一致、GPT 低把握或核听锁定串冲突时由 Opus 另行复核。锁定冲突仍保留。单独列出的 Opus 盲判只作敏感性检查。</p>
<p>主试验为 28 组虚构题，另加 24 对压力题。回放假设采纳本机规则针对 18 段旧样例提出的全部忠实正文改动。两轮不当成两批独立样本。H / L 为模型自报把握，不代表校准概率。规则无把握等级。</p></details>
<div class="row" id="options"><h2>逐条核对　<small id="count"></small></h2>
<div class="bar"><input type="search" id="search" placeholder="搜编号、原话或主题" aria-label="搜编号、原话或主题">
<select id="mode" aria-label="筛选题目"><option value="all">全部题目</option><option value="diff">四种架构有分歧</option><option value="miss">有模型方案判错</option><option value="risk">遗漏原话损伤</option><option value="over">未检出过度纠错</option><option value="leak">未发现漏改</option><option value="false">无问题却被告警</option><option value="flip">两轮结论不同</option></select></div></div>
<div id="explore" class="box"><div id="list"></div><article id="detail" aria-live="polite"></article></div>
</main>
<script id="data" type="application/json">__DATA__</script>
<script>
const $=id=>document.getElementById(id),db=JSON.parse($('data').textContent),names={R:"纯规则",S:"单模型",X:"多模型交叉",H:"混合评测",B:"附 · Opus 盲判"};
const explain={M:"漏改",O:"过度纠错",P:"原话损伤",N:"无问题"};
const tag=s=>s.split("").map(k=>explain[k]).join("、");
const esc=s=>String(s).replaceAll("&","&amp;").replaceAll("<","&lt;").replaceAll(">","&gt;").replaceAll('"',"&quot;");
const fmt=n=>n==null?"—":(100*n).toFixed(1)+"%";
let group="主试验",selected="1808",round=0;
function match(item){
 if(!(group==="主试验"?["基础","辨析"]:group==="压力试验"?["换语境","长段"]:["回放"]).includes(item.split))return false;
 if(![item.id,item.source,item.candidate,item.group,item.context].join(" ").includes($("search").value.trim()))return false;
 const p=item.rounds[round].pred,v=["R","S","X","H"].map(k=>p[k]);
 switch($("mode").value){
 case "diff":return new Set(v).size>1;
 case "miss":return v.slice(1).some(t=>t!==item.tag);
 case "flip":return Object.keys(names).some(k=>item.rounds[0].pred[k]!==item.rounds[1].pred[k]);
 case "false":return item.tag==="N"&&v.some(t=>t!=="N");
 case "risk":case "over":case "leak":{let k={risk:"P",over:"O",leak:"M"}[$("mode").value];return item.tag.includes(k)&&v.some(t=>!t.includes(k));}
 default:return true;
 }
}
function show(item){
 const run=item.rounds[round], p=run.pred;
 const field=(k,v,q=false)=>`<div class="field"><span class="key">${k}</span><span class="${q?"quote":""}">${esc(v)}</span></div>`;
 $("detail").innerHTML=`<div class="row"><strong>${esc(item.group)} · ${esc(item.split)}</strong><code>#${item.id}</code></div>`
 +field("语境",item.context)+field("原稿",item.source,true)+field("候选稿",item.candidate||"〔删空〕",true)
 +(item.anchor?field("锁定串",item.anchor):"")+field("预设答案",tag(item.tag))+(item.context!==item.why?field("预设依据",item.why):"")+
 "<section>"+Object.entries(names).map(([m,n])=>`<div class="vote"><span>${n}</span><span class="${p[m]===item.tag?"":"bad"}">${tag(p[m])}${p[m]===item.tag?"":" · 与预设不同"}</span></div>`).join("")+
 "</section><section><strong>实际返回的短评</strong>"+Object.entries(run.evidence).map(([m,v])=>`<div class="vote"><small>${({A:"GPT",B:"Opus",R:"本机规则",C:"Sonnet 裁决",H:"Opus 复核"})[m]} ${m==="R"?"":v[1]}</small><span>${esc(v[2])}</span></div>`).join("")+"</section>";
 document.querySelectorAll('#list button').forEach(b=>b.classList.toggle("on",b.dataset.id===item.id));
}
function refresh(){
 round=+$("round").value;
 const field=$("metric").value, stat=db.metrics[group].rounds[round];
 for(const b of $("sets").children)b.setAttribute("aria-pressed",String(b.dataset.set===group));
 $("finding").textContent=({"主试验":"单模型与交叉评审两轮均与全部预设标签一致。主试验线索较明确，不能据此判断两者在真实访谈中等效。","压力试验":"看 #26461。三个含模型的主方案都标出了“吗／嘛”的漏改，同时漏判了新增问号对原话语气的影响。","回放":"本机规则回查自身给出的改动时未发出任何告警，漏掉 3 段漏改和 3 段过度纠错。此组只作机制检查。"})[group];
 $("body").innerHTML=Object.keys(names).map(k=>{
  const row=stat[k];
  const value=j=>field==="r"?row[j].tp+" / "+(row[j].tp+row[j].fn):field==="fn"||field==="fp"?row[j][field]:fmt(row[j][field]);
  return `<tr><td>${names[k]}</td><td>${row.exact} / ${row.n}</td>${["M","O","P"].map(j=>"<td>"+value(j)+"</td>").join("")}<td>${row.judgments}</td></tr>`;
 }).join("");
 const rows=db.audit.filter(match);
 $("count").textContent=rows.length+" 条";
 const list=$("list"); list.replaceChildren();
 if(!rows.length){$("detail").textContent="没有匹配项。请调整筛选或清空搜索。";return;}
 for(const item of rows){
  const b=document.createElement("button"); b.dataset.id=item.id;
  b.innerHTML=`<small>#${item.id} · ${esc(item.group)}</small><span>${esc(item.source)}</span>`;
  b.onclick=()=>{selected=item.id; show(item);};list.appendChild(b);
 }
 const row=rows.find(x=>x.id===selected)||rows[0];
 selected=row.id;show(row);
 list.scrollTop=Math.max(0,list.querySelector(".on").offsetTop-list.firstChild.offsetTop-60);
}
for(const el of $("sets").children)el.onclick=()=>{
 group=el.dataset.set;selected=({"主试验":"1808","压力试验":"26461","回放":db.audit[163].id})[group];
 $("search").value="";$("mode").value="all";refresh();
};
for(const k of ["round","metric","mode","search"])$(k).oninput=refresh;
refresh();
</script></body></html>"""


def main():
    pack = {"metrics": read("metrics.json")["metrics"], "audit": read("audit.json")}
    data = json.dumps(pack, ensure_ascii=False, separators=(",", ":")).replace("<",r"\u003c")
    (ROOT / "report.html").write_text(PAGE.replace("__DATA__",data), encoding="utf8")


if __name__=="__main__":
    main()
