if (typeof importScripts === "function") importScripts("../content/snapshot.js", "batch.js");
const API_BASE = "http://127.0.0.1:8765";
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
class CaptureProblem extends Error {}
function captureMessage(err) {
  if (err instanceof CaptureProblem) return err.message;
  if (err?.isTimeout) return "工作台响应超时。请先查看资料是否已经保存，避免重复采集。";
  return "没能确认采集结果。请检查本机工作台是否已打开，核对资料后再试。";
}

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
  if (pending?.metadata?.platform) {
    const allowed = [pending.sourceHost, pending.pdfHost, extractHostname(pending.metadata.url)].filter(Boolean);
    return candHosts.some(host => allowed.some(expected => hostsRelated(host, expected)));
  }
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

async function fetchJson(path, options = {}) {
  const headers = { ...(options.headers || {}) };
  if (String(path || "").startsWith("/api/clipper/")) {
    headers["X-PaperRAG-Clipper"] = "1";
  }
  const isImport = path === "/api/clipper/import" || path === "/api/clipper/snapshot";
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
    const error = new CaptureProblem(data.user_message || "本机工作台没有完成操作。请重新打开工作台，核对保存结果后再试。");
    error.code = data.code;
    if (path === "/api/clipper/targets") {
      if ((res.status === 403 && data.code !== "wrong_extension") || [404, 405].includes(res.status)) {
        error.code = "upgrade_required";
      }
    }
    throw error;
  }
  if (isImport && !data.ok) throw new CaptureProblem("没能确认是否已保存。请先在工作台核对资料。");
  return data;
}

async function fetchPdfInTabContext(tabId, pdfUrl, timeoutMs = PDF_FETCH_TIMEOUT_MS, expectedOrigin = "") {
  if (!tabId || !chrome.scripting?.executeScript) {
    return { ok: false, reason: "unavailable" };
  }
  try {
    const results = await chrome.scripting.executeScript({
      target: { tabId },
      func: async (url, maxBytes, fetchTimeoutMs, origin) => {
        if (origin && location.origin !== origin) return { ok: false, reason: "changed" };
        let timedOut = false;
        let timeoutSignal = null;
        let onTimeoutAbort = null;
        try {
          const fetchOpts = { credentials: origin ? "same-origin" : "include" };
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
          if (Number(resp.headers.get("content-length")) > maxBytes) {
            await resp.body?.cancel();
            return { ok:false, reason:"too_large" };
          }
          const reader = resp.body?.getReader();
          let bytes;
          if (reader) {
            let size = 0;
            const chunks = [];
            for (;;) {
              const part = await reader.read();
              if (part.done) break;
              size += part.value.length;
              if (size > maxBytes) {
                await reader.cancel();
                return { ok:false, reason:"too_large" };
              }
              chunks.push(part.value);
            }
            bytes = new Uint8Array(size);
            let cursor = 0;
            for (const chunk of chunks) {
              bytes.set(chunk, cursor);
              cursor += chunk.length;
            }
          } else bytes = new Uint8Array(await resp.arrayBuffer());
          if (bytes.byteLength < 5) {
            return { ok: false, reason: "not_pdf" };
          }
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
            error: "未能读取这份 PDF。请在原站手动下载。",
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
      args: [pdfUrl, MAX_INLINE_PDF_BYTES, timeoutMs, expectedOrigin],
    });
    return (results && results[0] && results[0].result) || { ok: false, reason: "empty_result" };
  } catch (err) {
    return {
      ok: false,
      reason: "inject_failed",
      error: "未能读取这份 PDF。请在原站手动下载。",
    };
  }
}

async function directFetchPdfAndImport({ target, metadata, tabId, pageUrl }) {
  const pdfUrl = String(metadata?.pdf_url || "").trim();
  if (!pdfUrl) {
    return {
      ok: false,
      needs_manual_download: true,
      message: "未找到可直接下载的 PDF，请点击页面下载或改用「等待页面下载并自动入库（过验证码）」。",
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
        message: "站点返回的不是 PDF。请在原站确认访问权限，选择等待下载后再手动下载 PDF。",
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
        message: "下载 PDF 超时，请改用「等待页面下载并自动入库（过验证码）」通过浏览器下载后自动入库。",
      };
    } else if (tabRes.reason === "http_error") {
      return {
        ok: false,
        needs_manual_download: true,
        message: "网站未提供这份 PDF。请确认能在原站下载，再点「等待页面下载并自动入库（过验证码）」并手动下载。",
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
          message: "网站未提供这份 PDF。请确认能在原站下载，再点「等待页面下载并自动入库（过验证码）」并手动下载。",
        };
      }
      blob = await resp.blob();
    } catch (err) {
      return {
        ok: false,
        needs_manual_download: true,
        message: err?.isTimeout
          ? "下载 PDF 超时，请使用「等待页面下载并自动入库（过验证码）」通过浏览器下载。"
          : "没能直接下载 PDF。请先在原站登录，再点「等待页面下载并自动入库（过验证码）」并手动下载。",
      };
    }

    const headBuf = new Uint8Array(await blob.slice(0, 16).arrayBuffer());
    const headStr = new TextDecoder().decode(headBuf).trimStart();
    if (!headStr.startsWith("%PDF-")) {
      return {
        ok: false,
        needs_manual_download: true,
        message: "站点返回的不是 PDF。请在原站确认访问权限，选择等待下载后再手动下载 PDF。",
      };
    }
  }

  return importPdfBlob(target, metadata, blob);
}

async function importPdfBlob(target, metadata, blob, quiet = false) {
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
  if (!quiet) {
    await setBadge("✓", "#047857");
    await scheduleBadgeClear(3500);
  }
  return imported;
}

async function saveMetadataCardOnly({ target, metadata }, quiet = false) {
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
  if (!quiet) {
    await setBadge("✓", "#047857");
    await scheduleBadgeClear(3500);
  }
  return imported;
}

async function saveSnapshot({ tabId, pageUrl, target, metadata, completeImages }) {
  const url = parseHttpUrl(pageUrl);
  if (!tabId || !url || !/^https?:\/\//i.test(pageUrl) ||
      /^(localhost\.?|127\..*|0\.0\.0\.0|\[::1\])$/i.test(url.hostname)) {
    throw new CaptureProblem("请在公开的新闻、公告或文章正文页保存快照。");
  }
  await fetchJson("/api/clipper/targets", { method: "POST" });
  const tab = await chrome.tabs.get(tabId);
  if (tab.url !== pageUrl) throw new CaptureProblem("页面已切换，请重新打开插件。");
  let captured;
  try {
    [captured] = await chrome.scripting.executeScript({
      target: { tabId }, func: captureWebPage, args: [completeImages === true],
    });
  } catch {
    throw new CaptureProblem("无法读取此页。请确认页面允许扩展访问，且已加载正文。");
  }
  const snapshot = captured?.result;
  if (snapshot?.error) throw new CaptureProblem(snapshot.error);
  if (!snapshot?.tree || !snapshot.url || (await chrome.tabs.get(tabId)).url !== pageUrl) {
    throw new CaptureProblem("页面已变化或无法归档，未保存快照。");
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
  if (new Blob([body]).size > 8 * 1024 * 1024) throw new CaptureProblem("快照太大，未保存。请关闭联网补图，或打开单篇文章后再试。");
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
  await chrome.storage.session.remove([HANDOVER_KEY, HANDOVER_RESULT_KEY]);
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
        error: captureMessage(err),
        finishedAt: Date.now(),
      },
    });
    await clearAlarm(ALARM_BADGE_CLEAR);
    await setBadge("!", "#be123c");
  } finally {
    inFlightDownloadIds.delete(delta.id);
  }
}

async function confirmHandoverError(finishedAt) {
  const stored = await chrome.storage.session.get([HANDOVER_KEY, HANDOVER_RESULT_KEY]);
  const previous = stored[HANDOVER_RESULT_KEY];
  if (previous && !previous.ok && previous.finishedAt === finishedAt) {
    await chrome.storage.session.remove([HANDOVER_RESULT_KEY]);
    await setBadge(stored[HANDOVER_KEY]?.expiresAt > Date.now() ? "等" : "", "#b45309");
  }
  return {ok: true};
}

async function handleAlarm(alarm) {
  if (!alarm?.name) return;
  const last = (await chrome.storage.session.get([HANDOVER_RESULT_KEY]))[HANDOVER_RESULT_KEY];
  if (last && !last.ok) {
    const pending = (await chrome.storage.session.get([HANDOVER_KEY]))[HANDOVER_KEY];
    if (pending && Date.now() >= pending.expiresAt) await chrome.storage.session.remove([HANDOVER_KEY]);
    await setBadge("!", "#be123c");
    return;
  }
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
    if (typeof ClipperBatch !== "undefined" && ClipperBatch.active()) return;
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
  // Retire the old per-profile credential. Never read it or send it to Studio.
  chrome.runtime?.onInstalled?.addListener(() => {
    chrome.storage.local.remove("paperRagClipperDevice").catch(() => {});
  });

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
        case "CLIPPER_BATCH":
          return await ClipperBatch.command(msg.payload);
        case "CLIPPER_CHECK_HEALTH": {
          const data = await fetchJson("/api/health");
          return { ok: true, data };
        }
        case "CLIPPER_GET_TARGETS":
          // POST carries Chromium's extension Origin even if a privileged GET omits it.
          return await fetchJson("/api/clipper/targets", { method: "POST" });
        case "CLIPPER_DIRECT_SAVE":
          return await directFetchPdfAndImport(msg.payload || {});
        case "CLIPPER_SAVE_CARD":
          return await saveMetadataCardOnly(msg.payload || {});
        case "CLIPPER_SAVE_SNAPSHOT":
          return await saveSnapshot(msg.payload || {});
        case "CLIPPER_ARM_HANDOVER":
          await fetchJson("/api/clipper/targets", { method: "POST" });
          if (typeof ClipperBatch !== "undefined" && ClipperBatch.active()) {
            throw new CaptureProblem("请先暂停批量采集，再等待单篇下载。");
          }
          return await armHandover(msg.payload || {});
        case "CLIPPER_CANCEL_HANDOVER":
          return await cancelHandover();
        case "CLIPPER_CONFIRM_HANDOVER_ERROR":
          return await confirmHandoverError(msg.finishedAt);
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
        ok: false, error: captureMessage(err), code: err?.code,
      }));
    return true;
  });
}
