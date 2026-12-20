<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none';style-src 'unsafe-inline';script-src 'unsafe-inline';base-uri 'none';form-action 'none'">
<title>PaperRAG · 跨访谈语义对照</title>
<style>
*{box-sizing:border-box}body{font:15px/1.65 system-ui,"PingFang SC",sans-serif;color:#222d2b;background:#f7f7f4;margin:0}main{max-width:1190px;margin:auto;padding:34px 4vw 60px}
header,nav,section,.quotes,.results{display:flex;gap:14px}header,nav{align-items:center;flex-wrap:wrap}header{justify-content:space-between}
h1{margin:0;font-size:28px;letter-spacing:-.5px}h2{font-size:19px;margin:0 0 12px}h3{font-size:15px;margin:21px 0 8px}
p{margin:6px 0 12px}small,.hint{font-size:13px;color:#516360}
button,select{font:inherit;border:1px solid #d2dbd7;border-radius:6px;color:inherit;padding:6px 10px;background:white;cursor:pointer;max-width:100%}
button:hover,button:focus-visible,select:focus-visible{outline:2px solid #12756e}
label{font-size:13px}label select{margin-left:6px;font-size:14px}
nav{margin:19px 0 12px}section{margin-top:16px}aside{width:235px;flex-shrink:0;max-height:69vh;overflow:auto}
aside button{border:none;background:transparent;text-align:left;width:100%;display:block;padding:9px 8px;font-size:14px;margin-bottom:3px}
aside button.active{background:#dcece6;color:#00594f;font-weight:600}aside span{display:block;overflow:hidden;white-space:nowrap;text-overflow:ellipsis}
article{background:white;padding:24px;min-width:0;flex:1;border:1px solid #e1e5e1;border-radius:10px}
.results{border-top:2px solid #126961;background:#fff;gap:0;flex-wrap:wrap}
.results div{flex:auto;min-width:120px;border-right:1px solid #e1e5e1;padding:9px 14px}
.results strong{font-size:22px;color:#105d54;display:block;font-variant-numeric:tabular-nums}
.quotes div{background:#f7f7f2;border-left:3px solid #b2c5bc;padding:9px 12px;width:50%;overflow-wrap:anywhere}
table{border-collapse:collapse;width:100%;text-align:left;font-size:14px}th{font-weight:500;color:#63736c}td,th{padding:8px 6px;border-bottom:1px solid #e7ebe9}
.yes{color:#006959}.no{color:#a04915}
code{font:12px monospace;background:#e7f0ec;border-radius:3px;padding:3px;color:#315e53}
@media(max-width:760px){main{padding:18px 14px}section,.quotes{display:block}aside{width:100%;max-height:150px;margin-bottom:12px}.quotes div{width:auto;margin-bottom:6px}article{padding:12px}td,th{font-size:12px;padding:6px 3px;overflow-wrap:anywhere}td:first-child{width:20%}.results div{min-width:100px;padding:6px 10px}.results strong{font-size:18px}h1{font-size:23px}nav{gap:7px}}
</style></head><body><main>
<header><h1>跨访谈语义判别对照</h1><small>PaperRAG　·　离线回放　/　仅合成材料</small></header>
<p class="hint">对读两端原话，检查补证如何改变意见。下方计数是通过综合核对的题数。原生路线在短名单内选证，助手与两种协作使用同一份回执。</p>
<nav>
<label>材料<select id="data"><option value="main/full">主试 · 全文</option><option value="main/even">主试 · 节选</option><option value="far/full">远距长稿 · 全文</option><option value="far/even">远距长稿 · 节选</option><option value="contrast/equal">七类新题 · 同证据</option><option value="held/equal">本轮留出 · 旧回执</option><option value="transfer/full">后编题 · 全文</option><option value="transfer/even">后编题 · 节选</option></select></label>
<label>比较<select id="filter"><option value="all">全部</option><option value="up">窄规则改善</option><option value="down">窄规则退化</option><option value="defer">可判却待核</option><option value="sure">缺证仍确定</option><option value="gap">预设待核</option></select></label>
<label id="family" hidden>类别<select id="type"><option value="">全部</option></select></label>
<small id="num" aria-live="polite"></small></nav>
<div class="results" id="scores"></div><p id="scope" class="hint"></p>
<section><aside id="list" aria-label="题目"></aside><article id="detail"></article></section>
</main><script>
const groups=__DATA__;
const el=id=>document.getElementById(id), safe=t=>String(t).replaceAll("&","&amp;").replaceAll("<","&lt;").replaceAll(">","&gt;");
const modes=["原生基线","原生原型","Agent 原判","现行协作复算","窄规则协作"];
const label={N:"可并存",T:"时间分歧",R:"规定与行为",C:"叙述分歧",U:"待核",A:"机构名称",V:"异写"};
const families={Q:"实物单位",B:"每户与合计",C:"全称与反例",P:"政策与缺页",S:"事件阶段",I:"身份与任职",H:"间接保管"};
const side={L:"左",R:"右",B:"两侧"},gap=g=>g[0]==="-"?"":(" · "+side[g[0]]+" / "+g[1]);
Object.entries(families).forEach(([k,n])=>el("type").add(new Option(n,k)));
function show(r,i){
 for(let b of el("list").children)b.classList.toggle("active",Number(b.dataset.i)===i);
 el("detail").innerHTML="<h2>"+safe(r.key)+"　预设为"+label[r.kind]+safe(gap(r.gap))+"</h2>"+
 '<div class="quotes">'+r.quotes.map((t,j)=>"<div><small>"+["左","右"][j]+" · "+r.media[j]+"</small><br>"+safe(t)+"</div>").join("")+"</div>"+
 "<h3>选用的依据与结果</h3><table><thead><tr><th>方式</th><th>判断</th><th>补证号</th><th>综合</th></tr></thead><tbody>"+
 r.votes.map(([v,ok,ids,g,why],n)=>"<tr><td>"+modes[n]+"</td><td>"+label[v]+safe(gap(g))+"<br><small>"+safe(why)+"</small></td><td>"+safe(ids.join(" / ")||"无")+"</td><td class="+(ok?"yes>通过":"no>未通过")+"</td></tr>").join("")+"</tbody></table>"+
 "<h3>预设必要段和各路线引用段的并集</h3>"+
 (r.refs.map(([id,s,t,req])=>"<p><code>"+safe(id)+"</code>　"+["左","右"][s]+(req?" · 预设依据":" · 其他引用")+"　"+safe(t)+"</p>").join("")||'<small>没有引用额外段落。</small>')+
 '<p class="hint">预设依据用于事后对照，未提供给判读程序。旧回执按段号核对，不还原未留存的短引范围。编号仅在本题内有效。</p>';
}
function render(){
 const k=el("data").value,novel=k.startsWith("contrast"),f=el("filter").value;el("family").hidden=!novel;
 const rows=groups[k].filter(r=>(!novel||!el("type").value||el("type").value===r.group)&&
 ({all:true,up:r.votes[4][1]&&!r.votes[3][1],down:!r.votes[4][1]&&r.votes[3][1],defer:r.kind!=="U"&&r.votes[4][0]==="U",sure:r.kind==="U"&&r.votes[4][0]!=="U",gap:r.kind==="U"})[f]);
 el("num").textContent="显示 "+rows.length+" / "+groups[k].length+" 题";
 el("scope").textContent=novel?"同一侧栏编题和判读，仅用于对照。同一设问的三个版本只改变一处补证。":k.startsWith("held")||k.startsWith("far")?"本组按标签与预设证据集合评分。旧协议未留存缺项端别。":"可判时需标签正确且引齐必要段。缺证时需标签、端别与条件均正确。";
 el("scores").innerHTML=modes.map((m,i)=>"<div>"+m+"<strong>"+(rows.length?rows.filter(r=>r.votes[i][1]).length+" / "+rows.length:"—")+"</strong></div>").join("");
 el("list").replaceChildren();
 rows.forEach((r,i)=>{let b=document.createElement("button");b.dataset.i=i;b.innerHTML=safe(r.key)+"　"+(novel?families[r.group]:label[r.kind])+"<span>"+safe(r.quotes[0])+"</span>";b.onclick=()=>show(r,i);el("list").append(b)});
 el("list").scrollTop=0;
 if(rows.length)show(rows[0],0);else el("detail").textContent="此范围没有符合条件的题目。";
}
for(const k of ["filter","type","data"])el(k).onchange=render;render()
</script></body></html>
