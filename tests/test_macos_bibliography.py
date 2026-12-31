"""A real native WebKit download on each side of a synthetic bibliography undo."""
import base64
from contextlib import closing
import json
from pathlib import Path
import platform
import socket
import subprocess
import sys
import threading
import time

import pytest
import uvicorn

from paper_rag.web_server import create_app
from tests.test_rag_pipeline import _write_test_config
from tests.test_review_pipeline import make_engine
from tests.test_v28_journal_index import make


DOI = "10.19744/j.cnki.11-1235/f.2023.1234"
TITLE = "港口治理与地方合作"
NAME = "原生题录.pdf"

# Reuse the unmodified offscreen host. Its download delegate exits after saving one
# file, so a second nonpersistent WKWebView verifies persistence and runs the undo.
COMMON = r"""
window.paperRagNativeDownloads = true;
const wait = (selector,text='') => new Promise((resolve,reject)=>{
  const check = () => {
    const e = document.querySelector(selector);
    if (e && !e.matches(':disabled') && e.textContent.includes(text)) {
      clearTimeout(timer);
      observer.disconnect();
      resolve(e);
    }
  };
  const observer=new MutationObserver(check);
  const timer=setTimeout(()=>{
    observer.disconnect();
    reject(new Error('Timed out '+selector+' '+text+' '+document.querySelector('#bib-message')?.textContent));
  },8000);
  observer.observe(document.body,{subtree:true,childList:true,characterData:true,attributes:true});
  check();
});
const click = async (selector,text) => (await wait(selector,text)).click();
const choose = async (selector,value) => {
  const e=await wait(selector);
  e.value=value;
  if(e.value!==value)throw new Error('Missing option '+selector+' '+value);
  e.dispatchEvent(new Event('change',{bubbles:true}));
};
const field = (key,mode) => choose('#bib-detail [data-field="'+key+'"] select',mode);
const download = async (format,confirmedOnly) => {
  await click('#bib-export');
  await choose('.bib-secondary[open] #bib-format',format);
  if(confirmedOnly)await click('#bib-confirmed');
  await click('.bib-secondary[open] .btn-primary','生成文件');
};
await click('#theory-tree [data-sub=""]');
await wait('#file-table-body tr[data-rel="原生题录.pdf"]');
"""

CONFIRM = COMMON + r"""
await click('#btn-bibliography:not(.hidden)');
await wait('.bib-doc button','港口治理与地方合作');
if(document.querySelectorAll('.bib-doc').length!==1)return 'theory scope incorrect';
if(!document.querySelector('#bib-preview').disabled)return 'unexpected initial changes';
const transfer=new DataTransfer();
const ris=[
  'TY  - JOUR','TI  - 港口治理与地方合作','DO  - 10.19744/j.cnki.11-1235/f.2023.1234',
  'VL  - 47','N1  - 合成书目私有备注','ER  -',''
].join('\r\n');
transfer.items.add(new File([ris],'合成题录.ris',{type:'application/x-research-info-systems'}));
const upload=await wait('#bib-file');
upload.files=transfer.files;
for(const type of ['input','change'])upload.dispatchEvent(new Event(type,{bubbles:true}));
await wait('#bib-source','合成题录.ris');
await wait('#bib-detail','DOI 一致');
await click('#bib-all');
await field('title','current');
await field('year','manual');
const year=await wait('[data-field="year"] input:not([hidden])');
year.value='2024年';
year.dispatchEvent(new Event('input',{bubbles:true}));
await field('volume','external');
await field('doi','external');
await field('journal_page_range','suggested');
await field('issue','clear');
for(const e of document.querySelectorAll('.bibliography,#bib-body,#bib-list,#bib-detail,.bib-field'))
  if(!e.clientWidth || e.scrollWidth>e.clientWidth+1)return 'overflow '+(e.id||e.className);
await click('#bib-preview');
const plan=await wait('.bib-secondary[open]','6 个字段');
if(!plan.textContent.includes('2024') || plan.textContent.includes('2024年') ||
   !plan.textContent.includes('43-45') || !plan.textContent.includes('47'))return 'bad preview';
await click('.bib-secondary[open] .btn-primary','确认写入');
await wait('#bib-message','已保存 1 篇文献的 6 个字段');
await wait('[data-field="volume"]','已核');
await wait('[data-field="issue"]','已留空');
await download('csl',true);
return 'passed';
"""

UNDO = COMMON + r"""
await click('#file-table-body tr[data-rel="原生题录.pdf"]');
await click('#btn-drawer-bibliography:not(.hidden)');
await wait('[data-field="volume"]','已核');
await wait('[data-field="issue"]','已留空');
await click('#bib-undo:not([hidden])');
await click('dialog.action-dialog[open] [value="ok"]');
await wait('#bib-message','已撤销 1 篇文献的 6 个字段');
await wait('[data-field="year"]','2025');
await wait('[data-field="issue"]','6');
if(document.querySelector('#bib-detail').textContent.includes('已核'))return 'stale decisions';
await download('ris',false);
return 'passed';
"""


@pytest.mark.skipif(
    sys.platform != "darwin" or int(platform.mac_ver()[0].split(".")[0]) < 12,
    reason="requires macOS WebKit with native downloads",
)
def test_native_bibliography_download_and_undo(tmp_path):
    exe = tmp_path / "check_bibliography"
    subprocess.run([
        "xcrun", "clang", "-fobjc-arc", "-mmacosx-version-min=12.0",
        "-framework", "Cocoa", "-framework", "WebKit",
        str(Path(__file__).with_name("macos_qualitative.m")), "-o", str(exe),
    ], check=True, timeout=45)

    with closing(make_engine(_write_test_config(tmp_path))) as engine, socket.socket() as sock:
        pdf = engine.config.theory_dir / NAME
        make(pdf)
        original = pdf.read_bytes()
        assert not engine.sync_theory().errors
        db = engine.studio_store
        db.upsert_annotation(kb="theory", relative_path=NAME, note="合成原件私有备注")
        app = create_app(engine=engine, privacy_root_override=tmp_path / "vault")
        exports = []

        async def observe(scope, receive, send):
            if scope.get("path") != "/api/bibliography/export":
                return await app(scope, receive, send)
            payload = bytearray()

            async def capture(message):
                if message["type"] == "http.response.body":
                    payload.extend(message["body"])
                    if not message.get("more_body"):
                        exports.append(json.loads(payload))
                await send(message)

            await app(scope, receive, capture)

        sock.bind(("127.0.0.1", 0))
        url = f"http://127.0.0.1:{sock.getsockname()[1]}/"
        server = uvicorn.Server(uvicorn.Config(observe, log_level="warning", timeout_graceful_shutdown=3))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()

        def run(script, filename):
            target = tmp_path / filename
            index = len(exports)
            subprocess.run([str(exe), url, script, str(target)], check=True, timeout=40, stdout=subprocess.PIPE)
            assert len(exports) == index + 1 and exports[index]["count"] == 1
            actual = target.read_bytes()
            assert actual == base64.b64decode(exports[index]["content_base64"], validate=True)
            assert "私有备注" not in actual.decode("utf-8") and NAME.encode() not in actual
            return actual

        try:
            for _ in range(100):
                if server.started:
                    break
                time.sleep(0.05)
            assert server.started
            approved, = json.loads(run(CONFIRM, "checked.json"))
            assert approved["title"] == TITLE and approved["DOI"] == DOI
            assert approved["page"] == "43-45" and approved["volume"] == "47"
            assert approved["issued"]["date-parts"] == [[2024]]
            assert not {"issue", "author", "container-title"}.intersection(approved)
            assert len(json.loads(db.bibliography_state(NAME))["fields"]) == 6
            restored = run(UNDO, "restored.ris").decode("utf-8").splitlines()
            assert {f"TI  - {TITLE}", f"DO  - {DOI}", "IS  - 6", "PY  - 2025", "T2  - 管理世界"} <= set(restored)
            assert not any(line.startswith(("VL  -", "SP  -", "EP  -")) for line in restored)
            assert not db.bibliography_state(NAME)
            assert db.get_annotation("theory", NAME)["note"] == "合成原件私有备注"
            assert pdf.read_bytes() == original
        finally:
            server.should_exit = True
            thread.join(10)
            assert not thread.is_alive()
