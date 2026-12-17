// One explicit selection per browser session. Only this worker owns the queue.
// Never store PDFs, whole pages or browser credentials in extension storage.
const ClipperBatch = (() => {
  const KEY = "paperRagClipperBatch";
  const LIMIT = 20;
  const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
  const running = job => ["running", "stopping"].includes(job?.status);
  let current, flight, reservation = false;
  let commands = Promise.resolve();
  const active = () => reservation || running(current);
  const pending = row => row.state === "waiting" || row.state === "working";
  const persist = job => chrome.storage.session.set({[KEY]: job});

  function summary(job) {
    if (!job) return null;
    return {
      id:job.id, status:job.status, reason:job.reason, mode:job.mode,
      target:job.target, source:job.source,
      rows:job.rows.map(({metadata, state, note, kind}) => ({
        title:metadata.title, url:metadata.url, state, note, kind
      }))
    };
  }

  async function restore() {
    if (current !== undefined) return;
    current = (await chrome.storage.session.get(KEY))[KEY] || null;
    if (running(current)) {
      // Worker suspension may have occurred between an import and its acknowledgement.
      for (const row of current.rows) if (row.state === "working") row.state = "waiting";
      current.status = "paused";
      current.reason = "上次采集中断，请核对本机保存结果，再继续未完成的条目。";
      await persist(current);
    }
  }

  function publicHttp(raw) {
    try {
      const u = new URL(raw);
      const h = u.hostname.replace(/\.$/, "");
      if (!/^https?:$/.test(u.protocol) || u.username || u.password || u.port ||
          !h.includes(".") || h.includes(":") || /(?:^|\.)(?:localhost|local|internal|lan|home|\d+)$/i.test(h)) return "";
      return u.href;
    } catch { return ""; }
  }

  function samePlatform(host, platform) {
    return ({
      cnki:/(^|\.)cnki\.(net|com\.cn|cn)$/i,
      wanfang:/(^|\.)wanfangdata\.com\.cn$/i,
      vip:/(^|\.)(cqvip\.com|vipslib\.com)$/i
    })[platform]?.test(host);
  }

  // Executed in the original result tab's isolated world. Read only a selected
  // detail page, without running its scripts or fetching its images/frames.
  async function inspectDetail(url, expectedTitle, origin) {
    if (location.origin !== origin) return {changed:true};
    const response = await fetch(url, {credentials:"same-origin", referrerPolicy:"same-origin",
      signal:AbortSignal.timeout(18000)});
    if ([401,403,429].includes(response.status) ||
        /(?:captcha|verify|passport|[/.]login[./?]|\/sorry\/)/i.test(response.url)) return {blocked:true};
    if (!response.ok || !response.body) return {failed:true};
    if (Number(response.headers.get("content-length")) > 4000000) return {failed:true};
    const reader = response.body.getReader();
    let size = 0, html = "";
    const decoder = new TextDecoder();
    for (;;) {
      const {done, value} = await reader.read();
      if (done) break;
      if ((size += value.length) > 4000000) {
        await reader.cancel();
        return {failed:true};
      }
      html += decoder.decode(value, {stream:true});
    }
    const template = document.createElement("template");
    template.innerHTML = html + decoder.decode();
    const root = template.content;
    root.querySelectorAll("script,style,aside,footer,.recommend,.related,.references,.reference,.related-list").forEach(n => n.remove());
    const title = root.querySelector('meta[name="citation_title" i]')?.content ||
      root.querySelector(".wx-tit h1, .paperDetail_tt, .detailTitleCN, .article-title h1, h1.title, h1")?.textContent;
    const normalize = value => value.normalize("NFKC").replace(/\s+/g, "").toLowerCase();
    if (/人机验[证證]|验证码|请先登录|请完成安全验证|unusual traffic|captcha|sign in to continue/i.test(
        (root.querySelector("title")?.textContent || "") + root.textContent.trim().slice(0,800)) ||
        root.querySelector('input[type="password"]')) return {blocked:true};
    if (!title || normalize(title) !== normalize(expectedTitle)) return {};
    const link = root.querySelector('meta[name="citation_pdf_url" i]')?.content ||
      [...root.querySelectorAll('#pdfDown, a[name="pdfDown"], .btn-dlpdf a, a.btn-dlpdf, [data-pdf-url], a[href]')]
        .filter(a => a.matches('#pdfDown,a[name="pdfDown"],.btn-dlpdf a,a.btn-dlpdf,[data-pdf-url]') ||
          /PDF\s*下载|下载\s*PDF/i.test(a.textContent || a.title))
        .map(a => a.getAttribute("data-pdf-url") || a.getAttribute("href") || a.getAttribute("data-url") || a.getAttribute("data-href"))
        .find(raw => raw && !/^(?:\s*#|javascript:)/i.test(raw));
    if (!link || /^(?:javascript:|#)/i.test(link.trim())) return {};
    const pdf = new URL(link, response.url);
    if (/\/(?:login|verify|captcha|passport|signin)(?:[/?#]|$)/i.test(pdf.href)) return {blocked:true};
    return {pdf:pdf.href};
  }

  class NeedsAction extends Error {}

  // For a public publisher PDF on another origin, use the browser's download
  // manager, not blanket site permissions. Only the exact download we initiated
  // can be handed to Studio. Never claim a coincident manual browser download.
  async function externalPdf(job, metadata, url) {
    if (!url.startsWith("https://")) throw new CaptureProblem("跨站下载需要安全链接，请打开原条目核对。");
    let id;
    try {
      id = await chrome.downloads.download({url, saveAs:false, conflictAction:"uniquify",
        filename:"PaperRAG-" + crypto.randomUUID() + ".pdf"});
    } catch {
      throw new NeedsAction("浏览器没有开始下载，请核对原站权限和下载设置。");
    }
    const deadline = Date.now() + 90000;
    while (Date.now() < deadline) {
      const [item] = await chrome.downloads.search({id});
      if (!item || item.id !== id || item.byExtensionId !== chrome.runtime.id ||
          item.state === "interrupted" || item.paused) {
        throw new NeedsAction("浏览器下载中断，请在下载记录中核对，或到原站登录、验证。");
      }
      if (item.state === "complete") {
        if (!item.exists || !/\.pdf$/i.test(item.filename) || !publicHttp(item.finalUrl || url).startsWith("https://") ||
            /html|xml|json|javascript/i.test(item.mime) || item.danger !== "safe") {
          throw new NeedsAction("下载内容需要核对，请查看浏览器下载记录，并在原站完成验证。");
        }
        try {
          return await fetchJson("/api/clipper/import", {
            method:"POST", headers:{"Content-Type":"application/json"},
            body:JSON.stringify({...job.target, sync_mode:"background", metadata,
              local_downloaded_path:item.filename, trash_downloaded_source:true})
          });
        } catch (err) {
          throw new NeedsAction(captureMessage(err) + " 请先核对浏览器下载记录，避免重复下载。");
        }
      }
      await sleep(500);
    }
    await chrome.downloads.cancel(id).catch(()=>{});
    throw new NeedsAction("下载等待超时，请先检查浏览器中的下载记录。");
  }

  async function collect(job, row) {
    const metadata = row.metadata;
    if (job.mode === "cards" || row.cardOnly) return saveMetadataCardOnly({target:job.target, metadata}, true);
    let url = row.pdf;
    if (!url && metadata.url && metadata.platform !== "scholar" && !row.caj) {
      const detail = new URL(metadata.url);
      if (detail.origin === job.origin || samePlatform(detail.hostname, metadata.platform)) {
        let info;
        try {
          const [response] = await chrome.scripting.executeScript({target:{tabId:job.tabId},
            func:inspectDetail, args:[detail.href, metadata.title, job.origin]});
          info = response?.result;
        } catch { /* missing access or tab closed */ }
        if (!info || info.changed) throw new NeedsAction("请返回原检索页，确认已登录并重新打开插件，再继续。");
        if (info.blocked) throw new NeedsAction("网站要求登录或验证，请打开原条目完成操作后继续。");
        if (info.failed) throw new CaptureProblem("未能读取这篇文献的详情，请稍后重试。");
        const candidate = publicHttp(info.pdf);
        if (candidate && (new URL(candidate).origin === job.origin ||
            samePlatform(new URL(candidate).hostname,metadata.platform))) url = candidate;
      }
    }
    if (!url) {
      if (!job.fallback) throw new CaptureProblem("未找到可直接下载的 PDF，请从原条目手动下载。");
      const saved = await saveMetadataCardOnly({target:job.target, metadata}, true);
      return {...saved, fallback:true};
    }
    if (new URL(url).origin !== job.origin) return externalPdf(job, metadata, url);
    const result = await fetchPdfInTabContext(job.tabId, url, PDF_FETCH_TIMEOUT_MS, job.origin);
    if (result.ok && result.base64) {
      return importPdfBlob(job.target, metadata, base64ToBlob(result.base64,"application/pdf"), true);
    }
    if (result.reason === "not_pdf" || [401,403,429].includes(result.status)) {
      throw new NeedsAction("原站未返回 PDF，可能需要登录、验证或访问权限。请核对后再继续。");
    }
    if (["inject_failed","changed","fetch_error","empty_result"].includes(result.reason)) {
      throw new NeedsAction("未能从原检索页读取，请返回该页并检查登录、验证和网络连接。");
    }
    throw new CaptureProblem(result.reason === "too_large" ? "文件较大，请从原站手动下载。" :
      "这份 PDF 暂时无法下载，请稍后重试或查看原条目。");
  }

  function duplicate(job, row) {
    const a = row.metadata;
    return job.rows.some(other => {
      if (other === row || !["saved","duplicate"].includes(other.state)) return false;
      const b = other.metadata;
      if (other.kind === "card" && row.pdf && !row.cardOnly) return false;
      if (a.doi && b.doi) return a.doi.toLowerCase() === b.doi.toLowerCase();
      return a.title === b.title && ((a.url && a.url === b.url) || (row.pdf && row.pdf === other.pdf));
    });
  }

  async function run(job) {
    try {
      for (const row of job.rows) {
        if (job.status !== "running") break;
        if (!pending(row)) continue;
        row.state = "working";
        row.note = job.mode === "cards" || row.cardOnly ? "正在保存题录" : "正在获取全文";
        await persist(job);
        await setBadge(String(job.rows.filter(pending).length));
        try {
          if (duplicate(job,row)) {
            row.state = "duplicate";
            row.note = "本批已保存相同文献";
          } else {
            const saved = await collect(job, row);
            row.state = saved.duplicate ? "duplicate" : "saved";
            row.kind = saved.kind;
            const label = saved.kind === "pdf" ? "PDF" : "题录";
            row.note = (saved.duplicate ? "库中已有" : "已保存") + label;
            if (saved.fallback) row.note += " · 未获取全文";
            if (saved.sync_warning || saved.trash_warning) row.note += " · " + (saved.sync_warning || saved.trash_warning);
          }
        } catch (err) {
          if (err instanceof NeedsAction) {
            row.state = "waiting";
            row.note = "等待核对";
            job.status = "paused";
            job.reason = err.message;
          } else {
            row.state = "failed";
            row.note = captureMessage(err);
          }
        }
        await persist(job);
        if (job.mode === "pdf" && job.status === "running" && job.rows.some(pending)) await sleep(1000);
      }
      if (!job.rows.some(pending)) {
        job.status = "done";
        job.reason = "";
      } else if (job.status === "stopping") {
        job.status = "paused";
        job.reason = "已暂停，已保存的文献会保留。";
      }
      await persist(job);
      const warn = job.status === "paused" || job.rows.some(row => row.state === "failed");
      await setBadge(warn ? "!" : "✓", warn ? "#b45309" : "#047857");
      if (!warn) await scheduleBadgeClear();
    } catch {
      job.status = "paused";
      job.reason = "进度保存中断，请核对工作台已有文献后再继续。";
      await persist(job).catch(()=>{});
    }
  }

  async function checkTarget(target) {
    const data = await fetchJson("/api/clipper/targets", {method:"POST"});
    const folders = target?.kb === "theory" ? data.theory_sub_kbs :
      data.primary_projects?.find(p => p.project === target?.project)?.sub_kbs;
    if (!Array.isArray(folders) || (target.sub_kb && !folders.some(f => f.sub_kb === target.sub_kb))) {
      throw new CaptureProblem("目标项目或子库已变化，请重新打开插件并选择可写的保存位置。");
    }
  }

  async function start(payload) {
    const {selection, mode, tabId, target} = payload;
    if (!Array.isArray(selection) || !selection.length || selection.length > LIMIT ||
        new Set(selection.map(s => s.index)).size !== selection.length) {
      throw new CaptureProblem("每批请选择 1 至 20 篇不同的文献。");
    }
    if (!["cards","pdf"].includes(mode) || !Number.isInteger(tabId) ||
        !["primary","theory"].includes(target?.kb) || (target.kb === "primary" && !target.project)) {
      throw new CaptureProblem("请重新选择采集方式和保存位置。");
    }
    await checkTarget(target);
    const [injected] = await chrome.scripting.executeScript({target:{tabId},files:["content/extractor.js"]});
    const list = injected?.result;
    const tab = await chrome.tabs.get(tabId);
    const page = publicHttp(tab.url);
    if (!page || tab.url !== payload.pageUrl || !Array.isArray(list?.records) ||
        !["cnki_list","wanfang_list","vip_list","scholar_list"].includes(list.page_kind)) {
      throw new CaptureProblem("检索页已变化，请重新打开插件核对要保存的条目。");
    }
    const rows = selection.map(({index, identity}) => {
      const item = Number.isInteger(index) && list.records[index];
      if (!item || JSON.stringify([item.title,item.authors,item.year,item.doi,item.url,item.pdf_url]) !== identity) {
        throw new CaptureProblem("列表已变化，请重新选择文献。");
      }
      const {pdf_url, has_pdf_btn, has_caj_only, preselected, ...metadata} = item;
      metadata.url = publicHttp(metadata.url);
      return {metadata, pdf:mode === "pdf" ? publicHttp(pdf_url) : "", caj:has_caj_only,
        state:"waiting", note:"等待采集"};
    });
    const job = {
      id:crypto.randomUUID(), tabId, origin:new URL(page).origin, source:list.page_label,
      mode, fallback:payload.fallback === true, rows, status:"running", reason:"",
      target:{kb:target.kb, project:target.project, sub_kb:target.sub_kb, auto_sync:target.auto_sync !== false}
    };
    await persist(job);
    current = job;
  }

  async function handle(payload) {
    await restore();
    const action = payload?.action;
    if (action === "status") return {ok:true, job:summary(current)};
    if (!running(current) && flight) await flight;
    if (action !== "start" && (!current || payload.id !== current.id)) {
      throw new CaptureProblem("采集任务已变化，请重新打开插件。");
    }
    if (action === "pause" && running(current)) {
      current.status = "stopping";
      await persist(current);
    } else if (active()) {
      throw new CaptureProblem("已有一批文献正在保存，请稍后再试。");
    } else if (action === "clear") {
      await chrome.storage.session.remove(KEY);
      current = null;
      await setBadge("");
    } else {
      reservation = true;
      try {
        if ((await getHandoverStatus()).pending) throw new CaptureProblem("正在等待单篇下载，请先完成或取消。");
        if (action === "start") {
          if (current) throw new CaptureProblem("请先查看并关闭上一批记录。");
          await start(payload);
        } else {
          await checkTarget(current.target);
          if (action === "retry" && current.status === "done" && current.rows.some(r => r.state === "failed")) {
            for (const row of current.rows) if (row.state === "failed") row.state = "waiting";
          } else if (current.status === "paused" && ["resume","card","skip"].includes(action)) {
            const row = current.rows.find(pending);
            if (action === "card" && row) row.cardOnly = true;
            if (action === "skip" && row) Object.assign(row,{state:"skipped",note:"已跳过"});
          } else throw new CaptureProblem("请重新核对待处理条目。");
          current.status = "running";
          current.reason = "";
          await persist(current);
        }
        flight = run(current);
      } finally { reservation = false; }
    }
    return {ok:true,job:summary(current)};
  }

  return {active, command(payload) {
    const next = commands.then(() => handle(payload));
    commands = next.catch(()=>{});
    return next;
  }};
})();
