const API_BASE = "http://127.0.0.1:8765";
const HANDOVER_KEY = "paperRagPendingHandover";
const HANDOVER_RESULT_KEY = "paperRagLastHandoverResult";
const HANDOVER_TTL_MS = 5 * 60 * 1000;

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

async function fetchJson(path, options = {}) {
  const res = await fetch(`${API_BASE}${path}`, options);
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    throw new Error(data.error || `本地服务返回错误 (${res.status})`);
  }
  return data;
}

async function directFetchPdfAndImport({ target, metadata }) {
  const pdfUrl = String(metadata.pdf_url || "").trim();
  if (!pdfUrl) {
    return {
      ok: false,
      needs_manual_download: true,
      message: "未检测到可直接抓取的 PDF 链接，请点击页面下载或改用「等待页面下载并自动入库」。",
    };
  }

  let blob;
  try {
    const resp = await fetch(pdfUrl, { credentials: "include" });
    if (!resp.ok) {
      return {
        ok: false,
        needs_manual_download: true,
        message: `抓取 PDF 返回 HTTP ${resp.status}（可能受验证码或登录态限制），请改用「等待页面下载并自动入库」。`,
      };
    }
    blob = await resp.blob();
  } catch {
    return {
      ok: false,
      needs_manual_download: true,
      message: "直接拉取 PDF 被网页拦截（常见于知网验证码或 WebVPN），请使用「等待页面下载并自动入库」。",
    };
  }

  const headBuf = new Uint8Array(await blob.slice(0, 16).arrayBuffer());
  const headStr = new TextDecoder().decode(headBuf).trimStart();
  if (!headStr.startsWith("%PDF-")) {
    return {
      ok: false,
      needs_manual_download: true,
      message: "检测到知网验证码或登录拦截页面：请点下面「等待页面下载并自动入库」，再在页面点「PDF下载」并完成验证。",
    };
  }

  const fd = new FormData();
  fd.append("kb", target.kb || "theory");
  fd.append("project", target.project || "");
  fd.append("sub_kb", target.sub_kb || "");
  fd.append("auto_sync", target.auto_sync !== false ? "true" : "false");
  fd.append("sync_mode", "background");
  fd.append("metadata", JSON.stringify(metadata));
  const safeName = `${(metadata.title || "paper").slice(0, 60)}.pdf`;
  fd.append("file", blob, safeName);

  const imported = await fetchJson("/api/clipper/import", {
    method: "POST",
    body: fd,
  });
  await setBadge("✓", "#047857");
  setTimeout(() => setBadge(""), 3500);
  return imported;
}

async function saveMetadataCardOnly({ target, metadata }) {
  const imported = await fetchJson("/api/clipper/import", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      kb: target.kb || "theory",
      project: target.project || "",
      sub_kb: target.sub_kb || "",
      auto_sync: target.auto_sync !== false,
      sync_mode: "background",
      metadata,
    }),
  });
  await setBadge("✓", "#047857");
  setTimeout(() => setBadge(""), 3500);
  return imported;
}

async function armHandover({ target, metadata }) {
  const payload = {
    target,
    metadata,
    armedAt: Date.now(),
    expiresAt: Date.now() + HANDOVER_TTL_MS,
  };
  await chrome.storage.session.set({
    [HANDOVER_KEY]: payload,
    [HANDOVER_RESULT_KEY]: null,
  });
  await setBadge("等", "#b45309");
  return { ok: true, handover: payload };
}

async function cancelHandover() {
  await chrome.storage.session.remove([HANDOVER_KEY]);
  await setBadge("");
  return { ok: true };
}

async function getHandoverStatus() {
  const stored = await chrome.storage.session.get([HANDOVER_KEY, HANDOVER_RESULT_KEY]);
  let pending = stored[HANDOVER_KEY] || null;
  if (pending && Date.now() > Number(pending.expiresAt || 0)) {
    await chrome.storage.session.remove([HANDOVER_KEY]);
    await setBadge("");
    pending = null;
  }
  return {
    pending,
    lastResult: stored[HANDOVER_RESULT_KEY] || null,
  };
}

chrome.downloads.onChanged.addListener(async (delta) => {
  if (!delta.state || delta.state.current !== "complete") return;

  const stored = await chrome.storage.session.get([HANDOVER_KEY]);
  const pending = stored[HANDOVER_KEY];
  if (!pending) return;

  if (Date.now() > Number(pending.expiresAt || 0)) {
    await chrome.storage.session.remove([HANDOVER_KEY]);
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

  await chrome.storage.session.remove([HANDOVER_KEY]);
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
    await chrome.storage.session.set({
      [HANDOVER_RESULT_KEY]: {
        ok: true,
        result: res,
        finishedAt: Date.now(),
      },
    });
    await setBadge("✓", "#047857");
    setTimeout(() => setBadge(""), 5000);
  } catch (err) {
    await chrome.storage.session.set({
      [HANDOVER_RESULT_KEY]: {
        ok: false,
        error: err.message || String(err),
        finishedAt: Date.now(),
      },
    });
    await setBadge("!", "#be123c");
    setTimeout(() => setBadge(""), 5000);
  }
});

chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
  (async () => {
    switch (msg?.type) {
      case "CLIPPER_CHECK_HEALTH": {
        const data = await fetchJson("/api/health");
        return { ok: true, data };
      }
      case "CLIPPER_GET_TARGETS": {
        const data = await fetchJson("/api/clipper/targets");
        return data;
      }
      case "CLIPPER_DIRECT_SAVE":
        return await directFetchPdfAndImport(msg.payload || {});
      case "CLIPPER_SAVE_CARD":
        return await saveMetadataCardOnly(msg.payload || {});
      case "CLIPPER_ARM_HANDOVER":
        return await armHandover(msg.payload || {});
      case "CLIPPER_CANCEL_HANDOVER":
        return await cancelHandover();
      case "CLIPPER_GET_HANDOVER_STATUS":
        return await getHandoverStatus();
      default:
        return { ok: false, error: "未知插件指令" };
    }
  })()
    .then((res) => sendResponse(res))
    .catch((err) => sendResponse({ ok: false, error: err.message || String(err) }));
  return true;
});
