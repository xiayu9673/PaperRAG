/* All source checks run again on the server, including copy and revoke. */
function scanRequest(hit, action, fields = {}) {
  return api("/api/file/scan-citation", {
    method: "POST", headers: {"Content-Type": "application/json"},
    body: JSON.stringify({kb: hit.kb, project: hit.project || "", rel_path: hit.relative_path,
      doc_id: hit.doc_id, chunk_index: hit.chunk_index, chunk_id: hit.chunk_id, action, ...fields}),
  });
}

async function copyScanQuote(hit, record, item) {
  const result = await scanRequest(hit, "copy", {revision: record.revision, token: item.token});
  const title = (hit.title || result.source).replace(/\.(?:oxr|ocr)\.md$|\.pdf$/i, "");
  const book = /^《.*》$/.test(title) ? title : "《" + title + "》";
  const source = [book, result.citation.label, result.source].join(" · ");
  await copyPlainText(result.citation.quote + "\n\n出处　" + source, "已复制核实引文及出处");
}

function quoteAt(text, phrase) {
  const pos = phrase ? text.toLowerCase().indexOf(phrase.toLowerCase()) : -1;
  if (pos < 0) return text;
  const boundary = /[。！？\n!?]/;
  let start = pos, end = pos + phrase.length;
  while (start > 0 && !boundary.test(text[start - 1])) start--;
  while (end < text.length && !boundary.test(text[end - 1])) end++;
  return text.slice(start, end).trim();
}

function showScanProof(image, data) {
  // Native PDF viewers may ignore #page or let readers scroll away from it.
  const dialog = document.createElement("dialog");
  dialog.className = "action-dialog scan-proof";
  dialog.setAttribute("aria-label", "核对引文和影印页");
  dialog.innerHTML = `<form method="dialog" class="modal-form">
    <strong>核对 PDF 第 ${data.page} 页 · ${data.printed ? "原书第 " + esc(data.printed) + " 页" : "原书页码未填"}</strong>
    <div class="scan-proof-text">${esc(data.quote)}</div>
    <div class="scan-image"><button type="button" title="点击放大或缩小影印页"><img alt="第 ${data.page} 页原图"></button></div>
    <div class="modal-footer"><button class="btn btn-secondary" value="cancel" autofocus>返回修改</button>
      <button class="btn btn-primary" value="ok">已对照原图，确认保存</button></div>
  </form>`;
  dialog.querySelector("img").src = "data:image/png;base64," + image;
  dialog.querySelector(".scan-image button").onclick = e => e.currentTarget.classList.toggle("zoomed");
  const submit = dialog.querySelector('[value="ok"]');
  submit.disabled = true;
  const img = dialog.querySelector("img");
  img.decode().then(() => { submit.disabled = false; }).catch(() => {
    dialog.close();
    toast("影印页未能显示，请重新打开核对。", "error");
  });
  document.body.appendChild(dialog);
  return new Promise(resolve => {
    dialog.addEventListener("close", () => {
      dialog.remove();
      resolve(dialog.returnValue === "ok");
    }, {once:true});
    dialog.showModal();
  });
}

function showCheckedQuotes(section, hit, record, open) {
  const list = document.createElement("div");
  list.className = "checked-quotes";
  const notice = section.querySelector(".reading-notice");
  notice.after(list);
  function render() {
    list.replaceChildren();
    record.citations.forEach(item => {
      const row = document.createElement("div");
      row.className = "checked-quote";
      row.innerHTML = `<strong>${esc(item.label)}</strong>
        <div>${esc(item.quote)}</div>
        <button class="btn btn-xs btn-secondary copy-quote">复制核实引文及出处</button>
        <button class="btn btn-xs btn-ghost edit-quote">查看或修改</button>
        <button class="btn btn-xs btn-ghost revoke-quote">撤销核验</button>`;
      if (window.EvidenceUI) {
        const save=document.createElement("button");
        save.className="btn btn-xs btn-ghost save-quote";
        save.type="button";
        save.textContent="保存摘录";
        save.onclick=()=>window.EvidenceUI.capture(hit,item.quote,item.token);
        row.querySelector(".copy-quote").after(save);
        if(window.Qualitative){
          const code=save.cloneNode(false);
          code.className="btn btn-xs btn-ghost code-quote";
          code.textContent="编码";
          code.onclick=()=>window.EvidenceUI.capture(hit,item.quote,item.token,"",true);
          save.after(code);
        }
      }
      row.querySelector(".copy-quote").onclick = async () => {
        try { await copyScanQuote(hit, record, item); }
        catch (err) { notice.textContent = issueMessage(err); }
      };
      row.querySelector(".edit-quote").onclick = () => open(item);
      row.querySelector(".revoke-quote").onclick = async () => {
        if (!await confirmAction("撤销这条引文的核验？", item.quote, "撤销核验") || !row.isConnected) return;
        try {
          const result = await scanRequest(hit, "revoke", {revision: record.revision, token: item.token, confirmed:true});
          record.citations = result.citations;
          render();
          notice.textContent = "已撤销这条引文的核验。原文和其他出处均已保留。";
        } catch (err) { notice.textContent = issueMessage(err); }
      };
      list.append(row);
    });
  }
  render();
}

function scanControls(pane, doc, page, {returnHit: hit, record, suggestion, editing, locationResult, initialQuote}) {
  const box = document.createElement("form");
  box.className = "scan-controls";
  const range = record.first === record.last ? "识别稿标注页" : "仅有批次范围";
  const label = editing ? "人工已核实 · 正在核对所选引文" : suggestion ?
    "本机推荐第 " + suggestion + " 页，待核对" : range + "，待核对";
  box.innerHTML = `<div class="reading-actions"><strong class="scan-label">${esc(label)}</strong>
    <span>PDF 第 ${record.first}–${record.last} 页 · 翻页后请填实际页码</span></div>
    <textarea aria-label="待核验引文" rows="2" required></textarea>
    <div class="reading-actions">
      <select class="scan-pages hidden" aria-label="比对候选页"></select>
      <label>PDF 页 <input name="page" type="number" min="${record.first}" max="${record.last}" value="${page}" required></label>
      <button class="btn btn-xs btn-ghost scan-jump" type="button">跳转</button>
      <label>原书页 <input name="printed" maxlength="16" placeholder="可留空"></label>
      ${record.first !== record.last ? '<button type="button" class="btn btn-xs btn-secondary scan-rematch">按原句定位</button>' : ""}
      <button class="btn btn-sm btn-primary scan-confirm">确认此页为出处</button>
    </div>
    <div role="status" class="reading-notice"></div>`;
  pane.prepend(box);
  const quote = box.querySelector("textarea");
  quote.value = editing?.quote || initialQuote || quoteAt(record.text, hit.phrase);
  quote.title = "可删去前后文，只保留本页能够核实的连续原句";
  box.elements.printed.value = editing?.printed || "";
  const notice = box.querySelector(".reading-notice");
  const candidates = box.querySelector(".scan-pages");
  const caption = box.querySelector(".scan-label");
  const rematch = box.querySelector(".scan-rematch");
  let revision = 0, currentPage = page;
  function changed() {
    revision++;
    notice.textContent = "";
  }
  function jumped() {
    if (!box.elements.page.reportValidity()) return;
    const number = box.elements.page.valueAsNumber;
    if (currentPage !== number) box.elements.printed.value = "";
    currentPage = number;
    candidates.value = String(number);
    if (window.PaperReader?.isActivePdf?.()) {
      window.PaperReader.goToPage(number, { behavior: "auto" });
    } else {
      const frame = pane.querySelector(".pdf-frame");
      if (frame) frame.src = doc.raw_url.split("#")[0] + "#page=" + number;
    }
  }
  function present(res) {
    if (!res) return;
    const pages = res.candidate_pages || [];
    candidates.replaceChildren(...pages.map(p => new Option("候选第 " + p + " 页", String(p))));
    candidates.classList.toggle("hidden", pages.length < 2);
    candidates.value = String(res.page);
    caption.textContent = res.ambiguous ? "多页文字相同，请逐页核对" :
      res.matched ? "本机推荐第 " + res.page + " 页，待核对" : "仅有批次范围，待核对";
    const details = [];
    if (res.reused) details.push("复用缓存 " + res.reused + " 页");
    if (res.partial) details.push("部分页面未读到文字，请对照影印件");
    if (!res.matched && !res.ambiguous) details.push("未能确定单页，请手动核对");
    notice.textContent = details.join(" · ");
  }
  present(locationResult);
  box.querySelector(".scan-jump").onclick = jumped;
  candidates.onchange = () => {
    revision++;
    box.elements.page.value = candidates.value;
    jumped();
    caption.textContent = "正在比对候选页，待核对";
  };
  box.elements.page.oninput = () => {
    changed();
    if (currentPage !== box.elements.page.valueAsNumber) box.elements.printed.value = "";
    caption.textContent = "手动选择页码，待核对";
  };
  quote.oninput = () => {
    revision++;
    candidates.classList.add("hidden");
    caption.textContent = "引文已修改，待核对";
    notice.textContent = "";
  };
  if (rematch) rematch.onclick = async () => {
    const words = quote.value.trim();
    if (!words || !record.text.includes(words)) {
      notice.textContent = "请保留命中段落中的连续原句，再定位。";
      return;
    }
    const request = ++revision;
    rematch.disabled = true;
    box.querySelector(".scan-confirm").disabled = true;
    notice.textContent = "正在本机按这段文字重新定位…";
    try {
      const res = await api("/api/file/locate-page", {method:"POST",
        headers:{"Content-Type":"application/json"}, body:JSON.stringify({
          kb:doc.kb, project:doc.project, rel_path:hit.scan_pdf, page_start:record.first,
          page_end:record.last, phrase:words, snippet:words
        })});
      if (!box.isConnected || request !== revision) return;
      if (res.matched || res.ambiguous) {
        box.elements.page.value = res.page;
        jumped();
      }
      present(res);
    } catch (err) {
      if (request === revision) notice.textContent = issueMessage(err);
    } finally {
      rematch.disabled = false;
      box.querySelector(".scan-confirm").disabled = false;
    }
  };
  box.elements.printed.oninput = changed;
  box.onsubmit = async event => {
    event.preventDefault();
    const button = box.querySelector(".scan-confirm");
    if (button.disabled) return;
    const request = ++revision;
    if (rematch) rematch.disabled = true;
    const fields = {revision:record.revision, token:editing?.token, page:box.elements.page.valueAsNumber,
      printed:box.elements.printed.value.trim(), quote:quote.value.trim()};
    button.disabled = true;
    notice.textContent = "正在读取这张影印页…";
    try {
      const proof = await scanRequest(hit, "preview", fields);
      if (state.drawerDoc !== doc || !box.isConnected || request !== revision) return;
      notice.textContent = "";
      if (!await showScanProof(proof.image, fields) || state.drawerDoc !== doc) return;
      await scanRequest(hit, "confirm", {...fields, confirmed:true});
      toast("已保存这段引文的出处，可复制或撤销核验。");
      if (state.drawerDoc === doc) openHit(hit);
    } catch (err) {
      notice.textContent = issueMessage(err);
    } finally {
      if (rematch) rematch.disabled = false;
      button.disabled = false;
    }
  };
}

function scanCacheSettings(root) {
  const label = root.querySelector("#scan-cache-info");
  const btn = root.querySelector("#clear-scan-cache");
  if (!label || !btn) return;
  const show = async (clear = false) => {
    btn.disabled = true;
    try {
      const info = await api("/api/settings/scan-cache", clear ? {method:"POST",
        headers:{"Content-Type":"application/json"}, body:JSON.stringify({clear:true})} : {});
      label.textContent = `已缓存 ${info.pages} 页 · 识别文字 ${formatBytes(info.text_bytes)} · 最多 ${info.limit} 页 · 核验记录 ${info.citations} 条`;
      btn.disabled = !info.pages;
    } catch (err) {
      label.textContent = issueMessage(err);
    }
  };
  btn.onclick = async () => {
    if (await confirmAction("清理影印页缓存？", "下次定位需要重新读取或识别页面。已核实的引文和原件都会保留。", "清理缓存")) show(true);
  };
  show();
}
