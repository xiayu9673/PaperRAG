/* Cross-process syncs live longer than an HTTP request or an open Studio window. */
window.SyncJobs = (() => {
  const jobs = new Map(), pending = new Map(), waiters = new Map();
  const queries = new Set(), retrying = new Set();
  const hiddenKey = "paper_rag_sync_hidden:" + READER_LIBRARY;
  const requestKey = "paper_rag_sync_requests:" + READER_LIBRARY;
  const sources = {studio: "工作台", mcp: "MCP 助手", cli: "命令行"};
  let timer, refreshing, refreshOverviewTimer, initialized = false, failures = 0;
  let disconnected = "", changedLibrary = false;

  // Only opaque identifiers are kept across page reloads, never filenames or reports.
  function readIds(storage, key) {
    try {
      return JSON.parse(window[storage].getItem(key) || "[]").filter(id => /^[\w-]{4,64}$/.test(id));
    } catch { return []; }
  }
  const hidden = new Set(readIds("localStorage", hiddenKey));
  window.addEventListener("storage", event => {
    if (event.key !== hiddenKey) return;
    for (const id of readIds("localStorage", hiddenKey)) hidden.add(id);
    renderTaskDock();
  });
  const submitted = new Set(readIds("sessionStorage", requestKey));
  for (const id of submitted) pending.set(id, {});
  function saveIds(storage, key, ids) {
    try { window[storage].setItem(key, JSON.stringify([...ids].slice(-100))); }
    catch { /* In-memory tracking still works. */ }
  }
  function forgetRequest(id) {
    pending.delete(id);
    if (submitted.delete(id)) saveIds("sessionStorage", requestKey, submitted);
  }
  function dismiss(id) {
    if (pending.has(id)) return forgetRequest(id);
    hidden.add(id);
    saveIds("localStorage", hiddenKey, hidden);
  }
  function active(kb, project = "") {
    const matches = meta => meta.kb === kb && (meta.project || "") === (project || "");
    for (const task of jobs.values()) if (task.status === "running" && matches(task.meta)) return task;
    for (const [id, meta] of pending) {
      if (matches(meta) || (!meta.kb && kb === "all")) return {task_id:id, unconfirmed:true};
    }
  }

  // The deadline only bounds the connection. Never repeat a POST on an uncertain outcome.
  async function request(url, opts = {}) {
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 8000);
    try { return await api(url, {...opts, signal:controller.signal, cache:"no-store"}); }
    finally { clearTimeout(timeout); }
  }
  function accept(task, notify = true) {
    const id = task.task_id, previous = jobs.get(id);
    if (previous && previous.status !== "running" && task.status === "running") return;
    jobs.set(id, task);
    if (task.status === "running") return;
    waiters.get(id)?.(task);
    waiters.delete(id);
    if (!notify || (previous && previous.status !== "running")) return;
    if (!hidden.has(id) && !task.meta.retried_by) taskFinished(task);
    clearTimeout(refreshOverviewTimer);
    refreshOverviewTimer = setTimeout(() => refreshAfterChange("同步已结束。请刷新盘点核对最新结果。"), 150);
  }
  function waitFor(id) {
    if (jobs.get(id)?.status !== "running") return Promise.resolve(jobs.get(id));
    return new Promise(resolve => waiters.set(id, resolve));
  }
  function schedule() {
    clearTimeout(timer);
    if (document.hidden || changedLibrary) return;
    const busy = [...jobs.values()].some(task => task.status === "running") ||
      [...pending.values()].some(meta => !meta.notFound);
    timer = setTimeout(refresh, failures ? calcTaskBackoffMs(failures - 1) : busy ? 1500 : 20000);
  }
  function connectionError(err) {
    if (err.libraryChanged && !changedLibrary) {
      changedLibrary = true;
      for (const resolve of waiters.values()) resolve({status:"error"});
      waiters.clear();
      jobs.clear();
      pending.clear();
      toast(issueMessage(err), "error");
    }
    disconnected = "进度暂未更新，正在重新连接本机工作台。";
    failures++;
  }
  async function lookup(id) {
    if (queries.has(id)) return;
    const missingAck = pending.get(id);
    const known = jobs.get(id);
    queries.add(id);
    renderTaskDock();
    try {
      const key = missingAck ? "request_id" : "task_id";
      const {task} = await request("/api/sync/jobs?" + key + "=" + encodeURIComponent(id));
      if (!task?.task_id) throw new Error();
      if (changedLibrary) return;
      if (missingAck) forgetRequest(id);
      accept(task);
      disconnected = "";
      failures = 0;
      return task;
    } catch (err) {
      if (err.status !== 404) connectionError(err);
      else if (missingAck) {
        // A slow admission can finish after the first lookup. Retry reads only.
        missingAck.misses = (missingAck.misses || 0) + 1;
        missingAck.notFound = missingAck.misses >= 3;
      } else if (known && jobs.get(id) === known) {
        accept({task_id:id, kind:"sync", title:"增量同步", status:"attention", meta:{},
          stage_label:"未找到原同步记录，请刷新盘点核对待同步资料。"});
      }
    } finally {
      queries.delete(id);
      renderTaskDock();
      schedule();
    }
  }
  async function refresh() {
    if (refreshing || changedLibrary) return refreshing;
    clearTimeout(timer);
    const before = new Map(jobs);
    refreshing = (async () => {
      try {
        const {tasks} = await request("/api/sync/jobs");
        if (changedLibrary || !Array.isArray(tasks)) return;
        disconnected = "";
        failures = 0;
        const listed = new Set();
        for (const task of tasks) {
          const id = task.task_id;
          listed.add(id);
          // A newer submission or a direct lookup may already have returned.
          if (jobs.get(id) === before.get(id)) accept(task, initialized || !!before.get(id));
        }
        initialized = true;
        const lookups = [];
        for (const [id, old] of before) {
          if (listed.has(id) || jobs.get(id) !== old) continue;
          if (old.status === "running") lookups.push(lookup(id));
          else jobs.delete(id);
        }
        for (const [id, meta] of pending) {
          // A slow inventory can finish after the short 404 retry window.
          // Confirm the receipt via its alias, even if its task is already
          // terminal and the notification no longer offers a query button.
          if (!meta.notFound || listed.has(id)) lookups.push(lookup(id));
        }
        await Promise.all(lookups);
      } catch (err) { connectionError(err); }
      finally {
        refreshing = null;
        renderTaskDock();
        schedule();
      }
    })();
    return refreshing;
  }

  async function submit({kb, project, retryTaskId, taskId, headers}) {
    const target = retryTaskId ? {retry_task_id:retryTaskId} : {kb, project:project || null};
    submitted.add(taskId);
    saveIds("sessionStorage", requestKey, submitted);
    let result;
    try {
      result = await request("/api/sync", {method:"POST", headers,
        body:JSON.stringify({...target, background:true, request_id:taskId})});
      if (!result.task?.task_id && !result.report && !result.already_running) throw new Error();
    } catch (err) {
      if (err.status >= 400 && err.status < 500 && err.status !== 408) {
        forgetRequest(taskId);
        throw err;
      }
      pending.set(taskId, {kb, project, retry_of:retryTaskId});
      const task = await lookup(taskId);
      return task ? {task} : {unconfirmed:true};
    }
    forgetRequest(taskId);
    if (changedLibrary) return {unconfirmed:true};
    if (result.task) {
      accept(result.task);
      renderTaskDock();
      schedule();
      // A repeated request can point to a finished task. Its actual state wins.
      const current = jobs.get(result.task.task_id);
      if (current.status === "running") {
        const label = current.stage === "queued" ? "排队中" : result.already_running ? "同步进行中" : "已受理";
        flashNotification(label, "info", "在通知中心查看同步进度");
      } else if (result.already_running) {
        const done = current.status === "done";
        flashNotification(done ? "同步完成" : "需处理", done ? "success" : "error",
          "已找回原任务，未重复提交。" + (current.summary || current.error || current.stage_label));
      }
      result.task = current;
    }
    return result;
  }

  function merge(map) {
    const superseded = new Set();
    for (const [id, task] of jobs) {
      if (task.meta.retry_of) superseded.add(task.meta.retry_of);
      if (task.meta.retried_by) superseded.add(id);
      const existing = map.get(id);
      if (existing && existing.status !== "running" && task.status === "running") continue;
      const title = task.title + " · " + (sources[task.meta.source] || "本机");
      const prefix = task.stage_label + "，";
      const summary = task.status === "done" && task.summary?.startsWith(prefix)
        ? task.summary.slice(prefix.length) : task.summary;
      map.set(id, {...task, syncJob:true, title, summary});
    }
    for (const [id, meta] of pending) {
      if (map.has(id)) continue;
      map.set(id, {task_id:id, kind:"sync", syncJob:true, unconfirmed:true, status:"attention", meta,
        title:"增量同步 · 工作台", stage_label:meta.notFound
          ? "未查到原请求。请稍后重新查询或刷新盘点。"
          : "正在核对原请求，尚未确认同步是否开始。"});
    }
    // Collapse no-op syncs before applying dismissals, or an older card reappears.
    const unchanged = new Set();
    const newest = [...map.values()].filter(t => t.kind === "sync")
      .sort((a,b) => String(b.updated_at || "").localeCompare(String(a.updated_at || "")));
    for (const task of newest) {
      const id = task.task_id;
      if (task.status === "done" && task.meta?.no_changes) {
        const key = JSON.stringify([task.meta.kb, task.meta.project || ""]);
        if (unchanged.has(key)) map.delete(id);
        unchanged.add(key);
      }
      if (hidden.has(id) || superseded.has(id) || state.tasks.dismissed.has(id)) map.delete(id);
    }
  }
  function actions(task) {
    const {meta, task_id:id, status} = task;
    const querying = queries.has(id);
    const retryable = meta.retryable && !task.unconfirmed && ["attention", "error"].includes(status);
    const busy = retrying.has(id) || active(meta.kb, meta.project);
    const counts = [[meta.completed_count, "已处理成功"], [meta.searchable_count, "可检索"],
      [meta.processing_count, "处理中"], [meta.review_count, "需检查"], [meta.skipped_count, "跳过"],
      [status === "running" && meta.failed_count, "失败"],
      [meta.remaining_count == null ? null : Math.max(0, meta.remaining_count - (meta.processing_count || 0)), "待处理"]]
      .filter(([n]) => Number.isInteger(n) && n > 0).map(([n,label]) => label + " " + n + " 份");
    if (status === "running" && meta.kb === "all" && meta.active_kb) {
      counts.unshift(meta.active_kb === "theory" ? "理论文献库" : "一手资料库");
    }
    if (meta.total_batches && meta.batch_index) counts.push(`第 ${meta.batch_index} / ${meta.total_batches} 批`);
    if (meta.page_start && meta.page_end) counts.push(`第 ${meta.page_start}–${meta.page_end} 页`);
    if (meta.chunks_total) counts.push(`切片 ${meta.chunks_done ?? 0} / ${meta.chunks_total}`);
    const issueCount = meta.issue_count || meta.issues?.length;
    return `
      ${counts.length ? `<div class="task-card-detail">${esc(counts.join(" · "))}</div>` : ""}
      ${task.unconfirmed ? '<div class="task-card-detail">未重复提交。</div>' : ""}
      ${disconnected && (task.unconfirmed || status === "running" || retryable)
        ? `<div class="task-card-detail">${esc(disconnected)}</div>` : ""}
      <details class="batch-failures">
        <summary>查看同步详情${issueCount ? "和处理办法（" + esc(issueCount) + "）" : ""}</summary>
        ${status === "attention" && task.summary ? `<div>${esc(task.summary)}</div>` : ""}
        ${issueCount > meta.issues?.length ? `<div>仅显示前 ${meta.issues.length} 条提醒</div>` : ""}
        ${task.started_at ? `<div>${meta.force_reindex ? "强制重建" : "同步"}开始　${esc(new Date(task.started_at).toLocaleString("zh-CN"))}</div>` : ""}
        <div>${task.unconfirmed ? "请求" : "任务"}编号　${esc(id)}</div>
        ${meta.retry_of && !task.unconfirmed ? `<div>仅重试未完成项 · 原任务 ${esc(meta.retry_of)}</div>` : ""}
        ${(meta.issues || []).map(item => `<div><strong>${esc(item.file)}</strong> · ${esc(item.reason)}</div>`).join("")}
      </details>
      ${status === "running" || task.unconfirmed ? `<button type="button" class="btn btn-xs btn-secondary"
        data-sync-action="query" ${querying || changedLibrary ? "disabled" : ""}>${querying ? "查询中…" : "重新查询"}</button>` : ""}
      ${retryable ? `<button type="button" class="btn btn-xs btn-secondary" data-sync-action="retry"
        ${busy || changedLibrary ? "disabled" : ""}>${retrying.has(id) ? "正在提交…" : "重试未完成项"}</button>` : ""}`;
  }
  async function action(task, button) {
    const id = task.task_id;
    if (button.disabled || changedLibrary) return;
    if (button.dataset.syncAction === "query") return lookup(id);
    if (retrying.has(id) || !task.meta.retryable) return;
    retrying.add(id);
    renderTaskDock();
    try { await runSync(task.meta.kb, task.meta.project, {retryTaskId:id}); }
    finally { retrying.delete(id); renderTaskDock(); }
  }

  document.addEventListener("visibilitychange", () => document.hidden ? clearTimeout(timer) : refresh());
  document.addEventListener("DOMContentLoaded", refresh);
  return {refresh, submit, active, waitFor, merge, dismiss, actions, action};
})();
