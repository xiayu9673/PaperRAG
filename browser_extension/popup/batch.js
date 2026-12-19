// All page strings are displayed as text. Selection indices are checked against
// a fresh extraction by the worker before the first import.
globalThis.batchPicker = (() => {
  const limit = 20;
  let records = [], job = null, busy = false, refreshId = 0;
  const visible = (id, show) => $(id).classList.toggle("hidden", !show);
  const inputs = () => Array.from($("batch-list").querySelectorAll("input"));
  const selected = () => inputs().filter(el => el.checked).map(el => Number(el.value));
  const text = (tag, content) => {
    const el = document.createElement(tag);
    el.textContent = content;
    return el;
  };

  function update() {
    const checked = selected();
    const n = checked.length;
    $("batch-count").textContent = "已选 " + n + " / 20 篇";
    $("batch-all").textContent = records.length > limit ? "选前 20 篇" : "全选";
    for (const el of inputs()) el.disabled = busy || (!el.checked && n >= limit);
    $("batch-target").disabled = busy;
    $("batch-pdfs").textContent = n ? "下载并入库 " + n + " 篇" : "下载并入库";
    $("batch-pdfs").disabled = $("batch-cards").disabled = busy || !n || backendOffline || !!job;
    const hosts = new Set();
    for (const i of checked) {
      const raw = records[i].pdf_url;
      if (raw && new URL(raw).origin !== new URL(currentTabUrl).origin) hosts.add(new URL(raw).hostname);
    }
    visible("batch-external", !!hosts.size);
    $("batch-external").textContent = "跨站 PDF 使用系统下载目录，入库后尝试移入" + getTrashLabel() + "。来源包括 " + [...hosts].join("、");
  }

  function hide() {
    visible("batch-picker", false);
    $("batch-open").textContent = "批量采集";
  }

  function open() {
    if (job) return;
    visible("clipper-form", false);
    visible("meta-bar", false);
    visible("batch-picker", true);
    $("field-record").value = "";
    $("batch-target").value = $("field-target").value;
    $("batch-sync").checked = $("field-autosync").checked;
    $("batch-open").textContent = "收起批量";
    hideBanner();
    update();
  }

  function list(rows) {
    records = rows;
    const box = $("batch-list");
    box.replaceChildren();
    let picked = 0;
    for (const [index, record] of rows.entries()) {
      const label = document.createElement("label");
      const checkbox = document.createElement("input");
      checkbox.type = "checkbox";
      checkbox.value = String(index);
      if (record.preselected && picked < limit) {
        checkbox.checked = true;
        picked++;
      }
      const copy = document.createElement("span");
      const status = record.pdf_url ? "有 PDF 链接" : record.has_caj_only ? "仅 CAJ" :
        record.platform !== "scholar" && record.url ? "待查详情" : "未见 PDF";
      copy.append(text("strong", record.title),
        text("small", [record.authors?.slice(0,2).join("、"),record.journal,record.year,status].filter(Boolean).join(" · ")));
      label.append(checkbox, copy);
      box.append(label);
    }
    visible("batch-open", !job);
    if (rows.length > 1 && !job) open();
    if (rows.filter(item => item.preselected).length > limit) {
      showBanner("原页勾选超过 20 篇，已选其中前 20 篇。请核对后再保存。","warn");
    }
  }

  function render(next) {
    job = next;
    visible("batch-progress", !!job);
    visible("batch-open", !job);
    if (!job) return;
    hide();
    const count = state => job.rows.filter(row => row.state === state).length;
    const done = job.rows.length - count("waiting") - count("working");
    const pdf = job.rows.filter(row => row.state === "saved" && row.kind === "pdf").length;
    const action = {running:"逐篇采集中", stopping:"本篇完成后暂停", paused:"已暂停", done:"本批已结束"};
    $("batch-status").textContent = action[job.status] + " · " + done + " / " + job.rows.length;
    $("batch-meter").max = job.rows.length;
    $("batch-meter").value = done;
    const target = job.target;
    const dest = [target.kb === "theory" ? "理论库" : target.project, formatSubKbDisplay(target.sub_kb) || "根目录"];
    $("batch-summary").textContent = job.source + " · " + dest.join(" / ") + " · PDF " + pdf + " · 题录 " + (count("saved")-pdf) +
      " · 重复 " + count("duplicate") + " · 失败 " + count("failed") + (count("skipped") ? " · 跳过 "+count("skipped") : "");
    visible("batch-reason", !!job.reason);
    $("batch-reason").textContent = job.reason || "";
    const results = $("batch-results");
    const scroll = results.scrollTop;
    results.replaceChildren();
    let focus;
    job.rows.forEach((row, index) => {
      const line = document.createElement("div");
      line.dataset.state = row.state;
      const title = text(row.url ? "a" : "strong", (index+1)+". "+row.title);
      if (row.url) Object.assign(title, {href:row.url, target:"_blank", rel:"noopener noreferrer"});
      line.append(title, text("small", row.note));
      if (!focus && ["waiting","working"].includes(row.state)) focus = line;
      results.append(line);
    });
    if (focus && job.status !== "done") results.scrollTop = focus.offsetTop - 45;
    else results.scrollTop = scroll;
    // Progress events update the rows above. Keep the same button under the
    // pointer (and keyboard focus) until the set of available actions changes.
    const controls = $("batch-controls");
    const state = job.id + ":" + job.status;
    if (controls.dataset.state === state) return;
    controls.dataset.state = state;
    controls.replaceChildren();
    function button(id, caption, primary=false) {
      const btn = text("button", caption);
      btn.type = "button";
      btn.id = "batch-" + id;
      btn.className = "btn " + (primary ? "btn-primary" : "btn-ghost");
      btn.onclick = () => submit(id);
      controls.append(btn);
    }
    visible("batch-clear", ["done","paused"].includes(job.status));
    $("batch-clear").textContent = job.status === "done" ? "关闭记录" : "结束本批";
    if (job.status === "running") button("pause","暂停后续采集");
    if (job.status === "paused") {
      button("resume","继续采集",true);
      if (job.mode === "pdf") button("card","本篇仅存题录");
      button("skip","跳过并继续");
    }
    if (job.status === "done" && count("failed")) button("retry","仅重试失败的 " + count("failed")+" 篇", true);
  }

  async function command(action, extra={}) {
    const id = ++refreshId;
    const result = await sendMessage({type:"CLIPPER_BATCH", payload:{action, id:job?.id, ...extra}});
    if (!result?.ok) throw new PopupProblem(result?.error || "进度暂时不可用，请重新打开插件。");
    if (id === refreshId) render(result.job);
  }

  async function submit(action, extra={}) {
    if (busy) return;
    busy = true;
    update();
    hideBanner();
    try {
      await command(action, extra);
      if (!job && records.length) {
        for (const el of inputs()) el.checked = false;
        open();
      }
    } catch (err) {
      reportProblem(err);
    } finally {
      busy = false;
      update();
    }
  }

  function start(mode) {
    const indices = selected();
    if (!indices.length || indices.length > limit || !$("batch-target").value) {
      return showBanner("请选择 1 至 20 篇文献和保存位置。","warn");
    }
    const target = parseTargetValue($("batch-target").value);
    target.auto_sync = $("batch-sync").checked;
    chrome.storage.local.set({[TARGET_PREF_KEY]:$("batch-target").value});
    const selection = indices.map(index => {
      const r = records[index];
      return {index, identity:JSON.stringify([r.title,r.authors,r.year,r.doi,r.url,r.pdf_url])};
    });
    submit("start", {mode, target, tabId:currentTabId, pageUrl:currentTabUrl, selection,
      fallback:$("batch-fallback").checked});
  }

  async function init() {
    $("batch-target").replaceChildren(...Array.from($("field-target").children, x => x.cloneNode(true)));
    $("batch-target").onchange = () => { $("field-target").value = $("batch-target").value; };
    $("batch-list").onchange = update;
    $("batch-open").onclick = () => $("batch-picker").classList.contains("hidden") ? open() : hide();
    for (const mode of ["all","none"]) $("batch-"+mode).onclick = () => {
      inputs().forEach((el,i) => {el.checked = mode === "all" && i < limit;});
      update();
    };
    $("batch-cards").onclick = () => start("cards");
    $("batch-pdfs").onclick = () => start("pdf");
    $("batch-clear").onclick = () => submit("clear");
    const refresh = () => command("status").catch(reportProblem);
    chrome.storage.onChanged.addListener((changes, area) => {
      if (area === "session" && changes.paperRagClipperBatch) refresh();
    });
    await refresh();
  }
  return {init, list, hide};
})();
