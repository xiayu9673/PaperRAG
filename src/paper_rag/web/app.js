/* Paper RAG Studio — Local Desktop Visual Workbench */

const CLEAN_STATUS_LABELS = {
  raw: ["原始未洗", "badge-neutral"],
  needs_review: ["待校对", "badge-warn"],
  cleaned: ["已校对", "badge-teal"],
  verified: ["已核验", "badge-success"],
};

const PRIORITY_LABELS = {
  high: ["高优先", "badge-danger"],
  medium: ["中优先", "badge-warn"],
  low: ["低优先", "badge-neutral"],
};

const SAVED_PROJECT_KEY = "paper_rag_selected_project";

const state = {
  overview: null,
  activeView: "dashboard", // 'dashboard' | 'browser' | 'search' | 'cleaning'
  selectedProject: localStorage.getItem(SAVED_PROJECT_KEY) || "default",
  browserScope: {
    kb: "theory", // 'theory' | 'primary'
    project: "",
    sub_kb: "", // "" = all, "__root__" = uncategorized, or folder path
  },
  browserFiles: [],
  browserGaps: [],
  browserReqSeq: 0,
  allOpenGaps: [],
  dashGapFilter: "all",
  searchKb: "theory",
  drawerDoc: null,
  drawerReqSeq: 0,
  navHistory: [],
  navIndex: -1,
  isNavigatingHistory: false,
  allFilesCache: null,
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
    collapsed: false,
    dismissed: new Set(),
    listeners: new Map(),
    clientUploads: new Map(),
    lastUploadTaskId: "",
    uploadHideTimer: null,
    autoDismissTimers: new Map(),
    seenDoneAt: new Map(),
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

function toast(msg, kind = "info", durationMs = 3600) {
  const el = document.createElement("div");
  el.className = `toast ${kind}`;
  el.textContent = msg;
  $("toast-container").appendChild(el);
  setTimeout(() => el.remove(), durationMs);
}

async function api(url, opts = {}) {
  const res = await fetch(url, opts);
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    throw new Error(data.error || `请求失败 (${res.status})`);
  }
  return data;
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
  const isErr = status === "error";
  const queued = status === "running" && (task.stage === "queued" || Boolean(isQueued));
  const hasPct = typeof task.percent === "number" && Number.isFinite(task.percent);
  const pct = isDone ? 100 : queued ? null : hasPct ? Math.max(0, Math.min(100, task.percent)) : null;
  const fillClasses = ["task-progress-fill"];
  if (isDone) fillClasses.push("done");
  else if (isErr) fillClasses.push("error");
  else if (pct === null) fillClasses.push("indeterminate");

  const pctText = isDone
    ? "100%"
    : isErr
    ? "失败"
    : queued
    ? "排队中"
    : pct !== null
    ? `${Math.round(pct)}%`
    : "进行中";

  const countText =
    !queued && typeof task.total === "number" && task.total > 0
      ? `${task.current ?? 0}/${task.total}`
      : "";
  const timingParts = [];
  if (task.elapsed_ms) timingParts.push(`已耗时 ${formatDuration(task.elapsed_ms)}`);
  if (status === "running" && !queued && task.eta_ms) {
    timingParts.push(`预计剩余 ${formatDuration(task.eta_ms)}`);
  }

  const displayStageLabel = queued
    ? task.stage === "queued" && task.stage_label
      ? task.stage_label
      : "排队等待中"
    : task.stage_label || task.title || "任务进行中";

  const displayDetail = isErr
    ? task.error || task.detail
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
      <div class="task-card-pct">${esc([countText, pctText].filter(Boolean).join(" · "))}</div>
    </div>
    ${trackHtml}
    ${displayDetail ? `<div class="task-card-detail">${esc(displayDetail)}</div>` : ""}
    ${timingParts.length ? `<div class="task-card-foot"><span>${esc(timingParts.join(" · "))}</span><span>${esc(queued ? "排队等待中" : task.status === "running" ? "处理中" : isDone ? "已完成" : "出错")}</span></div>` : ""}
    ${showSteps ? renderTaskStepsHtml(task.steps) : ""}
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
  if (!target) {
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

function _clearTaskAutoDismiss(taskId) {
  const timer = state.tasks.autoDismissTimers.get(taskId);
  if (timer) {
    clearTimeout(timer);
    state.tasks.autoDismissTimers.delete(taskId);
  }
  state.tasks.seenDoneAt.delete(taskId);
}

function scheduleDoneAutoDismiss(task) {
  if (!task || task.status !== "done") return false;
  if (state.tasks.dismissed.has(task.task_id)) return true;

  const tsRaw = task.finished_at || task.updated_at;
  const parsedTs = tsRaw ? Date.parse(tsRaw) : NaN;
  let remaining = 3000;
  if (Number.isFinite(parsedTs)) {
    const ageMs = Date.now() - parsedTs;
    if (ageMs >= 3000) {
      _clearTaskAutoDismiss(task.task_id);
      state.tasks.dismissed.add(task.task_id);
      return true;
    }
    remaining = Math.max(250, 3000 - Math.max(0, ageMs));
  } else {
    let firstSeen = state.tasks.seenDoneAt.get(task.task_id);
    if (!firstSeen) {
      firstSeen = Date.now();
      state.tasks.seenDoneAt.set(task.task_id, firstSeen);
    }
    const elapsed = Date.now() - firstSeen;
    if (elapsed >= 3000) {
      _clearTaskAutoDismiss(task.task_id);
      state.tasks.dismissed.add(task.task_id);
      return true;
    }
    remaining = Math.max(250, 3000 - elapsed);
  }

  if (!state.tasks.autoDismissTimers.has(task.task_id)) {
    const tid = setTimeout(() => {
      state.tasks.autoDismissTimers.delete(task.task_id);
      state.tasks.seenDoneAt.delete(task.task_id);
      state.tasks.dismissed.add(task.task_id);
      renderTaskDock();
    }, remaining);
    state.tasks.autoDismissTimers.set(task.task_id, tid);
  }
  return false;
}

function extractTaskDocStats(task) {
  let syncCurrent = 0;
  let syncTotal = 0;
  let uploadedTotal = 0;

  const label = String(task?.stage_label || "");
  const mSync = label.match(/(?:向量化|解析|导入文献|处理)\s*(\d+)\s*\/\s*(\d+)/);
  if (mSync) {
    syncCurrent = Number(mSync[1]);
    syncTotal = Number(mSync[2]);
  }

  const steps = Array.isArray(task?.steps) ? task.steps : [];
  for (const s of steps) {
    if (s && (s.id === "import" || s.id === "save")) {
      const mStep = String(s.detail || "").match(/(\d+)\s*\/\s*(\d+)/);
      if (mStep) {
        uploadedTotal = Number(mStep[2]);
        break;
      }
    }
  }

  if (!uploadedTotal) {
    const mTitle = String(task?.title || "").match(/(\d+)\s*[份篇条]/);
    if (mTitle) uploadedTotal = Number(mTitle[1]);
  }
  if (!uploadedTotal) {
    const mSum = String(task?.summary || "").match(/(\d+)\s*[份篇]/);
    if (mSum) uploadedTotal = Number(mSum[1]);
  }

  return {
    syncCurrent,
    syncTotal,
    uploadedTotal,
    effectiveTotal: uploadedTotal || syncTotal || 1,
  };
}

function renderTaskDock() {
  const dock = $("task-dock");
  if (!dock) return;

  const map = new Map();
  for (const t of state.tasks.clientUploads.values()) {
    if (t.show_in_dock === false || state.tasks.dismissed.has(t.task_id)) continue;
    if (t.status === "done" && scheduleDoneAutoDismiss(t)) continue;
    map.set(t.task_id, t);
  }
  for (const t of state.tasks.recent || []) {
    if (t.show_in_dock === false || state.tasks.dismissed.has(t.task_id)) continue;
    if (t.status === "done" && scheduleDoneAutoDismiss(t)) continue;
    map.set(t.task_id, t);
  }
  for (const t of state.tasks.active || []) {
    if (t.show_in_dock !== false) {
      if (t.status === "running") _clearTaskAutoDismiss(t.task_id);
      state.tasks.dismissed.delete(t.task_id);
      map.set(t.task_id, t);
    }
  }

  const items = Array.from(map.values()).sort((a, b) => {
    if (a.status === "running" && b.status !== "running") return -1;
    if (b.status === "running" && a.status !== "running") return 1;
    return String(b.updated_at || "").localeCompare(String(a.updated_at || ""));
  });

  if (!items.length) {
    dock.classList.add("hidden");
    dock.innerHTML = "";
    return;
  }

  const runningItems = items.filter((t) => t.status === "running");
  const hasActiveWorking = runningItems.some(
    (t) => t.stage !== "queued" && ((t.percent || 0) > 0 || (t.current || 0) > 0)
  );
  const isTaskQueued = (t) =>
    t &&
    t.status === "running" &&
    (t.stage === "queued" ||
      (hasActiveWorking && (t.percent || 0) === 0 && (t.stage === "scan" || t.stage === "sync")));
  const activeWorking = runningItems.filter((t) => !isTaskQueued(t));
  const queuedItems = runningItems.filter((t) => isTaskQueued(t));

  let headerLabel = "";
  let headerTitle = "";
  const formatSingleDocSummary = (t, extraSuffix = "") => {
    const st = extractTaskDocStats(t);
    if (st.syncTotal > 0 && st.uploadedTotal > st.syncTotal) {
      const dedupCount = st.uploadedTotal - st.syncTotal;
      headerTitle = `共导入 ${st.uploadedTotal} 篇，自动跳过 ${dedupCount} 篇重复文件，正在为 ${st.syncTotal} 篇新文献建索引`;
      return `后台处理文献中（${st.syncCurrent}/${st.syncTotal} 篇 · 去重 ${dedupCount} 篇${extraSuffix}）`;
    }
    if (st.syncTotal > 0) {
      return `后台处理文献中（${st.syncCurrent}/${st.syncTotal} 篇${extraSuffix}）`;
    }
    if (st.uploadedTotal > 0) {
      return `后台处理文献中（${st.uploadedTotal} 篇${extraSuffix}）`;
    }
    return extraSuffix ? `后台处理中（${extraSuffix.replace(/^\s*·\s*/, "")}）` : "后台处理中（1 项）";
  };

  if (activeWorking.length === 1) {
    const qNote = queuedItems.length ? ` · ${queuedItems.length} 项排队` : "";
    headerLabel = formatSingleDocSummary(activeWorking[0], qNote);
  } else if (runningItems.length === 1) {
    headerLabel = formatSingleDocSummary(runningItems[0]);
  } else if (runningItems.length > 1) {
    const sumDocs = activeWorking.reduce(
      (acc, t) => acc + extractTaskDocStats(t).effectiveTotal,
      0
    );
    const qNote = queuedItems.length ? ` · ${queuedItems.length} 项排队` : "";
    headerLabel = `后台处理文献中（共 ${sumDocs} 篇${qNote}）`;
  } else {
    const errorItems = items.filter((t) => t.status === "error");
    const doneItems = items.filter((t) => t.status === "done");
    if (errorItems.length && !doneItems.length) {
      headerLabel = `处理失败（${errorItems.length} 项）`;
    } else if (errorItems.length && doneItems.length) {
      const doneDocs = doneItems.reduce((acc, t) => acc + extractTaskDocStats(t).effectiveTotal, 0);
      headerLabel = `已完成 ${doneDocs} 篇 · ${errorItems.length} 项失败`;
    } else {
      const sumDocs = items.reduce((acc, t) => acc + extractTaskDocStats(t).effectiveTotal, 0);
      headerLabel = `已完成（${sumDocs} 篇文献）`;
    }
  }

  dock.classList.remove("hidden");
  dock.classList.toggle("collapsed", state.tasks.collapsed);

  dock.innerHTML = `
    <div class="task-dock-header">
      <span${headerTitle ? ` title="${esc(headerTitle)}"` : ""}>${esc(headerLabel)}</span>
      <div class="task-dock-actions">
        ${items.some((t) => t.status !== "running") ? `<button type="button" class="btn btn-xs btn-ghost" id="btn-task-clear">清空已完成</button>` : ""}
        <button type="button" class="btn btn-xs btn-ghost" id="btn-task-toggle">${state.tasks.collapsed ? "展开" : "收起"}</button>
      </div>
    </div>
    <div class="task-dock-body">
      ${items
        .map((t) => {
          const queued = isTaskQueued(t);
          return `<div class="task-card ${esc(t.status || "running")}" data-task-id="${esc(t.task_id)}">
            ${t.title && t.stage_label ? `<div class="tiny-meta" style="margin-bottom:3px;color:var(--ink-muted)">${esc(t.title)}</div>` : ""}
            ${renderTaskProgressHtml(t, { compact: true, showSteps: t.status === "running", isQueued: queued })}
          </div>`;
        })
        .join("")}
    </div>
  `;

  dock.querySelector("#btn-task-toggle")?.addEventListener("click", () => {
    state.tasks.collapsed = !state.tasks.collapsed;
    renderTaskDock();
  });
  dock.querySelector("#btn-task-clear")?.addEventListener("click", () => {
    items
      .filter((t) => t.status !== "running")
      .forEach((t) => {
        _clearTaskAutoDismiss(t.task_id);
        state.tasks.dismissed.add(t.task_id);
        const clientTask = state.tasks.clientUploads.get(t.task_id);
        if (clientTask && clientTask.status !== "running") {
          state.tasks.clientUploads.delete(t.task_id);
        }
      });
    renderTaskDock();
  });
}

function applyTaskSnapshot(snap) {
  if (!snap || typeof snap !== "object") return;
  const active = Array.isArray(snap.active) ? snap.active : [];
  const recent = Array.isArray(snap.recent) ? snap.recent : [];
  state.tasks.active = active;
  state.tasks.recent = recent;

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
    if (taskId) xhr.setRequestHeader("X-Task-Id", taskId);

    xhr.upload.onprogress = (evt) => {
      if (typeof onUploadProgress === "function") {
        onUploadProgress(evt);
      }
    };

    xhr.onload = () => {
      let data = {};
      try {
        data = JSON.parse(xhr.responseText || "{}");
      } catch {
        data = {};
      }
      if (xhr.status >= 200 && xhr.status < 300) {
        resolve(data);
      } else {
        reject(new Error(data.error || `请求失败 (${xhr.status})`));
      }
    };

    xhr.onerror = () => reject(new Error("网络请求失败，请检查本地工作台服务是否运行"));
    xhr.onabort = () => reject(new Error("请求已取消"));
    xhr.send(formData);
  });
}

function attachModalTaskProgress(root, taskId, initialTitle, cancelBtn, initialDetail = "正在建立实时任务连接…") {
  const box = root.querySelector("#modal-task-progress");
  if (!box) return () => {};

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
    if (!root.isConnected) return;
    box.innerHTML = renderTaskProgressHtml(task, { showSteps: true });
  });
}

function invalidateFrontendSearchCache() {
  state.allFilesCache = null;
  state.gsearch.fulltextHits = null;
  state.gsearch.fulltextQuery = "";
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
  if (projectName) {
    const exact = list.find((p) => p.project === projectName);
    if (exact) return exact;
  }
  return list.find((p) => p.project === state.selectedProject) || list[0] || null;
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
  if (!projectName) return;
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
  }
}

/* =========================================================================
   Bootstrap & Refresh
   ========================================================================= */
async function refreshOverview() {
  invalidateFrontendSearchCache();
  const [ov, gapResp] = await Promise.all([
    api("/api/overview"),
    api("/api/gaps?status=open"),
  ]);
  state.overview = ov;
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

  renderSidebar();
  renderSyncBanner();

  if (state.activeView === "dashboard") {
    renderDashboard();
  } else if (state.activeView === "browser") {
    await refreshBrowserView();
  } else if (state.activeView === "search") {
    syncSearchSelectors();
  } else if (state.activeView === "cleaning") {
    await refreshCleaningView();
  }
}

async function openWarningFilesView() {
  const ov = state.overview;
  if (!ov) return;
  const projects = ov.primary?.projects || [];
  let targetKb = "theory";
  let targetProject = "";
  let targetSubKb = "";

  const curPrimary =
    state.activeView === "browser" && state.browserScope.kb === "primary"
      ? projects.find((p) => p.project === state.browserScope.project)
      : null;

  if (curPrimary && curPrimary.warning_count > 0) {
    targetKb = "primary";
    targetProject = curPrimary.project;
  } else if ((ov.theory?.warning_count || 0) > 0) {
    targetKb = "theory";
    targetProject = "";
  } else {
    const selProj = getSelectedPrimaryProjectObj();
    if (selProj && selProj.warning_count > 0) {
      targetKb = "primary";
      targetProject = selProj.project;
    } else {
      const warnProj = projects.find((p) => (p.warning_count || 0) > 0);
      if (warnProj) {
        targetKb = "primary";
        targetProject = warnProj.project;
      }
    }
  }

  await openBrowserScope(targetKb, targetProject, targetSubKb, { statusFilter: "warning" });
}

function renderSyncBanner() {
  const s = state.overview.summary;
  const banner = $("pending-banner");
  const bannerBtn = $("btn-banner-sync");
  let syncStatusText = "双库索引已是最新";
  if (s.pending_sync_count > 0) {
    syncStatusText = `${s.pending_sync_count} 项文件待同步`;
    $("pending-banner-text").textContent = `检测到 ${s.pending_sync_count} 处本地文件变动尚未更新索引，点击立即同步。`;
    if (bannerBtn) {
      bannerBtn.dataset.mode = "sync";
      bannerBtn.textContent = "立即同步索引";
    }
    banner.classList.remove("hidden");
  } else if (s.warning_count > 0) {
    syncStatusText = `${s.warning_count} 份扫描件待识别`;
    $("pending-banner-text").textContent = `有 ${s.warning_count} 份扫描件 PDF 尚未提取文字，可点开对应文献使用云端 OXR 或本地离线 OCR。`;
    if (bannerBtn) {
      bannerBtn.dataset.mode = "warning";
      bannerBtn.textContent = "查看扫描件";
    }
    banner.classList.remove("hidden");
  } else {
    if (bannerBtn) {
      bannerBtn.dataset.mode = "sync";
      bannerBtn.textContent = "立即同步索引";
    }
    banner.classList.add("hidden");
  }

  const emb = state.overview.embedding;
  const rr = state.overview.reranker || { enabled: false, model_name: "", is_loaded_in_memory: false };
  const syncBtn = $("btn-sync-all");
  if (syncBtn) {
    syncBtn.classList.toggle("has-pending", s.pending_sync_count > 0);
    syncBtn.title = `${syncStatusText}｜本地离线引擎就绪（向量：${emb.model_name}）`;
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

  const llm = state.overview.llm || {};
  const settingsBtn = $("btn-open-settings");
  if (settingsBtn) {
    const llmLabel = llm.configured
      ? `${llm.provider === "deepseek" ? "DeepSeek" : "OpenAI 兼容"} (${llm.model || ""})`
      : "未配置";
    settingsBtn.title = `扩展与设置｜浏览器文献采集已就绪 · 本地精排${rr.enabled ? "已开启" : "已关闭"} · AI 接口：${llmLabel}`;
  }
}

/* =========================================================================
   Sidebar Tree
   ========================================================================= */
function renderSidebar() {
  const ov = state.overview;

  // Quick nav active state
  $("nav-dashboard").classList.toggle("active", state.activeView === "dashboard");
  $("nav-search").classList.toggle("active", state.activeView === "search");
  $("nav-cleaning")?.classList.toggle("active", state.activeView === "cleaning");

  // Theory tree
  const tTree = $("theory-tree");
  const tAllActive =
    state.activeView === "browser" &&
    state.browserScope.kb === "theory" &&
    state.browserScope.sub_kb === "";
  let tHtml = `
    <button class="tree-item kb-theory ${tAllActive ? "active" : ""}" data-kb="theory" data-sub="">
      <span class="tree-name">全部理论文献</span>
      <span class="tree-badges">
        <span class="count-pill">${ov.theory.file_count}</span>
      </span>
    </button>
  `;
  for (const s of ov.theory.sub_kbs) {
    const isActive =
      state.activeView === "browser" &&
      state.browserScope.kb === "theory" &&
      state.browserScope.sub_kb === s.sub_kb;
    tHtml += `
      <button class="tree-item kb-theory depth-${s.depth} ${isActive ? "active" : ""}" data-kb="theory" data-sub="${esc(s.sub_kb)}" title="${esc(s.description || formatSubKbName(s.sub_kb))}">
        <span class="tree-name">${esc(formatSubKbName(s.name))}</span>
        <span class="tree-badges">
          ${s.open_gap_count > 0 ? `<span class="gap-mini" title="${s.open_gap_count} 条待补缺口">缺${s.open_gap_count}</span>` : ""}
          <span class="count-pill" title="${s.file_count} 份">${s.file_count}</span>
        </span>
      </button>
    `;
  }
  if (ov.theory.root_file_count > 0) {
    const isRootActive =
      state.activeView === "browser" &&
      state.browserScope.kb === "theory" &&
      state.browserScope.sub_kb === "__root__";
    tHtml += `
      <button class="tree-item kb-theory ${isRootActive ? "active" : ""}" data-kb="theory" data-sub="__root__">
        <span class="tree-name">未归类文献</span>
        <span class="tree-badges"><span class="count-pill">${ov.theory.root_file_count}</span></span>
      </button>
    `;
  }
  tTree.innerHTML = tHtml;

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
    const pAllActive =
      state.activeView === "browser" &&
      state.browserScope.kb === "primary" &&
      state.browserScope.project === curProj.project &&
      state.browserScope.sub_kb === "";
    let pHtml = `
      <button class="tree-item kb-primary ${pAllActive ? "active" : ""}" data-kb="primary" data-project="${esc(curProj.project)}" data-sub="">
        <span class="tree-name">本项目全部资料</span>
        <span class="tree-badges"><span class="count-pill">${curProj.file_count}</span></span>
      </button>
    `;
    for (const s of curProj.sub_kbs) {
      const isActive =
        state.activeView === "browser" &&
        state.browserScope.kb === "primary" &&
        state.browserScope.project === curProj.project &&
        state.browserScope.sub_kb === s.sub_kb;
      pHtml += `
        <button class="tree-item kb-primary depth-${s.depth} ${isActive ? "active" : ""}" data-kb="primary" data-project="${esc(curProj.project)}" data-sub="${esc(s.sub_kb)}" title="${esc(s.description || formatSubKbName(s.sub_kb))}">
          <span class="tree-name">${esc(formatSubKbName(s.name))}</span>
          <span class="tree-badges">
            ${s.open_gap_count > 0 ? `<span class="gap-mini" title="${s.open_gap_count} 条待补缺口">缺${s.open_gap_count}</span>` : ""}
            <span class="count-pill" title="${s.file_count} 份">${s.file_count}</span>
          </span>
        </button>
      `;
    }
    if (curProj.root_file_count > 0) {
      const isRoot =
        state.activeView === "browser" &&
        state.browserScope.kb === "primary" &&
        state.browserScope.project === curProj.project &&
        state.browserScope.sub_kb === "__root__";
      pHtml += `
        <button class="tree-item kb-primary ${isRoot ? "active" : ""}" data-kb="primary" data-project="${esc(curProj.project)}" data-sub="__root__">
          <span class="tree-name">未归类资料</span>
          <span class="tree-badges"><span class="count-pill">${curProj.root_file_count}</span></span>
        </button>
      `;
    }
    pTree.innerHTML = pHtml;
  }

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
  if (a.view === "dashboard" || a.view === "cleaning") {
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
      await refreshBrowserView();
    }
  } catch (err) {
    toast(err.message, "error");
  } finally {
    state.isNavigatingHistory = false;
    updateNavButtons();
  }
}

function switchView(viewName, opts = {}) {
  state.activeView = viewName;
  if (viewName !== "browser") {
    state.browserReqSeq += 1;
  }
  ["dashboard", "browser", "search", "cleaning"].forEach((v) => {
    $(`view-${v}`).classList.toggle("hidden", v !== viewName);
    $(`view-${v}`).classList.toggle("active", v === viewName);
  });
  renderSidebar();

  if (viewName === "dashboard") {
    renderDashboard();
  } else if (viewName === "search") {
    syncSearchSelectors();
    $("search-query-input").focus();
  } else if (viewName === "cleaning") {
    refreshCleaningView();
  }

  if (opts.recordHistory !== false) {
    pushNavHistory();
  }
}

async function openBrowserScope(kb, project, sub_kb, opts = {}) {
  state.browserScope = { kb, project: kb === "primary" ? project : "", sub_kb };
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
  await refreshBrowserView();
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
              ${s.warning_count > 0 ? `<span class="badge badge-warn">⚠ ${s.warning_count} 扫描件</span>` : ""}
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
      <div class="kpi-sub">${ov.primary.project_count} 个论文项目分区</div>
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
async function refreshBrowserView() {
  const reqSeq = ++state.browserReqSeq;
  const { kb, project, sub_kb } = state.browserScope;
  const ov = state.overview;
  const curProj =
    kb === "primary"
      ? (ov.primary.projects || []).find((p) => p.project === project)
      : null;
  const isReadOnly = Boolean(curProj && curProj.read_only);

  // Header & breadcrumb
  const kbTitle = kb === "theory" ? "理论文献库" : `一手资料库 / ${formatProjectName(project)}`;
  $("browser-breadcrumb").textContent = sub_kb
    ? `${kbTitle} / ${sub_kb === "__root__" ? "未归类" : formatSubKbName(sub_kb)}`
    : kbTitle;
  $("browser-title").textContent =
    sub_kb === ""
      ? kb === "theory"
        ? "全部理论文献"
        : `${formatProjectName(project)} · 全部一手资料`
      : sub_kb === "__root__"
      ? "未归类资料"
      : formatSubKbName(sub_kb);

  const subList = kb === "theory" ? ov.theory.sub_kbs : curProj ? curProj.sub_kbs : [];
  const subMeta = subList.find((s) => s.sub_kb === sub_kb);
  $("browser-desc").textContent =
    (subMeta && subMeta.description) ||
    (kb === "theory"
      ? "跨论文共享理论文献，支持按子库、年份与标签盘点。"
      : "当前论文项目的一手素材，原件永久只读保护，AI 引用时严格溯源。");

  const isSpecificSub = Boolean(sub_kb && sub_kb !== "__root__");
  $("btn-rename-subkb").classList.toggle("hidden", !isSpecificSub || isReadOnly);
  $("btn-delete-subkb").classList.toggle("hidden", !isSpecificSub || isReadOnly);

  // Upload dropzone vs read-only shield
  $("upload-dropzone").classList.toggle("hidden", isReadOnly);
  $("readonly-banner").classList.toggle("hidden", !isReadOnly);

  // Table column visibility
  $("th-subkb-col")?.classList.toggle("hidden", isSpecificSub);
  $("th-author-col").textContent = kb === "theory" ? "作者" : "受访者/来源";
  $("th-clean-col").classList.toggle("hidden", kb !== "primary");
  $("filter-clean-status").classList.toggle("hidden", kb !== "primary");

  // Lightweight loading feedback while fetching files & scoped gaps
  const tableWrap = $("browser-table-wrap");
  tableWrap?.classList.add("is-loading");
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
    state.browserFiles = filesResp.files || [];
    state.browserGaps = gapsResp.gaps || [];

    renderBrowserGaps();
    renderFileTable();
  } finally {
    if (reqSeq === state.browserReqSeq) {
      tableWrap?.classList.remove("is-loading");
    }
  }
}

function renderGapItemHtml(g, showScope = false) {
  const [pLabel, pCls] = PRIORITY_LABELS[g.priority] || PRIORITY_LABELS.medium;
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
          <span class="badge ${esc(pCls)}">${esc(pLabel)}</span>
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
        await refreshOverview();
      } catch (err) {
        target.checked = !nextChecked;
        toast(err.message, "error");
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
        await refreshOverview();
      } catch (err) {
        toast(err.message, "error");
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

function renderFileTable() {
  const { kb, project } = state.browserScope;
  const ov = state.overview;
  const curProj =
    kb === "primary"
      ? (ov.primary.projects || []).find((p) => p.project === project)
      : null;
  const isReadOnly = Boolean(curProj && curProj.read_only);

  const q = $("filter-search").value.trim().toLowerCase();
  const statusF = $("filter-status").value;
  const cleanF = $("filter-clean-status").value;

  const filtered = state.browserFiles.filter((f) => {
    if (q) {
      const hay = `${f.title} ${f.filename} ${f.author || ""} ${f.author_or_role || ""} ${(f.tags || []).join(" ")} ${f.year_or_date} ${f.note}`.toLowerCase();
      if (!hay.includes(q)) return false;
    }
    if (statusF === "pending" && f.sync_status === "synced") return false;
    if (statusF === "warning" && !f.has_warning) return false;
    if (kb === "primary" && cleanF !== "all" && f.clean_status !== cleanF) return false;
    return true;
  });

  $("table-count-label").textContent = `${filtered.length} / ${state.browserFiles.length} 份资料`;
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

  const isSpecificSub = Boolean(state.browserScope.sub_kb && state.browserScope.sub_kb !== "__root__");

  tbody.innerHTML = filtered
    .map((f) => {
      const [cLabel, cCls] = CLEAN_STATUS_LABELS[f.clean_status] || CLEAN_STATUS_LABELS.raw;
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

      return `
        <tr data-rel="${esc(f.relative_path)}">
          <td>
            <div class="doc-title-cell">
              <div class="doc-title-line">
                <span class="ext-pill">${esc(f.extension.replace(".", ""))}</span>
                <span>${esc(f.title)}</span>
                ${
                  f.derived_text_rel_path
                    ? `<span class="badge badge-success" title="原扫描 PDF 只读保留，已自动关联并索引 OCR 文本">${
                        f.derived_text_kind === "ocr" ? "🔒 已离线 OCR" : "✦ 已 OXR"
                      }</span>`
                    : ""
                }
                ${pendingBadge}
                ${f.has_warning ? `<span class="badge badge-danger" title="${esc(f.warnings.join("；"))}">⚠ 扫描件</span>` : ""}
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
                  ? `<button class="icon-btn act-move" title="移动到其他子库">⇄</button>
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
        toast(err.message, "error");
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
      if (!confirm(`确定将「${rel}」移入系统${trashName}？（可随时在${trashName}还原）`)) return;
      btn.disabled = true;
      try {
        const resp = await api("/api/file/trash", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ kb, project, rel_path: rel }),
        });
        invalidateFrontendSearchCache();
        toast(resp.message || `已移入${trashName}`, "success");
        await refreshOverview();
      } catch (err) {
        toast(err.message, "error");
      } finally {
        if (btn.isConnected) btn.disabled = false;
      }
    });
  });
}

/* =========================================================================
   Slide-Over Document Detail Drawer
   ========================================================================= */
async function openDocDrawer(kb, project, rel_path, defaultTab = "preview") {
  const reqSeq = ++state.drawerReqSeq;
  // Immediately open drawer with filename & lightweight loading state to avoid blank delay or stale content
  const fallbackName = String(rel_path || "").split("/").pop() || "文档详情";
  state.drawerDoc = null;
  $("drawer-title").textContent = fallbackName;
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
  if (initAiSummary) initAiSummary.innerHTML = "";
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
    const doc = await api(`/api/file/preview?${qs}`);
    if (reqSeq !== state.drawerReqSeq) return;
    state.drawerDoc = doc;

    $("drawer-title").textContent = doc.title;
    $("drawer-path").textContent = doc.source_path;
    $("drawer-chunk-count").textContent = String(doc.chunk_count || doc.chunks.length);

    $("drawer-badges").innerHTML = `
      <span class="badge ${kb === "theory" ? "badge-theory" : "badge-primary"}">${kb === "theory" ? "理论文献库" : `一手资料 · ${esc(formatProjectName(project))}`}</span>
      <span class="badge badge-neutral">${esc(doc.extension.toUpperCase())}</span>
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
      const hasWarn = Boolean(doc.warnings && doc.warnings.length);
      const derivedRel =
        doc.derived_text_rel_path || doc.oxr_derived_rel_path || doc.ocr_derived_rel_path;
      const derivedName = derivedRel ? derivedRel.split("/").pop() : "";
      const localOcrEngine = String(doc.local_ocr_engine || "").trim();
      const localOcrLabel = localOcrEngine
        ? `纯本地离线 OCR（${localOcrEngine}）`
        : "纯本地离线 OCR";
      const actionsHtml = `
        <div class="drawer-oxr-actions">
          ${
            doc.vision_ocr_available
              ? `<button type="button" class="btn btn-xs btn-secondary" id="btn-trigger-local-ocr" ${
                  doc.read_only ? 'disabled title="外部只读挂载目录受保护，无法写入派生文件"' : ""
                }>🔒 本地离线 OCR</button>`
              : ""
          }
          <button type="button" class="btn btn-xs ${hasWarn ? "btn-amber" : "btn-ghost"}" id="btn-trigger-oxr" ${
            doc.read_only ? 'disabled title="外部只读挂载目录受保护，无法写入派生文件"' : ""
          }>${doc.oxr_derived_rel_path ? "重新 OXR 解析" : "✦ SoMark OXR（云端）"}</button>
        </div>
      `;
      oxrBar.classList.remove("hidden");
      oxrBar.classList.toggle("highlight", hasWarn && !derivedRel);
      if (hasWarn || derivedRel) {
        oxrBar.innerHTML = `
          <span${derivedRel && derivedName ? ` title="派生文本：${esc(derivedName)}"` : ""}>${
            derivedRel
              ? `✦ 已完成文字识别（原扫描 PDF 保持只读）`
              : `疑似扫描件 / 复杂村志版面：可选云端 SoMark OXR 或${esc(localOcrLabel)}提取文本`
          }</span>
          ${actionsHtml}
        `;
      } else {
        oxrBar.innerHTML = `
          <details class="drawer-ocr-fold">
            <summary>该 PDF 已有原生文字层，通常无需 OCR（点此展开可选解析）</summary>
            <div class="drawer-ocr-fold-body">
              <span>仅当遇到多栏串行、乱码或复杂表格时才需要手动解析：</span>
              ${actionsHtml}
            </div>
          </details>
        `;
      }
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
    const ann = doc.annotation || {};
    $("ann-year").value = ann.year_or_date || "";
    $("ann-author").value = ann.author_or_role || "";
    $("ann-author-label").textContent = kb === "theory" ? "作者 / 期刊" : "受访者角色 / 来源";
    $("ann-clean-status").value = ann.clean_status || "raw";
    $("ann-clean-wrap").classList.toggle("hidden", kb !== "primary");
    $("ann-tags").value = (ann.tags || []).join(", ");
    $("ann-note").value = ann.note || "";
    renderDrawerAiSummary(doc);

    // Preview Pane
    const prevPane = $("drawer-tab-preview");
    if (doc.preview_kind === "pdf") {
      prevPane.innerHTML = `<iframe class="pdf-frame" src="${esc(doc.raw_url)}" title="PDF 预览"></iframe>`;
    } else {
      prevPane.innerHTML = `
        ${doc.snapshot_url ? `<div class="snapshot-tools">
          <strong>网页快照</strong>
          <a class="btn btn-sm btn-secondary" href="${esc(doc.snapshot_url)}" target="_blank" rel="noopener noreferrer">查看采集时的页面</a>
          <a class="btn btn-sm btn-ghost" href="${esc(doc.snapshot_url)}&amp;download=1" download>下载离线网页</a>
        </div>` : doc.filename?.endsWith(".snapshot.md") ? '<div class="readonly-banner">关联网页快照缺失，以下为保存的正文。</div>' : ""}
        ${doc.preview_truncated ? '<div class="readonly-banner">文档较长，预览区展示前 12 万字；完整内容可点击「系统打开」查看。</div>' : ""}
        <pre class="text-preview">${esc(doc.preview_text || "(空文本)")}</pre>
      `;
    }

    // OCR Full-Text Pane (when PDF has valid derived .oxr.md / .ocr.md)
    const ocrTabBtn = $("drawer-tab-btn-ocr");
    const ocrPane = $("drawer-tab-ocr");
    if (doc.extension === ".pdf" && doc.derived_preview_text) {
      ocrTabBtn.textContent =
        doc.derived_text_kind === "ocr" ? "离线 OCR 全文" : "OXR 识别全文";
      ocrTabBtn.classList.remove("hidden");
      ocrPane.innerHTML = `
        ${
          doc.derived_preview_truncated
            ? '<div class="readonly-banner">OCR 派生全文较长，此处展示前 12 万字。</div>'
            : ""
        }
        <pre class="text-preview">${esc(doc.derived_preview_text)}</pre>
      `;
    } else {
      ocrTabBtn.classList.add("hidden");
      ocrPane.innerHTML = "";
    }

    // Chunks Pane
    const chunkPane = $("drawer-tab-chunks");
    if (!doc.chunks.length) {
      chunkPane.innerHTML = `
        <div class="empty-state">
          <p>该文档尚未入库或未提取到文本切片。</p>
          <button class="btn btn-primary btn-sm" id="btn-drawer-sync-now">立即同步并查看切片</button>
        </div>
      `;
      $("btn-drawer-sync-now")?.addEventListener("click", async (e) => {
        const btn = e.currentTarget;
        if (!btn || btn.disabled) return;
        try {
          await runSync(kb, project, { triggerBtn: btn });
          await openDocDrawer(kb, project, rel_path, "chunks");
        } catch (err) {
          toast(err.message, "error");
        }
      });
    } else {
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

    const effectiveTab =
      defaultTab === "ocr" && !(doc.extension === ".pdf" && doc.derived_preview_text)
        ? "preview"
        : defaultTab;
    setDrawerTab(effectiveTab);
    $("drawer-backdrop").classList.remove("hidden");
    $("doc-drawer").classList.remove("hidden");
  } catch (err) {
    if (reqSeq !== state.drawerReqSeq) return;
    const errHtml = `<div class="empty-state">加载失败：${esc(err.message)}</div>`;
    $("drawer-tab-preview").innerHTML = errHtml;
    $("drawer-tab-chunks").innerHTML = errHtml;
    toast(err.message, "error");
  }
}

function closeDocDrawer() {
  state.drawerReqSeq += 1;
  $("drawer-backdrop").classList.add("hidden");
  $("doc-drawer").classList.add("hidden");
  state.drawerDoc = null;
}

function setDrawerTab(tab) {
  document.querySelectorAll(".drawer-tab").forEach((b) => {
    b.classList.toggle("active", b.dataset.tab === tab);
  });
  $("drawer-tab-preview").classList.toggle("hidden", tab !== "preview");
  $("drawer-tab-ocr")?.classList.toggle("hidden", tab !== "ocr");
  $("drawer-tab-chunks").classList.toggle("hidden", tab !== "chunks");
}

/* =========================================================================
   Hybrid Search Sandbox
   ========================================================================= */
function syncSearchSelectors() {
  const ov = state.overview;
  if (!ov) return;
  $("search-kb-toggle")
    ?.querySelectorAll(".toggle-btn")
    .forEach((b) => b.classList.toggle("active", b.dataset.kb === state.searchKb));

  const isAll = state.searchKb === "all";
  const isPrimary = state.searchKb === "primary";
  const projSel = $("search-project");
  const subSel = $("search-subkb");

  projSel.classList.toggle("hidden", !isPrimary);
  subSel.disabled = isAll;
  if (isAll) {
    subSel.innerHTML = `<option value="">全部理论与一手子库</option>`;
  } else if (isPrimary) {
    const projects = ov.primary.projects || [];
    const curVal = projSel.value || state.selectedProject;
    projSel.innerHTML =
      `<option value="">全部项目</option>` +
      projects
        .map(
          (p) =>
            `<option value="${esc(p.project)}" ${p.project === curVal ? "selected" : ""}>项目: ${esc(formatProjectName(p.project))}</option>`
        )
        .join("");
    const activeProj = projects.find((p) => p.project === projSel.value);
    const subs = activeProj ? activeProj.sub_kbs : [];
    subSel.innerHTML =
      `<option value="">全部一手子库</option>` +
      subs.map((s) => `<option value="${esc(s.sub_kb)}">${esc(formatSubKbName(s.sub_kb))}</option>`).join("");
  } else {
    subSel.innerHTML =
      `<option value="">全部理论子库</option>` +
      ov.theory.sub_kbs
        .map((s) => `<option value="${esc(s.sub_kb)}">${esc(formatSubKbName(s.sub_kb))}</option>`)
        .join("");
  }
}

async function runSearch(e) {
  if (e) e.preventDefault();
  const query = $("search-query-input").value.trim();
  const exact_phrase = $("search-exact").value.trim();
  if (!query && !exact_phrase) {
    toast("请输入检索词或精确短语", "error");
    return;
  }

  const btn = $("btn-run-search");
  if (btn.disabled) return;
  const bar = $("search-progress-bar");
  const taskId = genTaskId("search");
  btn.disabled = true;
  btn.textContent = "检索中…";
  if (bar) {
    bar.classList.remove("hidden", "is-done");
    bar.innerHTML = `
      <div class="search-progress-row">
        <span class="search-progress-stage">● 正在初始化检索管道…</span>
        <span class="search-progress-timing">已发送至后台检索引擎</span>
      </div>
      <div class="task-progress-track compact" style="margin-top:6px"><div class="task-progress-fill indeterminate"></div></div>
    `;
  }
  const unsub = subscribeTask(taskId, (task) => {
    if (!bar) return;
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
      query,
      mode: $("search-mode").value,
      tag: $("search-tag").value.trim() || null,
      exact_phrase: exact_phrase || null,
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
    });

    if (bar && resp.timing_ms) {
      const tm = resp.timing_ms;
      const pills = [
        `<span class="timing-pill">总耗时 ${formatDuration(tm.total_ms)}</span>`,
        `<span class="timing-pill">查询向量化 ${formatDuration(tm.embed_ms)}</span>`,
        `<span class="timing-pill">混合召回 ${formatDuration(tm.recall_ms)}</span>`,
      ];
      if (resp.reranked || tm.rerank_ms > 0) {
        pills.push(`<span class="timing-pill">交叉重排 ${formatDuration(tm.rerank_ms)}</span>`);
      }
      pills.push(`<span class="timing-pill">候选 ${tm.candidates ?? resp.count} 条 → 返回 ${resp.count} 条</span>`);
      bar.classList.remove("hidden");
      bar.classList.add("is-done");
      bar.innerHTML = `
        <div class="search-progress-row">
          <span class="search-progress-stage">✓ 检索完成</span>
          <div class="search-progress-timing">${pills.join("")}</div>
        </div>
      `;
    }

    const box = $("search-results");
    if (!resp.hits.length) {
      box.innerHTML = `<div class="empty-state">未命中相关片段。请确认对应资料已同步入库，或放宽子库/标签过滤条件。</div>`;
      return;
    }
    box.innerHTML = resp.hits
      .map((h, idx) => {
        const hasRerank = h.rerank_score !== null && h.rerank_score !== undefined;
        const scoreLabel = hasRerank
          ? `相关度 ${(h.rerank_score * 100).toFixed(1)}%`
          : h.vector_score !== null && h.vector_score !== undefined
          ? `匹配度 ${(h.vector_score * 100).toFixed(0)}%`
          : `匹配度 ${h.score.toFixed(3)}`;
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
                ${h.section ? `<span class="badge badge-neutral">${esc(h.section)}</span>` : ""}
                ${h.location ? `<span class="badge badge-neutral">${esc(h.location)}</span>` : ""}
                <span class="badge badge-success" title="${esc(scoreTitle)}">${esc(scoreLabel)}</span>
              </div>
            </div>
            <button class="btn btn-xs btn-ghost hit-open-btn" data-kb="${esc(h.kb)}" data-project="${esc(h.project)}" data-rel="${esc(h.relative_path)}">查看原文</button>
          </div>
          <pre class="hit-content">${esc(h.content)}</pre>
        </div>
      `;
      })
      .join("");

    box.querySelectorAll(".hit-open-btn").forEach((b) => {
      b.addEventListener("click", () => {
        openDocDrawer(b.dataset.kb, b.dataset.project, b.dataset.rel, "chunks");
      });
    });
  } catch (err) {
    if (bar) {
      bar.classList.remove("hidden", "is-done");
      bar.innerHTML = `<div class="search-progress-row"><span class="search-progress-stage" style="color:var(--danger)">✕ 检索失败：${esc(err.message)}</span></div>`;
    }
    toast(err.message, "error");
  } finally {
    unsub();
    btn.disabled = false;
    btn.textContent = "检索";
  }
}

/* =========================================================================
   Reserved v2 Cleaning Workbench View
   ========================================================================= */
async function refreshCleaningView() {
  const projects = state.overview.primary.projects || [];
  const sel = $("cleaning-project-select");
  sel.innerHTML =
    `<option value="">全部一手项目</option>` +
    projects
      .map(
        (p) =>
          `<option value="${esc(p.project)}" ${p.project === state.selectedProject ? "selected" : ""}>项目：${esc(formatProjectName(p.project))}</option>`
      )
      .join("");

  const proj = sel.value || "";
  const data = await api(`/api/cleaning/overview${proj ? `?project=${encodeURIComponent(proj)}` : ""}`);
  const sb = data.summary.status_breakdown;

  $("cleaning-kpis").innerHTML = `
    <div class="kpi-card">
      <div class="kpi-label">原始未洗（raw）</div>
      <div class="kpi-value">${sb.raw || 0}</div>
      <div class="kpi-sub">可在文件详情抽屉手动更新清洗状态</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-label">待人工校对（needs_review）</div>
      <div class="kpi-value" style="color:var(--warn)">${sb.needs_review || 0}</div>
      <div class="kpi-sub">后续接入 AI ASR 候选提案队列</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-label">已校对 / 已核验</div>
      <div class="kpi-value" style="color:var(--cleaning)">${(sb.cleaned || 0) + (sb.verified || 0)}</div>
      <div class="kpi-sub">已校对 ${sb.cleaned || 0} · 已核验 ${sb.verified || 0}</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-label">扩展表状态（studio.db）</div>
      <div class="kpi-value" style="color:var(--cleaning)">就绪</div>
      <div class="kpi-sub">词表规则 ${data.summary.rule_count} 条 · 待审提案 ${data.summary.pending_proposals} 条</div>
    </div>
  `;

  const boundaryItems = [
    ["原文永久只读", "原始访谈转录稿永不就地覆盖，所有校对走非破坏性提案与派生层"],
    ["强制人工审批闸门", "AI 仅输出候选修改与理由，必须由研究者逐条确认后才生效"],
    ["保护受访者主观叙述", "允许核验人名、地名与公开客观事实，严禁替受访者“纠正”立场与记忆分歧"],
    ["可逆噪音折叠", "无关寒暄/试音片段采用可逆折叠标记，随时可展开还原完整田野语境"],
    ["项目级实体词表", "cleaning_rules 表已按项目隔离预留，支持沉淀村名/人名/机构映射表"],
    ["插件化接入协议", "cleaning.py 已定义 CleaningPluginProtocol，v2 可直接挂载任意本地/云端模型"],
  ];
  $("cleaning-boundaries").innerHTML = boundaryItems
    .map(
      ([t, d]) =>
        `<div class="boundary-item"><strong>✓ ${esc(t)}</strong><div style="margin-top:3px;opacity:0.9">${esc(d)}</div></div>`
    )
    .join("");

  $("cleaning-modules").innerHTML = data.planned_modules
    .map(
      (m) => `
      <div class="module-card">
        <div><span class="badge badge-teal">预留模块 · ${esc(m.id)}</span></div>
        <h3>${esc(m.title)}</h3>
        <p>${esc(m.description)}</p>
        <div class="module-boundary">边界约定：${esc(m.boundary_note)}</div>
      </div>
    `
    )
    .join("");
}

/* =========================================================================
   Modals (Create Sub-KB / Project / Mount / Target / Move / Add Gap)
   ========================================================================= */
function openModal(title, html, onReady, opts = {}) {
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
  $("modal-body").innerHTML = "";
}

function openOxrConfirmModal(doc) {
  const defaultBatch = doc.oxr_batch_pages || 20;
  const endpoint = doc.oxr_base_url || "https://free-oxr.somark.cn";
  openModal(
    "SoMark OXR 按需深度解析（云端）",
    `
    <form class="modal-form" id="modal-oxr-form">
      <div class="readonly-banner" style="margin:0">
        <strong>隐私边界提醒：</strong>本操作会将 <code>${esc(doc.filename)}</code> 按页分批上传至外部接口 <code>${esc(endpoint)}</code> 进行版面与 OCR 识别。
        <br/>✅ 适合公开出版的村志、县志、旧文献、公开政策扫描件；
        <br/>⛔ 切勿上传未脱敏的私人田野访谈或内部涉密档案。
      </div>
      <div style="font-size:12.5px;color:var(--ink-secondary)">
        原始扫描 PDF 将<strong>永久只读保留</strong>，解析结果会附带页码标记保存为同目录 <code>${esc(doc.filename.replace(/\.pdf$/i, ".oxr.md"))}</code>。
      </div>
      <label>
        <span>每批提交页数（大部头村志建议 10–20 页，避免免费接口排队超时）</span>
        <input name="batch_pages" type="number" min="1" max="50" value="${esc(defaultBatch)}" />
      </label>
      <label>
        <span>原书起始印刷页码（可选；若为分卷切分稿如原书 p.201–250，可填 201 便于引用溯源）</span>
        <input name="printed_page_start" type="number" min="1" placeholder="留空则按 PDF 页码 p.1 起算" />
      </label>
      <label class="inline-check" style="flex-direction:row;align-items:center">
        <input type="checkbox" name="auto_sync" checked />
        <span>解析完成后自动增量同步入库（各 MCP Agent 立即可检索）</span>
      </label>
      <div id="modal-task-progress" class="modal-progress-box hidden"></div>
      <div class="modal-footer">
        <button type="button" class="btn btn-ghost" id="btn-oxr-cancel" onclick="closeModal()">取消</button>
        <button type="submit" class="btn btn-amber" id="btn-oxr-submit">确认并开始解析</button>
      </div>
    </form>
    `,
    (root) => {
      root.querySelector("#modal-oxr-form").addEventListener("submit", async (e) => {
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
              rel_path: doc.relative_path,
              batch_pages: Number(fd.get("batch_pages") || defaultBatch),
              printed_page_start: printedRaw ? Number(printedRaw) : null,
              auto_sync: fd.get("auto_sync") === "on",
            }),
          });
          if (root.isConnected) closeModal();
          toast(
            `OXR 解析完成：共 ${resp.total_pages} 页（分 ${resp.batches} 批），已生成 ${resp.output_rel_path}（${resp.char_count} 字）`,
            "success"
          );
          await refreshOverview();
          await openDocDrawer(doc.kb, doc.project, doc.relative_path, "ocr");
        } catch (err) {
          toast(`OXR 解析失败：${err.message}`, "error");
          if (root.isConnected) {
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
      ? "本地离线 OCR（隐私安全引擎）"
      : `本地离线 OCR（${ocrEngine} 隐私安全引擎）`;
  openModal(
    modalTitle,
    `
    <form class="modal-form" id="modal-local-ocr-form">
      <div class="readonly-banner" style="margin:0">
        <strong>纯本地离线运行：</strong>调用本机 ${esc(ocrEngine)} 引擎进行中英文识别，<strong>全程不联网、不上传任何外部服务器</strong>，适合敏感田野档案与涉密访谈扫描件。
      </div>
      <div style="font-size:12.5px;color:var(--ink-secondary)">
        原始 PDF 将<strong>永久只读保留</strong>，逐页识别结果保存为同目录 <code>${esc(doc.filename.replace(/\.pdf$/i, ".ocr.md"))}</code>。
      </div>
      <label>
        <span>每批渲染页数（默认 10 页，控制内存峰值）</span>
        <input name="batch_pages" type="number" min="1" max="30" value="10" />
      </label>
      <label>
        <span>渲染清晰度 DPI（150–300，古籍/小字建议 220）</span>
        <input name="dpi" type="number" min="100" max="350" value="200" />
      </label>
      <label>
        <span>原书起始印刷页码（可选；如原书 p.201–250 可填 201）</span>
        <input name="printed_page_start" type="number" min="1" placeholder="留空则按 PDF 页码 p.1 起算" />
      </label>
      <label class="inline-check" style="flex-direction:row;align-items:center">
        <input type="checkbox" name="auto_sync" checked />
        <span>识别完成后自动增量同步入库</span>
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
              rel_path: doc.relative_path,
              batch_pages: Number(fd.get("batch_pages") || 10),
              dpi: Number(fd.get("dpi") || 200),
              printed_page_start: printedRaw ? Number(printedRaw) : null,
              auto_sync: fd.get("auto_sync") === "on",
            }),
          });
          if (root.isConnected) closeModal();
          toast(
            `离线 OCR 完成：识别 ${resp.recognized_pages}/${resp.total_pages} 页，已生成 ${resp.output_rel_path}（${resp.char_count} 字）`,
            "success"
          );
          await refreshOverview();
          await openDocDrawer(doc.kb, doc.project, doc.relative_path, "ocr");
        } catch (err) {
          toast(`离线 OCR 失败：${err.message}`, "error");
          if (root.isConnected) {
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
  openModal(
    "切分长 PDF / 地方志章节导入",
    `
    <form class="modal-form" id="modal-slice-form">
      <div style="font-size:12.5px;color:var(--ink-secondary)">
        从整本大 PDF（如数百页地方志、专著）无损提取指定页码范围，保留重映射书签并直接导入当前子库：
        <code>${esc(kbLabel)}${project ? ` / ${esc(formatProjectName(project))}` : ""}${sub_kb && sub_kb !== "__root__" ? ` / ${esc(formatSubKbName(sub_kb))}` : ""}</code>
      </div>
      <label>
        <span>方式一：输入本地 PDF 绝对路径（推荐，免重复传输大文件）</span>
        <input name="local_path" id="slice-local-path" placeholder="输入本地 PDF 的完整路径" />
      </label>
      <label>
        <span>方式二：或直接选择本地 PDF 文件</span>
        <input name="file" id="slice-file-input" type="file" accept=".pdf" />
      </label>
      <div>
        <button type="button" class="btn btn-xs btn-secondary" id="btn-inspect-toc">读取目录书签与页数</button>
        <span id="slice-toc-status" style="margin-left:8px;font-size:12px;color:var(--ink-muted)"></span>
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
      <label class="inline-check" style="flex-direction:row;align-items:center">
        <input type="checkbox" name="auto_sync" checked />
        <span>切分导入后自动同步索引</span>
      </label>
      <div id="modal-task-progress" class="modal-progress-box hidden"></div>
      <div class="modal-footer">
        <button type="button" class="btn btn-ghost" id="btn-slice-cancel" onclick="closeModal()">取消</button>
        <button type="submit" class="btn btn-primary" id="btn-slice-submit">切分并导入当前子库</button>
      </div>
    </form>
    `,
    (root) => {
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
        throw new Error("请先填写本地 PDF 路径或选择一个 PDF 文件。");
      };

      root.querySelector("#btn-inspect-toc").addEventListener("click", async (e) => {
        const inspectBtn = e.currentTarget;
        if (inspectBtn.disabled) return;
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
              const ch = chapters[Number(btn.dataset.idx)];
              if (!ch) return;
              root.querySelector("#slice-page-start").value = ch.page_start;
              root.querySelector("#slice-page-end").value = ch.page_end;
              const safeTitle = ch.title.replace(/[\s/\\:*?"<>|]+/g, "_").slice(0, 40);
              root.querySelector("#slice-output-name").value = `${resp.filename.replace(/\.pdf$/i, "")}_${safeTitle}_p${ch.page_start}-${ch.page_end}.pdf`;
            });
          });
        } catch (err) {
          statusEl.textContent = err.message;
        } finally {
          if (inspectBtn.isConnected) inspectBtn.disabled = false;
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
            src.body.append("auto_sync", fd.get("auto_sync") === "on" ? "true" : "false");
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
                    ...(fd.get("auto_sync") === "on" ? [{ id: "sync", label: "同步入库", status: "pending" }] : []),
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
                auto_sync: fd.get("auto_sync") === "on",
              }),
            });
          }
          if (root.isConnected) closeModal();
          toast(
            `切分导入成功：${resp.saved}（${resp.page_count} 页，${(resp.size_bytes / 1024 / 1024).toFixed(2)} MB）`,
            "success"
          );
          await refreshOverview();
        } catch (err) {
          toast(`切分导入失败：${err.message}`, "error");
          if (root.isConnected) {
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
        支持整包导入 Zotero 导出的文件夹（含 <code>.ris</code> 索引与 <code>files/</code> PDF 附件），自动拷贝入库并写入作者、年份、关键词与出处。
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
          当前仅上传了单独的 <code>.ris</code> 文件，未包含本地附件。点击上方「📁 选择 Zotero 导出文件夹」，或在下方填写导出文件夹路径以定位 PDF：
        </div>
        <div style="display:flex;gap:6px">
          <input id="ris-base-dir" style="flex:1" placeholder="输入 Zotero 导出文件夹的完整路径" />
          <button type="button" class="btn btn-secondary btn-xs" id="btn-ris-relocate">重新定位附件</button>
        </div>
      </div>
      <div id="ris-preview-area" class="hidden" style="display:flex;flex-direction:column;gap:8px">
        <div class="ris-summary-bar">
          <span id="ris-summary-text"></span>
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
        <label class="inline-check" style="flex-direction:row;align-items:center">
          <input type="checkbox" id="ris-auto-sync" ${defaultAutoSync ? "checked" : ""} />
          <span>导入后自动同步索引</span>
        </label>
        <div id="ris-batch-hint" class="hidden" style="font-size:12px;color:#92400e;background:var(--warn-soft);padding:6px 9px;border-radius:6px"></div>
      </div>
      <div id="modal-task-progress" class="modal-progress-box hidden"></div>
      <div class="modal-footer">
        <button type="button" class="btn btn-ghost" id="btn-ris-cancel" onclick="closeModal()">取消</button>
        <button type="submit" class="btn btn-primary" id="btn-ris-submit" disabled>导入选中条目</button>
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
      const autoSyncEl = root.querySelector("#ris-auto-sync");
      const batchHintEl = root.querySelector("#ris-batch-hint");
      const submitBtn = root.querySelector("#btn-ris-submit");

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
        if (checkedCount > 15 && autoSyncEl.checked) {
          batchHintEl.textContent = `提示：已选 ${checkedCount} 篇文献，本地向量化同步大约需要数分钟（可实时看进度条）；若想先秒速存入目录、稍后再统一同步，可取消勾选「导入后自动同步索引」。`;
          batchHintEl.classList.remove("hidden");
        } else {
          batchHintEl.classList.add("hidden");
        }
      };

      const updateSubmitLabel = () => {
        if (!previewData) {
          submitBtn.disabled = true;
          submitBtn.textContent = "导入选中条目";
          updateBatchHint(0);
          return;
        }
        const checkedCount = listEl.querySelectorAll(".ris-item-check:checked").length;
        submitBtn.disabled = checkedCount === 0;
        submitBtn.textContent = checkedCount > 0 ? `导入选中 (${checkedCount} 条)` : "请至少选 1 条";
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
            const all = listEl.querySelectorAll(".ris-item-check");
            const checked = listEl.querySelectorAll(".ris-item-check:checked");
            selectAllEl.checked = all.length > 0 && checked.length === all.length;
            updateSubmitLabel();
          });
        });
        updateSubmitLabel();
      };

      const runPreview = async () => {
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
          renderPreview(resp);
        } catch (err) {
          previewData = null;
          summaryTextEl.textContent = `解析失败：${err.message}`;
          updateSubmitLabel();
        }
      };

      root.querySelector("#btn-ris-pick-dir")?.addEventListener("click", () => dirEl.click());
      root.querySelector("#btn-ris-pick-file")?.addEventListener("click", () => fileEl.click());

      dirEl.addEventListener("change", () => {
        const bundle = buildRisFolderBundle(dirEl.files);
        dirEl.value = "";
        if (!bundle) {
          toast("所选文件夹中未找到 .ris 索引文件", "error");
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
              toast("未检测到 .ris 文件或 Zotero 导出文件夹", "error");
              return;
            }
            activeSource = { type: "file", file: ris };
          }
          updatePreloadedBanner();
          runPreview();
        } catch (err) {
          toast(`读取拖拽文件失败：${err.message}`, "error");
        }
      });

      root.querySelector("#btn-ris-preview-path").addEventListener("click", () => {
        const lp = localPathEl.value.trim();
        if (!lp) {
          toast("请先输入本地 .ris 文件路径", "error");
          return;
        }
        activeSource = { type: "path", localPath: lp };
        updatePreloadedBanner();
        runPreview();
      });

      root.querySelector("#btn-ris-relocate").addEventListener("click", () => runPreview());

      autoSyncEl.addEventListener("change", () => {
        const checkedCount = listEl.querySelectorAll(".ris-item-check:checked").length;
        updateBatchHint(checkedCount);
      });

      selectAllEl.addEventListener("change", () => {
        const checked = selectAllEl.checked;
        listEl.querySelectorAll(".ris-item-check").forEach((c) => {
          c.checked = checked;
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

        const doAutoSync = autoSyncEl.checked;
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

          if (root.isConnected) closeModal();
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
          const batchNote = formatBatchedSummary(resp.sync_report);
          invalidateFrontendSearchCache();
          toast(
            `Zotero/RIS 导入完成：${parts.join("，") || "无新增变更"}${batchNote}`,
            resp.saved?.length ? "success" : "info"
          );
          await refreshOverview();
        } catch (err) {
          toast(`RIS 导入失败：${err.message}`, "error");
          if (root.isConnected) {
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
          await api("/api/subkb/create", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              kb,
              project: targetProject,
              sub_kb: fullSub,
              description: String(fd.get("description") || ""),
            }),
          });
          invalidateFrontendSearchCache();
          closeModal();
          toast(`已创建子库：${fullSub}`, "success");
          await refreshOverview();
          await openBrowserScope(kb, targetProject, fullSub);
        } catch (err) {
          toast(err.message, "error");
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
    "新建论文项目（一手资料库分区）",
    `
    <form class="modal-form" id="modal-proj-form">
      <label>
        <span>项目名称（中英文、数字、下划线或短横线）</span>
        <input name="project" placeholder="如：开弦弓村_2026 或 rural_governance" required />
      </label>
      <label class="inline-check" style="flex-direction:row;align-items:center">
        <input type="checkbox" name="apply_template" checked />
        <span>一键套用社科标准 4 子库模板（访谈转录 / 田野笔记 / 政策与档案 / 反例与冲突材料）</span>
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
          await refreshOverview();
          await openBrowserScope("primary", project, "");
        } catch (err) {
          toast(err.message, "error");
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
      <p style="margin:0;font-size:12.5px;color:var(--ink-secondary)">将你电脑上已有的田野资料文件夹（例如论文工作区里的 <code>02_fieldwork</code>）映射为一手资料项目，无需复制原文件，且严格只读保护。</p>
      <label>
        <span>本地目录绝对路径</span>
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
          toast(err.message, "error");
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
          await refreshOverview();
          await openBrowserScope("primary", project, "");
        } catch (err) {
          toast(err.message, "error");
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
    : `将同步重命名目录、数据库索引、标注与待补缺口记录，<strong>无需重新向量化</strong>。`;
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
        <input name="new_project" id="input-rename-project" value="${esc(prefill)}" placeholder="仅支持中英文、数字、下划线或连字符，如：邓州调研_2026" required />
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
            body: JSON.stringify({ old_project: proj.project, new_project }),
          });
          state.selectedProject = resp.new_project;
          localStorage.setItem(SAVED_PROJECT_KEY, resp.new_project);
          if (state.browserScope.kb === "primary" && state.browserScope.project === proj.project) {
            state.browserScope.project = resp.new_project;
          }
          updateNavHistoryForProjectRename(proj.project, resp.new_project);
          invalidateFrontendSearchCache();
          closeModal();
          toast(
            `已重命名为「${formatProjectName(resp.new_project)}」（无损迁移 ${resp.updated_documents} 篇索引文档）`,
            "success"
          );
          await refreshOverview();
        } catch (err) {
          toast(err.message, "error");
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
    ? `仅在本软件中移除该外部挂载项目的<strong>显示与检索索引</strong>（共 ${proj.file_count} 份记录），<strong>绝不会删除或修改</strong>你电脑上的原文件夹 <code>${esc(proj.directory)}</code> 及其中任何本地文件。`
    : `将会把内部项目目录 <code>${esc(proj.directory)}</code>（含 ${proj.file_count} 份文件）<strong>安全移入系统${esc(getPlatformUi().trash_name)}</strong>（随时可还原），并同步清理该项目的检索索引、标注与待补缺口记录。`;
  const confirmLabel = isExternal ? "确认移除挂载" : `移入${getPlatformUi().trash_name}并删除`;

  openModal(
    titleText,
    `
    <form class="modal-form" id="modal-delete-project-form">
      <p style="margin:0;font-size:12.5px;line-height:1.65;color:var(--ink-secondary)">${noteHtml}</p>
      <div class="modal-footer">
        <button type="button" class="btn btn-ghost" onclick="closeModal()">取消</button>
        <button type="submit" class="btn btn-danger" id="btn-delete-project-submit">${esc(confirmLabel)}</button>
      </div>
    </form>
    `,
    (root) => {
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
            body: JSON.stringify({ project: proj.project }),
          });
          if (localStorage.getItem(SAVED_PROJECT_KEY) === proj.project) {
            localStorage.removeItem(SAVED_PROJECT_KEY);
          }
          invalidateFrontendSearchCache();
          closeModal();
          toast(resp.message || "已删除一手资料项目", "success");
          await refreshOverview();
          pruneNavHistoryForProjectDelete(proj.project, state.selectedProject);
          if (wasViewingDeleted) {
            if (state.selectedProject) {
              await openBrowserScope("primary", state.selectedProject, "");
            } else {
              switchView("dashboard");
            }
          }
        } catch (err) {
          toast(err.message, "error");
          if (btn.isConnected) {
            btn.disabled = false;
            btn.textContent = confirmLabel;
          }
        }
      });
    }
  );
}

const RESEARCH_TOPIC_KEY = "paper_rag_research_topic";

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

function renderDrawerAiSummary(doc) {
  const box = $("drawer-ai-summary");
  if (!box || !doc) return;
  const ann = doc.annotation || {};
  const summary = String(ann.ai_summary || "").trim();
  const model = String(ann.ai_summary_model || "").trim();

  if (!summary) {
    box.innerHTML = `
      <div class="ai-summary-empty">
        <span>AI 学术摘要：尚未生成（严格按需调用，仅在你点击后发送正文节选）</span>
        <button type="button" class="btn btn-xs btn-secondary" id="btn-doc-ai-summary">✦ 生成 AI 摘要</button>
      </div>
    `;
  } else {
    box.innerHTML = `
      <div class="ai-summary-card">
        <div class="ai-summary-head">
          <div class="ai-summary-meta">
            <span>✦ AI 学术摘要</span>
            ${model ? `<span class="badge badge-neutral">${esc(model)}</span>` : ""}
          </div>
          <div class="ai-summary-actions">
            <button type="button" class="btn btn-xs btn-ghost" id="btn-doc-ai-copy">复制</button>
            <button type="button" class="btn btn-xs btn-ghost" id="btn-doc-ai-summary">重新生成</button>
          </div>
        </div>
        ${renderMarkdownLite(summary)}
      </div>
    `;
  }

  $("btn-doc-ai-copy")?.addEventListener("click", () => {
    copyPlainText(summary, "AI 摘要已复制");
  });

  $("btn-doc-ai-summary")?.addEventListener("click", async (e) => {
    const btn = e.currentTarget;
    if (btn.disabled) return;
    if (!state.overview?.llm?.configured) {
      toast("请先配置 DeepSeek 或 OpenAI 兼容接口", "info");
      openLlmSettingsModal();
      return;
    }
    if (
      doc.kb === "primary" &&
      !window.confirm(
        "当前为一手资料：生成 AI 摘要会将该文档的正文节选发送至你配置的模型接口，是否继续？"
      )
    ) {
      return;
    }
    const origText = btn.textContent;
    btn.disabled = true;
    btn.textContent = "生成中…";
    try {
      const resp = await api("/api/ai/summarize-doc", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          kb: doc.kb,
          project: doc.project || "",
          rel_path: doc.relative_path,
        }),
      });
      if (state.drawerDoc && state.drawerDoc.relative_path === doc.relative_path) {
        state.drawerDoc.annotation = resp.annotation || {
          ...(state.drawerDoc.annotation || {}),
          ai_summary: resp.ai_summary,
          ai_summary_model: resp.model,
        };
        renderDrawerAiSummary(state.drawerDoc);
      }
      toast("AI 摘要已生成并保存", "success");
    } catch (err) {
      toast(`生成摘要失败：${err.message}`, "error");
      if (btn.isConnected) {
        btn.disabled = false;
        btn.textContent = origText;
      }
    }
  });
}

function setupClipperPairing(root) {
  const panel = root.querySelector("#clipper-pairing");
  const button = panel.querySelector("#clipper-issue");
  const hint = panel.querySelector("#clipper-hint");
  const box = panel.querySelector("#clipper-code-row");
  const output = panel.querySelector("#clipper-code");
  const devices = panel.querySelector("#clipper-devices");
  let challenge = "";
  let timer;
  let busy = false;
  let known = new Set();

  async function update(action = "status", fields = {}) {
    if (busy || !panel.isConnected) return;
    clearTimeout(timer);
    busy = true;
    button.disabled = true;
    try {
      const data = await api("/api/settings/clipper", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ action, ...fields }),
      });
      if (!panel.isConnected) return;
      const added = data.devices.find((d) => !known.has(d.id));
      if (challenge && added) toast(added.browser + " 已配对", "success");
      known = new Set(data.devices.map((d) => d.id));
      if (data.code) {
        challenge = data.challenge;
        output.textContent = data.code;
      }
      if (!data.remaining || challenge !== data.challenge) {
        challenge = "";
        output.textContent = "";
      }
      box.classList.toggle("hidden", !challenge);
      button.classList.toggle("hidden", data.manual);
      button.textContent = data.remaining ? "重新生成" : "生成配对码";
      if (challenge) {
        hint.textContent = "在浏览器插件中输入此码，仅限一次。剩余 " + data.remaining + " 秒。";
      } else if (data.manual) {
        hint.textContent = "已启用管理员口令。请在插件中输入口令，设备配对暂时停用。";
      } else if (data.remaining) {
        hint.textContent = "已有待使用的配对码。重新生成后，旧码立即失效。";
      } else {
        hint.textContent = data.devices.length ? "可为其他浏览器单独生成配对码。" :
          "首次连接时生成配对码，在 Chrome 或 Edge 的插件弹窗内输入。";
      }
      const rows = data.devices.map((device) => {
        const row = document.createElement("div");
        row.className = "settings-status-row clipper-device";
        const label = document.createElement("span");
        label.textContent = device.browser + " · " + device.id.slice(-4) + "　" +
          new Date(device.created_at).toLocaleString("zh-CN", { hour12: false });
        const revoke = document.createElement("button");
        revoke.type = "button";
        revoke.className = "btn btn-xs btn-danger-text";
        revoke.textContent = "撤销授权";
        revoke.addEventListener("click", () => {
          if (confirm("撤销 " + device.browser + " · " + device.id.slice(-4) + " 的采集权限？原有资料会保留。")) {
            update("revoke", { id: device.id });
          }
        });
        row.append(label, revoke);
        return row;
      });
      devices.replaceChildren(...rows);
      if (data.remaining) timer = setTimeout(() => update(), 2000);
    } catch (err) {
      challenge = "";
      output.textContent = "";
      box.classList.add("hidden");
      hint.textContent = "配对状态读取失败，请重试。" + err.message;
      button.textContent = "重试";
    } finally {
      busy = false;
      button.disabled = false;
    }
  }
  button.addEventListener("click", () => update(button.textContent === "重试" ? "status" : "issue"));
  panel.querySelector("#clipper-cancel").addEventListener("click", () => update("cancel", { challenge }));
  panel.querySelector("#clipper-copy").addEventListener("click", () =>
    copyPlainText(output.textContent, "配对码已复制，请在采集插件里粘贴")
  );
  update();
}

function openLlmSettingsModal() {
  return openSettingsModal("llm");
}

async function openSettingsModal(initialTab = "clipper") {
  const validTab = ["clipper", "llm", "reranker"].includes(initialTab) ? initialTab : "clipper";
  let cur = state.overview?.llm || {};
  try {
    cur = await api("/api/settings/llm");
  } catch {
    // Fallback to overview state
  }
  const provider = cur.provider === "openai_compatible" ? "openai_compatible" : "deepseek";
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
      <button type="button" class="settings-tab-btn ${validTab === "reranker" ? "active" : ""}" data-settings-tab="reranker" role="tab" aria-selected="${validTab === "reranker"}">检索精排</button>
    </div>

    <!-- Tab 1: Browser Literature Clipper -->
    <div class="settings-pane ${validTab === "clipper" ? "" : "hidden"}" data-settings-pane="clipper">
      <div class="settings-card" id="clipper-pairing">
        <div class="settings-status-row">
          <strong class="settings-card-title">浏览器配对</strong>
          <button type="button" class="btn btn-sm btn-primary" id="clipper-issue" disabled>生成配对码</button>
        </div>
        <p class="settings-note" id="clipper-hint">正在读取配对状态…</p>
        <div class="settings-action-row hidden" id="clipper-code-row">
          <output id="clipper-code" aria-label="一次性配对码"></output>
          <button type="button" class="btn btn-sm btn-secondary" id="clipper-copy">复制配对码</button>
          <button type="button" class="btn btn-sm btn-ghost" id="clipper-cancel">作废</button>
        </div>
        <div id="clipper-devices" aria-live="polite"></div>
      </div>
      <div class="settings-card">
        <div class="settings-status-row">
          <span class="settings-card-title">安装采集插件</span>
          <span class="badge ${extReady ? "badge-muted" : "badge-warn"}">${extReady ? "扩展目录可用" : "请检查扩展目录"}</span>
        </div>
        <p style="margin:0;font-size:12.5px;line-height:1.6;color:var(--ink-secondary)">
          升级后请在浏览器扩展管理页重新加载插件，再完成配对。不同浏览器和用户配置可独立授权。
        </p>
        <div style="font-size:12px;color:var(--ink-muted)">本机接收服务：<code>${esc(endpoint)}</code></div>
        <div class="settings-path-code">${esc(extDir)}</div>
        <div class="settings-action-row">
          <button type="button" class="btn btn-sm btn-primary" id="btn-clipper-reveal-dir">在 ${esc(pUi.file_manager)} 打开扩展目录</button>
          <button type="button" class="btn btn-sm btn-secondary" id="btn-copy-chrome-ext">复制 Chrome 扩展页地址</button>
          <button type="button" class="btn btn-sm btn-secondary" id="btn-copy-edge-ext">复制 Edge 扩展页地址</button>
        </div>
      </div>

      <details class="settings-card">
        <summary class="settings-card-title">首次安装说明（Chrome / Edge 通用）</summary>
        <ol class="settings-steps">
          <li>点击上方「复制 Chrome 扩展页地址」（或 Edge 地址），粘贴到浏览器地址栏回车；</li>
          <li>打开浏览器扩展页右上角的 <strong>「开发者模式」</strong>；</li>
          <li>点击 <strong>「加载已解压的扩展程序」</strong>，选择通过上方「在 ${esc(pUi.file_manager)} 打开扩展目录」定位到的文件夹，并将扩展固定到工具栏即可。</li>
        </ol>
      </details>

      <details class="settings-card">
        <summary class="settings-card-title">网页快照与知网采集说明</summary>
        <div class="settings-tips-list">
          <div class="settings-tip-item"><strong>1. 校园网免验证码直存：</strong>在知网详情页（含高校 WebVPN）或任意 PDF 标签页点「保存到知识库（含 PDF）」，直接抓取全文并归档入库。</div>
          <div class="settings-tip-item"><strong>2. 遇知网滑块验证码自动接管：</strong>点插件里的「等待页面下载并自动入库（过验证码）」，正常点下载并滑完验证码，PDF 落盘后会自动归档进子库，并把「下载」目录副本安全移入${esc(pUi.trash_name)}。</div>
          <div class="settings-tip-item"><strong>3. 旧文献仅有 CAJ：</strong>可点「仅存摘要卡 (.md)」，保留完整题录、关键词与摘要供后续检索。</div>
        </div>
        <p class="settings-note">浏览新闻或政策公告时可选「保存网页快照」，保留静态排版和可检索正文。动态组件、表单、受限图片可能无法保存。</p>
      </details>

      <div class="modal-footer">
        <button type="button" class="btn btn-ghost" onclick="closeModal()">关闭</button>
      </div>
    </div>

    <!-- Tab 2: LLM API Settings -->
    <div class="settings-pane ${validTab === "llm" ? "" : "hidden"}" data-settings-pane="llm">
      <form class="modal-form" id="modal-llm-form">
        <p style="margin:0;font-size:12.5px;line-height:1.55;color:var(--ink-secondary)">
          支持 <strong>DeepSeek 官方</strong> 与任意 <strong>OpenAI 兼容中转站</strong>。仅在你主动点击「生成 AI 摘要」或「AI 缺口与写作建议」时按需调用，绝不会在后台自动上传资料。
        </p>
        <label>
          <span>接口类型</span>
          <select name="provider" id="llm-provider-select">
            <option value="deepseek" ${provider === "deepseek" ? "selected" : ""}>DeepSeek 官方</option>
            <option value="openai_compatible" ${provider === "openai_compatible" ? "selected" : ""}>OpenAI 兼容中转</option>
          </select>
        </label>
        <label>
          <span>API Base URL</span>
          <input name="base_url" id="llm-base-url" value="${esc(baseUrl)}" placeholder="如 https://api.deepseek.com/v1 或 https://your-relay.com/v1" required />
        </label>
        <label>
          <span>模型名称（Model）</span>
          <input name="model" id="llm-model-input" value="${esc(modelVal)}" placeholder="如 deepseek-chat / gpt-4o-mini / claude-sonnet-4" required />
          <div class="provider-chips" id="llm-model-chips">
            <button type="button" class="chip-btn" data-model="deepseek-chat">deepseek-chat</button>
            <button type="button" class="chip-btn" data-model="deepseek-reasoner">deepseek-reasoner</button>
          </div>
        </label>
        <label>
          <span>API Key ${hasKey ? `<small style="font-weight:400;color:var(--ink-muted)">（当前已保存：${esc(cur.api_key_masked)}，留空则保持不变）</small>` : ""}</span>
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
        <div id="llm-test-result" class="llm-test-banner hidden"></div>
        <div class="modal-footer">
          <button type="button" class="btn btn-ghost" id="btn-llm-test">测试连接</button>
          <div style="flex:1"></div>
          <button type="button" class="btn btn-ghost" onclick="closeModal()">取消</button>
          <button type="submit" class="btn btn-primary" id="btn-llm-save">保存配置</button>
        </div>
      </form>
    </div>

    <!-- Tab 3: Local Reranker Settings -->
    <div class="settings-pane ${validTab === "reranker" ? "" : "hidden"}" data-settings-pane="reranker">
      <div class="settings-card">
        <div class="settings-toggle-row">
          <div>
            <div class="settings-card-title">本地交叉重排精排（Reranker）</div>
            <div id="settings-rerank-status-line" style="font-size:12px;color:var(--ink-secondary);margin-top:3px">
              当前状态：<strong id="settings-rerank-state-label">${rr.enabled ? "已开启" : "已关闭"}</strong> · 所有接入的 MCP Agent 同步生效
            </div>
          </div>
          <label class="switch" aria-label="开关本地精排 Reranker">
            <input type="checkbox" id="settings-reranker-toggle" ${rr.enabled ? "checked" : ""} />
            <span class="slider"></span>
          </label>
        </div>
        <div style="font-size:12px;color:var(--ink-muted)">
          本地模型：<code>${esc(rr.model_name || "未配置")}</code> · 内存状态：<span id="settings-rerank-mem-label">${rr.is_loaded_in_memory ? "已常驻内存（闲置自动卸载）" : "未占用内存（按需加载）"}</span>
        </div>
      </div>

      <div class="settings-card">
        <div class="settings-card-title">开启与关闭的区别</div>
        <div class="settings-tips-list">
          <div class="settings-tip-item"><strong>开启精排（推荐）：</strong>在向量 + 关键词初筛后，再用本地 Cross-Encoder 模型对候选段落精排打分，引用定位与相关性排序更精准；约占用 300–500 MB 内存，闲置 ${Math.round((rr.idle_unload_seconds || 600) / 60)} 分钟后自动释放。</div>
          <div class="settings-tip-item"><strong>关闭精排：</strong>仅使用向量与关键词混合初筛，几乎不额外占用内存、响应极快，适合低内存设备或粗略翻检资料时使用。</div>
        </div>
      </div>

      <div class="modal-footer">
        <button type="button" class="btn btn-ghost" onclick="closeModal()">关闭</button>
      </div>
    </div>
    `,
    (root) => {
      const tabBtns = root.querySelectorAll(".settings-tab-btn");
      const panes = root.querySelectorAll(".settings-pane");
      const switchSettingsTab = (tabName) => {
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
      setupClipperPairing(root);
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

      const updatePresetVisibility = () => {
        const isDs = provSel.value === "deepseek";
        root.querySelector("#llm-model-chips").style.display = isDs ? "flex" : "none";
      };
      updatePresetVisibility();

      provSel.addEventListener("change", () => {
        if (provSel.value === "deepseek") {
          if (!urlInput.value.trim()) urlInput.value = "https://api.deepseek.com/v1";
          if (!modelInput.value.trim()) modelInput.value = "deepseek-chat";
        } else {
          if (urlInput.value.trim() === "https://api.deepseek.com/v1") urlInput.value = "";
          if (modelInput.value.trim() === "deepseek-chat") modelInput.value = "";
        }
        updatePresetVisibility();
      });

      root.querySelectorAll("#llm-model-chips .chip-btn").forEach((chip) => {
        chip.addEventListener("click", () => {
          modelInput.value = chip.dataset.model || "";
        });
      });

      testBtn.addEventListener("click", async () => {
        if (testBtn.disabled) return;
        testBox.className = "llm-test-banner hidden";
        testBtn.disabled = true;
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
          testBox.className = "llm-test-banner err";
          testBox.textContent = `✕ 连接失败：${err.message}`;
        } finally {
          testBtn.disabled = false;
          testBtn.textContent = "测试连接";
        }
      });

      form.addEventListener("submit", async (e) => {
        e.preventDefault();
        if (saveBtn.disabled) return;
        saveBtn.disabled = true;
        saveBtn.textContent = "保存中…";
        try {
          await api("/api/settings/llm", {
            method: "PUT",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              provider: provSel.value,
              base_url: urlInput.value.trim(),
              model: modelInput.value.trim(),
              api_key: keyInput.value.trim() || null,
              clear_api_key: Boolean(clearChk && clearChk.checked),
            }),
          });
          closeModal();
          toast("AI 模型接口设置已保存", "success");
          await refreshOverview();
        } catch (err) {
          toast(err.message, "error");
          saveBtn.disabled = false;
          saveBtn.textContent = "保存配置";
        }
      });

      // Tab 3: Reranker toggle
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
            rrMemLabel.textContent = loaded ? "已常驻内存（闲置自动卸载）" : "未占用内存（按需加载）";
          }
          toast(
            enabled ? "已开启本地精排（各 MCP Agent 同步生效）" : "已关闭本地精排并释放内存",
            "success",
            3000
          );
          await refreshOverview();
        } catch (err) {
          e.target.checked = !enabled;
          toast(err.message, "error", 3000);
        } finally {
          if (rrToggle.isConnected) rrToggle.disabled = false;
        }
      });
    },
    { wide: true }
  );
}

async function openAiGapAnalysisModal({ kb = "all", project = "", sub_kb = "" } = {}) {
  if (!state.overview?.llm?.configured) {
    toast("请先配置 DeepSeek 或 OpenAI 兼容接口", "info");
    openLlmSettingsModal();
    return;
  }

  const scopeTitle =
    kb === "all"
      ? "双库全局（理论文献库 + 一手资料库）"
      : kb === "theory"
      ? `理论文献库 / ${sub_kb ? formatSubKbName(sub_kb) : "全部子库"}`
      : `一手资料库 / ${formatProjectName(project)} / ${sub_kb ? formatSubKbName(sub_kb) : "全部子库"}`;

  let latestReport = null;
  try {
    const qs = new URLSearchParams({ kb, project, sub_kb });
    const latestResp = await api(`/api/ai/latest-report?${qs}`);
    latestReport = latestResp.report || null;
  } catch {
    latestReport = null;
  }

  const savedTopic =
    localStorage.getItem(RESEARCH_TOPIC_KEY) ||
    (latestReport && latestReport.research_topic) ||
    "";

  const prioLabel = { high: "高优先", medium: "中优先", low: "低优先" };

  openModal(
    "✦ AI 缺口诊断与写作建议",
    `
    <form class="modal-form" id="modal-ai-gap-form">
      <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap">
        <span class="badge badge-neutral">诊断范围：${esc(scopeTitle)}</span>
        <span style="font-size:12px;color:var(--ink-muted)">仅发送题录、标签与已有摘要，不上传原件全文</span>
      </div>
      <label>
        <span>当前论文选题 / 核心研究问题（可选，有助于 AI 给出更聚焦的建议）</span>
        <input name="research_topic" id="ai-gap-topic" value="${esc(savedTopic)}" placeholder="如：党建引领与乡村片区化发展的内生动力机制研究" />
      </label>
      <div style="display:flex;align-items:center;gap:8px">
        <button type="submit" class="btn btn-primary" id="btn-ai-run-analysis">${latestReport ? "重新 AI 诊断" : "开始 AI 诊断"}</button>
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
      const reportArea = root.querySelector("#ai-gap-report-area");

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
                              <span class="badge badge-neutral">${esc(prioLabel[g.priority] || "中优先")}</span>
                              ${g.sub_kb ? `<span class="badge badge-neutral">${esc(formatSubKbName(g.sub_kb))}</span>` : ""}
                              <span>${esc(g.title)}</span>
                            </div>
                            ${g.note ? `<div style="font-size:12px;color:var(--ink-secondary);margin-top:3px">${esc(g.note)}</div>` : ""}
                          </div>
                        </label>
                      `
                      )
                      .join("")}
                  </div>
                  <div style="display:flex;justify-content:flex-end">
                    <button type="button" class="btn btn-sm btn-secondary" id="btn-ai-import-gaps">将已选缺口加入待补清单</button>
                  </div>
                `
                : `<div style="font-size:12px;color:var(--ink-muted)">本次未识别出新的待补缺口。</div>`
            }
          </div>
        `;

        reportArea.querySelector("#btn-ai-copy-advice")?.addEventListener("click", () => {
          copyPlainText(rep.writing_advice || "", "写作建议已复制");
        });

        reportArea.querySelector("#btn-ai-import-gaps")?.addEventListener("click", async (ev) => {
          const importBtn = ev.currentTarget;
          if (importBtn.disabled) return;
          const chosen = [];
          reportArea.querySelectorAll(".ai-gap-chk").forEach((chk) => {
            if (chk.checked) {
              const g = gaps[Number(chk.dataset.idx)];
              if (g) chosen.push(g);
            }
          });
          if (!chosen.length) {
            toast("请至少勾选一条缺口", "error");
            return;
          }
          importBtn.disabled = true;
          importBtn.textContent = "导入中…";
          try {
            let added = 0;
            for (const g of chosen) {
              await api("/api/gaps", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({
                  kb: g.kb || (kb === "primary" ? "primary" : "theory"),
                  project: g.kb === "primary" ? project || state.selectedProject : "",
                  sub_kb: g.sub_kb || sub_kb || "",
                  title: g.title,
                  note: g.note || "",
                  priority: g.priority || "medium",
                  source: "ai",
                }),
              });
              added += 1;
            }
            toast(`已将 ${added} 条 AI 缺口加入待补清单`, "success");
            await refreshOverview();
            importBtn.textContent = `已加入 ${added} 条 ✓`;
          } catch (err) {
            toast(`导入缺口失败：${err.message}`, "error");
            importBtn.disabled = false;
            importBtn.textContent = "将已选缺口加入待补清单";
          }
        });
      };

      if (latestReport) {
        noteEl.textContent = "已载入上次诊断记录";
        renderReport(latestReport);
      }

      form.addEventListener("submit", async (e) => {
        e.preventDefault();
        if (runBtn.disabled) return;
        const topic = topicInput.value.trim();
        localStorage.setItem(RESEARCH_TOPIC_KEY, topic);
        runBtn.disabled = true;
        runBtn.textContent = "AI 正在诊断…";
        noteEl.textContent = "正在分析题录与缺口，请稍候…";
        try {
          const resp = await api("/api/ai/analyze-gaps", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              kb,
              project,
              sub_kb,
              research_topic: topic,
            }),
          });
          latestReport = resp.report;
          noteEl.textContent = "刚刚更新";
          runBtn.textContent = "重新 AI 诊断";
          renderReport(latestReport);
        } catch (err) {
          noteEl.textContent = "";
          toast(`AI 诊断失败：${err.message}`, "error");
          runBtn.textContent = "重试诊断";
        } finally {
          runBtn.disabled = false;
        }
      });
    }
  );
}

function openMoveFileModal(kb, project, rel_path) {
  const scopedProject =
    kb === "primary"
      ? project ||
        (state.browserScope.kb === "primary" ? state.browserScope.project : "") ||
        state.selectedProject
      : "";
  const projObj = kb === "primary" ? getPrimaryProjectObj(scopedProject) : null;
  const targetProject = kb === "primary" ? projObj?.project || scopedProject : "";
  const subList =
    kb === "theory"
      ? state.overview?.theory?.sub_kbs || []
      : projObj?.sub_kbs || [];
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
      <label>
        <span>选择目标子库</span>
        <select name="target_sub_kb">
          <option value="">（根目录 / 未归类）</option>
          ${subList.map((s) => `<option value="${esc(s.sub_kb)}">${esc(formatSubKbName(s.sub_kb))}</option>`).join("")}
        </select>
      </label>
      <div class="modal-footer">
        <button type="button" class="btn btn-ghost" onclick="closeModal()">取消</button>
        <button type="submit" class="btn btn-primary" id="btn-move-file-submit">确认移动</button>
      </div>
    </form>
    `,
    (root) => {
      root.querySelector("#modal-move-form").addEventListener("submit", async (e) => {
        e.preventDefault();
        const submitBtn = root.querySelector("#btn-move-file-submit");
        if (submitBtn?.disabled) return;
        const target_sub_kb = String(new FormData(e.target).get("target_sub_kb") || "");
        if (submitBtn) {
          submitBtn.disabled = true;
          submitBtn.textContent = "移动中…";
        }
        try {
          await api("/api/file/move", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ kb, project: targetProject, rel_path, target_sub_kb }),
          });
          invalidateFrontendSearchCache();
          closeModal();
          toast("已移动归类（点击同步即可更新检索索引）", "success");
          await refreshOverview();
        } catch (err) {
          toast(err.message, "error");
          if (submitBtn && submitBtn.isConnected) {
            submitBtn.disabled = false;
            submitBtn.textContent = "确认移动";
          }
        }
      });
    }
  );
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
        <span>一手论文项目</span>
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
        <span>优先级</span>
        <select name="priority">
          <option value="high">高优先</option>
          <option value="medium" selected>中优先</option>
          <option value="low">低优先</option>
        </select>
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
              sub_kb: String(fd.get("sub_kb") || ""),
              title: String(fd.get("title") || ""),
              priority: String(fd.get("priority") || "medium"),
              note: String(fd.get("note") || ""),
            }),
          });
          closeModal();
          toast("已添加至待补缺口清单", "success");
          await refreshOverview();
        } catch (err) {
          toast(err.message, "error");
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

async function runSync(kb = "all", project = null, { triggerBtn = null } = {}) {
  const btn = triggerBtn || null;
  if (btn && btn.disabled) return;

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
    const resp = await api("/api/sync", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Task-Id": taskId },
      body: JSON.stringify({ kb, project }),
    });
    invalidateFrontendSearchCache();
    const rep = resp.report || {};
    const added = (rep.theory?.added_count || 0) + (rep.primary?.added_count || 0);
    const updated = (rep.theory?.updated_count || 0) + (rep.primary?.updated_count || 0);
    const deleted = (rep.theory?.deleted_count || 0) + (rep.primary?.deleted_count || 0);
    const warns = (rep.theory?.warnings?.length || 0) + (rep.primary?.warnings?.length || 0);
    const batchNote = formatBatchedSummary(rep);
    toast(
      `同步完成：新增 ${added}、更新 ${updated}、清理 ${deleted}${warns ? `（⚠ ${warns} 条扫描件提醒）` : ""}${batchNote}`,
      "success"
    );
    await refreshOverview();
  } catch (err) {
    toast(`同步失败：${err.message}`, "error");
  } finally {
    unsub();
    if (btn) {
      const rem = Math.max(0, (_syncBtnBusyDepth.get(btn) || 1) - 1);
      if (rem === 0) {
        _syncBtnBusyDepth.delete(btn);
        if (btn.isConnected) {
          btn.disabled = false;
          if (btn === $("btn-banner-sync") && state.overview) {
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

async function uploadFiles(fileList) {
  if (!fileList || !fileList.length) return;
  const allFiles = Array.from(fileList);
  const risFiles = allFiles.filter((f) => /\.ris$/i.test(f.name));
  const docFiles = allFiles.filter((f) => !/\.ris$/i.test(f.name));

  if (docFiles.length) {
    const { kb, project, sub_kb } = state.browserScope;
    const autoSync = $("chk-auto-sync").checked;
    const fd = new FormData();
    fd.append("kb", kb);
    fd.append("project", project);
    fd.append("sub_kb", sub_kb === "__root__" ? "" : sub_kb);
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
      const msg =
        `成功导入 ${resp.saved.length} 个文件` +
        (resp.rejected.length ? `，跳过 ${resp.rejected.length} 个不支持格式` : "") +
        batchNote;
      toast(msg, resp.saved.length ? "success" : "error");
      await refreshOverview();
    } catch (err) {
      setClientTaskState(taskId, {
        kind: "file_upload",
        title: `导入 ${docFiles.length} 个文献文件`,
        status: "error",
        stage_label: "导入失败",
        error: err.message,
        show_in_dock: true,
      });
      toast(err.message, "error");
    }
  }

  if (risFiles.length) {
    if (risFiles.length > 1) {
      toast(`检测到 ${risFiles.length} 个 .ris 文件，将优先预览第一个：${risFiles[0].name}`);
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
  const resp = await api("/api/files?kb=all");
  state.allFilesCache = resp.files || [];
  return state.allFilesCache;
}

function closeGlobalSearchPalette() {
  state.gsearch.open = false;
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
      const pct = hasRerank
        ? `${(h.rerank_score * 100).toFixed(0)}%`
        : h.vector_score !== null && h.vector_score !== undefined
        ? `${(h.vector_score * 100).toFixed(0)}%`
        : "";
      const scope =
        h.kb === "theory"
          ? `理论 · ${h.topic || "根目录"}`
          : `一手 · ${formatProjectName(h.project)}${h.sub_kb ? ` / ${h.sub_kb}` : ""}`;
      return {
        kind: "hit",
        title: h.title || h.relative_path,
        meta: `${scope}${h.location ? ` · ${h.location}` : ""}`,
        excerpt: String(h.content || "").replace(/\s+/g, " ").slice(0, 140),
        badge: pct ? `相关 ${pct}` : "全文命中",
        badgeClass: "badge-success",
        payload: h,
      };
    });
    if (hitRows.length) {
      addGroup("跨双库全文命中", hitRows);
    } else {
      addGroup("跨双库全文命中", [
        {
          kind: "workbench",
          title: `未找到「${q}」的原文片段，前往混合检索台调整条件`,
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
      meta: "打开完整双库检索视图，支持按项目、标签与精确原话子串筛选",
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
      const extra = [f.author || f.author_or_role, f.year_or_date, (f.tags || []).slice(0, 3).join("、")]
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
        query: q,
        mode: "hybrid",
        top_k: 8,
        rerank: Boolean(state.overview?.reranker?.enabled ?? true),
      }),
    });
    if (reqSeq !== state.gsearch.fulltextReqSeq) return;
    state.gsearch.fulltextQuery = q;
    state.gsearch.fulltextHits = resp.hits || [];
    state.gsearch.activeIdx = 0;
    if (gbar) {
      if (resp.timing_ms) {
        const tm = resp.timing_ms;
        gbar.classList.remove("hidden");
        gbar.textContent = `✓ 全文检索完成：总耗时 ${formatDuration(tm.total_ms)}（向量化 ${formatDuration(tm.embed_ms)} · 召回 ${formatDuration(tm.recall_ms)}${tm.rerank_ms > 0 ? ` · 重排 ${formatDuration(tm.rerank_ms)}` : ""}）· 命中 ${resp.count ?? (resp.hits || []).length} 条`;
      } else {
        gbar.classList.add("hidden");
        gbar.textContent = "";
      }
    }
  } catch (err) {
    if (reqSeq !== state.gsearch.fulltextReqSeq) return;
    if (gbar) {
      gbar.classList.add("hidden");
      gbar.textContent = "";
    }
    toast(`全文检索失败：${err.message}`, "error");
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
    await openBrowserScope(f.kb, f.project || "", f.sub_kb || "__root__");
    await openDocDrawer(f.kb, f.project || "", relPath, "preview");
  } else if (item.kind === "scope") {
    const s = item.payload;
    await openBrowserScope(s.kb, s.project || "", s.sub_kb || "");
  } else if (item.kind === "gap") {
    const g = item.payload;
    if (g.sub_kb) {
      await openBrowserScope(g.kb, g.project || "", g.sub_kb);
    } else {
      if (g.kb === "primary" && g.project) {
        selectPrimaryProject(g.project, { recordHistory: false });
      }
      switchView("dashboard");
    }
  } else if (item.kind === "hit") {
    const h = item.payload;
    await openDocDrawer(h.kb, h.project || "", h.relative_path, "chunks");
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

  $("btn-sync-all").addEventListener("click", () =>
    runSync("all", null, { triggerBtn: $("btn-sync-all") })
  );
  $("btn-open-settings")?.addEventListener("click", () => openSettingsModal("clipper"));
  $("btn-banner-sync").addEventListener("click", async () => {
    const btn = $("btn-banner-sync");
    const s = state.overview?.summary || {};
    const isWarningOnly =
      btn?.dataset?.mode === "warning" ||
      ((s.pending_sync_count || 0) === 0 && (s.warning_count || 0) > 0);
    if (isWarningOnly) {
      try {
        await openWarningFilesView();
      } catch (err) {
        toast(err.message, "error");
      }
      return;
    }
    await runSync("all", null, { triggerBtn: btn });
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
        msg = `盘点已刷新：当前有 ${s.warning_count} 份扫描件待识别`;
      }
      toast(msg, s.pending_sync_count > 0 ? "info" : "success", 3000);
    } catch (err) {
      toast(`刷新盘点失败：${err.message}`, "error", 3000);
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
      sub_kb: sub_kb === "__root__" ? "" : sub_kb,
    });
  });
  $("btn-dash-add-gap").addEventListener("click", openAddGlobalGapModal);
  $("btn-dash-new-theory-sub").addEventListener("click", () => openCreateSubKbModal("theory", ""));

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
  $("btn-rename-subkb").addEventListener("click", async (e) => {
    const btn = e.currentTarget;
    if (btn.disabled) return;
    const { kb, project, sub_kb } = state.browserScope;
    const next = prompt("请输入新的子知识库名称（支持一级或二级路径）：", sub_kb);
    const trimmed = next ? next.trim() : "";
    if (!trimmed || trimmed === sub_kb) return;
    btn.disabled = true;
    try {
      await api("/api/subkb/rename", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ kb, project, old_sub_kb: sub_kb, new_sub_kb: trimmed }),
      });
      updateNavHistoryForSubKbRename(kb, project, sub_kb, trimmed);
      invalidateFrontendSearchCache();
      toast(`已重命名为：${trimmed}`, "success");
      await refreshOverview();
      await openBrowserScope(kb, project, trimmed);
    } catch (err) {
      toast(err.message, "error");
    } finally {
      btn.disabled = false;
    }
  });
  $("btn-delete-subkb").addEventListener("click", async (e) => {
    const btn = e.currentTarget;
    if (btn.disabled) return;
    const { kb, project, sub_kb } = state.browserScope;
    const subLabel = formatSubKbName(sub_kb);
    if (!confirm(`确定删除子库「${subLabel}」？`)) return;
    btn.disabled = true;
    try {
      await api("/api/subkb/delete", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ kb, project, sub_kb }),
      });
      pruneNavHistoryForSubKbDelete(kb, project, sub_kb);
      invalidateFrontendSearchCache();
      toast(`已删除子库：${subLabel}`, "success");
      await refreshOverview();
      await openBrowserScope(kb, project, "");
    } catch (err) {
      toast(err.message, "error");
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
      toast(err.message, "error");
    } finally {
      btn.disabled = false;
    }
  });

  // Quick gap form in browser view
  $("form-quick-gap").addEventListener("submit", async (e) => {
    e.preventDefault();
    const form = e.currentTarget;
    const submitBtn = form.querySelector('button[type="submit"]');
    if (submitBtn?.disabled) return;
    const title = $("input-quick-gap-title").value.trim();
    if (!title) return;
    const { kb, project, sub_kb } = state.browserScope;
    if (submitBtn) submitBtn.disabled = true;
    try {
      await api("/api/gaps", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          kb,
          project: kb === "primary" ? project : "",
          sub_kb: sub_kb === "__root__" ? "" : sub_kb,
          title,
          priority: $("input-quick-gap-priority").value,
        }),
      });
      $("input-quick-gap-title").value = "";
      toast("已记录缺口条目", "success");
      await refreshOverview();
    } catch (err) {
      toast(err.message, "error");
    } finally {
      if (submitBtn) submitBtn.disabled = false;
    }
  });
  $("chk-show-done-gaps").addEventListener("change", async () => {
    try {
      await refreshBrowserView();
    } catch (err) {
      toast(err.message, "error");
    }
  });

  // Upload dropzone
  const dz = $("upload-dropzone");
  const dzTrigger = $("dropzone-trigger");
  const fileIn = $("file-upload-input");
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
    uploadFiles(fileIn.files);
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
      const dropped = await extractDroppedFiles(e.dataTransfer);
      const bundle = buildRisFolderBundle(dropped);
      if (bundle && bundle.availableRelPaths.length > 0) {
        openRisImportModal(bundle);
        return;
      }
      await uploadFiles(dropped);
    } catch (err) {
      toast(`处理拖拽文件失败：${err.message}`, "error");
    }
  });

  // Table filters
  $("filter-search").addEventListener("input", renderFileTable);
  $("filter-status").addEventListener("change", renderFileTable);
  $("filter-clean-status").addEventListener("change", renderFileTable);

  // Search view
  $("search-kb-toggle").querySelectorAll(".toggle-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.searchKb = btn.dataset.kb;
      $("search-kb-toggle").querySelectorAll(".toggle-btn").forEach((x) => x.classList.toggle("active", x === btn));
      syncSearchSelectors();
    });
  });
  $("search-project").addEventListener("change", syncSearchSelectors);
  $("form-search").addEventListener("submit", runSearch);

  // Cleaning project selector
  $("cleaning-project-select").addEventListener("change", async () => {
    if ($("cleaning-project-select").value) {
      state.selectedProject = $("cleaning-project-select").value;
    }
    try {
      await refreshCleaningView();
    } catch (err) {
      toast(err.message, "error");
    }
  });

  // Drawer events
  $("drawer-backdrop").addEventListener("click", closeDocDrawer);
  $("btn-drawer-close").addEventListener("click", closeDocDrawer);
  $("btn-drawer-expand").addEventListener("click", () => {
    const d = $("doc-drawer");
    d.classList.toggle("expanded");
    $("btn-drawer-expand").textContent = d.classList.contains("expanded") ? "收窄" : "宽屏";
  });
  $("btn-drawer-reveal").addEventListener("click", async (e) => {
    const btn = e.currentTarget;
    if (!state.drawerDoc || btn.disabled) return;
    btn.disabled = true;
    try {
      await api("/api/file/reveal", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          kb: state.drawerDoc.kb,
          project: state.drawerDoc.project,
          rel_path: state.drawerDoc.relative_path,
          mode: "reveal",
        }),
      });
    } catch (err) {
      toast(err.message, "error");
    } finally {
      btn.disabled = false;
    }
  });
  $("btn-drawer-open").addEventListener("click", async (e) => {
    const btn = e.currentTarget;
    if (!state.drawerDoc || btn.disabled) return;
    btn.disabled = true;
    try {
      await api("/api/file/reveal", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          kb: state.drawerDoc.kb,
          project: state.drawerDoc.project,
          rel_path: state.drawerDoc.relative_path,
          mode: "open",
        }),
      });
    } catch (err) {
      toast(err.message, "error");
    } finally {
      btn.disabled = false;
    }
  });
  document.querySelectorAll(".drawer-tab").forEach((b) => {
    b.addEventListener("click", () => setDrawerTab(b.dataset.tab));
  });
  $("form-annotation").addEventListener("submit", async (e) => {
    e.preventDefault();
    const saveBtn = $("btn-save-annotation");
    if (!state.drawerDoc || saveBtn?.disabled) return;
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
          kb: state.drawerDoc.kb,
          project: state.drawerDoc.project,
          relative_path: state.drawerDoc.relative_path,
          year_or_date: $("ann-year").value,
          author_or_role: $("ann-author").value,
          tags,
          clean_status: $("ann-clean-status").value,
          note: $("ann-note").value,
        }),
      });
      invalidateFrontendSearchCache();
      toast("标注已保存（AI 检索已同步可见）", "success");
      await refreshOverview();
    } catch (err) {
      toast(err.message, "error");
    } finally {
      if (saveBtn) {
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
    const tag = (e.target && e.target.tagName ? e.target.tagName : "").toLowerCase();
    const isEditing =
      tag === "input" || tag === "textarea" || (e.target && e.target.isContentEditable);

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
      closeProjectMenu();
      if (state.gsearch.open) {
        closeGlobalSearchPalette();
      } else if (isModalOpen()) {
        closeModal();
      } else if (isDocDrawerOpen()) {
        closeDocDrawer();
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

window.closeModal = closeModal;

document.addEventListener("DOMContentLoaded", async () => {
  wireEvents();
  initTaskStream();
  try {
    await refreshOverview();
    pushNavHistory();
    if (window.location?.hash === "#clipper") await openSettingsModal("clipper");
  } catch (err) {
    toast(`初始化失败：${err.message}`, "error");
  }
});
