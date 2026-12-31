/* Copy and verify locally. Only the native directory picker grants additional locations. */
function backupSettings(root) {
  const pane = root.querySelector('[data-settings-pane="backup"]');
  if (pane.childElementCount) return;
  pane.innerHTML = `
    <div class="settings-card">
      <div class="settings-status-row"><strong>数据备份与迁移</strong>
        <button class="btn btn-sm btn-ghost" id="backup-pick">选择文件夹…</button>
      </div>
      <div id="backup-path" class="settings-note"></div>
      <div class="settings-action-row">
        <label><input type="radio" name="backup-mode" value="full" checked> 完整备份</label>
        <label><input type="radio" name="backup-mode" value="light"> 轻量备份</label>
      </div>
      <p id="backup-description" class="settings-note"></p>
      <details id="backup-extra"><summary>另选外部资料与录音</summary>
        <div id="backup-mounts"></div>
        <p class="settings-note">只打包勾选的只读目录。录音请单独选文件夹，仅含该层全部 MP3、WAV、M4A。恢复后请重新关联。</p>
        <button id="backup-audio" class="btn btn-xs btn-secondary">选择录音文件夹…</button>
        <span id="backup-audio-path"></span>
      </details>
      <p class="settings-note">两种备份都含可能敏感的校对原话、标注、词表、缺口、报告与核实引文。${window.EvidenceUI?"也含研究摘录、用途、码本、赋码历史、案例属性和私人研究备忘。还包含事件、竞争性解释、快照和 AI 分析记录。恢复后须重新授权助手。":""}备份未加密，请保存在私密位置。模型、接口密钥和定位缓存不随包迁移。单稿评测和跨访谈核对记录需另行导出回放。脱敏映射留在本机私有库。</p>
      <div class="settings-action-row">
        <button class="btn btn-sm btn-primary" id="backup-create">一键备份</button>
        <button class="btn btn-sm btn-ghost" id="backup-reveal">打开文件夹</button>
        <button class="btn btn-sm btn-ghost hidden" id="backup-default">回到默认位置</button>
      </div>
    </div>
    <div id="backup-status" role="status" class="settings-note"></div>
    <div class="settings-card">
      <strong>恢复或迁移到这台电脑</strong>
      <p class="settings-note">请使用自己创建的备份。换电脑时，把完整备份复制过来，保留文件名，再选择它所在的文件夹。恢复会另建副本，当前库留在原处。</p>
      <div class="settings-action-row">
        <select aria-label="选择备份" id="backup-files"></select>
        <button class="btn btn-sm btn-secondary" id="backup-inspect">检查备份</button>
      </div>
      <div id="backup-preview"></div>
      <button class="btn btn-sm btn-ghost hidden" id="backup-previous">切回上一个资料库</button>
      <div id="backup-recordings" class="settings-note"></div>
    </div>
    <details class="settings-card"><summary class="settings-card-title">定期轻量备份</summary>
      <p class="settings-note">后台运行且空闲时，按周期保存到用户主目录下的「PaperRAG备份」。只轮换本库自动生成的旧备份，手动备份一直保留。换库后需单独设置。</p>
      <div class="settings-action-row">
        <select id="backup-days" aria-label="备份周期"><option value="0">关闭</option><option value="1">每天</option><option value="7">每 7 天</option><option value="30">每 30 天</option></select>
        <select id="backup-keep" aria-label="保留份数"><option value="3">保留 3 份</option><option value="5">保留 5 份</option><option value="10">保留 10 份</option></select>
        <button class="btn btn-sm btn-secondary" id="backup-save">保存设置</button>
      </div>
    </details>
    <div class="modal-footer"><button class="btn btn-ghost" onclick="closeModal()">关闭</button></div>`;
  const get = id => pane.querySelector("#backup-" + id);
  const status = get("status"), files = get("files"), preview = get("preview");
  const light = () => pane.querySelector("[name=backup-mode]:checked").value === "light";
  let directory = null, audio = null, busy = false;
  const request = (url, payload) => api("/api/" + url, {method:"POST", headers:{"Content-Type":"application/json"},
    body: JSON.stringify(payload)});
  const run = (action, options = {}) => request("backup/run", {action, directory, ...options});
  const pick = async prompt => (await request("system/pick-directory", {prompt, purpose:"backup"})).directory;
  const buttons = () => {
    get("inspect").disabled = !files.value;
    get("reveal").disabled = !files.value && !directory;
    get("default").classList.toggle("hidden", !directory);
  };
  const work = async (message, fn) => {
    if (busy) return;
    busy = true;
    status.classList.remove("backup-error");
    status.textContent = message;
    const inputs = [...pane.querySelectorAll("input,select,button:not(.modal-footer button)")];
    inputs.forEach(b => b.disabled = true);
    let timer;
    if (message) timer = setInterval(async () => {
      if (!pane.isConnected) return clearInterval(timer);
      try {
        const t = (await api("/api/tasks")).active.find(task => task.kind === "backup");
        if (t && busy) status.textContent = [t.title,t.stage_label,t.detail].filter(Boolean).join(" · ");
      } catch { /* The operation itself reports connection loss. */ }
    }, 600);
    try { await fn(); }
    catch (err) {
      status.classList.add("backup-error");
      status.textContent = issueMessage(err);
      status.scrollIntoView({block:"nearest"});
    } finally {
      clearInterval(timer);
      busy = false;
      inputs.forEach(b => b.disabled = false);
      buttons();
    }
  };
  function describe() {
    get("description").textContent = light() ? "仅保留研究记录和原件校验信息。恢复时需要另备同一批原件。" :
      "含内部双库原件及可复用的检索记录。隐藏文件、系统文件和 config.toml 不打包。外部资料和录音需另选。";
    get("extra").classList.toggle("hidden", light());
  }
  const refresh = async (dir, latest = "") => {
    const info = await request("backup/list", {directory:dir});
    directory = dir;
    get("path").textContent = info.directory;
    files.replaceChildren();
    for (const a of info.archives) files.add(new Option(a.name + " · " + formatBytes(a.size), a.name));
    if (!files.length) files.add(new Option("此处还没有备份", ""));
    if (latest) files.value = latest;
    get("days").value = info.days;
    get("keep").value = info.keep;
    get("previous").classList.toggle("hidden", !info.previous);
    get("recordings").replaceChildren();
    if (info.recordings) {
      const open = document.createElement("button");
      open.className = "btn btn-xs btn-secondary";
      open.textContent = "打开录音文件夹";
      open.onclick = () => work("", () => request("backup/list", {reveal:"recordings"}));
      get("recordings").append(open, " " + info.recordings);
    }
    get("mounts").innerHTML = info.mounts.map(name =>
      `<label><input type="checkbox" value="${esc(name)}"> ${esc(name)}</label>`).join("");
    preview.replaceChildren();
    status.textContent = "";
  };
  const switchTo = async (action, payload) => {
    const result = await run(action, {...payload, confirmed:true});
    if (result.switched) {
      try { sessionStorage.setItem("paper-library-switched", action); } catch {}
      window.location.reload();
    }
  };
  pane.querySelectorAll("[name=backup-mode]").forEach(r => r.onchange = describe);
  get("pick").onclick = () => work("", async () => {
    const dir = await pick("选择保存或读取备份的文件夹");
    if (dir) await refresh(dir);
  });
  get("default").onclick = () => work("", () => refresh(null));
  get("reveal").onclick = () => work("", () => request("backup/list", {directory, reveal:true}));
  get("audio").onclick = () => work("", async () => {
    if (audio) audio = null;
    else audio = await pick("选择只含需备份录音的文件夹");
    get("audio-path").textContent = audio || "";
    get("audio").textContent = audio ? "移除录音" : "选择录音文件夹…";
  });
  get("save").onclick = () => work("正在保存…", async () => {
    await run("schedule", {days:Number(get("days").value), keep:Number(get("keep").value)});
    status.textContent = "定期备份设置已保存。";
  });
  get("create").onclick = () => work("正在备份。可关闭设置，在通知中心查看进度。", async () => {
    const include = light() ? [] : [...get("mounts").querySelectorAll(":checked")].map(b => b.value);
    const result = await run("create", {light:light(), include, audio:light() ? null : audio});
    await refresh(directory, result.name);
    audio = null;
    get("audio").textContent = "选择录音文件夹…";
    get("audio-path").textContent = "";
    status.textContent = "已保存并校验　" + result.name;
  });
  files.onchange = () => { preview.replaceChildren(); status.textContent = ""; };
  get("inspect").onclick = () => work("正在核对备份…", async () => {
    preview.replaceChildren();
    const name = files.value;
    const info = await run("inspect", {name});
    if (!pane.isConnected) return;
    status.textContent = "文件校验和研究记录试还原通过。请核对下方内容。";
    const mounts = Object.create(null), sources = Object.create(null);
    const c = info.counts;
    preview.innerHTML = `<p><strong>${info.light ? "轻量" : "完整"}备份</strong> · ${esc(new Date(info.created).toLocaleString())} · 展开约 ${esc(formatBytes(info.size))}</p>
      <p>${info.projects.length} 个项目 · ${info.files} 个文件 · ${esc(c.review_documents)} 份校对版本 · ${esc(c.doc_annotations)} 条标注 · ${esc(c.scan_citations)} 条引文核验记录${c.evidence_items!=null?" · "+esc(c.evidence_items)+" 条研究摘录 · "+esc(c.evidence_uses)+" 条用途":""}</p>
      ${c.detached_annotations ? '<p class="settings-note">有 '+esc(c.detached_annotations)+' 份批注与当前文件不符，已单独保留。找回原件并放回原位置后，同步即可恢复关联。</p>' : ""}
      ${c.bibliographies!=null?'<p class="settings-note">含 '+esc(c.bibliographies)+' 份题录核对记录。恢复请使用支持 PaperRAG/16 的版本，恢复后请重新授权。</p>':c.research_annotations!=null?'<p class="settings-note">含 '+esc(c.research_annotations)+' 条稿件关联或交接说明。恢复请使用支持 PaperRAG/15 的版本，恢复后请重新授权。</p>':c.scan_quotes!=null?'<p class="settings-note">含原图定位记录及 '+esc(c.scan_quotes)+' 条原图核引。恢复时请使用支持 PaperRAG/14 的版本。</p>':""}
      <p class="settings-note">${esc(info.projects.join("、"))}</p>
      ${info.light ? '<p class="settings-note">默认从当前双库核对并复制原件。原件在别处可另选目录。</p>' : ""}
      ${info.included.length ? '<p class="settings-note">随包恢复为只读项目　'+esc(info.included.join("、"))+'</p>' : ""}
      ${info.audio ? '<p class="settings-note">另存 '+esc(info.audio)+' 份录音，需重新关联。</p>' : ""}
      ${c.qa_codes!=null?'<p class="settings-note">项目码本共 '+esc(c.qa_codes)+' 个编码 · '+esc(c.qa_changes)+' 次赋码操作。</p>':""}
      ${c.qa_cases!=null?'<p class="settings-note">含 '+esc(c.qa_cases)+' 个案例和 '+esc(c.qa_notes)+' 篇研究备忘及格内概括，包括归档。恢复时需支持证据矩阵。</p>':""}
      ${c.qa_process!=null?'<p class="settings-note">含事件及解释版本 '+esc(c.qa_process)+' 条，分析快照 '+esc(c.qa_snapshots)+' 份。请使用支持快照与导出的版本恢复。</p>':""}
      ${c.qa_tasks!=null?'<p class="settings-note">AI 分析任务 '+esc(c.qa_tasks)+' 个 · 已核收 '+esc(c.qa_receipts)+' 批 · 人工决定 '+esc(c.qa_decisions)+' 次。不会恢复助手的访问权限。</p>':""}
      ${c.qa_panels!=null?'<p class="settings-note">独立编码 '+esc(c.qa_panels)+' 轮 · 回交 '+esc(c.qa_panel_votes)+' 份 · 文件导入 '+esc(c.qa_refi_imports)+' 次。含未揭盲答案和裁决理由，请妥善保管。跨项目授权不会恢复。</p>':""}
      ${c.qa_diagrams!=null?'<p class="settings-note">关系图版本 '+esc(c.qa_diagrams)+' 条 · 保存的查询 '+esc(c.qa_queries)+' 个 · 通读记录 '+esc(c.qa_readings)+' 项。请使用支持组合查询和机制图的版本恢复。</p>':""}
      ${c.qa_arguments!=null?'<p class="settings-note">研究论证版本 '+esc(c.qa_arguments)+' 条，含核验理由和待补材料。请使用支持研究论证和定向复核的版本恢复。</p>':""}
      ${c.qa_arrangements!=null?'<p class="settings-note">码本整理 '+esc(c.qa_arrangements)+' 次 · 候选名称对应 '+esc(c.qa_aliases)+' 条 · 一致性复核 '+esc(c.qa_reconciliations)+' 次。请用支持码本整理的版本恢复。</p>':""}
      ${c.qa_insights!=null?'<p class="settings-note">含 '+esc(c.qa_insights)+' 条综合回交和 '+esc(c.qa_insight_decisions)+' 次研究者决定。请用支持综合任务的新版恢复。</p>':""}
      <div class="backup-folders"></div>
      <p class="settings-note">保留本机模型与接口设置。恢复后请同步双库并重新连接助手。</p>
      <button class="btn btn-sm btn-secondary" id="backup-restore">恢复到新副本</button>`;
    function bindFolder(map, key, title) {
      const row = document.createElement("div");
      row.innerHTML = `<button class="btn btn-xs btn-secondary">${esc(title)}…</button> <span></span>`;
      row.querySelector("button").onclick = () => work("", async () => {
        const value = await pick(title);
        if (value) { map[key] = value; row.querySelector("span").textContent = value; }
      });
      preview.querySelector(".backup-folders").append(row);
    }
    info.mounts.forEach(p => bindFolder(mounts, p, "选择只读项目「"+p+"」的目录"));
    if (info.light) {
      bindFolder(sources, "theory", "另选理论文献库");
      bindFolder(sources, "primary", "另选一手资料库");
    }
    get("restore").onclick = async () => {
      if (!await confirmAction("切换到恢复的副本？", "当前库保留，可从这里切回。页面将重新载入，请先保存编辑。", "确认恢复")) return;
      if (pane.isConnected) work("正在恢复到独立副本…", () =>
        switchTo("restore", {name, ticket:info.ticket, mounts, sources}));
    };
    preview.scrollIntoView({block:"nearest"});
  });
  get("previous").onclick = async () => {
    if (!await confirmAction("切回上一个资料库？", "两份资料各自保留，修改不会合并。请先保存编辑。", "确认切回")) return;
    if (pane.isConnected) work("正在检查原资料库…", () => switchTo("previous", {}));
  };
  describe();
  work("正在读取备份列表…", () => refresh(null));
}

window.addEventListener("load", () => {
  try {
    const action = sessionStorage.getItem("paper-library-switched");
    sessionStorage.removeItem("paper-library-switched");
    if (action) toast((action === "previous" ? "已切回上一个资料库。" : "已恢复到新副本。") +
      "请同步双库，并重新连接助手。", "info");
  } catch { /* Storage may be unavailable. */ }
});
