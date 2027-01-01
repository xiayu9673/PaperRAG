"""Native macOS smoke test with a temporary server, synthetic data and no visible window."""

import platform
import socket
import subprocess
import sys
import threading
import time
from contextlib import closing
from pathlib import Path

import pytest
import uvicorn

from paper_rag.web_server import create_app
from tests.test_page_ocr import NAME, mixed
from tests.test_rag_pipeline import _write_test_config
from tests.test_review_pipeline import make_engine

SCRIPT = """
// Timer polling is throttled in an offscreen WebKit view. Watch the actual DOM
// transition, with the same six-second deadline and the same assertions.
const until = (read, label, timeout=6000)=>new Promise((resolve,reject)=>{
  // Let promise continuations finish attaching the controls' event handlers.
  const channel=new MessageChannel();
  let scheduled=false;
  const schedule=()=>{
    if(!scheduled){scheduled=true;channel.port2.postMessage(null);}
  };
  const observer=new MutationObserver(schedule);
  const timer=setTimeout(()=>{
    cleanup();
    reject(new Error('Timed out '+label+' '+document.querySelector('.ev-error')?.textContent));
  },timeout);
  function cleanup(){
    clearTimeout(timer);
    observer.disconnect();
    document.removeEventListener('focusin',schedule);
    channel.port1.close();
    channel.port2.close();
  }
  function check(){
    scheduled=false;
    const result=read();
    if(result){cleanup();resolve(result);}
  }
  observer.observe(document.body,{subtree:true,childList:true,characterData:true,attributes:true});
  channel.port1.onmessage=check;
  document.addEventListener('focusin',schedule);
  schedule();
});
const wait = (selector, text='')=>until(()=>{
  const el=document.querySelector(selector);
  return el&&!el.disabled&&el.textContent.includes(text)&&el;
},selector);
await wait('#primary-project-select option[value="default"]');
// Adding the optional fifth folder to a legacy project is always explicit.
(await wait('#btn-new-primary-subkb')).click();
(await wait('[data-fill-output]')).click();
const outputField=await wait('#modal-subkb-form input[name="name"]');
if(outputField.value!=='05_阶段学术成果')return 'output template not selected';
(await wait('#btn-create-subkb-submit')).click();
await wait('#primary-tree [data-sub="05_阶段学术成果"]');
await until(()=>!document.querySelector('#modal-subkb-form'),'close template');
(await wait('#btn-new-primary-subkb')).click();
await wait('#modal-subkb-form','无需另建');
if(document.querySelector('[data-fill-output]'))return 'duplicate output template';
(await wait('#modal-subkb-form .btn-ghost')).click();
(await wait('#theory-tree [data-sub=""]')).click();
(await wait('#file-table-body tr[data-rel="田野手册.pdf"]')).click();
(await wait('#btn-page-ocr')).click();
await wait('#po-image img');
await wait('#po-save','确认补扫并入库 3 页');
(await wait('#po-all','取消全选')).click();
const choice=await wait('.po-row input[aria-label="选择第 2 页"]');
choice.click();
(await wait('#po-recognize','仅识别核对')).click();
await wait('#po-message','已识别 1 页');
const edited=await wait('#po-text');
if(!edited.value.includes('河岸'))return 'page OCR not ready';
edited.value='河岸校验原句';edited.dispatchEvent(new Event('input'));
(await wait('#po-save','确认入库 1 页')).click();
await wait('#po-message','已补入 1 页');
if(document.querySelector('dialog.action-dialog[open]'))return 'unexpected confirm dialog';
if(document.querySelector('.page-ocr').scrollWidth>document.querySelector('.page-ocr').clientWidth+1)
  return 'page picker overflow';
(await wait('#po-all','全选待处理')).click();
(await wait('#po-save','确认补扫并入库 2 页')).click();
await until(()=>!document.querySelector('.page-ocr[open]'),'page ocr auto close');
await wait('#drawer-oxr-bar','已补扫 3 页');
(await wait('#btn-scan-proof:not(.hidden)')).click();
const proof=(id,text='')=>wait('.sp-dialog[open] [data-id="'+id+'"]',text);
await wait('.sp-dialog .sp-image img[src]:not([hidden])');
const proofPage=await proof('page');
proofPage.value='2';proofPage.dispatchEvent(new Event('change'));
const proofImage=await wait('.sp-dialog img[alt="PDF 第 2 页原图"]:not([hidden])');
const layer=await proof('layer','按页补扫'), quote=await proof('text');
layer.value='native';layer.dispatchEvent(new Event('change'));
quote.setSelectionRange(0,1);quote.dispatchEvent(new Event('select'));
const box=(await wait('.sp-dialog .sp-mark')).getBoundingClientRect();
proofImage.dispatchEvent(new MouseEvent('click',{clientX:box.left+box.width/2,clientY:box.top+box.height/2}));
if(quote.value.slice(quote.selectionStart,quote.selectionEnd)!=='2025')return 'wrong PDF region';
layer.value='extra';layer.dispatchEvent(new Event('change'));
await proof('precision','仅定位到页');
if(quote.value!=='河岸校验原句'||document.querySelector('.sp-dialog .sp-mark'))return 'wrong OCR layer';
quote.focus();quote.select();
(await proof('add')).click();
await proof('parts','河岸校验原句');
await proof('status','尚未保存');
const saved=await proof('saved');
if(saved.options.length!==1)return 'quotation saved before confirmation';
(await proof('confirm')).click();
await proof('status','已保存核对过的原文和出处');
if(!saved.value||saved.options.length!==2||!saved.selectedOptions[0].text.includes('PDF 第 2 页'))
  return 'wrong saved quotation';
await proof('parts','河岸校验原句');
(await proof('close')).click();
await until(()=>!document.querySelector('.sp-dialog'),'close PDF proof');
(await wait('#btn-drawer-close')).click();
(await wait('#file-table-body tr[data-rel="cargo.pdf"]')).click();
(await wait('#btn-scan-proof:not(.hidden)')).click();
(await proof('tables')).click();
await proof('range','24 / 24');
const cells=document.querySelectorAll('.sp-dialog [data-add]');
cells[0].click();
await wait('.sp-image .sp-mark');
const contextBar=await proof('context','查看表注');
[...contextBar.querySelectorAll('button')].find(b=>b.textContent==='查看表注').click();
await proof('status','对照原页');
await wait('.sp-image.sp-review-region .sp-mark');
(await wait('.sp-dialog [data-id="context"] button','返回原位置')).click();
if(cells[0].getAttribute('aria-pressed')!=='true' || document.querySelector('.sp-review-region'))
  return 'selection lost after inspecting notes';
(await proof('regions','待核')).click();
const area=await wait('.sp-dialog [data-region]');
area.click();
await wait('.sp-image.sp-review-region .sp-mark');
if(!document.querySelector('.sp-dialog [data-id="cells"]').hidden)return 'cells mix with gaps';
(await proof('regions','返回格子')).click();
if(cells[0].getAttribute('aria-pressed')!=='true'||document.querySelector('.sp-review-region'))
  return 'selection or review region retained incorrectly';
cells[1].click();
(await proof('direction')).value='下降';
(await proof('calc')).click();
await proof('answer','与文中方向不符');
if(!document.querySelector('.sp-dialog footer').hidden)return 'table accidentally confirms a quotation';
(await proof('tables')).click();
if((await proof('text')).hidden)return 'source view not restored';
(await proof('close')).click();
await until(()=>!document.querySelector('.sp-dialog'),'close tables');
(await wait('#btn-drawer-close')).click();
(await wait('#file-table-body tr[data-rel="layout.pdf"]')).click();
const tocButton=await wait('.pr-reader [data-pr-action="outline"]');
tocButton.click();
await wait('.pr-reader .pr-outline-body','第二章桥梁与水位观测');
const sections=document.querySelectorAll('.pr-reader .pr-toc-item');
if(sections.length!==7 || !sections[2].textContent.includes('1–2'))return 'wrong title join';
sections[5].click();
await until(()=>document.querySelector('.pr-page-input')?.value==='2','detected section start');
(await wait('#btn-drawer-close')).click();
(await wait('#nav-cleaning')).click();
await wait('#review-files-toggle');
if (!document.querySelector('#review-files').offsetWidth) (await wait('#review-files-toggle')).click();
(await wait('[data-file="试验.txt"]')).click();
if(document.querySelector('#review-files [data-file="论文初稿.md"]'))return 'author output offered for cleaning';
(await wait('#review-more-btn')).click();
await wait('#review-consistency');
await wait('#review-evaluate');
await wait('#review-privacy');
(await wait('#review-privacy')).click();
(await wait('dialog.prv[open] [data-pr="close"]')).click();
await until(()=>document.activeElement?.id==='review-more-btn','privacy focus',2400);
if(document.activeElement?.id!=='review-more-btn')return 'privacy focus not restored';
(await wait('#review-more-btn')).click();
(await wait('#review-start')).click();
const packChoice=await wait('#review-capacity');
if(packChoice.offsetWidth)return 'model capacity visible for local mode';
(await wait('input[name="review-method"][value="api"]')).click();
await until(()=>packChoice.offsetWidth,'capacity visible');
packChoice.open=true;
if((await wait('[name="context_limit"]')).value!=='32768' ||
   (await wait('[name="output_limit"]')).value!=='4096')return 'review limits';
(await wait('input[name="review-method"][value="agent"]')).click();
await until(()=>!packChoice.offsetWidth,'agent mode does not estimate an API cost');
const packAgent=await wait('#review-agent');
packAgent.value='workbuddy';
packAgent.dispatchEvent(new Event('change',{bubbles:true}));
(await wait('#review-preview')).click();
const packDetails=await wait('#review-batch-details','批次数不等于模型调用次数');
packDetails.open=true;
if(!packDetails.offsetWidth||document.querySelector('.rv-preview').textContent.includes('预计费用'))
  return 'agent preflight missing or priced as API';
packDetails.closest('form').querySelector('.modal-footer .btn-ghost').click();
await until(()=>!document.querySelector('#review-batch-details'),'close preflight without authorization');
// No model invocation. Change only the readable view, then compare alternatives without approving.
(await wait('[data-decision-menu]')).click();
(await wait('[data-whole-format]','1 处')).click();
await wait('[data-projection]','这次 有人代送');
(await wait('[data-apply-group]')).click();
await wait('[data-undo-recent-decision]');
(await wait('[data-view-mode="readable"]')).click();
await wait('.rv-turn .rv-body','这次 有人代送');
(await wait('[data-view-mode="original"]')).click();
await wait('.rv-turn .rv-body','这次有人代送');
(await wait('[data-review-conflict]')).click();
await wait('[data-keep-group]');
if(document.querySelectorAll('[data-decision-id]').length!==2 ||
   !document.querySelector('[data-apply-group]')?.disabled)return 'unreviewed resolution';
(await wait('[data-decision-id]')).click();
await wait('[data-impact]','同时不采用');
(await wait('.rv-decisions .modal-footer .btn-ghost')).click();
await until(()=>!document.querySelector('.rv-decisions'),'close without deciding');
await wait('#review-toggle-queue','待核对 2 条');
(await wait('[data-turn-more]')).click();
(await wait('[data-qualify]')).click();
(await wait('#ev-all')).click();
(await wait('[data-qa="literal"]')).click();
if((await wait('.qa-picker input[name="name"]')).value!=='这次有人代送。')return 'selection lost';
(await wait('#ev-save')).click();
await until(()=>!document.querySelector('#ev-save'),'save excerpt',3000);
(await wait('#nav-evidence')).click();
await wait('#ev-research');
(await wait('#ev-more-btn')).click();
(await wait('#ev-research')).click();
(await wait('#paper-name')).value='研究接续试验';
(await wait('#paper-question')).value='是否发生代送？';
(await wait('#paper-create')).click();
await wait('#paper-book','研究接续试验');
(await wait('#paper-access summary')).click();
await wait('#paper-settings');
(await wait('#paper-compose summary')).click();
(await wait('#paper-title')).value='一次代送';
(await wait('#paper-statement')).value='本次有代送。';
(await wait('#paper-note')).value='2';
(await wait('#paper-excerpt')).value='本次有代送。';
const evPick=await wait('#paper-pick');
evPick.selectedIndex=1;
evPick.dispatchEvent(new Event('change'));
(await wait('#paper-add')).click();
await wait('#paper-added [data-item]');
(await wait('#paper-propose')).click();
await wait('.paper-list','一次代送');
(await wait('#paper-context-0-0')).click();
await wait('#paper-source-0-0 mark','这次有人代送。');
(await wait('#paper-review-0 summary')).click();
(await wait('#paper-statement-0')).value='仅能核实本次代送。';
(await wait('#paper-role-0-0')).value='限定';
(await wait('#paper-accepted0')).click();
await wait('.paper-list','仅能核实本次代送。');
await wait('.paper-list','已确认');
(await wait('.pl-note summary')).click();
(await wait('#paper-why-0')).value='限本次回访，不宜扩大范围。';
(await wait('#paper-condition-0')).value='如新增相同场景再议。';
(await wait('#paper-note-save-0')).click();
await wait('.pl-note summary','已留存');
(await wait('#paper-export')).click();
const handoffPreview=await wait('textarea[aria-label="交接摘要"]');
if(!handoffPreview.value.includes('仅能核实本次代送。')||
   !handoffPreview.value.includes('1 限定')||handoffPreview.value.includes('这次有人代送。')||handoffPreview.value.includes('限本次回访'))
   return 'handoff leaked source or omitted limit';
(await wait('dialog[aria-label="导出交接摘要"] [data-dismiss]')).click();
await until(()=>!document.querySelector('textarea[aria-label="交接摘要"]'),'close handoff');
if(document.querySelector('.paper-research').scrollWidth>document.querySelector('.paper-research').clientWidth+1)return 'research overflow';
const draft=async(selector,name,text)=>{
  const field=await wait(selector), files=new DataTransfer();
  files.items.add(new File([text],name,{type:'text/markdown'}));
  field.files=files.files;
  for(const type of ['input','change'])field.dispatchEvent(new Event(type,{bubbles:true}));
};
(await wait('#paper-word')).click();
const modeField=await wait('#pl-mode');
modeField.value='link';
modeField.dispatchEvent(new Event('change'));
await draft('#pl-file','校验.md','仅能核实本次代送。[^2]\\n\\n[^2]: 访谈摘录。');
(await wait('#pl-preview')).click();
await wait('#pl-count','1 处注释');
await wait('#pl-note-choice','脚注');
(await wait('#pl-link')).click();
await wait('#pl-links','一次代送');
(await wait('#pl-commit')).click();
await wait('.pl-association','仅能核实本次代送。');
if(document.querySelector('.pl-dialog[open]'))return 'binding dialog did not close';
(await wait('#paper-audit summary')).click();
const claim='银杏村部分农户可能获得代送服务。', revised='银杏村所有农户均获得代送服务。';
const compareDrafts=async()=>{
  await draft('#paper-before','对照.md',claim+'\\n但柳树组未参加。');
  await draft('#paper-file','当前.md',revised);
  (await wait('#paper-focus')).value=claim;
  (await wait('#paper-mask')).value='银杏村\\n柳树组';
  (await wait('#paper-compare')).click();
  return wait('#paper-pairs article:first-child','指定核心原句');
};
const core=await compareDrafts();
const audit=await wait('#paper-result','核心原句在对照稿第 1 段');
if(/银杏村|柳树组/.test(audit.textContent))return 'unmasked draft excerpt';
const sides=core.querySelectorAll('.paper-sides > div');
if(!sides[0].textContent.includes('〔已遮蔽〕部分农户可能')||
   !sides[1].textContent.includes('〔已遮蔽〕所有农户均')||
   !core.querySelector('.paper-flags').textContent.includes('否定与限定'))return 'missing qualification change';
const counter=await wait('#paper-pairs article:last-child','但〔已遮蔽〕未参加');
if(!counter.textContent.includes('反例与分歧')||!counter.textContent.includes('删除或未配对'))
  return 'missing deleted counterexample';
const paper=core.closest('dialog.paper-research');
if(!paper || !paper.open)return 'missing current research modal';
const resizePaper=async width=>{
  const target=()=>window.innerWidth===width && (width===446 ?
    paper.getBoundingClientRect().width>0 && paper.getBoundingClientRect().width<=420 :
    paper.getBoundingClientRect().width>600);
  await new Promise((resolve,reject)=>{
    const observer=new ResizeObserver(checkSize);
    const timer=setTimeout(()=>{
      if(target())return finish();
      finish(new Error('Unexpected WKWebView width '+JSON.stringify([
        width,innerWidth,paper.clientWidth,paper.getBoundingClientRect().width,
        getComputedStyle(paper).width,document.documentElement.clientWidth,
        getComputedStyle(paper).minWidth,getComputedStyle(paper).maxWidth,
        paper.style.getPropertyValue('--paper-width-limit'),paper.open
      ])));
    },4000);
    function finish(err){
      observer.disconnect();clearTimeout(timer);
      window.removeEventListener('resize', checkSize);
      if(err)reject(err);else resolve();
    }
    function checkSize(){if(target())finish();}
    window.addEventListener('resize',checkSize);
    observer.observe(paper);
    window.webkit.messageHandlers.paperViewport.postMessage(width);
  });
};
if(sides[1].getBoundingClientRect().left<sides[0].getBoundingClientRect().right)return 'wide revision layout';
await resizePaper(446);
const narrowAreas=[...paper.querySelectorAll('.ev-dialog-body,#paper-audit,#paper-pairs,.paper-sides,.paper-boundary .paper-tools')];
const narrowGap=sides[1].getBoundingClientRect().top-sides[0].getBoundingClientRect().bottom;
if(narrowGap<0 || paper.getBoundingClientRect().width>420 ||
   narrowAreas.some(x=>!x.clientWidth||x.scrollWidth>x.clientWidth+1))
  return 'narrow revision layout '+JSON.stringify([narrowGap,narrowAreas.map(x=>[x.id||x.className,x.clientWidth,x.scrollWidth])]);
await resizePaper(940);
const decision=core.querySelector('select[aria-label="作者标记"]'), order=await wait('#paper-order');
if(decision.selectedOptions[0].text!=='待核对')return 'unexpected automatic decision';
decision.selectedIndex=[...decision.options].findIndex(x=>x.text==='保留原判断');
decision.dispatchEvent(new Event('change'));
order.value='left';order.dispatchEvent(new Event('change'));
const remaining=audit.querySelectorAll('#paper-pairs article');
if(remaining.length!==1||!remaining[0].textContent.includes('反例与分歧'))return 'wrong unmarked item';
order.value='all';order.dispatchEvent(new Event('change'));
if((await wait('#paper-pairs select')).selectedOptions[0].text!=='保留原判断')return 'decision lost on filter';
await draft('#paper-file','另稿.md','第三稿。');
await wait('#paper-result','请重新核对稿件');
if(document.querySelector('#paper-pairs'))return 'stale revision report';
if((await compareDrafts()).querySelector('select').selectedOptions[0].text!=='待核对')return 'stale author decision';
// A short refusal matters even in a draft full of labels and dates.
await draft('#paper-file','复核.md',[
  claim,'## 验收阶段（2021—2023）','当地称为“协作议事”。',
  '“仍需核对具体范围。”','受访者说：“没同意”（访谈编号 A02）。','“作者推断存在三种门槛。”'
].join('\\n'));
(await wait('#paper-compare')).click();
(await wait('#paper-quotes > summary')).click();
const quoteView=await wait('#paper-quote-view');
if(quoteView.value!=='priority'||!(await wait('#paper-quote-rows article')).textContent.includes('没同意'))
  return 'short answer lost';
await resizePaper(446);
quoteView.value='likely';quoteView.dispatchEvent(new Event('change'));
await wait('#paper-quote-rows article','仍需核对');
await wait('#paper-quote-rows','作者成果中有同文');
quoteView.value='all';quoteView.dispatchEvent(new Event('change'));
const term=await wait('#paper-quote-rows article','协作议事');
if(!term.textContent.includes('未查库')||paper.scrollWidth>paper.clientWidth+1)
  return 'quote view overflow or misleading status';
await resizePaper(940);
// An unchanged claim loses its exception in a different chapter. The two
// passages only become connected through the author's local alias.
const thesis='本文认为送餐上门让银杏村所有老人都能按时吃饭。';
const chapters=['## 主要发现',thesis,'## 柳树组回访'].join('\\n');
const compareChapters=async aliases=>{
  await draft('#paper-before','原稿.md',chapters+'\\n然而配餐服务未能覆盖柳树组的两户。');
  await draft('#paper-file','改稿.md',chapters);
  (await wait('#paper-focus')).value=thesis;
  (await wait('#paper-mask')).value='银杏村\\n柳树组';
  (await wait('.paper-terms summary')).click();
  (await wait('#paper-aliases')).value=aliases;
  (await wait('#paper-compare')).click();
  return wait('#paper-links','跨段论证核对');
};
const plain=await compareChapters('');
if(plain.querySelector('#paper-argument')||!plain.textContent.includes('未找到可关联的变化'))
  return 'unexpected link without alias';
const alias='送餐上门=配餐服务', links=await compareChapters(alias);
const panel=await wait('#paper-argument','指定关联词');
const [main,exception]=panel.querySelectorAll('.paper-strand');
if(!links.open||/银杏村|柳树组/.test(links.textContent)||
   !panel.querySelector('.paper-flags').textContent.includes('反例移除或改写'))return 'wrong or unmasked link';
if(!main.textContent.includes('指定核心原句')||!main.textContent.includes('显示文字相同（原第 2 段）')||
   !main.textContent.includes('主要发现')||!main.textContent.includes(thesis.replace('银杏村','〔已遮蔽〕')))
  return 'missing unchanged thesis';
const related=exception.querySelectorAll('.paper-sides > div');
if(!related[0].textContent.includes('〔已遮蔽〕回访 · 第 4 段')||
   !related[0].textContent.includes('然而配餐服务未能覆盖〔已遮蔽〕的两户。')||
   !related[1].textContent.includes('当前稿未唯一定位'))return 'missing exception from another chapter';
await resizePaper(446);
if(related[1].getBoundingClientRect().top<related[0].getBoundingClientRect().bottom||
   [...paper.querySelectorAll('#paper-links,#paper-argument,.paper-strand,#paper-links .paper-tools,#paper-links .paper-sides')]
     .some(x=>!x.clientWidth||x.scrollWidth>x.clientWidth+1))return 'narrow argument layout';
await resizePaper(940);
const mark=panel.querySelector('select[aria-label="跨段作者标记"]');
const reason=panel.querySelector('input[aria-label="跨段复核理由"]');
if(mark.selectedOptions[0].text!=='待核对'||reason.value)return 'unexpected argument decision';
mark.selectedIndex=[...mark.options].findIndex(x=>x.text==='收窄适用范围');
mark.dispatchEvent(new Event('change'));
reason.value='回访有例外';reason.dispatchEvent(new Event('input'));
const linkFilter=await wait('#paper-link-filter');
linkFilter.value='left';linkFilter.dispatchEvent(new Event('change'));
await wait('#paper-link-count','没有符合的线索');
if(panel.childElementCount)return 'marked link still pending';
linkFilter.value='counter';linkFilter.dispatchEvent(new Event('change'));
if(panel.querySelector('select').selectedOptions[0].text!=='收窄适用范围'||
   panel.querySelector('input').value!=='回访有例外')return 'argument decision lost on filter';
await draft('#paper-before','另一本.md','另外的论点。');
await wait('#paper-result','请重新核对稿件');
if(document.querySelector('#paper-links,#paper-argument'))return 'stale argument report';
await compareChapters(alias);
if((await wait('#paper-argument select')).selectedOptions[0].text!=='待核对'||
   (await wait('#paper-argument input')).value)return 'stale argument decision';
(await wait('#paper-close')).click();
await until(()=>!document.querySelector('.paper-research'),'close notebook');
(await wait('#ev-qa')).click();
(await wait('[data-qa="steps"]')).click();
await wait('.qw-step','从原句开始');
(await wait('[data-qa="step-coding"]')).click();
(await wait('.qa-entry','这次有人代送。')).click();
(await wait('[data-qa="privacy-here"]')).click();
await wait('dialog.prv[open] #pr-mode');
(await wait('dialog.prv[open] [data-pr="close"]')).click();
await wait('.qa-dialog[open] .qa-quote','这次有人代送。');
(await wait('.qa-context summary')).click();
if((await wait('.qa-context mark')).textContent!=='这次有人代送。')return 'wrong context';
(await wait('[data-qa="source"]')).click();
if((await wait('.ev-reading mark')).textContent!=='这次有人代送。')return 'wrong source';
(await wait('#ev-back')).click();
await wait('#qa-tree','这次有人代送。');
(await wait('[data-qa="tidy"]')).click();
await wait('.qt-choice','这次有人代送。');
(await wait('[data-tidy="near"]')).click();
await wait('.qt-total','1 个名称');
(await wait('[data-tidy="compare"]')).click();
await wait('.qt-panel','没有助手任务');
(await wait('[data-qa="exit"]')).click();
(await wait('[data-panel="case"]')).click();
(await wait('[data-qa="new-record"]')).click();
(await wait('.qc-dialog input[name="name"]')).value='原生试用村';
(await wait('[data-qa="add-attr"]')).click();
(await wait('input[name="attr-name"]')).value='交通';
(await wait('input[name="attr-value"]')).value='有公交';
(await wait('[data-qa="select-items"]')).click();
(await wait('[data-qa="save-record"]')).click();
await wait('.qc-properties','有公交');
(await wait('[data-qa="attach-note"]')).click();
(await wait('.qc-dialog input[name="title"]')).value='反例';
(await wait('.qc-dialog textarea[name="body"]')).value='还需走访代办人';
(await wait('[data-qa="save-record"]')).click();
await wait('.qc-note-text','还需走访代办人');
(await wait('[data-panel="matrix"]')).click();
await wait('.qc-totals','1 / 1 个案例');
(await wait('[data-qa="ask"]')).click();
(await wait('textarea[name="question"]')).value='用条形图比较「这次有人代送。」的摘录数';
(await wait('[data-qa="parse"]')).click();
(await wait('[data-qa="apply-query"]')).click();
(await wait('.action-dialog [value="ok"]')).click();
await wait('.qx-bar','这次有人代送。');
const chartMode=await wait('.qc-host select[name="view"]');
chartMode.value='heat';chartMode.dispatchEvent(new Event('change'));
(await wait('.qx-heat [data-point]','1')).click();
await wait('.qc-quote','这次有人代送。');
(await wait('[data-qa="summarize-0"]')).click();
(await wait('.qc-dialog textarea[name="body"]')).value='已见代送';
(await wait('[data-qa="save-summary"]')).click();
await wait('.qc-evidence .qc-note-text','已见代送');
(await wait('#qc-more-btn')).click();
(await wait('[data-panel="event"]')).click();
(await wait('[data-qa="new-record"]','新建事件')).click();
(await wait('.qc-dialog input[name="title"]')).value='原生核对事件';
(await wait('.qc-dialog input[name="start"]')).value='2019';
(await wait('.qp-claims [data-qa="sources"]')).click();
(await wait('[data-qa="select-items"]')).click();
(await wait('[data-qa="attach"]')).click();
(await wait('[data-qa="save-process"]')).click();
await wait('.qp-when','2019');
(await wait('#qc-more-btn')).click();
(await wait('[data-panel="contest"]')).click();
(await wait('[data-qa="new-record"]','比较解释')).click();
(await wait('.qc-dialog input[name="title"]')).value='为什么少跑';
const alts=document.querySelectorAll('.qp-alt input[name="alt-title"]');
alts[0].value='代办'; alts[1].value='流程简化';
(await wait('[data-qa="save-process"]')).click();
await wait('.qp-contrast','流程简化');
(await wait('[data-qa="arg-contest"]')).click();
await wait('.qv-editor','来自竞争性解释');
(await wait('[data-qa="save-argument"]')).click();
(await wait('.action-dialog [value="ok"]')).click();
await wait('.qv-board','流程简化');
if(document.querySelectorAll('.qv-board .qv-point').length!==2)return 'assertions missing';
(await wait('#qc-more-btn')).click();
(await wait('[data-panel="diagram"]')).click();
await wait('.qd-board');
(await wait('[data-qa="new-record"]','新建图')).click();
(await wait('.qd-editor [name="title"]')).value='原生机制图';
const startNode=await wait('.qd-editor [name="left"]');
startNode.selectedIndex=1;
const endNode=await wait('.qd-editor [name="right"]');
endNode.value='custom';endNode.dispatchEvent(new Event('change'));
(await wait('.qd-editor [name="right-custom"]')).value='出行负担';
(await wait('[data-qa="save-map"]')).click();
(await wait('.action-dialog [value="ok"]')).click();
await wait('.qd-figure','出行负担');
(await wait('#qc-more-btn')).click();
(await wait('[data-panel="ai"]')).click();
await wait('.qai-layout');
const bridge=async(tool,fields={})=>{
   const response=await fetch('/api/evidence/analysis-bridge',{method:'POST',
      headers:{'Content-Type':'application/json'},body:JSON.stringify({session:'a'.repeat(64),tool,...fields})});
   if(!response.ok)throw new Error('Bridge step failed '+tool);
   return response.json();
};
const pending=await bridge('claim_analysis_task');
(await wait('[data-qa="new-record"]','新建任务')).click();
(await wait('input[name="recipient"]')).value='本机合成测试';
(await wait('textarea[name="question"]')).value='谁代送？';
(await wait('input[name="goals"][value="counter"]')).click();
(await wait('textarea[name="claim"]')).value='从来没有人代送';
(await wait('[data-qa="select-items"]')).click();
(await wait('[data-qa="preview-task"]')).click();
(await wait('input[name="connection"]')).value=pending.connection_code;
(await wait('[data-qa="grant"]')).click();
await wait('.qai-coverage');
const {task}=await bridge('claim_analysis_task');
const {batch,attempt,units,codebook_revision}=await bridge('get_analysis_batch',{task});
const {unit,source_revision}=units[0];
await bridge('submit_analysis_batch',{task,batch,attempt,request_id:'native1',codebook_revision,
   units:[{unit,source_revision,outcome:'suggest',proposals:[{start:2,stop:6,quote:'有人代送',
     reason:'原句明确提到代送',new:{name:'原生候选',definition:'由他人代送'}}]}]});
await bridge('finish_analysis_task',{task,insights:[{kind:'counter',title:'出现代送',statement:'一条代送记录',
 limit:'不能推定频率',refs:[{unit,role:'反例',whole:true}]}]});
(await wait('[data-qa="refresh-task"]')).click();
(await wait('[data-review]','原生候选')).click();
await wait('.qai-local mark','有人代送');
(await wait('[data-qa="reject"]')).click();
await wait('[data-review]','已退回');
(await wait('[data-insight]','出现代送')).click();
await wait('.qai-support mark','这次有人代送。');
(await wait('[data-qa="later-insight"]')).click();
await wait('[data-insight]','已暂缓');
(await wait('[data-qa="focus"]')).click();
const focusFilter=await wait('.qv-focus select[name="filter"]');
await wait('.qv-count','原范围');
focusFilter.value='全部可复核';
focusFilter.dispatchEvent(new Event('change'));
(await wait('[data-qa="pick-all"]')).click();
await wait('.qv-count','已选 1 处');
document.querySelector('.qv-focus').close();
(await wait('#qc-more-btn')).click();
(await wait('[data-panel="exchange"]')).click();
(await wait('[data-qa="qdc"]')).click();
(await wait('.qs-dialog [data-qa="preview"]')).click();
await wait('.qs-dialog [data-qa="generate"]','.qdc');
for(const d of [...document.querySelectorAll('.qs-dialog[open]')].reverse())d.close();
(await wait('[data-share="panel"]')).click();
(await wait('[data-qa="new-panel"]')).click();
(await wait('.qs-dialog [name="title"]')).value='原生独立轮次';
(await wait('.qs-dialog [name="question"]')).value='涉及代送吗？';
(await wait('.qs-dialog input[name="codes"]')).click();
(await wait('[data-qa="select-items"]')).click();
(await wait('[data-qa="prepare-round"]')).click();
(await wait('.action-dialog [value="ok"]')).click();
await wait('.qs-seats','编码者 02');
(await wait('[data-share="cross"]')).click();
await wait('.qs-sheet','项目');
(await wait('[data-panel="output"]')).click();
(await wait('[data-qa="new-record"]','预览成果')).click();
(await wait('.qc-dialog input[name="event"]')).click();
(await wait('.qc-dialog input[name="contest"]')).click();
(await wait('.qc-dialog input[name="arguments"]')).click();
(await wait('.qc-dialog input[name="diagrams"]')).click();
(await wait('[data-qa="preview-results"]')).click();
await wait('.qf-preview','原生核对事件');
(await wait('[data-qa="freeze"]')).click();
(await wait('[data-qa="replay"]')).click();
await wait('.qf-status','复算一致');
(await wait('[data-qa="download"]')).click();
await wait('.qf-download','已生成文件');
return 'passed';
"""


@pytest.mark.skipif(
    sys.platform != "darwin" or int(platform.mac_ver()[0].split(".")[0]) < 12,
    reason="requires native macOS WebKit",
)
def test_coding_in_native_webkit(tmp_path):
    exe = tmp_path / "check_studio"
    subprocess.run(
        [
            "xcrun",
            "clang",
            "-fobjc-arc",
            "-mmacosx-version-min=12.0",
            "-framework",
            "Cocoa",
            "-framework",
            "WebKit",
            str(Path(__file__).with_name("macos_qualitative.m")),
            "-o",
            str(exe),
        ],
        check=True,
    )
    with (
        closing(make_engine(_write_test_config(tmp_path))) as engine,
        socket.socket() as sock,
    ):
        folder = engine.config.primary_dir / "default"
        folder.mkdir()
        (folder / "论文初稿.md").write_text("作者推断存在三种门槛。", "utf8")
        (folder / "试验.txt").write_text("说话人 1 00:01:00\n这次有人代送。", "utf8")
        from paper_rag.review_core import ReviewCore

        core = ReviewCore(engine)
        ref = dict(project="default", rel_path="试验.txt")
        opened = core.handle("open", ref)
        turn = opened["segments"][0]["id"]
        edits = [dict(type="format", segment_id=turn, original="这次有人", suggestion="这次 有人", target="readable")]
        edits.extend(dict(type="text", segment_id=turn, original="代送", suggestion=v, target="corrected")
                     for v in ("代领", "代办"))
        assert core.add_proposals("default", "试验.txt", opened["version"], edits, "agent")==3
        assert not engine.sync_primary().errors
        mixed(engine.config.theory_dir / NAME)
        from tests.test_v27_table_review import grid
        grid(engine.config.theory_dir / "cargo.pdf")
        from tests.test_v27_pdf_structure import proceedings
        proceedings(engine.config.theory_dir / "layout.pdf")
        assert not engine.sync_theory().errors
        sock.bind(("127.0.0.1", 0))
        base = f"http://127.0.0.1:{sock.getsockname()[1]}/"
        server = uvicorn.Server(
            uvicorn.Config(create_app(engine=engine, privacy_root_override=tmp_path / "vault",
                                      local_ocr_override=lambda images: ["河岸"] * len(images)), log_level="warning")
        )
        thread = threading.Thread(
            target=server.run, kwargs={"sockets": [sock]}, daemon=True
        )
        thread.start()
        try:
            for _ in range(100):
                if server.started:
                    break
                time.sleep(0.05)
            assert server.started
            result = subprocess.run(
                [str(exe), base, SCRIPT, str(tmp_path / "webview.docx")],
                check=True,
                timeout=70,
                stdout=subprocess.PIPE,
                text=True,
            )
            assert "PASS: manual coding in WKWebView" in result.stdout
            after = core.handle("open",ref)
            assert after["pending"]==2 and after["decision_counts"]["conflict"]==2
            assert after["segments"][0]["original"]==after["segments"][0]["corrected"]=="这次有人代送。"
            assert engine.search_theory("河岸校验原句", mode="keyword", rerank=False)[0].location == "p.2 · 按页补扫"
            from docx import Document

            text = "\n".join(
                p.text for p in Document(tmp_path / "webview.docx").paragraphs
            )
            assert (
                "原生核对事件" in text
                and "流程简化" in text
                and "原生机制图" in text
                and "原生试用村" not in text
            )
            row = engine.studio_store._conn.execute(
                "SELECT name FROM qa_codes WHERE state='draft'"
            ).fetchall()
            assert [x[0] for x in row] == ["这次有人代送。"]
        finally:
            server.should_exit = True
            thread.join(10)
