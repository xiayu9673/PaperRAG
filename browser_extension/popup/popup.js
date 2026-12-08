const TARGET_PREF_KEY = "paperRagLastClipperTarget";
const $ = (id) => document.getElementById(id);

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
  has_caj_only: false,
};

function sendMessage(msg) {
  return new Promise((resolve, reject) => {
    chrome.runtime.sendMessage(msg, (resp) => {
      if (chrome.runtime.lastError) {
        reject(new Error(chrome.runtime.lastError.message));
        return;
      }
      resolve(resp);
    });
  });
}

function showBanner(text, kind = "ok") {
  const el = $("status-banner");
  el.className = `banner banner-${kind}`;
  el.textContent = text;
  el.classList.remove("hidden");
}

function hideBanner() {
  $("status-banner").classList.add("hidden");
}

function formatSubKbDisplay(raw) {
  return String(raw || "")
    .split("/")
    .map((s) => s.replace(/^\d+_(?=[\u4e00-\u9fff])/, ""))
    .join(" / ");
}

function parseTargetValue(val) {
  if (!val) return { kb: "theory", project: "", sub_kb: "" };
  const [kb, project, sub_kb] = String(val).split("|");
  return { kb: kb || "theory", project: project || "", sub_kb: sub_kb || "" };
}

function getMetadataFromForm() {
  return {
    ...currentExtracted,
    title: $("field-title").value.trim(),
    authors: $("field-authors")
      .value.split(/[,，;；、]+/)
      .map((s) => s.trim())
      .filter(Boolean),
    year: $("field-year").value.trim(),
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
  $("btn-save-direct").disabled = busy;
  $("btn-arm-handover").disabled = busy;
  $("btn-save-card").disabled = busy;
  if (busy && label) {
    $("btn-save-direct").dataset.orig = $("btn-save-direct").textContent;
    $("btn-save-direct").textContent = label;
  } else if (!busy && $("btn-save-direct").dataset.orig) {
    $("btn-save-direct").textContent = $("btn-save-direct").dataset.orig;
  }
}

async function refreshHandoverBanner() {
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

    if (st && st.lastResult && Date.now() - Number(st.lastResult.finishedAt || 0) < 30000) {
      if (st.lastResult.ok) {
        const r = st.lastResult.result || {};
        showBanner(
          r.duplicate
            ? `上次自动接管：库中已存在相同文件（${r.filename}），下载目录副本已移入废纸篓。`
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

async function loadTargets() {
  const pill = $("conn-pill");
  const connText = $("conn-text");
  try {
    const data = await sendMessage({ type: "CLIPPER_GET_TARGETS" });
    if (!data || !data.ok) {
      throw new Error(data?.error || "连接失败");
    }
    pill.className = "conn-pill online";
    connText.textContent = "已连接";

    const sel = $("field-target");
    const options = [];
    const thGroup = document.createElement("optgroup");
    thGroup.label = "理论文献库";
    for (const s of data.theory_sub_kbs || []) {
      const opt = document.createElement("option");
      opt.value = `theory||${s.sub_kb}`;
      opt.textContent = `理论库 · ${formatSubKbDisplay(s.sub_kb)}`;
      thGroup.appendChild(opt);
      options.push(opt.value);
    }
    const rootOpt = document.createElement("option");
    rootOpt.value = "theory||";
    rootOpt.textContent = "理论库 · 根目录";
    thGroup.appendChild(rootOpt);
    options.push(rootOpt.value);
    sel.appendChild(thGroup);

    for (const p of data.primary_projects || []) {
      const pg = document.createElement("optgroup");
      pg.label = `一手资料 · ${p.project === "default" ? "默认项目" : p.project}`;
      for (const s of p.sub_kbs || []) {
        const opt = document.createElement("option");
        opt.value = `primary|${p.project}|${s.sub_kb}`;
        opt.textContent = `${p.project === "default" ? "默认项目" : p.project} · ${formatSubKbDisplay(s.sub_kb)}`;
        pg.appendChild(opt);
        options.push(opt.value);
      }
      sel.appendChild(pg);
    }

    const saved = await chrome.storage.local.get([TARGET_PREF_KEY]);
    const savedVal = saved[TARGET_PREF_KEY];
    if (savedVal && options.includes(savedVal)) {
      sel.value = savedVal;
    } else if (options.length) {
      sel.value = options[0];
    }
  } catch {
    pill.className = "conn-pill offline";
    connText.textContent = "未启动";
    showBanner("未连接到本地「个人rag知识库」（127.0.0.1:8765），请先打开桌面软件后再保存。", "err");
    setBusy(true);
  }
}

async function extractCurrentTab() {
  try {
    const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
    if (!tab || !tab.id) return;
    if (/^(chrome|edge|about|chrome-extension):/i.test(tab.url || "")) {
      showBanner("当前是浏览器内置页面，无法提取文献信息。", "warn");
      return;
    }

    const res = await chrome.scripting.executeScript({
      target: { tabId: tab.id },
      files: ["content/extractor.js"],
    });
    let meta = res && res[0] && res[0].result;
    if (!meta && /\.pdf(?:$|[?#])/i.test(tab.url || "")) {
      meta = {
        page_kind: "pdf_tab",
        page_label: "PDF 标签页",
        title: (tab.title || "").replace(/\.pdf$/i, "").trim() || "PDF 文献",
        authors: [],
        year: "",
        journal: "",
        keywords: [],
        abstract: "",
        doi: "",
        url: tab.url,
        pdf_url: tab.url,
        has_caj_only: false,
      };
    }
    if (!meta) return;

    currentExtracted = meta;
    $("page-kind-pill").textContent = meta.page_label || "当前网页";
    $("pdf-detected-pill").classList.toggle("hidden", !meta.pdf_url);
    $("caj-only-pill").classList.toggle("hidden", !meta.has_caj_only);

    $("field-title").value = meta.title || "";
    $("field-authors").value = (meta.authors || []).join(", ");
    $("field-year").value = meta.year || "";
    $("field-journal").value = meta.journal || "";
    $("field-keywords").value = (meta.keywords || []).join(", ");

    if (!meta.pdf_url) {
      $("btn-save-direct").textContent = "保存题录摘要卡 (.md)";
    }
  } catch (err) {
    showBanner(`读取当前页面失败：${err.message}`, "warn");
  }
}

document.addEventListener("DOMContentLoaded", async () => {
  await Promise.all([loadTargets(), extractCurrentTab(), refreshHandoverBanner()]);

  $("field-target").addEventListener("change", () => {
    chrome.storage.local.set({ [TARGET_PREF_KEY]: $("field-target").value });
  });

  $("clipper-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    hideBanner();
    const metadata = getMetadataFromForm();
    const target = getSelectedTarget();
    chrome.storage.local.set({ [TARGET_PREF_KEY]: $("field-target").value });

    if (!metadata.pdf_url) {
      setBusy(true, "保存摘要卡中…");
      try {
        const res = await sendMessage({ type: "CLIPPER_SAVE_CARD", payload: { target, metadata } });
        if (!res.ok) throw new Error(res.error || "保存失败");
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
        payload: { target, metadata },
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
    hideBanner();
    const metadata = getMetadataFromForm();
    const target = getSelectedTarget();
    chrome.storage.local.set({ [TARGET_PREF_KEY]: $("field-target").value });
    try {
      await sendMessage({ type: "CLIPPER_ARM_HANDOVER", payload: { target, metadata } });
      await refreshHandoverBanner();
    } catch (err) {
      showBanner(err.message, "err");
    }
  });

  $("btn-cancel-handover").addEventListener("click", async () => {
    await sendMessage({ type: "CLIPPER_CANCEL_HANDOVER" });
    await refreshHandoverBanner();
  });

  $("btn-save-card").addEventListener("click", async () => {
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
