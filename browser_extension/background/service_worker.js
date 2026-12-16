const API_BASE = "http://127.0.0.1:8765";
const DEVICE_KEY = "paperRagClipperDevice";
const HANDOVER_KEY = "paperRagPendingHandover";
const HANDOVER_RESULT_KEY = "paperRagLastHandoverResult";
const HANDOVER_TTL_MS = 5 * 60 * 1000;
const HANDOVER_START_TIME_TOLERANCE_MS = 2000;
const MAX_INLINE_PDF_BYTES = 60 * 1024 * 1024;
const LOCAL_API_TIMEOUT_MS = 15000;
const LOCAL_IMPORT_TIMEOUT_MS = 60000;
const PDF_FETCH_TIMEOUT_MS = 30000;
const PROBE_FETCH_TIMEOUT_MS = 3500;

const ALARM_BADGE_CLEAR = "paperRagClearBadge";
const ALARM_HANDOVER_EXPIRE = "paperRagHandoverExpire";

const inFlightDownloadIds = new Set();

const MULTI_LEVEL_PUBLIC_SUFFIXES = new Set([
  "edu.cn",
  "ac.cn",
  "com.cn",
  "org.cn",
  "gov.cn",
  "net.cn",
  "co.uk",
  "ac.uk",
  "org.uk",
  "co.jp",
  "ac.jp",
  "com.hk",
  "edu.hk",
  "edu.tw",
  "com.tw",
]);

function parseHttpUrl(raw) {
  let s = String(raw || "").trim();
  if (!s) return null;
  if (s.startsWith("blob:")) {
    s = s.slice(5);
  }
  try {
    const u = new URL(s);
    if (u.protocol === "http:" || u.protocol === "https:") {
      return u;
    }
  } catch {
    // ignore malformed URL
  }
  return null;
}

function extractHostname(raw) {
  const u = parseHttpUrl(raw);
  return u ? u.hostname.toLowerCase().replace(/\.+$/, "") : "";
}

function getRegistrableDomain(host) {
  const clean = String(host || "").toLowerCase().replace(/\.+$/, "");
  if (!clean) return "";
  if (clean === "localhost" || /^[\d.]+$/.test(clean) || clean.includes(":")) {
    return clean;
  }
  const parts = clean.split(".").filter(Boolean);
  if (parts.length <= 2) return clean;
  const lastTwo = parts.slice(-2).join(".");
  if (MULTI_LEVEL_PUBLIC_SUFFIXES.has(lastTwo) && parts.length >= 3) {
    return parts.slice(-3).join(".");
  }
  return lastTwo;
}

function hostsRelated(hostA, hostB) {
  const a = String(hostA || "").toLowerCase().replace(/\.+$/, "");
  const b = String(hostB || "").toLowerCase().replace(/\.+$/, "");
  if (!a || !b) return false;
  if (a === b) return true;
  return getRegistrableDomain(a) === getRegistrableDomain(b);
}

function isCnkiHost(host) {
  return /(?:^|\.)cnki\.(?:net|com\.cn|cn)$/i.test(String(host || ""));
}

function isWebVpnHost(host) {
  return /(?:^|[.-])(?:webvpn|libvpn|vpn|ezproxy|wengine|carsi)(?:[.-]|$)/i.test(String(host || ""));
}

function isSameOriginHttp(urlA, urlB) {
  const a = parseHttpUrl(urlA);
  const b = parseHttpUrl(urlB);
  return Boolean(a && b && a.origin === b.origin);
}

function parseTimestampMs(raw) {
  if (typeof raw === "number" && Number.isFinite(raw)) {
    return raw;
  }
  if (typeof raw === "string" && raw.trim()) {
    const parsed = Date.parse(raw);
    if (Number.isFinite(parsed)) return parsed;
  }
  return NaN;
}

function isDownloadTimestampValid(item, pending) {
  const armedAt = Number(pending?.armedAt || 0);
  if (!armedAt) return true;
  const startMs = parseTimestampMs(item?.startTime);
  if (Number.isFinite(startMs)) {
    return startMs >= armedAt - HANDOVER_START_TIME_TOLERANCE_MS;
  }
  const endMs = parseTimestampMs(item?.endTime);
  if (Number.isFinite(endMs)) {
    return endMs >= armedAt - HANDOVER_START_TIME_TOLERANCE_MS;
  }
  return false;
}

function isDownloadSourceMatch(item, pending) {
  const downloadHost = extractHostname(item?.finalUrl || item?.url || "");
  const referrerHost = extractHostname(item?.referrer || "");
  const candHosts = [downloadHost, referrerHost].filter(Boolean);
  if (!candHosts.length) {
    return true;
  }
  const sourceHost = String(
    pending?.sourceHost || extractHostname(pending?.sourceUrl || pending?.metadata?.url || "")
  ).toLowerCase();
  const pdfHost = String(
    pending?.pdfHost || extractHostname(pending?.metadata?.pdf_url || "")
  ).toLowerCase();
  if (!sourceHost && !pdfHost) {
    return true;
  }
  return candHosts.some(
    (h) =>
      hostsRelated(h, sourceHost) ||
      hostsRelated(h, pdfHost) ||
      isCnkiHost(h) ||
      isWebVpnHost(h)
  );
}

function base64ToBlob(base64, mimeType = "application/pdf") {
  const binary = atob(base64);
  const len = binary.length;
  const bytes = new Uint8Array(len);
  for (let i = 0; i < len; i += 1) {
    bytes[i] = binary.charCodeAt(i);
  }
  return new Blob([bytes], { type: mimeType || "application/pdf" });
}

async function setBadge(text, color = "#3b668c") {
  try {
    await chrome.action.setBadgeText({ text });
    if (text) {
      await chrome.action.setBadgeBackgroundColor({ color });
    }
  } catch {
    // ignore badge errors
  }
}

async function clearAlarm(name) {
  try {
    if (chrome.alarms?.clear) {
      await chrome.alarms.clear(name);
    }
  } catch {
    // ignore alarm clear errors
  }
}

async function scheduleBadgeClear(delayMs = 3500) {
  try {
    if (chrome.alarms?.create) {
      await chrome.alarms.create(ALARM_BADGE_CLEAR, {
        when: Date.now() + Math.max(1000, Number(delayMs) || 3500),
      });
    }
  } catch {
    // ignore alarm errors
  }
}

async function scheduleHandoverExpire(expiresAt) {
  try {
    if (chrome.alarms?.create) {
      await chrome.alarms.create(ALARM_HANDOVER_EXPIRE, {
        when: Math.max(Date.now() + 1000, Number(expiresAt) || Date.now() + HANDOVER_TTL_MS),
      });
    }
  } catch {
    // ignore alarm errors
  }
}

async function fetchWithTimeout(url, options = {}, timeoutMs = LOCAL_API_TIMEOUT_MS) {
  const { timeoutMs: optTimeout, signal: externalSignal, ...rest } = options || {};
  const effectiveTimeout =
    Number.isFinite(Number(optTimeout)) && Number(optTimeout) > 0
      ? Number(optTimeout)
      : Number(timeoutMs);

  if (typeof AbortController !== "function" || !(effectiveTimeout > 0)) {
    return fetch(url, externalSignal ? { ...rest, signal: externalSignal } : rest);
  }

  const controller = new AbortController();
  let timedOut = false;
  const timeoutSignal =
    typeof AbortSignal !== "undefined" && typeof AbortSignal.timeout === "function"
      ? AbortSignal.timeout(effectiveTimeout)
      : null;

  const onTimeoutAbort = () => {
    timedOut = true;
    controller.abort();
  };
  if (timeoutSignal) {
    if (timeoutSignal.aborted) {
      onTimeoutAbort();
    } else if (typeof timeoutSignal.addEventListener === "function") {
      timeoutSignal.addEventListener("abort", onTimeoutAbort, { once: true });
    }
  }

  const onExternalAbort = () => controller.abort();
  if (externalSignal) {
    if (externalSignal.aborted) {
      controller.abort();
    } else if (typeof externalSignal.addEventListener === "function") {
      externalSignal.addEventListener("abort", onExternalAbort, { once: true });
    }
  }

  try {
    return await fetch(url, { ...rest, signal: controller.signal });
  } catch (err) {
    if (timedOut || err?.name === "AbortError" || err?.name === "TimeoutError") {
      const timeoutErr = new Error(
        `请求超时（超过 ${Math.max(1, Math.round(effectiveTimeout / 1000))} 秒）`
      );
      timeoutErr.name = "TimeoutError";
      timeoutErr.isTimeout = true;
      throw timeoutErr;
    }
    throw err;
  } finally {
    if (timeoutSignal && typeof timeoutSignal.removeEventListener === "function") {
      timeoutSignal.removeEventListener("abort", onTimeoutAbort);
    }
    if (externalSignal && typeof externalSignal.removeEventListener === "function") {
      externalSignal.removeEventListener("abort", onExternalAbort);
    }
  }
}

async function savedDevice() {
  await chrome.storage.local.setAccessLevel({ accessLevel: "TRUSTED_CONTEXTS" });
  return (await chrome.storage.local.get([DEVICE_KEY]))[DEVICE_KEY] || null;
}

async function fetchJson(path, options = {}, candidate = null) {
  const headers = { ...(options.headers || {}) };
  if (String(path || "").startsWith("/api/clipper/")) {
    headers["X-PaperRAG-Clipper"] = "1";
  }
  const isImport = path === "/api/clipper/import" || path === "/api/clipper/snapshot";
  const protectedPath = path === "/api/clipper/targets" || isImport;
  const device = protectedPath ? candidate || await savedDevice() : null;
  if (protectedPath && device?.token) headers["X-PaperRAG-Token"] = device.token;
  if (isImport && !device?.token) {
    throw Object.assign(new Error("请先在工作台配对浏览器。"), { code: "pairing_required" });
  }
  const timeoutMs =
    options.timeoutMs ||
    (isImport
      ? LOCAL_IMPORT_TIMEOUT_MS
      : LOCAL_API_TIMEOUT_MS);
  const res = await fetchWithTimeout(
    `${API_BASE}${path}`,
    {
      ...options,
      headers,
      credentials: "omit",
      redirect: "error",
      cache: "no-store",
    },
    timeoutMs
  );
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    const error = new Error(data.error || `本地服务返回错误 (${res.status})`);
    error.code = data.code;
    if (protectedPath && device && !candidate &&
        ["pairing_required", "manual_token_required"].includes(data.code)) {
      if ((await savedDevice())?.token === device.token) {
        await chrome.storage.local.remove([DEVICE_KEY]);
        await cancelHandover();
      }
      error.revoked = true;
    }
    if (path === "/api/clipper/targets" && [404, 405].includes(res.status)) {
      error.code = "upgrade_required";
    }
    throw error;
  }
  return data;
}

async function connectClipper({ code, manual }) {
  const input = String(code || "").trim();
  if (!input || (!manual && !/^\d{8}$/.test(input))) {
    throw new Error(manual ? "请输入管理员口令。" : "请输入 8 位数字配对码。");
  }
  let device;
  if (manual) {
    device = { token: input, id: "manual" };
    await fetchJson("/api/clipper/targets", { method: "POST" }, device);
  } else {
    const res = await fetchJson("/api/clipper/pair", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ code: input }),
    });
    if (!res.ok || !res.id || !res.token) throw new Error("请升级工作台后重新配对。");
    device = { id: res.id, token: res.token };
  }
  await chrome.storage.local.setAccessLevel({ accessLevel: "TRUSTED_CONTEXTS" });
  await cancelHandover();
  await chrome.storage.session.remove([HANDOVER_RESULT_KEY]);
  await chrome.storage.local.set({ [DEVICE_KEY]: device });
  return { ok: true };
}

async function fetchPdfInTabContext(tabId, pdfUrl, timeoutMs = PDF_FETCH_TIMEOUT_MS) {
  if (!tabId || !chrome.scripting?.executeScript) {
    return { ok: false, reason: "unavailable" };
  }
  try {
    const results = await chrome.scripting.executeScript({
      target: { tabId },
      func: async (url, maxBytes, fetchTimeoutMs) => {
        let timedOut = false;
        let timeoutSignal = null;
        let onTimeoutAbort = null;
        try {
          const fetchOpts = { credentials: "include" };
          if (typeof AbortController === "function" && fetchTimeoutMs > 0) {
            const controller = new AbortController();
            fetchOpts.signal = controller.signal;
            if (typeof AbortSignal !== "undefined" && typeof AbortSignal.timeout === "function") {
              timeoutSignal = AbortSignal.timeout(fetchTimeoutMs);
              onTimeoutAbort = () => {
                timedOut = true;
                controller.abort();
              };
              if (timeoutSignal.aborted) {
                onTimeoutAbort();
              } else if (typeof timeoutSignal.addEventListener === "function") {
                timeoutSignal.addEventListener("abort", onTimeoutAbort, { once: true });
              }
            }
          }
          const resp = await fetch(url, fetchOpts);
          if (!resp.ok) {
            return { ok: false, reason: "http_error", status: resp.status };
          }
          const buf = await resp.arrayBuffer();
          if (!buf || buf.byteLength < 5) {
            return { ok: false, reason: "not_pdf" };
          }
          const bytes = new Uint8Array(buf);
          const headStr = new TextDecoder().decode(bytes.subarray(0, 16)).trimStart();
          if (!headStr.startsWith("%PDF-")) {
            return { ok: false, reason: "not_pdf" };
          }
          if (bytes.byteLength > maxBytes) {
            return { ok: false, reason: "too_large", size: bytes.byteLength };
          }
          const CHUNK = 0x8000;
          let binary = "";
          for (let i = 0; i < bytes.length; i += CHUNK) {
            binary += String.fromCharCode.apply(null, bytes.subarray(i, i + CHUNK));
          }
          return {
            ok: true,
            base64: btoa(binary),
            mimeType: resp.headers.get("content-type") || "application/pdf",
          };
        } catch (err) {
          if (timedOut || err?.name === "AbortError" || err?.name === "TimeoutError") {
            return { ok: false, reason: "timeout" };
          }
          return {
            ok: false,
            reason: "fetch_error",
            error: err && err.message ? err.message : String(err),
          };
        } finally {
          if (
            timeoutSignal &&
            onTimeoutAbort &&
            typeof timeoutSignal.removeEventListener === "function"
          ) {
            timeoutSignal.removeEventListener("abort", onTimeoutAbort);
          }
        }
      },
      args: [pdfUrl, MAX_INLINE_PDF_BYTES, timeoutMs],
    });
    return (results && results[0] && results[0].result) || { ok: false, reason: "empty_result" };
  } catch (err) {
    return {
      ok: false,
      reason: "inject_failed",
      error: err && err.message ? err.message : String(err),
    };
  }
}

async function directFetchPdfAndImport({ target, metadata, tabId, pageUrl }) {
  const pdfUrl = String(metadata?.pdf_url || "").trim();
  if (!pdfUrl) {
    return {
      ok: false,
      needs_manual_download: true,
      message: "未检测到可直接抓取的 PDF 链接，请点击页面下载或改用「等待页面下载并自动入库（过验证码）」。",
    };
  }

  let activeTabId = tabId;
  let activePageUrl = String(pageUrl || metadata?.url || "").trim();
  if (!activeTabId && chrome.tabs?.query) {
    try {
      const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
      if (tab && tab.id) {
        activeTabId = tab.id;
        if (!activePageUrl && tab.url) activePageUrl = tab.url;
      }
    } catch {
      // ignore tab query error
    }
  }

  let blob = null;
  if (activeTabId && isSameOriginHttp(pdfUrl, activePageUrl)) {
    const tabRes = await fetchPdfInTabContext(activeTabId, pdfUrl);
    if (tabRes.ok && tabRes.base64) {
      blob = base64ToBlob(tabRes.base64, tabRes.mimeType);
    } else if (tabRes.reason === "not_pdf") {
      return {
        ok: false,
        needs_manual_download: true,
        message: "检测到知网验证码或登录拦截页面：请点下面「等待页面下载并自动入库（过验证码）」，再在页面点「PDF下载」并完成验证。",
      };
    } else if (tabRes.reason === "too_large") {
      return {
        ok: false,
        needs_manual_download: true,
        message: "该 PDF 体积较大，请改用「等待页面下载并自动入库（过验证码）」通过浏览器下载后自动入库。",
      };
    } else if (tabRes.reason === "timeout") {
      return {
        ok: false,
        needs_manual_download: true,
        message: "抓取 PDF 超时，请改用「等待页面下载并自动入库（过验证码）」通过浏览器下载后自动入库。",
      };
    } else if (tabRes.reason === "http_error") {
      return {
        ok: false,
        needs_manual_download: true,
        message: `同源抓取 PDF 返回 HTTP ${tabRes.status}（可能受验证码或登录态限制），请改用「等待页面下载并自动入库（过验证码）」。`,
      };
    }
    // If executeScript failed (e.g. built-in PDF viewer tab), fall back to SW fetch below.
  }

  if (!blob) {
    try {
      const resp = await fetchWithTimeout(pdfUrl, { credentials: "omit" }, PDF_FETCH_TIMEOUT_MS);
      if (!resp.ok) {
        return {
          ok: false,
          needs_manual_download: true,
          message: `抓取 PDF 返回 HTTP ${resp.status}（可能受验证码或登录态限制），请改用「等待页面下载并自动入库（过验证码）」。`,
        };
      }
      blob = await resp.blob();
    } catch (err) {
      return {
        ok: false,
        needs_manual_download: true,
        message: err?.isTimeout
          ? "直接拉取 PDF 超时，请使用「等待页面下载并自动入库（过验证码）」通过浏览器下载。"
          : "直接拉取 PDF 被跨站 CORS、验证码或校园网登录态拦截，请使用「等待页面下载并自动入库（过验证码）」。",
      };
    }

    const headBuf = new Uint8Array(await blob.slice(0, 16).arrayBuffer());
    const headStr = new TextDecoder().decode(headBuf).trimStart();
    if (!headStr.startsWith("%PDF-")) {
      return {
        ok: false,
        needs_manual_download: true,
        message: "检测到知网验证码或登录拦截页面：请点下面「等待页面下载并自动入库（过验证码）」，再在页面点「PDF下载」并完成验证。",
      };
    }
  }

  const fd = new FormData();
  fd.append("kb", target?.kb || "theory");
  fd.append("project", target?.project || "");
  fd.append("sub_kb", target?.sub_kb || "");
  fd.append("auto_sync", target?.auto_sync !== false ? "true" : "false");
  fd.append("sync_mode", "background");
  fd.append("metadata", JSON.stringify(metadata || {}));
  const safeName = `${(metadata?.title || "paper").slice(0, 60)}.pdf`;
  fd.append("file", blob, safeName);

  const imported = await fetchJson("/api/clipper/import", {
    method: "POST",
    body: fd,
  });
  await setBadge("✓", "#047857");
  await scheduleBadgeClear(3500);
  return imported;
}

async function saveMetadataCardOnly({ target, metadata }) {
  const imported = await fetchJson("/api/clipper/import", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      kb: target?.kb || "theory",
      project: target?.project || "",
      sub_kb: target?.sub_kb || "",
      auto_sync: target?.auto_sync !== false,
      sync_mode: "background",
      metadata: metadata || {},
    }),
  });
  await setBadge("✓", "#047857");
  await scheduleBadgeClear(3500);
  return imported;
}

async function saveSnapshot({ tabId, pageUrl, target, metadata }) {
  const url = parseHttpUrl(pageUrl);
  if (!tabId || !url || !/^https?:\/\//i.test(pageUrl) ||
      /^(localhost\.?|127\..*|0\.0\.0\.0|\[::1\])$/i.test(url.hostname)) {
    throw new Error("请在公开的新闻、公告或文章正文页保存快照。");
  }
  await fetchJson("/api/clipper/targets", { method: "POST" });
  const tab = await chrome.tabs.get(tabId);
  if (tab.url !== pageUrl) throw new Error("页面已切换，请重新打开插件。");
  let captured;
  try {
    [captured] = await chrome.scripting.executeScript({
      target: { tabId }, files: ["content/snapshot.js"],
    });
  } catch {
    throw new Error("无法读取此页。请确认页面允许扩展访问，且已加载正文。");
  }
  const snapshot = captured?.result;
  if (snapshot?.error) throw new Error(snapshot.error);
  if (!snapshot?.tree || !snapshot.url || (await chrome.tabs.get(tabId)).url !== pageUrl) {
    throw new Error("页面已变化或无法归档，未保存快照。");
  }
  const body = JSON.stringify({
    kb: target.kb, project: target.project, sub_kb: target.sub_kb,
    auto_sync: target.auto_sync, sync_mode: "background",
    metadata: {
      title: metadata.title, journal: metadata.journal, published: metadata.published,
      keywords: metadata.keywords,
    },
    snapshot,
  });
  if (new Blob([body]).size > 8 * 1024 * 1024) throw new Error("快照超过 8 MiB，未保存。");
  const result = await fetchJson("/api/clipper/snapshot", {
    method: "POST", headers: { "Content-Type": "application/json" }, body,
  });
  await setBadge("✓", "#047857");
  await scheduleBadgeClear(3500);
  return result;
}

async function armHandover({ target, metadata, pageUrl }) {
  const now = Date.now();
  const sourceUrl = String(pageUrl || metadata?.url || "").trim();
  const payload = {
    target,
    metadata,
    sourceUrl,
    sourceHost: extractHostname(sourceUrl),
    pdfHost: extractHostname(metadata?.pdf_url || ""),
    armedAt: now,
    expiresAt: now + HANDOVER_TTL_MS,
  };
  await chrome.storage.session.set({
    [HANDOVER_KEY]: payload,
    [HANDOVER_RESULT_KEY]: null,
  });
  await clearAlarm(ALARM_BADGE_CLEAR);
  await scheduleHandoverExpire(payload.expiresAt);
  await setBadge("等", "#b45309");
  return { ok: true, handover: payload };
}

async function cancelHandover() {
  await chrome.storage.session.remove([HANDOVER_KEY]);
  await clearAlarm(ALARM_HANDOVER_EXPIRE);
  await clearAlarm(ALARM_BADGE_CLEAR);
  await setBadge("");
  return { ok: true };
}

async function getHandoverStatus() {
  const stored = await chrome.storage.session.get([HANDOVER_KEY, HANDOVER_RESULT_KEY]);
  let pending = stored[HANDOVER_KEY] || null;
  if (pending && Date.now() > Number(pending.expiresAt || 0)) {
    await chrome.storage.session.remove([HANDOVER_KEY]);
    await clearAlarm(ALARM_HANDOVER_EXPIRE);
    await setBadge("");
    pending = null;
  }
  return {
    pending,
    lastResult: stored[HANDOVER_RESULT_KEY] || null,
  };
}

async function probePdfUrl(rawUrl) {
  const u = parseHttpUrl(rawUrl);
  if (!u) return { ok: true, is_pdf: false };
  try {
    const resp = await fetchWithTimeout(
      u.href,
      { method: "HEAD", credentials: "omit" },
      PROBE_FETCH_TIMEOUT_MS
    );
    const ct = resp.headers?.get?.("content-type") || "";
    return { ok: true, is_pdf: Boolean(resp.ok && /application\/pdf/i.test(ct)) };
  } catch {
    return { ok: true, is_pdf: false };
  }
}

async function handleDownloadChanged(delta) {
  if (!delta?.state || delta.state.current !== "complete") return;
  if (inFlightDownloadIds.has(delta.id)) return;

  const stored = await chrome.storage.session.get([HANDOVER_KEY]);
  const pending = stored[HANDOVER_KEY];
  if (!pending) return;

  if (Date.now() > Number(pending.expiresAt || 0)) {
    await chrome.storage.session.remove([HANDOVER_KEY]);
    await clearAlarm(ALARM_HANDOVER_EXPIRE);
    await setBadge("");
    return;
  }

  let items = [];
  try {
    items = await chrome.downloads.search({ id: delta.id });
  } catch {
    return;
  }
  const item = items && items[0];
  if (!item || !item.filename) return;
  if (!/\.pdf$/i.test(item.filename)) return;
  if (!isDownloadTimestampValid(item, pending)) return;
  if (!isDownloadSourceMatch(item, pending)) return;

  inFlightDownloadIds.add(delta.id);
  try {
    const res = await fetchJson("/api/clipper/import", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        kb: pending.target?.kb || "theory",
        project: pending.target?.project || "",
        sub_kb: pending.target?.sub_kb || "",
        auto_sync: pending.target?.auto_sync !== false,
        sync_mode: "background",
        local_downloaded_path: item.filename,
        trash_downloaded_source: true,
        metadata: pending.metadata || {},
      }),
    });
    await chrome.storage.session.remove([HANDOVER_KEY]);
    await clearAlarm(ALARM_HANDOVER_EXPIRE);
    await chrome.storage.session.set({
      [HANDOVER_RESULT_KEY]: {
        ok: true,
        result: res,
        finishedAt: Date.now(),
      },
    });
    await setBadge("✓", "#047857");
    await scheduleBadgeClear(5000);
  } catch (err) {
    await chrome.storage.session.set({
      [HANDOVER_RESULT_KEY]: {
        ok: false,
        error: err?.message || String(err),
        finishedAt: Date.now(),
      },
    });
    await setBadge("!", "#be123c");
    await scheduleBadgeClear(5000);
  } finally {
    inFlightDownloadIds.delete(delta.id);
  }
}

async function handleAlarm(alarm) {
  if (!alarm?.name) return;
  if (alarm.name === ALARM_HANDOVER_EXPIRE) {
    const stored = await chrome.storage.session.get([HANDOVER_KEY]);
    const pending = stored[HANDOVER_KEY];
    if (!pending || Date.now() >= Number(pending.expiresAt || 0)) {
      await chrome.storage.session.remove([HANDOVER_KEY]);
      await setBadge("");
    }
    return;
  }
  if (alarm.name === ALARM_BADGE_CLEAR) {
    const stored = await chrome.storage.session.get([HANDOVER_KEY]);
    const pending = stored[HANDOVER_KEY];
    if (pending && Date.now() < Number(pending.expiresAt || 0)) {
      await setBadge("等", "#b45309");
    } else {
      if (pending) {
        await chrome.storage.session.remove([HANDOVER_KEY]);
      }
      await setBadge("");
    }
  }
}

if (typeof chrome !== "undefined") {
  chrome.downloads?.onChanged?.addListener((delta) => {
    handleDownloadChanged(delta);
  });

  chrome.alarms?.onAlarm?.addListener((alarm) => {
    handleAlarm(alarm);
  });

  chrome.runtime?.onMessage?.addListener((msg, sender, sendResponse) => {
    if (sender.id !== chrome.runtime.id ||
        sender.url !== chrome.runtime.getURL("popup/popup.html")) return false;
    (async () => {
      switch (msg?.type) {
        case "CLIPPER_CHECK_HEALTH": {
          const data = await fetchJson("/api/health");
          return { ok: true, data };
        }
        case "CLIPPER_GET_TARGETS": {
          // POST includes the extension Origin even when a privileged GET may omit it.
          const data = await fetchJson("/api/clipper/targets", { method: "POST" });
          const device = await savedDevice();
          return { ...data, deviceId: device?.id };
        }
        case "CLIPPER_CONNECT":
          return await connectClipper(msg.payload || {});
        case "CLIPPER_DIRECT_SAVE":
          return await directFetchPdfAndImport(msg.payload || {});
        case "CLIPPER_SAVE_CARD":
          return await saveMetadataCardOnly(msg.payload || {});
        case "CLIPPER_SAVE_SNAPSHOT":
          return await saveSnapshot(msg.payload || {});
        case "CLIPPER_ARM_HANDOVER":
          await fetchJson("/api/clipper/targets", { method: "POST" });
          return await armHandover(msg.payload || {});
        case "CLIPPER_CANCEL_HANDOVER":
          return await cancelHandover();
        case "CLIPPER_GET_HANDOVER_STATUS":
          return await getHandoverStatus();
        case "CLIPPER_PROBE_PDF_URL":
          return await probePdfUrl(msg.payload?.url || "");
        default:
          return { ok: false, error: "未知插件指令" };
      }
    })()
      .then((res) => sendResponse(res))
      .catch((err) => sendResponse({
        ok: false, error: err?.message || String(err), code: err?.code, revoked: err?.revoked,
      }));
    return true;
  });
}
