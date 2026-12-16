const TARGET_PREF_KEY = "paperRagLastClipperTarget";
const OFFLINE_BANNER_MSG =
  "未连接到本地「个人rag知识库」（127.0.0.1:8765），请先打开桌面软件后再保存。";
const $ = (id) => document.getElementById(id);

let currentTabId = null;
let currentTabUrl = "";
let backendOffline = false;
let manualPairing = false;

function getTrashLabel() {
  try {
    const platform = String(
      (typeof navigator !== "undefined" &&
        (navigator.userAgentData?.platform || navigator.platform || navigator.userAgent)) ||
        ""
    );
    if (/(?:^|\b)(?:mac|darwin|macintel|macos)(?:\b|$)/i.test(platform)) {
      return "废纸篓";
    }
    if (/(?:^|\b)(?:win|windows|win32|win64)(?:\b|$)/i.test(platform)) {
      return "回收站";
    }
  } catch {
    // fallback to cross-platform label
  }
  return "回收站 / 废纸篓";
}

function updateHandoverSubText() {
  const subEl = $("handover-sub");
  if (subEl) {
    subEl.textContent = `请在页面点「PDF下载」并完成验证码；下载完成后会自动导入子库并将下载目录副本移入${getTrashLabel()}。`;
  }
}

let currentExtracted = {
  page_kind: "web_page",
  page_label: "网页",
  title: "",
  authors: [],
  year: "",
  journal: "",
  keywords: [],
  abstract: "",
  doi: "",
  url: "",
  pdf_url: "",
  has_pdf_btn: false,
  has_caj_only: false,
};

function sendMessage(msg) {
  return new Promise((resolve, reject) => {
    chrome.runtime.sendMessage(msg, (resp) => {
      if (chrome.runtime.lastError) {
        reject(new Error(chrome.runtime.lastError.message));
        return;
      }
      if (msg.type !== "CLIPPER_CONNECT" && requiresPairing(resp)) showPairing(resp);
      resolve(resp);
    });
  });
}

function showBanner(text, kind = "ok", { force = false } = {}) {
  if (backendOffline && !force) return;
  const el = $("status-banner");
  if (!el) return;
  el.className = `banner banner-${kind}`;
  el.textContent = text;
  el.classList.remove("hidden");
}

function hideBanner({ force = false } = {}) {
  if (backendOffline && !force) return;
  $("status-banner")?.classList.add("hidden");
}

function formatSubKbDisplay(raw) {
  return String(raw || "")
    .split("/")
    .map((s) => s.replace(/^\d+_(?=[\u4e00-\u9fff])/, ""))
    .join(" / ");
}

function encodeTargetValue(kb, project = "", sub_kb = "") {
  return JSON.stringify({
    kb: String(kb || "theory"),
    project: String(project || ""),
    sub_kb: String(sub_kb || ""),
  });
}

function parseTargetValue(val) {
  if (!val) return { kb: "theory", project: "", sub_kb: "" };
  const raw = String(val);
  if (raw.startsWith("{")) {
    try {
      const parsed = JSON.parse(raw);
      if (parsed && typeof parsed === "object") {
        const kb = String(parsed.kb || "theory");
        const project = String(parsed.project || "");
        const sub_kb = String(parsed.sub_kb || "");
        if (kb === "primary" && !project) {
          return { kb: "theory", project: "", sub_kb: "" };
        }
        return { kb, project, sub_kb };
      }
    } catch {
      // fall through to legacy format
    }
  }
  const firstPipe = raw.indexOf("|");
  if (firstPipe < 0) {
    return { kb: raw || "theory", project: "", sub_kb: "" };
  }
  const secondPipe = raw.indexOf("|", firstPipe + 1);
  if (secondPipe < 0) {
    const kb = raw.slice(0, firstPipe) || "theory";
    const project = raw.slice(firstPipe + 1);
    if (kb === "primary" && !project) return { kb: "theory", project: "", sub_kb: "" };
    return { kb, project, sub_kb: "" };
  }
  const kb = raw.slice(0, firstPipe) || "theory";
  const project = raw.slice(firstPipe + 1, secondPipe);
  const sub_kb = raw.slice(secondPipe + 1);
  if (kb === "primary" && !project) return { kb: "theory", project: "", sub_kb: "" };
  return { kb, project, sub_kb };
}

function isLikelyPdfUrl(rawUrl) {
  const s = String(rawUrl || "").trim();
  if (!s) return false;
  if (/\.pdf(?:$|[?#])/i.test(s)) return true;
  try {
    const u = new URL(s);
    if (/(?:^|\/)pdf(?:\/|$)/i.test(u.pathname)) return true;
    if (/[?&](?:format|type|file)=pdf(?:&|$)/i.test(u.search)) return true;
  } catch {
    // ignore malformed url
  }
  return false;
}

async function probePdfContentType(rawUrl) {
  const s = String(rawUrl || "").trim();
  if (!/^https?:\/\//i.test(s)) return false;
  try {
    const res = await sendMessage({
      type: "CLIPPER_PROBE_PDF_URL",
      payload: { url: s },
    });
    return Boolean(res && res.is_pdf);
  } catch {
    return false;
  }
}

function buildPdfTabFallbackMeta(tab) {
  const tabUrl = String(tab?.url || "");
  let titleFromUrl = "";
  try {
    const u = new URL(tabUrl);
    titleFromUrl = decodeURIComponent(u.pathname.split("/").pop() || "")
      .replace(/\.pdf$/i, "")
      .trim();
  } catch {
    titleFromUrl = "";
  }
  const rawTitle = (tab?.title || "").replace(/\.pdf$/i, "").trim() || titleFromUrl || "PDF 文献";
  const yearMatch = rawTitle.match(/\b(1\d{3}|20\d{2})\b/);
  return {
    page_kind: "pdf_tab",
    page_label: "PDF 标签页",
    title: rawTitle,
    authors: [],
    year: yearMatch ? yearMatch[1] : "",
    journal: "",
    keywords: [],
    abstract: "",
    doi: "",
    url: tabUrl,
    pdf_url: tabUrl,
    has_pdf_btn: true,
    has_caj_only: false,
  };
}

function applyExtractedMeta(meta) {
  if (!meta) return;
  currentExtracted = meta;
  $("page-kind-pill").textContent = meta.page_label || "当前网页";

  const pdfPill = $("pdf-detected-pill");
  if (meta.pdf_url) {
    pdfPill.textContent = "已检测到 PDF 链接";
    pdfPill.classList.remove("hidden");
  } else if (meta.has_pdf_btn) {
    pdfPill.textContent = "页面含 PDF 下载按钮";
    pdfPill.classList.remove("hidden");
  } else {
    pdfPill.classList.add("hidden");
  }

  $("caj-only-pill").classList.toggle("hidden", !meta.has_caj_only);

  $("field-title").value = meta.title || "";
  $("field-authors").value = (meta.authors || []).join(", ");
  const webPage = meta.page_kind === "web_page";
  const canArchive = webPage || meta.page_kind === "academic_meta";
  $("btn-save-snapshot").classList.toggle("hidden", !canArchive);
  $("snapshot-note").classList.toggle("hidden", !canArchive);
  $("btn-save-direct").classList.toggle("hidden", webPage && !meta.pdf_url);
  $("btn-arm-handover").classList.toggle("hidden", webPage && !meta.pdf_url);
  $("date-label").textContent = webPage ? "发布时间" : "年份";
  $("source-label").textContent = webPage ? "发布机构 / 来源" : "出处 / 期刊";
  $("field-year").placeholder = webPage ? "未知可留空" : "如 2026";
  $("field-year").value = meta.published || meta.year || "";
  $("field-journal").value = meta.journal || "";
  $("field-keywords").value = (meta.keywords || []).join(", ");

  if (meta.pdf_url) {
    $("btn-save-direct").textContent = "保存到知识库（含 PDF）";
  } else {
    $("btn-save-direct").textContent = "保存题录摘要卡 (.md)";
    if (meta.has_pdf_btn && !backendOffline) {
      showBanner(
        "检测到页面有「PDF下载」按钮（动态脚本触发），请点下方「等待页面下载并自动入库（过验证码）」后再点击页面下载。",
        "warn"
      );
    }
  }
}

function getMetadataFromForm() {
  return {
    ...currentExtracted,
    title: $("field-title").value.trim(),
    authors: $("field-authors")
      .value.split(/[,，;；、]+/)
      .map((s) => s.trim())
      .filter(Boolean),
    year: $("field-year").value.trim().match(/\d{4}/)?.[0] || "",
    published: $("field-year").value.trim(),
    journal: $("field-journal").value.trim(),
    keywords: $("field-keywords")
      .value.split(/[,，;；]+/)
      .map((s) => s.trim())
      .filter(Boolean),
  };
}

function getSelectedTarget() {
  const parsed = parseTargetValue($("field-target").value);
  return {
    ...parsed,
    auto_sync: $("field-autosync").checked,
  };
}

function setBusy(busy, label = "") {
  const effectiveDisabled = Boolean(busy || backendOffline);
  $("btn-save-direct").disabled = effectiveDisabled;
  $("btn-arm-handover").disabled = effectiveDisabled;
  $("btn-save-card").disabled = effectiveDisabled;
  $("btn-save-snapshot").disabled = effectiveDisabled;
  if (busy && label) {
    $("btn-save-direct").dataset.orig = $("btn-save-direct").textContent;
    $("btn-save-direct").textContent = label;
  } else if (!busy && $("btn-save-direct").dataset.orig) {
    $("btn-save-direct").textContent = $("btn-save-direct").dataset.orig;
  }
}

async function refreshHandoverBanner() {
  updateHandoverSubText();
  try {
    const st = await sendMessage({ type: "CLIPPER_GET_HANDOVER_STATUS" });
    const box = $("handover-box");
    if (st && st.pending) {
      const remSec = Math.max(
        1,
        Math.round((Number(st.pending.expiresAt || 0) - Date.now()) / 1000)
      );
      $("handover-msg").textContent = `等待页面下载 PDF（剩余 ${remSec} 秒）…`;
      box.classList.remove("hidden");
    } else {
      box.classList.add("hidden");
    }

    if (
      !backendOffline &&
      st &&
      st.lastResult &&
      Date.now() - Number(st.lastResult.finishedAt || 0) < 30000
    ) {
      if (st.lastResult.ok) {
        const r = st.lastResult.result || {};
        showBanner(
          r.duplicate
            ? `上次自动接管：库中已存在相同文件（${r.filename}），下载目录副本已移入${getTrashLabel()}。`
            : `自动接管成功：已保存「${r.filename}」并清理下载目录副本。`,
          "ok"
        );
      } else {
        showBanner(`上次自动接管失败：${st.lastResult.error}`, "err");
      }
    }
  } catch {
    // ignore
  }
}

function requiresPairing(resp) {
  return ["pairing_required", "manual_token_required"].includes(resp?.code);
}

function showPairing(resp) {
  backendOffline = true;
  manualPairing = resp.code === "manual_token_required";
  hideBanner({ force: true });
  setBusy(false);
  $("clipper-form").classList.add("hidden");
  $("meta-bar").classList.add("hidden");
  $("handover-box").classList.add("hidden");
  $("field-target").innerHTML = "";
  $("conn-pill").className = "conn-pill waiting";
  $("conn-text").textContent = manualPairing ? "待验证" : resp.revoked ? "授权已失效" : "未配对";
  $("pair-form").classList.remove("hidden");
  $("pair-title").textContent = resp.revoked ? "授权已失效，请重新连接" : "连接这台电脑上的工作台";
  $("pair-help").textContent = manualPairing
    ? "工作台正在使用管理员设置的采集口令。请向管理员获取口令。"
    : "在工作台「扩展与设置 → 浏览器文献采集」生成配对码。回到文献页面，再点插件输入，5 分钟内有效。";
  const field = $("pair-code");
  field.type = manualPairing ? "password" : "text";
  field.inputMode = manualPairing ? "text" : "numeric";
  field.maxLength = manualPairing ? 512 : 9;
  field.value = "";
  field.placeholder = manualPairing ? "输入管理员口令" : "8 位数字";
  $("pair-label").textContent = manualPairing ? "采集口令" : "一次性配对码";
  $("btn-pair").textContent = manualPairing ? "连接工作台" : "确认配对";
  $("pair-error").classList.add("hidden");
  field.focus();
}

async function submitPairing(event) {
  event.preventDefault();
  const btn = $("btn-pair");
  if (btn.disabled) return;
  const field = $("pair-code");
  const code = manualPairing ? field.value.trim() : field.value.replace(/\s/g, "");
  const error = $("pair-error");
  error.classList.add("hidden");
  btn.disabled = true;
  try {
    const res = await sendMessage({ type: "CLIPPER_CONNECT", payload: { code, manual: manualPairing } });
    if (!res?.ok) {
      if (requiresPairing(res) && (res.code === "manual_token_required") !== manualPairing) showPairing(res);
      throw new Error(res?.error || "连接失败，请重试。");
    }
    field.value = "";
    if (await loadTargets()) {
      showBanner("已连接，可以保存文献。", "ok");
      await extractCurrentTab();
    }
  } catch (err) {
    error.textContent = err.message || "无法连接工作台，请确认后台正在运行。";
    error.classList.remove("hidden");
    field.select();
  } finally {
    btn.disabled = false;
  }
}

async function loadTargets() {
  const pill = $("conn-pill");
  const connText = $("conn-text");
  try {
    const data = await sendMessage({ type: "CLIPPER_GET_TARGETS" });
    if (requiresPairing(data)) return false;
    if (!data || !data.ok) {
      throw Object.assign(new Error(data?.error || "连接失败"), { code: data?.code });
    }
    const wasOffline = backendOffline;
    backendOffline = false;
    if (wasOffline) hideBanner({ force: true });
    pill.className = "conn-pill online";
    connText.textContent = data.deviceId && data.deviceId !== "manual"
      ? "已连接 · " + data.deviceId.slice(-4) : "已连接";
    $("pair-form").classList.add("hidden");
    $("clipper-form").classList.remove("hidden");
    $("meta-bar").classList.remove("hidden");

    const sel = $("field-target");
    sel.innerHTML = "";
    const options = [];
    const thGroup = document.createElement("optgroup");
    thGroup.label = "理论文献库";
    for (const s of data.theory_sub_kbs || []) {
      const opt = document.createElement("option");
      opt.value = encodeTargetValue("theory", "", s.sub_kb);
      opt.textContent = `理论库 · ${formatSubKbDisplay(s.sub_kb)}`;
      thGroup.appendChild(opt);
      options.push(opt.value);
    }
    const rootOpt = document.createElement("option");
    rootOpt.value = encodeTargetValue("theory", "", "");
    rootOpt.textContent = "理论库 · 根目录";
    thGroup.appendChild(rootOpt);
    options.push(rootOpt.value);
    sel.appendChild(thGroup);

    const primaryProjects = Array.isArray(data.primary_projects) ? data.primary_projects : [];
    if (primaryProjects.length) {
      for (const p of primaryProjects) {
        const projName = String(p.project || "").trim();
        if (!projName) continue;
        const projDisplay = projName === "default" ? "默认项目" : projName;
        const pg = document.createElement("optgroup");
        pg.label = `一手资料 · ${projDisplay}`;
        for (const s of p.sub_kbs || []) {
          const opt = document.createElement("option");
          opt.value = encodeTargetValue("primary", projName, s.sub_kb);
          opt.textContent = `${projDisplay} · ${formatSubKbDisplay(s.sub_kb)}`;
          pg.appendChild(opt);
          options.push(opt.value);
        }
        const pRootOpt = document.createElement("option");
        pRootOpt.value = encodeTargetValue("primary", projName, "");
        pRootOpt.textContent = `${projDisplay} · 根目录`;
        pg.appendChild(pRootOpt);
        options.push(pRootOpt.value);
        sel.appendChild(pg);
      }
    } else {
      const emptyPg = document.createElement("optgroup");
      emptyPg.label = "一手资料库（暂无可写项目）";
      const hintOpt = document.createElement("option");
      hintOpt.value = "";
      hintOpt.disabled = true;
      hintOpt.textContent = "暂无可写一手项目，请在工作台新建后刷新";
      emptyPg.appendChild(hintOpt);
      sel.appendChild(emptyPg);
    }

    const saved = await chrome.storage.local.get([TARGET_PREF_KEY]);
    const savedVal = saved[TARGET_PREF_KEY];
    let normalizedSaved = savedVal;
    if (savedVal && !options.includes(savedVal)) {
      const legacyParsed = parseTargetValue(savedVal);
      const encoded = encodeTargetValue(legacyParsed.kb, legacyParsed.project, legacyParsed.sub_kb);
      if (options.includes(encoded)) {
        normalizedSaved = encoded;
      }
    }
    if (normalizedSaved && options.includes(normalizedSaved)) {
      sel.value = normalizedSaved;
    } else if (options.length) {
      sel.value = options[0];
    }
    setBusy(false);
    return true;
  } catch (err) {
    backendOffline = true;
    pill.className = "conn-pill offline";
    const oldServer = err.code === "upgrade_required";
    connText.textContent = oldServer ? "请升级" : "未连接";
    showBanner(oldServer ? "请先将工作台升级到 v1.0.4 或更高版本，再重新打开插件。" : OFFLINE_BANNER_MSG,
      "err", { force: true });
    $("pair-form").classList.add("hidden");
    $("clipper-form").classList.remove("hidden");
    setBusy(true);
    return false;
  }
}

async function extractCurrentTab() {
  let tab = null;
  let tabUrl = "";
  try {
    const tabs = await chrome.tabs.query({ active: true, currentWindow: true });
    tab = tabs && tabs[0];
    if (!tab || !tab.id) return;
    currentTabId = tab.id;
    tabUrl = String(tab.url || "");
    currentTabUrl = tabUrl;
    if (/^(chrome|edge|about|chrome-extension):/i.test(tabUrl)) {
      if (!backendOffline) {
        showBanner("当前是浏览器内置页面，无法提取文献信息。", "warn");
      }
      return;
    }

    const res = await chrome.scripting.executeScript({
      target: { tabId: tab.id },
      files: ["content/extractor.js"],
    });
    let meta = res && res[0] && res[0].result;
    if (!meta && (isLikelyPdfUrl(tabUrl) || (await probePdfContentType(tabUrl)))) {
      meta = buildPdfTabFallbackMeta(tab);
    }
    if (!meta) return;
    applyExtractedMeta(meta);
  } catch (err) {
    if (tab && (isLikelyPdfUrl(tabUrl) || (await probePdfContentType(tabUrl)))) {
      applyExtractedMeta(buildPdfTabFallbackMeta(tab));
      if (/^file:/i.test(tabUrl) && !backendOffline) {
        showBanner(
          "检测到本地 PDF 文件标签页：如需扩展直接读取，请在扩展管理页开启「允许访问文件网址」，或直接拖入工作台。",
          "warn"
        );
      }
      return;
    }
    if (!backendOffline) {
      showBanner(`读取当前页面失败：${err?.message || String(err)}`, "warn");
    }
  }
}

if (typeof document !== "undefined") {
  document.addEventListener("DOMContentLoaded", async () => {
    updateHandoverSubText();
    $("pair-form").addEventListener("submit", submitPairing);
    const connected = await loadTargets();
    if (connected) await Promise.all([extractCurrentTab(), refreshHandoverBanner()]);

    $("field-target").addEventListener("change", () => {
      chrome.storage.local.set({ [TARGET_PREF_KEY]: $("field-target").value });
    });

    $("btn-save-snapshot").addEventListener("click", async () => {
      const button = $("btn-save-snapshot");
      if (backendOffline || button.disabled || !$("clipper-form").reportValidity()) return;
      hideBanner();
      setBusy(true);
      button.textContent = "正在保存快照…";
      try {
        const res = await sendMessage({
          type: "CLIPPER_SAVE_SNAPSHOT",
          payload: { tabId: currentTabId, pageUrl: currentTabUrl, target: getSelectedTarget(),
            metadata: getMetadataFromForm() },
        });
        if (!res?.ok) throw new Error(res?.error || "网页归档失败。");
        const missing = res.omitted_images ? "有 " + res.omitted_images + " 张图片未保存。" : "";
        showBanner("网页快照已保存。" + (res.sync_queued ? "正文正在入库。" : "") + missing,
          missing ? "warn" : "ok");
      } catch (err) {
        showBanner(err.message, "err");
      } finally {
        button.textContent = "保存网页快照";
        setBusy(false);
      }
    });

    $("clipper-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      if (backendOffline || $("btn-save-direct").disabled) return;
      if ($("btn-save-direct").classList.contains("hidden")) return;
      hideBanner();
      const metadata = getMetadataFromForm();
      const target = getSelectedTarget();
      chrome.storage.local.set({ [TARGET_PREF_KEY]: $("field-target").value });

      if (!metadata.pdf_url) {
        setBusy(true, "保存摘要卡中…");
        try {
          const res = await sendMessage({ type: "CLIPPER_SAVE_CARD", payload: { target, metadata } });
          if (!res || !res.ok) throw new Error(res?.error || "保存失败");
          showBanner(
            res.duplicate
              ? `库中已存在相同摘要卡（${res.filename}）`
              : `已保存摘要卡：${res.filename}`,
            "ok"
          );
        } catch (err) {
          showBanner(err.message, "err");
        } finally {
          setBusy(false);
        }
        return;
      }

      setBusy(true, "正在抓取 PDF…");
      try {
        const res = await sendMessage({
          type: "CLIPPER_DIRECT_SAVE",
          payload: {
            target,
            metadata,
            tabId: currentTabId,
            pageUrl: currentTabUrl,
          },
        });
        if (res && res.needs_manual_download) {
          showBanner(res.message, "warn");
          return;
        }
        if (!res || !res.ok) {
          throw new Error(res?.error || "保存失败");
        }
        showBanner(
          res.duplicate
            ? `库中已存在相同 PDF（${res.filename}），已合并更新题录标注。`
            : `已保存「${res.filename}」${res.sync_queued ? "，正在后台向量化入库。" : "。"}`,
          "ok"
        );
      } catch (err) {
        showBanner(err.message, "err");
      } finally {
        setBusy(false);
      }
    });

    $("btn-arm-handover").addEventListener("click", async () => {
      if (backendOffline || $("btn-arm-handover").disabled) return;
      hideBanner();
      const metadata = getMetadataFromForm();
      const target = getSelectedTarget();
      chrome.storage.local.set({ [TARGET_PREF_KEY]: $("field-target").value });
      try {
        const status = await sendMessage({
          type: "CLIPPER_ARM_HANDOVER",
          payload: { target, metadata, pageUrl: currentTabUrl },
        });
        if (!status?.ok) throw new Error(status?.error || "等待下载失败");
        await refreshHandoverBanner();
      } catch (err) {
        showBanner(err.message, "err");
      }
    });

    $("btn-cancel-handover").addEventListener("click", async () => {
      try {
        await sendMessage({ type: "CLIPPER_CANCEL_HANDOVER" });
        await refreshHandoverBanner();
      } catch (err) {
        showBanner(err.message, "err");
      }
    });

    $("btn-save-card").addEventListener("click", async () => {
      if (backendOffline || $("btn-save-card").disabled) return;
      hideBanner();
      const metadata = getMetadataFromForm();
      const target = getSelectedTarget();
      chrome.storage.local.set({ [TARGET_PREF_KEY]: $("field-target").value });
      setBusy(true, "保存摘要卡中…");
      try {
        const res = await sendMessage({ type: "CLIPPER_SAVE_CARD", payload: { target, metadata } });
        if (!res || !res.ok) throw new Error(res?.error || "保存失败");
        showBanner(
          res.duplicate
            ? `库中已存在相同摘要卡（${res.filename}）。`
            : `已保存摘要卡「${res.filename}」${res.sync_queued ? "，正在后台向量化入库。" : "。"}`,
          "ok"
        );
      } catch (err) {
        showBanner(err.message, "err");
      } finally {
        setBusy(false);
      }
    });
  });
}
