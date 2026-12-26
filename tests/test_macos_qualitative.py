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
(await wait('#theory-tree [data-sub=""]')).click();
(await wait('#file-table-body tr[data-rel="田野手册.pdf"]')).click();
(await wait('#btn-page-ocr')).click();
await wait('#po-image img');
const choice=await wait('.po-row input[aria-label="选择第 2 页"]');
choice.click();
(await wait('#po-recognize')).click();
await wait('#po-message','已识别 1 页');
const edited=await wait('#po-text');
if(!edited.value.includes('河岸'))return 'page OCR not ready';
edited.value='河岸校验原句';edited.dispatchEvent(new Event('input'));
(await wait('#po-save')).click();
(await wait('dialog.action-dialog [value="ok"]')).click();
await wait('#po-message','已补入 1 页');
if(document.querySelector('.page-ocr').scrollWidth>document.querySelector('.page-ocr').clientWidth+1)
  return 'page picker overflow';
(await wait('#po-done')).click();
(await wait('#btn-drawer-close')).click();
(await wait('#nav-cleaning')).click();
await wait('#review-files-toggle');
if (!document.querySelector('#review-files').offsetWidth) (await wait('#review-files-toggle')).click();
(await wait('[data-file="试验.txt"]')).click();
(await wait('#review-more-btn')).click();
await wait('#review-consistency');
await wait('#review-evaluate');
await wait('#review-privacy');
(await wait('#review-privacy')).click();
(await wait('dialog.prv[open] [data-pr="close"]')).click();
await until(()=>document.activeElement?.id==='review-more-btn','privacy focus',2400);
if(document.activeElement?.id!=='review-more-btn')return 'privacy focus not restored';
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
if(document.querySelector('.paper-research').scrollWidth>document.querySelector('.paper-research').clientWidth+1)return 'research overflow';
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
        (folder / "试验.txt").write_text("说话人 1 00:01:00\n这次有人代送。", "utf8")
        assert not engine.sync_primary().errors
        mixed(engine.config.theory_dir / NAME)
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
