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
  const source = [hit.title, result.source, result.citation.label].filter(Boolean).join(" · ");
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

function scanControls(pane, doc, page, {returnHit: hit, record, suggestion, editing}) {
  const box = document.createElement("form");
  box.className = "scan-controls";
  const range = record.first === record.last ? "识别稿标注页" : "仅有批次范围";
  const label = editing ? "人工已核实 · 正在核对所选引文" : suggestion ?
    "本机推荐第 " + suggestion + " 页，待核对" : range + "，待核对";
  box.innerHTML = `<div class="reading-actions"><strong>${esc(label)}</strong>
    <span>PDF 第 ${record.first}–${record.last} 页 · 翻页后请填实际页码</span></div>
    <textarea aria-label="待核验引文" rows="2" required></textarea>
    <div class="reading-actions">
      <label>PDF 页 <input name="page" type="number" min="${record.first}" max="${record.last}" value="${page}" required></label>
      <button class="btn btn-xs btn-ghost scan-jump" type="button">跳转</button>
      <label>原书页 <input name="printed" maxlength="16" placeholder="可留空"></label>
      <button class="btn btn-sm btn-primary scan-confirm">确认此页为出处</button>
    </div>
    <div role="status" class="reading-notice"></div>`;
  pane.prepend(box);
  const quote = box.querySelector("textarea");
  quote.value = editing?.quote || quoteAt(record.text, hit.phrase);
  quote.title = "可删去前后文，只保留本页能够核实的连续原句";
  box.elements.printed.value = editing?.printed || "";
  const notice = box.querySelector(".reading-notice");
  box.querySelector(".scan-jump").onclick = () => {
    if (box.elements.page.reportValidity()) {
      pane.querySelector(".pdf-frame").src = doc.raw_url.split("#")[0] + "#page=" + box.elements.page.value;
    }
  };
  box.onsubmit = async event => {
    event.preventDefault();
    const button = box.querySelector(".scan-confirm");
    if (button.disabled) return;
    const fields = {revision:record.revision, token:editing?.token, page:box.elements.page.valueAsNumber,
      printed:box.elements.printed.value.trim(), quote:quote.value.trim()};
    button.disabled = true;
    notice.textContent = "正在读取这张影印页…";
    try {
      const proof = await scanRequest(hit, "preview", fields);
      if (state.drawerDoc !== doc || !box.isConnected) return;
      notice.textContent = "";
      if (!await showScanProof(proof.image, fields) || state.drawerDoc !== doc) return;
      await scanRequest(hit, "confirm", {...fields, confirmed:true});
      toast("已保存这段引文的出处，可复制或撤销核验。");
      if (state.drawerDoc === doc) openHit(hit);
    } catch (err) {
      notice.textContent = issueMessage(err);
    } finally {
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
      label.textContent = `已缓存 ${info.pages} 页 · 识别文字 ${formatBytes(info.text_bytes)} · 最多 ${info.limit} 页`;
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
