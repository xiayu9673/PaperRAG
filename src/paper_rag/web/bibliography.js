// Verify already indexed theory PDFs. Draft decisions and the optional local file stay in this dialog.
(function bibliography(){
  "use strict";
  const labels = {
    title: "题名", author: "作者", year: "年份", venue: "刊名", volume: "卷",
    issue: "期", journal_page_range: "刊页", doi: "DOI",
  };
  const states = {matched:"已匹配", ambiguous:"待辨认", unmatched:"未匹配", manual:"本机题录", unavailable:"暂不可用"};
  const modes = {
    current:"确认当前值", external:"采用书目", safe:"批选书目", manual:"手动填写",
    clear:"确认留空", reset:"恢复自动", suggested:"采用推算页码",
  };
  const call = (action, data) => api("/api/bibliography/" + action, {
    method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify({kb:"theory", ...data}),
  });
  const release = preview => {
    if (preview?.preview_id) call("close", {preview_id:preview.preview_id}).catch(() => {});
  };
  const hint = text => text ? `<small>${esc(text)}</small>` : "";
  const title = row => row.current.title || row.relative_path.split("/").pop();
  const available = row => row.status !== "unavailable";
  const chosen = row => row.matches.find(m => m.id === row.matchId);
  const keys = object => Object.keys(object);
  const edited = row => keys(row.choices).length > 0;
  const conflict = (row, key) => row.conflicts?.[key]?.length || chosen(row)?.conflicts.includes(key);
  const pageWarning = row => chosen(row)?.page_warning ||
    ([row.current.journal_page_range, row.suggested_page_range, chosen(row)?.fields.journal_page_range]
      .some(pages => /[+,、]/.test((pages || "").normalize("NFKC")))
      ? "不连续刊页不参与批选。请核对续页后单独选择。" : "");
  function safeFields(row) {
    const match = chosen(row);
    if (row.status !== "matched" || row.matches.length !== 1 || !match) return [];
    return match.safe.filter(key => Object.hasOwn(labels, key) && match.fields[key] &&
      !(key === "journal_page_range" && pageWarning(row)) &&
      !row.choices[key] && !row.confirmed[key] && !conflict(row,key));
  }

  // An expired preview can be refreshed without losing work only while its evidence is identical.
  function sameEvidence(before, after) {
    const {selected, choices, matchId, ...record} = before;
    return JSON.stringify(record) === JSON.stringify(after);
  }

  function readFile(file) {
    if (file.size > 8 * 1024 * 1024) throw new StudioProblem("书目超过 8 MiB。请分批导出后重新选择。");
    if (!file.size) throw new StudioProblem("所选文件为空。请重新选择书目。");
    return new Promise((resolve,reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve({filename:file.name, content_base64:reader.result.split(",")[1]});
      reader.onerror = () => reject(new StudioProblem("无法读取书目。请核对文件位置和读取权限。"));
      reader.readAsDataURL(file);
    });
  }

  function download(result) {
    const bytes = Uint8Array.from(atob(result.content_base64), c => c.charCodeAt(0));
    const link = document.createElement("a");
    link.download = result.filename.replace(/[/\\:*?"<>|\x00-\x1f]/g,"_");
    link.href = URL.createObjectURL(new Blob([bytes], {type:"application/octet-stream"}));
    document.body.append(link);
    link.click();
    link.remove();
    if (!window.paperRagNativeDownloads) setTimeout(() => URL.revokeObjectURL(link.href), 30000);
  }

  function publicationHint(row) {
    const d = row.imprint;
    if (!d) return "";
    const line = entries => {
      const groups = new Map();
      for (const [name, label, suffix = ""] of entries) {
        const proof = d[name];
        if (!proof) continue;
        const page = proof.source?.match(/PDF 第\s*\d+\s*页/)?.[0] || "";
        if (!groups.has(page)) groups.set(page, []);
        groups.get(page).push(label + proof.value + suffix);
      }
      return [...groups].map(([page, facts]) =>
        facts.join(" · ") + (page ? "（" + page + "）" : "")
      ).join(" · ");
    };
    const issue = line([["year","刊年候选 "," 年"], ["issue","第 "," 期"], ["total_issue","总第 "," 期"]]);
    const dates = line([["online_date","网络首发 "], ["received_date","收稿 "]]);
    return '<div data-bib-imprint>' + hint(issue) + hint(dates) +
      hint(d.note) + '</div>';
  }

  function field(row, key) {
    const label = labels[key], entry = row.choices[key], match = chosen(row);
    const current = row.current[key], saved = row.confirmed[key], external = match?.fields[key];
    const pages = key === "journal_page_range" && row.suggested_page_range;
    const source = saved ? `已核 · ${saved.source}` : row.provenance[key];
    const options = ["", ...(current && !saved ? ["current"] : []), ...(external ? ["external"] : []),
      ...(entry?.mode === "safe" ? ["safe"] : []), ...(pages ? ["suggested"] : []),
      "manual", ...(!saved || current ? ["clear"] : []), ...(saved ? ["reset"] : [])];
    const conflictText = conflict(row,key) ? `<small class="bib-warn">有冲突${row.conflicts?.[key]?.length ?
      " · " + esc(row.conflicts[key].join(" / ")) : ""}</small>` : "";
    return `<div class="bib-field" data-field="${key}">
      <strong>${key === "year" && row.imprint ? "刊年" : label}</strong>
      <div>${esc(current || (saved ? "已留空" : "—"))}${hint(source)}${conflictText}
        ${saved ? hint("恢复自动后为 " + (row.automatic[key] || "空")) : ""}
        ${key === "author" && match?.author_ambiguous
          ? '<small class="bib-warn">请核对署名人数。多位作者可手动用顿号分隔。</small>' : ""}
        ${pages ? hint("按原页推算 " + pages) : ""}
        ${key === "journal_page_range" && pageWarning(row)
          ? `<small class="bib-warn">${esc(pageWarning(row))}</small>` : ""}</div>
      <div>${esc(external || "—")}${match?.date_review?.[key] ? hint(match.date_review[key]) : external && !conflict(row,key) &&
        !(key === "journal_page_range" && pageWarning(row)) && !(key === "author" && match?.author_ambiguous) ?
        hint(!current ? "可补缺" : external === current ? "与当前一致" : "") : ""}</div>
      <div><select aria-label="${label}的核对决定">${options.map(mode =>
        `<option value="${mode}" ${entry?.mode === mode ? "selected" : ""}>${modes[mode] || "不更改"}</option>`).join("")}</select>
        <input aria-label="手动填写${label}" type="text" autocomplete="off" placeholder="填写${label}" spellcheck="false"
          value="${esc(entry?.value)}" ${entry?.mode === "manual" ? "" : "hidden"} /></div>
    </div>`;
  }

  function diff(row,fields) {
    const match = chosen(row);
    return `<section><strong>${esc(title(row))}</strong>${hint(row.relative_path)}
      ${Object.entries(fields).map(([key,after]) => {
        const choice = row.choices[key];
        const external = ["safe","external"].includes(choice.mode);
        return `<div class="bib-change"><strong>${labels[key]}</strong><span>${esc(row.current[key] || "空")}</span>
          <span>→</span><span>${esc(after || "留空")}${hint(modes[choice.mode] + (external ? " #" + match.id : ""))}</span></div>`;
      }).join("")}</section>`;
  }

  function open(launcher, scope) {
    if (document.querySelector("dialog.bibliography[open]")) return;
    const single = !!scope.relative_paths;
    const name = single ? scope.relative_paths[0] : scope.topic === "__root__" ? "未归类"
      : scope.topic || "全部理论文献";
    const dialog = document.createElement("dialog");
    dialog.className = "bibliography";
    dialog.setAttribute("aria-labelledby","bib-title");
    dialog.innerHTML = `
      <header class="modal-header"><h3 id="bib-title">题录核对</h3>
        <span title="${esc(name)}">${esc(name)}</span>
        <button id="bib-close" class="icon-btn" aria-label="关闭题录核对">✕</button></header>
      <fieldset id="bib-controls">
        <div class="bib-toolbar">
          <input type="file" accept=".ris,.txt,.json,.bib,.bibtex,.csljson,.csl-json" id="bib-file" hidden>
          <button id="bib-pick" class="btn btn-secondary btn-sm">选择本机书目…</button>
          <span id="bib-source"></span>
          <button id="bib-remove" class="btn btn-ghost btn-xs" hidden>移除书目</button>
          <button id="bib-reload" class="btn btn-ghost btn-sm">刷新</button>
          <button id="bib-undo" class="btn btn-secondary btn-sm" hidden>撤销上一批</button>
        </div>
        <div id="bib-body">
          <section class="bib-index" aria-label="已同步的 PDF">
            <input type="search" id="bib-search" autocomplete="off" spellcheck="false" placeholder="筛选题名、作者、文件名" aria-label="筛选文献">
            <div class="bib-filter">
              <label><input type="checkbox" id="bib-all">全选筛选结果</label><span id="bib-count"></span>
            </div>
            <div id="bib-list"></div>
          </section>
          <section id="bib-detail" tabindex="0" aria-label="逐字段核对"></section>
        </div>
        <footer>
          <span id="bib-total"></span>
          <button class="btn btn-secondary btn-sm" id="bib-safe" title="仅预选匹配可靠的相同字段和空缺字段，跳过冲突、已有决定和手写项">批选一致项和缺项</button>
          <button class="btn btn-secondary btn-sm" id="bib-export">导出所选…</button>
          <button class="btn btn-primary btn-sm" id="bib-preview">预览更改</button>
        </footer>
      </fieldset>
      <div id="bib-message" role="status"></div>`;
    document.body.append(dialog);
    const el = id => dialog.querySelector("#bib-" + id);
    const rows = () => preview?.rows || [];
    const selected = () => rows().filter(row => row.selected);
    const pending = () => rows().filter(edited);
    let preview, active, visible = [], source = {}, busy = false, drawerRequest = 0;
    const message = (text, error = false) => {
      el("message").textContent = text;
      el("message").classList.toggle("bib-warn", error);
    };

    function controls() {
      const shown = visible.filter(available);
      const count = shown.filter(row => row.selected).length;
      el("all").checked = count > 0 && count === shown.length;
      el("all").indeterminate = count > 0 && count < shown.length;
      el("all").disabled = !shown.length;
      const docs = selected(), edits = pending();
      const safe = docs.reduce((n,row) => n + safeFields(row).length,0);
      const hidden = docs.length - count;
      el("total").textContent = `已选 ${docs.length} 篇${hidden ? "（含筛选外 " + hidden + " 篇）" : ""} · ${edits.length} 篇待确认`;
      el("safe").hidden = !source.filename;
      el("safe").disabled = !safe;
      el("safe").textContent = "批选一致项和缺项" + (safe ? `（${safe}）` : "");
      el("export").disabled = !docs.length;
      el("preview").disabled = !edits.length;
      el("undo").hidden = !preview?.last_batch;
      el("remove").hidden = !source.filename;
      const sourceLabel = source.filename ? `${source.filename} · ${preview?.record_count || 0} 条，${preview?.unmatched_count || 0} 条未匹配`
        : "可选 Zotero 导出的 RIS、CSL-JSON 或 BibTeX，也可直接核对";
      el("source").textContent = el("source").title = sourceLabel;
    }

    function rowStatus(row) {
      return [states[row.status], edited(row) ? `待确认 ${keys(row.choices).length} 项` :
        keys(row.confirmed).length ? `已核 ${keys(row.confirmed).length} 项` : ""].filter(Boolean).join(" · ");
    }

    function updateRow(row) {
      const node = el("list").children[visible.indexOf(row)];
      if (!node) return;
      node.querySelector("input").checked = row.selected;
      node.querySelector("small").textContent = rowStatus(row);
    }

    function list(filtering = false) {
      const q = el("search").value.toLowerCase().trim();
      visible = rows().filter(row => [row.relative_path,title(row),row.current.author,row.current.doi]
        .some(v => (v || "").toLowerCase().includes(q)));
      if (filtering && !visible.includes(active)) { active = visible[0]; detail(); }
      el("count").textContent = `${visible.length} / ${rows().length} 篇`;
      el("list").innerHTML = visible.map((row,i) =>
        `<div class="bib-doc" data-row="${i}">
          <input type="checkbox" aria-label="选择 ${esc(row.relative_path)}" ${row.selected ? "checked" : ""} ${available(row) ? "" : "disabled"}>
          <button aria-pressed="${row === active}" title="${esc(row.relative_path)}">${esc(title(row))}
            ${hint(rowStatus(row))}</button>
        </div>`).join("") || hint(rows().length ? "没有符合筛选条件的文献。" : "暂无已同步 PDF。");
      controls();
    }

    function detail() {
      const row = active;
      el("detail").scrollTop = 0;
      if (!row) {
        el("detail").textContent = rows().length ? "请调整筛选条件。" : "请先导入 PDF 并同步，或切换子库后再核对。";
        return;
      }
      const heading = `<strong>${esc(title(row))}</strong>${hint(row.relative_path)}`;
      if (!available(row)) {
        el("detail").innerHTML = heading + hint(row.error || "暂时无法核对。请检查原件并重新同步。");
        return;
      }
      const match = chosen(row);
      const pick = row.matches.length > 1 ? `<select id="bib-match" aria-label="选择书目候选">
        <option value="">多条候选，请逐条辨认</option>
        ${row.matches.map(m => `<option value="${esc(m.id)}" ${m === match ? "selected" : ""}>${esc(
          [`#${m.id}`,m.fields.title,m.fields.author,m.fields.year,m.reason].filter(Boolean).join(" · "))}</option>`).join("")}
        </select>` : "";
      const reason = match ? `书目 #${match.id} · ${match.reason}` :
        row.status === "unmatched" ? "书目没有匹配记录。可直接核对当前值或手动填写。" : "";
      el("detail").innerHTML = `${heading}${publicationHint(row)}${pick}${hint(reason)}
        <div class="bib-columns"><strong>字段</strong><strong>当前值与来源</strong>
          <strong>书目候选</strong><strong>本次决定</strong></div>
        ${keys(labels).map(key => field(row,key)).join("")}`;
    }

    async function run(text, work, writing = false) {
      if (busy || !dialog.open) return;
      busy = true;
      el("controls").disabled = true;
      el("close").disabled = writing;
      message(text);
      try { await work(); }
      catch (err) { if (dialog.open) message(issueMessage(err),true); }
      finally {
        busy = false;
        el("controls").disabled = false;
        el("close").disabled = false;
      }
    }

    async function load(input, notice = "") {
      const next = input instanceof File ? await readFile(input) : input;
      if (!dialog.open) return;
      const response = await call("preview", {...scope,...next});
      if (!dialog.open) return release(response);
      const drafts = new Map((input === source ? pending() : []).map(row => [row.relative_path,row]));
      const reusable = new Map();
      if (drafts.size) {
        for (const row of response.rows) {
          const old = drafts.get(row.relative_path);
          if (old && sameEvidence(old,row)) reusable.set(row.relative_path,old);
        }
        const changed = drafts.size - reusable.size;
        if (changed && !await confirmAction("有文献或候选发生变化",
          `刷新后将清除 ${changed} 篇文献未保存的决定，其余保留。取消可返回原预览。`, "刷新并重新核对")) {
          release(response);
          message("已保留原预览。部分资料有变化，请刷新后重新核对。",true);
          return;
        }
        notice = `已刷新，保留 ${reusable.size} 篇资料中未保存的决定。请重新预览更改。`;
      }
      const checked = new Set(selected().map(r => r.relative_path));
      const previous = active?.relative_path;
      release(preview);
      preview = response;
      source = next;
      for (const row of rows()) {
        row.confirmed ||= {};
        row.current ||= {};
        const old = reusable.get(row.relative_path);
        row.choices = old?.choices || {};
        row.matches ||= [];
        row.matchId = old?.matchId ?? (row.matches.length === 1 ? row.matches[0].id : null);
        row.selected = available(row) && (checked.has(row.relative_path) || single);
      }
      el("search").value = "";
      active = rows().find(r => r.relative_path === previous) || rows().find(r => r.matches.length) || rows().find(available) || rows()[0];
      list();
      detail();
      message(notice || (source.filename ?
        "勾选文献后可批选值相同或待补的字段。冲突、待核署名或刊页、多条候选和已有决定需逐项核对。" :
        "只在本机核对已同步的 PDF。确认后更新题录，保留原件与手写备注。"));
    }

    async function replaceSource(input) {
      if (input !== source && pending().length && !await confirmAction("重新核对书目",
        "载入成功后将清除本次尚未保存的决定。", "重新载入")) return;
      await run("正在本机核对题录…", () => load(input));
    }

    function select(targets, checked) {
      targets.forEach(row => {
        row.selected = checked;
        if (!checked) row.choices = {};
      });
      if (targets.length === 1) { updateRow(targets[0]); controls(); }
      else list();
      if (!checked && targets.includes(active)) detail();
    }

    async function toggle(checkbox, targets) {
      const checked = checkbox.checked;
      if (!checked && targets.some(edited) && !await confirmAction("取消勾选文献",
        "将同时清除这些文献尚未保存的决定。", "取消勾选")) {
        checkbox.checked = true;
        return;
      }
      select(targets,checked);
    }

    async function changeField(event) {
      const target = event.target, row = active;
      if (target.id === "bib-match") {
        const linked = keys(row.choices).filter(key => row.choices[key].mode === "external");
        if (linked.length && !await confirmAction("切换书目候选",
          "切换后将取消取自上一条候选的待确认字段，其他决定保留。","切换候选")) {
          target.value = row.matchId;
          return;
        }
        linked.forEach(key => delete row.choices[key]);
        row.matchId = target.value === "" ? null : Number(target.value);
        updateRow(row);
        controls();
        detail();
        el("match").focus();
        return;
      }
      if (target.tagName !== "SELECT") return;
      const wrap = target.closest("[data-field]"), key = wrap.dataset.field;
      const manual = wrap.querySelector("input"), mode = target.value;
      const choice = {mode};
      if (mode === "manual") choice.value = manual.value;
      if (["external","safe"].includes(mode)) choice.id = row.matchId;
      if (mode) {
        row.choices[key] = choice;
        row.selected = true;
      } else delete row.choices[key];
      manual.hidden = mode !== "manual";
      if (!manual.hidden) manual.focus();
      updateRow(row);
      controls();
    }

    async function refreshDrawer() {
      const doc = state.drawerDoc;
      if (doc?.kb !== "theory" || doc.relative_path !== scope.relative_paths[0]) return;
      const request = ++drawerRequest;
      try {
        const qs = new URLSearchParams({kb:"theory", rel_path:doc.relative_path});
        const fresh = await api(`/api/file/preview?${qs}`);
        if (state.drawerDoc !== doc || doc.pdf_revision !== fresh.pdf_revision || request !== drawerRequest) return;
        doc.title = fresh.title;
        $("drawer-title").textContent = $("drawer-title").title = doc.title;
        for (const [id,key] of [["ann-year","year_or_date"],["ann-author","author_or_role"]]) {
          if ($(id).value === (doc.annotation[key] || "")) $(id).value = fresh.annotation[key] || "";
          doc.annotation[key] = fresh.annotation[key];
        }
      } catch {
        toast("题录更改已保存。重新打开文献可查看最新资料。");
      }
    }

    async function commit(action, data) {
      const undo = action === "undo";
      await run(undo ? "正在撤销…" : "正在保存题录…", async () => {
        const result = await call(action, {...data,confirmed:true});
        const done = `已${undo ? "撤销" : "保存"} ${result.documents} 篇文献的 ${result.fields} 个字段。`;
        rows().forEach(row => row.choices = {});
        void refreshAfterChange();
        if (single) void refreshDrawer();
        try { await load(source,done); }
        catch {
          // Never allow a second write from a stale preview, even if the post-save read failed.
          release(preview);
          preview = active = null;
          list();
          el("detail").textContent = "点击「刷新」重新读取已保存的题录。";
          message(done + "题录列表未能刷新，请点「刷新」。",true);
        }
      },true);
    }

    async function undo() {
      const batch = preview.last_batch;
      if (!await confirmAction("撤销理论库上一批题录更改",
        `将恢复整批 ${batch.count} 篇的 ${batch.fields} 个字段，范围可能超出当前所选文献。` +
        (batch.at ? `\n保存时间　${new Date(batch.at).toLocaleString()}` : "") + (pending().length ? "\n本次未保存的决定也会清除。" : ""),
        "撤销整批")) return;
      await commit("undo",{batch_id:batch.id});
    }

    function secondary(titleText,content,confirmLabel,callback) {
      const d = document.createElement("dialog");
      d.className = "bib-secondary";
      d.setAttribute("aria-label",titleText);
      d.innerHTML = `<header class="modal-header"><h3>${esc(titleText)}</h3></header>
        <div class="modal-body">${content}</div>
        <footer><button class="btn btn-secondary btn-sm" autofocus>取消</button>
          <button class="btn btn-primary btn-sm">${esc(confirmLabel)}</button></footer>`;
      document.body.append(d);
      d.onclose = () => d.remove();
      d.querySelector(".btn-secondary").onclick = () => d.close();
      d.querySelector(".btn-primary").onclick = () => { d.close(); callback(d); };
      d.showModal();
    }

    async function review() {
      const docs = pending();
      for (const row of docs) {
        const missing = keys(row.choices).find(k => row.choices[k].mode === "manual" && !row.choices[k].value.trim());
        if (missing) {
          active = row;
          el("search").value = "";
          list();
          detail();
          el("detail").querySelector(`[data-field="${missing}"] input`).focus();
          message(`请填写${labels[missing]}，要留空请改选「确认留空」。`,true);
          return;
        }
      }
      const data = {preview_id:preview.preview_id,
        changes:docs.map(row => ({relative_path:row.relative_path,fields:row.choices}))};
      const lookup = new Map(docs.map(row => [row.relative_path,row]));
      await run("正在核对本次实际更改…",async () => {
        const plan = await call("plan",data);
        if (!dialog.open) return;
        message("请核对原值和拟保存的值，重复的决定已跳过。");
        secondary(`确认 ${plan.documents} 篇 · ${plan.fields} 个字段`,
          "确认当前值也会记为已核。恢复自动将移除对应的人工决定。" +
          plan.changes.map(change => diff(lookup.get(change.relative_path),change.fields)).join(""),
          "确认写入", () => commit("apply", data));
      });
    }

    function exportDocs() {
      const paths = selected().map(row => row.relative_path);
      secondary(`导出所选 ${paths.length} 篇题录`, `<div class="bib-form">
        <details><summary>查看所选文献</summary>${paths.map(hint).join("")}</details>
        <label>文件格式 <select id="bib-format"><option value="ris">RIS</option>
          <option value="csl">CSL-JSON</option><option value="bibtex">BibTeX</option><option value="csv">CSV</option></select></label>
        <label><input id="bib-confirmed" type="checkbox">仅导出已核字段</label>
        ${hint("仅导出题名、作者、年份、刊名、卷、期、刊页和 DOI 的已保存值，不含路径和备注。仅导出已核字段时，题名和 DOI 都未核实的文献将跳过。")}</div>`, "生成文件", d => {
        const format = d.querySelector("#bib-format").value;
        const confirmed_only = d.querySelector("#bib-confirmed").checked;
        run("正在本机生成文件…",async () => {
          const result = await call("export",{preview_id:preview.preview_id,relative_paths:paths,format,confirmed_only});
          if (!dialog.open) return;
          if (result.count) download(result);
          message(`已生成 ${result.count} 篇，跳过 ${result.skipped} 篇。` +
            (result.count ? "请查看保存窗口或下载记录。" : "请先核对题录或调整导出范围。"));
        });
      });
    }

    async function close() {
      if (el("close").disabled) return;
      if (pending().length && !await confirmAction("关闭题录核对",
        "本次尚未保存的决定将丢失，已保存的题录不受影响。","放弃并关闭")) return;
      dialog.close();
      release(preview);
      launcher.focus({preventScroll:true});
      dialog.remove();
    }

    el("close").onclick = close;
    dialog.oncancel = e => { e.preventDefault(); close(); };
    el("pick").onclick = () => el("file").click();
    el("file").onchange = e => {
      const file = e.target.files[0];
      e.target.value = "";
      if (file) replaceSource(file);
    };
    el("remove").onclick = () => replaceSource({});
    el("reload").onclick = () => replaceSource(source);
    el("search").oninput = () => list(true);
    el("all").onchange = e => toggle(e.target,visible.filter(available));
    el("list").onchange = e => toggle(e.target,[visible[e.target.closest("[data-row]").dataset.row]]);
    el("list").onclick = e => {
      const button = e.target.closest("button");
      if (!button) return;
      active = visible[button.closest("[data-row]").dataset.row];
      el("list").querySelector('[aria-pressed="true"]')?.setAttribute("aria-pressed","false");
      button.setAttribute("aria-pressed","true");
      detail();
    };
    el("detail").onchange = changeField;
    el("detail").oninput = e => {
      if (e.target.tagName === "INPUT") active.choices[e.target.closest("[data-field]").dataset.field].value = e.target.value;
    };
    el("safe").onclick = () => {
      let total = 0;
      for (const row of selected()) {
        for (const key of safeFields(row)) {
          row.choices[key] = {mode:"safe",id:row.matchId};
          total++;
        }
      }
      list();
      detail();
      message(`已勾选 ${total} 个字段，尚未写入。冲突、待核署名或刊页、多条候选和已有决定均跳过。`);
    };
    el("undo").onclick = undo;
    el("preview").onclick = review;
    el("export").onclick = exportDocs;
    dialog.showModal();
    controls();
    replaceSource({});
  }

  $("btn-bibliography").onclick = e => {
    if (state.browserScope.kb === "theory") open(e.currentTarget,{topic:state.browserScope.sub_kb});
  };
  $("btn-drawer-bibliography").onclick = e => {
    const doc = state.drawerDoc;
    if (doc?.kb === "theory" && doc.extension === ".pdf" && doc.doc_id) open(e.currentTarget,{relative_paths:[doc.relative_path]});
  };
})();
