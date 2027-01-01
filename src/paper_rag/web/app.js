/* Paper RAG Studio — Local Desktop Visual Workbench */

const CLEAN_STATUS_LABELS = {
  raw: ["原始未洗", "badge-neutral"],
  needs_review: ["待校对", "badge-warn"],
  cleaned: ["已校对", "badge-teal"],
  verified: ["已核验", "badge-success"],
};

// A restored copy must not inherit an unrelated research topic or recording link.
const recoveredId = document.documentElement?.dataset?.recovered;
const librarySuffix = recoveredId ? ":" + recoveredId : "";
const SAVED_PROJECT_KEY = "paper_rag_selected_project" + librarySuffix;
const EXPANDED_SUBKBS_KEY = "paper_rag_expanded_subkbs" + librarySuffix;
const SAVED_SORT_KEY = "paper_rag_browser_sort" + librarySuffix;
// A window keeps its original library identity even if another window restores a backup.
const READER_LIBRARY = document.documentElement?.dataset?.library || "";
const READER_POS_KEY = "paper_rag_reader_pos:" + READER_LIBRARY;
const READER_POS_MAX_ENTRIES = 400;
const VALID_BROWSER_SORTS = new Set([
  "default",
  "mtime_desc",
  "mtime_asc",
  "year_desc",
  "year_asc",
  "title_asc",
  "title_desc",
  "author_asc",
  "author_desc",
  "subkb_asc",
  "subkb_desc",
  "clean_asc",
  "clean_desc",
]);
const BROWSER_SORT_COLLATOR =
  typeof Intl !== "undefined" && typeof Intl.Collator === "function"
    ? new Intl.Collator("zh-CN", { numeric: true, sensitivity: "base" })
    : { compare: (a, b) => String(a || "").localeCompare(String(b || "")) };

function loadSavedBrowserSort() {
  try {
    const raw = localStorage.getItem(SAVED_SORT_KEY);
    const parsed = raw ? JSON.parse(raw) : null;
    const out = { theory: "default", primary: "default" };
    if (parsed && typeof parsed === "object") {
      if (VALID_BROWSER_SORTS.has(parsed.theory)) out.theory = parsed.theory;
      if (VALID_BROWSER_SORTS.has(parsed.primary)) out.primary = parsed.primary;
    }
    return out;
  } catch {
    return { theory: "default", primary: "default" };
  }
}

function saveBrowserSortMap(map) {
  try {
    localStorage.setItem(SAVED_SORT_KEY, JSON.stringify(map));
  } catch {
    // ignore storage quota errors
  }
}

function loadExpandedSubKbs() {
  try {
    const raw = localStorage.getItem(EXPANDED_SUBKBS_KEY);
    const parsed = raw ? JSON.parse(raw) : [];
    return new Set(Array.isArray(parsed) ? parsed.filter((k) => typeof k === "string") : []);
  } catch {
    return new Set();
  }
}

const state = {
  overview: null,
  overviewReqSeq: 0,
  activeView: "dashboard", // 'dashboard' | 'browser' | 'search' | 'cleaning'
  selectedProject: localStorage.getItem(SAVED_PROJECT_KEY) || "default",
  expandedSubKbs: loadExpandedSubKbs(),
  browserScope: {
    kb: "theory", // 'theory' | 'primary'
    project: "",
    sub_kb: "", // "" = all, "__root__" = uncategorized, or folder path
  },
  browserFiles: [],
  browserGaps: [],
  quickGapDrafts: new Map(),
  quickGapScope: JSON.stringify(["theory", "", ""]),
  browserSort: loadSavedBrowserSort(),
  browserReqSeq: 0,
  loadedBrowserScope: null,
  allOpenGaps: [],
  hiddenReminder: "",
  offlineDismissed: false,
  dashGapFilter: "all",
  searchKb: "theory",
  searchReqSeq: 0,
  searchAbort: null,
  lastSearchInputKey: "",
  searchResultsStale: false,
  drawerDoc: null,
  drawerReqSeq: 0,
  drawerFullscreen: false,
  drawerInspectorOpen: false,
  drawerActiveTab: "preview",
  drawerHideEvidence: false,
  drawerOpenedFromHit: false,
  drawerReaderTouched: false,
  drawerRestoredHintPending: "",
  readerPosTimer: null,
  readerPosPending: null,
  readerPosLastSent: new Map(),
  readerPosWrites: new Map(),
  readerLibraryChanged: false,
  fsHintTimer: null,
  readingNoteDirty: false,
  readingNoteTimer: null,
  readingNoteLastSaved: "",
  navHistory: [],
  navIndex: -1,
  isNavigatingHistory: false,
  allFilesCache: null,
  filesCacheEpoch: 0,
  gsearch: {
    open: false,
    items: [],
    activeIdx: 0,
    fulltextHits: null,
    fulltextQuery: "",
    loadingFulltext: false,
    fulltextReqSeq: 0,
  },
  tasks: {
    active: [],
    recent: [],
    eventSource: null,
    reconnectTimer: null,
    reconnectAttempt: 0,
    pollTimer: null,
    pollAttempt: 0,
    pollActive: false,
    visibilityBound: false,
    reviewJobs: new Map(),
    finished: new Set(),
    receivedSnapshot: false,
    snapshotOrder: -1,
    dismissed: new Set(),
    listeners: new Map(),
    clientUploads: new Map(),
    lastUploadTaskId: "",
    uploadHideTimer: null,
  },
};

const $ = (id) => document.getElementById(id);

function esc(str) {
  return String(str ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#39;");
}

let notificationTimer;

function notificationRestingLabel(button) {
  const needsReview = button.dataset.indicator === "attention";
  button.title = needsReview ? "通知中心有需要处理的消息，请查看后单独关闭" : "通知中心";
  $("notification-label").textContent = needsReview ? "需处理" : "通知中心";
}

function showNotificationCenter(open) {
  const panel = $("notification-center");
  const button = $("btn-notifications");
  panel.classList.toggle("hidden", !open);
  button.setAttribute("aria-expanded", String(open));
  if (open) {
    renderTaskDock();
    window.ReviewUI?.refreshNotifications?.();
    window.SyncJobs?.refresh();
    $("btn-close-notifications").focus();
  }
}

// Only the brief feedback inside the button expires. The feed remains available.
function flashNotification(label, kind, message, duration = 3000) {
  const button = $("btn-notifications");
  if (!button) return;
  clearTimeout(notificationTimer);
  button.dataset.flash = kind;
  button.title = String(message || label);
  $("notification-label").textContent = label;
  notificationTimer = setTimeout(() => {
    delete button.dataset.flash;
    notificationRestingLabel(button);
  }, duration);
}

function toast(msg, kind = "info", durationMs = 3000) {
  const container = $("toast-container");
  const el = document.createElement("div");
  el.className = `toast ${kind}`;
  el.textContent = msg;
  if (kind === "error") {
    el.setAttribute("role", "alert");
    const close = document.createElement("button");
    close.type = "button";
    close.textContent = "关闭";
    close.addEventListener("click", () => { el.remove(); renderTaskDock(); });
    el.appendChild(close);
  }
  container.appendChild(el);
  if (container.childElementCount > 30) {
    (container.querySelector(".toast:not(.error)") || container.firstElementChild)?.remove();
  }
  const label = kind === "error" ? "需处理"
    : String(msg).includes("已复制") ? "已复制"
    : String(msg).length <= 5 ? msg
    : String(msg).includes("已保存") ? "已保存" : "新通知";
  flashNotification(label, kind, msg, durationMs);
  renderTaskDock();
  return el;
}

class StudioProblem extends Error {}

function issueMessage(err) {
  return err instanceof StudioProblem ? err.message : "操作未完成。请刷新工作台，核对当前内容后再试。";
}

const offlineMessage = "无法连接本机工作台。请确认桌面软件正在运行，再刷新页面。";
const uncertainMessage = "还无法确认操作结果。请先刷新并核对已有内容，再决定是否重试。";

function requestError(data, method) {
  const fallback = !method || method === "GET" ? offlineMessage : uncertainMessage;
  const err = new StudioProblem(data?.user_message || fallback);
  err.modelHelp = data?.model_help;
  err.field = data?.field;
  return err;
}

async function searchFrames(response, onPreview) {
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let pending = "";
  try {
    while (true) {
      const {value, done} = await reader.read();
      pending += decoder.decode(value, {stream: !done});
      const lines = pending.split("\n");
      pending = lines.pop();
      for (const line of lines) {
        if (!line) continue;
        const frame = JSON.parse(line);
        if (frame.phase === "preview") onPreview(frame);
        else return frame;
      }
      if (done) throw new Error();
    }
  } finally {
    reader.releaseLock();
  }
}

async function api(url, opts = {}, onPreview = null) {
  let res, data;
  try {
    const id = document.documentElement?.dataset?.library;
    if (id) opts = {...opts, headers:{...opts.headers, "X-PaperRAG-Library":id}};
    res = await fetch(url, opts);
    data = onPreview && res.headers?.get?.("content-type")?.includes("application/x-ndjson")
      ? await searchFrames(res, onPreview) : await res.json();
  } catch {
    throw requestError(null, opts.method);
  }
  if (!res.ok || data == null || (onPreview && data.user_message && !data.ok)) {
    const error = requestError(data, opts.method);
    error.status = res.status;
    error.libraryChanged = data?.library_changed === true;
    throw error;
  }
  return data;
}

function fieldIssue(form, err) {
  if (!form?.isConnected) return;
  const name = err.field === "project" && form.elements.new_project ? "new_project" : err.field;
  const field = name && form.elements.namedItem(name);
  form.querySelector(".field-issue")?.remove();
  form.querySelector('[aria-invalid="true"]')?.removeAttribute("aria-invalid");
  const notice = document.createElement("div");
  notice.className = "field-issue";
  notice.setAttribute("role", "alert");
  notice.textContent = issueMessage(err);
  if (field) {
    field.setAttribute("aria-invalid", "true");
    notice.id = "correction-" + form.id;
    field.setAttribute("aria-errormessage", notice.id);
    (field.closest("label") || field).after(notice);
    field.focus();
  } else {
    const footer = form.querySelector(".modal-footer");
    if (footer) footer.before(notice);
    else form.appendChild(notice);
  }
  form.addEventListener("input", () => {
    notice.remove();
    field?.removeAttribute("aria-invalid");
    field?.removeAttribute("aria-errormessage");
  }, {once: true});
}

function refreshIssue(message) {
  const box = $("refresh-issue");
  delete box.dataset.scopeIssue;
  box.innerHTML = `<div>${esc(message)}</div><button type="button" class="btn btn-secondary btn-sm">刷新列表</button>`;
  box.classList.remove("hidden");
  box.querySelector("button")?.addEventListener("click", async (event) => {
    const btn = event.currentTarget;
    btn.disabled = true;
    try { await refreshOverview(); }
    catch { btn.disabled = false; }
  });
}

// A failed follow-up read must never turn a confirmed write into a failed write.
async function refreshAfterChange(message = "更改已保存，列表还没有更新。请刷新后查看。") {
  try {
    await refreshOverview();
    return true;
  } catch {
    refreshIssue(message);
    return false;
  }
}

function genTaskId(prefix = "task") {
  const rnd = Math.random().toString(36).slice(2, 8);
  return `${prefix}-${Date.now().toString(36)}-${rnd}`;
}

function formatDuration(ms) {
  const n = Number(ms);
  if (!Number.isFinite(n) || n < 0) return "";
  if (n < 1000) return `${Math.round(n)} ms`;
  const totalSec = Math.round(n / 1000);
  if (totalSec < 60) return `${(n / 1000).toFixed(n < 10000 ? 1 : 0)} 秒`;
  const min = Math.floor(totalSec / 60);
  const sec = totalSec % 60;
  return `${min} 分 ${sec} 秒`;
}

function formatBytes(bytes) {
  const n = Number(bytes);
  if (!Number.isFinite(n) || n <= 0) return "0 B";
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
  if (n < 1024 * 1024 * 1024) return `${(n / 1024 / 1024).toFixed(2)} MB`;
  return `${(n / 1024 / 1024 / 1024).toFixed(2)} GB`;
}

function getTaskById(taskId) {
  if (!taskId) return null;
  const active = state.tasks.active.find((t) => t.task_id === taskId);
  if (active) return active;
  const recent = state.tasks.recent.find((t) => t.task_id === taskId);
  if (recent) return recent;
  return state.tasks.clientUploads.get(taskId) || null;
}

function setClientTaskState(taskId, patch) {
  const prev = state.tasks.clientUploads.get(taskId) || {
    task_id: taskId,
    status: "running",
    percent: null,
    show_in_dock: true,
    steps: [],
  };
  const next = { ...prev, ...patch, task_id: taskId };
  if (next.status === "running") {
    state.tasks.dismissed.delete(taskId);
  }
  state.tasks.clientUploads.set(taskId, next);
  const listeners = state.tasks.listeners.get(taskId);
  if (listeners) {
    listeners.forEach((cb) => {
      try {
        cb(next);
      } catch {
        // Ignore subscriber error
      }
    });
  }
  renderTaskDock();
  renderUploadInlineProgress();
}

function clearClientTaskState(taskId) {
  if (!taskId) return;
  state.tasks.clientUploads.delete(taskId);
}

function subscribeTask(taskId, cb) {
  if (!taskId || typeof cb !== "function") return () => {};
  let set = state.tasks.listeners.get(taskId);
  if (!set) {
    set = new Set();
    state.tasks.listeners.set(taskId, set);
  }
  set.add(cb);
  const existing = getTaskById(taskId);
  if (existing) {
    try {
      cb(existing);
    } catch {
      // Ignore subscriber error
    }
  }
  return () => {
    const s = state.tasks.listeners.get(taskId);
    if (!s) return;
    s.delete(cb);
    if (!s.size) state.tasks.listeners.delete(taskId);
  };
}

function renderTaskStepsHtml(steps) {
  if (!Array.isArray(steps) || !steps.length) return "";
  return `<div class="task-steps">${steps
    .map((s) => {
      const isRunning = s.status === "running" || s.status === "active";
      const cls =
        s.status === "done"
          ? "done"
          : isRunning
          ? "active"
          : s.status === "error"
          ? "error"
          : "";
      const icon =
        s.status === "done"
          ? "✓"
          : isRunning
          ? "●"
          : s.status === "error"
          ? "✕"
          : "○";
      return `<span class="task-step-chip ${esc(cls)}" title="${esc(s.detail || s.label)}">${icon} ${esc(s.label)}</span>`;
    })
    .join("")}</div>`;
}

function renderTaskProgressHtml(task, { compact = false, showSteps = true, isQueued = false } = {}) {
  if (!task) return "";
  const status = task.status || "running";
  const isDone = status === "done";
  const stopped = status === "stopped";
  const stopping = status === "running" && Boolean(task.meta?.stopping);
  const stoppedLabel = task.meta?.cancelled_from_queue ? "已取消排队" : "已停止";
  const isErr = status === "error";
  const attention = status === "attention";
  const queued = status === "running" && (task.stage === "queued" || Boolean(isQueued));
  const hasPct = typeof task.percent === "number" && Number.isFinite(task.percent);
  const pct = isDone ? 100 : queued || stopping ? null : hasPct ? Math.max(0, Math.min(100, task.percent)) : null;
  const fillClasses = ["task-progress-fill"];
  if (isDone) fillClasses.push("done");
  else if (isErr) fillClasses.push("error");
  else if (pct === null) fillClasses.push("indeterminate");

  const pctText = stopped ? stoppedLabel : stopping ? "正在停止" : attention ? "" : isDone
    ? "100%"
    : isErr
    ? "失败"
    : queued
    ? "排队中"
    : pct !== null
    ? `${Math.round(pct)}%`
    : "进行中";

  const countText =
    !attention && !isErr && !queued && typeof task.total === "number" && task.total > 0
      ? `${task.current ?? 0}/${task.total}`
      : "";
  const timingParts = [];
  if (task.elapsed_ms) timingParts.push(`已耗时 ${formatDuration(task.elapsed_ms)}`);
  if (status === "running" && !queued && !stopping && task.eta_ms) {
    timingParts.push(`预计剩余 ${formatDuration(task.eta_ms)}`);
  }

  const displayStageLabel = queued
    ? task.stage === "queued" && task.stage_label
      ? task.stage_label
      : "排队等待中"
    : task.stage_label || task.title || (stopped ? stoppedLabel : "任务进行中");

  const displayDetail = isErr
    ? task.error || task.detail
    : isDone && (task.kind === "summary_batch" || task.kind === "local_ocr_batch" || task.kind === "transcription")
    ? task.detail
    : isDone && task.summary
    ? task.summary
    : queued
    ? task.stage === "queued" && task.detail
      ? task.detail
      : ""
    : task.detail;

  const trackHtml = `
    <div class="task-progress-track ${compact ? "compact" : ""}">
      <div class="${fillClasses.join(" ")}" style="width:${pct !== null ? `${pct}%` : "34%"}"></div>
    </div>
  `;

  return `
    <div class="task-card-head">
      <div class="task-card-title">${esc(displayStageLabel)}</div>
      ${attention || (stopped && displayStageLabel===stoppedLabel) ? "" : `<div class="task-card-pct">${esc([countText, pctText].filter(Boolean).join(" · "))}</div>`}
    </div>
    ${attention || isErr || stopped ? "" : trackHtml}
    ${!attention && displayDetail && displayDetail !== displayStageLabel ? `<div class="task-card-detail">${esc(displayDetail)}</div>` : ""}
    ${!attention && !isErr && timingParts.length ? `<div class="task-card-foot"><span>${esc(timingParts.join(" · "))}</span><span>${esc(stopped || stopping ? "" : queued ? "排队等待中" : status === "running" ? "处理中" : "已完成")}</span></div>` : ""}
    ${showSteps && !stopped ? renderTaskStepsHtml(task.steps) : ""}
  `;
}

function renderUploadInlineProgress() {
  const box = $("upload-inline-progress");
  if (!box) return;
  const isUploadTask = (t) => t && (t.kind === "upload" || t.kind === "file_upload");
  const activeUpload =
    state.tasks.active.find(isUploadTask) ||
    Array.from(state.tasks.clientUploads.values()).find(
      (t) => isUploadTask(t) && !state.tasks.dismissed.has(t.task_id)
    );
  let target = activeUpload;
  if (!target && state.tasks.lastUploadTaskId) {
    target = state.tasks.recent.find((t) => t.task_id === state.tasks.lastUploadTaskId) || null;
  }
  if (!target || ["error", "attention"].includes(target.status)) {
    box.classList.add("hidden");
    box.innerHTML = "";
    return;
  }
  state.tasks.lastUploadTaskId = target.task_id;
  box.classList.remove("hidden");
  box.innerHTML = renderTaskProgressHtml(target, { showSteps: true });
  if (target.status !== "running") {
    const hideDelay = target.status === "done" ? 3000 : 5000;
    if (state.tasks.uploadHideTimer) clearTimeout(state.tasks.uploadHideTimer);
    state.tasks.uploadHideTimer = setTimeout(() => {
      const stillActive = state.tasks.active.find(isUploadTask);
      if (!stillActive) {
        state.tasks.lastUploadTaskId = "";
        renderUploadInlineProgress();
      }
    }, hideDelay);
  } else if (state.tasks.uploadHideTimer) {
    clearTimeout(state.tasks.uploadHideTimer);
    state.tasks.uploadHideTimer = null;
  }
}

function taskFinished(task) {
  const {finished} = state.tasks;
  if (finished.has(task.task_id) || task.show_in_dock === false) return;
  finished.add(task.task_id);
  if (finished.size > 80) finished.delete(finished.values().next().value);
  if (task.status === "stopped") return flashNotification("已停止", "info", task.detail);
  const ok = task.status === "done";
  const label = task.kind === "review" ? "清洗完成" : "任务完成";
  flashNotification(ok ? label : "需处理", ok ? "success" : "error", task.summary || task.error || task.detail);
}

function recordReviewJob(job) {
  if (!job?.task_id || state.tasks.dismissed.has(job.task_id)) return;
  const jobs = state.tasks.reviewJobs;
  const previous = jobs.get(job.task_id);
  if (previous && previous.status !== "running" && job.status === "running") return;
  // Resuming a review creates a new progress task for the same job.
  for (const [id, row] of jobs) {
    if (row.id === job.id && id !== job.task_id) {
      state.tasks.dismissed.add(id);
      jobs.delete(id);
    }
  }
  jobs.set(job.task_id, job);
  if (jobs.size > 12) jobs.delete(jobs.keys().next().value);
  if (previous?.status === "running" && job.status !== "running") {
    taskFinished({...job, kind:"review"});
  }
  renderTaskDock();
}

function renderTaskDock() {
  const dock = $("task-dock");
  if (!dock) return;

  const map = new Map();
  for (const t of state.tasks.clientUploads.values()) {
    if (t.show_in_dock === false || state.tasks.dismissed.has(t.task_id)) continue;
    map.set(t.task_id, t);
  }
  for (const t of state.tasks.recent || []) {
    if (t.show_in_dock === false || state.tasks.dismissed.has(t.task_id)) continue;
    map.set(t.task_id, t);
  }
  for (const t of state.tasks.active || []) {
    if (t.show_in_dock !== false) {
      state.tasks.dismissed.delete(t.task_id);
      map.set(t.task_id, t);
    }
  }

  window.SyncJobs?.merge(map);
  for (const [id, job] of state.tasks.reviewJobs) {
    if (state.tasks.dismissed.has(id)) continue;
    const task = map.get(id);
    if (task && task.status !== "running" && job.status === "running") continue;
    map.set(id, {...task, kind: "review", task_id: id, status: job.status, job,
      meta: {...task?.meta, project: job.project, job_id: job.id}});
  }
  const modalTask = $("modal-body")?.querySelector("#modal-task-progress")?.dataset?.taskId;
  if (modalTask) map.delete(modalTask);
  const problem = t => t.status === "error" || t.status === "attention";
  const isQueuedActive = t => t.status === "running" && (t.stage === "queued" || Boolean(t.meta?.queued));
  const items = Array.from(map.values()).sort((a, b) => {
    if (problem(a) !== problem(b)) return problem(a) ? -1 : 1;
    const aRun = a.status === "running";
    const bRun = b.status === "running";
    if (aRun !== bRun) return aRun ? -1 : 1;
    if (aRun && bRun) {
      const aQ = isQueuedActive(a);
      const bQ = isQueuedActive(b);
      if (aQ !== bQ) return aQ ? -1 : 1;
      return String(b.started_at || "").localeCompare(String(a.started_at || ""));
    }
    return String(b.updated_at || "").localeCompare(String(a.updated_at || ""));
  });

  const messages = $("toast-container");
  const count = messages?.childElementCount || 0;
  const running = items.filter(t => t.status === "running").length;
  const runningNow = items.filter(t => t.status === "running" && !isQueuedActive(t)).length;
  const queuedNow = items.filter(isQueuedActive).length;
  const errors = items.filter(t => t.status === "error" || t.status === "attention").length;
  const attention = errors || messages?.querySelector(".toast.error");
  const button = $("btn-notifications");
  if (button) {
    if (attention || running) button.dataset.indicator = attention ? "attention" : "running";
    else delete button.dataset.indicator;
    button.setAttribute?.("aria-label", attention ? "通知中心，有消息需处理" : "通知中心");
    if (!button.dataset.flash) notificationRestingLabel(button);
  }
  const clearable = items.some(t => t.status !== "running" && !problem(t))
    || messages?.querySelector(".toast:not(.error)");
  const empty = !items.length && !count;
  $("notification-empty")?.classList.toggle("hidden", !empty);
  dock.classList.toggle("hidden", empty);
  if (empty) {
    state.tasks.lastDockHtml = "";
    state.tasks.dockMap = new Map();
    dock.innerHTML = "";
    if (state.overview?.summary) renderSyncBanner();
    return;
  }

  const done = items.filter(t => t.status === "done").length;
  const failed = items.filter(t => t.status === "error").length;
  const stopped = items.filter(t => t.status === "stopped").length;
  const headerLabel = [
    runningNow && `${runningNow} 项进行中`,
    queuedNow && `${queuedNow} 项排队中`,
    done && `已完成 ${done} 项`,
    failed && (done ? `${failed} 项失败` : `处理失败（${failed} 项）`),
    (errors-failed) && `${errors-failed} 项需检查`,
    stopped && `已停止 ${stopped} 项`,
    !items.length && "最近消息",
  ].filter(Boolean).join(" · ");
  const working = items.some(t => t.status === "running" && !isQueuedActive(t) && (t.percent > 0 || t.current > 0));
  const isTaskQueued = t => isQueuedActive(t) ||
    (!t.syncJob && t.kind !== "local_ocr_batch" && t.status === "running" && working && !t.percent && (t.stage === "scan" || t.stage === "sync"));

  state.tasks.dockMap = map;
  const nextHtml = `
    <div class="task-dock-header">
      <span>${esc(headerLabel)}</span>
      ${clearable ? `<button type="button" class="btn btn-xs btn-ghost" id="btn-task-clear" title="保留进行中和需要处理的消息">清除已结束</button>` : ""}
    </div>
    <div class="task-dock-body">
      ${items
        .map((t) => {
          const dismiss = problem(t) ? '<button type="button" class="btn btn-xs btn-ghost" data-dismiss-problem>知道了，关闭</button>' : "";
          if (t.kind === "review" && window.ReviewUI) return window.ReviewUI.taskCard(t, dismiss);
          const queued = isTaskQueued(t);
          return `<div class="task-card ${esc(t.status || "running")}" data-task-id="${esc(t.task_id)}">
            ${t.title && t.stage_label ? `<div class="tiny-meta" style="margin-bottom:3px;color:var(--ink-muted)">${esc(t.title)}</div>` : ""}
            ${renderTaskProgressHtml(t, { compact: true, showSteps: t.status === "running", isQueued: queued })}
            ${t.kind === "transcription" ? window.TranscriptionUI?.buttons(t) || "" : ""}
            ${t.kind === "review_publish" ? '<button type="button" class="btn btn-xs btn-secondary review-publish-open">查看批量发布</button>' : ""}
            ${t.kind === "summary_batch" ? batchTaskActions(t) : ""}
            ${t.kind === "local_ocr_batch" ? ocrBatchTaskActions(t) : ""}
            ${t.kind === "gap_analysis" ? `
              <button type="button" class="btn btn-xs btn-ghost gap-open">查看诊断</button>
              ${t.status === "running" && !t.meta?.stopping ? '<button type="button" class="btn btn-xs btn-secondary gap-stop">停止后续请求</button>' : ""}` : ""}
            ${t.syncJob ? window.SyncJobs.actions(t) : t.meta?.issues?.length ? `<details class="batch-failures">
              <summary>查看详情和处理办法（${t.meta.issues.length}）</summary>
              ${t.meta.issues.map(item => `<div><strong>${esc(item.file)}</strong> · ${esc(item.reason)}</div>`).join("")}
            </details>` : ""}
            ${dismiss}
          </div>`;
        })
        .join("")}
    </div>
  `;
  if (nextHtml === state.tasks.lastDockHtml && dock.innerHTML) {
    if (state.overview?.summary) renderSyncBanner();
    return;
  }
  state.tasks.lastDockHtml = nextHtml;
  const priorScroll = dock.parentElement?.scrollTop;
  const focused = document.activeElement;
  const focusedTask = focused?.closest?.("#task-dock .task-card")?.dataset.taskId;
  const focusKey = el => el.dataset.syncAction || (el.tagName === "SUMMARY" ? "summary" : "");
  const expanded = new Set();
  dock.querySelectorAll?.(".task-card details[open]").forEach(el => expanded.add(el.closest(".task-card").dataset.taskId));
  dock.innerHTML = nextHtml;

  dock.querySelectorAll?.(".task-card details").forEach(el => {
    el.open = expanded.has(el.closest(".task-card").dataset.taskId);
  });
  // A progress update replaces the card markup. Preserve keyboard access to its controls.
  if (focusedTask && focusKey(focused)) {
    dock.querySelectorAll?.(".task-card summary, [data-sync-action]").forEach(el => {
      if (el.closest(".task-card").dataset.taskId === focusedTask && focusKey(el) === focusKey(focused)) {
        el.focus({preventScroll: true});
      }
    });
  }
  dock.querySelectorAll?.("[data-sync-action]").forEach(btn => btn.onclick = () => {
    const task = state.tasks.dockMap?.get(btn.closest(".task-card").dataset.taskId);
    if (task?.syncJob) window.SyncJobs.action(task, btn);
  });
  dock.querySelectorAll?.("[data-transcription]").forEach(btn => btn.onclick = () => {
    const task = state.tasks.dockMap?.get(btn.closest(".task-card").dataset.taskId);
    if (task) window.TranscriptionUI.action(task, btn);
  });
  dock.querySelectorAll?.(".review-publish-open").forEach(btn => btn.onclick = () => {
    const task = state.tasks.dockMap?.get(btn.closest(".task-card").dataset.taskId);
    if (task) window.ReviewUI.showPublicationTask(task.meta.project);
  });
  dock.querySelectorAll?.(".batch-stop").forEach((btn) => btn.addEventListener("click", async () => {
    btn.disabled = true;
    const wasQueued = btn.dataset.queued === "1";
    try {
      await api("/api/ai/summarize-batch/" + encodeURIComponent(btn.dataset.job) + "/cancel", {method: "POST"});
      toast(wasQueued ? "已取消排队。" : "已停止安排新请求。正在生成的摘要会继续保存。");
      await refreshTasksOnce();
    } catch (err) {
      toast(issueMessage(err), "error");
      btn.disabled = false;
    }
  }));
  dock.querySelectorAll?.(".ocr-batch-stop").forEach((btn) => btn.addEventListener("click", async () => {
    btn.disabled = true;
    const wasQueued = btn.dataset.queued === "1";
    try {
      await api("/api/ocr/batch/" + encodeURIComponent(btn.dataset.job) + "/cancel", {method: "POST"});
      toast(wasQueued ? "已取消排队。" : "已停止安排后续识别。当前文档识别完成后将自动结束。");
      await refreshTasksOnce();
    } catch (err) {
      toast(issueMessage(err), "error");
      btn.disabled = false;
    }
  }));
  if (priorScroll) dock.parentElement.scrollTop = priorScroll;
  dock.querySelectorAll?.(".review-job button").forEach(btn => btn.onclick = () => {
    const task = state.tasks.dockMap?.get(btn.closest(".task-card").dataset.taskId);
    if (task) window.ReviewUI.taskAction(btn, task);
  });
  dock.querySelectorAll?.(".gap-open, .gap-stop").forEach(btn => btn.onclick = async () => {
    const job = state.tasks.dockMap?.get(btn.closest(".task-card").dataset.taskId);
    if (!job) return;
    if (btn.classList.contains("gap-open")) {
      showNotificationCenter(false);
      return openAiGapAnalysisModal(job.meta.scope);
    }
    try { await stopDiagnosis(job.task_id); } catch (err) { toast(issueMessage(err), "error"); }
  });
  const dismissTask = t => {
    if (!t || t.status === "running") return;
    state.tasks.reviewJobs.delete(t.task_id);
    state.tasks.dismissed.add(t.task_id);
    if (t.kind === "sync") window.SyncJobs?.dismiss(t.task_id);
    state.tasks.clientUploads.delete(t.task_id);
  };
  dock.querySelectorAll?.("[data-dismiss-problem]").forEach(btn => {
    btn.onclick = () => {
      dismissTask(state.tasks.dockMap?.get(btn.closest(".task-card").dataset.taskId));
      renderTaskDock();
    };
  });
  dock.querySelector("#btn-task-clear")?.addEventListener("click", () => {
    messages?.querySelectorAll?.(".toast:not(.error)").forEach(el => el.remove());
    Array.from(state.tasks.dockMap?.values() || []).filter(t => !problem(t)).forEach(dismissTask);
    renderTaskDock();
  });
  if (state.overview?.summary) renderSyncBanner();
}

function applyTaskSnapshot(snap) {
  if (!snap || typeof snap !== "object") return;
  // A delayed /api/tasks response can arrive after a completion event.
  // Reject it before updating messages, retry actions or progress listeners.
  if (Number.isSafeInteger(snap.snapshot_order)) {
    if (snap.snapshot_order <= state.tasks.snapshotOrder) return;
    state.tasks.snapshotOrder = snap.snapshot_order;
  }
  state.offlineDismissed = false;
  $("offline-notice")?.classList.add("hidden");
  const active = Array.isArray(snap.active) ? snap.active : [];
  const recent = Array.isArray(snap.recent) ? snap.recent : [];
  // Active first, then newest results. A retry supersedes the old attempt, even on reload.
  window.TranscriptionUI?.snapshot(active, recent);
  const seenReviews = new Set();
  for (const t of [...active, ...recent]) {
    if (t.kind !== "review" || !t.meta?.job_id) continue;
    if (seenReviews.has(t.meta.job_id)) {
      state.tasks.dismissed.add(t.task_id);
      state.tasks.reviewJobs.delete(t.task_id);
      continue;
    }
    seenReviews.add(t.meta.job_id);
    // Polling in the reader pauses when the user switches pages. Keep the card live.
    const job = state.tasks.reviewJobs.get(t.task_id);
    if (job?.status === "running") {
      state.tasks.reviewJobs.set(t.task_id, {
        ...job, status: t.status, detail: t.error || t.summary || t.detail || job.detail,
        done: t.current ?? job.done, added: t.meta.added ?? job.added,
        chars_sent: t.meta.chars_sent ?? job.chars_sent, usage: t.meta.usage ?? job.usage,
      });
    }
  }
  const previous = new Set(state.tasks.recent.map(t => t.task_id));
  if (state.tasks.receivedSnapshot) {
    for (const t of [...recent].reverse()) {
      if (!previous.has(t.task_id) && !state.tasks.dismissed.has(t.task_id)) taskFinished(t);
    }
  }
  state.tasks.receivedSnapshot = true;
  state.tasks.active = active;
  state.tasks.recent = recent;
  const latestBatch = recent.find(t => t.kind === "summary_batch");
  if (latestBatch && latestBatch.task_id !== state.lastSummaryBatch) {
    state.lastSummaryBatch = latestBatch.task_id;
    invalidateFrontendSearchCache();
    if (state.activeView === "browser") refreshBrowserView({ propagate: false });
  }
  const ocrState = active.filter(t => t.kind==="local_ocr_batch").map(t =>
    [t.task_id, t.current, t.stage==="queued", !!t.meta?.stopping]);
  const ocrKey = JSON.stringify(ocrState);
  const changedOcr = state.ocrKey !== ocrKey;
  state.ocrKey = ocrKey;
  const latestOcrBatch = recent.find(t => t.kind === "local_ocr_batch");
  if (latestOcrBatch && latestOcrBatch.task_id !== state.lastOcrBatch) {
    clearTimeout(state.ocrRefresh);
    state.lastOcrBatch = latestOcrBatch.task_id;
    invalidateFrontendSearchCache();
    refreshOverview().catch(() => {});
  } else if (changedOcr && ocrState.length && state.overview) {
    if (state.activeView === "browser" && state.loadedBrowserScope) renderFileTable();
    // Only refresh at document boundaries, never for every page or vector.
    clearTimeout(state.ocrRefresh);
    if (ocrState.some(([,done])=>done>0)) {
      state.ocrRefresh=setTimeout(()=>refreshOverview().catch(()=>{}),350);
    }
  }

  const byId = new Map();
  for (const t of recent) byId.set(t.task_id, t);
  for (const t of active) {
    byId.set(t.task_id, t);
    // Server now owns progress for this task; remove client-only pre-upload placeholder once server has it
    if (t.status === "running") {
      state.tasks.clientUploads.delete(t.task_id);
    }
  }
  for (const t of recent) {
    state.tasks.clientUploads.delete(t.task_id);
  }

  for (const [taskId, listeners] of state.tasks.listeners.entries()) {
    const t = byId.get(taskId);
    if (!t) continue;
    listeners.forEach((cb) => {
      try {
        cb(t);
      } catch {
        // Ignore subscriber error
      }
    });
  }

  renderUploadInlineProgress();
  renderTaskDock();
}

const TASK_RECONNECT_BASE_MS = 2000;
const TASK_RECONNECT_MAX_MS = 30000;
const TASK_POLL_BASE_MS = 2000;
const TASK_POLL_MAX_MS = 30000;

function calcTaskBackoffMs(attempt, baseMs = TASK_RECONNECT_BASE_MS, maxMs = TASK_RECONNECT_MAX_MS) {
  const n = Math.max(0, Number(attempt) || 0);
  return Math.min(maxMs, baseMs * Math.pow(2, n));
}

function stopFallbackPoll() {
  state.tasks.pollActive = false;
  if (state.tasks.pollTimer) {
    clearTimeout(state.tasks.pollTimer);
    state.tasks.pollTimer = null;
  }
}

async function refreshTasksOnce() {
  try {
    const snap = await api("/api/tasks");
    applyTaskSnapshot(snap);
    return snap;
  } catch {
    if (!state.offlineDismissed) $("offline-notice")?.classList.remove("hidden");
    return null;
  }
}

function scheduleFallbackPoll() {
  if (!state.tasks.pollActive || state.tasks.pollTimer || document.hidden) return;
  const delay = calcTaskBackoffMs(state.tasks.pollAttempt, TASK_POLL_BASE_MS, TASK_POLL_MAX_MS);
  state.tasks.pollTimer = setTimeout(async () => {
    state.tasks.pollTimer = null;
    if (!state.tasks.pollActive || document.hidden) return;
    const snap = await refreshTasksOnce();
    if (snap && Array.isArray(snap.active) && snap.active.length > 0) {
      state.tasks.pollAttempt = 0;
    } else {
      state.tasks.pollAttempt += 1;
    }
    if (state.tasks.pollActive && !document.hidden) {
      scheduleFallbackPoll();
    }
  }, delay);
}

function startFallbackPoll() {
  state.tasks.pollActive = true;
  scheduleFallbackPoll();
}

function scheduleTaskReconnect() {
  if (state.tasks.reconnectTimer || document.hidden) return;
  const delay = calcTaskBackoffMs(
    state.tasks.reconnectAttempt,
    TASK_RECONNECT_BASE_MS,
    TASK_RECONNECT_MAX_MS
  );
  state.tasks.reconnectAttempt += 1;
  state.tasks.reconnectTimer = setTimeout(() => {
    state.tasks.reconnectTimer = null;
    if (!document.hidden) {
      initTaskStream();
    }
  }, delay);
}

function bindTaskVisibilityListener() {
  if (state.tasks.visibilityBound) return;
  state.tasks.visibilityBound = true;
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) {
      if (state.tasks.pollTimer) {
        clearTimeout(state.tasks.pollTimer);
        state.tasks.pollTimer = null;
      }
      if (state.tasks.reconnectTimer) {
        clearTimeout(state.tasks.reconnectTimer);
        state.tasks.reconnectTimer = null;
      }
      return;
    }
    // Page became visible again: refresh once immediately & resume stream/polling
    refreshTasksOnce();
    if (typeof EventSource !== "undefined" && !state.tasks.eventSource) {
      state.tasks.reconnectAttempt = 0;
      initTaskStream();
    } else if (state.tasks.pollActive) {
      state.tasks.pollAttempt = 0;
      scheduleFallbackPoll();
    }
  });
}

function initTaskStream() {
  bindTaskVisibilityListener();

  if (state.tasks.reconnectTimer) {
    clearTimeout(state.tasks.reconnectTimer);
    state.tasks.reconnectTimer = null;
  }

  if (state.tasks.eventSource) {
    try {
      state.tasks.eventSource.close();
    } catch {
      // ignore
    }
    state.tasks.eventSource = null;
  }

  if (typeof EventSource === "undefined") {
    startFallbackPoll();
    return;
  }

  const es = new EventSource("/api/tasks/stream");
  state.tasks.eventSource = es;

  es.onopen = () => {
    state.tasks.reconnectAttempt = 0;
    state.tasks.pollAttempt = 0;
    stopFallbackPoll();
  };

  es.onmessage = (evt) => {
    state.tasks.reconnectAttempt = 0;
    state.tasks.pollAttempt = 0;
    stopFallbackPoll();
    try {
      const snap = JSON.parse(evt.data);
      applyTaskSnapshot(snap);
    } catch {
      // ignore malformed frame
    }
  };

  es.onerror = () => {
    try {
      es.close();
    } catch {
      // ignore
    }
    if (state.tasks.eventSource === es) {
      state.tasks.eventSource = null;
    }
    startFallbackPoll();
    scheduleTaskReconnect();
  };
}

function xhrPostFormData(url, formData, taskId, onUploadProgress) {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", url, true);
    const library = document.documentElement?.dataset?.library;
    if (library) xhr.setRequestHeader("X-PaperRAG-Library", library);
    if (taskId) xhr.setRequestHeader("X-Task-Id", taskId);

    xhr.upload.onprogress = (evt) => {
      if (typeof onUploadProgress === "function") {
        onUploadProgress(evt);
      }
    };

    xhr.onload = () => {
      let data;
      try { data = JSON.parse(xhr.responseText); } catch { /* handled below */ }
      if (data && xhr.status >= 200 && xhr.status < 300) resolve(data);
      else reject(requestError(data, "POST"));
    };

    xhr.onerror = () => reject(new StudioProblem(uncertainMessage));
    xhr.onabort = () => reject(new StudioProblem("请求已取消。请确认是否已保存部分文件。"));
    xhr.send(formData);
  });
}

function showTaskIssues(response) {
  if (!response.feedback?.issues?.length) return false;
  const id = response.task_id;
  if (!state.tasks.recent.some(t => t.task_id === id)) {
    setClientTaskState(id, {status: "attention", stage_label: response.feedback.message,
      meta: {issues: response.feedback.issues}, detail: "", steps: []});
  }
  renderTaskDock();
  return true;
}

function showTaskFailure(form, taskId, err, cloudDoc) {
  const box = form?.querySelector("#modal-task-progress");
  if (!box?.isConnected || box.dataset.taskId !== taskId) {
    if (!getTaskById(taskId)) toast(issueMessage(err), "error");
    return;
  }
  box.setAttribute("role", "alert");
  box.textContent = issueMessage(err);
  if (err.field) form.elements.namedItem(err.field)?.focus();
  if (cloudDoc && !err.field) {
    const note = document.createElement("div");
    note.textContent = "重试会再次上传文件，可能产生费用。";
    box.appendChild(note);
    if (cloudDoc.vision_ocr_available) {
      const local = document.createElement("button");
      local.type = "button";
      local.className = "btn btn-secondary btn-sm";
      local.textContent = "改用本地文字识别";
      local.addEventListener("click", () => openLocalOcrModal(cloudDoc));
      box.appendChild(local);
    }
  }
}

function attachModalTaskProgress(root, taskId, initialTitle, cancelBtn, initialDetail = "正在建立实时任务连接…") {
  const box = root.querySelector("#modal-task-progress");
  if (!box) return () => {};

  box.removeAttribute("role");
  box.dataset.taskId = taskId;
  box.classList.remove("hidden");
  box.innerHTML = renderTaskProgressHtml(
    {
      task_id: taskId,
      title: initialTitle,
      stage_label: initialTitle,
      status: "running",
      percent: null,
      detail: initialDetail,
      steps: [],
    },
    { showSteps: true }
  );

  if (cancelBtn) {
    cancelBtn.textContent = "转入后台继续";
    cancelBtn.onclick = () => closeModal();
  }

  return subscribeTask(taskId, (task) => {
    if (!box.isConnected || box.dataset.taskId !== taskId) return;
    box.innerHTML = renderTaskProgressHtml(task, { showSteps: task.status === "running" });
  });
}

function invalidateFrontendSearchCache() {
  state.filesCacheEpoch++;
  state.allFilesCache = null;
  state.searchResultsStale = true;
  state.gsearch.fulltextHits = null;
  state.gsearch.fulltextQuery = "";
  state.gsearch.abort?.abort();
  state.gsearch.fulltextReqSeq = (state.gsearch.fulltextReqSeq || 0) + 1;
  state.gsearch.loadingFulltext = false;
  const gbar = $("gsearch-progress-bar");
  if (gbar) {
    gbar.classList.add("hidden");
    gbar.textContent = "";
  }
}

function getPrimaryProjectObj(projectName = "") {
  if (!state.overview) return null;
  const list = state.overview.primary?.projects || [];
  return list.find(p => p.project === (projectName || state.selectedProject)) || null;
}

function projectRef(project) {
  return project ? getPrimaryProjectObj(project)?.project_ref : undefined;
}

function getSelectedPrimaryProjectObj() {
  return getPrimaryProjectObj(state.selectedProject);
}

function resetBrowserFilters({ status = "all" } = {}) {
  const searchEl = $("filter-search");
  const statusEl = $("filter-status");
  const cleanEl = $("filter-clean-status");
  if (searchEl) searchEl.value = "";
  if (statusEl) statusEl.value = status;
  if (cleanEl) cleanEl.value = "all";
}

function isModalOpen() {
  const el = $("modal-backdrop");
  return Boolean(el && !el.classList.contains("hidden"));
}

function isDocDrawerOpen() {
  const el = $("doc-drawer");
  return Boolean(el && !el.classList.contains("hidden"));
}

function formatProjectName(project) {
  if (!project) return "无项目";
  return project === "default" ? "默认项目" : project;
}

function formatSubKbName(raw) {
  if (!raw) return "";
  return String(raw)
    .split("/")
    .map((seg) => seg.replace(/^\d+_(?=[\u4e00-\u9fff])/, ""))
    .join("/");
}

function formatBatchedSummary(rep) {
  if (!rep || typeof rep !== "object") return "";
  const batched = [
    ...(Array.isArray(rep.batched_files) ? rep.batched_files : []),
    ...(Array.isArray(rep.theory?.batched_files) ? rep.theory.batched_files : []),
    ...(Array.isArray(rep.primary?.batched_files) ? rep.primary.batched_files : []),
  ];
  if (!batched.length) return "";
  return `（含 ${batched.length} 份长 PDF 自动分批处理）`;
}

function getPlatformUi() {
  const p = state.overview?.platform || {};
  return {
    os: p.os || "macos",
    file_manager: p.file_manager || "Finder",
    trash_name: p.trash_name || "废纸篓",
    mod_key: p.mod_key || "⌘",
  };
}

function selectPrimaryProject(projectName, opts = {}) {
  if (!projectName || !getPrimaryProjectObj(projectName)) return;
  const changed = state.selectedProject !== projectName;
  state.selectedProject = projectName;
  localStorage.setItem(SAVED_PROJECT_KEY, state.selectedProject);
  renderSidebar();
  if (state.activeView === "dashboard") {
    renderDashboard();
    if (changed && opts.recordHistory !== false) {
      pushNavHistory();
    }
  } else if (state.activeView === "browser" && state.browserScope.kb === "primary") {
    openBrowserScope("primary", state.selectedProject, "", opts);
  } else if (state.activeView === "evidence") {
    window.EvidenceUI?.enter();
    if (changed && opts.recordHistory !== false) pushNavHistory();
  } else if (state.activeView === "cleaning") {
    if (changed) window.EvidenceUI?.switchTo("cleaning");
    refreshCleaningView();
    if (changed && opts.recordHistory !== false) pushNavHistory();
  } else if (state.activeView === "search" && state.searchKb === "primary" && changed) {
    syncSearchSelectors({ forceProject: state.selectedProject });
    handleSearchScopeChange();
  }
}

/* =========================================================================
   Bootstrap & Refresh
   ========================================================================= */
async function refreshOverview() {
  const seq = ++state.overviewReqSeq;
  invalidateFrontendSearchCache();
  const [ov, gapResp] = await Promise.all([
    api("/api/overview"),
    api("/api/gaps?status=open"),
  ]);
  if (seq !== state.overviewReqSeq) return;
  const previousProject = state.selectedProject;
  const previousRef = projectRef(previousProject);
  const previousProjects = state.overview?.primary?.projects || [];
  state.overview = ov;
  for (const old of previousProjects) {
    if (!old.project_ref || old.project_ref === projectRef(old.project)) continue;
    moveGapDrafts(old.project);
    if (state.quickGapScope && JSON.parse(state.quickGapScope)[1] === old.project) state.quickGapScope = null;
    if (state.searchSidebarProject === old.project) state.searchSidebarProject = null;
  }
  const conflict = ov.primary?.mount_conflict;
  const issue = $("mount-issue");
  issue.classList.toggle("hidden", !conflict);
  if (conflict) {
    issue.textContent = conflict + " 已暂停一手资料同步。原配置和资料均保留，请核对配置文件中的挂载项目后刷新。";
    if (state.activeView === "browser" && state.browserScope.kb === "primary") {
      state.browserFiles = [];
      state.browserGaps = [];
      state.loadedBrowserScope = null;
      switchView("dashboard", { recordHistory: false });
    }
  }
  state.allOpenGaps = gapResp.gaps || [];
  updateNavButtons();

  const projects = ov.primary.projects || [];
  if (!projects.length) {
    state.selectedProject = "";
  } else if (!projects.some((p) => p.project === state.selectedProject)) {
    state.selectedProject = projects[0].project;
  }
  const hasExplicitProject = Boolean(localStorage.getItem(SAVED_PROJECT_KEY));
  if (!hasExplicitProject && state.selectedProject === "default") {
    const curObj = projects.find((p) => p.project === "default");
    const firstPopulated = projects.find((p) => p.file_count > 0);
    if ((!curObj || curObj.file_count === 0) && firstPopulated) {
      state.selectedProject = firstPopulated.project;
    }
  }

  // Never leave the previous dataset under a fallback project selected by a refresh.
  if (state.activeView === "browser" && state.browserScope.kb === "primary" &&
      (state.browserScope.project !== state.selectedProject ||
       (previousRef && previousRef !== projectRef(previousProject)))) {
    state.browserReqSeq++;
    state.loadedBrowserScope = null;
    state.browserScope = {kb:"primary", project:state.selectedProject, sub_kb:""};
    resetBrowserFilters();
    if (!state.selectedProject) switchView("dashboard", {recordHistory:false});
  }
  renderSidebar();
  renderSyncBanner();

  if (state.activeView === "dashboard") {
    renderDashboard();
  } else if (state.activeView === "browser") {
    await refreshBrowserView();
  } else if (state.activeView === "search") {
    if (syncSearchSelectors()) handleSearchScopeChange();
  } else if (state.activeView === "evidence") {
    await window.EvidenceUI?.enter();
  } else if (state.activeView === "cleaning") {
    await refreshCleaningView();
  }
  $("refresh-issue").classList.add("hidden");
}

function getWarningScopes(ov) {
  if (!ov) return [];
  const scopes = [];
  if ((ov.theory?.warning_count || 0) > 0) {
    scopes.push({
      kb: "theory",
      project: "",
      label: "理论库",
      count: Number(ov.theory.warning_count || 0),
    });
  }
  for (const p of ov.primary?.projects || []) {
    if (!p.read_only && (p.warning_count || 0) > 0) {
      scopes.push({
        kb: "primary",
        project: p.project,
        label: formatProjectName(p.project),
        count: Number(p.warning_count || 0),
      });
    }
  }
  return scopes;
}

async function openWarningFilesView() {
  const ov = state.overview;
  if (!ov) return;
  const projects = ov.primary?.projects || [];
  const scopes = getWarningScopes(ov);
  let targetKb = "theory";
  let targetProject = "";
  let targetSubKb = "";

  const inWarningBrowser =
    state.activeView === "browser" && $("filter-status")?.value === "warning";
  if (inWarningBrowser && scopes.length > 1) {
    const curIdx = scopes.findIndex(
      (sc) =>
        sc.kb === state.browserScope.kb &&
        (sc.kb === "theory" || sc.project === state.browserScope.project)
    );
    if (curIdx >= 0) {
      const nextScope = scopes[(curIdx + 1) % scopes.length];
      await openBrowserScope(nextScope.kb, nextScope.project, "", { statusFilter: "warning" });
      return;
    }
  }

  const curPrimary =
    state.activeView === "browser" && state.browserScope.kb === "primary"
      ? projects.find((p) => p.project === state.browserScope.project)
      : null;

  if (curPrimary && !curPrimary.read_only && curPrimary.warning_count > 0) {
    targetKb = "primary";
    targetProject = curPrimary.project;
  } else if ((ov.theory?.warning_count || 0) > 0) {
    targetKb = "theory";
    targetProject = "";
  } else {
    const selProj = getSelectedPrimaryProjectObj();
    if (selProj && !selProj.read_only && selProj.warning_count > 0) {
      targetKb = "primary";
      targetProject = selProj.project;
    } else {
      const warnProj = projects.find((p) => !p.read_only && (p.warning_count || 0) > 0);
      if (warnProj) {
        targetKb = "primary";
        targetProject = warnProj.project;
      }
    }
  }

  await openBrowserScope(targetKb, targetProject, targetSubKb, { statusFilter: "warning" });
}

function hasRunningTasks() {
  const tasks = state.tasks;
  if (!tasks) return false;
  if ((tasks.active || []).some((t) => t.status === "running" && t.show_in_dock !== false)) {
    return true;
  }
  for (const t of tasks.clientUploads?.values?.() || []) {
    if (t.status === "running" && t.show_in_dock !== false && !tasks.dismissed?.has(t.task_id)) {
      return true;
    }
  }
  const settled = new Set((tasks.recent || []).map((t) => t.task_id));
  for (const [id, job] of tasks.reviewJobs || []) {
    if (job?.status === "running" && !settled.has(id) && !tasks.dismissed?.has(id)) {
      return true;
    }
  }
  return false;
}

function ocrReservations() {
  const keys=new Map();
  for (const task of state.tasks.active || []) {
    if (task.kind!=="local_ocr_batch" || task.status!=="running") continue;
    const meta=task.meta||{}, first=task.current||0;
    (meta.doc_ids||[]).forEach((id,i)=>{
      if (!id || i<first || (meta.stopping && i>first)) return;
      const key=JSON.stringify([meta.kb,meta.project||"",id]);
      const working=i===first && task.stage!=="queued" && !meta.queued;
      if (working || !keys.has(key)) keys.set(key,working?"识别中":"已排队");
    });
  }
  return f=>keys.get(JSON.stringify([f.kb,f.project||"",f.doc_id]));
}

function ocrNotice(summary) {
  if (!summary.ocr_items?.length) return null;
  const reserved=ocrReservations();
  let running=0,queued=0,review=0,drafts=0,pending=0;
  for (const row of summary.ocr_items) {
    const status=reserved(row);
    if (status==="识别中") running++;
    else if (status) queued++;
    else {
      if (row.ocr_draft_pages) {review++;drafts+=row.ocr_draft_pages;}
      pending+=row.ocr_pending_pages||0;
    }
  }
  const other=Math.max(0,summary.warning_count-running-queued-review);
  if (!running && !queued && !review) return null;
  const parts=[];
  if (running) parts.push(`OCR 处理中 ${running} 份`);
  if (queued) parts.push(`已排队 ${queued} 份`);
  if (review) parts.push(`${review} 份资料有 ${drafts} 页补扫草稿待核对`);
  if (pending) parts.push(`${pending} 页暂无补扫文字`);
  if (other) parts.push(`另有 ${other} 份资料需检查`);
  return {text:parts.join(" · "),review,onlyRunning:!other&&!review};
}

function renderSyncBanner() {
  if (!state.overview?.summary) return;
  const s = state.overview.summary;
  const banner = $("pending-banner");
  const bannerBtn = $("btn-banner-sync");
  const pendingCount = Number(s.pending_sync_count || 0);
  const warningCount = Number(s.warning_count || 0);
  let syncStatusText = "双库索引已是最新";
  let warningNoticeText = "";

  if (warningCount > 0) {
    const ocr = ocrNotice(s);
    const warnScopes = getWarningScopes(state.overview);
    const breakdown = warnScopes.length
      ? `（${warnScopes.map((sc) => `${sc.label} ${sc.count}`).join(" · ")}）`
      : "";
    warningNoticeText = ocr?.text || `${warningCount} 份资料需要检查${breakdown}`;
    $("pending-banner-text").textContent =
      ocr?.text || `有 ${warningCount} 份资料需要检查${breakdown}。点开资料可以查看原因和处理办法。`;
    if (bannerBtn) {
      bannerBtn.dataset.mode = ocr?.onlyRunning ? "ocr" : "warning";
      if (!bannerBtn.disabled) {
        bannerBtn.textContent = ocr?.onlyRunning
          ? "查看 OCR 进度"
          : ocr?.review
            ? "查看待核对资料"
            : "查看需检查的资料";
      }
    }
    banner.classList.remove("hidden");
  } else {
    if (bannerBtn) {
      bannerBtn.dataset.mode = "warning";
      if (!bannerBtn.disabled) bannerBtn.textContent = "查看需检查的资料";
    }
    banner.classList.add("hidden");
  }

  if (pendingCount > 0 && warningNoticeText) {
    syncStatusText = `${pendingCount} 份资料待同步 · ${warningNoticeText}`;
  } else if (pendingCount > 0) {
    syncStatusText = `${pendingCount} 份资料待同步`;
  } else if (warningNoticeText) {
    syncStatusText = warningNoticeText;
  }

  const reminder = `${warningCount}:${s.ocr_items?.length ? warningNoticeText : ""}`;
  state.reminderKey = reminder;
  if (reminder !== state.hiddenReminder) state.hiddenReminder = "";
  if (state.hiddenReminder) banner.classList.add("hidden");
  const emb = state.overview.embedding;
  const rr = state.overview.reranker || { enabled: false, model_name: "", is_loaded_in_memory: false };
  const syncBtn = $("btn-sync-all");
  if (syncBtn) {
    syncBtn.classList.toggle("has-pending", pendingCount > 0);
    if (!syncBtn.disabled) {
      syncBtn.textContent = window.SyncJobs?.active("all")
        ? "查看双库同步进度"
        : pendingCount > 0 ? `立即增量同步双库 (${pendingCount})` : "立即增量同步双库";
    }
    syncBtn.title = window.SyncJobs?.active("all")
      ? "打开通知中心查看进度"
      : `${syncStatusText}｜本地离线引擎就绪（向量：${emb.model_name}）`;
  }

  const pUi = getPlatformUi();
  const openFinderBtn = $("btn-open-finder");
  if (openFinderBtn) {
    openFinderBtn.textContent = `在 ${pUi.file_manager} 打开`;
  }
  const drawerRevealBtn = $("btn-drawer-reveal");
  if (drawerRevealBtn) {
    drawerRevealBtn.textContent = `${pUi.file_manager} 定位`;
  }
  const inspectorRevealBtn = $("btn-inspector-reveal");
  if (inspectorRevealBtn) {
    inspectorRevealBtn.textContent = `${pUi.file_manager} 定位`;
  }

  const llm = state.overview.llm || {};
  const settingsBtn = $("btn-open-settings");
  if (settingsBtn) {
    const llmLabel = llm.configured
      ? `${llm.presets?.[llm.provider]?.label || llm.provider} (${llm.model || ""})`
      : "未配置";
    settingsBtn.title = `扩展与设置｜浏览器文献采集 · 数据备份与迁移 · MCP 接入 · 本地精排${rr.enabled ? "已开启" : "已关闭"} · AI 接口：${llmLabel}`;
  }
}

/* =========================================================================
   Sidebar Tree
   ========================================================================= */
const TREE_CARET_SVG = `<svg width="11" height="11" viewBox="0 0 12 12" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4.5 2.5L8 6L4.5 9.5"/></svg>`;

function saveExpandedSubKbs() {
  try {
    localStorage.setItem(EXPANDED_SUBKBS_KEY, JSON.stringify([...state.expandedSubKbs]));
  } catch {
    // Ignore storage quota or restricted environments.
  }
}

function subKbCollapseKey(kb, project, subKb) {
  return kb === "primary" ? `primary:${project || ""}:${subKb}` : `theory:${subKb}`;
}

function isSubKbCollapsed(kb, project, subKb) {
  return !state.expandedSubKbs.has(subKbCollapseKey(kb, project, subKb));
}

function isSubKbHiddenByCollapse(kb, project, subKb) {
  const parts = String(subKb || "").split("/").filter(Boolean);
  for (let i = 1; i < parts.length; i += 1) {
    if (isSubKbCollapsed(kb, project, parts.slice(0, i).join("/"))) return true;
  }
  return false;
}

function toggleSubKbCollapse(kb, project, subKb) {
  const key = subKbCollapseKey(kb, project, subKb);
  if (state.expandedSubKbs.has(key)) {
    state.expandedSubKbs.delete(key);
  } else {
    state.expandedSubKbs.add(key);
  }
  saveExpandedSubKbs();
  renderSidebar();
}

function expandSubKbAncestors(kb, project, subKb) {
  if (!subKb || subKb === "__root__") return;
  const parts = String(subKb).split("/").filter(Boolean);
  let changed = false;
  for (let i = 1; i < parts.length; i += 1) {
    const key = subKbCollapseKey(kb, project, parts.slice(0, i).join("/"));
    if (!state.expandedSubKbs.has(key)) {
      state.expandedSubKbs.add(key);
      changed = true;
    }
  }
  if (changed) saveExpandedSubKbs();
}

function renderSubKbTreeHtml(kb, project, subKbs, activeSub, allCount, allLabel, rootCount, rootLabel) {
  const kbCls = kb === "primary" ? "kb-primary" : "kb-theory";
  const projAttr = kb === "primary" ? ` data-project="${esc(project)}"` : "";
  const isAllActive = activeSub === "";
  const hasChildrenSet = new Set();
  for (const s of subKbs || []) {
    if (s.parent) hasChildrenSet.add(s.parent);
    const parts = String(s.sub_kb || "").split("/").filter(Boolean);
    for (let i = 1; i < parts.length; i += 1) {
      hasChildrenSet.add(parts.slice(0, i).join("/"));
    }
  }

  let html = `
    <button type="button" class="tree-item ${kbCls} ${isAllActive ? "active" : ""}" data-kb="${kb}"${projAttr} data-sub="">
      <span class="tree-caret-spacer" aria-hidden="true"></span>
      <span class="tree-name">${esc(allLabel)}</span>
      <span class="tree-badges">
        <span class="count-pill">${allCount}</span>
      </span>
    </button>
  `;

  for (const s of subKbs || []) {
    if (isSubKbHiddenByCollapse(kb, project, s.sub_kb)) continue;
    const isActive = activeSub === s.sub_kb;
    const hasChildren = hasChildrenSet.has(s.sub_kb);
    const collapsed = hasChildren && isSubKbCollapsed(kb, project, s.sub_kb);
    const depth = Math.max(1, Number(s.depth || String(s.sub_kb || "").split("/").length || 1));
    const displayName = formatSubKbName(s.name);
    const titleAttr = esc(s.description || formatSubKbName(s.sub_kb));
    if (hasChildren) {
      const actionLabel = collapsed ? `展开 ${displayName}` : `收起 ${displayName}`;
      html += `
        <div class="tree-row ${kbCls} depth-${depth} ${isActive ? "active" : ""}">
          <button type="button" class="tree-caret" data-toggle-kb="${kb}"${projAttr} data-toggle-sub="${esc(s.sub_kb)}" aria-expanded="${!collapsed}" aria-label="${esc(actionLabel)}" title="${esc(collapsed ? "展开子目录" : "收起子目录")}">${TREE_CARET_SVG}</button>
          <button type="button" class="tree-item ${kbCls} depth-${depth} ${isActive ? "active" : ""}" data-kb="${kb}"${projAttr} data-sub="${esc(s.sub_kb)}" title="${titleAttr}">
            <span class="tree-name">${esc(displayName)}</span>
            <span class="tree-badges">
              <span class="count-pill" title="${s.file_count} 份">${s.file_count}</span>
            </span>
          </button>
        </div>
      `;
    } else {
      html += `
        <button type="button" class="tree-item ${kbCls} depth-${depth} ${isActive ? "active" : ""}" data-kb="${kb}"${projAttr} data-sub="${esc(s.sub_kb)}" title="${titleAttr}">
          <span class="tree-caret-spacer" aria-hidden="true"></span>
          <span class="tree-name">${esc(displayName)}</span>
          <span class="tree-badges">
            <span class="count-pill" title="${s.file_count} 份">${s.file_count}</span>
          </span>
        </button>
      `;
    }
  }

  if (rootCount > 0) {
    const isRootActive = activeSub === "__root__";
    html += `
      <button type="button" class="tree-item ${kbCls} ${isRootActive ? "active" : ""}" data-kb="${kb}"${projAttr} data-sub="__root__">
        <span class="tree-caret-spacer" aria-hidden="true"></span>
        <span class="tree-name">${esc(rootLabel)}</span>
        <span class="tree-badges"><span class="count-pill">${rootCount}</span></span>
      </button>
    `;
  }
  return html;
}

function renderSidebar() {
  const ov = state.overview;

  // Quick nav active state
  $("nav-dashboard").classList.toggle("active", state.activeView === "dashboard");
  $("nav-search").classList.toggle("active", state.activeView === "search");
  $("nav-cleaning")?.classList.toggle("active", state.activeView === "cleaning");
  window.EvidenceUI?.updateNav();
  if (!ov) return;

  // Theory tree
  const tTree = $("theory-tree");
  const tActiveSub =
    state.activeView === "browser" && state.browserScope.kb === "theory"
      ? state.browserScope.sub_kb
      : null;
  tTree.innerHTML = renderSubKbTreeHtml(
    "theory",
    "",
    ov.theory.sub_kbs,
    tActiveSub,
    ov.theory.file_count,
    "全部理论文献",
    ov.theory.root_file_count,
    "未归类文献"
  );

  // Primary project selector
  const projSelect = $("primary-project-select");
  projSelect.innerHTML = (ov.primary.projects || [])
    .map(
      (p) =>
        `<option value="${esc(p.project)}" ${p.project === state.selectedProject ? "selected" : ""}>${esc(formatProjectName(p.project))}${p.is_external_mount ? " (挂载)" : ""} (${p.file_count})</option>`
    )
    .join("");

  const curProj = getSelectedPrimaryProjectObj();
  $("project-readonly-hint").classList.toggle("hidden", !(curProj && curProj.read_only));
  $("btn-new-primary-subkb").disabled = !curProj || Boolean(curProj.read_only);
  if ($("btn-rename-project")) {
    $("btn-rename-project").disabled = !curProj;
  }
  const delProjBtn = $("btn-delete-project");
  if (delProjBtn) {
    delProjBtn.disabled = !curProj;
    delProjBtn.textContent =
      curProj && curProj.is_external_mount ? "移除当前挂载项目" : "删除当前项目";
  }

  // Primary sub-KB tree
  const pTree = $("primary-tree");
  if (!curProj) {
    pTree.innerHTML = `<div class="empty-state" style="padding:12px">暂无一手项目</div>`;
  } else {
    const pActiveSub =
      state.activeView === "browser" &&
      state.browserScope.kb === "primary" &&
      state.browserScope.project === curProj.project
        ? state.browserScope.sub_kb
        : null;
    pTree.innerHTML = renderSubKbTreeHtml(
      "primary",
      curProj.project,
      curProj.sub_kbs,
      pActiveSub,
      curProj.file_count,
      "本项目全部资料",
      curProj.root_file_count,
      "未归类资料"
    );
  }

  // Bind collapse/expand caret events
  document.querySelectorAll(".tree-caret").forEach((btn) => {
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      const kb = btn.dataset.toggleKb;
      const project = btn.dataset.project || "";
      const sub = btn.dataset.toggleSub || "";
      toggleSubKbCollapse(kb, project, sub);
      const next = Array.from(document.querySelectorAll(".tree-caret")).find(
        (el) =>
          el.dataset.toggleKb === kb &&
          (el.dataset.project || "") === project &&
          (el.dataset.toggleSub || "") === sub
      );
      next?.focus?.();
    });
  });

  // Bind tree click events
  document.querySelectorAll(".tree-item").forEach((btn) => {
    btn.addEventListener("click", () => {
      openBrowserScope(
        btn.dataset.kb,
        btn.dataset.project || "",
        btn.dataset.sub || ""
      );
    });
  });
}

/* =========================================================================
   Navigation History Stack (Back / Forward) & View Switching
   ========================================================================= */
function captureNavSnapshot() {
  return {
    view: state.activeView,
    selectedProject: state.selectedProject,
    browserScope: { ...state.browserScope },
  };
}

function describeNavSnapshot(snap) {
  if (!snap) return "";
  if (snap.view === "dashboard") {
    return `全局盘点总览 · ${formatProjectName(snap.selectedProject)}`;
  }
  if (snap.view === "search") return "文献与资料检索";
  if (snap.view === "cleaning") return "一手资料清洗工作台";
  if (snap.view === "evidence") return "研究证据";
  const sc = snap.browserScope || {};
  const rootLabel = sc.kb === "theory" ? "理论文献库" : formatProjectName(sc.project);
  const subLabel =
    sc.sub_kb === "__root__"
      ? "未归类资料"
      : formatSubKbName(sc.sub_kb) || (sc.kb === "theory" ? "全部文献" : "全部一手资料");
  return `${rootLabel} / ${subLabel}`;
}

function sameNavSnapshot(a, b) {
  if (!a || !b || a.view !== b.view) return false;
  if (a.view === "browser") {
    const sa = a.browserScope || {};
    const sb = b.browserScope || {};
    return (
      sa.kb === sb.kb &&
      (sa.project || "") === (sb.project || "") &&
      (sa.sub_kb || "") === (sb.sub_kb || "")
    );
  }
  if (a.view === "dashboard" || a.view === "cleaning" || a.view === "evidence") {
    return (a.selectedProject || "") === (b.selectedProject || "");
  }
  return true;
}

function updateNavButtons() {
  const backBtn = $("btn-nav-back");
  const fwdBtn = $("btn-nav-forward");
  if (!backBtn || !fwdBtn) return;

  const platform = getPlatformUi();
  const backKey = platform.os === "macos" ? "⌘[" : "Alt+←";
  const forwardKey = platform.os === "macos" ? "⌘]" : "Alt+→";
  $("btn-global-search").title = `全局检索：跨理论库与一手库搜索文献、子库与原文 (${platform.mod_key}K)`;
  $("global-search-key-hint").textContent =
    `↑↓ 选择 · Enter 打开或全文检索 · ${backKey} / ${forwardKey} 后退前进 · Esc 关闭`;
  const canBack = state.navIndex > 0;
  const canFwd = state.navIndex >= 0 && state.navIndex < state.navHistory.length - 1;
  backBtn.disabled = !canBack;
  fwdBtn.disabled = !canFwd;
  backBtn.title = canBack
    ? `返回上一页：${describeNavSnapshot(state.navHistory[state.navIndex - 1])} (${backKey})`
    : `返回上一页 (${backKey})`;
  fwdBtn.title = canFwd
    ? `前往下一页：${describeNavSnapshot(state.navHistory[state.navIndex + 1])} (${forwardKey})`
    : `前往下一页 (${forwardKey})`;
}

function pushNavHistory(snap = captureNavSnapshot()) {
  if (state.isNavigatingHistory) return;
  const cur = state.navHistory[state.navIndex];
  if (sameNavSnapshot(cur, snap)) {
    updateNavButtons();
    return;
  }
  const nextHist = state.navHistory.slice(0, state.navIndex + 1);
  nextHist.push(snap);
  if (nextHist.length > 50) {
    nextHist.shift();
  }
  state.navHistory = nextHist;
  state.navIndex = nextHist.length - 1;
  updateNavButtons();
}

function _compactNavHistory(entries, trackedIndex) {
  const next = [];
  let nextIdx = trackedIndex;
  for (let i = 0; i < entries.length; i += 1) {
    const item = entries[i];
    if (next.length && sameNavSnapshot(next[next.length - 1], item)) {
      if (i <= trackedIndex) nextIdx -= 1;
      continue;
    }
    next.push(item);
  }
  state.navHistory = next;
  if (!next.length) {
    state.navIndex = -1;
  } else {
    state.navIndex = Math.min(Math.max(0, nextIdx), next.length - 1);
  }
  updateNavButtons();
}

function updateNavHistoryForProjectRename(oldProject, newProject) {
  if (!oldProject || !newProject || oldProject === newProject) return;
  const updated = state.navHistory.map((snap) => {
    const nextSnap = {
      ...snap,
      browserScope: snap.browserScope ? { ...snap.browserScope } : snap.browserScope,
    };
    if (nextSnap.selectedProject === oldProject) {
      nextSnap.selectedProject = newProject;
    }
    if (
      nextSnap.browserScope &&
      nextSnap.browserScope.kb === "primary" &&
      nextSnap.browserScope.project === oldProject
    ) {
      nextSnap.browserScope.project = newProject;
    }
    return nextSnap;
  });
  _compactNavHistory(updated, state.navIndex);
}

function pruneNavHistoryForProjectDelete(deletedProject, fallbackProject = "") {
  if (!deletedProject) return;
  const origIdx = state.navIndex;
  const kept = [];
  let nextIdx = origIdx;
  for (let i = 0; i < state.navHistory.length; i += 1) {
    const snap = state.navHistory[i];
    const isDeletedScope =
      snap.view === "browser" &&
      snap.browserScope &&
      snap.browserScope.kb === "primary" &&
      snap.browserScope.project === deletedProject;
    if (isDeletedScope) {
      if (i <= origIdx) nextIdx -= 1;
      continue;
    }
    const nextSnap = {
      ...snap,
      browserScope: snap.browserScope ? { ...snap.browserScope } : snap.browserScope,
    };
    if (nextSnap.selectedProject === deletedProject) {
      nextSnap.selectedProject = fallbackProject || "";
    }
    if (
      nextSnap.browserScope &&
      nextSnap.browserScope.kb === "primary" &&
      nextSnap.browserScope.project === deletedProject
    ) {
      nextSnap.browserScope.project = fallbackProject || "";
      nextSnap.browserScope.sub_kb = "";
    }
    kept.push(nextSnap);
  }
  _compactNavHistory(kept, nextIdx);
}

function _matchSubKbPrefix(subKb, targetSubKb) {
  const s = String(subKb || "");
  const t = String(targetSubKb || "");
  if (!t) return false;
  return s === t || s.startsWith(`${t}/`);
}

function updateNavHistoryForSubKbRename(kb, project, oldSubKb, newSubKb) {
  if (!oldSubKb || !newSubKb || oldSubKb === newSubKb) return;
  const updated = state.navHistory.map((snap) => {
    const sc = snap.browserScope;
    const sameKb =
      snap.view === "browser" &&
      sc &&
      sc.kb === kb &&
      (kb !== "primary" || (sc.project || "") === (project || ""));
    if (!sameKb || !_matchSubKbPrefix(sc.sub_kb, oldSubKb)) {
      return snap;
    }
    const nextSub =
      sc.sub_kb === oldSubKb
        ? newSubKb
        : `${newSubKb}${sc.sub_kb.slice(oldSubKb.length)}`;
    return {
      ...snap,
      browserScope: { ...sc, sub_kb: nextSub },
    };
  });
  _compactNavHistory(updated, state.navIndex);
}

function pruneNavHistoryForSubKbDelete(kb, project, deletedSubKb) {
  if (!deletedSubKb) return;
  const origIdx = state.navIndex;
  const kept = [];
  let nextIdx = origIdx;
  for (let i = 0; i < state.navHistory.length; i += 1) {
    const snap = state.navHistory[i];
    const sc = snap.browserScope;
    const isDeleted =
      snap.view === "browser" &&
      sc &&
      sc.kb === kb &&
      (kb !== "primary" || (sc.project || "") === (project || "")) &&
      _matchSubKbPrefix(sc.sub_kb, deletedSubKb);
    if (isDeleted) {
      if (i <= origIdx) nextIdx -= 1;
      continue;
    }
    kept.push(snap);
  }
  _compactNavHistory(kept, nextIdx);
}

async function navigateHistory(delta) {
  const targetIdx = state.navIndex + delta;
  if (targetIdx < 0 || targetIdx >= state.navHistory.length) return;
  const snap = state.navHistory[targetIdx];
  if (snap.view === "browser" && snap.browserScope?.kb === "primary" &&
      !getPrimaryProjectObj(snap.browserScope.project)) {
    toast("原项目已不可用，请从左侧重新选择。","error");
    return;
  }
  state.navIndex = targetIdx;
  state.isNavigatingHistory = true;
  try {
    closeDocDrawer();
    const projects = state.overview?.primary?.projects || [];
    if (snap.selectedProject) {
      if (!projects.length || projects.some((p) => p.project === snap.selectedProject)) {
        state.selectedProject = snap.selectedProject;
        localStorage.setItem(SAVED_PROJECT_KEY, state.selectedProject);
      }
    }
    if (snap.browserScope) {
      const prev = state.browserScope || {};
      const next = snap.browserScope;
      const scopeChanged =
        prev.kb !== next.kb ||
        (prev.project || "") !== (next.project || "") ||
        (prev.sub_kb || "") !== (next.sub_kb || "");
      state.browserScope = { ...next };
      if (scopeChanged) {
        resetBrowserFilters();
      }
    }
    switchView(snap.view, { recordHistory: false });
    if (snap.view === "browser") {
      await refreshBrowserView({ propagate: false });
    }
  } catch (err) {
    toast(issueMessage(err), "error");
  } finally {
    state.isNavigatingHistory = false;
    updateNavButtons();
  }
}

function switchView(viewName, opts = {}) {
  if (state.activeView === "cleaning" && viewName !== "cleaning") window.ReviewUI?.leave();
  state.activeView = viewName;
  window.EvidenceUI?.switchTo(viewName);
  if (viewName !== "browser") {
    state.browserReqSeq += 1;
  }
  const views = ["dashboard", "browser", "search", "cleaning"];
  if (window.EvidenceUI) views.push("evidence");
  views.forEach((v) => {
    $(`view-${v}`).classList.toggle("hidden", v !== viewName);
    $(`view-${v}`).classList.toggle("active", v === viewName);
  });
  renderSidebar();

  // Navigation is wired before the initial overview resolves. refreshOverview will
  // render the user's latest selection once, with the actual project list.
  if (!state.overview) {
    if (viewName === "cleaning") $("review-segments").textContent = "正在读取资料列表…";
    return;
  }
  if (viewName === "dashboard") {
    renderDashboard();
  } else if (viewName === "search") {
    syncSearchSelectors();
    if (state.searchResultsStale && state.lastSearchInputKey) {
      state.searchResultsStale = false;
      handleSearchScopeChange();
    }
    $("search-query-input").focus();
  } else if (viewName === "evidence") {
    window.EvidenceUI?.enter();
  } else if (viewName === "cleaning") {
    refreshCleaningView();
  }

  if (opts.recordHistory !== false) {
    pushNavHistory();
  }
}

async function openBrowserScope(kb, project, sub_kb, opts = {}) {
  if (kb === "primary" && (!project || (state.overview && !getPrimaryProjectObj(project)))) {
    toast("原项目已不可用，请刷新后重新选择。","error");
    return;
  }
  state.browserScope = { kb, project: kb === "primary" ? project : "", sub_kb };
  expandSubKbAncestors(kb, kb === "primary" ? project : "", sub_kb);
  if (kb === "primary" && project) {
    state.selectedProject = project;
    localStorage.setItem(SAVED_PROJECT_KEY, state.selectedProject);
  }
  if (opts.preserveFilters !== true) {
    resetBrowserFilters({ status: opts.statusFilter || "all" });
  }
  switchView("browser", { recordHistory: false });
  if (opts.recordHistory !== false) {
    pushNavHistory();
  }
  await refreshBrowserView({ propagate: false });
}

/* =========================================================================
   Dashboard View
   ========================================================================= */
function renderCoverageCards(subKbs, kb, project) {
  if (!subKbs.length) {
    return `<div class="empty-state" style="padding:18px">尚无子知识库，点击右上角新建。</div>`;
  }
  return subKbs
    .map((s) => {
      const depth = Math.min(3, Math.max(1, Number(s.depth || String(s.sub_kb || "").split("/").length || 1)));
      const displayName =
        depth > 1
          ? formatSubKbName(s.name || String(s.sub_kb || "").split("/").pop())
          : formatSubKbName(s.name || s.sub_kb);
      return `
        <div class="coverage-row depth-${depth}" data-kb="${esc(kb)}" data-project="${esc(project)}" data-sub="${esc(s.sub_kb)}" title="${esc(formatSubKbName(s.sub_kb))}">
          <div class="coverage-top">
            <div class="coverage-name">
              <span>${esc(displayName)}</span>
              ${s.warning_count > 0 ? `<span class="badge badge-warn">⚠ ${s.warning_count} 需检查</span>` : ""}
              ${s.open_gap_count > 0 ? `<span class="badge badge-danger">待补 ${s.open_gap_count}</span>` : ""}
            </div>
            <span class="coverage-count mono">${s.file_count} 份</span>
          </div>
          ${s.description ? `<div class="coverage-desc">${esc(s.description)}</div>` : ""}
        </div>
      `;
    })
    .join("");
}

function renderDashboard() {
  const ov = state.overview;
  const s = ov.summary;
  $("dashboard-kpis").innerHTML = `
    <div class="kpi-card">
      <div class="kpi-label">理论文献库（全局）</div>
      <div class="kpi-value" style="color:var(--theory)">${s.theory_file_count}</div>
      <div class="kpi-sub">${ov.theory.sub_kbs.length} 个理论子库</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-label">一手资料库（全部项目）</div>
      <div class="kpi-value" style="color:var(--primary)">${s.primary_file_count}</div>
      <div class="kpi-sub">${ov.primary.project_count} 个一手资料项目${s.working_draft_count ? " · 含作者成果及疑似稿件 "+s.working_draft_count+" 份" : ""}</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-label">待补资料缺口</div>
      <div class="kpi-value" style="color:${s.open_gap_count ? "var(--danger)" : "var(--success)"}">${s.open_gap_count}</div>
      <div class="kpi-sub">含 AI 写作建议 ${s.ai_gap_count} 条</div>
    </div>
  `;

  $("dash-theory-matrix").innerHTML = renderCoverageCards(ov.theory.sub_kbs, "theory", "");
  const curProj = getSelectedPrimaryProjectObj();
  const dashProjName = $("dash-primary-project-name");
  if (dashProjName) {
    dashProjName.textContent = curProj ? formatProjectName(curProj.project) : "暂无项目";
  }
  $("dash-primary-matrix").innerHTML = curProj
    ? renderCoverageCards(curProj.sub_kbs, "primary", curProj.project)
    : `<div class="empty-state">暂无一手项目</div>`;

  document.querySelectorAll(".coverage-row").forEach((row) => {
    row.addEventListener("click", () => {
      openBrowserScope(row.dataset.kb, row.dataset.project, row.dataset.sub);
    });
  });

  renderDashboardGaps();
}

function renderDashboardGaps() {
  const filtered = state.allOpenGaps.filter((g) => {
    if (state.dashGapFilter === "ai") return g.source === "ai";
    if (state.dashGapFilter === "human") return g.source === "human";
    return true;
  });
  const container = $("dash-gap-list");
  if (!filtered.length) {
    container.innerHTML = `<div class="empty-state" style="padding:18px">当前筛选条件下没有待补缺口项。</div>`;
    return;
  }
  container.innerHTML = filtered.map((g) => renderGapItemHtml(g, true)).join("");
  bindGapEvents(container);
}

/* =========================================================================
   Browser (KB / Sub-KB) View
   ========================================================================= */
async function refreshBrowserView({ propagate = true } = {}) {
  const reqSeq = ++state.browserReqSeq;
  const { kb, project, sub_kb } = state.browserScope;
  const ov = state.overview;
  const curProj =
    kb === "primary"
      ? (ov.primary.projects || []).find((p) => p.project === project)
      : null;
  const isReadOnly = Boolean(curProj && curProj.read_only);

  // Header & breadcrumb: single-line `/` hierarchy with muted ancestors and bold leaf.
  const subParts =
    sub_kb && sub_kb !== "__root__"
      ? formatSubKbName(sub_kb).split("/").map((s) => s.trim()).filter(Boolean)
      : [];
  const rootCrumb = kb === "theory" ? "理论文献库" : formatProjectName(project);
  let crumb = "";
  let heading = "";
  if (!sub_kb) {
    crumb = rootCrumb;
    heading = kb === "theory" ? "全部理论文献" : "全部一手资料";
  } else if (sub_kb === "__root__") {
    crumb = rootCrumb;
    heading = "未归类资料";
  } else {
    crumb = [rootCrumb, ...subParts.slice(0, -1)].filter(Boolean).join(" / ");
    heading = subParts[subParts.length - 1] || formatSubKbName(sub_kb);
  }
  $("browser-breadcrumb").textContent = crumb;
  $("browser-title").textContent = heading;

  const subList = kb === "theory" ? ov.theory.sub_kbs : curProj ? curProj.sub_kbs : [];
  const subMeta = subList.find((s) => s.sub_kb === sub_kb);
  const DEFAULT_SUBKB_DESCS = new Set([
    "核心理论框架、经典原著与奠基性文献",
    "近五年国内外直接相关研究综述与对话文献",
    "质性研究方法、案例研究与编码分析文献",
    "目标 C 刊/核心期刊近两年高相关范文与文风锚点",
    "深度访谈逐字录音转录稿（原件只读保护）",
    "参与式观察记录、田野日志与现场备忘",
    "红头文件、会议纪要、统计台账与公开档案",
    "异质性个案、多方叙事分歧与竞争性解释材料",
  ]);
  const customDesc = String((subMeta && subMeta.description) || "").trim();
  $("browser-desc").textContent = customDesc && !DEFAULT_SUBKB_DESCS.has(customDesc) ? customDesc : "";

  const isSpecificSub = Boolean(sub_kb && sub_kb !== "__root__");
  const canManageSub = isSpecificSub && !isReadOnly;
  state.browserMoreOpen = false;
  $("browser-more-wrap")?.classList?.toggle("hidden", !canManageSub);
  $("browser-more-menu")?.classList?.add("hidden");
  $("browser-more-btn")?.setAttribute?.("aria-expanded", "false");
  $("btn-rename-subkb").classList.toggle("hidden", !canManageSub);
  $("btn-delete-subkb").classList.toggle("hidden", !canManageSub);

  // Upload dropzone vs read-only shield
  $("upload-dropzone").classList.toggle("hidden", isReadOnly);
  $("btn-bibliography")?.classList.toggle("hidden", kb !== "theory");
  $("readonly-banner").classList.toggle("hidden", !isReadOnly);

  // Table column visibility
  $("th-subkb-col")?.classList.toggle("hidden", isSpecificSub);
  const authorLabel = kb === "theory" ? "作者" : "受访者/来源";
  const authorLabelEl = $("th-author-label") || $("th-author-col");
  if (authorLabelEl) authorLabelEl.textContent = authorLabel;
  const authorSortBtn = $("th-author-col")?.querySelector?.(".th-sort-btn");
  if (authorSortBtn) authorSortBtn.title = `点击按${authorLabel}排序`;
  $("th-clean-col").classList.toggle("hidden", kb !== "primary");
  $("filter-clean-status").classList.toggle("hidden", kb !== "primary");
  syncBrowserSortControls(kb, isSpecificSub);

  // A failed library switch must not leave the previous project's actions under the new heading.
  const scopeKey = JSON.stringify([kb, project, sub_kb]);
  const gapInput = $("input-quick-gap-title");
  if (gapInput && state.quickGapScope !== scopeKey) {
    state.quickGapScope = scopeKey;
    gapInput.value = state.quickGapDrafts.get(scopeKey) || "";
    gapInput.placeholder = kb === "primary"
      ? `记一条「${formatProjectName(project)}」的资料缺口…` : "记一条待补文献…";
  }
  if (state.loadedBrowserScope !== scopeKey) {
    state.loadedBrowserScope = null;
    state.browserFiles = [];
    state.browserGaps = [];
    state.summaryCandidates = [];
    state.ocrCandidates = [];
    $("file-table-body").innerHTML = "";
    $("file-empty-state").classList.add("hidden");
    $("browser-gap-list").innerHTML = "";
    $("browser-gap-count").textContent = "…";
  }

  // Lightweight loading feedback while fetching files & scoped gaps
  const tableWrap = $("browser-table-wrap");
  tableWrap?.classList.add("is-loading");
  if ($("btn-batch-summary")) $("btn-batch-summary").disabled = true;
  if ($("btn-batch-ocr")) $("btn-batch-ocr").classList.add("hidden");
  const countLabel = $("table-count-label");
  if (countLabel) countLabel.textContent = "加载中…";

  // Fetch files & scoped gaps
  const qsFiles = new URLSearchParams({ kb, project });
  if (sub_kb) qsFiles.set("sub_kb", sub_kb);

  const qsGaps = new URLSearchParams({ kb, project: kb === "primary" ? project : "" });
  if (isSpecificSub) qsGaps.set("sub_kb", sub_kb);
  if (!$("chk-show-done-gaps").checked) qsGaps.set("status", "open");

  try {
    const [filesResp, gapsResp] = await Promise.all([
      api(`/api/files?${qsFiles}`),
      api(`/api/gaps?${qsGaps}`),
    ]);
    if (reqSeq !== state.browserReqSeq) return;
    if ((filesResp.kb && filesResp.kb !== kb) ||
        (kb === "primary" && filesResp.project != null && filesResp.project !== project)) {
      throw new StudioProblem("资料项目已变化，请刷新后重新选择。");
    }
    state.browserFiles = (filesResp.files || []).filter(f =>
      (!f.kb || f.kb === kb) && (kb !== "primary" || f.project === project));
    // A project list must never render global or other-project rows, even on a stale response.
    state.browserGaps = (gapsResp.gaps || []).filter(g => kb === "primary"
      ? project && g.kb === "primary" && g.project === project
      : g.kb !== "primary");

    state.loadedBrowserScope = scopeKey;
    renderBrowserGaps();
    renderFileTable();
    if ($("refresh-issue").dataset.scopeIssue === "yes") $("refresh-issue").classList.add("hidden");
  } catch (err) {
    if (reqSeq !== state.browserReqSeq) return;
    if (countLabel) countLabel.textContent = "列表未更新";
    if (propagate) throw err;
    refreshIssue("没有加载到最新的资料和清单。请确认工作台正在运行后再刷新。");
    $("refresh-issue").dataset.scopeIssue = "yes";
  } finally {
    if (reqSeq === state.browserReqSeq) {
      tableWrap?.classList.remove("is-loading");
    }
  }
}

function renderGapItemHtml(g, showScope = false) {
  const scopeTag = showScope
    ? `<span class="badge ${g.kb === "theory" ? "badge-theory" : "badge-primary"}">${g.kb === "theory" ? "理论" : `一手:${esc(formatProjectName(g.project))}`}${g.sub_kb ? ` / ${esc(formatSubKbName(g.sub_kb))}` : ""}</span>`
    : g.sub_kb
    ? `<span class="badge badge-neutral">${esc(formatSubKbName(g.sub_kb))}</span>`
    : "";
  const srcTag =
    g.source === "ai"
      ? `<span class="badge badge-theory">✦ AI 建议</span>`
      : `<span class="badge badge-neutral">手动</span>`;

  return `
    <div class="gap-item ${g.status === "done" ? "done" : ""}" data-gap-id="${esc(g.id)}">
      <input type="checkbox" class="gap-toggle" ${g.status === "done" ? "checked" : ""} aria-label="标记已补齐" />
      <div class="gap-main">
        <div class="gap-title">${esc(g.title)}</div>
        <div class="gap-meta">
          ${srcTag}
          ${scopeTag}
          ${g.note ? `<span>${esc(g.note)}</span>` : ""}
        </div>
      </div>
      <button class="icon-btn gap-delete" title="删除此缺口">✕</button>
    </div>
  `;
}

function bindGapEvents(container) {
  container.querySelectorAll(".gap-toggle").forEach((chk) => {
    chk.addEventListener("change", async (e) => {
      const target = e.currentTarget;
      if (target.disabled) return;
      const id = Number(target.closest(".gap-item").dataset.gapId);
      const nextChecked = Boolean(target.checked);
      const status = nextChecked ? "done" : "open";
      target.disabled = true;
      try {
        await api(`/api/gaps/${id}`, {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ status }),
        });
        await refreshAfterChange(nextChecked ? "已标记为补齐，清单还没有刷新。" : "已恢复为待补，清单还没有刷新。");
      } catch (err) {
        target.checked = !nextChecked;
        toast(issueMessage(err), "error");
      } finally {
        if (target.isConnected) target.disabled = false;
      }
    });
  });

  container.querySelectorAll(".gap-delete").forEach((btn) => {
    btn.addEventListener("click", async (e) => {
      const target = e.currentTarget;
      if (target.disabled) return;
      const id = Number(target.closest(".gap-item").dataset.gapId);
      target.disabled = true;
      try {
        await api(`/api/gaps/${id}`, { method: "DELETE" });
        await refreshAfterChange("缺口已删除，清单还没有刷新。");
      } catch (err) {
        toast(issueMessage(err), "error");
      } finally {
        if (target.isConnected) target.disabled = false;
      }
    });
  });
}

function renderBrowserGaps() {
  const openCnt = state.browserGaps.filter((g) => g.status === "open").length;
  const badge = $("browser-gap-count");
  if (badge) {
    badge.textContent = String(openCnt);
    badge.classList.toggle("badge-warn", openCnt > 0);
    badge.classList.toggle("badge-neutral", openCnt === 0);
  }
  const box = $("browser-gap-list");
  const card = box.closest(".gap-card");
  if (!state.browserGaps.length) {
    box.innerHTML = "";
    box.classList.add("hidden");
    card?.classList.add("compact-empty");
    return;
  }
  box.classList.remove("hidden");
  card?.classList.remove("compact-empty");
  box.innerHTML = state.browserGaps.map((g) => renderGapItemHtml(g, false)).join("");
  bindGapEvents(box);
}

function parseYearDateSortKey(raw) {
  const s = String(raw || "").trim();
  if (!s || s === "—" || s === "-") return null;
  const full = /(\d{4})\s*[-/.年]\s*(\d{1,2})(?:\s*[-/.月]\s*(\d{1,2}))?/.exec(s);
  if (full) {
    const y = Number.parseInt(full[1], 10);
    const m = Math.max(0, Math.min(12, Number.parseInt(full[2], 10) || 0));
    const d = Math.max(0, Math.min(31, Number.parseInt(full[3], 10) || 0));
    return y * 10000 + m * 100 + d;
  }
  const compact = /^(\d{4})(\d{2})(\d{2})$/.exec(s);
  if (compact) {
    const y = Number.parseInt(compact[1], 10);
    const m = Math.max(0, Math.min(12, Number.parseInt(compact[2], 10) || 0));
    const d = Math.max(0, Math.min(31, Number.parseInt(compact[3], 10) || 0));
    return y * 10000 + m * 100 + d;
  }
  const yr = /(1\d{3}|2\d{3})/.exec(s);
  if (yr) {
    return Number.parseInt(yr[1], 10) * 10000;
  }
  return null;
}

function getEffectiveBrowserSort(kb, isSpecificSub) {
  const saved = (state.browserSort && state.browserSort[kb]) || "default";
  if (!VALID_BROWSER_SORTS.has(saved)) return "default";
  if (kb !== "primary" && saved.startsWith("clean_")) return "default";
  if (isSpecificSub && saved.startsWith("subkb_")) return "default";
  return saved;
}

function syncBrowserSortControls(kb, isSpecificSub) {
  const activeSort = getEffectiveBrowserSort(kb, isSpecificSub);
  const sortSel = $("filter-sort");
  if (sortSel) {
    const authorLabel = kb === "theory" ? "作者" : "受访者/来源";
    const opts = [
      ["default", "默认顺序"],
      ["mtime_desc", "最近修改优先"],
      ["mtime_asc", "最早修改优先"],
      ["year_desc", "年份/日期：新→旧"],
      ["year_asc", "年份/日期：旧→新"],
      ["title_asc", "标题：A→Z"],
      ["title_desc", "标题：Z→A"],
      ["author_asc", `${authorLabel}：A→Z`],
      ["author_desc", `${authorLabel}：Z→A`],
    ];
    if (!isSpecificSub) {
      opts.push(["subkb_asc", "所属子库：A→Z"], ["subkb_desc", "所属子库：Z→A"]);
    }
    if (kb === "primary") {
      opts.push(["clean_asc", "清洗状态：待洗优先"], ["clean_desc", "清洗状态：已核优先"]);
    }
    const optsKey = `${kb}|${isSpecificSub ? "1" : "0"}`;
    if (sortSel.dataset && sortSel.dataset.optsKey !== optsKey) {
      sortSel.innerHTML = opts
        .map(([val, label]) => `<option value="${esc(val)}">${esc(label)}</option>`)
        .join("");
      sortSel.dataset.optsKey = optsKey;
    }
    sortSel.value = activeSort;
  }

  const [activeCol, activeDir] = activeSort === "default" ? ["", ""] : activeSort.split("_");
  document.querySelectorAll?.("#view-browser .data-table th[data-sort-th]")?.forEach?.((th) => {
    const col = th.dataset?.sortTh || "";
    const isHit = Boolean(activeCol && col === activeCol);
    th.setAttribute?.("aria-sort", isHit ? (activeDir === "asc" ? "ascending" : "descending") : "none");
    const btn = th.querySelector?.(".th-sort-btn");
    btn?.classList?.toggle("is-sorted", isHit);
    const ind = th.querySelector?.(".th-sort-ind");
    if (ind) {
      ind.textContent = isHit ? (activeDir === "asc" ? "↑" : "↓") : "↕";
    }
  });
}

function setBrowserSort(sortKey) {
  const kb = state.browserScope.kb === "primary" ? "primary" : "theory";
  const next = VALID_BROWSER_SORTS.has(sortKey) ? sortKey : "default";
  if (!state.browserSort) state.browserSort = { theory: "default", primary: "default" };
  state.browserSort[kb] = next;
  saveBrowserSortMap(state.browserSort);
  renderFileTable();
}

function toggleBrowserSortColumn(col) {
  const kb = state.browserScope.kb === "primary" ? "primary" : "theory";
  const isSpecificSub = Boolean(state.browserScope.sub_kb && state.browserScope.sub_kb !== "__root__");
  const cur = getEffectiveBrowserSort(kb, isSpecificSub);
  const firstDir = col === "year" ? "desc" : "asc";
  const secondDir = firstDir === "asc" ? "desc" : "asc";
  let next;
  if (cur === `${col}_${firstDir}`) {
    next = `${col}_${secondDir}`;
  } else if (cur === `${col}_${secondDir}`) {
    next = "default";
  } else {
    next = `${col}_${firstDir}`;
  }
  setBrowserSort(next);
}

function sortBrowserFiles(files, kb, sortKey) {
  if (!sortKey || sortKey === "default" || files.length <= 1) return files;
  const cleanRank = { raw: 0, needs_review: 1, cleaned: 2, verified: 3 };
  const compareTie = (a, b) => {
    const t = BROWSER_SORT_COLLATOR.compare(String(a.title || a.filename || ""), String(b.title || b.filename || ""));
    if (t !== 0) return t;
    return BROWSER_SORT_COLLATOR.compare(String(a.relative_path || ""), String(b.relative_path || ""));
  };
  const compareNullable = (va, vb, cmp, desc) => {
    const aEmpty = va === null || va === undefined || va === "";
    const bEmpty = vb === null || vb === undefined || vb === "";
    if (aEmpty && bEmpty) return 0;
    if (aEmpty) return 1;
    if (bEmpty) return -1;
    return cmp(va, vb) * (desc ? -1 : 1);
  };
  const [col, dir] = sortKey.split("_");
  const desc = dir === "desc";
  return [...files].sort((a, b) => {
    let diff = 0;
    if (col === "title") {
      diff = BROWSER_SORT_COLLATOR.compare(String(a.title || a.filename || ""), String(b.title || b.filename || "")) * (desc ? -1 : 1);
    } else if (col === "year") {
      diff = compareNullable(
        parseYearDateSortKey(a.year_or_date),
        parseYearDateSortKey(b.year_or_date),
        (x, y) => x - y,
        desc
      );
    } else if (col === "author") {
      const aa = String(a.author || a.author_or_role || "").trim();
      const ba = String(b.author || b.author_or_role || "").trim();
      diff = compareNullable(aa, ba, (x, y) => BROWSER_SORT_COLLATOR.compare(x, y), desc);
    } else if (col === "mtime") {
      const am = Number(a.mtime) > 0 ? Number(a.mtime) : null;
      const bm = Number(b.mtime) > 0 ? Number(b.mtime) : null;
      diff = compareNullable(am, bm, (x, y) => x - y, desc);
    } else if (col === "subkb") {
      const as = a.sub_kb ? formatSubKbName(a.sub_kb) : "";
      const bs = b.sub_kb ? formatSubKbName(b.sub_kb) : "";
      diff = compareNullable(as, bs, (x, y) => BROWSER_SORT_COLLATOR.compare(x, y), desc);
    } else if (col === "clean" && kb === "primary") {
      const rankOf = (f) => {
        const noClean = Boolean(f.draft_label) || policyFolder(f.sub_kb) || Boolean(f.material_kind && f.material_kind !== "interview");
        if (noClean) return null;
        return cleanRank[f.clean_status] ?? 0;
      };
      diff = compareNullable(rankOf(a), rankOf(b), (x, y) => x - y, desc);
    }
    return diff !== 0 ? diff : compareTie(a, b);
  });
}

function renderFileTable() {
  const { kb, project } = state.browserScope;
  const originalRef = projectRef(project);
  const ov = state.overview;
  const curProj =
    kb === "primary"
      ? (ov.primary.projects || []).find((p) => p.project === project)
      : null;
  const isReadOnly = Boolean(curProj && curProj.read_only);
  const isSpecificSub = Boolean(state.browserScope.sub_kb && state.browserScope.sub_kb !== "__root__");

  const q = $("filter-search").value.trim().toLowerCase();
  const statusF = $("filter-status").value;
  const cleanF = $("filter-clean-status").value;
  syncBrowserSortControls(kb, isSpecificSub);
  const sortKey = getEffectiveBrowserSort(kb, isSpecificSub);

  const filtered = sortBrowserFiles(
    state.browserFiles.filter((f) => {
      if (q) {
        const hay = `${f.title} ${f.filename} ${f.author || ""} ${f.author_or_role || ""} ${(f.tags || []).join(" ")} ${f.year_or_date} ${f.note}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      if (statusF === "pending" && f.sync_status === "synced") return false;
      if (statusF === "warning" && !f.has_warning) return false;
      if (statusF === "summary" && !f.has_ai_summary) return false;
      if (kb === "primary" && cleanF !== "all") {
        const noClean = Boolean(f.draft_label) || policyFolder(f.sub_kb) || Boolean(f.material_kind && f.material_kind !== "interview");
        if (cleanF === "not_needed") {
          if (!noClean) return false;
        } else if (noClean || f.clean_status !== cleanF) {
          return false;
        }
      }
      return true;
    }),
    kb,
    sortKey
  );

  $("table-count-label").textContent = `${filtered.length} / ${state.browserFiles.length} 份资料`;
  state.summaryCandidates = filtered;
  if ($("btn-batch-summary")) $("btn-batch-summary").disabled = !state.browserFiles.length;
  const reserved=ocrReservations();
  const ocrCandidates = state.browserFiles.filter(
    (f) => f.extension === ".pdf" && f.has_warning && !f.derived_text_rel_path && !reserved(f) &&
      (f.ocr_pending_pages > 0 || (f.ocr_pending_pages == null && ["扫描件", "未读到正文"].includes(f.warning_kind)))
  );
  state.ocrCandidates = ocrCandidates;
  const batchOcrBtn = $("btn-batch-ocr");
  if (batchOcrBtn) {
    const showOcrBatch = !isReadOnly && ocrCandidates.length > 0;
    batchOcrBtn.classList.toggle("hidden", !showOcrBatch);
    batchOcrBtn.textContent = ocrCandidates.length && ocrCandidates.every(f=>f.ocr_draft_pages)
      ? `重试未识别页（${ocrCandidates.reduce((n,f)=>n+(f.ocr_pending_pages||0),0)} 页）`
      : `批量离线 OCR（${ocrCandidates.length}）`;
    batchOcrBtn.disabled = state.overview?.local_ocr?.available === false;
    batchOcrBtn.title =
      state.overview?.local_ocr?.available === false
        ? "当前电脑未检测到可用的本地离线 OCR 引擎，请点开单篇使用云端 OXR"
        : "默认只识别待补扫页。混合 PDF 保留待核对草稿，纯扫描件生成整本识别稿。";
  }
  const tbody = $("file-table-body");
  const emptyState = $("file-empty-state");
  emptyState.classList.toggle("hidden", filtered.length > 0);
  if (!filtered.length) {
    if (state.browserFiles.length || q || statusF !== "all" || (kb === "primary" && cleanF !== "all")) {
      emptyState.textContent = "没有符合当前筛选条件的资料。";
    } else if (isReadOnly) {
      emptyState.textContent = "当前外部目录还没有可显示的资料。";
    } else {
      emptyState.textContent =
        `当前子库还没有资料。拖入文件，或在${getPlatformUi().file_manager}中放入文件后点击同步。`;
    }
  }

  tbody.innerHTML = filtered
    .map((f) => {
      const noClean = kb === "primary" && (Boolean(f.draft_label) || policyFolder(f.sub_kb) || Boolean(f.material_kind && f.material_kind !== "interview"));
      const [cLabel, cCls] = noClean
        ? ["无需清洗", "badge-neutral"] : CLEAN_STATUS_LABELS[f.clean_status] || CLEAN_STATUS_LABELS.raw;
      const pendingBadge =
        f.sync_status === "pending_new"
          ? `<span class="badge badge-warn">待同步</span>`
          : f.sync_status === "pending_modified"
          ? `<span class="badge badge-warn">待更新</span>`
          : "";

      const baseNoExt = (f.filename || "").replace(/\.[^.]+$/, "");
      const showFilename =
        f.filename &&
        f.title.trim().toLowerCase() !== f.filename.trim().toLowerCase() &&
        f.title.trim().toLowerCase() !== baseNoExt.trim().toLowerCase();

      const tagsHtml = (f.tags || [])
        .slice(0, 3)
        .map((t) => `<span class="tag-chip">${esc(t)}</span>`)
        .join("");
      const materialLabel = kb === "primary" ? (materialLabels[f.material_kind] || "") : "";
      const subKbParts = formatSubKbName(f.sub_kb || "")
        .split("/")
        .map((s) => s.trim())
        .filter(Boolean);
      const titleHint = `${f.title || ""} ${f.filename || ""}`;
      const showMaterialBadge = Boolean(
        materialLabel &&
          !subKbParts.includes(materialLabel) &&
          !(f.material_kind === "interview" && /转录稿|转写稿|访谈转录/.test(titleHint))
      );

      return `
        <tr data-rel="${esc(f.relative_path)}">
          <td>
            <div class="doc-title-cell">
              <div class="doc-title-line">
                <span class="ext-pill">${esc(f.extension.replace(".", ""))}</span>
                ${f.has_ai_summary ? '<span class="badge badge-teal" title="已有 AI 学术摘要，点开资料即可查看">AI 摘要</span>' : ""}
                <span>${esc(f.title)}</span>
                ${
                  f.derived_text_rel_path
                    ? `<span class="badge badge-success" title="原扫描 PDF 只读保留，已自动关联并索引 OCR 文本">${
                        f.derived_text_kind === "ocr" ? "🔒 已离线 OCR" : "✦ 已 OXR"
                      }</span>`
                    : ""
                }
                ${f.draft_label && !(f.tags||[]).includes(f.draft_label) ? `<span class="badge badge-neutral" title="仅供对照，核引请回到原始出处">${esc(f.draft_label)}</span>` : ""}
                ${showMaterialBadge ? `<span class="badge badge-neutral">${esc(materialLabel)}</span>` : ""}
                ${pendingBadge}
                ${f.ocr_draft_pages ? `<span class="badge badge-warn">按页补扫 · 待核对 ${Number(f.ocr_draft_pages)} 页</span>` : ""}
                ${reserved(f) ? `<span class="badge badge-neutral">OCR ${reserved(f)}</span>` :
                  f.ocr_draft_pages && f.ocr_pending_pages ? `<span class="badge badge-neutral">${Number(f.ocr_pending_pages)} 页暂无补扫文字</span>` :
                  f.has_warning && (!f.ocr_draft_pages || f.warning_kind !== "扫描件") ? `<span class="badge badge-danger" title="${esc(f.warnings.join("；"))}">⚠ ${esc(f.warning_kind || "需检查")}</span>` : ""}
              </div>
              ${showFilename ? `<span class="doc-filename">${esc(f.filename)}</span>` : ""}
            </div>
          </td>
          ${isSpecificSub ? "" : `<td><span class="badge badge-neutral">${esc(formatSubKbName(f.sub_kb) || "未归类")}</span></td>`}
          <td class="mono">${esc(f.year_or_date || "—")}</td>
          <td>${esc(f.author || "—")}</td>
          <td><div class="tag-list">${tagsHtml || '<span style="color:var(--ink-muted)">—</span>'}</div></td>
          ${kb === "primary" ? `<td><span class="badge ${esc(cCls)}">${esc(cLabel)}</span></td>` : ""}
          <td>
            <div class="row-actions">
              <button class="icon-btn act-reveal" title="在 ${esc(getPlatformUi().file_manager)} 显示">📂</button>
              ${
                !isReadOnly
                  ? `<button class="icon-btn act-move" title="${kb==='primary'?'更改类型或子库':'移动到其他子库'}">⇄</button>
                     <button class="icon-btn act-trash" title="移入${esc(getPlatformUi().trash_name)}">🗑</button>`
                  : ""
              }
            </div>
          </td>
        </tr>
      `;
    })
    .join("");

  tbody.querySelectorAll("tr").forEach((tr) => {
    const rel = tr.dataset.rel;
    tr.addEventListener("click", (e) => {
      if (e.target.closest("button")) return;
      openDocDrawer(kb, project, rel);
    });
    tr.querySelector(".act-reveal")?.addEventListener("click", async (e) => {
      const btn = e.currentTarget;
      if (btn.disabled) return;
      btn.disabled = true;
      try {
        await api("/api/file/reveal", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ kb, project, rel_path: rel, mode: "reveal" }),
        });
      } catch (err) {
        toast(issueMessage(err), "error");
      } finally {
        if (btn.isConnected) btn.disabled = false;
      }
    });
    tr.querySelector(".act-move")?.addEventListener("click", () => {
      openMoveFileModal(kb, project, rel);
    });
    tr.querySelector(".act-trash")?.addEventListener("click", async (e) => {
      const btn = e.currentTarget;
      if (btn.disabled) return;
      const trashName = getPlatformUi().trash_name;
      const restoreHint=kb==="primary" && isTextMaterial(rel)
        ? " 本机将保留标注、各版校对记录、校时、旧摘要和单稿词条。还原相同文件到原项目原位置后同步即可恢复。删除整个项目会清除这些记录。" : "";
      if (!await confirmAction("移除资料", `「${rel}」和关联的识别稿或快照将一起移入${trashName}。${restoreHint}${window.EvidenceUI?" 研究摘录会留在本机并停用旧出处。":""}`, `移入${trashName}`)) return;
      btn.disabled = true;
      try {
        const resp = await api("/api/file/trash", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ kb, project, project_ref: originalRef, rel_path: rel }),
        });
        invalidateFrontendSearchCache();
        toast(resp.message || `已移入${trashName}`, "success");
        await refreshAfterChange();
      } catch (err) {
        toast(issueMessage(err), "error");
      } finally {
        if (btn.isConnected) btn.disabled = false;
      }
    });
  });
}

/* =========================================================================
   Slide-Over Document Detail Drawer
   ========================================================================= */
const updatedTranscriptNotice = "原件已更新，校对稿待重新核对";

function focusedUrl(hit, offset) {
  const qs = new URLSearchParams({kb: hit.kb, project: hit.project || "", rel_path: hit.relative_path,
    doc_id: hit.doc_id, chunk_id: hit.chunk_id, chunk_index: hit.chunk_index});
  if (offset !== undefined) qs.set("offset", offset);
  if (hit.review_version) qs.set("review_version", hit.review_version);
  return "/api/file/preview?" + qs;
}

function highlightText(text, phrase) {
  if (!phrase) return esc(text);
  const term = phrase.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  return text.split(new RegExp("(" + term + ")", "giu")).map((part, i) =>
    i % 2 ? "<mark>" + esc(part) + "</mark>" : esc(part)).join("");
}

async function openHit(hit) {
  return openDocDrawer(hit.kb, hit.project || "", hit.relative_path, "preview", 0, hit);
}

function renderFocus(pane, doc, hit) {
  const f = doc.focus;
  const pdf = doc.preview_kind === "pdf";
  const phrase = hit.phrase || "";
  const label = f.location || "相关段落";
  const page = f.page_spans?.find(s => phrase && s.text.toLowerCase().includes(
    phrase.replace(/\s/g, "").toLowerCase()))?.page || f.page;
  const frame = pane.querySelector(".pdf-frame");
  const readerHost = pane.querySelector(".pr-reader") || frame;
  if (page && window.PaperReader?.isActivePdf?.()) {
    window.PaperReader.goToPage(page, { behavior: "auto" });
  } else if (frame && page) {
    frame.src = doc.raw_url + "#page=" + page;
  }
  const section = document.createElement("section");
  section.className = "reading-window";
  section.innerHTML = `
    ${hit.review_stale ? `<p class="badge badge-warn">${updatedTranscriptNotice}</p>` : ""}
    <div class="reading-actions">
      <strong>${f.review_version ? "忠实校对稿" : pdf ? "文字摘录" : f.excerpt ? "检索摘录" : "命中位置"} · ${esc(label)}</strong>
      <div>
      ${hit.scan_pdf && f.page ? `<button class="btn btn-xs btn-secondary check-scan" title="${f.page !== f.end_page ? "在本机核对当前批次的文字，打开匹配页。未匹配时打开起始页" : "直接打开对应原扫描 PDF 影印页"}">${f.page !== f.end_page ? "定位影印页" : "核对影印页"}</button>` : ""}
      ${f.review_version ? `
        <button type="button" class="btn btn-xs btn-ghost check-recording">校对与回听</button>
        <button type="button" class="btn btn-xs btn-secondary copy-original">复制原始转录及出处</button>` : ""}
      <button type="button" class="btn btn-xs btn-secondary copy-passage">${f.review_version ? "复制校对稿及出处" : "复制原文及出处"}</button>
      </div>
    </div>
    <div role="status" class="reading-notice"></div>
    <div class="reading-context">
      ${f.review_version ? `<details class="original-comparison"><summary>对照原始转录稿</summary><div class="text-preview">${esc(f.original)}</div></details>` : ""}
      <button class="btn btn-xs btn-ghost earlier" ${f.earlier ? "" : "hidden"}>向前阅读</button>
      <div class="text-preview"><span class="preceding">${esc(f.before)}</span><span class="matched-passage">${highlightText(f.text, phrase)}</span><span class="following">${esc(f.after)}</span></div>
      <button class="btn btn-xs btn-ghost later" ${f.later ? "" : "hidden"}>继续向后阅读</button>
    </div>`;
  if (pdf) {
    const layout = document.createElement("div");
    layout.className = "reading-pdf";
    layout.append(section, readerHost);
    pane.appendChild(layout);
  } else {
    pane.querySelector(".text-preview")?.remove();
    pane.appendChild(section);
  }
  const notice = section.querySelector(".reading-notice");
  if (f.review_version) {
    const compare = section.querySelector(".original-comparison");
    section.querySelector(".reading-context").before(compare);
    section.querySelector(".check-recording").onclick = () => {
      closeDocDrawer();
      window.openReview(doc.project, doc.relative_path, f.segment_id);
    };
    section.querySelector(".copy-original").onclick = () => read(0, async fresh => {
      await copyPlainText(fresh.original + "\n\n出处　" +
        [doc.filename, "原始转录稿", fresh.location].filter(Boolean).join(" · "), "已复制原始转录及出处");
    });
  }
  const read = async (offset, action) => {
    try {
      const {focus} = await api(focusedUrl(hit, offset));
      if (doc !== state.drawerDoc || !section.isConnected) return;
      if (!focus || focus.text !== f.text) throw new StudioProblem("原文已变化，请同步后重新检索。");
      notice.textContent = "";
      await action(focus);
    } catch (err) {
      notice.textContent = issueMessage(err);
    }
  };
  section.querySelector(".copy-passage").onclick = () => read(0, async () => {
    const source = [doc.title || hit.title, doc.filename, f.review_version ? "忠实校对稿" : "", f.location].filter(Boolean);
    await copyPlainText(f.text + "\n\n出处　" + [...new Set(source)].join(" · "), "已复制原文及出处");
  });
  const scan = section.querySelector(".check-scan");
  if (scan) {
    const returnHit = { ...hit, phrase };
    if (f.page !== f.end_page) section.querySelector(".copy-passage").textContent = "复制原文及出处（批次范围）";
    const record = scanRequest(hit, "get").catch(err => {
      if (doc === state.drawerDoc) notice.textContent = issueMessage(err);
      return null;
    });
    record.then(saved => {
      if (!saved || doc !== state.drawerDoc) return;
      showCheckedQuotes(section, returnHit, saved, item => read(0, () =>
        openDocDrawer(doc.kb, doc.project, hit.scan_pdf, "preview", item.page, null,
          {returnHit, record:saved, editing:item})));
    });
    scan.onclick = async () => {
      if (scan.disabled) return;
      const origLabel = scan.textContent;
      scan.disabled = true;
      scan.textContent = "定位中…";
      notice.textContent = `正在本机离线定位第 ${f.page}–${f.end_page} 页影印出处…`;
      try {
        await read(0, async () => {
          const saved = await record;
          if (doc !== state.drawerDoc || !section.isConnected) return;
          const options = {returnHit, record:saved};
          if (!saved || f.page === f.end_page) {
            if (!saved) toast("请同步后重新检索。当前只供核对影印件，无法保存出处。", "info");
            return openDocDrawer(doc.kb, doc.project, hit.scan_pdf, "preview", f.page, null, options);
          }
          let res;
          try {
            res = await api("/api/file/locate-page", {
              method: "POST",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({
                kb: doc.kb,
                project: doc.project,
                rel_path: hit.scan_pdf,
                page_start: f.page,
                page_end: f.end_page,
                phrase: phrase || "",
                snippet: f.text || "",
              }),
            });
          } catch (err) {
            if (doc !== state.drawerDoc || !section.isConnected) return;
            toast("本机未完成定位，先打开批次起始页。请核对影印件和识别稿是否一致。","info");
            return openDocDrawer(doc.kb, doc.project, hit.scan_pdf, "preview", f.page, null, options);
          }
          if (doc !== state.drawerDoc || !section.isConnected) return;
          const targetPage = res.page || f.page;
          openDocDrawer(doc.kb, doc.project, hit.scan_pdf, "preview", targetPage, null, {...options, locationResult:res, suggestion:res.matched ? targetPage : null});
          if (res.ambiguous) {
            toast("多页都有相同文字，请对照原图选择出处。","info");
          } else if (res.matched) {
            const others = (res.candidate_pages || []).filter((p) => p !== targetPage);
            const extra = others.length ? `（同批次另见第 ${others.join("、")} 页）` : "";
            toast(`请核对 PDF 第 ${targetPage} 页${extra}。${res.partial?"部分页面缺少可读文字，请同时核对其他页。":""}`, "info");
          } else {
            toast(`未能在本批次自动匹配到单页，已按「核对起始页」打开第 ${f.page} 页，请向后翻页核对。`, "info");
          }
        });
      } finally {
        if (scan.isConnected) {
          scan.disabled = false;
          scan.textContent = origLabel;
        }
      }
    };
  }
  const area = section.querySelector(".reading-context");
  for (const direction of ["earlier", "later"]) {
    const prior = direction === "earlier";
    const button = area.querySelector("." + direction);
    let offset = 0;
    button.onclick = async () => {
      button.disabled = true;
      const next = offset + (prior ? -1 : 1);
      await read(next, part => {
        const oldHeight = area.scrollHeight;
        if (prior) area.querySelector(".preceding").prepend(part.before);
        else area.querySelector(".following").append(part.after);
        button.hidden = !part[direction];
        if (prior) area.scrollTop += area.scrollHeight - oldHeight;
        offset = next;
      });
      button.disabled = false;
    };
  }
  requestAnimationFrame(() => {
    if (state.drawerDoc !== doc) return;
    const target = area.querySelector("mark") || area.querySelector(".matched-passage");
    area.scrollTop += target.getBoundingClientRect().top - area.getBoundingClientRect().top - area.clientHeight / 3;
  });
}

function readerPosDocKey(doc) {
  if (!doc || !doc.kb || !doc.relative_path) return "";
  const proj = doc.kb === "primary" ? String(doc.project || "") : "";
  const base = `${doc.kb}|${proj}|${doc.relative_path}`;
  return doc.project_ref ? JSON.stringify([doc.project_ref, base]) : base;
}

function normalizeClientReadingPos(raw) {
  if (!raw || typeof raw !== "object") return null;
  const page = Number.isFinite(Number(raw.page)) ? Math.max(0, Math.floor(Number(raw.page))) : 0;
  const scrollRaw = Number(raw.scroll);
  const scroll = Number.isFinite(scrollRaw)
    ? Math.round(Math.max(0, Math.min(1, scrollRaw)) * 10000) / 10000
    : 0;
  const tab = raw.tab === "ocr" || raw.tab === "chunks" ? raw.tab : "preview";
  const full = Boolean(raw.full);
  const updated_at = Number.isFinite(Number(raw.updated_at)) ? Math.max(0, Math.floor(Number(raw.updated_at))) : 0;
  const anchor = Number.isInteger(raw.offset) && raw.offset >= 0 && raw.offset <= 4000000 &&
    Number.isInteger(raw.inset) && raw.inset >= -256 && raw.inset <= 512
    ? {offset: raw.offset, inset: raw.inset} : {};
  if (page <= 0 && scroll <= 0 && anchor.offset == null) return null;
  return { page, scroll, tab, full, updated_at, ...anchor };
}

function readAllLocalReadingPos() {
  try {
    const raw = localStorage.getItem(READER_POS_KEY);
    const parsed = raw ? JSON.parse(raw) : null;
    return parsed && typeof parsed === "object" && !Array.isArray(parsed) ? parsed : {};
  } catch {
    return {};
  }
}

function readLocalReadingPos(key) {
  if (!key) return null;
  const all = readAllLocalReadingPos();
  return normalizeClientReadingPos(all[key]);
}

function writeLocalReadingPos(key, pos) {
  if (!key) return;
  try {
    const all = readAllLocalReadingPos();
    if (!pos) {
      delete all[key];
    } else {
      all[key] = pos;
      const entries = Object.entries(all);
      if (entries.length > READER_POS_MAX_ENTRIES) {
        entries.sort((a, b) => Number(b[1]?.updated_at || 0) - Number(a[1]?.updated_at || 0));
        const trimmed = {};
        for (const [k, v] of entries.slice(0, READER_POS_MAX_ENTRIES)) trimmed[k] = v;
        localStorage.setItem(READER_POS_KEY, JSON.stringify(trimmed));
        return;
      }
    }
    localStorage.setItem(READER_POS_KEY, JSON.stringify(all));
  } catch {
    // ignore storage quota errors
  }
}

function resolveSavedReadingPos(doc) {
  const key = readerPosDocKey(doc);
  const dbPos = normalizeClientReadingPos(doc?.annotation?.reading_position);
  const localPos = readLocalReadingPos(key);
  if (dbPos && localPos) {
    return localPos.updated_at > dbPos.updated_at ? localPos : dbPos;
  }
  return dbPos || localPos || null;
}

function readingPosSignature(pos) {
  if (!pos) return "";
  return `${pos.page || 0}|${pos.scroll || 0}|${pos.tab || "preview"}|${pos.full ? 1 : 0}|${pos.offset ?? ""}|${pos.inset ?? ""}`;
}

function getActiveTextScrollRatio(tab = state.drawerActiveTab) {
  const pane = $(`drawer-tab-${tab || "preview"}`);
  if (!pane) return null;
  const maxScroll = Math.max(0, (pane.scrollHeight || 0) - (pane.clientHeight || 0));
  if (maxScroll <= 0) return 0;
  return Math.round(Math.max(0, Math.min(1, (pane.scrollTop || 0) / maxScroll)) * 10000) / 10000;
}

function textTab(doc, tab) {
  return tab === "ocr" || tab === "chunks" || (tab === "preview" && doc.preview_kind === "text");
}

function needsFullText(doc, tab) {
  return !doc.preview_full && ((tab === "preview" && doc.preview_kind === "text" && doc.preview_truncated)
    || (tab === "ocr" && doc.derived_preview_truncated));
}

function pdfReadingPosition(doc, page) {
  const saved = resolveSavedReadingPos(doc);
  // The PDF and its OCR transcript share a record, not a scroll coordinate.
  if (saved?.tab === "ocr") return { ...saved, page };
  return { page, scroll: 0, tab: "preview", full: false };
}

function textReadingPosition(doc, tab) {
  const pane = $(`drawer-tab-${tab}`);
  if (!pane || !textTab(doc, tab) || doc._snapshotEmbed || doc.focus) return null;
  // A layout change alone must not shift the anchor a little further on every reopen.
  const restored = doc._restoredText;
  if (restored?.tab === tab && Math.abs(pane.scrollTop - restored.top) <= 1) return restored.pos;
  const scroll = getActiveTextScrollRatio(tab);
  if (scroll === null || pane.scrollHeight <= pane.clientHeight) return null;
  const saved = resolveSavedReadingPos(doc);
  const page = doc.preview_kind === "pdf" ? Number(saved?.page || 0) : 0;
  const anchor = scroll > 0 && scroll < 1 ? window.PaperReader?.captureTextAnchor?.(pane) : null;
  return { page, scroll, tab, full: Boolean(doc.preview_full), ...anchor };
}

function savedTextPosition(doc, tab) {
  if (state.drawerOpenedFromHit || doc.focus) return null;
  const saved = resolveSavedReadingPos(doc);
  return saved?.tab === tab && (saved.scroll || saved.offset != null) ? saved : null;
}

function restoreTextPosition(doc, tab, pos) {
  if (!pos || state.drawerDoc !== doc || state.drawerActiveTab !== tab || doc._snapshotEmbed) return;
  const pane = $(`drawer-tab-${tab}`);
  if (!pane || (pos.full && needsFullText(doc, tab))) return;
  const fullscreen = state.drawerFullscreen;
  const apply = () => {
    if (!window.PaperReader?.restoreTextAnchor?.(pane, pos)) {
      const extent = Math.max(0, pane.scrollHeight - pane.clientHeight);
      pane.scrollTop = Math.round(pos.scroll * extent);
    }
    doc._restoredText = { tab, top: pane.scrollTop, pos };
  };
  apply();
  const restored = doc._restoredText;
  if (typeof requestAnimationFrame === "function") {
    requestAnimationFrame(() => {
      if (state.drawerDoc === doc && state.drawerActiveTab === tab && state.drawerFullscreen === fullscreen
          && doc._restoredText === restored && Math.abs(pane.scrollTop - restored.top) <= 1) apply();
    });
  }
}

function resumeTextTab(doc, tab, position = savedTextPosition(doc, tab)) {
  if (!textTab(doc, tab) || doc.focus) return;
  if (needsFullText(doc, tab) && state.drawerFullscreen) {
    loadFullDocumentPreview(doc);
  }
  restoreTextPosition(doc, tab, position);
}

function persistReadingPositionToBackend(doc, pos, { keepalive = false } = {}) {
  const key = readerPosDocKey(doc);
  if (!key || !READER_LIBRARY || state.readerLibraryChanged) return;
  const sig = readingPosSignature(pos);
  const pending = state.readerPosWrites.get(key);
  if (pending) {
    pending.next = pending.sig === sig ? null : {doc, pos, keepalive};
    return;
  }
  if (state.readerPosLastSent.get(key) === sig) return;
  const write = {sig, next: null};
  state.readerPosWrites.set(key, write);
  const payload = JSON.stringify({
    kb: doc.kb,
    project: doc.kb === "primary" ? doc.project || "" : "",
    project_ref: doc.project_ref,
    relative_path: doc.relative_path,
    reading_position: pos || {},
  });
  async function save() {
    try {
      const res = await fetch("/api/annotations", {
        method: "PUT",
        headers: { "Content-Type": "application/json", "X-PaperRAG-Library": READER_LIBRARY },
        body: payload,
        keepalive: Boolean(keepalive),
      });
      const result = await res.json();
      if (result.library_changed) {
        state.readerLibraryChanged = true;
        toast("已切换资料库，阅读进度没有写入新库。请刷新窗口。", "error");
        return;
      }
      if (!res.ok || !result.ok) throw new Error();
      state.readerPosLastSent.set(key, sig);
      if (doc._positionWarning) {
        doc._positionWarning.remove();
        doc._positionWarning = null;
        renderTaskDock();
      }
    } catch {
      if (!doc._positionWarning) {
        doc._positionWarning = toast("阅读进度还没写入资料库。请稍后重新打开文档，核对位置后再关闭。", "error");
      }
    } finally {
      state.readerPosWrites.delete(key);
      if (write.next) persistReadingPositionToBackend(write.next.doc, write.next.pos, write.next);
    }
  }
  void save();
}

function scheduleReadingPositionSave(doc, patch, { immediate = false, keepalive = false } = {}) {
  const key = readerPosDocKey(doc);
  if (!key) return;
  const pos = normalizeClientReadingPos({
    ...patch,
    updated_at: Date.now(),
  });
  const hadSaved = Boolean(readLocalReadingPos(key) || doc?.annotation?.reading_position);
  if (!pos && !hadSaved) return;
  writeLocalReadingPos(key, pos);
  doc._lastReadingPosition = pos;
  if (doc.annotation) doc.annotation.reading_position = pos;
  if (state.readerPosTimer) {
    clearTimeout(state.readerPosTimer);
    state.readerPosTimer = null;
  }
  if (immediate) {
    state.readerPosPending = null;
    persistReadingPositionToBackend(doc, pos, { keepalive });
    return;
  }
  state.readerPosPending = { doc, pos };
  state.readerPosTimer = setTimeout(() => {
    state.readerPosTimer = null;
    const pending = state.readerPosPending;
    state.readerPosPending = null;
    if (pending) {
      persistReadingPositionToBackend(pending.doc, pending.pos, { keepalive: false });
    }
  }, 800);
}

function captureAndFlushReadingPosition({ keepalive = false } = {}) {
  if (state.readerPosTimer) clearTimeout(state.readerPosTimer);
  state.readerPosTimer = null;
  const doc = state.drawerDoc;
  const tab = state.drawerActiveTab;
  const pending = state.readerPosPending;
  state.readerPosPending = null;
  if (doc && (!state.drawerOpenedFromHit || state.drawerReaderTouched)) {
    if (doc.preview_kind === "pdf" && tab === "preview") {
      const rs = window.PaperReader?.getReadingState?.();
      if ((state.drawerFullscreen || state.drawerReaderTouched) && rs?.kind === "pdf" && rs.ready && rs.page >= 1) {
        scheduleReadingPositionSave(doc, pdfReadingPosition(doc, rs.page), {immediate:true, keepalive});
        return;
      }
    } else if (state.drawerFullscreen && !doc._loadingFull && !needsFullText(doc, tab)) {
      const pos = textReadingPosition(doc, tab);
      if (pos && (pos.scroll > 0 || state.drawerReaderTouched || savedTextPosition(doc, tab))) {
        scheduleReadingPositionSave(doc, pos, {immediate:true, keepalive});
        return;
      }
    }
  }
  // Closing the narrow drawer after leaving fullscreen must not remeasure the reflowed page.
  // Retry the last real position if the server had not acknowledged it.
  if (pending) persistReadingPositionToBackend(pending.doc, pending.pos, {keepalive});
  else if (doc && doc._lastReadingPosition !== undefined)
    persistReadingPositionToBackend(doc, doc._lastReadingPosition, {keepalive});
}

async function openDocDrawer(kb, project, rel_path, defaultTab = "preview", pdfPage = 0, hit = null, options = null) {
  if (state.drawerDoc) {
    captureAndFlushReadingPosition({ keepalive: false });
  }
  if (state.readingNoteDirty && state.drawerDoc) {
    saveReadingNoteNow({ silent: true });
  } else if (state.readingNoteTimer) {
    clearTimeout(state.readingNoteTimer);
    state.readingNoteTimer = null;
  }
  const reqSeq = ++state.drawerReqSeq;
  const expectedProject = projectRef(project);
  window.EvidenceUI?.detach();
  window.PaperReader?.destroy?.();
  state.drawerHideEvidence = Boolean(options?.record);
  state.drawerOpenedFromHit = Boolean((Number.isInteger(pdfPage) && pdfPage > 0) || hit || options?.record);
  state.drawerReaderTouched = false;
  state.drawerRestoredHintPending = "";
  const insertPageBtn = $("btn-insert-note-page");
  if (insertPageBtn) insertPageBtn.classList.add("hidden");
  const noteStatus = $("reading-note-status");
  if (noteStatus) noteStatus.textContent = "";
  const readingNoteEl = $("ann-reading-note");
  if (readingNoteEl) readingNoteEl.value = "";
  state.readingNoteDirty = false;
  state.readingNoteLastSaved = "";
  // Immediately open drawer with filename & lightweight loading state to avoid blank delay or stale content
  $("btn-drawer-clean")?.classList.add("hidden");
  $("btn-drawer-bibliography")?.classList.add("hidden");
  state.drawerReturnHit = options?.returnHit || null;
  const returnHitBtn = $("btn-drawer-return-hit");
  if (returnHitBtn) {
    returnHitBtn.classList.toggle("hidden", !state.drawerReturnHit);
    returnHitBtn.onclick = state.drawerReturnHit ? () => {
      const saved = state.drawerReturnHit;
      state.drawerReturnHit = null;
      if (saved) openHit(saved);
    } : null;
  }
  const initAiSlot = $("drawer-ai-trigger-slot");
  if (initAiSlot) initAiSlot.innerHTML = "";
  const fallbackName = String(rel_path || "").split("/").pop() || "文档详情";
  state.drawerDoc = null;
  const oldProof = $("btn-scan-proof");
  if (oldProof) { oldProof.onclick = null; oldProof.classList.add("hidden"); }
  for (const id of ["ann-year", "ann-author", "ann-tags", "ann-note", "ann-reading-note", "ann-clean-status"]) {
    const field = $(id);
    if (field) { field.value = ""; field.disabled = true; }
  }
  const save = $("btn-save-annotation");
  if (save) { save.disabled = true; save.textContent = "保存标注"; }
  $("drawer-title").title = "";
  $("drawer-path").title = "";
  $("ann-clean-wrap")?.classList.add("hidden");
  $("ann-role-wrap")?.classList.add("hidden");
  $("drawer-title").textContent = fallbackName;
  const inspector = document.querySelector?.(".drawer-inspector");
  if (inspector) inspector.scrollTop = 0;
  $("drawer-path").textContent = rel_path || "";
  $("drawer-chunk-count").textContent = "…";
  $("drawer-badges").innerHTML = `
    <span class="badge ${kb === "theory" ? "badge-theory" : "badge-primary"}">${kb === "theory" ? "理论文献库" : `一手资料 · ${esc(formatProjectName(project))}`}</span>
  `;
  $("drawer-warning")?.classList.add("hidden");
  const initOxrBar = $("drawer-oxr-bar");
  if (initOxrBar) {
    initOxrBar.classList.add("hidden");
    initOxrBar.innerHTML = "";
  }
  const initAiSummary = $("drawer-ai-summary");
  if (initAiSummary) {
    initAiSummary.innerHTML = "";
    initAiSummary.classList.add("hidden");
  }
  $("drawer-tab-btn-ocr")?.classList.add("hidden");
  const initOcrPane = $("drawer-tab-ocr");
  if (initOcrPane) initOcrPane.innerHTML = "";
  const loadingHtml = `<div class="empty-state drawer-loading-state">正在加载原文与切片…</div>`;
  $("drawer-tab-preview").innerHTML = loadingHtml;
  $("drawer-tab-chunks").innerHTML = loadingHtml;
  setDrawerTab(defaultTab === "chunks" ? "chunks" : "preview");
  $("drawer-backdrop").classList.remove("hidden");
  $("doc-drawer").classList.remove("hidden");

  try {
    const qs = new URLSearchParams({ kb, project, rel_path });
    const doc = await api(hit ? focusedUrl(hit) : `/api/file/preview?${qs}`);
    if (reqSeq !== state.drawerReqSeq) return;
    if (doc.kb !== kb || (kb === "primary" && (doc.project !== project ||
        (expectedProject && doc.project_ref !== expectedProject)))) {
      throw new StudioProblem("资料项目已变化，请刷新后重新打开。");
    }
    state.drawerDoc = doc;
    $("btn-drawer-bibliography")?.classList.toggle("hidden", kb !== "theory" || doc.extension !== ".pdf" || !doc.doc_id);
    const scanProofBtn = $("btn-scan-proof");
    if (scanProofBtn) {
      const canCompare = doc.extension === ".pdf" && doc.doc_id && window.ScanProof;
      scanProofBtn.classList.toggle("hidden", !canCompare);
      scanProofBtn.onclick = canCompare ? () => {
        const page = window.PaperReader?.getCurrentPage?.() || doc.focus?.page || pdfPage || 1;
        const hint = options?.evidence?.item?.exact || options?.initialQuote || hit?.phrase || "";
        window.ScanProof.open(doc, page, hint, scanProofBtn);
      } : null;
    }
    const reviewBtn = $("btn-drawer-clean");
    const materialKind=doc.annotation?.material_kind;
    const nonInterview=doc.draft_label || (materialKind && materialKind!=="interview");
    if (reviewBtn && doc.kb === "primary" && !nonInterview && window.ReviewUI?.supports(doc.relative_path)) {
      reviewBtn.classList.remove("hidden");
      reviewBtn.onclick = () => window.openReview(doc.project, doc.relative_path);
    }

    $("drawer-title").textContent = doc.title;
    $("drawer-title").title = doc.title;
    const rawRel = doc.relative_path || rel_path || "";
    const isDerivedOcr = /\.(?:oxr|ocr)\.md$/i.test(rawRel);
    const displayRel = isDerivedOcr ? rawRel.replace(/\.(?:oxr|ocr)\.md$/i, ".pdf") : rawRel;
    $("drawer-path").textContent = formatSubKbName(displayRel);
    $("drawer-path").title = isDerivedOcr
      ? `识别派生文本：${rawRel}（${doc.source_path}）`
      : doc.source_path;
    $("drawer-chunk-count").textContent = String(doc.chunk_count || doc.chunks.length);

    const extBadge = isDerivedOcr
      ? `<span class="badge badge-neutral" title="扫描件文字识别稿（${esc(rawRel.split("/").pop())}）">识别全文</span>`
      : `<span class="badge badge-neutral">${esc(doc.extension.toUpperCase())}</span>`;
    $("drawer-badges").innerHTML = `
      <span class="badge ${kb === "theory" ? "badge-theory" : "badge-primary"}">${kb === "theory" ? "理论文献库" : `一手资料 · ${esc(formatProjectName(project))}`}</span>
      ${extBadge}
      ${doc.page_count ? `<span class="badge badge-neutral">${esc(doc.page_count)} 页</span>` : ""}
      ${doc.read_only ? `<span class="badge badge-warn">外部只读</span>` : ""}
    `;

    const warnEl = $("drawer-warning");
    if (doc.warnings && doc.warnings.length) {
      warnEl.textContent = `⚠ ${doc.warnings.join(" ")}`;
      warnEl.classList.remove("hidden");
    } else {
      warnEl.classList.add("hidden");
    }

    // On-demand SoMark OXR & Local Offline OCR bar for PDFs
    const oxrBar = $("drawer-oxr-bar");
    if (doc.extension === ".pdf") {
      const hasWarn = doc.warning_kind === "扫描件";
      const derivedRel =
        doc.derived_text_rel_path || doc.oxr_derived_rel_path || doc.ocr_derived_rel_path;
      const derivedName = derivedRel ? derivedRel.split("/").pop() : "";
      const managed = Boolean(doc.page_ocr?.total);
      const actionsHtml = `
        <div class="drawer-oxr-actions">
          ${doc.doc_id ? `<button type="button" class="btn btn-xs btn-secondary" id="btn-page-ocr">按页补扫</button>` : ""}
          ${
            doc.vision_ocr_available
              ? `<button type="button" class="btn btn-xs btn-secondary" id="btn-trigger-local-ocr" aria-label="整本纯本地离线 OCR${doc.local_ocr_engine ? '（' + esc(doc.local_ocr_engine) + '）' : ''}" ${
                  doc.read_only ? 'disabled title="只读项目无法保存识别稿。请把有权处理的副本导入可写子库。"' : ""
                }>整本离线 OCR</button>`
              : ""
          }
          <button type="button" class="btn btn-xs ${hasWarn ? "btn-amber" : "btn-ghost"}" id="btn-trigger-oxr" ${
            doc.read_only ? 'disabled title="只读项目无法保存识别稿。请把有权处理的副本导入可写子库。"' : ""
          }>${doc.oxr_derived_rel_path ? "重新识别（云端 OXR）" : "✦ SoMark OXR（云端）"}</button>
        </div>
      `;
      oxrBar.classList.remove("hidden");
      oxrBar.classList.toggle("highlight", hasWarn && !derivedRel);
      const derivedIsLocalOcr = Boolean(
        derivedRel &&
        !doc.oxr_derived_rel_path &&
        (doc.derived_text_kind === "ocr" || /\.ocr\.md$/i.test(derivedRel))
      );
      if (hasWarn || derivedRel || managed) {
        oxrBar.innerHTML = `
          <span${derivedRel && derivedName ? ` title="派生文本：${esc(derivedName)}"` : ""}>${
            derivedRel
              ? derivedIsLocalOcr
                ? "✦ 已由本地离线 OCR 识别（原扫描 PDF 保持只读）· 竖排/双栏/复杂表可改用云端 OXR 覆盖"
                : "✦ 已完成文字识别（原扫描 PDF 保持只读）"
              : doc.read_only ? "当前项目只读，可查看疑似扫描页。"
              : doc.page_ocr?.drafts ? `有 ${doc.page_ocr.drafts} 页草稿，请点「按页补扫」核对后入库。`
              : managed ? `已补扫 ${doc.page_ocr.done} 页 · 无需识别 ${doc.page_ocr.ignored} 页`
              : "可先核对疑似扫描页，只识别选中的页面。"
          }</span>
          ${actionsHtml}
        `;
      } else {
        oxrBar.innerHTML = `
          <details class="drawer-ocr-fold">
            <summary>需要重新识别 PDF 文字？</summary>
            <div class="drawer-ocr-fold-body">
              <span>如果文字错列、乱码或缺失，可尝试重新识别。</span>
              ${actionsHtml}
            </div>
          </details>
        `;
      }
      $("btn-page-ocr")?.addEventListener("click", e => window.PageOCR.open(doc, e.currentTarget));
      $("btn-trigger-local-ocr")?.addEventListener("click", () => {
        openLocalOcrModal(doc);
      });
      $("btn-trigger-oxr")?.addEventListener("click", () => {
        openOxrConfirmModal(doc);
      });
    } else {
      oxrBar.classList.add("hidden");
      oxrBar.innerHTML = "";
    }

    // Fill annotation form
    for (const id of ["ann-year", "ann-author", "ann-tags", "ann-note", "ann-reading-note"]) {
      if ($(id)) $(id).disabled = false;
    }
    if (save) save.disabled = false;
    const ann = doc.annotation || {};
    $("ann-year").value = ann.year_or_date || "";
    $("ann-author").value = ann.author_or_role || "";
    $("ann-author-label").textContent = kb === "theory" ? "作者 / 期刊" : "受访者角色 / 来源";
    const policyDoc=doc.kb==="primary" && formatSubKbName(doc.relative_path).split("/").slice(0,-1).includes("政策与档案");
    $("ann-clean-status").disabled=Boolean(policyDoc || nonInterview);
    $("ann-clean-status").title=policyDoc?"已核验的权威参考资料，不参与访谈清洗":"";
    $("ann-clean-status").value = policyDoc?"verified":ann.clean_status || "raw";
    $("ann-clean-wrap").classList.toggle("hidden", kb !== "primary" || Boolean(nonInterview && !policyDoc));
    const tagsInput = $("ann-tags");
    tagsInput.value = (ann.tags || []).join(", ");
    const role = $("ann-role");
    const showRole = kb === "primary" && !/\.(oxr|ocr)\.md$/i.test(rel_path);
    $("ann-role-wrap")?.classList.toggle("hidden", !showRole);
    tagsInput.oninput = null;
    if (role && showRole) {
      // Keep a single, visible source of truth. Saving the form persists normal tags.
      const reserved = ["作者旧稿", "原始资料"];
      const tags = () => tagsInput.value.split(/[,，]/).map(t => t.trim()).filter(Boolean);
      const syncRole = () => { role.value = reserved.find(t => tags().includes(t)) || ""; };
      if (role.options?.[0]) role.options[0].textContent = doc.draft_hint ? "自动 · 疑似旧稿" : "自动判断";
      syncRole();
      tagsInput.oninput = syncRole;
      role.onchange = () => {
        tagsInput.value = [...tags().filter(t => !reserved.includes(t)), role.value].filter(Boolean).join(", ");
      };
    }
    $("ann-note").value = ann.note || "";
    const rnEl = $("ann-reading-note");
    if (rnEl) rnEl.value = ann.reading_note || "";
    state.readingNoteLastSaved = ann.reading_note || "";
    state.readingNoteDirty = false;
    const rnStatus = $("reading-note-status");
    if (rnStatus) rnStatus.textContent = ann.reading_note ? "已保存" : "";
    renderDrawerAiSummary(doc);

    // Preview Pane
    const prevPane = $("drawer-tab-preview");
    const dbSavedPos = normalizeClientReadingPos(doc?.annotation?.reading_position);
    const savedKey = readerPosDocKey(doc);
    if (savedKey) {
      state.readerPosLastSent.set(savedKey, readingPosSignature(dbSavedPos));
    }
    const savedPos = !state.drawerOpenedFromHit ? resolveSavedReadingPos(doc) : null;
    if (doc.preview_kind === "pdf") {
      let restoredPage =
        !state.drawerOpenedFromHit && savedPos && Number(savedPos.page) > 1
          ? Math.floor(Number(savedPos.page))
          : 0;
      if (restoredPage > 1 && Number(doc.page_count) > 0) {
        restoredPage = Math.min(restoredPage, Math.floor(Number(doc.page_count)));
      }
      const initPg = Number.isInteger(pdfPage) && pdfPage > 0 ? pdfPage : restoredPage || 1;
      if (restoredPage > 1 && !(Number.isInteger(pdfPage) && pdfPage > 0)) {
        state.drawerRestoredHintPending = `已回到上次阅读的第 ${restoredPage} 页`;
      }
      if (initPg > 1) doc.raw_url = String(doc.raw_url || "").split("#")[0] + "#page=" + initPg;
      if (window.PaperReader?.mountPdf) {
        const insertBtn = $("btn-insert-note-page");
        if (insertBtn) {
          insertBtn.textContent = `+ p.${initPg}`;
          insertBtn.classList.remove("hidden");
        }
        const outlineLibrary = document.documentElement.dataset.library;
        window.PaperReader.mountPdf(prevPane, doc, {
          initialPage: initPg,
          loadLayout: doc.pdf_revision && doc.doc_id ? async () => {
            const current = () => state.drawerDoc === doc && document.documentElement.dataset.library === outlineLibrary;
            if (!current()) return [];
            const data = await api("/api/file/scan-proof", {
              method: "POST", headers: {"Content-Type":"application/json"},
              body: JSON.stringify({kb:doc.kb, project:doc.project || "", rel_path:doc.relative_path,
                doc_id:doc.doc_id, pdf_revision:doc.pdf_revision, action:"outline"}),
            });
            return current() ? data.sections : [];
          } : null,
          isFullscreen: state.drawerFullscreen,
          isInspectorOpen: state.drawerInspectorOpen,
          hideEvidenceActions: state.drawerHideEvidence,
          onOpenSystem: () => openDocInSystemApp(doc),
          onEnterFullscreen: () => setDocFullscreen(true),
          onExitFullscreen: () => setDocFullscreen(false),
          onToggleInspector: () => toggleDocInspector(),
          onOutlineOpenChange: (open) => {
            if (open && state.drawerInspectorOpen) setDocInspector(false);
          },
          onCaptureExcerpt: () => window.EvidenceUI?.captureCurrent?.(false),
          onCaptureCode: () => window.EvidenceUI?.captureCurrent?.(true),
          onSwitchTab: (t) => setDrawerTab(t),
          onPageChange: (page, _total, label, meta) => {
            const btn = $("btn-insert-note-page");
            if (btn) btn.textContent = `+ p.${label || page}`;
            if (
              meta?.ready &&
              meta?.source === "user" &&
              state.drawerDoc === doc &&
              state.drawerActiveTab === "preview" && (state.drawerFullscreen || !state.drawerOpenedFromHit)
            ) {
              state.drawerReaderTouched = true;
              scheduleReadingPositionSave(doc, pdfReadingPosition(doc, page));
            }
          },
        });
      } else {
        prevPane.innerHTML = `<iframe class="pdf-frame" src="${esc(doc.raw_url)}" title="PDF 预览"></iframe>`;
      }
    } else {
      renderTextPreviewPane(prevPane, doc);
    }

    if (doc.focus && hit) renderFocus(prevPane, doc, hit);
    if (options?.record && doc.preview_kind === "pdf") scanControls(prevPane, doc, pdfPage, options);

    // OCR Full-Text Pane (when PDF has valid derived .oxr.md / .ocr.md)
    const ocrTabBtn = $("drawer-tab-btn-ocr");
    const ocrPane = $("drawer-tab-ocr");
    if (doc.extension === ".pdf" && doc.derived_preview_text) {
      ocrTabBtn.textContent =
        doc.derived_text_kind === "ocr" ? "离线 OCR 全文" : "OXR 识别全文";
      ocrTabBtn.classList.remove("hidden");
      renderDerivedOcrPane(ocrPane, doc);
    } else {
      ocrTabBtn.classList.add("hidden");
      ocrPane.innerHTML = "";
    }

    // Chunks Pane
    const chunkPane = $("drawer-tab-chunks");
    function renderChunks(doc) {
      const limitBanner =
        doc.chunk_count > doc.chunks.length
          ? `<div class="readonly-banner">当前展示前 ${doc.chunks.length} 条 / 共 ${doc.chunk_count} 个检索切片。</div>`
          : "";
      chunkPane.innerHTML =
        limitBanner +
        doc.chunks
          .map(
            (ch) => `
          <div class="chunk-card">
            <div class="chunk-card-head">
              <strong>片段 #${Number(ch.chunk_index || 0) + 1}${ch.location ? ` · ${esc(ch.location)}` : ""}</strong>
              <span>${esc(ch.section || "")} (${ch.content.length} 字)</span>
            </div>
            <pre class="chunk-card-body">${esc(ch.content)}</pre>
          </div>
        `
          )
          .join("");
    }
    if (doc.chunks.length) {
      renderChunks(doc);
    } else {
      chunkPane.innerHTML = `
        <div class="empty-state">
          <p>该文档尚未入库或未提取到文本切片。</p>
          <button class="btn btn-primary btn-sm" id="btn-drawer-sync-now">立即同步并查看切片</button>
        </div>
      `;
      $("btn-drawer-sync-now")?.addEventListener("click", async (e) => {
        const btn = e.currentTarget;
        if (!btn || btn.disabled) return;
        const current = () => reqSeq === state.drawerReqSeq && state.drawerDoc === doc &&
          state.drawerActiveTab === "chunks";
        try {
          const result = await runSync(kb, project, { triggerBtn: btn });
          if (!current() || !result) return;
          if (result.unconfirmed || result.already_running) return showNotificationCenter(true);
          if (result.task && result.task.status !== "done") return;
          const projectChanged = () => kb === "primary" && expectedProject && projectRef(project) !== expectedProject;
          if (projectChanged()) throw new StudioProblem("资料项目已变化，请刷新后重新打开。");
          // The inspector stays editable during sync. Reopening it would clear
          // unsaved annotations or race an automatic reading-note save.
          const editing = save?.disabled || state.readingNoteDirty || state.readingNoteSavingDoc === doc ||
            $("ann-year").value !== (ann.year_or_date || "") ||
            $("ann-author").value !== (ann.author_or_role || "") ||
            $("ann-tags").value !== (ann.tags || []).join(", ") ||
            $("ann-note").value !== (ann.note || "") ||
            (!$("ann-clean-status").disabled && $("ann-clean-status").value !== (ann.clean_status || "raw"));
          if (!editing) return await openDocDrawer(kb, project, rel_path, "chunks");
          btn.disabled = true;
          const fresh = await api(`/api/file/preview?${qs}`);
          if (!current()) return;
          if (projectChanged() || fresh.kb !== kb || fresh.relative_path !== doc.relative_path ||
              (kb === "primary" && (fresh.project !== project || fresh.project_ref !== doc.project_ref)) ||
              (doc.pdf_revision && fresh.pdf_revision !== doc.pdf_revision)) {
            throw new StudioProblem("资料已变化，请先保留修改，再核对原件。");
          }
          if (fresh.chunks.length) {
            doc.chunks = fresh.chunks;
            doc.chunk_count = fresh.chunk_count;
            doc.chunks_source_rel_path = fresh.chunks_source_rel_path;
            $("drawer-chunk-count").textContent = String(doc.chunk_count || doc.chunks.length);
            renderChunks(doc);
          }
        } catch (err) {
          if (current()) toast(issueMessage(err), "error");
        } finally {
          if (btn.isConnected) btn.disabled = false;
        }
      });
    }

    const effectiveTab =
      defaultTab === "ocr" && !(doc.extension === ".pdf" && doc.derived_preview_text)
        ? "preview"
        : defaultTab;
    setDrawerTab(effectiveTab);
    window.EvidenceUI?.attach(doc,hit,options);
    $("drawer-backdrop").classList.remove("hidden");
    $("doc-drawer").classList.remove("hidden");
  } catch (err) {
    if (reqSeq !== state.drawerReqSeq) return;
    const errHtml = `<div class="empty-state">加载失败：${esc(issueMessage(err))}</div>`;
    $("drawer-tab-preview").innerHTML = errHtml;
    $("drawer-tab-chunks").innerHTML = errHtml;
  }
}

function formatCharSpanLabel(chars) {
  const n = Number(chars || 0);
  if (!n) return "";
  return n >= 10000 ? `约 ${(n / 10000).toFixed(1).replace(/\.0$/, "")} 万字` : `${n} 字`;
}

function renderTextPreviewPane(prevPane, doc) {
  if (!prevPane || !doc) return;
  const totalLabel = formatCharSpanLabel(doc.preview_total_chars);
  const canLoadFull = Boolean(doc.preview_truncated && !doc.preview_full);
  const embedMode = Boolean(doc._snapshotEmbed && doc.snapshot_url);
  const truncMsg = doc.preview_full
    ? "文档超过 200 万字，当前预览前 200 万字；浏览全文请"
    : "文档较长，当前预览前 12 万字；浏览全文请";
  prevPane.innerHTML = `
    ${doc.snapshot_url ? `<div class="snapshot-tools">
      <strong>网页快照</strong>
      <button type="button" class="btn btn-sm ${embedMode ? "btn-primary" : "btn-secondary"}" data-toggle-snapshot-embed aria-pressed="${embedMode ? "true" : "false"}">${embedMode ? "返回整理文本" : "内嵌原页排版"}</button>
      <a class="btn btn-sm btn-ghost" href="${esc(doc.snapshot_url)}" target="_blank" rel="noopener noreferrer">查看采集时的页面</a>
      <a class="btn btn-sm btn-ghost" href="${esc(doc.snapshot_url)}&amp;download=1" download>下载离线网页</a>
    </div>` : doc.filename?.endsWith(".snapshot.md") ? '<div class="readonly-banner">关联网页快照缺失，以下为保存的正文。</div>' : ""}
    ${!embedMode && doc.preview_truncated ? `<div class="readonly-banner">${truncMsg} ${canLoadFull ? `<button type="button" class="btn btn-xs btn-secondary" data-load-full-preview>加载完整全文${totalLabel ? `（${esc(totalLabel)}）` : ""}</button> ` : ""}<button type="button" class="btn btn-xs btn-ghost" data-inline-open-system>用系统打开</button></div>` : ""}
    ${embedMode
      ? `<iframe class="snapshot-embed-frame" sandbox="" referrerpolicy="no-referrer" src="${esc(doc.snapshot_url)}&amp;embed=1" title="离线网页原页排版"></iframe>`
      : `<pre class="text-preview">${esc(doc.preview_text || "(空文本)")}</pre>`}
  `;
  prevPane.querySelector("[data-inline-open-system]")?.addEventListener("click", () => openDocInSystemApp(doc));
  prevPane.querySelector("[data-load-full-preview]")?.addEventListener("click", (e) => {
    loadFullDocumentPreview(doc, e.currentTarget);
  });
  prevPane.querySelector("[data-toggle-snapshot-embed]")?.addEventListener("click", () => {
    doc._snapshotEmbed = !doc._snapshotEmbed;
    renderTextPreviewPane(prevPane, doc);
  });
}

function renderDerivedOcrPane(ocrPane, doc) {
  if (!ocrPane || !doc) return;
  const totalLabel = formatCharSpanLabel(doc.derived_total_chars);
  const canLoadFull = Boolean(doc.derived_preview_truncated && !doc.preview_full);
  ocrPane.innerHTML = `
    ${doc.derived_preview_truncated
      ? `<div class="readonly-banner">OCR 派生全文较长，此处展示前 ${doc.preview_full ? "200 万" : "12 万"}字。${canLoadFull ? ` <button type="button" class="btn btn-xs btn-secondary" data-load-full-preview>加载完整全文${totalLabel ? `（${esc(totalLabel)}）` : ""}</button>` : ""}</div>`
      : ""}
    <pre class="text-preview">${esc(doc.derived_preview_text)}</pre>
  `;
  ocrPane.querySelector("[data-load-full-preview]")?.addEventListener("click", (e) => {
    loadFullDocumentPreview(doc, e.currentTarget);
  });
}

async function loadFullDocumentPreview(doc, triggerBtn = null) {
  if (!doc || doc.preview_full || doc._loadingFull) return;
  const loadingTab = state.drawerActiveTab;
  doc._loadingFull = true;
  if (triggerBtn) {
    triggerBtn.disabled = true;
    triggerBtn.textContent = "正在加载完整全文…";
  }
  try {
    const qs = new URLSearchParams({
      kb: doc.kb,
      project: doc.project || "",
      rel_path: doc.relative_path,
      full: "1",
    });
    if (doc.preview_edition) qs.set("edition", doc.preview_edition);
    const fullDoc = await api(`/api/file/preview?${qs.toString()}`);
    if (state.drawerDoc !== doc) return;
    const saved = savedTextPosition(doc, loadingTab);
    const restoreAfterLoad = saved?.full ? saved : textReadingPosition(doc, loadingTab) || saved;
    doc.preview_text = fullDoc.preview_text;
    doc.preview_truncated = Boolean(fullDoc.preview_truncated);
    doc.preview_total_chars = fullDoc.preview_total_chars;
    doc.preview_full = true;
    doc.preview_outline = fullDoc.preview_outline || [];
    if (fullDoc.derived_preview_text) {
      doc.derived_preview_text = fullDoc.derived_preview_text;
      doc.derived_preview_truncated = Boolean(fullDoc.derived_preview_truncated);
      doc.derived_total_chars = fullDoc.derived_total_chars;
    }
    const prevPane = $("drawer-tab-preview");
    if (doc.preview_kind === "text" && prevPane) renderTextPreviewPane(prevPane, doc);
    const ocrPane = $("drawer-tab-ocr");
    if (doc.extension === ".pdf" && doc.derived_preview_text && ocrPane) renderDerivedOcrPane(ocrPane, doc);
    if (state.drawerFullscreen) syncDocFullscreenUi();
    if (state.drawerActiveTab === loadingTab) {
      restoreTextPosition(doc, loadingTab, restoreAfterLoad);
      if (state.drawerFullscreen && restoreAfterLoad?.full && restoreAfterLoad.scroll) {
        showFullscreenEscHint(`已回到上次阅读位置（约 ${Math.round(restoreAfterLoad.scroll * 100)}%）`);
      }
    }
  } catch (err) {
    if (triggerBtn && triggerBtn.isConnected) {
      triggerBtn.disabled = false;
      triggerBtn.textContent = "加载完整全文";
    }
    toast(issueMessage(err), "error");
  } finally {
    doc._loadingFull = false;
  }
}

function syncDocFullscreenUi() {
  const drawer = $("doc-drawer");
  if (!drawer) return;
  const isFs = Boolean(state.drawerFullscreen);
  const isIns = isFs && Boolean(state.drawerInspectorOpen);
  document.body?.classList?.toggle("reader-fullscreen-open", isFs);
  drawer.classList.toggle("fullscreen", isFs);
  drawer.classList.toggle("inspector-open", isIns);
  const doc = state.drawerDoc;
  const pdfToolbarHandlesFs = Boolean(
    doc && doc.preview_kind === "pdf" && state.drawerActiveTab === "preview" && window.PaperReader?.isActivePdf?.()
  );
  const fsBtn = $("btn-drawer-fullscreen");
  if (fsBtn) {
    fsBtn.setAttribute?.("aria-pressed", isFs ? "true" : "false");
    fsBtn.classList.toggle("hidden", !isFs && pdfToolbarHandlesFs);
    const labelSpan = fsBtn.querySelector?.("span");
    if (labelSpan) labelSpan.textContent = isFs ? "退出全屏" : "全屏阅读";
  }
  const usesPdfBar = Boolean(isFs && pdfToolbarHandlesFs);
  const needTextBar = Boolean(isFs && doc && !usesPdfBar);
  drawer.classList.toggle("has-text-fs-bar", needTextBar);
  if (needTextBar && window.PaperReader?.mountTextFullscreenBar) {
    const chrome = window.PaperReader.mountTextFullscreenBar(drawer, doc, {
      activeTab: state.drawerActiveTab,
      isInspectorOpen: isIns,
      hideEvidenceActions: state.drawerHideEvidence,
      onExitFullscreen: () => setDocFullscreen(false),
      onToggleInspector: () => toggleDocInspector(),
      onOutlineOpenChange: (open) => {
        if (open && state.drawerInspectorOpen) setDocInspector(false);
      },
      onSwitchTab: (t) => setDrawerTab(t),
      onCaptureExcerpt: () => window.EvidenceUI?.captureCurrent?.(false),
      onCaptureCode: () => window.EvidenceUI?.captureCurrent?.(true),
    });
    chrome?.classList.remove("hidden");
  } else {
    window.PaperReader?.cleanupTextMode?.();
    drawer.querySelector?.("#pr-text-fs-chrome")?.classList.add("hidden");
    drawer.querySelector?.("#pr-text-fs-bar")?.classList.add("hidden");
  }
  window.PaperReader?.setFullscreenState?.(isFs, isIns);
}

function showFullscreenEscHint(prefixText = "") {
  const hint = $("fs-esc-hint");
  if (!hint) return;
  if (state.fsHintTimer) clearTimeout(state.fsHintTimer);
  const baseHtml =
    '<span>按 <kbd>Esc</kbd> 退出全屏</span><span class="fs-hint-sep">·</span><span><kbd>↑</kbd><kbd>↓</kbd> 翻页</span><span class="fs-hint-sep">·</span><span><kbd>←</kbd><kbd>→</kbd> 侧栏</span>';
  hint.innerHTML = prefixText
    ? `<span>${esc(prefixText)}</span><span class="fs-hint-sep">·</span>${baseHtml}`
    : baseHtml;
  hint.classList.remove("hidden");
  if (typeof requestAnimationFrame === "function") {
    requestAnimationFrame(() => hint.classList.add("visible"));
  } else {
    hint.classList.add("visible");
  }
  state.fsHintTimer = setTimeout(() => {
    hint.classList.remove("visible");
    state.fsHintTimer = setTimeout(() => {
      hint.classList.add("hidden");
      state.fsHintTimer = null;
    }, 200);
  }, prefixText ? 3600 : 3000);
}

function hideFullscreenEscHint() {
  if (state.fsHintTimer) {
    clearTimeout(state.fsHintTimer);
    state.fsHintTimer = null;
  }
  const hint = $("fs-esc-hint");
  if (hint) {
    hint.classList.remove("visible");
    hint.classList.add("hidden");
  }
}

function setDocFullscreen(open) {
  const next = Boolean(open);
  const entering = next && !state.drawerFullscreen;
  const exiting = !next && state.drawerFullscreen;
  const doc = state.drawerDoc;
  const tab = state.drawerActiveTab;
  let position = null;
  if (doc && textTab(doc, tab) && !state.drawerOpenedFromHit && (entering || exiting)) {
    const saved = savedTextPosition(doc, tab);
    const visible = textReadingPosition(doc, tab);
    position = saved?.full && needsFullText(doc, tab) ? saved : visible || saved;
  }
  if (exiting && doc) captureAndFlushReadingPosition({keepalive: true});
  state.drawerFullscreen = next;
  if (!state.drawerFullscreen) {
    if (state.readingNoteDirty && state.drawerDoc) {
      saveReadingNoteNow({ silent: true });
    }
    state.drawerInspectorOpen = false;
    window.PaperReader?.setOutlineOpen?.(false);
    hideFullscreenEscHint();
  }
  syncDocFullscreenUi();
  if (entering) {
    let hint = tab === "preview" ? state.drawerRestoredHintPending : "";
    if (position?.scroll && savedTextPosition(doc, tab) && !needsFullText(doc, tab) && !doc._textHintShown) {
      hint = `已回到上次阅读位置（约 ${Math.round(position.scroll * 100)}%）`;
      doc._textHintShown = true;
    }
    state.drawerRestoredHintPending = "";
    showFullscreenEscHint(hint);
    if (doc) resumeTextTab(doc, tab, position);
  } else if (exiting && doc) {
    restoreTextPosition(doc, tab, position);
  }
}

function setDocInspector(open) {
  if (!state.drawerFullscreen && open) return;
  const next = Boolean(open);
  if (state.drawerInspectorOpen === next) return;
  if (!next && state.readingNoteDirty && state.drawerDoc) {
    saveReadingNoteNow({ silent: true });
  }
  state.drawerInspectorOpen = next;
  if (next) {
    window.PaperReader?.setOutlineOpen?.(false);
  }
  syncDocFullscreenUi();
}

function toggleDocInspector() {
  if (!state.drawerFullscreen) return;
  setDocInspector(!state.drawerInspectorOpen);
}

async function revealDocInFileManager(doc, btn = null) {
  if (!doc || btn?.disabled) return;
  if (btn) btn.disabled = true;
  try {
    await api("/api/file/reveal", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        kb: doc.kb,
        project: doc.project,
        rel_path: doc.relative_path,
        mode: "reveal",
      }),
    });
  } catch (err) {
    toast(issueMessage(err), "error");
  } finally {
    if (btn && btn.isConnected !== false) btn.disabled = false;
  }
}

async function openDocInSystemApp(doc, btn = null) {
  if (!doc || btn?.disabled) return;
  if (btn) btn.disabled = true;
  try {
    await api("/api/file/reveal", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        kb: doc.kb,
        project: doc.project,
        rel_path: doc.relative_path,
        mode: "open",
      }),
    });
  } catch (err) {
    toast(issueMessage(err), "error");
  } finally {
    if (btn && btn.isConnected !== false) btn.disabled = false;
  }
}

async function saveReadingNoteNow({ silent = true } = {}) {
  if (state.readingNoteTimer) {
    clearTimeout(state.readingNoteTimer);
    state.readingNoteTimer = null;
  }
  const doc = state.drawerDoc;
  const input = $("ann-reading-note");
  if (!doc || !input) return;
  const val = String(input.value ?? "");
  if (val === state.readingNoteLastSaved && !state.readingNoteDirty) return;
  if (state.readingNoteSaving && state.readingNoteSavingVal === val && state.readingNoteSavingDoc === doc) return;
  state.readingNoteSaving = true;
  state.readingNoteSavingVal = val;
  state.readingNoteSavingDoc = doc;
  const statusEl = $("reading-note-status");
  if (statusEl) statusEl.textContent = "保存中…";
  try {
    await api("/api/annotations", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        kb: doc.kb,
        project: doc.project,
        project_ref: doc.project_ref,
        relative_path: doc.relative_path,
        reading_note: val,
      }),
    });
    if (state.drawerDoc === doc) {
      state.readingNoteLastSaved = val;
      state.readingNoteDirty = String(input.value ?? "") !== val;
      if (doc.annotation) doc.annotation.reading_note = val;
      if (statusEl) statusEl.textContent = state.readingNoteDirty ? "未保存…" : "已自动保存";
    }
    if (!silent) toast("阅读笔记已保存", "success");
  } catch (err) {
    if (statusEl && state.drawerDoc === doc) statusEl.textContent = "保存失败";
    if (!silent) toast(issueMessage(err), "error");
  } finally {
    if (state.readingNoteSavingDoc === doc && state.readingNoteSavingVal === val) {
      state.readingNoteSaving = false;
      state.readingNoteSavingVal = null;
      state.readingNoteSavingDoc = null;
    }
  }
}

function closeDocDrawer() {
  document.querySelector(".sp-dialog[open]")?.close();
  if (state.drawerDoc) {
    captureAndFlushReadingPosition({ keepalive: true });
  }
  if (state.readingNoteDirty && state.drawerDoc) {
    saveReadingNoteNow({ silent: true });
  }
  if (state.readingNoteTimer) {
    clearTimeout(state.readingNoteTimer);
    state.readingNoteTimer = null;
  }
  state.readingNoteDirty = false;
  state.drawerReqSeq += 1;
  state.drawerReturnHit = null;
  state.drawerFullscreen = false;
  state.drawerOpenedFromHit = false;
  state.drawerReaderTouched = false;
  state.drawerRestoredHintPending = "";
  state.drawerInspectorOpen = false;
  state.drawerHideEvidence = false;
  hideFullscreenEscHint();
  window.PaperReader?.destroy?.();
  syncDocFullscreenUi();
  $("btn-drawer-return-hit")?.classList.add("hidden");
  const slot = $("drawer-ai-trigger-slot");
  if (slot) slot.innerHTML = "";
  $("drawer-backdrop").classList.add("hidden");
  $("doc-drawer").classList.add("hidden");
  state.drawerDoc = null;
  window.EvidenceUI?.onClose();
}

function setDrawerTab(tab) {
  const doc = state.drawerDoc;
  if (doc && state.drawerFullscreen && state.drawerActiveTab !== tab) captureAndFlushReadingPosition();
  state.drawerActiveTab = tab;
  document.querySelectorAll(".drawer-tab").forEach((b) => {
    b.classList.toggle("active", b.dataset.tab === tab);
  });
  $("drawer-tab-preview").classList.toggle("hidden", tab !== "preview");
  $("drawer-tab-ocr")?.classList.toggle("hidden", tab !== "ocr");
  $("drawer-tab-chunks").classList.toggle("hidden", tab !== "chunks");
  syncDocFullscreenUi();
  if (tab === "preview") window.PaperReader?.relayout?.();
  if (doc) resumeTextTab(doc, tab);
}

/* =========================================================================
   Hybrid Search Sandbox
   ========================================================================= */
function syncSearchSelectors({ forceProject = null } = {}) {
  $("search-edition")?.classList.toggle("hidden", state.searchKb === "theory");
  const drafts = $("search-drafts");
  if (drafts) {
    drafts.classList.toggle("hidden", state.searchKb === "theory");
    if (drafts.options?.[2]) drafts.options[2].disabled = state.searchKb !== "primary";
    if (state.searchKb !== "primary" && drafts.value === "only") drafts.value = "exclude";
  }
  const ov = state.overview;
  if (!ov) return;
  $("search-kb-toggle")
    ?.querySelectorAll(".toggle-btn")
    .forEach((b) => b.classList.toggle("active", b.dataset.kb === state.searchKb));

  const isAll = state.searchKb === "all";
  const isPrimary = state.searchKb === "primary";
  const projSel = $("search-project");
  const subSel = $("search-subkb");
  const prevSub = subSel.value;

  projSel.classList.toggle("hidden", !isPrimary);
  subSel.disabled = isAll;
  if (isAll) {
    subSel.innerHTML = `<option value="">全部理论与一手子库</option>`;
  } else if (isPrimary) {
    const projects = ov.primary.projects || [];
    const hasOptions = projSel.options.length > 0;
    const old = projSel.value;
    const changed = state.searchSidebarProject !== state.selectedProject;
    const rawCur = forceProject ?? (hasOptions && !changed ? old : state.selectedProject);
    const curVal = rawCur && !projects.some(p => p.project === rawCur) ? state.selectedProject : rawCur;
    state.searchSidebarProject = state.selectedProject;
    projSel.innerHTML =
      `<option value="" ${curVal === "" ? "selected" : ""}>全部项目</option>` +
      projects
        .map(
          (p) =>
            `<option value="${esc(p.project)}" ${p.project === curVal ? "selected" : ""}>项目: ${esc(formatProjectName(p.project))}</option>`
        )
        .join("");
    const activeProj = projects.find((p) => p.project === projSel.value);
    const subs = activeProj ? activeProj.sub_kbs : [];
    const keepSub = !changed && old === curVal && subs.some((s) => s.sub_kb === prevSub) ? prevSub : "";
    subSel.innerHTML =
      `<option value="">全部一手子库</option>` +
      subs.map((s) => `<option value="${esc(s.sub_kb)}" ${s.sub_kb === keepSub ? "selected" : ""}>${esc(formatSubKbName(s.sub_kb))}</option>`).join("");
    const scopeChanged = changed || old !== curVal || keepSub !== prevSub;
    if (scopeChanged) state.searchResultsStale = true;
    return scopeChanged;
  } else {
    const subs = ov.theory.sub_kbs || [];
    const keepSub = subs.some((s) => s.sub_kb === prevSub) ? prevSub : "";
    subSel.innerHTML =
      `<option value="">全部理论子库</option>` +
      subs
        .map((s) => `<option value="${esc(s.sub_kb)}" ${s.sub_kb === keepSub ? "selected" : ""}>${esc(formatSubKbName(s.sub_kb))}</option>`)
        .join("");
  }
}

function searchFailure(err) {
  const msg = issueMessage(err);
  if (msg.startsWith("本次检索未完成")) return msg;
  return "本次检索未完成。" + (msg === uncertainMessage ? offlineMessage : msg);
}

function handleSearchScopeChange() {
  const query = $("search-query-input")?.value.trim() || "";
  const exact = $("search-exact")?.value.trim() || "";
  const key = `${query}\0${exact}`;
  if (state.lastSearchInputKey && key === state.lastSearchInputKey && (query || exact)) {
    runSearch(null, { force: true });
    return;
  }
  if (state.lastSearchInputKey) {
    state.searchReqSeq += 1;
    state.searchAbort?.abort();
    state.searchAbort = null;
    state.lastSearchInputKey = "";
    const bar = $("search-progress-bar");
    if (bar) {
      bar.classList.add("hidden");
      bar.classList.remove("is-done");
      bar.textContent = "";
    }
    const box = $("search-results");
    if (box) {
      box.innerHTML = `<div class="empty-state">已切换检索范围，点「检索」查看当前库的结果。</div>`;
    }
    const btn = $("btn-run-search");
    if (btn) {
      btn.disabled = false;
      btn.textContent = "检索";
    }
  }
}

function renderSearchHits(resp, exact_phrase, query) {
  const box = $("search-results");
  if (!resp.hits.length) {
    box.innerHTML = `<div class="empty-state">未命中相关片段。${resp.drafts_excluded
      ? "本次排除了作者旧稿和按名称判断的疑似稿件。可改选「包含作者旧稿」。"
      : "请确认对应资料已同步入库，或放宽筛选条件。"}</div>`;
    return;
  }
  box.innerHTML = resp.hits
    .map((h, idx) => {
      const hasRerank = h.rerank_score !== null && h.rerank_score !== undefined;
      const scoreLabel = hasRerank && resp.reranked
        ? `相关度 ${(h.rerank_score * 100).toFixed(1)}%`
        : `第 ${idx + 1} 条`;
      const scoreTitle = `Chunk #${h.chunk_index} · RRF ${h.score.toFixed(4)}${
        h.vector_score !== null && h.vector_score !== undefined
          ? ` · Vec ${h.vector_score.toFixed(3)}`
          : ""
      }${hasRerank ? ` · Rerank ${h.rerank_score.toFixed(4)}` : ""}`;
      return `
      <div class="hit-card">
        <div class="hit-header">
          <div>
            <div class="hit-title">[${idx + 1}] ${esc(h.title)}</div>
            <div class="hit-meta">
              <span class="badge ${h.kb === "theory" ? "badge-theory" : "badge-primary"}">${h.kb === "theory" ? `理论 · ${esc(formatSubKbName(h.topic) || "根目录")}` : `一手 · ${esc(formatProjectName(h.project))}${h.sub_kb ? ` / ${esc(formatSubKbName(h.sub_kb))}` : ""}`}</span>
              ${h.draft_label ? `<span class="badge badge-warn">${esc(h.draft_label)} · 请另核原始证据</span>` : ""}
              ${h.review_stale ? `<span class="badge badge-warn">${updatedTranscriptNotice}</span>` : ""}
              ${h.section ? `<span class="badge badge-neutral">${esc(h.section)}</span>` : ""}
              ${h.citations?.length ? '<span class="badge badge-success">含已核实引文</span>' : ""}
              ${h.location ? `<span class="badge badge-neutral">${esc(h.location)}</span>` : ""}
              ${hasRerank && resp.reranked ? `<span class="badge badge-success" title="${esc(scoreTitle)}">${esc(scoreLabel)}</span>` : ""}
            </div>
          </div>
          <button class="btn btn-xs btn-ghost hit-open-btn" data-index="${idx}" data-kb="${esc(h.kb)}" data-project="${esc(h.project)}" data-rel="${esc(h.relative_path)}">${h.review_version ? "查看校对稿" : "查看原文"}</button>
        </div>
        <pre class="hit-content">${esc(h.content)}</pre>
      </div>
    `;
    })
    .join("");
  box.querySelectorAll(".hit-open-btn").forEach((b) => {
    b.addEventListener("click", () => {
      openHit({...resp.hits[Number(b.dataset.index)], phrase: exact_phrase || query});
    });
  });
}

async function runSearch(e, { force = false } = {}) {
  if (e) e.preventDefault();
  const query = $("search-query-input").value.trim();
  const exact_phrase = $("search-exact").value.trim();
  if (!query && !exact_phrase) {
    toast("请输入检索词或精确短语", "error");
    return;
  }

  const btn = $("btn-run-search");
  if (btn.disabled && !force) return;
  const reqSeq = ++state.searchReqSeq;
  state.searchAbort?.abort();
  const controller = typeof AbortController === "function" ? new AbortController() : {abort() {}};
  state.searchAbort = controller;
  state.lastSearchInputKey = `${query}\0${exact_phrase}`;
  state.searchResultsStale = false;
  const bar = $("search-progress-bar");
  const taskId = genTaskId("search");
  $("search-results").innerHTML = "";
  btn.disabled = true;
  btn.textContent = "检索中…";
  if (bar) {
    bar.classList.remove("hidden", "is-done");
    bar.innerHTML = `
      <div class="search-progress-row">
        <span class="search-progress-stage">● 正在准备检索…</span>
        <span class="search-progress-timing">已发送至后台检索引擎</span>
      </div>
      <div class="task-progress-track compact" style="margin-top:6px"><div class="task-progress-fill indeterminate"></div></div>
    `;
  }
  const unsub = subscribeTask(taskId, (task) => {
    if (!bar || reqSeq !== state.searchReqSeq) return;
    const isDone = task.status === "done";
    const isErr = task.status === "error";
    const hasPct = typeof task.percent === "number" && Number.isFinite(task.percent);
    bar.classList.remove("hidden");
    bar.classList.toggle("is-done", isDone);
    if (!isDone) {
      bar.innerHTML = `
        <div class="search-progress-row">
          <span class="search-progress-stage">${isErr ? "✕" : "●"} ${esc(task.stage_label || "正在检索…")}</span>
          <span class="search-progress-timing">${esc(task.detail || "")}${task.elapsed_ms ? ` · ${formatDuration(task.elapsed_ms)}` : ""}</span>
        </div>
        <div class="task-progress-track compact" style="margin-top:6px">
          <div class="task-progress-fill ${isErr ? "error" : hasPct ? "" : "indeterminate"}" style="width:${hasPct ? `${task.percent}%` : "34%"}"></div>
        </div>
      `;
    }
  });
  try {
    const payload = {
      kb: state.searchKb,
      progressive: true,
      query,
      mode: $("search-mode").value,
      draft_scope: state.searchKb === "theory" ? "exclude" : ($("search-drafts")?.value || "exclude"),
      tag: $("search-tag").value.trim() || null,
      exact_phrase: exact_phrase || null,
      edition: $("search-edition")?.value || "confirmed",
      rerank: Boolean(state.overview?.reranker?.enabled),
      top_k: 10,
    };
    if (state.searchKb === "theory") {
      payload.topic = $("search-subkb").value || null;
    } else if (state.searchKb === "primary") {
      payload.project = $("search-project").value || null;
      payload.sub_kb = $("search-subkb").value || null;
    }

    const resp = await api("/api/search", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Task-Id": taskId },
      body: JSON.stringify(payload),
      signal: controller.signal,
    }, (initial) => {
      if (reqSeq !== state.searchReqSeq) return;
      renderSearchHits(initial, exact_phrase, query);
      if (bar) bar.textContent = "已显示初筛结果，正在本机精排…";
    });
    if (reqSeq !== state.searchReqSeq) return;

    if (bar && resp.timing_ms) {
      const tm = resp.timing_ms;
      const pills = [`<span class="timing-pill">找到 ${resp.count ?? resp.hits.length} 条相关内容</span>`];
      if (tm.leading_prompts) pills.push('<span class="timing-pill" title="仅调整开头重复题干的空白提纲。请查原文核实内容。">已将仅列问题的片段后移</span>');
      if (resp.drafts_excluded) pills.push('<span class="timing-pill">已排除旧稿及疑似稿件</span>');
      bar.title = `总耗时 ${formatDuration(tm.total_ms)} · 准备 ${formatDuration(tm.embed_ms)} · 检索 ${formatDuration(tm.recall_ms)} · 排序 ${formatDuration(tm.rerank_ms)}`;
      bar.classList.remove("hidden");
      bar.classList.add("is-done");
      bar.innerHTML = `
        <div class="search-progress-row">
          <span class="search-progress-stage">✓ 检索完成</span>
          <div class="search-progress-timing">${pills.join("")}</div>
        </div>
      `;
    }

    renderSearchHits(resp, exact_phrase, query);
  } catch (err) {
    if (reqSeq !== state.searchReqSeq || err?.name === "AbortError") return;
    if (bar) {
      bar.classList.remove("hidden", "is-done");
      bar.setAttribute("role", "alert");
      bar.textContent = ($("search-results").querySelector(".hit-card") ? "已保留初筛结果。" : "") + searchFailure(err);
    }
  } finally {
    unsub();
    if (reqSeq === state.searchReqSeq) {
      if (state.searchAbort === controller) state.searchAbort = null;
      btn.disabled = false;
      btn.textContent = "检索";
    }
  }
}

/* =========================================================================
   Transcript review
   ========================================================================= */
async function refreshCleaningView() {
  return window.ReviewUI?.refresh();
}

/* =========================================================================
   Modals (Create Sub-KB / Project / Mount / Target / Move / Add Gap)
   ========================================================================= */
let onModalClose = null;

function openModal(title, html, onReady, opts = {}) {
  if ($("notification-center")?.classList.contains("hidden") === false) showNotificationCenter(false);
  onModalClose = opts.onClose || null;
  $("modal-title").textContent = title;
  $("modal-body").innerHTML = html;
  const dialog = $("modal-backdrop")?.querySelector(".modal-dialog");
  if (dialog) {
    dialog.classList.toggle("modal-wide", Boolean(opts.wide));
  }
  $("modal-backdrop").classList.remove("hidden");
  if (onReady) onReady($("modal-body"));
}

function closeModal() {
  $("modal-backdrop").classList.add("hidden");
  const dialog = $("modal-backdrop")?.querySelector(".modal-dialog");
  if (dialog) {
    dialog.classList.remove("modal-wide");
  }
  const hadProgress = $("modal-body").querySelector("#modal-task-progress");
  $("modal-body").innerHTML = "";
  if (hadProgress) renderTaskDock();
  const restore = onModalClose;
  onModalClose = null;
  restore?.();
}

function confirmAction(title, message, label, initialValue = null) {
  // A separate native dialog keeps an underlying draft and selection intact.
  const dialog = document.createElement("dialog");
  dialog.className = "action-dialog";
  dialog.setAttribute("aria-label", title);
  dialog.innerHTML = `<form method="dialog" class="modal-form">
    <strong>${esc(title)}</strong>
    ${Array.isArray(message) ? `<dl class="confirm-fields">${message.filter(([, value]) => value)
      .map(([name, value]) => `<dt>${esc(name)}</dt><dd>${esc(value)}</dd>`).join("")}</dl>` :
      `<div>${esc(message)}</div>`}
    ${initialValue === null ? "" : `<label>新名称<input required value="${esc(initialValue)}" autofocus /></label>`}
    <div class="modal-footer"><button class="btn btn-secondary" formnovalidate value="cancel" ${initialValue === null ? "autofocus" : ""}>取消</button>
    <button class="btn btn-primary" value="ok">${esc(label)}</button></div></form>`;
  document.body.appendChild(dialog);
  return new Promise(resolve => {
    dialog.addEventListener("close", () => {
      const value = initialValue === null ? true : dialog.querySelector("input").value;
      dialog.remove();
      resolve(dialog.returnValue === "ok" ? value : null);
    }, {once:true});
    dialog.showModal();
  });
}

function openOxrConfirmModal(doc) {
  const defaultBatch = doc.oxr_batch_pages || 20;
  const endpoint = doc.oxr_base_url || "https://free-oxr.somark.cn";
  openModal(
    "SoMark OXR 按需深度解析（云端）",
    `
    <form class="modal-form" id="modal-oxr-form">
      <div class="readonly-banner" style="margin:0">
        <strong>${doc.kb === "primary" ? "这是一手资料。上传整份 PDF 前，请先核对外发权限。" : "云端识别需要上传整份 PDF。"}</strong>
        <div>将分批上传「${esc(doc.filename)}」的全部页面至 ${esc(endpoint)}。保留原件。未返回逐页内容时只标注页码范围。</div>
        ${doc.kb === "primary" ? `<div>未经授权的访谈、田野记录和内部档案请留在本机处理。</div>
        ${doc.vision_ocr_available ? '<button type="button" class="btn btn-sm btn-secondary" id="oxr-use-local">改用本地识别，不上传</button>' : ""}` : ""}
      </div>
      <div class="ocr-choice-tip">
        <div><strong>适用云端 OXR：</strong>竖排古籍、双栏地方志、复杂统计表等公开出版物；识别稿会自动覆盖旧的本地识别结果。</div>
        <div><strong>优先本地 OCR：</strong>普通现代单栏印刷件，以及未经授权外发的一手田野资料与内部档案。</div>
      </div>
      <label>
        <span>每批提交页数</span>
        <input name="batch_pages" type="number" min="1" max="50" value="${esc(defaultBatch)}" />
      </label>
      <label class="inline-check" style="flex-direction:row;align-items:center">
        <input type="checkbox" name="retry_unavailable" />
        <span>云端服务繁忙时，允许每批自动重试最多 2 次（再次上传可能产生费用）</span>
      </label>
      <label class="inline-check" style="flex-direction:row;align-items:center">
        <input type="checkbox" name="page_precision"/>
        <span>逐页精确引用（每页单独请求，可能增加耗时和费用）</span>
      </label>
      <label>
        <span>原书起始印刷页码（可选；若为分卷切分稿如原书 p.201–250，可填 201 便于引用溯源）</span>
        <input name="printed_page_start" type="number" min="1" value="${esc(doc.printed_start_hint || "")}" placeholder="留空则按 PDF 页码 p.1 起算" />
      </label>
      <label class="inline-check" style="flex-direction:row;align-items:center">
        <input type="checkbox" name="auto_sync" checked />
        <span>识别完成后自动同步，成功后可检索识别文字</span>
      </label>
      <div id="modal-task-progress" class="modal-progress-box hidden"></div>
      <div class="modal-footer">
        <button type="button" class="btn btn-ghost" id="btn-oxr-cancel" onclick="closeModal()">取消</button>
        <button type="submit" class="btn btn-amber" id="btn-oxr-submit">确认上传并识别</button>
      </div>
    </form>
    `,
    (root) => {
      const oxrForm = root.querySelector("#modal-oxr-form");
      root.querySelector("#oxr-use-local")?.addEventListener("click", () => openLocalOcrModal(doc));
      oxrForm.elements.page_precision.addEventListener("change", (e) => {
        oxrForm.elements.batch_pages.disabled = e.target.checked;
      });
      oxrForm.addEventListener("submit", async (e) => {
        e.preventDefault();
        const fd = new FormData(e.target);
        const submitBtn = root.querySelector("#btn-oxr-submit");
        if (submitBtn.disabled) return;
        const cancelBtn = root.querySelector("#btn-oxr-cancel");
        const taskId = genTaskId("oxr");
        submitBtn.disabled = true;
        submitBtn.textContent = "分批解析中，请稍候…";
        const unsub = attachModalTaskProgress(
          root,
          taskId,
          `OXR 云端解析：${doc.filename}`,
          cancelBtn,
          "正在初始化 OXR 分批提交队列…"
        );
        const printedRaw = String(fd.get("printed_page_start") || "").trim();
        try {
          const resp = await api("/api/file/oxr-parse", {
            method: "POST",
            headers: { "Content-Type": "application/json", "X-Task-Id": taskId },
            body: JSON.stringify({
              kb: doc.kb,
              project: doc.project,
              project_ref: doc.project_ref,
              rel_path: doc.relative_path,
              retry_unavailable: fd.has("retry_unavailable"),
              batch_pages: fd.has("page_precision") ? 1 : Number(fd.get("batch_pages") || defaultBatch),
              printed_page_start: printedRaw ? Number(printedRaw) : null,
              auto_sync: fd.get("auto_sync") === "on",
            }),
          });
          if (e.target.isConnected) closeModal();
          if (!showTaskIssues(resp)) toast(
            `云端识别完成，共 ${resp.total_pages} 页，${resp.char_count} 字。`,
            "success"
          );
          await refreshAfterChange();
          if (state.drawerDoc === doc) await openDocDrawer(doc.kb, doc.project, doc.relative_path, "ocr");
        } catch (err) {
          showTaskFailure(e.target, taskId, err, doc);
          if (e.target.isConnected) {
            submitBtn.disabled = false;
            submitBtn.textContent = "重试解析";
            if (cancelBtn) {
              cancelBtn.textContent = "关闭";
              cancelBtn.onclick = () => closeModal();
            }
          }
        } finally {
          unsub();
        }
      });
    }
  );
}

function openLocalOcrModal(doc) {
  const ocrEngine =
    String(doc.local_ocr_engine || "").trim() ||
    (getPlatformUi().os === "macos" ? "macOS Vision" : "本地离线 OCR");
  const modalTitle =
    ocrEngine === "本地离线 OCR"
      ? "本地离线 OCR"
      : `本地离线 OCR（${ocrEngine}）`;
  openModal(
    modalTitle,
    `
    <form class="modal-form" id="modal-local-ocr-form">
      <div class="readonly-banner" style="margin:0">
        使用本机 ${esc(ocrEngine)} 识别文字，<strong>不会上传这份 PDF</strong>。保留原始 PDF，完成后可在「识别全文」查看逐页文字。
      </div>
      <div class="ocr-choice-tip">
        <div><strong>适用本地 OCR：</strong>现代单栏印刷件，及未经授权外发的一手田野资料与内部档案（免费、不联网）。</div>
        <div><strong>复核提示：</strong>若含竖排、双栏地方志或复杂统计表，识别后请抽查「识别全文」；不满意可随时改用云端 OXR 覆盖。</div>
      </div>
      <label>
        <span>每批处理页数（默认 10 页，内存不足时可调低）</span>
        <input name="batch_pages" type="number" min="1" max="30" value="10" />
      </label>
      <label>
        <span>渲染清晰度 DPI（150–300，古籍/小字建议 220）</span>
        <input name="dpi" type="number" min="100" max="350" value="200" />
      </label>
      <label>
        <span>原书起始印刷页码（可选；如原书 p.201–250 可填 201）</span>
        <input name="printed_page_start" type="number" min="1" value="${esc(doc.printed_start_hint || "")}" placeholder="留空则按 PDF 页码 p.1 起算" />
      </label>
      <label class="inline-check" style="flex-direction:row;align-items:center">
        <input type="checkbox" name="auto_sync" checked />
        <span>识别完成后自动同步，成功后可检索识别文字</span>
      </label>
      <div id="modal-task-progress" class="modal-progress-box hidden"></div>
      <div class="modal-footer">
        <button type="button" class="btn btn-ghost" id="btn-local-ocr-cancel" onclick="closeModal()">取消</button>
        <button type="submit" class="btn btn-primary" id="btn-local-ocr-submit">开始离线识别</button>
      </div>
    </form>
    `,
    (root) => {
      root.querySelector("#modal-local-ocr-form").addEventListener("submit", async (e) => {
        e.preventDefault();
        const fd = new FormData(e.target);
        const submitBtn = root.querySelector("#btn-local-ocr-submit");
        if (submitBtn.disabled) return;
        const cancelBtn = root.querySelector("#btn-local-ocr-cancel");
        const taskId = genTaskId("ocr");
        submitBtn.disabled = true;
        submitBtn.textContent = "离线识别中，请稍候…";
        const unsub = attachModalTaskProgress(
          root,
          taskId,
          `离线 OCR：${doc.filename}`,
          cancelBtn,
          `正在准备 ${ocrEngine} 识别引擎…`
        );
        const printedRaw = String(fd.get("printed_page_start") || "").trim();
        try {
          const resp = await api("/api/file/local-ocr", {
            method: "POST",
            headers: { "Content-Type": "application/json", "X-Task-Id": taskId },
            body: JSON.stringify({
              kb: doc.kb,
              project: doc.project,
              project_ref: doc.project_ref,
              rel_path: doc.relative_path,
              batch_pages: Number(fd.get("batch_pages") || 10),
              dpi: Number(fd.get("dpi") || 200),
              printed_page_start: printedRaw ? Number(printedRaw) : null,
              auto_sync: fd.get("auto_sync") === "on",
            }),
          });
          if (e.target.isConnected) closeModal();
          if (!showTaskIssues(resp)) toast(
            `本地已识别 ${resp.recognized_pages}/${resp.total_pages} 页，共 ${resp.char_count} 字。`,
            "success"
          );
          await refreshAfterChange();
          if (state.drawerDoc === doc) await openDocDrawer(doc.kb, doc.project, doc.relative_path, "ocr");
        } catch (err) {
          showTaskFailure(e.target, taskId, err);
          if (e.target.isConnected) {
            submitBtn.disabled = false;
            submitBtn.textContent = "重试识别";
            if (cancelBtn) {
              cancelBtn.textContent = "关闭";
              cancelBtn.onclick = () => closeModal();
            }
          }
        } finally {
          unsub();
        }
      });
    }
  );
}

function openPdfSliceModal() {
  const { kb, project, sub_kb } = state.browserScope;
  const kbLabel = kb === "theory" ? "理论文献库" : kb === "primary" ? "一手资料库" : kb;
  const doAutoSync = $("chk-auto-sync") ? $("chk-auto-sync").checked : true;
  openModal(
    "切分长 PDF / 地方志章节导入",
    `
    <form class="modal-form" id="modal-slice-form">
      <div style="font-size:12.5px;color:var(--ink-secondary)">
        从整本大 PDF（如数百页地方志、专著）无损提取指定页码范围，保留重映射书签并直接导入当前子库：
        <code>${esc(kbLabel)}${project ? ` / ${esc(formatProjectName(project))}` : ""}${sub_kb && sub_kb !== "__root__" ? ` / ${esc(formatSubKbName(sub_kb))}` : ""}</code>
      </div>
      <label>
        <span>选择本地 PDF 文件</span>
        <input name="file" id="slice-file-input" type="file" accept=".pdf" />
      </label>
      <details class="drawer-ocr-fold" id="slice-advanced">
        <summary>大文件也可直接填写文件位置</summary>
        <label>PDF 的完整路径<input name="local_path" id="slice-local-path" placeholder="粘贴文件位置" /></label>
      </details>
      <div>
        <button type="button" class="btn btn-xs btn-secondary" id="btn-inspect-toc">读取目录书签与页数</button>
        <span id="slice-toc-status" role="status" style="margin-left:8px;font-size:12px;color:var(--ink-muted)"></span>
      </div>
      <div id="slice-toc-box" class="hidden" style="max-height:170px;overflow:auto;border:1px solid var(--border);border-radius:6px;padding:8px;font-size:12px;background:var(--bg-subtle)"></div>
      <div class="modal-grid-3">
        <label>
          <span>起始 PDF 页码</span>
          <input name="page_start" id="slice-page-start" type="number" min="1" required />
        </label>
        <label>
          <span>结束 PDF 页码</span>
          <input name="page_end" id="slice-page-end" type="number" min="1" required />
        </label>
        <label>
          <span>原书起始印刷页码(可选)</span>
          <input name="printed_page_start" id="slice-printed-start" type="number" min="1" placeholder="如 201" />
        </label>
      </div>
      <label>
        <span>导出文件名（自动补全 .pdf 后缀）</span>
        <input name="output_name" id="slice-output-name" placeholder="如：邓州市志_卷七_农业_p201-250.pdf" required />
      </label>
      <div id="modal-task-progress" class="modal-progress-box hidden"></div>
      <div class="modal-footer">
        <button type="button" class="btn btn-ghost" id="btn-slice-cancel" onclick="closeModal()">取消</button>
        <button type="submit" class="btn btn-primary" id="btn-slice-submit">${doAutoSync ? "切分导入并同步" : "切分并导入当前子库"}</button>
      </div>
    </form>
    `,
    (root) => {
      const pathInput = root.querySelector("#slice-local-path");
      const fileInput = root.querySelector("#slice-file-input");
      const inspect = root.querySelector("#btn-inspect-toc");
      const chaptersBox = root.querySelector("#slice-toc-box");
      let revision = 0;
      const autoFilled = new Map();
      function clearChapters() {
        revision++;
        if (chaptersBox) {
          chaptersBox.classList.add("hidden");
          chaptersBox.innerHTML = "";
        }
        for (const [field, value] of autoFilled) {
          if (field.value === value) field.value = "";
        }
        autoFilled.clear();
      }
      function sourceChanged(other) {
        other.value = "";
        clearChapters();
        root.querySelector("#slice-toc-status").textContent = "";
        inspect.disabled = false;
      }
      pathInput?.addEventListener("input", () => sourceChanged(fileInput));
      fileInput?.addEventListener("change", () => sourceChanged(pathInput));
      const buildSourcePayload = () => {
        const localPath = root.querySelector("#slice-local-path").value.trim();
        const fileEl = root.querySelector("#slice-file-input");
        const picked = fileEl.files && fileEl.files[0];
        if (picked) {
          const fd = new FormData();
          fd.append("file", picked);
          return { isMultipart: true, body: fd };
        }
        if (localPath) {
          return { isMultipart: false, localPath };
        }
        throw new StudioProblem("请先填写本地 PDF 路径或选择一个 PDF 文件。");
      };

      root.querySelector("#btn-inspect-toc").addEventListener("click", async (e) => {
        const inspectBtn = e.currentTarget;
        if (inspectBtn.disabled) return;
        clearChapters();
        const requestRevision = revision;
        const statusEl = root.querySelector("#slice-toc-status");
        const box = root.querySelector("#slice-toc-box");
        inspectBtn.disabled = true;
        try {
          const src = buildSourcePayload();
          statusEl.textContent = "正在读取目录…";
          const resp = src.isMultipart
            ? await api("/api/pdf/inspect-toc", { method: "POST", body: src.body })
            : await api("/api/pdf/inspect-toc", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ local_path: src.localPath }),
              });
          if (requestRevision !== revision || !inspectBtn.isConnected) return;
          statusEl.textContent = `共 ${resp.page_count} 页 · ${resp.toc_count} 条书签${resp.is_scanned_likely ? " · 疑似纯扫描件" : ""}`;
          const chapters = resp.suggested_chapters || [];
          box.classList.remove("hidden");
          box.innerHTML =
            `<div style="color:var(--warn);margin-bottom:6px">${esc(resp.bookmark_tip || "")}</div>` +
            (chapters.length
              ? chapters
                  .map(
                    (c, idx) =>
                      `<div style="padding:3px 0;border-bottom:1px dashed var(--border);display:flex;justify-content:space-between;align-items:center;gap:8px">` +
                      `<span><strong>${esc(c.title)}</strong>（PDF p.${c.page_start}-${c.page_end}，共 ${c.page_count} 页）</span>` +
                      `<button type="button" class="btn btn-xs btn-ghost slice-pick-ch" data-idx="${idx}">选用</button>` +
                      `</div>`
                  )
                  .join("")
              : `<div style="color:var(--ink-muted)">未检测到一级分卷书签，请手动填写起始与结束页码。</div>`);
          box.querySelectorAll(".slice-pick-ch").forEach((btn) => {
            btn.addEventListener("click", () => {
              if (requestRevision !== revision) return;
              const ch = chapters[Number(btn.dataset.idx)];
              if (!ch) return;
              root.querySelector("#slice-page-start").value = ch.page_start;
              root.querySelector("#slice-page-end").value = ch.page_end;
              const safeTitle = ch.title.replace(/[\s/\\:*?"<>|]+/g, "_").slice(0, 40);
              root.querySelector("#slice-output-name").value = `${resp.filename.replace(/\.pdf$/i, "")}_${safeTitle}_p${ch.page_start}-${ch.page_end}.pdf`;
              for (const id of ["slice-page-start", "slice-page-end", "slice-output-name"]) {
                const input = root.querySelector("#" + id);
                autoFilled.set(input, input.value);
              }
            });
          });
        } catch (err) {
          if (revision === requestRevision) statusEl.textContent = issueMessage(err);
        } finally {
          if (inspectBtn.isConnected && revision === requestRevision) inspectBtn.disabled = false;
        }
      });

      root.querySelector("#modal-slice-form").addEventListener("submit", async (e) => {
        e.preventDefault();
        const fd = new FormData(e.target);
        const submitBtn = root.querySelector("#btn-slice-submit");
        if (submitBtn.disabled) return;
        const cancelBtn = root.querySelector("#btn-slice-cancel");
        const taskId = genTaskId("slice");
        const outName = String(fd.get("output_name") || "切分 PDF");
        submitBtn.disabled = true;
        submitBtn.textContent = "切分导入中…";
        const unsub = attachModalTaskProgress(
          root,
          taskId,
          `PDF 章节切分：${outName}`,
          cancelBtn,
          "正在准备切分导入任务…"
        );
        try {
          const src = buildSourcePayload();
          const targetSub = sub_kb === "__root__" ? "" : sub_kb;
          const printedRaw = String(fd.get("printed_page_start") || "").trim();
          let resp;
          if (src.isMultipart) {
            src.body.append("kb", kb);
            src.body.append("project", project);
            src.body.append("sub_kb", targetSub);
            src.body.append("page_start", String(fd.get("page_start")));
            src.body.append("page_end", String(fd.get("page_end")));
            src.body.append("output_name", outName);
            if (printedRaw) src.body.append("printed_page_start", printedRaw);
            src.body.append("auto_sync", doAutoSync ? "true" : "false");
            resp = await xhrPostFormData("/api/pdf/slice-import", src.body, taskId, (evt) => {
              if (evt.lengthComputable && evt.total > 0) {
                const pct = Math.min(25, (evt.loaded / evt.total) * 25);
                setClientTaskState(taskId, {
                  kind: "pdf_slice",
                  title: `PDF 章节切分：${outName}`,
                  stage_label: "上传源 PDF 文件",
                  percent: Math.round(pct * 10) / 10,
                  detail: `已上传 ${formatBytes(evt.loaded)} / ${formatBytes(evt.total)}`,
                  steps: [
                    { id: "upload", label: "上传源 PDF", status: "active" },
                    { id: "slice", label: "提取页码与书签", status: "pending" },
                    ...(doAutoSync ? [{ id: "sync", label: "同步入库", status: "pending" }] : []),
                  ],
                });
              }
            });
          } else {
            resp = await api("/api/pdf/slice-import", {
              method: "POST",
              headers: { "Content-Type": "application/json", "X-Task-Id": taskId },
              body: JSON.stringify({
                local_path: src.localPath,
                kb,
                project,
                sub_kb: targetSub,
                page_start: Number(fd.get("page_start")),
                page_end: Number(fd.get("page_end")),
                output_name: outName,
                printed_page_start: printedRaw ? Number(printedRaw) : null,
                auto_sync: doAutoSync,
              }),
            });
          }
          if (e.target.isConnected) closeModal();
          if (!showTaskIssues(resp)) toast(
            `切分导入成功：${resp.saved}（${resp.page_count} 页，${(resp.size_bytes / 1024 / 1024).toFixed(2)} MB）`,
            "success"
          );
          await refreshAfterChange();
        } catch (err) {
          showTaskFailure(e.target, taskId, err);
          if (e.target.isConnected) {
            submitBtn.disabled = false;
            submitBtn.textContent = "切分并导入当前子库";
            if (cancelBtn) {
              cancelBtn.textContent = "关闭";
              cancelBtn.onclick = () => closeModal();
            }
          }
        } finally {
          unsub();
        }
      });
    }
  );
}

function _normalizeUploadRelKey(raw) {
  let s = String(raw || "").trim().replace(/\\/g, "/");
  while (s.startsWith("./")) s = s.slice(2);
  s = s.replace(/^\/+/, "");
  return s.normalize("NFC");
}

function _readEntryFile(entry) {
  return new Promise((resolve, reject) => entry.file(resolve, reject));
}

function _readAllDirEntries(dirReader) {
  return new Promise((resolve, reject) => {
    const out = [];
    const pump = () => {
      dirReader.readEntries(
        (batch) => {
          if (!batch || !batch.length) {
            resolve(out);
            return;
          }
          out.push(...batch);
          pump();
        },
        reject
      );
    };
    pump();
  });
}

async function extractDroppedFiles(dataTransfer) {
  if (!dataTransfer) return [];
  const items = Array.from(dataTransfer.items || []);
  const entries = items
    .map((it) => (typeof it.webkitGetAsEntry === "function" ? it.webkitGetAsEntry() : null))
    .filter(Boolean);

  if (!entries.length) {
    return Array.from(dataTransfer.files || []);
  }

  const collected = [];
  const walkEntry = async (entry, prefix) => {
    if (entry.isFile) {
      const f = await _readEntryFile(entry);
      const rel = prefix ? `${prefix}/${entry.name}` : entry.name;
      try {
        Object.defineProperty(f, "_relPath", { value: rel, configurable: true });
      } catch {
        f._relPath = rel;
      }
      collected.push(f);
    } else if (entry.isDirectory) {
      const subPrefix = prefix ? `${prefix}/${entry.name}` : entry.name;
      const children = await _readAllDirEntries(entry.createReader());
      for (const child of children) {
        await walkEntry(child, subPrefix);
      }
    }
  };

  for (const ent of entries) {
    await walkEntry(ent, "");
  }
  return collected;
}

function buildRisFolderBundle(fileList) {
  const files = Array.from(fileList || []);
  if (!files.length) return null;

  const entries = files
    .map((f) => ({
      file: f,
      rel: _normalizeUploadRelKey(f._relPath || f.webkitRelativePath || f.name),
    }))
    .filter((x) => {
      const base = x.rel.split("/").pop() || "";
      return base && !base.startsWith(".");
    });

  const risCandidates = entries
    .filter((x) => /\.(ris)$/i.test(x.rel))
    .sort((a, b) => a.rel.split("/").length - b.rel.split("/").length);
  if (!risCandidates.length) return null;

  const chosenRis = risCandidates[0];
  const lastSlash = chosenRis.rel.lastIndexOf("/");
  const risPrefix = lastSlash >= 0 ? chosenRis.rel.slice(0, lastSlash + 1) : "";
  const folderName =
    (lastSlash >= 0 ? chosenRis.rel.slice(0, lastSlash).split("/").pop() : "") ||
    chosenRis.file.name.replace(/\.ris$/i, "");

  const supportedExts = /\.(pdf|docx|md|markdown|txt)$/i;
  const fileByRelPath = new Map();
  const fileByBaseName = new Map();
  const availableRelPaths = [];

  for (const item of entries) {
    if (item.file === chosenRis.file) continue;
    if (!supportedExts.test(item.rel)) continue;
    const relToRis =
      risPrefix && item.rel.startsWith(risPrefix) ? item.rel.slice(risPrefix.length) : item.rel;
    const normRel = _normalizeUploadRelKey(relToRis);
    if (!normRel) continue;
    fileByRelPath.set(normRel, item.file);
    availableRelPaths.push(normRel);

    const base = _normalizeUploadRelKey(normRel.split("/").pop() || "");
    if (fileByBaseName.has(base)) {
      fileByBaseName.set(base, null);
    } else {
      fileByBaseName.set(base, item.file);
    }
  }

  return {
    type: "folder",
    folderName,
    risFile: chosenRis.file,
    fileByRelPath,
    fileByBaseName,
    availableRelPaths,
  };
}

function openRisImportModal(preloaded = null) {
  const { kb, project, sub_kb } = state.browserScope;
  const targetSub = sub_kb === "__root__" ? "" : sub_kb;
  const defaultAutoSync = $("chk-auto-sync") ? $("chk-auto-sync").checked : true;
  const scopeLabel =
    `${kb === "theory" ? "理论文献库" : formatProjectName(project)}` +
    (targetSub ? ` / ${formatSubKbName(targetSub)}` : "");

  openModal(
    "Zotero / RIS 文献导入",
    `
    <form class="modal-form" id="modal-ris-form">
      <div style="font-size:12.5px;color:var(--ink-secondary)">
        请选择含 RIS 题录和 PDF 附件的导出文件夹。请先核对同名附件和题录，再导入选中的文献。
        <div style="margin-top:4px">目标位置：<code>${esc(scopeLabel)}</code></div>
      </div>
      <div id="ris-picker-zone" class="ris-picker-zone">
        <input id="ris-dir-input" type="file" webkitdirectory directory multiple hidden />
        <input id="ris-file-input" type="file" accept=".ris,.txt" hidden />
        <div class="ris-picker-actions">
          <button type="button" class="import-tile-btn ris" id="btn-ris-pick-dir">
            <span>📁 选择 Zotero 导出文件夹（含 PDF）</span>
          </button>
          <button type="button" class="import-tile-btn" id="btn-ris-pick-file">
            <span>📄 仅选单个 .ris 文件</span>
          </button>
        </div>
        <div class="ris-picker-hint">也可直接将整个 Zotero 导出文件夹拖到此弹窗中</div>
        <div id="ris-preloaded-name" class="hidden" style="margin-top:6px;font-size:12.5px;color:var(--theory);font-weight:600"></div>
      </div>
      <details class="drawer-ocr-fold">
        <summary>高级：或粘贴本地 .ris 绝对路径</summary>
        <div style="display:flex;gap:6px;margin-top:8px">
          <input id="ris-local-path" style="flex:1" placeholder="输入本地 RIS 文件的完整路径" />
          <button type="button" class="btn btn-secondary btn-xs" id="btn-ris-preview-path">解析预览</button>
        </div>
      </details>
      <div id="ris-base-dir-wrap" class="hidden" style="padding:8px 10px;border:1px solid var(--border);border-radius:6px;background:var(--warn-soft)">
        <div style="font-size:12px;color:#92400e;margin-bottom:6px">
          当前只选了题录。点「选择文件夹…」指定附件所在位置，或粘贴路径后点「重新定位附件」。
        </div>
        <div style="display:flex;gap:6px">
          <input id="ris-base-dir" style="flex:1" placeholder="输入 Zotero 导出文件夹的完整路径" />
          <button type="button" class="btn btn-secondary btn-xs" id="btn-ris-choose-dir">选择文件夹…</button>
          <button type="button" class="btn btn-secondary btn-xs" id="btn-ris-relocate">重新定位附件</button>
        </div>
      </div>
      <div id="ris-preview-area" class="hidden" style="display:flex;flex-direction:column;gap:8px">
        <div class="ris-summary-bar">
          <span id="ris-summary-text" role="status"></span>
          <label class="inline-check" style="flex-direction:row;align-items:center">
            <input type="checkbox" id="ris-select-all" checked />
            <span>全选</span>
          </label>
        </div>
        <div id="ris-preview-list" class="ris-preview-list"></div>
      </div>
      <div style="display:flex;flex-direction:column;gap:6px;margin-top:2px">
        <label class="inline-check" style="flex-direction:row;align-items:center">
          <input type="checkbox" id="ris-create-cards" checked />
          <span>无本地附件的条目生成题录摘要卡 (.md) 便于检索</span>
        </label>
        <div id="ris-batch-hint" class="hidden" style="font-size:12px;color:#92400e;background:var(--warn-soft);padding:6px 9px;border-radius:6px"></div>
      </div>
      <div id="modal-task-progress" class="modal-progress-box hidden"></div>
      <div class="modal-footer">
        <button type="button" class="btn btn-ghost" id="btn-ris-cancel" onclick="closeModal()">取消</button>
        <button type="submit" class="btn btn-primary" id="btn-ris-submit" disabled>${defaultAutoSync ? "导入并同步选中条目" : "导入选中条目"}</button>
      </div>
    </form>
    `,
    (root) => {
      const pickerZone = root.querySelector("#ris-picker-zone");
      const dirEl = root.querySelector("#ris-dir-input");
      const fileEl = root.querySelector("#ris-file-input");
      const preloadedEl = root.querySelector("#ris-preloaded-name");
      const localPathEl = root.querySelector("#ris-local-path");
      const baseDirWrap = root.querySelector("#ris-base-dir-wrap");
      const baseDirEl = root.querySelector("#ris-base-dir");
      const previewArea = root.querySelector("#ris-preview-area");
      const summaryTextEl = root.querySelector("#ris-summary-text");
      const listEl = root.querySelector("#ris-preview-list");
      const selectAllEl = root.querySelector("#ris-select-all");
      const createCardsEl = root.querySelector("#ris-create-cards");
      const batchHintEl = root.querySelector("#ris-batch-hint");
      const submitBtn = root.querySelector("#btn-ris-submit");
      const getAutoSync = () => ($("chk-auto-sync") ? $("chk-auto-sync").checked : defaultAutoSync);

      let activeSource = null;
      if (preloaded) {
        if (preloaded.type === "folder") {
          activeSource = preloaded;
        } else {
          activeSource = { type: "file", file: preloaded };
        }
      }
      let previewData = null;

      const updatePreloadedBanner = () => {
        if (!activeSource) {
          preloadedEl.classList.add("hidden");
          return;
        }
        if (activeSource.type === "folder") {
          preloadedEl.textContent = `已载入 Zotero 文件夹「${activeSource.folderName}」：索引 ${activeSource.risFile.name} · 本地可匹配附件 ${activeSource.availableRelPaths.length} 份`;
          preloadedEl.classList.remove("hidden");
        } else if (activeSource.type === "file") {
          preloadedEl.textContent = `已载入文件：${activeSource.file.name}`;
          preloadedEl.classList.remove("hidden");
        } else {
          preloadedEl.classList.add("hidden");
        }
      };
      updatePreloadedBanner();

      const updateBatchHint = (checkedCount) => {
        if (checkedCount > 15 && getAutoSync()) {
          batchHintEl.textContent = `提示：已选 ${checkedCount} 篇文献，同步需要一些时间。若想先保存文件、稍后再同步，可关闭弹窗并在导入栏取消勾选「自动同步」。`;
          batchHintEl.classList.remove("hidden");
        } else {
          batchHintEl.classList.add("hidden");
        }
      };

      const updateSubmitLabel = () => {
        const willSync = getAutoSync();
        if (!previewData) {
          submitBtn.disabled = true;
          submitBtn.textContent = willSync ? "导入并同步选中条目" : "导入选中条目";
          updateBatchHint(0);
          return;
        }
        const checkedCount = listEl.querySelectorAll(".ris-item-check:checked").length;
        submitBtn.disabled = checkedCount === 0;
        submitBtn.textContent = checkedCount > 0
          ? (willSync ? `导入并同步 (${checkedCount} 条)` : `导入选中 (${checkedCount} 条)`)
          : "请至少选 1 条";
        updateBatchHint(checkedCount);
      };

      const renderPreview = (resp) => {
        previewData = resp;
        previewArea.classList.remove("hidden");
        summaryTextEl.textContent =
          `共 ${resp.total_count} 条 · 本地附件就绪 ${resp.with_attachment_count}` +
          (resp.missing_attachment_count ? ` · 未找到附件 ${resp.missing_attachment_count}` : "") +
          (resp.no_attachment_count ? ` · 仅题录 ${resp.no_attachment_count}` : "");

        const needBaseDirHint = Boolean(
          activeSource?.type !== "folder" &&
            resp.has_relative_attachments &&
            resp.missing_attachment_count > 0
        );
        baseDirWrap.classList.toggle("hidden", !needBaseDirHint);

        listEl.innerHTML = (resp.records || [])
          .map((rec) => {
            const metaParts = [rec.author_display, rec.year, rec.publication].filter(Boolean);
            let pillClass = "card";
            let pillText = "生成摘要卡";
            let pillTitle = "无本地 PDF 附件，将生成题录摘要卡";
            if (rec.attachment_status === "found") {
              pillClass = "found";
              pillText = "PDF 就绪";
              pillTitle = rec.attachment_path || rec.matched_upload_key || rec.attachment_name;
            } else if (rec.attachment_status === "missing") {
              pillClass = "missing";
              pillText = "附件未找到";
              pillTitle = (rec.unresolved_paths || []).join("; ");
            }
            return `
              <label class="ris-item-row">
                <input type="checkbox" class="ris-item-check" value="${esc(rec.index)}" checked />
                <div class="ris-item-body">
                  <div class="ris-item-title">${esc(rec.title)}</div>
                  <div class="ris-item-meta">${esc(metaParts.join(" · ") || "无作者/出处信息")}${rec.attachment_name ? ` · 📎 ${esc(rec.attachment_name)}` : ""}</div>
                </div>
                <span class="ris-status-pill ${esc(pillClass)}" title="${esc(pillTitle)}">${esc(pillText)}</span>
              </label>
            `;
          })
          .join("");

        selectAllEl.checked = true;
        listEl.querySelectorAll(".ris-item-check").forEach((chk) => {
          chk.addEventListener("change", () => {
            const all = listEl.querySelectorAll(".ris-item-check:not(:disabled)");
            const checked = listEl.querySelectorAll(".ris-item-check:checked");
            selectAllEl.checked = all.length > 0 && checked.length === all.length;
            updateSubmitLabel();
          });
        });
        updateSubmitLabel();
      };

      let previewRevision = 0;
      let previousIncomplete = null;
      function resetPreview(message = "") {
        previewRevision++;
        previewData = null;
        activeSource = null;
        listEl.innerHTML = "";
        summaryTextEl.textContent = message;
        previewArea.classList.toggle("hidden", !message);
        baseDirWrap.classList.add("hidden");
        preloadedEl.classList.add("hidden");
        submitBtn.disabled = true;
        updateSubmitLabel();
      }
      localPathEl.addEventListener("input", () => resetPreview());
      const runPreview = async () => {
        const revision = ++previewRevision;
        previousIncomplete = null;
        if (activeSource && activeSource.type !== "path") {
          localPathEl.value = "";
          const advanced = localPathEl.closest("details");
          if (advanced) advanced.open = false;
        }
        if (!activeSource) {
          const lp = localPathEl.value.trim();
          if (lp) activeSource = { type: "path", localPath: lp };
        }
        if (!activeSource) return;

        const baseDirVal = baseDirEl.value.trim();
        summaryTextEl.textContent = "正在解析 RIS 文件…";
        previewArea.classList.remove("hidden");
        listEl.innerHTML = "";
        submitBtn.disabled = true;

        try {
          let resp;
          if (activeSource.type === "folder") {
            const fd = new FormData();
            fd.append("file", activeSource.risFile);
            fd.append("available_rel_paths", JSON.stringify(activeSource.availableRelPaths));
            resp = await api("/api/ris/preview", { method: "POST", body: fd });
          } else if (activeSource.type === "file") {
            const fd = new FormData();
            fd.append("file", activeSource.file);
            if (baseDirVal) fd.append("base_dir", baseDirVal);
            resp = await api("/api/ris/preview", { method: "POST", body: fd });
          } else {
            resp = await api("/api/ris/preview", {
              method: "POST",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({
                local_path: activeSource.localPath,
                base_dir: baseDirVal,
              }),
            });
          }
          if (revision === previewRevision) renderPreview(resp);
        } catch (err) {
          if (revision !== previewRevision) return;
          previewData = null;
          summaryTextEl.textContent = issueMessage(err);
          updateSubmitLabel();
        }
      };

      root.querySelector("#btn-ris-pick-dir")?.addEventListener("click", () => dirEl.click());
      root.querySelector("#btn-ris-pick-file")?.addEventListener("click", () => fileEl.click());

      dirEl.addEventListener("change", () => {
        const bundle = buildRisFolderBundle(dirEl.files);
        dirEl.value = "";
        if (!bundle) {
          resetPreview("没有找到题录文件。请重新选择包含 .ris 文件的 Zotero 导出文件夹。");
          return;
        }
        activeSource = bundle;
        updatePreloadedBanner();
        runPreview();
      });

      fileEl.addEventListener("change", () => {
        const picked = fileEl.files && fileEl.files[0];
        fileEl.value = "";
        if (!picked) return;
        activeSource = { type: "file", file: picked };
        updatePreloadedBanner();
        runPreview();
      });

      pickerZone.addEventListener("dragover", (e) => {
        e.preventDefault();
        pickerZone.classList.add("dragover");
      });
      pickerZone.addEventListener("dragleave", () => pickerZone.classList.remove("dragover"));
      pickerZone.addEventListener("drop", async (e) => {
        e.preventDefault();
        pickerZone.classList.remove("dragover");
        try {
          const dropped = await extractDroppedFiles(e.dataTransfer);
          const bundle = buildRisFolderBundle(dropped);
          if (bundle && bundle.availableRelPaths.length > 0) {
            activeSource = bundle;
          } else {
            const ris = dropped.find((f) => /\.(ris|txt)$/i.test(f.name));
            if (!ris) {
              resetPreview("请拖入 .ris 题录文件或完整的 Zotero 导出文件夹。");
              return;
            }
            activeSource = { type: "file", file: ris };
          }
          updatePreloadedBanner();
          runPreview();
        } catch (err) {
          resetPreview("无法读取拖入的文件夹。请点「选择 Zotero 导出文件夹」重新选择。");
        }
      });

      root.querySelector("#btn-ris-preview-path").addEventListener("click", () => {
        const lp = localPathEl.value.trim();
        if (!lp) {
          resetPreview("请先选择 .ris 文件或填写文件位置。");
          return;
        }
        activeSource = { type: "path", localPath: lp };
        updatePreloadedBanner();
        runPreview();
      });

      root.querySelector("#btn-ris-choose-dir").addEventListener("click", async e => {
        const button = e.currentTarget;
        button.disabled = true;
        try {
          const response = await api("/api/system/pick-directory", {
            method: "POST", headers: {"Content-Type": "application/json"},
            body: JSON.stringify({prompt:"选择 Zotero 导出文件夹", initial_dir:baseDirEl.value.trim()}),
          });
          if (!response.cancelled && response.directory && button.isConnected) {
            baseDirEl.value = response.directory;
            await runPreview();
          }
        } catch (err) {
          summaryTextEl.textContent = issueMessage(err);
        } finally {
          button.disabled = false;
        }
      });
      root.querySelector("#btn-ris-relocate").addEventListener("click", () => runPreview());

      selectAllEl.addEventListener("change", () => {
        const checked = selectAllEl.checked;
        listEl.querySelectorAll(".ris-item-check").forEach((c) => {
          if (!c.disabled) c.checked = checked;
        });
        updateSubmitLabel();
      });

      root.querySelector("#modal-ris-form").addEventListener("submit", async (e) => {
        e.preventDefault();
        if (!activeSource || submitBtn.disabled) return;
        const selected = Array.from(listEl.querySelectorAll(".ris-item-check:checked")).map((c) =>
          Number(c.value)
        );
        if (!selected.length) return;

        const submittedRevision = previewRevision;
        const doAutoSync = getAutoSync();
        const createCards = createCardsEl.checked;
        const baseDirVal = baseDirEl.value.trim();
        const cancelBtn = root.querySelector("#btn-ris-cancel");
        const taskId = genTaskId("ris");

        submitBtn.disabled = true;
        submitBtn.textContent = doAutoSync ? "导入并同步中…" : "正在导入…";
        const unsub = attachModalTaskProgress(
          root,
          taskId,
          `Zotero/RIS 批量导入（${selected.length} 条）`,
          cancelBtn,
          "正在解析 RIS 题录条目与本地附件…"
        );

        try {
          let resp;
          if (activeSource.type === "folder" || activeSource.type === "file") {
            const fd = new FormData();
            fd.append(
              "file",
              activeSource.type === "folder" ? activeSource.risFile : activeSource.file
            );
            if (baseDirVal) fd.append("base_dir", baseDirVal);
            fd.append("kb", kb);
            fd.append("project", project);
            fd.append("sub_kb", targetSub);
            fd.append("selected_indices", JSON.stringify(selected));
            fd.append("create_md_cards", createCards ? "true" : "false");
            fd.append("auto_sync", doAutoSync ? "true" : "false");

            if (activeSource.type === "folder" && previewData?.records) {
              const selectedSet = new Set(selected);
              const seenKeys = new Set();
              for (const rec of previewData.records) {
                if (!selectedSet.has(rec.index) || !rec.matched_upload_key) continue;
                const key = _normalizeUploadRelKey(rec.matched_upload_key);
                if (seenKeys.has(key)) continue;
                let fileObj = activeSource.fileByRelPath.get(key);
                if (!fileObj) {
                  const base = _normalizeUploadRelKey(key.split("/").pop() || "");
                  fileObj = activeSource.fileByBaseName.get(base) || null;
                }
                if (fileObj) {
                  seenKeys.add(key);
                  fd.append("attachment_files", fileObj);
                  fd.append("attachment_keys", key);
                }
              }
            }

            resp = await xhrPostFormData("/api/ris/import", fd, taskId, (evt) => {
              if (!evt.lengthComputable || !evt.total) return;
              const pct = Math.min(8, Math.round((evt.loaded / evt.total) * 8));
              const mb = (n) => (n / 1024 / 1024).toFixed(1);
              setClientTaskState(taskId, {
                kind: "ris_import",
                title: `Zotero/RIS 批量导入（${selected.length} 条）`,
                status: "running",
                stage: "upload",
                stage_label: "传输本地附件到知识库…",
                percent: pct,
                detail: `已传输 ${mb(evt.loaded)} / ${mb(evt.total)} MB`,
                show_in_dock: false,
              });
            });
          } else {
            resp = await api("/api/ris/import", {
              method: "POST",
              headers: { "Content-Type": "application/json", "X-Task-Id": taskId },
              body: JSON.stringify({
                local_path: activeSource.localPath,
                base_dir: baseDirVal,
                kb,
                project,
                sub_kb: targetSub,
                selected_indices: selected,
                create_md_cards: createCards,
                auto_sync: doAutoSync,
              }),
            });
          }

          const parts = [];
          if (resp.imported_attachments?.length) {
            parts.push(`拷贝本地 PDF/原文 ${resp.imported_attachments.length} 份`);
          }
          if (resp.imported_cards?.length) {
            parts.push(`生成摘要卡 ${resp.imported_cards.length} 份`);
          }
          if (resp.skipped_duplicates?.length) {
            parts.push(`跳过重复 ${resp.skipped_duplicates.length} 份`);
          }
          if (resp.skipped_no_file?.length) {
            parts.push(`跳过无附件 ${resp.skipped_no_file.length} 条`);
          }
          invalidateFrontendSearchCache();
          if (submittedRevision !== previewRevision) {
            showTaskIssues(resp);
            await refreshAfterChange();
            return;
          }
          if (previousIncomplete && previousIncomplete.indices.every(index => selected.includes(index))) {
            state.tasks.dismissed.add(previousIncomplete.id);
            previousIncomplete = null;
          }
          if (e.target.isConnected && resp.errors?.length) {
            if (resp.feedback.issues.every(item => item.kind === "import")) {
              previousIncomplete = {id: taskId, indices: resp.errors.map(item => item.index)};
            }
            const failed = new Map(resp.errors.map(item => [item.index, item.reason]));
            listEl.querySelectorAll(".ris-item-check").forEach(check => {
              const idx = Number(check.value);
              if (!selected.includes(idx)) return;
              const reason = failed.get(idx);
              check.checked = Boolean(reason);
              check.disabled = !reason;
              const label = check.closest("label");
              label.querySelector(".ris-status-pill").textContent = reason ? "未完成" :
                resp.skipped_indices?.includes(idx) ? "已跳过" : "已处理";
              label.querySelector(".ris-reason")?.remove();
              if (reason) {
                const message = document.createElement("div");
                message.className = "ris-reason";
                message.textContent = reason;
                label.querySelector(".ris-item-body").appendChild(message);
              }
            });
            selectAllEl.checked = false;
            const progress = e.target.querySelector("#modal-task-progress");
            progress.setAttribute("role", "alert");
            progress.textContent = resp.feedback.message + "。已选中未完成项，请检查后重试。";
            updateSubmitLabel();
            submitBtn.textContent = "重试未完成的条目";
            cancelBtn.textContent = "关闭";
            cancelBtn.onclick = () => closeModal();
            await refreshAfterChange();
            return;
          }
          if (e.target.isConnected) closeModal();
          if (!showTaskIssues(resp) && !resp.saved?.length) {
            toast(parts.join("，") || "未新增资料。请核对选中的条目。");
          }
          await refreshAfterChange();
        } catch (err) {
          showTaskFailure(e.target, taskId, err);
          if (e.target.isConnected) {
            updateSubmitLabel();
            if (cancelBtn) {
              cancelBtn.textContent = "关闭";
              cancelBtn.onclick = () => closeModal();
            }
          }
        } finally {
          clearClientTaskState(taskId);
          unsub();
        }
      });

      if (activeSource) {
        runPreview();
      }
    }
  );
}

function openCreateSubKbModal(kb, project = "") {
  const scopedProject =
    kb === "primary"
      ? project ||
        (state.activeView === "browser" && state.browserScope.kb === "primary"
          ? state.browserScope.project
          : "") ||
        state.selectedProject
      : "";
  const projObj = kb === "primary" ? getPrimaryProjectObj(scopedProject) : null;
  if (kb === "primary" && (!projObj || projObj.read_only))
    return toast("请先选择可写的一手资料项目。","error");
  const targetProject = kb === "primary" ? projObj?.project || scopedProject : "";
  const subs =
    kb === "theory"
      ? state.overview?.theory?.sub_kbs || []
      : projObj?.sub_kbs || [];
  const topSubs = subs.filter((s) => s.depth === 1);

  openModal(
    kb === "theory"
      ? "新建理论子知识库"
      : `在「${formatProjectName(targetProject)}」下新建一手子库`,
    `
    <form class="modal-form" id="modal-subkb-form">
      ${projObj ? (projObj.output_sub_kb
        ? `<small>项目成果可直接存入「${esc(projObj.output_sub_kb)}」，无需另建。</small>`
        : '<div><button type="button" class="btn btn-secondary btn-sm" data-fill-output>填入「阶段学术成果」</button> <small>用于论文与报告，核引仍需回到原始资料。</small></div>') : ""}
      <label>
        <span>所属父级（可选，留空为一级子库，选择则建为二级子库）</span>
        <select name="parent">
          <option value="">（作为一级子库）</option>
          ${topSubs.map((s) => `<option value="${esc(s.sub_kb)}">${esc(formatSubKbName(s.sub_kb))}</option>`).join("")}
        </select>
      </label>
      <label>
        <span>子知识库名称</span>
        <input name="name" placeholder="${kb === "theory" ? "如：05_制度变迁理论" : "如：05_统计与问卷数据"}" required />
      </label>
      <label>
        <span>子库用途说明（可选）</span>
        <input name="description" placeholder="说明该子库打算收集哪类文献或一手资料" />
      </label>
      <div class="modal-footer">
        <button type="button" class="btn btn-ghost" onclick="closeModal()">取消</button>
        <button type="submit" class="btn btn-primary" id="btn-create-subkb-submit">创建子库</button>
      </div>
    </form>
    `,
    (root) => {
      root.querySelector("[data-fill-output]")?.addEventListener("click", () => {
        const fields = root.querySelector("#modal-subkb-form").elements;
        fields.parent.value = "";
        fields.namedItem("name").value = "05_阶段学术成果";
        if (!fields.description.value) fields.description.value = "本项目的论文、案例分析和研究报告。核对引语请回到原始出处。";
        fields.namedItem("name").focus();
      });
      root.querySelector("#modal-subkb-form").addEventListener("submit", async (e) => {
        e.preventDefault();
        const submitBtn = root.querySelector("#btn-create-subkb-submit");
        if (submitBtn?.disabled) return;
        const fd = new FormData(e.target);
        const parent = String(fd.get("parent") || "").trim();
        const name = String(fd.get("name") || "").trim();
        const fullSub = parent ? `${parent}/${name}` : name;
        if (submitBtn) {
          submitBtn.disabled = true;
          submitBtn.textContent = "创建中…";
        }
        try {
          const created = await api("/api/subkb/create", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              kb,
              project: targetProject,
              project_ref: projObj?.project_ref,
              sub_kb: fullSub,
              description: String(fd.get("description") || ""),
            }),
          });
          invalidateFrontendSearchCache();
          closeModal();
          const destination = created.sub_kb || fullSub;
          toast((created.reused ? "已打开现有子库：" : "已创建子库：") + destination, "success");
          if (!await refreshAfterChange()) return;
          await openBrowserScope(kb, targetProject, destination);
        } catch (err) {
          fieldIssue(e.target, err);
          if (submitBtn && submitBtn.isConnected) {
            submitBtn.disabled = false;
            submitBtn.textContent = "创建子库";
          }
        }
      });
    }
  );
}

function openCreateProjectModal() {
  openModal(
    "新建一手资料项目",
    `
    <form class="modal-form" id="modal-proj-form">
      <label>
        <span>项目名称（中英文、数字、下划线或短横线）</span>
        <input name="project" placeholder="如：开弦弓村_2026 或 rural_governance" required />
      </label>
      <label class="inline-check" style="flex-direction:row;align-items:center">
        <input type="checkbox" name="apply_template" checked />
        <span>创建 5 个子库（访谈转录、田野笔记、政策与档案、反例与冲突材料、阶段学术成果）</span>
      </label>
      <div class="modal-footer">
        <button type="button" class="btn btn-ghost" onclick="closeModal()">取消</button>
        <button type="submit" class="btn btn-primary" id="btn-create-project-submit">创建项目</button>
      </div>
    </form>
    `,
    (root) => {
      root.querySelector("#modal-proj-form").addEventListener("submit", async (e) => {
        e.preventDefault();
        const submitBtn = root.querySelector("#btn-create-project-submit");
        if (submitBtn?.disabled) return;
        const fd = new FormData(e.target);
        const project = String(fd.get("project") || "").trim();
        const apply_template = fd.get("apply_template") === "on";
        if (submitBtn) {
          submitBtn.disabled = true;
          submitBtn.textContent = "创建中…";
        }
        try {
          await api("/api/project/create", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ project, apply_template }),
          });
          state.selectedProject = project;
          invalidateFrontendSearchCache();
          closeModal();
          toast(`已创建一手项目：${project}`, "success");
          if (!await refreshAfterChange()) return;
          await openBrowserScope("primary", project, "");
        } catch (err) {
          fieldIssue(e.target, err);
          if (submitBtn && submitBtn.isConnected) {
            submitBtn.disabled = false;
            submitBtn.textContent = "创建项目";
          }
        }
      });
    }
  );
}

function openMountProjectModal() {
  openModal(
    "只读挂载外部论文工作区目录",
    `
    <form class="modal-form" id="modal-mount-form">
      <p style="margin:0;font-size:12.5px;color:var(--ink-secondary)">将已有文件夹作为只读项目，原件保留在原处。请使用不同的项目名，并选择与资料库和已有挂载互不包含的独立文件夹。</p>
      <label>
        <span>本地文件夹</span>
        <div class="input-with-action">
          <input name="directory" placeholder="点击右侧选择文件夹，或粘贴本地文件夹路径…" required />
          <button type="button" class="btn btn-secondary" id="btn-pick-mount-dir">选择文件夹…</button>
        </div>
      </label>
      <label>
        <span>项目分区名</span>
        <input name="project" placeholder="如：village_fieldwork" required />
      </label>
      <div class="modal-footer">
        <button type="button" class="btn btn-ghost" onclick="closeModal()">取消</button>
        <button type="submit" class="btn btn-primary" id="btn-mount-project-submit">确认挂载</button>
      </div>
    </form>
    `,
    (root) => {
      const form = root.querySelector("#modal-mount-form");
      const dirInput = form.querySelector('input[name="directory"]');
      const projInput = form.querySelector('input[name="project"]');
      const pickBtn = form.querySelector("#btn-pick-mount-dir");

      pickBtn.addEventListener("click", async () => {
        if (pickBtn.disabled) return;
        pickBtn.disabled = true;
        pickBtn.textContent = "正在选择…";
        try {
          const resp = await api("/api/system/pick-directory", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              prompt: "选择要只读挂载的本地文件夹",
              initial_dir: dirInput.value.trim(),
            }),
          });
          if (!resp.cancelled && resp.directory) {
            dirInput.value = resp.directory;
            if (!projInput.value.trim() && resp.suggested_project) {
              projInput.value = resp.suggested_project;
            }
          }
        } catch (err) {
          fieldIssue(form, err);
        } finally {
          if (pickBtn.isConnected) {
            pickBtn.disabled = false;
            pickBtn.textContent = "选择文件夹…";
          }
        }
      });

      form.addEventListener("submit", async (e) => {
        e.preventDefault();
        const submitBtn = form.querySelector("#btn-mount-project-submit");
        if (submitBtn?.disabled) return;
        const fd = new FormData(e.target);
        const project = String(fd.get("project") || "").trim();
        const directory = String(fd.get("directory") || "").trim();
        if (submitBtn) {
          submitBtn.disabled = true;
          submitBtn.textContent = "挂载中…";
        }
        try {
          await api("/api/project/mount", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ project, directory }),
          });
          state.selectedProject = project;
          invalidateFrontendSearchCache();
          closeModal();
          toast(`已只读挂载项目：${project}，点击同步即可入库`, "success");
          if (!await refreshAfterChange()) return;
          await openBrowserScope("primary", project, "");
        } catch (err) {
          fieldIssue(form, err);
          if (submitBtn && submitBtn.isConnected) {
            submitBtn.disabled = false;
            submitBtn.textContent = "确认挂载";
          }
        }
      });
    }
  );
}

function openRenameProjectModal(targetProject = state.selectedProject) {
  const projects = state.overview?.primary?.projects || [];
  const proj = projects.find((p) => p.project === targetProject) || getSelectedPrimaryProjectObj();
  if (!proj) {
    toast("当前没有可重命名的一手资料项目", "error");
    return;
  }
  const displayName = formatProjectName(proj.project);
  const noteHtml = proj.is_external_mount
    ? `当前为<strong>外部只读挂载项目</strong>，重命名仅修改显示与检索别名，<strong>绝不改动</strong>外部磁盘原目录 <code>${esc(proj.directory)}</code>，并无损保留已有向量索引与缺口记录。`
    : `资料文件夹会一并改名。检索记录、标注和缺口清单随项目保留。`;
  const prefill = proj.project === "default" ? "" : proj.project;

  openModal(
    `重命名一手资料项目（${displayName}）`,
    `
    <form class="modal-form" id="modal-rename-project-form">
      <div class="readonly-banner" style="margin:0">${noteHtml}</div>
      <label>
        <span>当前项目名</span>
        <input type="text" value="${esc(displayName)}${proj.project === "default" ? " (default)" : ""}" disabled />
      </label>
      <label>
        <span>新项目名称</span>
        <input name="new_project" id="input-rename-project" value="${esc(prefill)}" placeholder="如：邓州调研_2026（中英文/数字/_/-）" title="仅支持中英文、数字、下划线或连字符，如：邓州调研_2026" required />
      </label>
      <div class="modal-footer">
        <button type="button" class="btn btn-ghost" onclick="closeModal()">取消</button>
        <button type="submit" class="btn btn-primary" id="btn-rename-project-submit">确认重命名</button>
      </div>
    </form>
    `,
    (root) => {
      const inp = root.querySelector("#input-rename-project");
      inp?.focus();
      inp?.select();
      root.querySelector("#modal-rename-project-form").addEventListener("submit", async (e) => {
        e.preventDefault();
        const btn = root.querySelector("#btn-rename-project-submit");
        if (btn?.disabled) return;
        const new_project = String(new FormData(e.target).get("new_project") || "").trim();
        if (!new_project || new_project === proj.project) {
          toast("请输入与原项目不同的新名称", "error");
          return;
        }
        btn.disabled = true;
        btn.textContent = "迁移中…";
        try {
          const resp = await api("/api/project/rename", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ old_project: proj.project, new_project, project_ref: proj.project_ref }),
          });
          state.selectedProject = resp.new_project;
          localStorage.setItem(SAVED_PROJECT_KEY, resp.new_project);
          if (state.browserScope.kb === "primary" && state.browserScope.project === proj.project) {
            state.browserScope.project = resp.new_project;
          }
          updateNavHistoryForProjectRename(proj.project, resp.new_project);
          moveGapDrafts(proj.project, resp.new_project);
          invalidateFrontendSearchCache();
          closeModal();
          toast(
            `已重命名为「${formatProjectName(resp.new_project)}」（无损迁移 ${resp.updated_documents} 篇索引文档）`,
            "success"
          );
          await refreshAfterChange();
        } catch (err) {
          fieldIssue(e.target, err);
          if (btn.isConnected) {
            btn.disabled = false;
            btn.textContent = "确认重命名";
          }
        }
      });
    }
  );
}

function openDeleteProjectModal(targetProject = state.selectedProject) {
  const projects = state.overview?.primary?.projects || [];
  const proj = projects.find((p) => p.project === targetProject) || getSelectedPrimaryProjectObj();
  if (!proj) {
    toast("当前没有可删除的一手资料项目", "error");
    return;
  }
  const displayName = formatProjectName(proj.project);
  const isExternal = Boolean(proj.is_external_mount);
  const titleText = isExternal
    ? `移除外部挂载项目（${displayName}）`
    : `删除一手资料项目（${displayName}）`;
  const noteHtml = isExternal
    ? `将移除本机的检索记录、项目设置、标注、待补缺口、项目报告、词表、清洗记录、影印页缓存及引文核验记录。重新挂载无法恢复这些记录。外部原文件夹 <code>${esc(proj.directory)}</code> 中的 ${proj.file_count} 份原件<strong>保持不变</strong>。`
    : `将会把内部项目目录 <code>${esc(proj.directory)}</code>（含 ${proj.file_count} 份文件）<strong>安全移入系统${esc(getPlatformUi().trash_name)}</strong>，同时清除该项目的检索记录、设置、标注、待补缺口、项目报告、项目和单稿词条、影印页缓存、引文核验记录、清洗记录及已移除访谈的本机归档。需要保留归档时，请先还原对应原件并同步后导出。恢复文件不会恢复这些记录。`;
  const confirmLabel = isExternal ? "确认移除挂载" : `移入${getPlatformUi().trash_name}并删除`;

  openModal(
    titleText,
    `
    <form class="modal-form" id="modal-delete-project-form">
      <p style="margin:0;font-size:12.5px;line-height:1.65;color:var(--ink-secondary)">${noteHtml}</p>
      <div id="review-delete-info"></div>
      <div class="modal-footer">
        <button type="button" class="btn btn-ghost" onclick="closeModal()">取消</button>
        <button type="submit" class="btn btn-danger" id="btn-delete-project-submit">${esc(confirmLabel)}</button>
      </div>
    </form>
    `,
    (root) => {
      window.ReviewUI?.prepareRemoval(root, proj.project);
      root.querySelector("#modal-delete-project-form").addEventListener("submit", async (e) => {
        e.preventDefault();
        const btn = root.querySelector("#btn-delete-project-submit");
        if (btn?.disabled) return;
        btn.disabled = true;
        btn.textContent = isExternal ? "正在移除…" : "正在处理…";
        const wasViewingDeleted =
          state.activeView === "browser" &&
          state.browserScope.kb === "primary" &&
          state.browserScope.project === proj.project;
        try {
          const resp = await api("/api/project/delete", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ project: proj.project, project_ref: proj.project_ref }),
          });
          if (localStorage.getItem(SAVED_PROJECT_KEY) === proj.project) {
            localStorage.removeItem(SAVED_PROJECT_KEY);
          }
          invalidateFrontendSearchCache();
          closeModal();
          window.ReviewUI?.forgetProject(proj.project);
          moveGapDrafts(proj.project);
          toast(resp.message || "已删除一手资料项目", "success");
          await refreshAfterChange();
          pruneNavHistoryForProjectDelete(proj.project, state.selectedProject);
          if (wasViewingDeleted) {
            if (state.selectedProject) {
              await openBrowserScope("primary", state.selectedProject, "");
            } else {
              switchView("dashboard");
            }
          }
        } catch (err) {
          fieldIssue(e.target, err);
          if (btn.isConnected) {
            btn.disabled = false;
            btn.textContent = confirmLabel;
          }
        }
      });
    }
  );
}

const RESEARCH_TOPIC_KEY = "paper_rag_research_topic" + librarySuffix;

function renderMarkdownLite(md) {
  const src = String(md || "").trim();
  if (!src) return "";
  const formatInline = (line) =>
    esc(line)
      .replace(/`([^`]+)`/g, "<code>$1</code>")
      .replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");

  const lines = src.split(/\r?\n/);
  const out = [];
  let inList = false;
  const closeList = () => {
    if (inList) {
      out.push("</ul>");
      inList = false;
    }
  };

  for (const rawLine of lines) {
    const line = rawLine.trim();
    if (!line) {
      closeList();
      continue;
    }
    const hMatch = line.match(/^#{1,4}\s+(.+)$/);
    if (hMatch) {
      closeList();
      out.push(`<h4>${formatInline(hMatch[1])}</h4>`);
      continue;
    }
    const liMatch = line.match(/^[-*•]\s+(.+)$/) || line.match(/^\d+[.)]\s+(.+)$/);
    if (liMatch) {
      if (!inList) {
        out.push("<ul>");
        inList = true;
      }
      out.push(`<li>${formatInline(liMatch[1])}</li>`);
      continue;
    }
    closeList();
    out.push(`<p>${formatInline(line)}</p>`);
  }
  closeList();
  return `<div class="ai-md-body">${out.join("")}</div>`;
}

async function copyPlainText(text, successMsg = "已复制到剪贴板") {
  try {
    await navigator.clipboard.writeText(String(text || ""));
    toast(successMsg, "success");
  } catch {
    toast("复制失败，请手动选中复制", "error");
  }
}

function showModelIssue(box, err, fallbackTitle, openSettings) {
  const help = err.modelHelp;
  if (err.field && box.closest("form")?.elements.namedItem(err.field)) {
    box.classList.add("hidden");
    fieldIssue(box.closest("form"), err);
    return;
  }
  let advice = help?.advice || issueMessage(err);
  if (!help && err instanceof TypeError) {
    advice = "无法连接本机工作台。请确认工作台正在运行，再试一次。";
  }
  box.innerHTML = `
    <div><strong>${esc(help?.title || fallbackTitle)}</strong><div>${esc(advice)}</div></div>
    ${help?.settings && openSettings ? '<button type="button" class="btn btn-sm btn-secondary">打开模型设置</button>' : ""}
  `;
  box.querySelector("button")?.addEventListener("click", openSettings);
  box.classList.remove("hidden");
}

function renderDrawerAiSummary(doc, expanded = false) {
  const box = $("drawer-ai-summary");
  const slot = $("drawer-ai-trigger-slot");
  if (!box || !doc) return;
  const ann = doc.annotation || {};
  const summary = String(ann.ai_summary || "").trim();
  const model = String(ann.ai_summary_model || "").trim();

  if (!summary) {
    box.innerHTML = "";
    box.classList.add("hidden");
    if (slot) {
      slot.innerHTML = `<button type="button" class="btn btn-xs btn-secondary" id="btn-doc-ai-summary" title="生成时会将题录和正文节选发送给所选模型">✦ 生成 AI 摘要</button>`;
    } else {
      box.classList.remove("hidden");
      box.innerHTML = `<button type="button" class="btn btn-xs btn-secondary" id="btn-doc-ai-summary" title="生成时会将题录和正文节选发送给所选模型">✦ 生成 AI 摘要</button>`;
    }
  } else {
    if (slot) slot.innerHTML = "";
    box.classList.remove("hidden");
    box.innerHTML = `
      <div class="ai-summary-card">
        <div class="ai-summary-head">
          <div class="ai-summary-meta">
            <span>✦ AI 学术摘要</span>
            ${model ? `<span class="badge badge-neutral">${esc(model)}</span>` : ""}
          </div>
          <div class="ai-summary-actions">
            <button type="button" class="btn btn-xs btn-ghost" id="btn-doc-ai-toggle" aria-expanded="${expanded}" aria-controls="doc-ai-text">${expanded ? "收起摘要" : "展开摘要"}</button>
            <button type="button" class="btn btn-xs btn-ghost" id="btn-doc-ai-copy">复制</button>
            <button type="button" class="btn btn-xs btn-ghost" id="btn-doc-ai-summary">重新生成</button>
          </div>
        </div>
        <div id="doc-ai-text" class="${expanded ? "" : "hidden"}">${renderMarkdownLite(summary)}</div>
      </div>
    `;
  }

  const issue = document.createElement("div");
  issue.className = "model-issue hidden";
  issue.setAttribute("role", "alert");
  box.appendChild(issue);
  $("btn-doc-ai-toggle")?.addEventListener("click", e => {
    const toggle = e.currentTarget;
    const open = toggle.getAttribute("aria-expanded") !== "true";
    $("doc-ai-text").classList.toggle("hidden", !open);
    toggle.setAttribute("aria-expanded", String(open));
    toggle.textContent = open ? "收起摘要" : "展开摘要";
  });
  $("btn-doc-ai-copy")?.addEventListener("click", () => {
    copyPlainText(summary, "AI 摘要已复制");
  });

  $("btn-doc-ai-summary")?.addEventListener("click", async (e) => {
    const btn = e.currentTarget;
    if (btn.disabled) return;
    if (!state.overview?.llm?.configured) {
      toast("请先在扩展与设置中配置 AI 模型接口", "info");
      openLlmSettingsModal();
      return;
    }
    if (
      doc.kb === "primary" &&
      !await confirmAction("发送一手资料节选", "生成摘要会把这份资料的题录和正文节选发送给你设置的模型。请确认允许发送。", "确认并生成")
    ) {
      return;
    }
    const origText = btn.textContent;
    issue.classList.add("hidden");
    if (!summary) box.classList.add("hidden");
    btn.disabled = true;
    btn.textContent = "生成中…";
    try {
      const resp = await api("/api/ai/summarize-doc", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          kb: doc.kb,
          project: doc.project || "",
          project_ref: doc.project_ref,
          rel_path: doc.relative_path,
          confirm_primary: doc.kb === "primary",
        }),
      });
      // The reader may have closed the drawer while the summary was running.
      const file = state.browserFiles.find(f => f.relative_path === doc.relative_path &&
        f.kb === doc.kb && (f.project || "") === (doc.project || ""));
      if (file && !file.has_ai_summary) {
        file.has_ai_summary = true;
        if (state.activeView === "browser") renderFileTable();
      }
      if (state.drawerDoc === doc) {
        state.drawerDoc.annotation = resp.annotation || {
          ...(state.drawerDoc.annotation || {}),
          ai_summary: resp.ai_summary,
          ai_summary_model: resp.model,
        };
        renderDrawerAiSummary(state.drawerDoc, true);
      }
      toast("AI 摘要已生成并保存", "success");
    } catch (err) {
      if (state.drawerDoc === doc && btn.isConnected) {
        box.classList.remove("hidden");
        showModelIssue(issue, err, "这次没能生成摘要", openLlmSettingsModal);
        btn.disabled = false;
        btn.textContent = origText;
      }
    }
  });
}

function batchTaskActions(task) {
  if (task.status === "running") {
    const queued = task.stage === "queued" || Boolean(task.meta?.queued);
    const label = queued ? "取消排队" : (task.meta?.stopping ? "正在停止…" : "停止后续请求");
    return `<button class="btn btn-xs btn-ghost batch-stop" data-job="${esc(task.task_id)}" data-queued="${queued ? "1" : "0"}" ${task.meta?.stopping ? "disabled" : ""}>${label}</button>`;
  }
  const failures = task.meta?.failures || [];
  if (!failures.length) return "";
  return `<details class="batch-failures"><summary>查看 ${failures.length} 份失败记录</summary>
    ${failures.map(f => `<div>${esc(f.path)} · ${esc(f.reason)}</div>`).join("")}</details>`;
}

function openBatchSummary() {
  const llm = state.overview?.llm;
  if (!llm?.configured) {
    toast("请先在扩展与设置中配置 AI 模型接口");
    return openLlmSettingsModal();
  }
  const hasActiveSummary = state.tasks.active.some(t => t.kind === "summary_batch");
  const { kb, project, sub_kb } = state.browserScope;
  const originalRef = projectRef(project);
  const files = state.browserFiles.slice();
  const filtered = new Set(state.summaryCandidates || files);
  const name = (kb === "primary" ? "一手资料 · " + formatProjectName(project) : "理论文献")
    + (sub_kb ? " / " + (sub_kb === "__root__" ? "未归类" : formatSubKbName(sub_kb)) : "");
  const destination = `${llm.model}（${llm.base_url}）`;
  openModal("批量生成 AI 摘要", `
    <form class="modal-form" id="batch-form">
      <div class="batch-context"><strong>${esc(name)}</strong>
        <span>将逐份发送题录和正文节选至 ${esc(destination)}。资料发生变化时会暂停本批后续请求。在线服务可能计费，已发出的请求仍可能完成。${hasActiveSummary ? "本次提交将自动排队。" : ""}</span>
      </div>
      <div class="batch-row">
        <button type="button" class="btn btn-xs btn-secondary" id="batch-all">${sub_kb ? "全选本子库" : "全部选择"}（${files.length}）</button>
        ${filtered.size !== files.length ? `<button type="button" class="btn btn-xs btn-secondary" id="batch-filtered">只选筛选结果（${filtered.size}）</button>` : ""}
        <button type="button" class="btn btn-xs btn-ghost" id="batch-clear">清空</button>
        <span id="batch-count" role="status"></span>
      </div>
      <div class="batch-list">
        ${files.map((f,i) => `<label class="batch-item"><input type="checkbox" value="${i}" />
          <span>${esc(f.title || f.filename)}<small title="${esc(f.relative_path)}">${esc(formatSubKbName(f.sub_kb) || "根目录")} · ${esc(f.filename)}</small></span>
          ${f.has_ai_summary ? '<span class="badge badge-neutral">已有摘要</span>' : ""}
        </label>`).join("")}
      </div>
      <div class="batch-row">
        <label class="inline-check"><input type="checkbox" id="batch-overwrite"/>重新生成已有摘要</label>
        <label class="inline-check">同时处理 <select class="select-sm" id="batch-concurrency">
          <option value="1">1 份</option><option value="2">2 份</option><option value="3">3 份</option>
        </select></label>
      </div>
      ${kb === "primary" ? `<label class="inline-check primary-consent">
        <input type="checkbox" id="batch-consent" required />已核对一手资料范围，允许向上述接口发送所选资料的节选
      </label>` : ""}
      <div class="modal-footer">
        <button type="button" class="btn btn-ghost" onclick="closeModal()">取消</button>
        <button class="btn btn-primary" id="batch-start" type="submit" disabled>开始生成</button>
      </div>
    </form>`, root => {
    const form = root.querySelector("#batch-form");
    const rows = Array.from(form.querySelectorAll(".batch-item input"));
    const overwrite = form.querySelector("#batch-overwrite");
    const start = form.querySelector("#batch-start");
    const consent = form.querySelector("#batch-consent");
    const chosen = () => rows.filter(r => r.checked).map(r => files[Number(r.value)]);
    const update = () => {
      const docs = chosen();
      const skip = overwrite.checked ? 0 : docs.filter(f => f.has_ai_summary).length;
      form.querySelector("#batch-count").textContent = `已选 ${docs.length} 份 · 跳过 ${skip} 份`;
      start.disabled = docs.length === skip || Boolean(consent && !consent.checked);
      start.textContent = docs.length === skip ? "开始生成" : `生成 ${docs.length - skip} 份摘要`;
    };
    const select = matches => {
      rows.forEach((row,i) => { row.checked = matches(files[i]); });
      if (consent) consent.checked = false;
      update();
    };
    form.querySelector("#batch-all").onclick = () => select(() => true);
    form.querySelector("#batch-filtered")?.addEventListener("click", () => select(f => filtered.has(f)));
    form.querySelector("#batch-clear").onclick = () => select(() => false);
    form.addEventListener("change", e => {
      if (consent && e.target !== consent) consent.checked = false;
      update();
    });
    update();
    form.addEventListener("submit", async e => {
      e.preventDefault();
      if (start.disabled || form.dataset.busy) return;
      const docs = chosen().filter(f => overwrite.checked || !f.has_ai_summary);
      if (!docs.length) return;
      if (overwrite.checked && docs.some(f => f.has_ai_summary)
          && !await confirmAction("重新生成摘要", "只有成功生成的新摘要会替换已有内容。", "重新生成")) return;
      form.dataset.busy = "1";
      start.disabled = true;
      start.textContent = "正在核对所选资料…";
      try {
        const res = await api("/api/ai/summarize-batch", {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            kb, project, project_ref: originalRef, sub_kb, paths: docs.map(f => f.relative_path),
            revisions: Object.fromEntries(docs.map(f => [f.relative_path, f.summary_revision])),
            concurrency: Number(form.querySelector("#batch-concurrency").value),
            overwrite: overwrite.checked, confirm_primary: consent?.checked === true,
            destination: {provider: llm.provider, base_url: llm.base_url, model: llm.model},
          }),
        });
        if (form.isConnected) closeModal();
        toast(res.queued ? `已加入后台队列（${res.total} 份），前序完成后自动开始，进度见通知中心。` : `已提交 ${res.total} 份，进度见通知中心。`, "success");
        await refreshTasksOnce();
      } catch (err) {
        delete form.dataset.busy;
        update();
        fieldIssue(form, err);
      }
    });
  }, {wide: true});
}

function ocrBatchTaskActions(task) {
  if (task.status === "running") {
    const queued = task.stage === "queued" || Boolean(task.meta?.queued);
    const label = queued ? "取消排队" : (task.meta?.stopping ? "正在停止…" : "停止后续识别");
    return `<button type="button" class="btn btn-xs btn-ghost ocr-batch-stop" data-job="${esc(task.task_id)}" data-queued="${queued ? "1" : "0"}" ${task.meta?.stopping ? "disabled" : ""}>${label}</button>`;
  }
  return "";
}

function openBatchLocalOcr() {
  const ocrInfo = state.overview?.local_ocr || {};
  if (ocrInfo.available === false) {
    toast("当前电脑未检测到可用的本地离线 OCR 引擎，请点开单篇使用云端 OXR", "info");
    return;
  }
  const hasActiveOcr = state.tasks.active.some(t => t.kind === "local_ocr_batch");
  const { kb, project, sub_kb } = state.browserScope;
  const originalRef = projectRef(project);
  const candidates = (state.ocrCandidates || []).slice();
  if (!candidates.length) {
    toast("当前范围没有待识别的扫描 PDF", "info");
    return;
  }
  const filteredSet = new Set(state.summaryCandidates || candidates);
  const preChecked = new Set(candidates.filter(f => filteredSet.has(f)));
  const scopeName = (kb === "primary" ? "一手资料 · " + formatProjectName(project) : "理论文献")
    + (sub_kb ? " / " + (sub_kb === "__root__" ? "未归类" : formatSubKbName(sub_kb)) : "");
  const engineLabel = ocrInfo.engine || "本机离线 OCR";
  const scopeLabel = (f, whole) => whole
    ? (f.page_count ? `整本 ${f.page_count} 页` : "整本识别")
    : f.ocr_pending_pages == null ? "先检查文字层"
    : f.ocr_pending_pages === f.page_count ? `纯扫描 · ${f.page_count} 页`
    : `补扫 ${f.ocr_pending_pages} / ${f.page_count} 页`;
  openModal("批量文字识别", `
    <form class="modal-form" id="batch-ocr-form">
      <div class="batch-context"><strong>${esc(scopeName)}</strong>
        <span>默认用 ${esc(engineLabel)} 在本机免费识别，原 PDF 保持不变。${hasActiveOcr ? "本批将自动排队。" : ""}</span>
      </div>
      <label class="batch-row">识别范围
        <select id="ocr-batch-scope">
          <option value="pending" selected>仅待识别页（推荐）</option>
          <option value="whole">整本识别（包括已有文字的页）</option>
        </select>
      </label>
      <div class="ocr-choice-tip" id="ocr-batch-hint"></div>
      ${ocrInfo.fallback_host ? `<label class="primary-consent" id="ocr-cloud-choice">
        <input type="checkbox" id="ocr-batch-cloud">
        本机未读到新增文字时，将混合 PDF 的相应单页发送至云端 OXR（${esc(ocrInfo.fallback_host)}）。云端确认无新增文字时，标记为无需识别。
      </label>` : ""}
      <div class="batch-row">
        <button type="button" class="btn btn-xs btn-secondary" id="ocr-batch-all">全选待识别（${candidates.length}）</button>
        ${preChecked.size !== candidates.length ? `<button type="button" class="btn btn-xs btn-secondary" id="ocr-batch-filtered">只选当前筛选（${preChecked.size}）</button>` : ""}
        <button type="button" class="btn btn-xs btn-ghost" id="ocr-batch-clear">清空</button>
        <span id="ocr-batch-count" role="status"></span>
      </div>
      <div class="batch-list">
        ${candidates.map((f, i) => `<label class="batch-item"><input type="checkbox" value="${i}" ${preChecked.has(f) ? "checked" : ""} />
          <span>${esc(f.title || f.filename)}<small title="${esc(f.relative_path)}">${esc(formatSubKbName(f.sub_kb) || "根目录")} · ${esc(f.filename)}${f.page_count ? ` · ${f.page_count} 页` : ""}</small></span>
          <span class="badge badge-warn ocr-scope-label"></span>
        </label>`).join("")}
      </div>
      <div class="modal-footer">
        <button type="button" class="btn btn-ghost" onclick="closeModal()">取消</button>
        <button class="btn btn-primary" id="ocr-batch-start" type="submit">开始识别</button>
      </div>
    </form>`, root => {
    const form = root.querySelector("#batch-ocr-form");
    const rows = Array.from(form.querySelectorAll(".batch-item input"));
    const start = form.querySelector("#ocr-batch-start");
    const scope = form.querySelector("#ocr-batch-scope");
    const cloud = form.querySelector("#ocr-batch-cloud");
    if(cloud)cloud.checked=false;
    scope.value = "pending";
    const chosen = () => rows.filter(r => r.checked).map(r => candidates[Number(r.value)]);
    const update = () => {
      const docs = chosen();
      const whole = scope.value === "whole";
      if(cloud){
        form.querySelector("#ocr-cloud-choice").hidden=whole;
        cloud.disabled=whole;
        if(whole)cloud.checked=false;
      }
      const counts = docs.map(f => whole ? f.page_count || null : f.ocr_pending_pages);
      const pages = counts.reduce((n, p) => n + Number(p || 0), 0);
      const unknown = counts.filter(p => p == null).length;
      form.querySelector("#ocr-batch-hint").textContent = whole
        ? "将识别所选 PDF 的所有页面，包括已有文字和标记无需识别的页。生成整本识别稿并入库。"
        : "跳过已有文字、已补扫、待核对和标记无需识别的页。混合 PDF 请到「按页补扫」核对草稿后入库，纯扫描件自动入库。";
      form.querySelectorAll(".ocr-scope-label").forEach((tag,i) => {tag.textContent=scopeLabel(candidates[i], whole);});
      form.querySelector("#ocr-batch-count").textContent = `已选 ${docs.length} 份` +
        (pages ? ` · 预计识别 ${pages} 页` : "") + (unknown ? ` · ${unknown} 份待检查` : "");
      start.disabled = !docs.length || !!form.dataset.busy;
      start.textContent = docs.length ? `${cloud?.checked?"核对云端范围":"开始离线识别"}（${docs.length} 份）` : "开始识别";
    };
    const select = matches => {
      rows.forEach((row, i) => { row.checked = matches(candidates[i]); });
      update();
    };
    form.querySelector("#ocr-batch-all").onclick = () => select(() => true);
    form.querySelector("#ocr-batch-filtered")?.addEventListener("click", () => select(f => preChecked.has(f)));
    form.querySelector("#ocr-batch-clear").onclick = () => select(() => false);
    form.addEventListener("change", update);
    update();
    form.addEventListener("submit", async e => {
      e.preventDefault();
      if (start.disabled || form.dataset.busy) return;
      const docs = chosen();
      if (!docs.length) return;
      const useCloud = scope.value==="pending" && !!cloud?.checked;
      if(useCloud && !await confirmAction("确认云端按页补扫",
        `已选 ${docs.length} 份。仅将混合 PDF 中本机未读到新增文字的单页图像逐页发送至 ${ocrInfo.fallback_host}，可能产生费用。云端无新增文字的页会标记为无需识别，服务异常时保留待处理状态。请确认有权外发这些页面。`,
        "允许本批发送"))return;
      if(!form.isConnected || form.dataset.busy)return;
      form.dataset.busy = "1";
      start.disabled = true;
      start.textContent = "正在核对所选 PDF…";
      try {
        const res = await api("/api/ocr/batch", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ kb, project, project_ref: originalRef, scope: scope.value, paths: docs.map(f => f.relative_path),
            ...(useCloud?{cloud_fallback:true,confirmed_host:ocrInfo.fallback_host}:{}),
            revisions: Object.fromEntries(docs.map(f => [f.relative_path, f.summary_revision])) }),
        });
        if (form.isConnected) closeModal();
        toast(`已${res.queued?"排队":"提交"} ${res.total} 份${useCloud?"本机识别及云端补扫":"离线 OCR"}，进度见通知中心。`, "success");
        showNotificationCenter(true);
        await refreshTasksOnce();
      } catch (err) {
        delete form.dataset.busy;
        update();
        fieldIssue(form, err);
      }
    });
  }, { wide: true });
}

function openLlmSettingsModal() {
  return openSettingsModal("llm");
}

function mcpAgentPrompt(connection) {
  const paragraphs = [
    "我的电脑里有个叫「个人rag知识库」（PaperRAG）的软件。请帮我通过 MCP 接入它，启用全部 20 个工具，方便我查文献、读目录与正文、核对原话与题录、复核稿件、维护研究本、同步知识库和管理缺口。",
    "请检查 paper-rag 服务。若未接入，请找到软件自带的 paper-rag-mcp 并配置。若已接入，请确认使用完整模式（PAPER_RAG_MCP_READ_ONLY=0）。保留其他服务的设置。需要授权或重启时请提醒我。",
    [
      "先核对以下工具，等我明确要求后再读取、同步或写入。",
      "search_theory、search_primary、get_chunk_context",
      "read_document_excerpt、get_document_outline、list_theory_sources",
      "list_primary_sources、list_primary_projects、list_kb_overview",
      "list_kb_gaps、add_kb_gap、update_kb_gap",
      "verify_quotes、get_project_glossary、get_bibliography",
      "get_research_brief、save_research_entry、audit_manuscript_citations",
      "kb_status、sync_knowledge_base",
    ].join("\n"),
  ];
  if (connection) {
    const args = connection.args.map(arg => JSON.stringify(arg)).join(" ");
    paragraphs.push([
      "请使用以下本机连接信息，通过 stdio 启动。无需打开配置文件查看内容。",
      "启动程序：" + JSON.stringify(connection.command),
      ...(args ? ["启动参数：" + args] : []),
      "环境变量 PAPER_RAG_CONFIG=" + JSON.stringify(connection.env.PAPER_RAG_CONFIG),
      "环境变量 HF_HUB_OFFLINE=1",
    ].join("\n"));
  }
  return paragraphs.join("\n\n");
}

function bindMcpCheck(root, configMode) {
  const panel = root.querySelector("#mcp-check");
  const mode = panel.querySelector("#mcp-check-mode");
  const symptom = panel.querySelector("#mcp-check-symptom");
  const receipt = panel.querySelector("#mcp-session-report");
  receipt.addEventListener("input",clear);
  const run = panel.querySelector("#btn-mcp-check");
  const status = panel.querySelector("#mcp-check-status");
  const result = panel.querySelector("#mcp-check-result");
  let sequence = 0;
  function clear() {
    sequence++;
    status.textContent = "";
    result.replaceChildren();
    run.disabled = false;
    run.textContent = "运行诊断";
  }
  configMode.addEventListener("change", () => {
    mode.value = configMode.value;
    clear();
  });
  mode.addEventListener("change", clear);
  symptom.addEventListener("change", clear);
  panel.addEventListener("toggle", () => {
    if (!panel.open) { receipt.value=""; clear(); }
  });

  run.addEventListener("click", async () => {
    if (run.disabled || !panel.open) return;
    clear();
    const seq = sequence;
    const choice = {mode: mode.value, symptom: symptom.value};
    if (receipt.value.trim()) choice.observed=receipt.value.trim();
    const current = () => panel.isConnected && panel.open && seq === sequence;
    run.disabled = true;
    status.textContent = "正在本机检查服务和工具列表…";
    try {
      const data = await api("/api/settings/mcp/check", {
        method: "POST", headers: {"Content-Type": "application/json"},
        body: JSON.stringify(choice),
      });
      if (!current()) return;
      if (data.ok !== true || data.mode !== choice.mode || typeof data.passed !== "boolean" ||
          !data.summary || !data.copy_text || !data.assistant_prompt) {
        throw new Error();
      }
      const count = data.tool_count == null ? "未取得工具列表" : `列出 ${data.tool_count} 个工具`;
      const check=data.comparison;
      const state = value => value === "pass" ? "通过" : value === "fail" ? "未通过" : "未检查";
      result.innerHTML = `
        ${check?.source==="provided"?`<div class="settings-card" id="mcp-session-result">
          <strong>当前会话 · 按提供的回执比对</strong>
          <p>${esc(check.message)}</p>
          ${check.version?`<p class="settings-note">${esc(check.version)} · ${esc(({general:"通用",studio:"工作台授权",project:"单项目"})[check.scope]||"范围待核")} · ${esc(({read:"只读",write:"可写",full:"完整"})[check.mode]||"权限待核")} · 服务 ${esc(check.tool_count)} 项 · 会话可见 ${esc(check.visible_count??"待核")}</p>`:""}
          ${check.missing_fields?.length?`<p>未看到的参数　${esc(check.missing_fields.join("、"))}</p>`:""}
          <p class="settings-note">${esc(check.notice)}</p></div>`:""}
        <ol class="settings-steps">${data.next_steps.map(step => `<li>${esc(step)}</li>`).join("")}</ol>
        <div class="settings-action-row">
          <button type="button" class="btn btn-sm btn-secondary" id="btn-copy-mcp-check">复制脱敏结果</button>
          <button type="button" class="btn btn-sm btn-secondary" id="btn-copy-mcp-assistant">复制助手核对指令</button>
        </div>
        <details class="settings-card" id="mcp-check-details">
          <summary class="settings-card-title">逐项结果与复制内容</summary>
          <p class="settings-note">工作台 ${esc(data.version)} · ${esc(count)}，预期 ${esc(data.expected_count)} 个${data.tool_signature ? " · 工具标识 " + esc(data.tool_signature) : ""}</p>
          ${data.program?`<p class="settings-note">启动方式 · ${data.program==="module"?"本机 Python 模块":data.program==="entrypoint"?"已安装的连接程序":"待核"}　新连接 · ${esc(data.fresh_version||"版本待核")}</p>`:""}
          <ul class="settings-steps">${data.checks.map(item =>
            `<li><strong>${esc(item.label)}（${state(item.state)}）</strong> ${esc(item.detail)}</li>`
          ).join("")}</ul>
          <label>脱敏结果<textarea readonly rows="4" spellcheck="false">${esc(data.copy_text)}</textarea></label>
          <label>助手核对指令<textarea readonly rows="4" spellcheck="false">${esc(data.assistant_prompt)}</textarea></label>
        </details>`;
      result.querySelector("#btn-copy-mcp-check").addEventListener("click", () =>
        copyPlainText(data.copy_text, "已复制脱敏结果"));
      result.querySelector("#btn-copy-mcp-assistant").addEventListener("click", () =>
        copyPlainText(data.assistant_prompt, "已复制助手核对指令"));
      status.textContent = check?.source==="provided" && data.passed?"本机新连接正常。"+(check.code==="match"?"已比对当前回执。":"请查看下方的会话比对结果。"):data.summary;
      run.textContent = data.passed ? "重新诊断" : "重试诊断";
    } catch (err) {
      if (!current()) return;
      status.textContent = [400, 409].includes(err.status) ? issueMessage(err)
        : "未收到有效的诊断结果。请确认本机工作台正在运行，再点「重试诊断」。";
      run.textContent = "重试诊断";
    } finally {
      if (current()) run.disabled = false;
    }
  });
  return clear;
}

function bindModelSettings(root) {
  const card=root.querySelector("#local-models");
  const profile=card.querySelector("select");
  const note=card.querySelector("[role=status]");
  const details=card.querySelector("[data-current]");
  const rollback=card.querySelector("[data-reset-recall]");
  let busy=false, saved="configured";
  const delay=n=>n===0?"不自动释放":n%60?`${n} 秒`:`${n/60} 分钟`;
  async function request(action="status",changes) {
    if (busy || !card.open) return;
    busy=true;
    const inputs=card.querySelectorAll("button, select");
    inputs.forEach(el=>{el.disabled=true;});
    const toggle=root.querySelector("#settings-reranker-toggle");
    const owned=!toggle.disabled;
    if (owned) toggle.disabled=true;
    note.textContent=({status:"正在查看本机状态…",warm:"正在从本机缓存加载模型…",
        release:"等待当前计算结束后释放…",save:"正在保存…"})[action];
    try {
      const data=await api("/api/settings/performance",action==="status"?{}:{
        method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({action,changes})
      });
      if (!card.isConnected) return;
      saved=profile.value=data.residency;
      profile.options[0].textContent=`沿用原设置 · ${data.configured.map(delay).join(" / ")}`;
      const state=(name,m)=>name+" · "+(m.loaded?"已加载":"未加载")+
        (m.timeout?` · 闲置 ${delay(m.timeout)} 后释放`:" · 不自动释放")+
        (!m.loaded&&m.last_release==="pressure"?" · 上次因内存紧张提前释放":"");
      details.textContent=state("向量",data.embedding)+"\n"+
        (data.reranker_enabled?state("精排",data.reranker):"精排 · 已关闭");
      rollback.hidden=data.long_recall==="off";
      root.querySelector("#settings-rerank-mem-label").textContent=data.reranker.loaded?"已加载":"未加载";
      note.textContent=[data.message,data.memory_pressure?"内存紧张，闲置模型会优先释放。":""].filter(Boolean).join(" ");
    } catch(err) {
      profile.value=saved;
      note.textContent=issueMessage(err);
    } finally {
      busy=false;
      inputs.forEach(el=>{el.disabled=false;});
      if (owned) toggle.disabled=false;
    }
  }
  card.addEventListener("toggle",()=>{if (card.open) request();});
  card.addEventListener("change",event=>{
    if (event.target===profile) request("save",{residency:profile.value});
  });
  card.addEventListener("click",event=>{
    const action=event.target.closest("button");
    if (!action || action.disabled) return;
    if (action===rollback) request("save",{long_recall:"off"});
    else if (action.dataset.modelAction) request(action.dataset.modelAction);
  });
  return ()=>request();
}

async function openSettingsModal(initialTab = "clipper", onClose = null) {
  const validTab = ["clipper", "llm", "transcription", "reranker", "mcp", "backup"].includes(initialTab) ? initialTab : "clipper";
  let savedModel = false;
  let cur = state.overview?.llm || {};
  try {
    cur = await api("/api/settings/llm");
  } catch {
    // Fallback to overview state
  }
  const presets = cur.presets || state.overview?.llm?.presets || {};
  const provider = cur.provider || "deepseek";
  const baseUrl =
    cur.base_url || (provider === "deepseek" ? "https://api.deepseek.com/v1" : "");
  const modelVal = cur.model || (provider === "deepseek" ? "deepseek-chat" : "");
  const hasKey = Boolean(cur.api_key_masked);

  const clipper = state.overview?.clipper || {};
  const extDir = clipper.extension_dir || "<PaperRAG 安装目录>/browser_extension";
  const endpoint = clipper.endpoint || "http://127.0.0.1:8765";
  const extReady = clipper.extension_ready !== false;
  const pUi = getPlatformUi();

  const rr = state.overview?.reranker || {
    enabled: true,
    model_name: "BAAI/bge-reranker-base",
    is_loaded_in_memory: false,
    idle_unload_seconds: 600,
  };

  openModal(
    "扩展与设置",
    `
    <div class="settings-tabs" role="tablist" aria-label="扩展与设置分类">
      <button type="button" class="settings-tab-btn ${validTab === "clipper" ? "active" : ""}" data-settings-tab="clipper" role="tab" aria-selected="${validTab === "clipper"}">浏览器文献采集</button>
      <button type="button" class="settings-tab-btn ${validTab === "llm" ? "active" : ""}" data-settings-tab="llm" role="tab" aria-selected="${validTab === "llm"}">AI 模型接口</button>
      <button type="button" class="settings-tab-btn ${validTab === "transcription" ? "active" : ""}" data-settings-tab="transcription" role="tab" aria-selected="${validTab === "transcription"}">语音转录</button>
      <button type="button" class="settings-tab-btn ${validTab === "reranker" ? "active" : ""}" data-settings-tab="reranker" role="tab" aria-selected="${validTab === "reranker"}">检索精排</button>
      <button type="button" class="settings-tab-btn ${validTab === "mcp" ? "active" : ""}" data-settings-tab="mcp" role="tab" aria-selected="${validTab === "mcp"}">MCP 接入</button>
      <button type="button" class="settings-tab-btn ${validTab === "backup" ? "active" : ""}" data-settings-tab="backup" role="tab" aria-selected="${validTab === "backup"}">备份与迁移</button>
    </div>
    <div class="settings-pane ${validTab === "backup" ? "" : "hidden"}" data-settings-pane="backup"></div>

    <div class="settings-pane ${validTab === "transcription" ? "" : "hidden"}" data-settings-pane="transcription"></div>

    <!-- Tab 1: Browser Literature Clipper -->
    <div class="settings-pane ${validTab === "clipper" ? "" : "hidden"}" data-settings-pane="clipper">
      <details class="settings-card" open>
        <summary class="settings-card-title">首次安装说明（Chrome / Edge 通用）</summary>
        <ol class="settings-steps">
          <li>在下方「Chrome / Edge 采集插件」中复制对应浏览器的扩展页地址，粘贴到地址栏并按回车。</li>
          <li>开启「开发者模式」，点击「加载已解压的扩展程序」，选择下方显示的 <code>browser_extension</code> 目录。</li>
          <li>将插件固定到工具栏。切回文章正文页，再点插件选择保存位置。</li>
        </ol>
      </details>

      <details class="settings-card" open>
        <summary class="settings-card-title">Chrome / Edge 采集插件</summary>
        <p class="settings-note">支持知网、万方、维普和 Google Scholar。请从下方目录加载，插件将直接连接本机。升级后，在用过的每个浏览器中分别点「重新加载」。</p>
        <div class="settings-status-row">
          <span class="settings-note">本机接收服务 <code>${esc(endpoint)}</code></span>
          <span class="badge ${extReady ? "badge-neutral" : "badge-warn"}">${extReady ? "扩展目录可用" : "请检查扩展目录"}</span>
        </div>
        <div class="settings-path-code">${esc(extDir)}</div>
        <div class="settings-action-row">
          <button type="button" class="btn btn-sm btn-primary" id="btn-clipper-reveal-dir">在 ${esc(pUi.file_manager)} 打开扩展目录</button>
          <button type="button" class="btn btn-sm btn-secondary" id="btn-copy-chrome-ext">复制 Chrome 扩展页地址</button>
          <button type="button" class="btn btn-sm btn-secondary" id="btn-copy-edge-ext">复制 Edge 扩展页地址</button>
        </div>
      </details>

      <details class="settings-card clipper-guide">
        <summary class="settings-card-title">网页快照与知网采集说明</summary>
        <section>
          <h4>网页快照 · 新闻、政策与公告</h4>
          <ol class="settings-steps">
            <li>等正文加载完成，打开插件，核对标题、发布机构和发布时间。日期未知时留空。</li>
            <li>选择可写子库，点<strong>「保存网页快照」</strong>。每次保存都会单独记录来源、网址和采集时间。同步成功后可检索正文。未勾选自动同步时，请在工作台手动同步。</li>
            <li>在资料详情的「原文预览」中，点<strong>「查看采集时的页面」</strong>回看静态排版，或点<strong>「下载离线网页」</strong>保存 HTML。正文和网页随资料一起移动、回收。</li>
          </ol>
          <p class="settings-note">默认只保存已加载的正文和可读取的图片。勾选联网补图会请求图片网站，受限图片会标明缺失。快照不保留脚本、表单和嵌入页面。含密码框、正文过短或内容过大的页面无法保存。</p>
        </section>
        <section>
          <h4>知网文献 · 详情页、校园网与 WebVPN</h4>
          <ul class="settings-steps">
            <li><strong>有 PDF 链接</strong>　点「保存到知识库（含 PDF）」。已打开的 PDF 标签页也可直接尝试保存。</li>
            <li><strong>需要验证码</strong>　先点「等待页面下载并自动入库（过验证码）」，再回原页下载并自行完成验证。插件等候 5 分钟。请保存到系统「下载」文件夹，归档后会尝试将下载副本移入${esc(pUi.trash_name)}。未接管时，可将文件拖到工作台。</li>
            <li><strong>只有 CAJ 或只需题录</strong>　点「仅存摘要卡 (.md)」，保留题录和已有摘要，不包含全文。</li>
          </ul>
        </section>
        <section>
          <h4>批量采集 · 知网、万方、维普与 Google Scholar</h4>
          <ul class="settings-steps">
            <li><strong>选篇</strong>　在检索列表、维普期刊目录或 Scholar 作者主页中，打开插件勾选本页文献，每批最多 20 篇。选择统一子库后点「仅存题录」或「下载并入库」。找不到 PDF 时默认保存题录卡，可取消。</li>
            <li><strong>继续采集</strong>　请保留原检索标签页。关闭弹窗后仍会逐篇处理，重新打开可查看进度或暂停。原站要求验证时先完成验证，再继续。重试只处理失败项。跨站 PDF 请使用系统下载目录。</li>
            <li><strong>核对</strong>　展开「核对卷期、页码、DOI 与摘要」。列表中的检索片段会注明来源，缺失或截断的字段可手动补全。</li>
            <li><strong>保存</strong>　有可用链接时可尝试保存 PDF。若原站要求登录或验证，请在原站操作。也可单独保存题录卡，稍后补全文献。</li>
          </ul>
        </section>
        <section>
          <h4>已连接，却没有「保存网页快照」？</h4>
          <p>检索列表只保存选中的文献。要保存网页排版，请打开普通正文页或支持快照的单篇详情。扩展商店、设置页和禁止扩展访问的网站无法采集。</p>
        </section>
      </details>

      <div class="modal-footer">
        <button type="button" class="btn btn-ghost" onclick="closeModal()">关闭</button>
      </div>
    </div>

    <!-- Tab 2: LLM API Settings -->
    <div class="settings-pane ${validTab === "llm" ? "" : "hidden"}" data-settings-pane="llm">
      <form class="modal-form" id="modal-llm-form">
        <p class="settings-intro-note">
          测试连接只发送问候语。摘要发送题录和正文节选。缺口诊断默认附上已有摘要，手写备注另行勾选。整篇清洗会发送所选访谈全文和获准词条，录音留在本机。在线服务可能计费。密钥保存在本机配置文件。
        </p>
        <label>
          <span>接口类型</span>
          <select name="provider" id="llm-provider-select">
            ${Object.entries(presets).map(([id, preset]) =>
              `<option value="${esc(id)}" ${provider === id ? "selected" : ""}>${esc(preset.label)}</option>`
            ).join("")}
          </select>
          <small id="llm-compatible-hint" class="settings-note hidden">支持云端中转和本地模型服务。请填写对应的接口地址和模型名称。</small>
        </label>
        <label>
          <span>服务地址（API Base URL）</span>
          <input name="base_url" id="llm-base-url" value="${esc(baseUrl)}" required />
        </label>
        <label>
          <span>模型名称（Model）</span>
          <input name="model" id="llm-model-input" value="${esc(modelVal)}" placeholder="如 deepseek-chat / gpt-4o-mini" title="如 deepseek-chat / gpt-4o-mini / claude-sonnet-4" required />
          <div class="provider-chips" id="llm-model-chips"></div>
        </label>
        <label>
          <span>密钥（API Key） <small id="llm-key-note"></small></span>
          <input type="password" name="api_key" id="llm-api-key" value="" placeholder="${hasKey ? "留空保持当前已保存的 Key，或输入新 Key 覆盖" : "sk-..."}" autocomplete="off" />
        </label>
        ${
          hasKey
            ? `<label class="inline-check" style="flex-direction:row;align-items:center;gap:6px;font-weight:400">
                 <input type="checkbox" name="clear_api_key" id="llm-clear-key" />
                 <span>清空已保存的 API Key</span>
               </label>`
            : ""
        }
        <div id="review-price-settings"></div>
        <div id="llm-test-result" class="llm-test-banner hidden" role="status"></div>
        <div class="modal-footer">
          <button type="button" class="btn btn-ghost" id="btn-llm-test">测试连接</button>
          <div style="flex:1"></div>
          <button type="button" class="btn btn-ghost" onclick="closeModal()">取消</button>
          <button type="submit" class="btn btn-primary" id="btn-llm-save">保存配置</button>
        </div>
      </form>
    </div>

    <div class="settings-pane ${validTab === "mcp" ? "" : "hidden"}" data-settings-pane="mcp">
      <details class="settings-card" open>
        <summary class="settings-card-title">用自然语言接入</summary>
        <p class="settings-note">在支持本机 MCP 的 AI 助手（如 Claude Desktop、Codex、WorkBuddy 等）中新建对话，粘贴并发送下面的指令。默认请求全部 20 个工具，包括检索、目录精读、原话核验、研究本候选、稿件复核、同步和缺口管理。仅需查询可使用下方手动配置。</p>
        <textarea id="mcp-prompt" readonly aria-label="自然语言接入指令" spellcheck="false" rows="6">${esc(mcpAgentPrompt())}</textarea>
        <div class="settings-status-row">
          <label class="inline-check"><input type="checkbox" id="mcp-include-paths" disabled />附上本机路径</label>
          <button type="button" id="btn-copy-mcp-prompt" class="btn btn-primary">复制接入指令</button>
        </div>
        <p class="settings-note" id="mcp-path-note">如果助手找不到软件，可勾选「附上本机路径」后重新复制。路径可能含本机用户名。</p>
        <p class="settings-note" id="mcp-brief-note">接入后可以说“请先看题录和原刊摘要，再按章比较，保留限定和反例，引用前展开核对原句与出处”。已有 AI 摘要可另选。检索结果较长时可用 <code>detail="brief"</code>，无需扩大权限。</p>
      </details>
      <details class="settings-card">
        <summary class="settings-card-title">手动复制配置</summary>
        <div class="batch-row">
          <select id="mcp-format" aria-label="客户端格式" class="select-sm">
            <option value="toml">Codex · TOML</option>
            <option value="json">Claude Desktop 等 · JSON</option>
          </select>
          <select id="mcp-mode" aria-label="MCP 权限" class="select-sm">
            <option value="read">只读检索与核验 · 16 个工具</option>
            <option value="full">完整模式（含同步、缺口与研究候选） · 20 个工具</option>
          </select>
        </div>
        <p class="settings-note" id="mcp-help"></p>
        <textarea id="mcp-preview" readonly aria-label="本机 MCP 配置" spellcheck="false" rows="11" wrap="soft"></textarea>
        <div class="settings-status-row">
          <span class="settings-note">只读模式仍可返回原文。默认按 edition="auto" 优先检索已确认的忠实校对稿并标注版本，指定 edition="original" 读取原件，edition="confirmed" 仅检确认稿。复制的配置含本机路径，不含模型密钥。</span>
          <button type="button" id="btn-copy-mcp" class="btn btn-primary" disabled>复制本机配置</button>
        </div>
      </details>
      <section aria-label="通用 MCP 服务">
        <details class="settings-card" id="mcp-check">
          <summary class="settings-card-title">连接诊断</summary>
          <p class="settings-note">只检查本机通用 MCP 服务，不检查项目专用连接。诊断不会读写研究资料、更改权限或重启助手。本机检查通过不代表助手已注册工具。</p>
          <div class="settings-action-row">
            <label>检查模式
              <select id="mcp-check-mode" class="select-sm">
                <option value="read">只读模式 · 16 个工具</option>
                <option value="full">完整模式 · 20 个工具</option>
              </select>
            </label>
            <label>遇到的问题
              <select id="mcp-check-symptom" class="select-sm">
                <option value="unknown">不确定，先检查</option>
                <option value="not_found">助手找不到服务</option>
                <option value="disconnected">连接中断</option>
                <option value="missing_tools">工具或参数不全</option>
                <option value="timeout">等待超时</option>
                <option value="permission">权限不足</option>
              </select>
            </label>
            <button type="button" class="btn btn-primary" id="btn-mcp-check">运行诊断</button>
          </div>
          <details id="mcp-compare">
            <summary>核对助手当前会话（可选）</summary>
            <p class="settings-note">先运行一次诊断，复制核对指令给助手。仅粘贴返回的连接核对 JSON，再次运行即可。不要粘贴配置、密钥或资料。</p>
            <label>助手连接回执<textarea id="mcp-session-report" maxlength="4096" rows="3" spellcheck="false" autocomplete="off"></textarea></label>
          </details>
          <p id="mcp-check-status" class="settings-card-title" role="status"></p>
          <div id="mcp-check-result"></div>
        </details>
      </section>
      <div id="review-agent-settings"></div>
      <div class="modal-footer">
        <button type="button" class="btn btn-ghost" onclick="closeModal()">关闭</button>
      </div>
    </div>

    <!-- Tab 3: Local Reranker Settings -->
    <div class="settings-pane ${validTab === "reranker" ? "" : "hidden"}" data-settings-pane="reranker">
      <div class="settings-card">
        <div class="settings-toggle-row">
          <div>
            <div class="settings-card-title">本地检索精排</div>
            <div id="settings-rerank-status-line" style="font-size:12px;color:var(--ink-secondary);margin-top:3px">
              当前状态：<strong id="settings-rerank-state-label">${rr.enabled ? "已开启" : "已关闭"}</strong> · 共用此设置的助手下次读取配置时生效
            </div>
          </div>
          <label class="switch" aria-label="开关本地精排 Reranker">
            <input type="checkbox" id="settings-reranker-toggle" ${rr.enabled ? "checked" : ""} />
            <span class="slider"></span>
          </label>
        </div>
        <div style="font-size:12px;color:var(--ink-muted)">
          本地模型：<code>${esc(rr.model_name || "未配置")}</code> · 内存状态：<span id="settings-rerank-mem-label">${rr.is_loaded_in_memory ? "已加载" : "未加载（按需加载）"}</span>
        </div>
      </div>

      <details class="settings-card" id="local-models">
        <summary class="settings-card-title">连续写作与内存</summary>
        <label>闲置多久后释放本机模型
          <select class="select-sm" disabled>
            <option value="configured">沿用原设置</option>
            <option value="economy">节省内存 · 5 分钟</option>
            <option value="balanced">均衡 · 15 分钟</option>
            <option value="writing30">连续写作 · 30 分钟</option>
            <option value="writing60">连续写作 · 60 分钟</option>
          </select>
        </label>
        <p class="settings-note">选后自动保存。原设置依次为向量和精排。延长保留时间会占用更多内存，内存紧张时可能提前释放。</p>
        <p class="settings-tip-item" data-current></p>
        <div class="settings-action-row">
          <button type="button" class="btn btn-sm btn-secondary" data-model-action="warm">提前加载</button>
          <button type="button" class="btn btn-sm btn-secondary" data-model-action="release">释放内存</button>
          <button type="button" class="btn btn-sm btn-ghost" data-model-action="status">刷新状态</button>
          <button type="button" class="btn btn-sm btn-ghost" data-reset-recall hidden>关闭长文分层试验</button>
        </div>
        <p class="settings-note">提前加载和释放只影响当前工作台，不会下载模型。各助手独立管理自己的内存。</p>
        <p role="status"></p>
      </details>
      <div class="settings-card">
        <div class="settings-card-title">开启与关闭的区别</div>
        <div class="settings-tip-item">开启后先显示初筛结果，再逐批核对完整候选片段。证据不足时，内置模型会按问题重点补查，混合检索还会核对低频词。新片段仍用原问题评分，可能稍慢。重复检索可复用近期评分。切换问题会停止后续批次。</div>
        <div class="settings-tips-list">
          <div class="settings-tip-item"><strong>开启精排（推荐）：</strong>在本机对检索到的段落重新排序，帮助你先看到更相关的内容。会额外占用内存，可在「连续写作与内存」调整闲置时长。</div>
          <div class="settings-tip-item"><strong>关闭精排：</strong>按所选检索方式直接排列结果，跳过额外排序。结果显示顺序，不显示精排相关度。</div>
        </div>
      </div>

      <div class="settings-card">
        <div class="settings-toggle-row"><div class="settings-card-title">影印页定位缓存</div>
          <button type="button" class="btn btn-sm btn-ghost" id="clear-scan-cache" disabled>清理缓存</button></div>
        <div id="scan-cache-info" class="settings-tip-item" role="status">正在统计…</div>
        <div class="settings-tip-item">仅在本机保存用于定位的页面文字，重启后可复用。清理缓存会保留已核实的引文和出处。</div>
      </div>

      <div class="modal-footer">
        <button type="button" class="btn btn-ghost" onclick="closeModal()">关闭</button>
      </div>
    </div>
    `,
    (root) => {
      window.ReviewUI?.settings(root, cur);
      const tabBtns = root.querySelectorAll(".settings-tab-btn");
      const panes = root.querySelectorAll(".settings-pane");
      const preview = root.querySelector("#mcp-preview");
      const format = root.querySelector("#mcp-format");
      const mode = root.querySelector("#mcp-mode");
      const copy = root.querySelector("#btn-copy-mcp");
      const promptText = root.querySelector("#mcp-prompt");
      const includePaths = root.querySelector("#mcp-include-paths");
      const pathNote = root.querySelector("#mcp-path-note");
      const defaultPathNote = pathNote.textContent;
      let connection = null;
      const updatePrompt = () => {
        const withPaths = includePaths.checked && connection;
        promptText.value = mcpAgentPrompt(withPaths || null);
        promptText.scrollTop = 0;
        pathNote.textContent = withPaths
          ? "指令包含本机程序和配置文件路径，可能含用户名，不含密钥或资料正文。"
          : defaultPathNote;
      };
      includePaths.addEventListener("change", updatePrompt);
      root.querySelector("#btn-copy-mcp-prompt").addEventListener("click", () => {
        promptText.select();
        copyPlainText(promptText.value, "已复制接入指令，请粘贴到助手的新对话中");
      });
      let mcpSeq = 0;
      const showMcp = async () => {
        const seq = ++mcpSeq;
        copy.disabled = true;
        preview.value = "";
        preview.placeholder = "正在读取本机路径…";
        root.querySelector("#mcp-help").textContent = format.value === "toml"
          ? "将下方内容合并到 Codex 的 config.toml。若已存在 paper-rag 配置段，只替换该段，之后重启客户端。"
          : "将 paper-rag 条目合并到客户端的 mcpServers 中，保留其他服务。保存后重启客户端。";
        try {
          const data = await api("/api/settings/mcp?mode=" + mode.value);
          if (seq !== mcpSeq || !preview.isConnected) return;
          preview.value = data[format.value];
          copy.disabled = !preview.value;
          // Use only paths/args here. Manual permissions never change the agent's full-mode prompt.
          connection = JSON.parse(data.json).mcpServers["paper-rag"];
          includePaths.disabled = false;
          updatePrompt();
        } catch (err) {
          if (seq !== mcpSeq || !preview.isConnected) return;
          preview.placeholder = issueMessage(err);
          if (!connection) pathNote.textContent = "暂时无法读取本机路径，仍可复制上方指令。";
        }
      };
      format.addEventListener("change", showMcp);
      mode.addEventListener("change", showMcp);
      let clearMcpCheck;
      const openMcp = () => {
        clearMcpCheck ??= bindMcpCheck(root, mode);
        showMcp();
      };
      copy.addEventListener("click", () => {
        preview.select();
        copyPlainText(preview.value, "已复制本机 MCP 配置");
      });
      if (validTab === "transcription") window.TranscriptionUI?.settings(root);
      if (validTab === "mcp") openMcp();
      if (validTab === "backup") backupSettings(root);
      const switchSettingsTab = (tabName) => {
        if (tabName !== "mcp") clearMcpCheck?.();
        if (tabName === "transcription") window.TranscriptionUI?.settings(root);
        if (tabName === "mcp") openMcp();
        if (tabName === "backup") backupSettings(root);
        tabBtns.forEach((b) => {
          const isAct = b.dataset.settingsTab === tabName;
          b.classList.toggle("active", isAct);
          b.setAttribute("aria-selected", isAct ? "true" : "false");
        });
        panes.forEach((p) => {
          p.classList.toggle("hidden", p.dataset.settingsPane !== tabName);
        });
      };

      tabBtns.forEach((btn) => {
        btn.addEventListener("click", () => switchSettingsTab(btn.dataset.settingsTab));
      });

      // Tab 1: Clipper actions
      const revealBtn = root.querySelector("#btn-clipper-reveal-dir");
      revealBtn?.addEventListener("click", async () => {
        if (revealBtn.disabled) return;
        revealBtn.disabled = true;
        try {
          await api("/api/clipper/reveal-extension", { method: "POST" });
          toast(`已在 ${pUi.file_manager} 中打开扩展目录`, "success", 3000);
        } catch {
          await copyPlainText(
            extDir,
            "已复制扩展目录路径（若需直接跳转请重启后台服务）"
          );
        } finally {
          if (revealBtn.isConnected) revealBtn.disabled = false;
        }
      });

      root.querySelector("#btn-copy-chrome-ext")?.addEventListener("click", () => {
        copyPlainText("chrome://extensions", "已复制 Chrome 扩展页地址：chrome://extensions");
      });
      root.querySelector("#btn-copy-edge-ext")?.addEventListener("click", () => {
        copyPlainText("edge://extensions", "已复制 Edge 扩展页地址：edge://extensions");
      });

      // Tab 2: LLM form actions
      const form = root.querySelector("#modal-llm-form");
      const provSel = root.querySelector("#llm-provider-select");
      const urlInput = root.querySelector("#llm-base-url");
      const modelInput = root.querySelector("#llm-model-input");
      const keyInput = root.querySelector("#llm-api-key");
      const clearChk = root.querySelector("#llm-clear-key");
      const testBox = root.querySelector("#llm-test-result");
      const testBtn = root.querySelector("#btn-llm-test");
      const saveBtn = root.querySelector("#btn-llm-save");

      const chips = root.querySelector("#llm-model-chips");
      const showKeyHint = () => {
        const same = (cur.provider || provider) === provSel.value && urlInput.value.trim().replace(/\/+$/, "") === (cur.base_url || baseUrl).replace(/\/+$/, "");
        const reuse = same && Boolean(cur.api_key_masked);
        root.querySelector("#llm-key-note").textContent = reuse ? `已保存 ${cur.api_key_masked}` : "";
        keyInput.placeholder = reuse ? "留空保留当前密钥" : "请填写对应接口的密钥";
        form.querySelector(".field-issue")?.remove();
        form.querySelector('[aria-invalid="true"]')?.removeAttribute("aria-invalid");
        testBox.textContent = "";
        testBox.className = "llm-test-banner hidden";
      };
      const showModels = () => {
        const compatible = provSel.value === "openai_compatible";
        root.querySelector("#llm-compatible-hint").classList.toggle("hidden", !compatible);
        urlInput.placeholder = compatible
          ? "如 https://your-relay.com/v1 或 http://127.0.0.1:11434/v1"
          : presets[provSel.value]?.base_url || "";
        const choices = {
          deepseek: ["deepseek-chat", "deepseek-reasoner"],
          gemini: ["gemini-3.1-flash-lite", "gemini-3.6-flash"],
          anthropic: ["claude-haiku-5-5", "claude-sonnet-5-5"],
        }[provSel.value] || [];
        chips.innerHTML = choices.map(id => `<button type="button" class="chip-btn" data-model="${esc(id)}">${esc(id)}</button>`).join("");
        chips.classList.toggle("hidden", !choices.length);
        showKeyHint();
      };
      showModels();
      provSel.addEventListener("change", () => {
        const preset = provSel.value === provider ? cur : presets[provSel.value];
        urlInput.value = preset.base_url || "";
        modelInput.value = preset.model || "";
        keyInput.value = "";
        if (clearChk) clearChk.checked = false;
        showModels();
      });
      urlInput.addEventListener("input", () => { keyInput.value = ""; showKeyHint(); });
      modelInput.addEventListener("input", showKeyHint);
      keyInput.addEventListener("input", showKeyHint);
      chips.addEventListener("click", e => {
        const choice = e.target.closest("button[data-model]");
        if (choice) { modelInput.value = choice.dataset.model; showKeyHint(); }
      });

      testBtn.addEventListener("click", async () => {
        if (testBtn.disabled) return;
        if (!form.reportValidity()) return;
        form.querySelector(".field-issue")?.remove();
        form.querySelector('[aria-invalid="true"]')?.removeAttribute("aria-invalid");
        testBox.textContent = "";
        testBox.className = "llm-test-banner hidden";
        testBtn.disabled = true;
        saveBtn.disabled = true;
        const controls = [provSel, urlInput, modelInput, keyInput, clearChk, ...chips.querySelectorAll("button")].filter(Boolean);
        controls.forEach(el => { el.disabled = true; });
        testBtn.textContent = "测试中…";
        try {
          const resp = await api("/api/settings/llm/test", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              provider: provSel.value,
              base_url: urlInput.value.trim(),
              model: modelInput.value.trim(),
              api_key: keyInput.value.trim(),
            }),
          });
          testBox.className = "llm-test-banner ok";
          testBox.textContent = `✓ 连接成功（模型 ${resp.model} · 延迟 ${resp.latency_ms} ms）`;
        } catch (err) {
          controls.forEach(el => { el.disabled = false; });
          testBox.className = "llm-test-banner err model-issue";
          showModelIssue(testBox, err, "这次没能连接 AI 服务");
        } finally {
          controls.forEach(el => { el.disabled = false; });
          saveBtn.disabled = false;
          testBtn.disabled = false;
          testBtn.textContent = "测试连接";
        }
      });

      form.addEventListener("submit", async (e) => {
        e.preventDefault();
        if (saveBtn.disabled) return;
        const priceHost = root.querySelector("#review-price-settings");
        let pricePlan = null;
        if (priceHost && typeof priceHost._prepareUnifiedPriceSave === "function") {
          pricePlan = await priceHost._prepareUnifiedPriceSave();
          if (pricePlan?.abort) return;
        }
        saveBtn.disabled = true;
        testBtn.disabled = true;
        saveBtn.textContent = "保存中…";
        try {
          const resp = await api("/api/settings/llm", {
            method: "PUT",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              provider: provSel.value,
              base_url: urlInput.value.trim(),
              model: modelInput.value.trim(),
              api_key: keyInput.value.trim() || null,
              timeout_seconds: cur.timeout_seconds || 120,
              clear_api_key: Boolean(clearChk && clearChk.checked),
            }),
          });
          savedModel = true;
          const savedLlm = resp?.llm || {
            provider: provSel.value,
            base_url: urlInput.value.trim(),
            model: modelInput.value.trim(),
            configured: !Boolean(clearChk && clearChk.checked),
          };
          if (priceHost && typeof priceHost._syncSavedModel === "function") {
            priceHost._syncSavedModel(savedLlm);
          }
          let priceSaved = false;
          if (pricePlan?.shouldSave && priceHost && typeof priceHost._commitUnifiedPriceSave === "function") {
            const priceRes = savedLlm.configured && await priceHost._commitUnifiedPriceSave(savedLlm, pricePlan);
            if (!priceRes?.ok) {
              cur = savedLlm;
              const cleared = clearChk?.checked;
              if (clearChk) clearChk.checked = false;
              showKeyHint();
              testBox.className = "llm-test-banner err model-issue";
              testBox.textContent = savedLlm.configured
                ? "AI 模型接口已保存，但清洗单价保存失败，请核对后重试。"
                : `AI 模型接口已保存，密钥${cleared ? "已清空" : "未设置"}，清洗单价未保存。请填写密钥后重试。`;
              if (!savedLlm.configured) priceHost._setPriceStatus?.("已保留输入的单价，尚未保存。");
              saveBtn.disabled = false;
              testBtn.disabled = false;
              saveBtn.textContent = "保存配置";
              await refreshAfterChange();
              return;
            }
            priceSaved = true;
          }
          if (form.isConnected) closeModal();
          toast(priceSaved ? "AI 模型接口与清洗单价已保存" : "AI 模型接口设置已保存", "success");
          await refreshAfterChange();
        } catch (err) {
          testBox.className = "llm-test-banner err model-issue";
          showModelIssue(testBox, err, "没能保存模型设置");
          saveBtn.disabled = false;
          testBtn.disabled = false;
          saveBtn.textContent = "保存配置";
        }
      });

      // Tab 3: Reranker toggle
      if (typeof scanCacheSettings === "function") scanCacheSettings(root);
      const updateModels=bindModelSettings(root);
      const rrToggle = root.querySelector("#settings-reranker-toggle");
      const rrStateLabel = root.querySelector("#settings-rerank-state-label");
      const rrMemLabel = root.querySelector("#settings-rerank-mem-label");
      rrToggle?.addEventListener("change", async (e) => {
        const enabled = Boolean(e.target.checked);
        rrToggle.disabled = true;
        try {
          const resp = await api("/api/settings/reranker", {
            method: "PUT",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ enabled }),
          });
          if (rrStateLabel) rrStateLabel.textContent = enabled ? "已开启" : "已关闭";
          if (rrMemLabel) {
            const loaded = Boolean(resp.reranker?.is_loaded_in_memory);
            rrMemLabel.textContent = loaded ? "已加载" : "未加载（按需加载）";
          }
          toast(
            enabled ? "已开启本地精排，使用默认设置的检索会跟随此选项。" : "已关闭本地精排。",
            "success",
            3000
          );
          await refreshAfterChange();
        } catch (err) {
          e.target.checked = !enabled;
          toast(issueMessage(err), "error");
        } finally {
          if (rrToggle.isConnected) { rrToggle.disabled = false; updateModels(); }
        }
      });
    },
    { wide: true, onClose: () => { $("btn-open-settings")?.focus?.(); onClose?.(savedModel); } }
  );
}

function stopDiagnosis(id) {
  return api("/api/ai/analyze-gaps/" + encodeURIComponent(id) + "/cancel", {method: "POST"});
}

function coverageLabel(c) {
  if (!c?.mode) return "历史报告未记录覆盖数量";
  const total = c.theory + c.primary;
  const skipped = total - c.selected;
  return `${c.mode === "full" ? "全面诊断" : "快速诊断"} · 已分析 ${c.completed}/${total} 份 · 未完成 ${c.unfinished} 份` +
    (skipped ? ` · 未抽中 ${skipped} 份` : "") + (c.merges ? " · 待汇总" : "");
}

function confirmDiagnosis(scope, p, retry) {
  const total = p.theory + p.primary;
  const fields = ["选题", "题录", "标签"];
  if (p.summary_count) fields.push(`已有摘要 ${p.summary_count} 份`);
  if (p.note_count) fields.push(`手写备注 ${p.note_count} 份`);
  if (p.merges) fields.push("分批分析结果");
  const rows = [
    ["诊断范围", scope],
    ["研究选题", p.topic],
    ["一手项目", (p.projects || []).map(formatProjectName).join("、")],
    ["已有缺口", p.gap_count ? `仅含本次入选范围内的 ${p.gap_count} 条标题及所属子库` : "不发送缺口"],
    ["资料数量", `理论文献 ${p.theory} 份，一手资料 ${p.primary} 份`],
    ["本次分析", p.mode === "full" ? `全面诊断，覆盖全部 ${total} 份题录` :
      `快速诊断，抽取 ${p.selected}/${total} 份题录，其中一手资料 ${p.selected_primary} 份`],
    ["上次进度", retry ? `沿用已完成的 ${p.completed} 份，仅重试剩余步骤` : ""],
    ["接收方", `${p.model}\n${p.base_url}`],
    ["发送内容", (p.remaining_batches ? fields.join("、") :
      "本次仅汇总，发送选题和分批分析结果") +
      (p.clipped && p.remaining_batches ? "。个别超长字段使用节选" : "")],
    ["请求次数", `预计调用 AI 模型 ${p.requests} 次（分析 ${p.remaining_batches} 次，汇总 ${p.merges} 次），可能计费。`],
  ];
  return confirmAction(retry ? "确认剩余请求" : "确认本次诊断", rows, retry ? "确认重试" : "确认并诊断");
}

async function openAiGapAnalysisModal({ kb = "all", project = "", sub_kb = "" } = {}) {
  if (!state.overview?.llm?.configured) {
    toast("请先在扩展与设置中配置 AI 模型接口", "info");
    openLlmSettingsModal();
    return;
  }

  const scope = {kb, project, sub_kb};
  const parentView = state.activeView;
  const parentScope = state.browserScope;
  const originalRef = projectRef(project);
  const subLabel = sub_kb === "__root__" ? "未归类" : (formatSubKbName(sub_kb) || "全部子库");
  const scopeTitle = kb === "all" ? "双库全局（理论文献库 + 一手资料库）" :
    (kb === "theory" ? "理论文献库" : "一手资料库 / " + formatProjectName(project)) + " / " + subLabel;
  const latestUrl = "/api/ai/latest-report?" + new URLSearchParams(scope);
  let initial = {};
  try { initial = await api(latestUrl); } catch (err) { toast(issueMessage(err), "error"); return; }
  if (state.activeView !== parentView || (parentView === "browser" && parentScope !== state.browserScope) ||
      originalRef !== projectRef(project)) return;
  let latestReport = initial.report;
  const topicKey = RESEARCH_TOPIC_KEY + ":" + JSON.stringify({...scope, project_ref:originalRef});
  const savedTopic =
    localStorage.getItem(topicKey) ||
    initial.pending?.research_topic || latestReport?.research_topic || (kb === "all" && localStorage.getItem(RESEARCH_TOPIC_KEY)) ||
    "";

  const title = "✦ AI 缺口诊断与写作建议";
  openModal(
    title,
    `
    <form class="modal-form" id="modal-ai-gap-form">
      <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap">
        <span class="badge badge-neutral">诊断范围：${esc(scopeTitle)}</span>
        <span style="font-size:12px;color:var(--ink-muted)">确认前仅在本机统计。诊断使用题录、选题、标签和已有缺口标题，不上传原件全文。</span>
      </div>
      <label>
        <span>当前论文选题 / 核心研究问题（可选，有助于 AI 给出更聚焦的建议）</span>
        <input name="research_topic" id="ai-gap-topic" value="${esc(savedTopic)}" placeholder="填写本次诊断的研究问题" />
      </label>
      <label>诊断方式
        <select id="gap-mode">
          <option value="full">全面诊断 · 覆盖全部题录，必要时分批汇总</option>
          <option value="quick">快速诊断 · 均衡抽样，调用一次</option>
        </select>
      </label>
      <div class="gap-options">
        <label><input type="checkbox" id="gap-summaries" checked />附上已有 AI 摘要</label>
        <label><input type="checkbox" id="gap-notes" />附上手写备注</label>
      </div>
      <div id="gap-pending"></div>
      <div id="ai-gap-error" class="model-issue hidden" role="alert"></div>
      <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">
        <button type="submit" class="btn btn-primary" id="btn-ai-run-analysis">${latestReport ? "重新 AI 诊断" : "开始 AI 诊断"}</button>
        <button type="button" class="btn btn-secondary hidden" id="stop-diagnosis">停止后续请求</button>
        <span id="ai-gap-status-note" style="font-size:12px;color:var(--ink-muted)"></span>
      </div>
      <div id="ai-gap-report-area"></div>
      <div class="modal-footer">
        <button type="button" class="btn btn-ghost" onclick="closeModal()">关闭</button>
      </div>
    </form>
    `,
    (root) => {
      const form = root.querySelector("#modal-ai-gap-form");
      const topicInput = root.querySelector("#ai-gap-topic");
      const runBtn = root.querySelector("#btn-ai-run-analysis");
      const noteEl = root.querySelector("#ai-gap-status-note");
      const issue = root.querySelector("#ai-gap-error");
      const reportArea = root.querySelector("#ai-gap-report-area");
      const mode = root.querySelector("#gap-mode");
      const summaries = root.querySelector("#gap-summaries");
      const notes = root.querySelector("#gap-notes");
      const pending = root.querySelector("#gap-pending");
      const stop = root.querySelector("#stop-diagnosis");
      const projects = (state.overview.primary?.projects || []).map(p => p.project);
      const refs = new Map(projects.map(p => [p, projectRef(p)]));
      const suggestedSub = g => sub_kb === "__root__" ? "" : (g.sub_kb || (g.kb === kb ? sub_kb : "") || "");
      const destinationLabel = (g, selectedProject) => {
        const suggested = suggestedSub(g);
        if (!suggested) return "";
        if (g.kb === "primary" && !selectedProject) return "建议归入「" + formatSubKbName(suggested) + "」";
        const library = g.kb === "primary" ? getPrimaryProjectObj(selectedProject) : state.overview.theory;
        const known = new Set(library?.sub_kbs?.map(s => s.sub_kb));
        if (known.has(suggested)) return formatSubKbName(suggested);
        const parent = suggested.split("/")[0];
        const target = known.has(parent) ? formatSubKbName(parent) : "根目录";
        return "「" + formatSubKbName(suggested.split("/").pop()) + "」未建，将归入「" + target + "」";
      };
      const projectChoice = (g, idx) => {
        if (g.kb !== "primary") return "";
        // A global diagnosis can cover different projects. Treat model routing as a hint.
        const target = project || (projects.length === 1 ? g.project : "");
        return `<select data-project-for="${idx}" aria-label="核对归属项目">
          <option value="">请选择归属项目</option>
          ${projects.filter(p => !project || p === project).map(p =>
            `<option value="${esc(p)}" ${p === target ? "selected" : ""}>${esc(formatProjectName(p))}${!target && p === g.project ? "（AI 建议）" : ""}</option>`
          ).join("")}</select>`;
      };
      const reviewSettings = () => openSettingsModal("llm", (saved) => {
        // Restore the draft and any unchecked suggestions without sending another request.
        openModal(title, "", body => body.appendChild(form));
        if (saved) {
          issue.classList.add("hidden");
          noteEl.textContent = "模型设置已保存，可以重试诊断。";
        }
        runBtn.focus();
      });

      const renderReport = (rep) => {
        if (!rep) {
          reportArea.innerHTML = "";
          return;
        }
        const gaps = Array.isArray(rep.gaps) ? rep.gaps : [];
        reportArea.innerHTML = `
          <div class="ai-report-card">
            <div class="ai-report-section-head">
              <span>写作与论证建议 ${rep.model ? `<span class="badge badge-neutral">${esc(rep.model)}</span>` : ""}</span>
              <button type="button" class="btn btn-xs btn-ghost" id="btn-ai-copy-advice">复制建议</button>
            </div>
            <div class="gap-coverage">${esc(coverageLabel(rep.coverage))}
              ${rep.coverage?.project_codes ? `<div>${esc(Object.entries(rep.coverage.project_codes)
                .map(([code, name]) => code + " · " + formatProjectName(name)).join("　"))}</div>` : ""}
            </div>
            ${renderMarkdownLite(rep.writing_advice || "（无写作建议内容）")}
            ${
              gaps.length
                ? `
                  <div class="ai-report-section-head" style="margin-top:6px">
                    <span>建议补充的缺口清单（勾选后一键加入「缺口待补清单」）</span>
                  </div>
                  <div class="ai-gap-list">
                    ${gaps
                      .map(
                        (g, idx) => `
                        <label class="ai-gap-pick-row">
                          <input type="checkbox" class="ai-gap-chk" data-idx="${idx}" checked />
                          <div style="flex:1;min-width:0">
                            <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;font-size:12.5px;font-weight:600">
                              <span class="badge ${g.kb === "primary" ? "badge-primary" : "badge-theory"}">${g.kb === "primary" ? "一手" : "理论"}</span>
                              ${suggestedSub(g) ? `<span class="badge badge-neutral" data-gap-target="${idx}"></span>` : ""}
                              <span>${esc(g.title)}</span>
                            </div>
                            ${projectChoice(g, idx)}
                            ${g.note ? `<div style="font-size:12px;color:var(--ink-secondary);margin-top:3px">${esc(g.note)}</div>` : ""}
                          </div>
                        </label>
                      `
                      )
                      .join("")}
                  </div>
                  <div class="gap-import-result" role="status"></div>
                  <div style="display:flex;justify-content:flex-end">
                    <button type="button" class="btn btn-sm btn-secondary" id="btn-ai-import-gaps">将已选缺口加入待补清单</button>
                  </div>
                `
                : `<div style="font-size:12px;color:var(--ink-muted)">本次未识别出新的待补缺口。</div>`
            }
          </div>
        `;

        reportArea.querySelectorAll("[data-gap-target]").forEach(label => {
          const idx = label.dataset.gapTarget;
          const select = reportArea.querySelector(`[data-project-for="${idx}"]`);
          const update = () => { label.textContent = destinationLabel(gaps[idx], select?.value); };
          select?.addEventListener("change", update);
          update();
        });
        reportArea.querySelector("#btn-ai-copy-advice")?.addEventListener("click", () => {
          copyPlainText(rep.writing_advice || "", "写作建议已复制");
        });

        reportArea.querySelector("#btn-ai-import-gaps")?.addEventListener("click", async (ev) => {
          const importBtn = ev.currentTarget;
          if (importBtn.disabled) return;
          const chosen = Array.from(reportArea.querySelectorAll(".ai-gap-chk:checked"));
          if (!chosen.length) {
            fieldIssue(form, new StudioProblem("请至少勾选一条缺口。"));
            return;
          }
          const notice = reportArea.querySelector(".gap-import-result");
          const destination = chk => reportArea.querySelector(`[data-project-for="${chk.dataset.idx}"]`);
          if (chosen.some(c => destination(c) && !destination(c).value)) {
            notice.textContent = "请先为勾选的一手资料建议选择归属项目。";
            return;
          }
          const inputs = reportArea.querySelectorAll(".ai-gap-chk");
          inputs.forEach(chk => {
            chk.disabled = true;
            if (destination(chk)) destination(chk).disabled = true;
          });
          importBtn.disabled = true;
          runBtn.disabled = true;
          importBtn.textContent = "正在加入清单…";
          notice.textContent = "";
          let added = 0;
          let existing = 0;
          let elsewhere = 0;
          try {
            for (const chk of chosen) {
              const idx = Number(chk.dataset.idx);
              const g = gaps[idx];
              const requestedProject = destination(chk)?.value || "";
              const result = await api("/api/gaps", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({
                  kb: g.kb || (kb === "primary" ? "primary" : "theory"),
                  project: requestedProject,
                  project_ref: refs.get(requestedProject),
                  sub_kb: suggestedSub(g),
                  title: g.title, note: g.note || "", source: "ai",
                  suggestion_id: `${rep.id}-${idx}`,
                }),
              });
              const savedProject = result.item?.project || "";
              const otherProject = result.item?.already_added && savedProject !== requestedProject;
              if (otherProject) elsewhere++;
              else if (result.item?.already_added) existing++;
              else added++;
              chk.checked = false;
              chk.dataset.saved = "1";
              const label = reportArea.querySelector(`[data-gap-target="${idx}"]`);
              if (label) label.textContent = formatSubKbName(result.item.sub_kb) || "根目录";
              if (otherProject) {
                if (destination(chk)) destination(chk).value = savedProject;
                const where = savedProject ? `「${formatProjectName(savedProject)}」` : "其他清单";
                chk.closest("label").insertAdjacentHTML("beforeend",
                  `<span class="badge badge-neutral">已在${esc(where)}，未重复加入</span>`);
              } else {
                chk.closest("label").insertAdjacentHTML("beforeend", '<span class="badge badge-success">已加入</span>');
              }
            }
            notice.textContent = `已加入 ${added} 条${existing ? `，已有 ${existing} 条` : ""}${elsewhere ? `，另有 ${elsewhere} 条已在其他项目，归属未变` : ""}。`;
          } catch {
            const confirmed = added + existing + elsewhere;
            notice.textContent = `已确认 ${confirmed} 条，另有 ${chosen.length - confirmed} 条未确认。请检查工作台连接后重试，已加入的建议不会重复添加。`;
          } finally {
            inputs.forEach(chk => {
              chk.disabled = chk.dataset.saved === "1";
              if (destination(chk)) destination(chk).disabled = chk.disabled;
            });
            const remaining = Array.from(inputs).some(chk => !chk.disabled);
            importBtn.disabled = !remaining;
            importBtn.textContent = !remaining ? (elsewhere ? "已核对归属" : "已全部加入") :
              added + existing + elsewhere < chosen.length ? "重试未确认的建议" : "将已选缺口加入待补清单";
            runBtn.disabled = false;
            if (added + existing) await refreshAfterChange("已加入的缺口已保存，请刷新清单。");
          }
        });
      };

      const post = (path, data) => api("/api/ai/analyze-gaps" + path, {
        method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(data),
      });
      function busy(value) {
        for (const control of [runBtn, mode, topicInput, summaries, notes, pending.querySelector("button")]) {
          if (control) control.disabled = value;
        }
        reportArea.inert = value;
        if (!value) stop.classList.add("hidden");
      }
      function showPending(saved) {
        pending.innerHTML = "";
        if (!saved) return;
        pending.innerHTML = `<div class="gap-coverage">
          <strong>上次诊断尚未完成</strong><div>${esc(coverageLabel(saved.coverage))}</div>
          <div>重试会沿用上次的选题和发送范围。重新诊断会从头开始，可能重复计费。</div>
          <details><summary>查看已完成的分析</summary>
            ${saved.analyses.map(a => `<p>${esc(a)}</p>`).join("")}
          </details>
          <button class="btn btn-sm btn-secondary" type="button">重试未完成的步骤</button>
        </div>`;
        pending.querySelector("button").onclick = () => diagnose(saved);
        runBtn.textContent = "重新完整执行";
      }
      async function monitor(taskId) {
        stop.classList.remove("hidden");
        stop.disabled = false;
        stop.onclick = async () => {
          stop.disabled = true;
          try { await stopDiagnosis(taskId); } catch (err) { noteEl.textContent = issueMessage(err); }
        };
        while (form.isConnected) {
          const data = await api(latestUrl + "&task_id=" + encodeURIComponent(taskId));
          if (!form.isConnected) return;
          if (data.task?.status === "running") {
            noteEl.textContent = [data.task.stage_label, data.task.detail].filter(Boolean).join(" · ");
            if (data.task.meta.stopping) stop.disabled = true;
            await new Promise(resolve => setTimeout(resolve, 600));
            continue;
          }
          showPending(data.pending);
          if (!data.task) throw new StudioProblem("请关闭后重新打开诊断窗口，核对保存的进度。");
          if (data.task.status === "error") {
            const err = new StudioProblem(data.task.error);
            err.modelHelp = data.task.meta.model_help;
            throw err;
          }
          latestReport = data.report;
          noteEl.textContent = "刚刚更新";
          runBtn.textContent = "重新 AI 诊断";
          renderReport(latestReport);
          break;
        }
      }
      async function diagnose(retry, existingTask) {
        if (runBtn.disabled) return;
        issue.classList.add("hidden");
        form.querySelector(".field-issue")?.remove();
        busy(true);
        try {
          if (existingTask) return await monitor(existingTask);
          if (retry?.coverage.summaries && !summaries.checked && retry.coverage.remaining_batches) {
            throw new StudioProblem("上次附上了已有摘要。如需继续，请勾选「附上已有 AI 摘要」，或重新发起诊断。");
          }
          if (retry?.coverage.notes && !notes.checked && retry.coverage.remaining_batches) {
            throw new StudioProblem("上次附上了手写备注。如需继续，请先勾选「附上手写备注」，或重新发起诊断。");
          }
          const payload = retry ? {
            ...scope, retry_id: retry.id, mode: retry.coverage.mode,
            summaries: retry.coverage.summaries, notes: retry.coverage.notes,
            research_topic: retry.research_topic,
          } : {
            ...scope, mode: mode.value, research_topic: topicInput.value.trim(),
            summaries: summaries.checked, notes: notes.checked,
          };
          if (!retry) localStorage.setItem(topicKey, payload.research_topic);
          noteEl.textContent = "正在本机核对题录和请求次数…";
          if (originalRef) payload.project_ref = originalRef;
          const preview = await post("/preview", payload);
          if (!form.isConnected || !await confirmDiagnosis(scopeTitle, preview, retry)) {
            noteEl.textContent = "已取消，未发送请求。";
            return;
          }
          if (!form.isConnected) return;
          const response = await post("", {...payload, ticket: preview.ticket, confirmed: true});
          await monitor(response.task_id);
        } catch (err) {
          noteEl.textContent = latestReport ? "下方保留了上次的诊断结果" : "";
          showModelIssue(issue, err, "这次没能完成诊断", reviewSettings);
          runBtn.textContent = pending.textContent.trim() ? "重新完整执行" : "重试诊断";
        } finally {
          busy(false);
        }
      }
      if (latestReport) {
        noteEl.textContent = "已载入上次诊断记录";
        renderReport(latestReport);
      }
      showPending(initial.pending);
      if (initial.task?.status === "running") diagnose(null, initial.task.task_id);
      form.addEventListener("submit", e => {
        e.preventDefault();
        diagnose();
      });
    }
  );
}

function openMoveFileModal(kb, project, rel_path, onMoved=null) {
  const scopedProject =
    kb === "primary"
      ? project ||
        (state.browserScope.kb === "primary" ? state.browserScope.project : "") ||
        state.selectedProject
      : "";
  const projObj = kb === "primary" ? getPrimaryProjectObj(scopedProject) : null;
  if(kb==="primary" && (!projObj || projObj.project!==scopedProject || projObj.read_only))
    return toast("这个项目当前无法移动原件，请核对项目或只读挂载设置。","error");
  const targetProject = kb === "primary" ? scopedProject : "";
  const subList = kb==="theory" ? state.overview?.theory?.sub_kbs || [] : [...(projObj?.sub_kbs || [])];
  if(kb==="primary" && !subList.some(s=>formatSubKbName(s.sub_kb)==="访谈转录"))
    subList.unshift({sub_kb:"01_访谈转录",create:true});
  const current=rel_path.split("/").slice(0,-1).join("/");
  const typeable=kb==="primary" && isTextMaterial(rel_path);
  const listed=kb==="primary" && !onMoved && state.browserFiles?.find(f=>
    f.kb===kb && f.project===targetProject && f.relative_path===rel_path);
  const known=typeable ? (onMoved ? "interview" : listed?.material_kind || "") : "";
  // Existing PDFs do not enter text classification. Use the same project-scoped
  // role as search, including manual overrides and the older folder alias.
  const suggestedOutput=!current && listed?.draft_label ? (projObj.output_sub_kb || "05_阶段学术成果") : "";
  if(suggestedOutput && !subList.some(s=>s.sub_kb===suggestedOutput))
    subList.unshift({sub_kb:suggestedOutput,create:true});
  openModal(
    kb === "primary"
      ? `移动归类到「${formatProjectName(targetProject)}」其他子库`
      : "移动归类到其他子库",
    `
    <form class="modal-form" id="modal-move-form">
      <div style="font-size:12.5px;color:var(--ink-secondary)">
        文件：<code>${esc(rel_path)}</code>
        ${kb === "primary" ? `<div style="margin-top:4px">所属项目：<strong>${esc(formatProjectName(targetProject))}</strong></div>` : ""}
      </div>
      ${suggestedOutput?'<small>根据检索用途，建议归入阶段学术成果。可改选其他子库，确认后才移动原件。</small>':""}
      ${typeable?`<label>材料类型<select name="material_kind">${materialOptions(known,"保留原设置")}</select></label>
        <small>可以只改类型。标为非访谈后不再出现在清洗列表，原有校对历史保留。</small>
        ${!policyFolder(current)?'<div class="rv-line"><button type="button" class="btn btn-sm btn-secondary" data-reclassify>本机识别</button><span role="status" class="review-caption" data-recognition></span></div>':""}`:""}
      <label>
        <span>选择目标子库</span>
        <select name="target_sub_kb">
          <option value="" ${current||typeable?"":"disabled"}>（根目录 / 未归类）</option>
          ${subList.map((s) => `<option value="${esc(s.sub_kb)}" ${s.sub_kb===current?(typeable?"selected":"disabled"):""}
            ${(suggestedOutput ? s.sub_kb===suggestedOutput :
              !current && kb==="primary" && (!known || known==="interview") && formatSubKbName(s.sub_kb)==="访谈转录")?"selected":""}>${esc(formatSubKbName(s.sub_kb))}${s.create?"（新建）":""}</option>`).join("")}
        </select>
      </label>
      <div class="modal-footer">
        <button type="button" class="btn btn-ghost" onclick="closeModal()">取消</button>
        <button type="submit" class="btn btn-primary" id="btn-move-file-submit">确认移动</button>
      </div>
    </form>
    `,
    (root) => {
      const moveForm=root.querySelector("#modal-move-form");
      let ticket=null;
      if(typeable && moveForm.elements?.material_kind){
        const folder=moveForm.elements.target_sub_kb;
        folder.onchange=()=>{folder.dataset.chosen=folder.value;};
        moveForm.elements.material_kind.onchange=()=>{
          const kind=moveForm.elements.material_kind.value;
          const status=moveForm.querySelector("[data-recognition]");
          if(status)status.textContent=kind?"已手动选择「"+materialLabels[kind]+"」":"";
          const paths=(projObj.sub_kbs||[]).map(s=>s.sub_kb);
          folder.innerHTML=filingOptions(kind,paths,folder.dataset.chosen ?? current);
        };
        const detect=moveForm.querySelector("[data-reclassify]");
        if(detect)detect.onclick=async()=>{
          const submit=moveForm.querySelector("[type=submit]");
          const status=moveForm.querySelector("[data-recognition]");
          const type=moveForm.elements.material_kind;
          detect.disabled=submit.disabled=type.disabled=folder.disabled=true;
          status.textContent="正在本机识别…";
          try{
            const fd=new FormData();
            fd.append("project",targetProject);fd.append("rel_path",rel_path);
            const result=await api("/api/file/classify",{method:"POST",body:fd});
            if(!moveForm.isConnected)return;
            const row=result.items[0];
            ticket=row.ticket;
            const paths=(projObj.sub_kbs||[]).map(s=>s.sub_kb);
            type.value=row.kind==="unknown"?"":row.kind;
            type.required=true;
            const suggested=row.suggest_output ? (projObj.output_sub_kb || "05_阶段学术成果") : null;
            folder.innerHTML=filingOptions(type.value,paths,folder.dataset.chosen ?? suggested ?? (type.value?null:current));
            status.textContent=(type.value?"建议选用"+materialLabels[type.value]+"。":"需要你判断。")+row.reasons.join("，");
          }catch(err){status.textContent=issueMessage(err);}
          finally{detect.disabled=submit.disabled=type.disabled=folder.disabled=false;}
        };
      }
      moveForm.addEventListener("submit", async (e) => {
        e.preventDefault();
        const submitBtn = root.querySelector("#btn-move-file-submit");
        if (submitBtn?.disabled) return;
        const target_sub_kb = String(new FormData(e.target).get("target_sub_kb") || "");
        const material_kind=typeable?e.target.elements.material_kind.value:"";
        if (submitBtn) {
          submitBtn.disabled = true;
          submitBtn.textContent = "移动中…";
        }
        try {
          const moved=await api("/api/file/move", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ kb, project: targetProject, project_ref: projObj?.project_ref,
                                   rel_path, target_sub_kb, material_kind, ticket }),
          });
          invalidateFrontendSearchCache();
          closeModal();
          onMoved?.(moved.new_rel_path,material_kind);
          toast(moved.type_only?"已更新材料类型，文件位置未变。":moved.index_preserved?"已归类，检索索引和校对记录已保留。":"已归类，点击同步即可更新检索索引。", "success");
          await refreshAfterChange();
        } catch (err) {
          fieldIssue(e.target, err);
          if (submitBtn && submitBtn.isConnected) {
            submitBtn.disabled = false;
            submitBtn.textContent = "确认移动";
          }
        }
      });
    }
  );
}

function moveGapDrafts(oldProject, newProject = "") {
  if (oldProject === newProject) return;
  for (const [key, draft] of state.quickGapDrafts) {
    const [kb, project, sub] = JSON.parse(key);
    if (kb !== "primary" || project !== oldProject) continue;
    state.quickGapDrafts.delete(key);
    if (newProject) state.quickGapDrafts.set(JSON.stringify([kb, newProject, sub]), draft);
  }
}

function openAddGlobalGapModal() {
  const projects = state.overview.primary.projects || [];
  openModal(
    "记录待补资料缺口",
    `
    <form class="modal-form" id="modal-gap-form">
      <label>
        <span>所属知识库</span>
        <select name="kb" id="mg-kb">
          <option value="theory">理论文献库</option>
          <option value="primary">一手资料库</option>
        </select>
      </label>
      <label id="mg-proj-wrap" class="hidden">
        <span>一手资料项目</span>
        <select name="project" id="mg-proj">
          ${projects.map((p) => `<option value="${esc(p.project)}" ${p.project === state.selectedProject ? "selected" : ""}>${esc(formatProjectName(p.project))}</option>`).join("")}
        </select>
      </label>
      <label>
        <span>所属子库（可选）</span>
        <select name="sub_kb" id="mg-sub"></select>
      </label>
      <label>
        <span>缺失文献 / 缺失一手资料描述</span>
        <input name="title" placeholder="如：缺 2024 年关于片区嵌入机制的 C 刊综述" required />
      </label>
      <label>
        <span>补充说明（可选）</span>
        <textarea name="note" rows="2" placeholder="检索线索、预计访谈对象或需要论证的章节…"></textarea>
      </label>
      <div class="modal-footer">
        <button type="button" class="btn btn-ghost" onclick="closeModal()">取消</button>
        <button type="submit" class="btn btn-primary" id="btn-add-gap-submit">加入待补清单</button>
      </div>
    </form>
    `,
    (root) => {
      const kbSel = root.querySelector("#mg-kb");
      const projWrap = root.querySelector("#mg-proj-wrap");
      const projSel = root.querySelector("#mg-proj");
      const subSel = root.querySelector("#mg-sub");
      function refreshSubOpts() {
        const isP = kbSel.value === "primary";
        projWrap.classList.toggle("hidden", !isP);
        const list = isP
          ? (projects.find((p) => p.project === projSel.value)?.sub_kbs || [])
          : state.overview.theory.sub_kbs;
        subSel.innerHTML =
          `<option value="">（整库级别）</option>` +
          list.map((s) => `<option value="${esc(s.sub_kb)}">${esc(formatSubKbName(s.sub_kb))}</option>`).join("");
      }
      kbSel.addEventListener("change", refreshSubOpts);
      projSel.addEventListener("change", refreshSubOpts);
      refreshSubOpts();

      root.querySelector("#modal-gap-form").addEventListener("submit", async (e) => {
        e.preventDefault();
        const submitBtn = root.querySelector("#btn-add-gap-submit");
        if (submitBtn?.disabled) return;
        const fd = new FormData(e.target);
        const kb = String(fd.get("kb"));
        if (submitBtn) {
          submitBtn.disabled = true;
          submitBtn.textContent = "保存中…";
        }
        try {
          await api("/api/gaps", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              kb,
              project: kb === "primary" ? String(fd.get("project") || "") : "",
              project_ref: kb === "primary" ? projects.find(p=>p.project===projSel.value)?.project_ref : undefined,
              sub_kb: String(fd.get("sub_kb") || ""),
              title: String(fd.get("title") || ""),
              note: String(fd.get("note") || ""),
            }),
          });
          closeModal();
          toast("已添加至待补缺口清单", "success");
          await refreshAfterChange();
        } catch (err) {
          fieldIssue(e.target, err);
          if (submitBtn && submitBtn.isConnected) {
            submitBtn.disabled = false;
            submitBtn.textContent = "加入待补清单";
          }
        }
      });
    }
  );
}

/* =========================================================================
   Sync & Upload Actions
   ========================================================================= */
const _syncBtnBusyDepth = new WeakMap();
const _inflightSyncScopes = new Set();

function findActiveSameSync(kb = "all", project = null) {
  const normProj = project || "";
  return window.SyncJobs?.active(kb, normProj) || (state.tasks.active || []).find(
    (t) =>
      t &&
      t.status === "running" &&
      t.kind === "sync" &&
      (t.meta?.kb || "all") === kb &&
      (t.meta?.project || "") === normProj
  ) || null;
}

async function runSync(kb = "all", project = null, { triggerBtn = null, retryTaskId = "" } = {}) {
  const btn = triggerBtn || null;
  if (btn && btn.disabled) return;

  const scopeKey = `${kb}::${project || ""}`;
  const activeSame = findActiveSameSync(kb, project);
  if (_inflightSyncScopes.has(scopeKey) || activeSame) {
    toast(
      activeSame?.stage === "queued"
        ? "已有相同的同步任务正在排队等待，无需重复点击"
        : "已有相同的同步任务正在进行中，无需重复点击",
      "info"
    );
    return { ok: true, already_running: true, task_id: activeSame?.task_id || "" };
  }

  _inflightSyncScopes.add(scopeKey);
  const taskId = genTaskId("sync");
  const origText = btn ? btn.textContent : "";
  if (btn) {
    const nextDepth = (_syncBtnBusyDepth.get(btn) || 0) + 1;
    _syncBtnBusyDepth.set(btn, nextDepth);
    btn.disabled = true;
    btn.textContent = "正在增量同步…";
  }

  const unsub = subscribeTask(taskId, (task) => {
    if (btn && btn.isConnected && task.status === "running") {
      const pctStr =
        typeof task.percent === "number" && Number.isFinite(task.percent)
          ? ` ${Math.round(task.percent)}%`
          : "";
      btn.textContent = `${task.stage_label || "同步中"}${pctStr}…`;
    }
  });

  try {
    const headers = { "Content-Type": "application/json", "X-Task-Id": taskId };
    const resp = window.SyncJobs
      ? await window.SyncJobs.submit({ kb, project, retryTaskId, taskId, headers })
      : await api("/api/sync", { method: "POST", headers, body: JSON.stringify({ kb, project }) });
    if (resp?.task || resp?.unconfirmed) {
      if (resp.task?.status === "running" && btn?.id === "btn-drawer-sync-now") {
        btn.textContent = "等待同步完成…";
        return {task: await window.SyncJobs.waitFor(resp.task.task_id)};
      }
      return resp;
    }
    // Older servers complete the request inline and return a report.
    if (resp?.already_running) {
      toast(
        resp.message ||
          (resp.stage === "queued"
            ? "已有相同的同步任务正在排队等待，无需重复触发"
            : "已有相同的同步任务正在进行中，无需重复触发"),
        "info"
      );
      return resp;
    }
    invalidateFrontendSearchCache();
    const rep = resp.report || {};
    const added = (rep.theory?.added_count || 0) + (rep.primary?.added_count || 0);
    const updated = (rep.theory?.updated_count || 0) + (rep.primary?.updated_count || 0);
    const deleted = (rep.theory?.deleted_count || 0) + (rep.primary?.deleted_count || 0);
    const batchNote = formatBatchedSummary(rep);
    if (!showTaskIssues(resp)) toast(
      `同步完成，新增 ${added}、更新 ${updated}、清理 ${deleted}${batchNote}`,
      "success"
    );
    await refreshAfterChange();
    return resp;
  } catch (err) {
    if (!getTaskById(taskId)) toast(issueMessage(err), "error");
  } finally {
    _inflightSyncScopes.delete(scopeKey);
    unsub();
    if (btn) {
      const rem = Math.max(0, (_syncBtnBusyDepth.get(btn) || 1) - 1);
      if (rem === 0) {
        _syncBtnBusyDepth.delete(btn);
        if (btn.isConnected) {
          btn.disabled = false;
          if ((btn === $("btn-banner-sync") || btn === $("btn-sync-all")) && state.overview) {
            renderSyncBanner();
          } else {
            btn.textContent = origText;
          }
        }
      } else {
        _syncBtnBusyDepth.set(btn, rem);
      }
    }
  }
}

const materialLabels={interview:"访谈转录",fieldnote:"田野笔记",minutes:"会议纪要",report:"报告与总结",policy:"政策文件",other:"其他材料"};
const materialFolders={interview:"01_访谈转录",fieldnote:"02_田野笔记",minutes:"会议纪要",report:"报告与总结",policy:"03_政策与档案"};
function isTextMaterial(name){
  return /\.(?:txt|md|markdown|docx|srt|vtt|json)$/i.test(name) && !/\.(?:ocr|oxr|snapshot)\.md$/i.test(name);
}
function policyFolder(folder){
  return formatSubKbName(folder).split("/").some(part=>part.trim()==="政策与档案");
}
function materialOptions(kind, placeholder="请选择类型"){
  return '<option value="">'+esc(placeholder)+'</option>'+Object.entries(materialLabels).map(([id,label])=>
    `<option value="${id}" ${id===kind?"selected":""}>${label}</option>`).join("");
}
function recommendedFolder(kind, paths){
  const target=materialFolders[kind];
  if(!target)return "";
  return paths.find(path=>formatSubKbName(path)===formatSubKbName(target)) || target;
}
function filingOptions(kind, paths, chosen){
  const preferred=recommendedFolder(kind,paths);
  if(chosen==null || (kind==="interview" && policyFolder(chosen)))chosen=preferred;
  const options=[...new Set(["",preferred,...paths,chosen])];
  return options.filter(p=>kind!=="interview" || !policyFolder(p)).map(p=>{
    const label=p?formatSubKbName(p)+(paths.includes(p)?"":"（新建）"):"未归类资料";
    return `<option value="${esc(p)}" ${p===chosen?"selected":""}>${esc(label)}</option>`;
  }).join("");
}

// Both import entry points use the same preview. No upload task starts until the
// user approves the per-file decisions. Selecting again invalidates earlier replies.
function openMaterialImport(destination, initialFiles=null) {
  const {project, sub_kb="", autoSync=true}=destination;
  const current=()=>state.overview?.primary?.projects?.find(p=>p.project===project);
  if(!current() || current().read_only)return toast("请先选择可写的一手资料项目。","error");
  const originalRef = current().project_ref;
  const paths=(current().sub_kbs||[]).map(s=>s.sub_kb).filter(Boolean);
  // Empty means all project files. The explicit root is itself a filing choice.
  const fixed=sub_kb==="__root__"?"":sub_kb || null;
  openModal("识别与确认归类 · "+formatProjectName(project),`
    <form class="modal-form rv-form material-import" id="material-import">
      ${initialFiles?"":'<label>选择一份或多份材料<input type="file" multiple id="review-upload" accept=".docx,.txt,.md,.markdown,.srt,.vtt,.json"></label>'}
      <p class="review-caption">本机识别 Word、TXT、Markdown、SRT、VTT 和转写 JSON，不调用 AI。请核对每份材料的类型和子库。只有标为「访谈转录」的文字材料进入清洗列表。</p>
      <div role="status" data-material-status>选择文件后显示建议和判断依据。</div>
      <div data-material-rows></div>
      <div class="modal-footer">
        <button type="button" class="btn btn-ghost" onclick="closeModal()">取消</button>
        <button class="btn btn-primary" type="submit" id="confirm-material-import" disabled>确认导入</button>
      </div>
    </form>`,root=>{
    const form=root.querySelector("#material-import"), status=form.querySelector("[data-material-status]");
    const box=form.querySelector("[data-material-rows]"), confirm=form.querySelector("[type=submit]");
    let files=[], results=[], serial=0, busy=false;
    const update=()=>{
      let pending=0, count=0;
      for(const row of box.querySelectorAll("[data-material-row]")){
        const skip=!row.querySelector("[data-keep]").checked;
        const kind=row.querySelector("[data-material-kind]"), folder=row.querySelector("[data-material-folder]");
        const info=results[Number(row.dataset.materialRow)];
        const manual=kind.value && kind.value!==info.kind;
        const label=row.querySelector(".material-recommendation");
        label.textContent=kind.value ? (manual?"已手动选择":"建议类型")+"「"+materialLabels[kind.value]+"」" : "类型待判断";
        row.querySelector("[data-material-reason]").hidden=!!manual;
        if(!skip){count++;if(!kind.value)pending++;}
        kind.disabled=folder.disabled=skip;
        row.querySelector("[data-policy-note]").hidden=skip || !policyFolder(folder.value);
      }
      const extra=files.length-results.length;
      const more=extra?`，另有 ${extra} 个其他格式文件按原导入流程处理`:"";
      status.textContent=(pending?`还有 ${pending} 份材料需要你选择类型`:`已选择 ${count} 份文字材料`)+more;
      confirm.textContent=autoSync?"确认导入并同步":"确认导入";
      confirm.disabled=busy || !!pending || !(count+extra);
    };
    async function preview(selected){
      const seq=++serial;
      busy=true; confirm.disabled=true; box.innerHTML="";
      form.querySelector(".field-issue")?.remove();
      files=Array.from(selected);
      results=[];
      const texts=files.filter(f=>isTextMaterial(f.name));
      if(!texts.length || (!initialFiles && texts.length!==files.length)){
        status.textContent="请选择 Word、TXT、Markdown、SRT、VTT 或转写 JSON 文件。";return;
      }
      status.textContent=`正在本机识别 ${texts.length} 份材料…`;
      const fd=new FormData();
      fd.append("project",project);
      texts.forEach(f=>fd.append("files",f));
      try{
        const response=await api("/api/file/classify?kb=primary&project="+encodeURIComponent(project),{method:"POST",body:fd});
        if(!form.isConnected || seq!==serial)return;
        if(response.items?.length!==texts.length)throw new StudioProblem("清单已变化，请重新选择文件。");
        results=response.items;
        box.innerHTML=results.map((r,i)=>{
          const kind=r.kind==="unknown"?"":r.kind;
          const suggestion=r.suggest_output ? (current()?.output_sub_kb || "05_阶段学术成果") : null;
          return `<article data-material-row="${i}">
            <label class="inline-check"><input type="checkbox" data-keep checked>
              <strong>${esc(texts[i].name)}</strong></label>
            <div class="material-recommendation"></div>
            <small data-material-reason>${esc(r.reasons.join("，"))}</small>
            <div class="rv-pair">
              <label>材料类型<select data-material-kind>${materialOptions(kind)}</select></label>
              <label>归入子库<select data-material-folder ${i===0?'id="review-upload-folder"':""}>${filingOptions(kind,paths,fixed ?? suggestion)}</select></label>
            </div>
            <small data-policy-note hidden>归入「政策与档案」后会被视为已核验的参考资料，请确认已有依据。</small>
          </article>`;
        }).join("");
        busy=false;update();
      }catch(err){
        if(form.isConnected && seq===serial){
          status.textContent="识别未完成，尚未导入。";
          fieldIssue(form,err);
          const retry=document.createElement("button");
          retry.type="button";retry.textContent="重试识别";retry.className="btn btn-secondary";
          retry.onclick=()=>preview(files);box.append(retry);
        }
      }
    }
    box.onchange=e=>{
      if(e.target.hasAttribute("data-material-folder"))e.target.dataset.chosen=e.target.value;
      if(e.target.hasAttribute("data-material-kind")){
        const kind=e.target.value, folder=e.target.closest("article").querySelector("[data-material-folder]");
        folder.innerHTML=filingOptions(kind,paths,folder.dataset.chosen ?? fixed);
      }
      update();
    };
    form.onsubmit=e=>{
      e.preventDefault();
      if(busy || confirm.disabled)return;
      if(!current() || current().read_only || state.selectedProject!==project || current().project_ref!==originalRef)
        return fieldIssue(form,new StudioProblem("当前项目已变化，请重新选择文件。"));
      const kept=[],decisions=[];
      let i=0;
      for(const file of files){
        if(!isTextMaterial(file.name)){
          kept.push(file);
          if(!/\.ris$/i.test(file.name))decisions.push(null);
          continue;
        }
        const row=box.querySelector(`[data-material-row="${i}"]`), info=results[i++];
        if(!row.querySelector("[data-keep]").checked)continue;
        const kind=row.querySelector("[data-material-kind]").value;
        if(!kind)return;
        kept.push(file);
        decisions.push({kind,sub_kb:row.querySelector("[data-material-folder]").value,ticket:info.ticket});
      }
      if(!kept.length)return;
      busy=true;confirm.disabled=true;closeModal();
      uploadFiles(kept,{...destination,decisions,project_ref:originalRef});
    };
    if(initialFiles)preview(initialFiles);
    else form.querySelector("#review-upload").onchange=e=>preview(e.target.files);
  },{wide:true});
}

async function uploadFiles(fileList, destination=null) {
  if (!fileList || !fileList.length) return;
  const originalScope = state.browserScope;
  const allFiles = Array.from(fileList);
  const risFiles = allFiles.filter((f) => /\.ris$/i.test(f.name));
  const docFiles = allFiles.filter((f) => !/\.ris$/i.test(f.name));

  if (docFiles.length) {
    const { kb, project, sub_kb } = destination || state.browserScope;
    const autoSync = destination ? destination.autoSync : $("chk-auto-sync").checked;
    const fd = new FormData();
    fd.append("kb", kb);
    fd.append("project", project);
    const ref = destination?.project_ref ?? projectRef(project);
    if (kb === "primary" && ref) fd.append("project_ref", ref);
    const folder = sub_kb === "__root__" ? "" : (sub_kb || "");
    if (!destination && kb==="primary" && docFiles.some(f=>isTextMaterial(f.name))) {
      openMaterialImport({kb,project,sub_kb,autoSync},allFiles);
      return;
    }
    if(destination?.decisions){
      fd.append("classifications",JSON.stringify(destination.decisions));
      fd.append("confirmed","true");
    }
    fd.append("sub_kb", folder);
    fd.append("auto_sync", autoSync ? "true" : "false");
    let totalBytes = 0;
    for (const f of docFiles) {
      fd.append("files", f);
      totalBytes += Number(f.size || 0);
    }

    const taskId = genTaskId("upload");
    state.tasks.lastUploadTaskId = taskId;
    const uploadMaxPct = autoSync ? 25 : 85;
    const baseSteps = [
      { id: "upload", label: "上传文件", status: "active" },
      { id: "save", label: "写入目录", status: "pending" },
      ...(autoSync
        ? [
            { id: "parse", label: "解析提取", status: "pending" },
            { id: "embed", label: "向量入库", status: "pending" },
          ]
        : []),
    ];
    setClientTaskState(taskId, {
      kind: "file_upload",
      title: `导入 ${docFiles.length} 个文献文件`,
      stage_label: "上传文件中",
      percent: 1,
      detail: `准备上传 ${docFiles.length} 个文件（${formatBytes(totalBytes)}）`,
      steps: baseSteps,
      show_in_dock: true,
    });

    try {
      const resp = await xhrPostFormData("/api/file/upload", fd, taskId, (evt) => {
        if (evt.lengthComputable && evt.total > 0) {
          const ratio = evt.loaded / evt.total;
          const pct = Math.min(uploadMaxPct, Math.max(1, ratio * uploadMaxPct));
          const uploadDone = ratio >= 1;
          setClientTaskState(taskId, {
            kind: "file_upload",
            title: `导入 ${docFiles.length} 个文献文件`,
            stage_label: uploadDone ? (autoSync ? "解析与向量入库中" : "服务端保存中") : "上传文件至工作区",
            percent: Math.round(pct * 10) / 10,
            detail: uploadDone
              ? `上传完成（${formatBytes(evt.total)}），正在保存并解析…`
              : `已传输 ${formatBytes(evt.loaded)} / ${formatBytes(evt.total)}`,
            steps: uploadDone
              ? baseSteps.map((s) =>
                  s.id === "upload" ? { ...s, status: "done" } : s.id === "save" ? { ...s, status: "active" } : s
                )
              : baseSteps,
            show_in_dock: true,
          });
        }
      });
      invalidateFrontendSearchCache();
      const batchNote = formatBatchedSummary(resp.sync_report);
      const duplicates = resp.skipped_duplicates?.length || 0;
      const msg =
        `成功导入 ${resp.saved.length} 个文件` +
        (duplicates ? `，同一目录已有 ${duplicates} 份，已跳过` : "") +
        (resp.rejected.length ? `，跳过 ${resp.rejected.length} 个不支持格式` : "") +
        batchNote;
      if (!showTaskIssues(resp)) toast(msg, resp.saved.length || duplicates ? "success" : "error");
      if(destination?.onSaved && resp.interviews?.length)destination.onSaved(resp.interviews[0]);
      await refreshAfterChange();
    } catch (err) {
      setClientTaskState(taskId, {
        kind: "file_upload",
        title: `导入 ${docFiles.length} 个文献文件`,
        status: "error",
        stage_label: "导入失败",
        error: issueMessage(err),
        show_in_dock: true,
      });
    }
  }

  if (risFiles.length) {
    if (risFiles.length > 1) {
      toast(`检测到 ${risFiles.length} 个 .ris 文件，将优先预览第一个：${risFiles[0].name}`);
    }
    if (state.browserScope !== originalScope ||
        (destination && (destination.kb !== originalScope.kb || destination.project !== originalScope.project))) {
      toast("导入位置已切换，请在目标子库重新选择 RIS 文件。","error");
      return;
    }
    openRisImportModal(risFiles[0]);
  }
}

/* =========================================================================
   Global Search Palette (Top-Left 🔍 / ⌘K)
   ========================================================================= */
async function ensureAllFilesLoaded() {
  if (Array.isArray(state.allFilesCache)) {
    return state.allFilesCache;
  }
  const epoch = state.filesCacheEpoch;
  const resp = await api("/api/files?kb=all");
  if (epoch !== state.filesCacheEpoch) return state.allFilesCache || [];
  state.allFilesCache = resp.files || [];
  return state.allFilesCache;
}

function closeGlobalSearchPalette() {
  state.gsearch.open = false;
  state.gsearch.abort?.abort();
  state.gsearch.fulltextReqSeq = (state.gsearch.fulltextReqSeq || 0) + 1;
  state.gsearch.loadingFulltext = false;
  const gbar = $("gsearch-progress-bar");
  if (gbar) {
    gbar.classList.add("hidden");
    gbar.textContent = "";
  }
  $("global-search-backdrop")?.classList.add("hidden");
}

async function openGlobalSearchPalette() {
  const backdrop = $("global-search-backdrop");
  const input = $("global-search-input");
  if (!backdrop || !input) return;

  state.gsearch.open = true;
  state.gsearch.activeIdx = 0;
  backdrop.classList.remove("hidden");
  input.focus();
  input.select();
  renderGlobalSearchResults();

  if (!Array.isArray(state.allFilesCache)) {
    try {
      await ensureAllFilesLoaded();
      if (state.gsearch.open) renderGlobalSearchResults();
    } catch {
      // Keep UI responsive with overview/sub-KBs even if file listing fails
    }
  }
}

function globalSearchExcerpt(text, query) {
  const value = String(text || "").replace(/\s+/g, " ");
  const position = value.toLowerCase().indexOf(query.toLowerCase());
  const start = Math.max(0, position - 44);
  return (start ? "…" : "") + value.slice(start, start + 140);
}

function _buildGlobalSearchItems(rawQuery) {
  const q = rawQuery.trim();
  const tokens = q ? q.toLowerCase().split(/\s+/).filter(Boolean) : [];
  const matchesTokens = (text) => {
    if (!tokens.length) return true;
    const hay = String(text || "").toLowerCase();
    return tokens.every((t) => hay.includes(t));
  };

  const groups = [];
  const flatItems = [];
  const addGroup = (label, rows) => {
    if (!rows.length) return;
    const startIdx = flatItems.length;
    flatItems.push(...rows);
    groups.push({ label, rows, startIdx });
  };

  // 1. Fulltext search hits (if already queried for this exact string)
  if (q && state.gsearch.fulltextQuery === q && Array.isArray(state.gsearch.fulltextHits)) {
    const hitRows = state.gsearch.fulltextHits.map((h) => {
      const hasRerank = h.rerank_score !== null && h.rerank_score !== undefined;
      const pct = hasRerank ? `${(h.rerank_score * 100).toFixed(0)}%` : "";
      const scope =
        h.kb === "theory"
          ? `理论 · ${formatSubKbName(h.topic) || "根目录"}`
          : `一手 · ${formatProjectName(h.project)}${h.sub_kb ? ` / ${formatSubKbName(h.sub_kb)}` : ""}`;
      return {
        kind: "hit",
        title: h.title || h.relative_path,
        meta: `${h.review_stale ? updatedTranscriptNotice+" · " : ""}${scope}${h.citations?.length ? " · 含已核实引文" : ""}${h.review_version ? " · 忠实校对稿" : ""}${h.location ? ` · ${h.location}` : ""}`,
        excerpt: globalSearchExcerpt(h.content, q),
        badge: pct ? `相关 ${pct}` : "全文命中",
        badgeClass: "badge-success",
        payload: {...h, phrase: q},
      };
    });
    if (hitRows.length) {
      addGroup("跨双库全文命中", hitRows);
    } else {
      addGroup("跨双库全文命中", [
        {
          kind: "workbench",
          title: `未找到「${q}」的原文片段，请在「文献与资料检索」调整条件`,
          meta: "可切换语义/关键词模式或按标签精确筛选",
          badge: "检索台",
          badgeClass: "badge-neutral",
          payload: { query: q },
        },
      ]);
    }
  }

  // 2. Quick action row for non-empty query
  if (q) {
    const actionRows = [];
    if (state.gsearch.fulltextQuery !== q) {
      actionRows.push({
        kind: "fulltext",
        title: state.gsearch.loadingFulltext
          ? `正在跨双库全文检索「${q}」…`
          : `跨双库全文检索「${q}」`,
        meta: "在理论文献库与所有一手资料库中做语义 + 关键词检索",
        badge: "回车 / 点击",
        badgeClass: "badge-theory",
        payload: { query: q },
      });
    }
    actionRows.push({
      kind: "workbench",
      title: `在「文献与资料检索」中检索「${q}」`,
      meta: "打开完整双库检索视图，支持按项目、标签与精确短语筛选",
      badge: "工作台",
      badgeClass: "badge-neutral",
      payload: { query: q },
    });
    addGroup("跨双库检索动作", actionRows);
  }

  // 3. Matching Files across both KBs
  const files = state.allFilesCache || [];
  const fileMatches = files
    .filter((f) =>
      matchesTokens(
        `${f.title} ${f.filename} ${f.relative_path || ""} ${f.author || ""} ${f.author_or_role || ""} ${f.year_or_date} ${(f.tags || []).join(" ")} ${f.note} ${f.project}`
      )
    )
    .slice(0, q ? 12 : 8)
    .map((f) => {
      const scope =
        f.kb === "theory"
          ? `理论 · ${formatSubKbName(f.sub_kb) || "根目录"}`
          : `一手 · ${formatProjectName(f.project)}${f.sub_kb ? ` / ${formatSubKbName(f.sub_kb)}` : ""}`;
      const extra = [f.draft_label, f.author || f.author_or_role, f.year_or_date,
        (f.tags || []).filter(t => t !== f.draft_label).slice(0, 3).join("、")]
        .filter(Boolean)
        .join(" · ");
      return {
        kind: "file",
        title: f.title || f.filename,
        meta: `${scope}${extra ? ` · ${extra}` : ""}`,
        badge: f.kb === "theory" ? "理论" : "一手",
        badgeClass: f.kb === "theory" ? "badge-theory" : "badge-primary",
        payload: f,
      };
    });
  addGroup(q ? "匹配文献与资料" : "快速打开文献", fileMatches);

  // 4. Matching Sub-KBs & Projects
  const ov = state.overview;
  if (ov) {
    const scopeMatches = [];
    for (const s of ov.theory.sub_kbs || []) {
      const sDisplay = formatSubKbName(s.sub_kb);
      if (matchesTokens(`理论 ${s.sub_kb} ${sDisplay} ${s.description || ""}`)) {
        scopeMatches.push({
          kind: "scope",
          title: sDisplay,
          meta: `理论文献库 · ${s.file_count} 份${s.description ? ` · ${s.description}` : ""}`,
          badge: "理论子库",
          badgeClass: "badge-theory",
          payload: { kb: "theory", project: "", sub_kb: s.sub_kb },
        });
      }
    }
    for (const p of ov.primary.projects || []) {
      const pName = formatProjectName(p.project);
      if (matchesTokens(`一手 ${p.project} ${pName}`)) {
        scopeMatches.push({
          kind: "scope",
          title: `${pName}（全部一手资料）`,
          meta: `一手资料项目 · ${p.file_count} 份`,
          badge: "项目",
          badgeClass: "badge-primary",
          payload: { kb: "primary", project: p.project, sub_kb: "" },
        });
      }
      for (const s of p.sub_kbs || []) {
        const sDisplay = formatSubKbName(s.sub_kb);
        if (matchesTokens(`一手 ${pName} ${s.sub_kb} ${sDisplay} ${s.description || ""}`)) {
          scopeMatches.push({
            kind: "scope",
            title: `${pName} / ${sDisplay}`,
            meta: `一手子库 · ${s.file_count} 份`,
            badge: "一手子库",
            badgeClass: "badge-primary",
            payload: { kb: "primary", project: p.project, sub_kb: s.sub_kb },
          });
        }
      }
    }
    addGroup(q ? "匹配子库与项目" : "子库快速跳转", scopeMatches.slice(0, q ? 8 : 6));
  }

  // 5. Open Gaps
  if (q && Array.isArray(state.allOpenGaps)) {
    const gapMatches = state.allOpenGaps
      .filter((g) => matchesTokens(`${g.title} ${g.sub_kb} ${g.project} ${g.note}`))
      .slice(0, 5)
      .map((g) => ({
        kind: "gap",
        title: g.title,
        meta:
          g.kb === "theory"
            ? `理论缺口 · ${formatSubKbName(g.sub_kb) || "全局"}`
            : `一手缺口 · ${formatProjectName(g.project)}${g.sub_kb ? ` / ${formatSubKbName(g.sub_kb)}` : ""}`,
        badge: "缺口",
        badgeClass: "badge-warn",
        payload: g,
      }));
    addGroup("待补文献缺口", gapMatches);
  }

  return { groups, flatItems };
}

function renderGlobalSearchResults() {
  const box = $("global-search-results");
  const input = $("global-search-input");
  if (!box || !input) return;

  const q = input.value.trim();
  const { groups, flatItems } = _buildGlobalSearchItems(q);
  state.gsearch.items = flatItems;
  if (state.gsearch.activeIdx >= flatItems.length) {
    state.gsearch.activeIdx = 0;
  }

  if (!flatItems.length) {
    box.innerHTML = `<div class="empty-state" style="padding:20px">未找到匹配的文献、子库或待补缺口，试试点击右侧「跨双库全文检索」。</div>`;
    return;
  }

  box.innerHTML = groups
    .map((g) => {
      const itemsHtml = g.rows
        .map((item, offset) => {
          const idx = g.startIdx + offset;
          const isActive = idx === state.gsearch.activeIdx;
          return `
            <button type="button" class="gsearch-item ${isActive ? "active" : ""}" data-gs-idx="${idx}">
              <div class="gsearch-item-main">
                <div class="gsearch-item-title">${esc(item.title)}</div>
                <div class="gsearch-item-meta">${esc(item.meta)}</div>
                ${item.excerpt ? `<div class="gsearch-excerpt">${esc(item.excerpt)}</div>` : ""}
              </div>
              <span class="badge ${esc(item.badgeClass || "badge-neutral")}">${esc(item.badge)}</span>
            </button>
          `;
        })
        .join("");
      return `<div class="gsearch-group-label">${esc(g.label)}</div>${itemsHtml}`;
    })
    .join("");

  box.querySelectorAll(".gsearch-item").forEach((el) => {
    el.addEventListener("click", () => {
      executeGlobalSearchItem(Number(el.dataset.gsIdx));
    });
  });

  const activeEl = box.querySelector(".gsearch-item.active");
  if (activeEl) {
    activeEl.scrollIntoView({ block: "nearest" });
  }
}

async function runGlobalFulltextSearch() {
  const input = $("global-search-input");
  const q = input ? input.value.trim() : "";
  if (!q) {
    toast("请输入要检索的关键词或问题", "error");
    return;
  }
  state.gsearch.abort?.abort();
  const controller = typeof AbortController === "function" ? new AbortController() : {abort() {}};
  state.gsearch.abort = controller;
  const reqSeq = ++state.gsearch.fulltextReqSeq;
  const gbar = $("gsearch-progress-bar");
  const taskId = genTaskId("gsearch");
  state.gsearch.loadingFulltext = true;
  state.gsearch.fulltextQuery = "";
  renderGlobalSearchResults();

  if (gbar) {
    gbar.classList.remove("hidden");
    gbar.textContent = "● 正在执行跨双库混合检索…";
  }
  const unsub = subscribeTask(taskId, (task) => {
    if (!gbar || !state.gsearch.open || reqSeq !== state.gsearch.fulltextReqSeq) return;
    if (task.status === "running") {
      gbar.classList.remove("hidden");
      gbar.textContent = `● ${task.stage_label || "检索中"}${task.detail ? `：${task.detail}` : ""}`;
    }
  });

  try {
    const resp = await api("/api/search", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Task-Id": taskId },
      body: JSON.stringify({
        kb: "all",
        progressive: true,
        query: q,
        mode: "hybrid",
        top_k: 8,
        rerank: Boolean(state.overview?.reranker?.enabled ?? true),
      }),
      signal: controller.signal,
    }, (initial) => {
      if (reqSeq !== state.gsearch.fulltextReqSeq) return;
      state.gsearch.fulltextQuery = q;
      state.gsearch.fulltextHits = initial.hits;
      state.gsearch.activeIdx = 0;
      renderGlobalSearchResults();
      if (gbar) gbar.textContent = "已显示初筛结果，正在本机精排…";
    });
    if (reqSeq !== state.gsearch.fulltextReqSeq) return;
    state.gsearch.fulltextQuery = q;
    state.gsearch.fulltextHits = resp.hits || [];
    state.gsearch.activeIdx = 0;
    if (gbar) {
      if (resp.timing_ms) {
        const tm = resp.timing_ms;
        gbar.classList.remove("hidden");
        gbar.textContent = `已找到 ${resp.count ?? (resp.hits || []).length} 条相关内容` +
          (resp.drafts_excluded ? " · 已排除旧稿及疑似稿件" : "") +
          (tm.leading_prompts ? " · 仅列问题的片段已后移" : "");
        gbar.title = `耗时 ${formatDuration(tm.total_ms)}`;
      } else {
        gbar.classList.add("hidden");
        gbar.textContent = "";
      }
    }
  } catch (err) {
    if (reqSeq !== state.gsearch.fulltextReqSeq) return;
    if (gbar) {
      gbar.classList.remove("hidden");
      gbar.textContent = (state.gsearch.fulltextQuery === q ? "已保留初筛结果。" : "") + searchFailure(err);
    }
  } finally {
    unsub();
    if (reqSeq === state.gsearch.fulltextReqSeq) {
      state.gsearch.loadingFulltext = false;
      if (state.gsearch.open) renderGlobalSearchResults();
    }
  }
}

async function executeGlobalSearchItem(idx) {
  const item = state.gsearch.items[idx];
  if (!item) return;

  if (item.kind === "fulltext") {
    await runGlobalFulltextSearch();
    return;
  }

  closeGlobalSearchPalette();

  if (item.kind === "file") {
    const f = item.payload;
    const relPath = f.relative_path || f.rel_path;
    const loading = openBrowserScope(f.kb, f.project || "", f.sub_kb || "__root__");
    const scope = state.browserScope;
    await loading;
    if (state.activeView !== "browser" || scope !== state.browserScope || scope.kb !== f.kb ||
        scope.project !== (f.project || "") || !state.loadedBrowserScope) return;
    await openDocDrawer(f.kb, f.project || "", relPath, "preview");
  } else if (item.kind === "scope") {
    const s = item.payload;
    await openBrowserScope(s.kb, s.project || "", s.sub_kb || "");
  } else if (item.kind === "gap") {
    const g = item.payload;
    if (g.sub_kb) {
      // A diagnostic can suggest a folder that does not exist yet.
      const library = g.kb === "primary" ? getPrimaryProjectObj(g.project) : state.overview?.theory;
      const known = library?.sub_kbs?.some(s => s.sub_kb === g.sub_kb);
      await openBrowserScope(g.kb, g.project || "", known ? g.sub_kb : "");
      if (state.activeView === "browser" && state.browserScope.kb === g.kb &&
          state.browserScope.project === (g.project || "")) {
        $("browser-gap-list")?.querySelector(`[data-gap-id="${Number(g.id)}"]`)?.scrollIntoView({block:"center"});
      }
    } else {
      if (g.kb === "primary" && g.project) {
        selectPrimaryProject(g.project, { recordHistory: false });
      }
      switchView("dashboard");
    }
  } else if (item.kind === "hit") {
    const h = item.payload;
    await openHit(h);
  } else if (item.kind === "workbench") {
    state.searchKb = "all";
    switchView("search");
    $("search-query-input").value = item.payload.query || "";
    if ($("search-query-input").value.trim()) {
      await runSearch();
    }
  }
}

/* =========================================================================
   Event Wiring
   ========================================================================= */
function wireEvents() {
  $("btn-nav-back")?.addEventListener("click", () => navigateHistory(-1));
  $("btn-nav-forward")?.addEventListener("click", () => navigateHistory(1));
  $("btn-global-search")?.addEventListener("click", openGlobalSearchPalette);

  $("nav-dashboard").addEventListener("click", () => switchView("dashboard"));
  $("nav-search").addEventListener("click", () => switchView("search"));
  $("nav-cleaning")?.addEventListener("click", () => switchView("cleaning"));

  $("dismiss-pending")?.addEventListener("click", () => {
    const s = state.overview.summary;
    state.hiddenReminder = state.reminderKey || `${s.pending_sync_count}:${s.warning_count}`;
    $("pending-banner").classList.add("hidden");
  });
  $("dismiss-offline")?.addEventListener("click", () => {
    state.offlineDismissed = true;
    $("offline-notice").classList.add("hidden");
  });
  $("btn-check-connection")?.addEventListener("click", async e => {
    const btn = e.currentTarget;
    btn.disabled = true;
    try {
      if (await refreshTasksOnce()) await refreshOverview();
    } catch {
      refreshIssue("已连接工作台，请重新刷新资料列表。");
    } finally {
      btn.disabled = false;
    }
  });
  $("btn-sync-all").addEventListener("click", () =>
    window.SyncJobs?.active("all")
      ? showNotificationCenter(true)
      : runSync("all", null, { triggerBtn: $("btn-sync-all") })
  );
  $("btn-open-settings")?.addEventListener("click", () => openSettingsModal("clipper"));
  const notifications = $("notification-center");
  const notifyButton = $("btn-notifications");
  notifyButton.addEventListener("click", () => showNotificationCenter(notifications.classList.contains("hidden")));
  $("btn-close-notifications").addEventListener("click", () => {
    showNotificationCenter(false);
    notifyButton.focus();
  });
  document.addEventListener("pointerdown", e => {
    if (!notifications.classList.contains("hidden") && !notifications.contains(e.target) && !notifyButton.contains(e.target)) {
      showNotificationCenter(false);
    }
  });
  $("btn-banner-sync").addEventListener("click", async () => {
    const btn = $("btn-banner-sync");
    if (btn?.dataset?.mode === "ocr") return showNotificationCenter(true);
    try {
      await openWarningFilesView();
    } catch (err) {
      toast(issueMessage(err), "error");
    }
  });
  $("btn-refresh-all").addEventListener("click", async (e) => {
    const btn = e.currentTarget;
    if (!btn || btn.disabled) return;
    const origText = btn.textContent;
    btn.disabled = true;
    btn.textContent = "刷新中…";
    try {
      await refreshOverview();
      const s = state.overview?.summary || {};
      let msg = "盘点已刷新：当前双库均已是最新";
      if (s.pending_sync_count > 0) {
        msg = `盘点已刷新：发现 ${s.pending_sync_count} 处本地文件变动待同步`;
      } else if (s.warning_count > 0) {
        msg = ocrNotice(s)?.text || `盘点已刷新：当前有 ${s.warning_count} 份资料需要检查`;
      }
      toast(msg, s.pending_sync_count > 0 ? "info" : "success", 3000);
    } catch (err) {
      refreshIssue("盘点没有更新，页面仍显示上次的数据。请确认工作台正在运行后再刷新。");
    } finally {
      btn.disabled = false;
      btn.textContent = origText;
    }
  });
  $("btn-dash-ai-analyze")?.addEventListener("click", () =>
    openAiGapAnalysisModal({ kb: "all", project: "", sub_kb: "" })
  );
  $("btn-browser-ai-analyze")?.addEventListener("click", () => {
    const { kb, project, sub_kb } = state.browserScope;
    openAiGapAnalysisModal({
      kb,
      project: kb === "primary" ? project : "",
      sub_kb,
    });
  });
  $("btn-batch-ocr")?.addEventListener("click", openBatchLocalOcr);
  $("btn-batch-summary")?.addEventListener("click", openBatchSummary);
  $("btn-dash-add-gap").addEventListener("click", openAddGlobalGapModal);

  const closeProjectMenu = () => {
    const pop = $("project-menu-popover");
    const trigger = $("btn-project-menu");
    if (pop) pop.classList.add("hidden");
    if (trigger) trigger.setAttribute("aria-expanded", "false");
  };

  $("btn-project-menu")?.addEventListener("click", (e) => {
    e.stopPropagation();
    const pop = $("project-menu-popover");
    const trigger = $("btn-project-menu");
    if (!pop) return;
    const willOpen = pop.classList.contains("hidden");
    pop.classList.toggle("hidden", !willOpen);
    if (trigger) trigger.setAttribute("aria-expanded", willOpen ? "true" : "false");
  });

  document.addEventListener("click", (e) => {
    const wrap = document.querySelector(".project-menu-wrap");
    if (wrap && !wrap.contains(e.target)) {
      closeProjectMenu();
    }
  });

  $("btn-new-theory-subkb").addEventListener("click", () => openCreateSubKbModal("theory", ""));
  $("btn-new-project").addEventListener("click", () => {
    closeProjectMenu();
    openCreateProjectModal();
  });
  $("btn-mount-project").addEventListener("click", () => {
    closeProjectMenu();
    openMountProjectModal();
  });
  $("btn-rename-project")?.addEventListener("click", () => {
    closeProjectMenu();
    openRenameProjectModal();
  });
  $("btn-delete-project")?.addEventListener("click", () => {
    closeProjectMenu();
    openDeleteProjectModal();
  });
  $("btn-new-primary-subkb").addEventListener("click", () => {
    const activeProject =
      state.activeView === "browser" && state.browserScope.kb === "primary" && state.browserScope.project
        ? state.browserScope.project
        : state.selectedProject;
    openCreateSubKbModal("primary", activeProject);
  });

  $("primary-project-select").addEventListener("change", (e) => {
    selectPrimaryProject(e.target.value);
  });

  // Dashboard gap filter
  $("dash-gap-filter").querySelectorAll(".tab-btn").forEach((b) => {
    b.addEventListener("click", () => {
      state.dashGapFilter = b.dataset.filter;
      $("dash-gap-filter").querySelectorAll(".tab-btn").forEach((x) => x.classList.toggle("active", x === b));
      renderDashboardGaps();
    });
  });

  // Browser view actions
  const setBrowserMoreOpen = (open) => {
    const next = Boolean(open);
    state.browserMoreOpen = next;
    const menu = $("browser-more-menu");
    const btn = $("browser-more-btn");
    if (!menu || !btn) return;
    menu.classList?.toggle("hidden", !next);
    btn.setAttribute?.("aria-expanded", String(next));
  };
  $("browser-more-btn")?.addEventListener?.("click", (e) => {
    e.stopPropagation();
    setBrowserMoreOpen(!state.browserMoreOpen);
  });
  document.addEventListener("click", (e) => {
    if (state.browserMoreOpen && !e.target?.closest?.("#browser-more-wrap")) {
      setBrowserMoreOpen(false);
    }
  });
  $("btn-rename-subkb").addEventListener("click", async (e) => {
    setBrowserMoreOpen(false);
    const btn = e.currentTarget;
    if (btn.disabled) return;
    const { kb, project, sub_kb } = state.browserScope;
    const originalRef = projectRef(project);
    const next = await confirmAction("重命名子库", "请填写新名称。二级子库使用上级名称和斜线分隔。", "保存名称", sub_kb);
    const trimmed = next ? next.trim() : "";
    if (!trimmed || trimmed === sub_kb) return;
    btn.disabled = true;
    try {
      await api("/api/subkb/rename", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ kb, project, project_ref: originalRef, old_sub_kb: sub_kb, new_sub_kb: trimmed }),
      });
      updateNavHistoryForSubKbRename(kb, project, sub_kb, trimmed);
      invalidateFrontendSearchCache();
      toast(`已重命名为：${trimmed}`, "success");
      if (!await refreshAfterChange()) return;
      await openBrowserScope(kb, project, trimmed);
    } catch (err) {
      toast(issueMessage(err), "error");
    } finally {
      btn.disabled = false;
    }
  });
  $("btn-delete-subkb").addEventListener("click", async (e) => {
    setBrowserMoreOpen(false);
    const btn = e.currentTarget;
    if (btn.disabled) return;
    const { kb, project, sub_kb } = state.browserScope;
    const originalRef = projectRef(project);
    const subLabel = formatSubKbName(sub_kb);
    if (!await confirmAction("删除空子库", `确定删除「${subLabel}」？有资料的子库不会被删除。`, "删除空子库")) return;
    btn.disabled = true;
    try {
      await api("/api/subkb/delete", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ kb, project, project_ref: originalRef, sub_kb }),
      });
      pruneNavHistoryForSubKbDelete(kb, project, sub_kb);
      invalidateFrontendSearchCache();
      toast(`已删除子库：${subLabel}`, "success");
      if (!await refreshAfterChange()) return;
      await openBrowserScope(kb, project, "");
    } catch (err) {
      toast(issueMessage(err), "error");
    } finally {
      btn.disabled = false;
    }
  });
  $("btn-open-finder").addEventListener("click", async (e) => {
    const btn = e.currentTarget;
    if (btn.disabled) return;
    const { kb, project, sub_kb } = state.browserScope;
    btn.disabled = true;
    try {
      await api("/api/file/reveal", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ kb, project, sub_kb: sub_kb === "__root__" ? "" : sub_kb, mode: "open" }),
      });
    } catch (err) {
      toast(issueMessage(err), "error");
    } finally {
      btn.disabled = false;
    }
  });

  // Quick gap form in browser view
  $("input-quick-gap-title").addEventListener("input", e => {
    const key = state.quickGapScope;
    if (e.target.value) state.quickGapDrafts.set(key, e.target.value);
    else state.quickGapDrafts.delete(key);
  });
  $("form-quick-gap").addEventListener("submit", async (e) => {
    e.preventDefault();
    const form = e.currentTarget;
    const submitBtn = form.querySelector('button[type="submit"]');
    if (submitBtn?.disabled) return;
    const input = $("input-quick-gap-title");
    const title = input.value.trim();
    if (!title) return;
    const { kb, project, sub_kb } = state.browserScope;
    const key = JSON.stringify([kb, project, sub_kb]);
    if (state.quickGapScope !== key || (kb === "primary" && !project)) return;
    if (submitBtn) submitBtn.disabled = true;
    try {
      await api("/api/gaps", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          kb,
          project: kb === "primary" ? project : "",
          project_ref: projectRef(project),
          sub_kb: sub_kb === "__root__" ? "" : sub_kb,
          title,
        }),
      });
      if (state.quickGapDrafts.get(key)?.trim() === title) state.quickGapDrafts.delete(key);
      if (state.quickGapScope === key && input.value.trim() === title) input.value = "";
      if (await refreshAfterChange("缺口已记录，清单还没有刷新。")) toast("已记录缺口条目", "success");
    } catch (err) {
      toast(issueMessage(err), "error");
    } finally {
      if (submitBtn) submitBtn.disabled = false;
    }
  });
  $("chk-show-done-gaps").addEventListener("change", async () => {
    try {
      await refreshBrowserView({ propagate: false });
    } catch (err) {
      toast(issueMessage(err), "error");
    }
  });

  // Upload dropzone
  const dz = $("upload-dropzone");
  const dzTrigger = $("dropzone-trigger");
  const fileIn = $("file-upload-input");
  function captureTarget() {
    const scope = state.browserScope;
    return {scope, ref: projectRef(scope.project)};
  }
  function stillAtTarget(target) {
    const now = captureTarget();
    if (state.activeView === "browser" && now.scope === target.scope && now.ref === target.ref &&
        (now.scope.kb !== "primary" || now.scope.project === state.selectedProject)) return true;
    toast("导入位置已切换，未导入文件。请在目标子库重新选择。", "error");
    return false;
  }
  let pickedAt = null;
  fileIn.addEventListener("click", () => { pickedAt = captureTarget(); });
  fileIn.addEventListener("cancel", () => { pickedAt = null; });
  $("btn-pick-files").addEventListener("click", () => fileIn.click());
  dzTrigger?.addEventListener("click", () => fileIn.click());
  dzTrigger?.addEventListener("keydown", (e) => {
    if (e.key === "Enter" || e.key === " ") {
      e.preventDefault();
      fileIn.click();
    }
  });
  $("btn-ris-import")?.addEventListener("click", () => openRisImportModal());
  $("btn-pdf-slice-import")?.addEventListener("click", openPdfSliceModal);
  fileIn.addEventListener("change", () => {
    if (stillAtTarget(pickedAt || captureTarget())) uploadFiles(fileIn.files);
    pickedAt = null;
    fileIn.value = "";
  });
  dz.addEventListener("dragover", (e) => {
    e.preventDefault();
    dz.classList.add("dragover");
  });
  dz.addEventListener("dragleave", () => dz.classList.remove("dragover"));
  dz.addEventListener("drop", async (e) => {
    e.preventDefault();
    dz.classList.remove("dragover");
    try {
      const droppedAt = captureTarget();
      const dropped = await extractDroppedFiles(e.dataTransfer);
      if (!stillAtTarget(droppedAt)) return;
      const bundle = buildRisFolderBundle(dropped);
      if (bundle && bundle.availableRelPaths.length > 0) {
        openRisImportModal(bundle);
        return;
      }
      await uploadFiles(dropped);
    } catch (err) {
      toast("无法读取拖入的文件。请确认文件能打开，或使用「选择文件」重新导入。", "error");
    }
  });

  // Table filters & sorting
  $("filter-search").addEventListener("input", renderFileTable);
  $("filter-status").addEventListener("change", renderFileTable);
  $("filter-clean-status").addEventListener("change", renderFileTable);
  $("filter-sort")?.addEventListener("change", (e) => {
    setBrowserSort(e.currentTarget?.value || "default");
  });
  document.querySelectorAll?.("#view-browser .data-table .th-sort-btn")?.forEach?.((btn) => {
    btn.addEventListener("click", () => {
      const col = btn.dataset?.sortCol;
      if (col) toggleBrowserSortColumn(col);
    });
  });

  // Search view
  $("search-kb-toggle").querySelectorAll(".toggle-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const nextKb = btn.dataset.kb;
      if (nextKb === state.searchKb) return;
      state.searchKb = nextKb;
      $("search-kb-toggle").querySelectorAll(".toggle-btn").forEach((x) => x.classList.toggle("active", x === btn));
      syncSearchSelectors();
      handleSearchScopeChange();
    });
  });
  $("search-project").addEventListener("change", () => {
    const chosen = $("search-project").value;
    if (chosen && chosen !== state.selectedProject) {
      selectPrimaryProject(chosen);
      return;
    }
    syncSearchSelectors();
    handleSearchScopeChange();
  });
  $("search-subkb")?.addEventListener("change", handleSearchScopeChange);
  $("search-edition")?.addEventListener("change", handleSearchScopeChange);
  $("search-drafts")?.addEventListener("change", handleSearchScopeChange);
  $("search-mode")?.addEventListener("change", handleSearchScopeChange);
  $("form-search").addEventListener("submit", runSearch);
  for (const id of ["search-query-input", "search-exact"]) {
    $(id).addEventListener("input", () => {
      if (!state.searchAbort) return;
      state.searchReqSeq++;
      state.searchAbort.abort();
      state.searchAbort = null;
      $("btn-run-search").disabled = false;
      $("btn-run-search").textContent = "检索";
      $("search-progress-bar").classList.add("hidden");
      $("search-results").textContent = "";
    });
  }

  // Drawer events
  $("drawer-backdrop").addEventListener("click", closeDocDrawer);
  $("btn-drawer-close").addEventListener("click", closeDocDrawer);
  $("btn-drawer-fullscreen")?.addEventListener("click", () => {
    setDocFullscreen(!state.drawerFullscreen);
  });
  let textScrollSaveTimer = null;
  for (const paneTab of ["preview", "ocr", "chunks"]) {
    $(`drawer-tab-${paneTab}`)?.addEventListener(
      "scroll",
      () => {
        const doc = state.drawerDoc;
        if (!doc || state.drawerActiveTab !== paneTab) return;
        if (doc.preview_kind === "pdf" && paneTab === "preview") return;
        if (!state.drawerFullscreen || state.drawerOpenedFromHit || doc._loadingFull || needsFullText(doc, paneTab)) return;
        if (textScrollSaveTimer) clearTimeout(textScrollSaveTimer);
        textScrollSaveTimer = setTimeout(() => {
          textScrollSaveTimer = null;
          if (state.drawerDoc !== doc || state.drawerActiveTab !== paneTab || !state.drawerFullscreen
              || doc._loadingFull || needsFullText(doc, paneTab)) return;
          const pos = textReadingPosition(doc, paneTab);
          if (!pos) return;
          const restored = doc._restoredText;
          if (restored?.tab === paneTab && Math.abs($(`drawer-tab-${paneTab}`).scrollTop - restored.top) <= 1) return;
          state.drawerReaderTouched = true;
          scheduleReadingPositionSave(doc, pos);
        }, 240);
      },
      { passive: true }
    );
  }
  window.addEventListener?.("pagehide", () => {
    if (state.drawerDoc) captureAndFlushReadingPosition({ keepalive: true });
  });
  window.addEventListener?.("beforeunload", () => {
    if (state.drawerDoc) captureAndFlushReadingPosition({ keepalive: true });
  });
  $("btn-inspector-collapse")?.addEventListener("click", () => {
    setDocInspector(false);
  });
  const asClosestEl = (node) => {
    if (!node) return null;
    if (typeof node.closest === "function") return node;
    return node.parentElement && typeof node.parentElement.closest === "function" ? node.parentElement : null;
  };
  const nodeMatchesAny = (node, selector) => Boolean(asClosestEl(node)?.closest?.(selector));
  let fsSidebarPointerDown = null;
  document.addEventListener("pointerdown", (e) => {
    if (!state.drawerFullscreen || !isDocDrawerOpen()) {
      fsSidebarPointerDown = null;
      return;
    }
    fsSidebarPointerDown = {
      target: e.target,
      x: e.clientX ?? 0,
      y: e.clientY ?? 0,
    };
  }, true);
  document.addEventListener("click", (e) => {
    const down = fsSidebarPointerDown;
    fsSidebarPointerDown = null;
    if (!state.drawerFullscreen || !isDocDrawerOpen()) return;
    if (isModalOpen() || state.gsearch.open || document.querySelector?.("dialog[open]")) return;
    const rightOpen = Boolean(state.drawerInspectorOpen);
    const leftOpen = Boolean(window.PaperReader?.isOutlineOpen?.());
    if (!rightOpen && !leftOpen) return;
    if (down) {
      const dx = (e.clientX ?? down.x) - down.x;
      const dy = (e.clientY ?? down.y) - down.y;
      if (Math.hypot(dx, dy) > 5) return;
    }
    if ((e.detail || 0) >= 2) {
      const sel = window.getSelection?.();
      if (sel && !sel.isCollapsed && sel.toString().trim()) return;
    }
    const target = e.target;
    const downTarget = down ? down.target : target;
    const OVERLAY_IGNORE = "#modal-backdrop, dialog, #global-search-backdrop, #notification-center, #toast-container, .global-overflow-popover, .pr-vscroll";
    if (nodeMatchesAny(target, OVERLAY_IGNORE) || nodeMatchesAny(downTarget, OVERLAY_IGNORE)) return;

    if (rightOpen) {
      const inRight =
        nodeMatchesAny(target, ".drawer-inspector") ||
        nodeMatchesAny(downTarget, ".drawer-inspector") ||
        nodeMatchesAny(target, '[data-pr-action="inspector"], [data-pr-tfs="inspector"]') ||
        nodeMatchesAny(downTarget, '[data-pr-action="inspector"], [data-pr-tfs="inspector"]');
      if (!inRight) setDocInspector(false);
    }
    if (leftOpen) {
      const inLeft =
        nodeMatchesAny(target, ".pr-outline-pane") ||
        nodeMatchesAny(downTarget, ".pr-outline-pane") ||
        nodeMatchesAny(target, '[data-pr-action="outline"], [data-pr-tfs="outline"]') ||
        nodeMatchesAny(downTarget, '[data-pr-action="outline"], [data-pr-tfs="outline"]');
      if (!inLeft) window.PaperReader?.setOutlineOpen?.(false);
    }
  }, true);
  $("btn-drawer-reveal")?.addEventListener("click", (e) => {
    revealDocInFileManager(state.drawerDoc, e.currentTarget);
  });
  $("btn-inspector-reveal")?.addEventListener("click", (e) => {
    revealDocInFileManager(state.drawerDoc, e.currentTarget);
  });
  $("btn-inspector-open")?.addEventListener("click", (e) => {
    openDocInSystemApp(state.drawerDoc, e.currentTarget);
  });
  const readingNoteInput = $("ann-reading-note");
  if (readingNoteInput) {
    readingNoteInput.addEventListener("input", () => {
      state.readingNoteDirty = true;
      const st = $("reading-note-status");
      if (st) st.textContent = "未保存…";
      if (state.readingNoteTimer) clearTimeout(state.readingNoteTimer);
      state.readingNoteTimer = setTimeout(() => saveReadingNoteNow({ silent: true }), 1000);
    });
    readingNoteInput.addEventListener("blur", () => {
      if (state.readingNoteDirty) saveReadingNoteNow({ silent: true });
    });
    readingNoteInput.addEventListener("keydown", (e) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "s") {
        e.preventDefault();
        saveReadingNoteNow({ silent: false });
      }
    });
  }
  $("btn-insert-note-page")?.addEventListener("click", () => {
    const ta = $("ann-reading-note");
    if (!ta) return;
    const label = $("btn-insert-note-page").textContent.replace(/^\+\s*/, "").trim() || `p.${window.PaperReader?.getCurrentPage?.() || 1}`;
    const token = `[${label}] `;
    const start = ta.selectionStart ?? ta.value.length;
    const end = ta.selectionEnd ?? ta.value.length;
    const needsNewline = start > 0 && ta.value[start - 1] !== "\n" && ta.value[start - 1] !== " ";
    const insert = (needsNewline ? "\n" : "") + token;
    ta.value = ta.value.slice(0, start) + insert + ta.value.slice(end);
    const pos = start + insert.length;
    ta.focus();
    ta.setSelectionRange?.(pos, pos);
    ta.dispatchEvent(new Event("input", { bubbles: true }));
  });
  initGlobalOverflowPopover();
  document.querySelectorAll(".drawer-tab").forEach((b) => {
    b.addEventListener("click", () => setDrawerTab(b.dataset.tab));
  });
  $("form-annotation").addEventListener("submit", async (e) => {
    e.preventDefault();
    const saveBtn = $("btn-save-annotation");
    if (!state.drawerDoc || saveBtn?.disabled) return;
    const doc = state.drawerDoc;
    const note = $("ann-reading-note")?.value;
    const origText = saveBtn ? saveBtn.textContent : "";
    const tags = $("ann-tags")
      .value.split(/[,，]/)
      .map((s) => s.trim())
      .filter(Boolean);
    if (saveBtn) {
      saveBtn.disabled = true;
      saveBtn.textContent = "保存中…";
    }
    try {
      await api("/api/annotations", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          kb: doc.kb,
          project: doc.project,
          project_ref: doc.project_ref,
          relative_path: doc.relative_path,
          year_or_date: $("ann-year").value,
          author_or_role: $("ann-author").value,
          tags,
          clean_status: $("ann-clean-status").disabled ? undefined : $("ann-clean-status").value,
          note: $("ann-note").value,
          reading_note: note,
        }),
      });
      if (state.drawerDoc === doc && $("ann-reading-note")) {
        state.readingNoteLastSaved = note;
        state.readingNoteDirty = $("ann-reading-note").value !== note;
        const rnSt = $("reading-note-status");
        if (rnSt) rnSt.textContent = state.readingNoteDirty ? "未保存…" : "已保存";
      }
      invalidateFrontendSearchCache();
      if (state.drawerDoc === doc) toast("标注已保存（AI 检索已同步可见）", "success");
      await refreshAfterChange();
    } catch (err) {
      toast(issueMessage(err), "error");
    } finally {
      if (saveBtn && state.drawerDoc === doc) {
        saveBtn.disabled = false;
        saveBtn.textContent = origText;
      }
    }
  });

  // Modal events
  $("btn-modal-close").addEventListener("click", closeModal);
  $("modal-backdrop").addEventListener("click", (e) => {
    if (e.target === $("modal-backdrop")) closeModal();
  });

  // Passive scroll-activity tracking for auto-hiding invisible scrollbars
  const scrollTimers = new WeakMap();
  document.addEventListener(
    "scroll",
    (e) => {
      const target = e.target;
      if (!(target instanceof Element)) return;
      target.classList.add("is-scrolling");
      const prevTimer = scrollTimers.get(target);
      if (prevTimer) clearTimeout(prevTimer);
      scrollTimers.set(
        target,
        setTimeout(() => {
          target.classList.remove("is-scrolling");
        }, 900)
      );
    },
    { capture: true, passive: true }
  );

  // Global search palette events
  $("global-search-backdrop")?.addEventListener("click", (e) => {
    if (e.target === $("global-search-backdrop")) closeGlobalSearchPalette();
  });
  $("btn-gsearch-fulltext")?.addEventListener("click", runGlobalFulltextSearch);
  $("global-search-input")?.addEventListener("input", () => {
    state.gsearch.activeIdx = 0;
    const q = $("global-search-input").value.trim();
    if (q !== state.gsearch.fulltextQuery) {
      state.gsearch.abort?.abort();
      state.gsearch.fulltextReqSeq = (state.gsearch.fulltextReqSeq || 0) + 1;
      state.gsearch.loadingFulltext = false;
      const gbar = $("gsearch-progress-bar");
      if (gbar) {
        gbar.classList.add("hidden");
        gbar.textContent = "";
      }
    }
    renderGlobalSearchResults();
  });
  $("global-search-input")?.addEventListener("keydown", (e) => {
    if (e.isComposing || e.keyCode === 229) return;
    if (e.key === "ArrowDown") {
      e.preventDefault();
      if (state.gsearch.items.length) {
        state.gsearch.activeIdx = (state.gsearch.activeIdx + 1) % state.gsearch.items.length;
        renderGlobalSearchResults();
      }
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      if (state.gsearch.items.length) {
        state.gsearch.activeIdx =
          (state.gsearch.activeIdx - 1 + state.gsearch.items.length) % state.gsearch.items.length;
        renderGlobalSearchResults();
      }
    } else if (e.key === "Enter") {
      e.preventDefault();
      executeGlobalSearchItem(state.gsearch.activeIdx);
    }
  });

  // Global keyboard shortcuts & mouse history buttons
  document.addEventListener("keydown", (e) => {
    if (e.isComposing || e.keyCode === 229 || document.querySelector?.("dialog[open]")) return;
    const tag = (e.target && e.target.tagName ? e.target.tagName : "").toLowerCase();
    const isEditing =
      tag === "input" || tag === "textarea" || (e.target && e.target.isContentEditable);

    if (isDocDrawerOpen() && !state.gsearch.open && !isModalOpen() && e.key !== "Escape") {
      if (window.PaperReader?.handleKeydown?.(e, { isFullscreen: state.drawerFullscreen, isEditing })) {
        return;
      }
    }
    if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
      e.preventDefault();
      if (state.gsearch.open) {
        closeGlobalSearchPalette();
      } else {
        openGlobalSearchPalette();
      }
    } else if (e.metaKey && e.key === "[") {
      e.preventDefault();
      navigateHistory(-1);
    } else if (e.metaKey && e.key === "]") {
      e.preventDefault();
      navigateHistory(1);
    } else if (!isEditing && e.altKey && e.key === "ArrowLeft") {
      e.preventDefault();
      navigateHistory(-1);
    } else if (!isEditing && e.altKey && e.key === "ArrowRight") {
      e.preventDefault();
      navigateHistory(1);
    } else if (e.key === "Escape") {
      if (state.browserMoreOpen) {
        setBrowserMoreOpen(false);
        $("browser-more-btn")?.focus?.();
        return;
      }
      if (!notifications.classList.contains("hidden")) {
        showNotificationCenter(false);
        notifyButton.focus();
        return;
      }
      closeProjectMenu();
      if (state.gsearch.open) {
        closeGlobalSearchPalette();
      } else if (isModalOpen()) {
        closeModal();
      } else if (isDocDrawerOpen()) {
        e.preventDefault?.();
        if (window.PaperReader?.isFindOpen?.()) {
          window.PaperReader.closeFind();
        } else if (state.drawerFullscreen) {
          setDocFullscreen(false);
        } else {
          closeDocDrawer();
        }
      }
    }
  });

  window.addEventListener("mouseup", (e) => {
    if (e.button === 3) {
      e.preventDefault();
      navigateHistory(-1);
    } else if (e.button === 4) {
      e.preventDefault();
      navigateHistory(1);
    }
  });
}

function initGlobalOverflowPopover() {
  if (typeof window.getComputedStyle !== "function" || !document.body?.appendChild) return;
  let pop = $("global-overflow-popover");
  if (pop?.dataset?.bound === "1") return;
  if (!pop) {
    pop = document.createElement("div");
    pop.id = "global-overflow-popover";
    pop.className = "global-overflow-popover hidden";
    pop.setAttribute("role", "tooltip");
    document.body.appendChild(pop);
  }
  pop.dataset.bound = "1";

  const SKIP_TAGS = new Set(["INPUT", "TEXTAREA", "SELECT", "OPTION", "CANVAS", "IFRAME", "SVG", "VIDEO", "AUDIO", "BODY", "HTML"]);
  const SKIP_SELECTOR = ".pr-text-layer, .global-overflow-popover, .pr-stage, .drawer-pane, .main-content, .sidebar-scroll, .drawer-inspector, .modal-body, .table-wrap, .reading-context, .pr-outline-body";

  let activeEl = null;
  let showTimer = null;

  const restoreTitle = (el) => {
    if (!el || !el.dataset) return;
    if ("origTitle" in el.dataset) {
      if (el.dataset.origTitle) el.setAttribute?.("title", el.dataset.origTitle);
      delete el.dataset.origTitle;
    }
  };

  const hide = () => {
    if (showTimer) {
      clearTimeout(showTimer);
      showTimer = null;
    }
    if (activeEl) {
      restoreTitle(activeEl);
      activeEl = null;
    }
    pop.classList.remove("visible");
    pop.classList.add("hidden");
  };

  const findTruncatedTarget = (raw) => {
    let el = raw && raw.nodeType === 1 ? raw : raw?.parentElement;
    for (let depth = 0; el && depth < 4; depth++, el = el.parentElement) {
      if (SKIP_TAGS.has(el.tagName)) return null;
      if (el.matches?.(SKIP_SELECTOR)) return null;
      if (!el.clientWidth || !el.clientHeight) continue;
      const cs = window.getComputedStyle(el);
      const clipsX = (cs.overflowX === "hidden" || cs.overflowX === "clip" || cs.textOverflow === "ellipsis") && el.scrollWidth > el.clientWidth + 1;
      const clipsY = (cs.overflowY === "hidden" || cs.overflowY === "clip") && cs.webkitLineClamp && cs.webkitLineClamp !== "none" && el.scrollHeight > el.clientHeight + 1;
      if (!clipsX && !clipsY) continue;
      const fullText = String(el.dataset?.fullText || el.dataset?.origTitle || el.getAttribute?.("title") || el.textContent || "").replace(/\s+/g, " ").trim();
      if (fullText.length >= 2) return { el, fullText };
    }
    return null;
  };

  const showFor = (el, fullText) => {
    if (!el.isConnected) return;
    if (activeEl && activeEl !== el) restoreTitle(activeEl);
    activeEl = el;
    const nativeTitle = el.getAttribute?.("title");
    if (nativeTitle) {
      el.dataset.origTitle = nativeTitle;
      el.removeAttribute?.("title");
    }
    pop.textContent = fullText;
    pop.classList.remove("hidden");
    const rect = el.getBoundingClientRect();
    const popRect = pop.getBoundingClientRect();
    const pad = 12;
    let left = Math.min(Math.max(pad, rect.left), Math.max(pad, window.innerWidth - popRect.width - pad));
    let top = rect.bottom + 6;
    if (top + popRect.height > window.innerHeight - pad) {
      top = Math.max(pad, rect.top - popRect.height - 6);
    }
    pop.style.left = `${Math.round(left)}px`;
    pop.style.top = `${Math.round(top)}px`;
    pop.classList.add("visible");
  };

  document.addEventListener("mouseover", (e) => {
    const found = findTruncatedTarget(e.target);
    if (!found) {
      if (activeEl && !activeEl.contains(e.target)) hide();
      return;
    }
    if (found.el === activeEl && !pop.classList.contains("hidden")) return;
    if (showTimer) clearTimeout(showTimer);
    showTimer = setTimeout(() => showFor(found.el, found.fullText), 110);
  });

  document.addEventListener("mouseout", (e) => {
    if (!activeEl && !showTimer) return;
    if (activeEl && e.relatedTarget && activeEl.contains(e.relatedTarget)) return;
    hide();
  });
  document.addEventListener("pointerdown", hide, true);
  document.addEventListener("scroll", hide, true);
  document.addEventListener("keydown", hide, true);
}

window.closeModal = closeModal;

// Keep only navigation coordinates across a native reload. No text or audio is serialized.
window.prepareStudioReload = () => {
  if (window.PageOCR?.hasPending?.()) {
    toast("按页补扫仍在保存或有未保存的修改。请返回原资料的「按页补扫」核对后再重新载入。","error");
    return false;
  }
  if (Array.from(state.tasks.clientUploads.values()).some(t=>t.kind==="review_publish" && t.status==="running")) {
    toast("正在批量发布校对稿。请等待完成，或在通知中心停止后续处理后再重新载入。","error");
    return false;
  }
  if (isModalOpen() || isDocDrawerOpen() || document.querySelector("dialog[open],.rv-form")) {
    toast("请先保存或关闭编辑窗口，再重新载入。","error");
    return false;
  }
  const snap = captureNavSnapshot();
  if (snap.view === "cleaning") snap.review = window.ReviewUI?.position();
  history.replaceState({studioReturn:snap}, "");
  return true;
};

async function restoreStudioPosition() {
  const snap = window.history?.state?.studioReturn;
  if (!snap) return;
  history.replaceState(null, "");
  if (snap.view === "search") switchView("search");
  if (snap.view === "evidence" && window.EvidenceUI) switchView("evidence");
  const exists = project => state.overview?.primary?.projects?.some(p=>p.project===project);
  if (snap.view === "cleaning" && exists(snap.selectedProject)) {
    window.openReview(snap.selectedProject, snap.review?.path, snap.review?.segmentId);
  } else if (snap.view === "browser" && snap.browserScope) {
    const {kb,project,sub_kb} = snap.browserScope;
    if (kb==="theory" || (kb==="primary" && exists(project))) await openBrowserScope(kb,project,sub_kb);
  }
}

document.addEventListener("DOMContentLoaded", async () => {
  wireEvents();
  initTaskStream();
  try {
    await refreshOverview();
    pushNavHistory();
    await restoreStudioPosition();
    if (window.location?.hash === "#transcription") await openSettingsModal("transcription");
    if (window.location?.hash === "#clipper") await openSettingsModal("clipper");
    if (window.location?.hash === "#mcp") await openSettingsModal("mcp");
  } catch (err) {
    refreshIssue("暂时没有加载到资料列表。请确认桌面软件正在运行，再刷新。");
  }
});
