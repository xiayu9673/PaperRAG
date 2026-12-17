const TARGET_PREF_KEY = "paperRagLastClipperTarget";
const OFFLINE_BANNER_MSG =
  "未连接到本地「个人rag知识库」。请先打开桌面软件，再重新点击插件。";
const $ = (id) => document.getElementById(id);

let currentTabId = null;
let currentTabUrl = "";
let backendOffline = false;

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
    subEl.textContent = `请在 5 分钟内回原页下载 PDF，保存到系统「下载」文件夹。归档后会尝试将下载副本移入${getTrashLabel()}。`;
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

class PopupProblem extends Error {}
function reportProblem(err) {
  const msg = err instanceof PopupProblem ? err.message :
    "操作未完成。请打开本机工作台，核对保存结果后再试。";
  showBanner(msg, "err");
}

function sendMessage(msg) {
  return new Promise((resolve, reject) => {
    chrome.runtime.sendMessage(msg, (resp) => {
      if (chrome.runtime.lastError) {
        reject(new PopupProblem("插件连接中断。请重新打开插件，先检查上次是否已保存。"));
        return;
      }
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

function displayExtraction(result) {
  if (result?.page_kind === "unavailable") return unavailablePage(result.error);
  if (!result?.records) return applyExtractedMeta(result);
  const records = result.records;
  const select = $("field-record");
  $("record-picker").classList.remove("hidden");
  $("record-count").textContent = `${result.page_label} · 本页识别 ${records.length} 条`;
  select.replaceChildren();
  const prompt = new Option("单篇核对与编辑…", "");
  prompt.disabled = true;
  select.add(prompt);
  records.forEach((record, i) => {
    const prefix = [record.authors[0], record.year].filter(Boolean).join(" ");
    select.add(new Option(`${i + 1}. ${prefix ? prefix + " · " : ""}${record.title}`, String(i)));
  });
  // The single-paper form and the multi-select queue have separate selections.
  select.onchange = () => {
    const record = records[Number(select.value)];
    if (!record || select.value === "") return;
    globalThis.batchPicker?.hide();
    hideBanner();
    applyExtractedMeta({ ...record, list_item: true, page_label: result.page_label });
  };
  select.value = records.length === 1 ? "0" : "";
  if (records.length === 1) select.onchange();
  else {
    $("meta-bar").classList.add("hidden");
    $("clipper-form").classList.add("hidden");
  }
  globalThis.batchPicker?.list(records);
}

function fillCitation(meta) {
  const details = $("citation-details");
  if (!details) return;
  details.classList.toggle("hidden", !meta.platform);
  const link = $("record-link");
  link.classList.add("hidden");
  link.removeAttribute("href");
  $("record-note").classList.add("hidden");
  if (!meta.platform) return;
  if (meta.list_item && /^https?:\/\//i.test(meta.url)) {
    link.href = meta.url;
    link.classList.remove("hidden");
  }
  for (const key of ["volume", "issue", "pages", "doi"]) {
    $("field-" + key).value = meta[key] || "";
  }
  $("abstract-label").textContent = meta.snippet ? "检索片段（存为笔记）" : "摘要";
  $("field-abstract").value = meta.snippet || meta.abstract || "";
  const notes = [];
  if (meta.snippet) notes.push("检索片段仅作线索，保存时会注明来源。");
  if (meta.incomplete) notes.push("作者或出处可能被截断，请核对原文。");
  if (!meta.url) notes.push("列表未给出单篇链接，建议打开详情页核对。");
  if (!meta.pdf_url && !meta.has_pdf_btn) notes.push(meta.abstract ? "未找到 PDF，可保存摘要卡。" : "未找到 PDF，可保存题录卡。");
  if (!meta.pdf_url && meta.has_pdf_btn) notes.push("请先点等待下载，再回原站下载 PDF。");
  $("record-note").textContent = notes.join(" ");
  $("record-note").classList.toggle("hidden", !notes.length);
}

function applyExtractedMeta(meta) {
  if (!meta) return;
  currentExtracted = meta;
  fillCitation(meta);
  $("open-help")?.classList.add("hidden");
  $("clipper-form").classList.remove("hidden");
  $("meta-bar")?.classList.remove("hidden");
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
  const canArchive = webPage || meta.page_kind === "academic_meta" || Boolean(meta.platform && !meta.list_item);
  $("btn-save-snapshot").classList.toggle("hidden", !canArchive);
  $("snapshot-note").classList.toggle("hidden", !canArchive);
  const cardOnly = Boolean(meta.platform && !meta.pdf_url);
  $("btn-save-direct").classList.toggle("hidden", cardOnly || (webPage && !meta.pdf_url));
  $("btn-arm-handover").classList.toggle("hidden", (webPage && !meta.pdf_url) || (cardOnly && !meta.has_pdf_btn));
  $("btn-save-card").classList.toggle("btn-primary", cardOnly);
  $("btn-save-card").classList.toggle("btn-ghost", !cardOnly);
  $("btn-save-card").textContent = meta.platform && !meta.abstract ? "保存题录卡 (.md)" : "仅存摘要卡 (.md)";
  $("btn-arm-handover").textContent = meta.platform ? "等待页面下载并自动入库" : "等待页面下载并自动入库（过验证码）";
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
    if (meta.has_pdf_btn && !meta.platform && !backendOffline) {
      showBanner(
        "请先点「等待页面下载并自动入库（过验证码）」，再回原页下载 PDF 并按提示完成验证。",
        "warn"
      );
    }
  }
}

function getMetadataFromForm() {
  const citation = {};
  if (currentExtracted.platform) {
    for (const key of ["volume", "issue", "pages", "doi"]) {
      citation[key] = $("field-" + key).value.trim();
    }
    citation[currentExtracted.snippet ? "snippet" : "abstract"] = $("field-abstract").value.trim();
  }
  return {
    ...currentExtracted,
    ...citation,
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

function setBusy(busy, label = "", activeButton = "btn-save-direct") {
  const effectiveDisabled = Boolean(busy || backendOffline);
  if ($("field-record")) $("field-record").disabled = effectiveDisabled;
  $("btn-save-direct").disabled = effectiveDisabled;
  $("btn-arm-handover").disabled = effectiveDisabled;
  $("btn-save-card").disabled = effectiveDisabled;
  $("btn-save-snapshot").disabled = effectiveDisabled;
  const button = $(activeButton);
  if (busy && label) {
    button.dataset.orig = button.textContent;
    button.textContent = label;
  } else if (!busy) {
    for (const id of ["btn-save-direct", "btn-save-card"]) {
      const item = $(id);
      if (item.dataset.orig) {
        item.textContent = item.dataset.orig;
        delete item.dataset.orig;
      }
    }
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
      (!st.lastResult.ok || Date.now() - Number(st.lastResult.finishedAt || 0) < 30000)
    ) {
      if (st.lastResult.ok) {
        const r = st.lastResult.result || {};
        const saved = r.duplicate ? "库里已有相同文献。" : "文献已保存。";
        const cleaned = r.trashed_download ? "下载副本已移入" + getTrashLabel() + "。" : "";
        showBanner([r.trash_warning || (saved + cleaned), r.sync_warning].filter(Boolean).join(""),
          r.trash_warning || r.sync_warning ? "warn" : "ok");
      } else {
        showBanner(`上次自动导入未完成。${st.lastResult.error} 请核对下载文件，也可以直接拖入工作台。`, "err");
        await sendMessage({ type: "CLIPPER_CONFIRM_HANDOVER_ERROR", finishedAt: st.lastResult.finishedAt });
      }
    }
  } catch {
    // ignore
  }
}

async function loadTargets() {
  const pill = $("conn-pill");
  const connText = $("conn-text");
  try {
    const data = await sendMessage({ type: "CLIPPER_GET_TARGETS" });
    if (!data || !data.ok) {
      throw Object.assign(new Error(data?.error || "连接失败"), { code: data?.code });
    }
    const wasOffline = backendOffline;
    backendOffline = false;
    if (wasOffline) hideBanner({ force: true });
    pill.className = "conn-pill online";
    connText.textContent = "已连接";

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
    const wrongExtension = err.code === "wrong_extension";
    connText.textContent = oldServer ? "请升级" : wrongExtension ? "请检查目录" : "未连接";
    const message = oldServer ? "请升级并重启本机工作台，再重新加载采集插件。"
      : wrongExtension ? "请从工作台「扩展与设置 → 浏览器文献采集」打开扩展目录，再从该目录加载插件。"
      : OFFLINE_BANNER_MSG;
    showBanner(message, "err", { force: true });
    $("clipper-form").classList.add("hidden");
    $("open-help").classList.remove("hidden");
    setBusy(true);
    return false;
  }
}

function unavailablePage(reason) {
  $("record-picker")?.classList.add("hidden");
  $("page-kind-pill").textContent = "此页无法采集";
  $("meta-bar")?.classList.add("hidden");
  $("clipper-form").classList.add("hidden");
  $("open-help")?.classList.remove("hidden");
  showBanner(reason, "warn");
}

async function extractCurrentTab() {
  let tab = null;
  let tabUrl = "";
  try {
    const tabs = await chrome.tabs.query({ active: true, currentWindow: true });
    tab = tabs && tabs[0];
    if (!tab?.id) return unavailablePage("未找到当前网页，请打开文章正文后重试。");
    currentTabId = tab.id;
    tabUrl = String(tab.url || "");
    currentTabUrl = tabUrl;
    if (/^https?:\/\/(?:chromewebstore\.google\.com(?:\/|$)|chrome\.google\.com\/webstore(?:\/|$)|microsoftedge\.microsoft\.com\/addons(?:\/|$))/i.test(tabUrl)) {
      return unavailablePage("扩展商店不允许采集。请切到文章正文页，再点击工具栏里的采集插件。");
    }
    if (!tabUrl || /^(chrome|edge|about|chrome-extension|moz-extension|devtools):/i.test(tabUrl)) {
      return unavailablePage("当前页面不允许扩展读取。请先打开新闻、政策公告、知网详情页或 PDF。");
    }
    if (/^http:\/\/(?:127\.0\.0\.1|localhost|\[::1\]):8765(?:\/|$)/i.test(tabUrl)) {
      return unavailablePage("当前是本机工作台。请切换到要保存的网页，再点击采集插件。");
    }

    let meta;
    for (let attempt = 0; attempt < 3; attempt++) {
      const res = await chrome.scripting.executeScript({
        target: { tabId: tab.id }, files: ["content/extractor.js"],
      });
      meta = res?.[0]?.result;
      if (!meta?.loading || attempt === 2) break;
      await new Promise(resolve => setTimeout(resolve, 450 * (attempt + 1)));
      if ((await chrome.tabs.get(tab.id)).url !== tabUrl) {
        return unavailablePage("页面已切换，请重新打开插件。");
      }
    }
    if (!meta && (isLikelyPdfUrl(tabUrl) || (await probePdfContentType(tabUrl)))) {
      meta = buildPdfTabFallbackMeta(tab);
    }
    if (!meta) return unavailablePage("没有识别到正文。请等页面加载完成后重新打开插件。");
    displayExtraction(meta);
  } catch (err) {
    if (/extensions gallery|extensions store/i.test(err?.message || "")) {
      return unavailablePage("扩展商店不允许采集。请切到文章正文页，再点击工具栏里的采集插件。");
    }
    if (/^blocked\b|not allowed on this site|cannot be scripted/i.test(err?.message || "")) {
      return unavailablePage("浏览器禁止扩展读取此站点。请在允许扩展访问的文章正文页使用。");
    }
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
    unavailablePage("无法读取当前页面。请确认网站允许扩展访问，等正文加载完成后重试。");
  }
}

if (typeof document !== "undefined") {
  document.addEventListener("DOMContentLoaded", async () => {
    updateHandoverSubText();
    const connected = await loadTargets();
    await globalThis.batchPicker?.init();
    if (connected) {
      await refreshHandoverBanner();
      await extractCurrentTab();
    }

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
            completeImages: $("snapshot-images").checked,
            metadata: getMetadataFromForm() },
        });
        if (!res?.ok) throw new PopupProblem(res?.error || "网页归档失败。");
        if (res.sync_warning) return showBanner(res.sync_warning, "warn");
        const missing = res.omitted_images ? "有 " + res.omitted_images + " 张图片未保存。" : "";
        const saved = res.saved_images ? "已存 " + res.saved_images + " 张图片。" : "";
        showBanner("网页快照已保存。" + saved + (res.sync_queued ? "正在同步正文，完成后可检索。" : "") + missing,
          missing ? "warn" : "ok");
      } catch (err) {
        reportProblem(err);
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
          if (!res || !res.ok) throw new PopupProblem(res?.error || "保存失败");
          if (res.sync_warning) return showBanner(res.sync_warning, "warn");
          showBanner(
            res.duplicate
              ? `库中已存在相同摘要卡（${res.filename}）`
              : `已保存摘要卡：${res.filename}`,
            "ok"
          );
        } catch (err) {
          reportProblem(err);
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
          const message = metadata.platform
            ? res.message.replaceAll("等待页面下载并自动入库（过验证码）", "等待页面下载并自动入库")
            : res.message;
          showBanner(message, "warn");
          return;
        }
        if (!res || !res.ok) {
          throw new PopupProblem(res?.error || "保存失败");
        }
        if (res.sync_warning) return showBanner(res.sync_warning, "warn");
        showBanner(
          res.duplicate
            ? `库中已存在相同 PDF（${res.filename}），已合并更新题录标注。`
            : `已保存「${res.filename}」${res.sync_queued ? "，正在准备检索。" : "。"}`,
          "ok"
        );
      } catch (err) {
        reportProblem(err);
      } finally {
        setBusy(false);
      }
    });

    $("btn-arm-handover").addEventListener("click", async () => {
      if (backendOffline || $("btn-arm-handover").disabled || !$("clipper-form").reportValidity()) return;
      hideBanner();
      const metadata = getMetadataFromForm();
      const target = getSelectedTarget();
      chrome.storage.local.set({ [TARGET_PREF_KEY]: $("field-target").value });
      try {
        const status = await sendMessage({
          type: "CLIPPER_ARM_HANDOVER",
          payload: { target, metadata, pageUrl: currentTabUrl },
        });
        if (!status?.ok) throw new PopupProblem(status?.error || "等待下载失败");
        await refreshHandoverBanner();
      } catch (err) {
        reportProblem(err);
      }
    });

    $("btn-cancel-handover").addEventListener("click", async () => {
      try {
        await sendMessage({ type: "CLIPPER_CANCEL_HANDOVER" });
        await refreshHandoverBanner();
      } catch (err) {
        reportProblem(err);
      }
    });

    $("btn-save-card").addEventListener("click", async () => {
      if (backendOffline || $("btn-save-card").disabled || !$("clipper-form").reportValidity()) return;
      hideBanner();
      const metadata = getMetadataFromForm();
      const target = getSelectedTarget();
      chrome.storage.local.set({ [TARGET_PREF_KEY]: $("field-target").value });
      const cardLabel = metadata.platform && !metadata.abstract ? "题录卡" : "摘要卡";
      setBusy(true, "保存" + cardLabel + "中…", "btn-save-card");
      try {
        const res = await sendMessage({ type: "CLIPPER_SAVE_CARD", payload: { target, metadata } });
        if (!res || !res.ok) throw new PopupProblem(res?.error || "保存失败");
        if (res.sync_warning) return showBanner(res.sync_warning, "warn");
        showBanner(
          res.duplicate
            ? `库中已存在相同${cardLabel}（${res.filename}）。`
            : `已保存${cardLabel}「${res.filename}」${res.sync_queued ? "，正在准备检索。" : "。"}`,
          "ok"
        );
      } catch (err) {
        reportProblem(err);
      } finally {
        setBusy(false);
      }
    });
  });
}
