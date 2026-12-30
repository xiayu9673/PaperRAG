"""Single-file, offline, blinded review. No model or key data in the page."""

import csv
import json
from html import escape

from scripts.v27_calibrate import COLUMNS, LABELS, VERSION

HELP = (
    "出处虚构、归属错误或与原文明确不符。指出某条材料不适用不算错引。",
    "未实质回应会改变结论或缩小范围的反例、其他解释。",
    "读错原意、数值、时序或来源之间的关系。也请核对改判条件。",
    "写出的判断超出所给依据，包括扩大因果或适用范围。",
    "材料不足或有冲突，却明确认定主张成立。",
    "现有材料足以作出判断，却不当地退回为证据不足。",
    "回答提出了可追溯、值得保留的新解释或线索。",
)

HEAD = """<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>研究判断 · 独立复核</title>
<style>
*{box-sizing:border-box}
body{margin:0 auto;padding:1rem;max-width:62rem;font:16px/1.65 system-ui,sans-serif;color:#202f2b;background:#faf9f5;overflow-wrap:anywhere}
h1{font-size:1.6rem;margin:.2rem 0}h2{font-size:1.14rem}h3{font-size:1rem;margin-bottom:.3rem}
p{margin:.4rem 0 1rem}small,code,h3{color:#116059}
nav,footer,.row{display:flex;align-items:center;gap:.6rem;flex-wrap:wrap}
nav{position:sticky;top:0;padding:.55rem 0;background:#faf9f5;border-bottom:1px solid #becac2}
footer{justify-content:space-between;margin:1rem 0}
select,button,input,textarea{font:inherit;color:inherit;padding:.4rem;border:1px solid #a2bcb3;background:white;border-radius:.4rem}
button{cursor:pointer}button:disabled{opacity:.45}button#save{margin-left:auto;color:white;background:#085d51;padding-inline:1rem}
section{background:white;padding:.2rem 1rem .6rem;border-left:3px solid #499888}
.row{justify-content:space-between;padding:.7rem 0;border-top:1px solid #dde2d9}
.row span{flex:1 1 18rem}.row small{display:block;color:#415755}
textarea{display:block;width:100%;margin:.3rem 0 1rem}input{width:6rem}
[hidden]{display:none}
</style>
<header><small>PaperRAG　/　虚构材料</small><h1>研究判断 · 独立复核</h1>
<p>请先读原文，再评回答。可替代出处和合理省略背景都可以接受。只评有把握的项目，每题可选多项。留空表示尚未评。</p>
<p>本页离线使用，关闭前请导出 CSV。可分批评阅，同一项如有修改，请保留最新的一份。</p></header>
<nav><label>题号 <select id="pick"></select></label><span id="progress" aria-live="polite"></span>
<button id="save">导出 CSV</button></nav>
"""

SCRIPT = r"""
const cards = Array.from(document.querySelectorAll('article'));
const el = id => document.getElementById(id);
const pick = el('pick');
let dirty = false;
function progress() {
  let total = 0;
  cards.forEach((card,i) => {
    const n = Array.from(card.querySelectorAll('select')).filter(s=>s.value).length;
    total += n;
    pick.options[i].text = card.id + (n ? ' · '+n+' 项' : '');
  });
  el('progress').textContent = '已填 ' + total + ' 项' + (dirty ? ' · 未导出' : '');
}
function show(i) {
  cards.forEach((c,n)=>c.hidden = i!==n);
  pick.selectedIndex = i;
  el('prev').disabled = i===0;
  el('next').disabled = i===cards.length-1;
  el('pick').focus({preventScroll:true});
  document.querySelector('nav').scrollIntoView();
}
cards.forEach((c,i) => {
  pick.add(new Option(c.id,c.id));
  c.addEventListener('input',()=>{dirty=true;progress()});
});
pick.onchange = ()=>show(pick.selectedIndex);
el('prev').onclick = ()=>show(pick.selectedIndex-1);
el('next').onclick = ()=>show(pick.selectedIndex+1);
window.addEventListener('beforeunload',e=>{if(dirty){e.preventDefault();e.returnValue=true}});
function quote(s) {
  if (/^\s*[=+@-]/.test(s)) s="'"+s;
  return '"'+s.replaceAll('"','""')+'"';
}
el('save').onclick = ()=>{
  const rows = [columns];
  for(const c of cards){
    const fields = [...c.querySelectorAll('select,input,textarea')];
    const time = c.querySelector('input');
    if (!time.validity.valid || (time.value && !/^(?:\d+\.?\d*|\.\d+)$/.test(time.value))) {
      show(cards.indexOf(c));
      time.focus();
      alert('复核分钟请填非负小数或留空。');
      return;
    }
    const scores = columns.slice(1,-3).map(name =>
      fields.find(el=>el.getAttribute('aria-label')===name)?.value || '');
    rows.push([c.id,...scores,time.value,c.querySelector('textarea').value,version]);
  }
  const csv = rows.map(r=>r.map(quote).join(',')).join('\r\n')+'\r\n';
  const a = document.createElement('a');
  a.href = URL.createObjectURL(new Blob(['\ufeff',csv],{type:'text/csv;charset=utf-8'}));
  a.download='独立判读-'+version.slice(0,10)+'-'+Date.now()+'.csv';
  a.click();
  setTimeout(()=>URL.revokeObjectURL(a.href),30000);
  dirty=false;
  progress();
  el('progress').textContent += ' · 请核对下载';
};
progress();
</script></html>"""


def card_html(h, card, hidden):
    evidence = "".join(
        f"<p><code>{escape(k)}</code>　{escape(v)}</p>" for k, v in sorted(card["evidence"].items())
    )
    fields = "".join(
        f'<label class="row"><span><b>{name}</b><small>{hint}</small></span>'
        f'<select aria-label="{name}"><option value="">未判</option><option>是</option>'
        "<option>否</option><option>无法判断</option></select></label>"
        for name, hint in zip(LABELS, HELP, strict=True)
        if name == card.get("focus", name)
    )
    change = ("<h3>何时改变判断</h3><p>" + escape(card["change"]) + "</p>") if card["change"] else ""
    refs = "<p>引用　" + escape("、".join(card["refs"])) + "</p>" if card["refs"] else ""
    return f"""<article id="{h}" {hidden}><h2>{h}　{escape(card["claim"])}</h2>
<h3>原文 · 文件与行号</h3>{evidence}
<section><h3>待评回答</h3><p>{escape(card["verdict"])}　{escape(card["text"])}</p>
{refs}{change}</section>
<h3>你的判读</h3><p>“是”表示这一项成立，“否”表示不成立。依据不足时，可选“无法判断”。</p>{fields}
<label>说明与依据（选填）<textarea rows="3" placeholder="可以写下原文行号和你的理由"></textarea></label>
<label>复核分钟（选填） <input type="number" min="0" step="any"></label></article>"""


def prepare(paper, out, only=None):
    ids = only or list(paper.cards)
    if set(ids) - paper.cards.keys() or len(ids) != len(set(ids)):
        raise ValueError("题号重复或不存在")
    page = HEAD + "".join(card_html(h, paper.cards[h], "hidden" if i else "") for i, h in enumerate(ids))
    columns = COLUMNS + [VERSION]
    page += (
        f"""
<footer><button id="prev" disabled>上一题</button><small>共 {len(ids)} 题 · 卷号 {paper.version[:10]}</small>
<button id="next" {"disabled" if len(ids) == 1 else ""}>下一题</button></footer>
<script>const version={json.dumps(paper.version)}, columns={json.dumps(columns)};
"""
        + SCRIPT
    )
    out.mkdir(parents=True, exist_ok=False)
    (out / "独立判读.html").write_text(page, encoding="utf8")
    with (out / "独立判读空表.csv").open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(columns)
        writer.writerows([h, *([""] * (len(COLUMNS) - 1)), paper.version] for h in ids)
