(() => {
  const cleanText = (s) => String(s || "").replace(/\s+/g, " ").trim();

  const metaValues = (names) => {
    const wanted = names.map((n) => String(n || "").trim().toLowerCase()).filter(Boolean);
    if (!wanted.length) return [];
    const allMetas = Array.from(document.querySelectorAll("meta") || []);
    if (allMetas.length) {
      const buckets = new Map(wanted.map((k) => [k, []]));
      for (const el of allMetas) {
        const attrName = String(el.getAttribute("name") || "").trim().toLowerCase();
        const attrProp = String(el.getAttribute("property") || "").trim().toLowerCase();
        const val = cleanText(el.getAttribute("content"));
        if (!val) continue;
        if (attrName && buckets.has(attrName)) {
          buckets.get(attrName).push(val);
        } else if (attrProp && buckets.has(attrProp)) {
          buckets.get(attrProp).push(val);
        }
      }
      const out = [];
      for (const key of wanted) {
        out.push(...buckets.get(key));
      }
      return out;
    }
    const out = [];
    for (const name of names) {
      document
        .querySelectorAll(
          `meta[name="${name}" i], meta[property="${name}" i], meta[name="${name}"], meta[property="${name}"]`
        )
        .forEach((el) => {
          const val = cleanText(el.getAttribute("content"));
          if (val) out.push(val);
        });
    }
    return out;
  };

  const firstMeta = (names) => metaValues(names)[0] || "";

  const extractYear = (raw) => {
    const m = String(raw || "").match(/(?:^|\D)(1\d{3}|20\d{2})(?:(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01]))?(?!\d)/);
    return m ? m[1] : "";
  };

  const splitList = (raw) =>
    String(raw || "")
      .split(/[;；、,，]+/)
      .map((s) => cleanText(s))
      .filter(Boolean);

  const uniqueList = (arr) => {
    const seen = new Set();
    const out = [];
    for (const item of arr) {
      const k = cleanText(item);
      if (k && !seen.has(k)) {
        seen.add(k);
        out.push(k);
      }
    }
    return out;
  };

  const SEO_KEYWORD_BLACKLIST = new Set([
    "中国知网",
    "cnki",
    "知网",
    "中国学术期刊网络出版总库",
    "中国博士学位论文全文数据库",
    "中国优秀硕士学位论文全文数据库",
    "学术期刊",
    "期刊",
    "期刊网",
    "论文",
    "论文网",
    "论文下载",
    "全文下载",
    "文献",
    "学术文献",
    "文献下载",
    "免费下载",
    "在线阅读",
    "学位论文",
    "博士论文",
    "硕士论文",
    "硕博论文",
    "会议论文",
    "万方",
    "万方数据",
    "维普",
    "维普网",
    "百度学术",
    "谷歌学术",
    "google scholar",
    "学术搜索",
    "知识服务平台",
    "数字图书馆",
    "数据库",
    "首页",
    "官网",
    "pdf下载",
    "caj下载",
  ]);

  const SEO_KEYWORD_PATTERNS = [
    /^中国知网/i,
    /^cnki\b/i,
    /全文数据库$/,
    /网络出版总库$/,
    /^(?:论文|文献|期刊|全文)?(?:免费)?下载$/,
  ];

  const isGenericSeoKeyword = (kw) => {
    const k = cleanText(kw);
    if (!k || k.length > 60) return true;
    const lower = k.toLowerCase();
    if (SEO_KEYWORD_BLACKLIST.has(lower)) return true;
    return SEO_KEYWORD_PATTERNS.some((re) => re.test(k));
  };

  const filterKeywords = (arr) => uniqueList(arr).filter((k) => !isGenericSeoKeyword(k));

  const extractMetaKeywords = (includeCitation = true) => {
    if (includeCitation) {
      const citKw = filterKeywords(metaValues(["citation_keywords"]).flatMap(splitList));
      if (citKw.length) return citKw;
    }
    return filterKeywords(metaValues(["keywords"]).flatMap(splitList));
  };

  const resolveAbsUrl = (raw) => {
    if (!raw || /^(?:#|javascript:|data:|mailto:)/i.test(raw.trim())) return "";
    try {
      const url = new URL(raw, location.href);
      return /^https?:$/.test(url.protocol) && !url.username && !url.password ? url.href : "";
    } catch {
      return "";
    }
  };

  const filenameFromUrl = (rawUrl) => {
    try {
      const u = new URL(rawUrl);
      const seg = decodeURIComponent(u.pathname.split("/").pop() || "");
      return seg.replace(/\.pdf$/i, "").trim();
    } catch {
      return "";
    }
  };

  const isDirectPdfTab =
    document.contentType === "application/pdf" ||
    /\.pdf$/i.test(location.pathname || "") ||
    Boolean(
      document.body &&
        document.body.children.length === 1 &&
        document.body.querySelector('embed[type="application/pdf"]')
    );

  if (isDirectPdfTab) {
    const rawTitle = cleanText(document.title).replace(/\.pdf$/i, "") || filenameFromUrl(location.href) || "未命名 PDF";
    return {
      page_kind: "pdf_tab",
      page_label: "PDF 标签页",
      title: rawTitle,
      authors: [],
      year: extractYear(rawTitle),
      journal: "",
      keywords: [],
      abstract: "",
      doi: "",
      url: location.href,
      pdf_url: location.href,
      has_pdf_btn: true,
      has_caj_only: false,
    };
  }

  // Specialised pages must win over generic citation tags and CNKI-like download buttons.
  // Only read the current document. No background searches, exports or login requests.
  function academicSource() {
    const host = location.hostname.toLowerCase().replace(/\.$/, "");
    const path = location.pathname || "/";
    // Leave CNKI's single-paper parser below in charge of article detail pages.
    const cnki = /(^|\.)cnki\.(net|com\.cn|cn)$/.test(host);
    const proxy = /(?:^|[.-])(?:webvpn|libvpn|vpn|ezproxy|wengine|carsi)(?:[.-]|$)/.test(host);
    if ((cnki || proxy && document.querySelector(".result-table-list, #gridTable .fz14")) &&
        !/\/kcms2?\/(?:article|detail)\//i.test(path) &&
        !document.querySelector(".wx-tit h1, .paperDetail .paperDetail_tt, #ChDivSummary") &&
        (document.querySelector(".result-table-list, #gridTable .fz14, .result-table .name a") ||
         /\/(?:kns8s?\/)?(?:defaultresult|brief|search|result)(?:[./]|$)/i.test(path))) return "cnki";
    if (/(^|\.)wanfangdata\.com\.cn$/.test(host)) return "wanfang";
    if (/(^|\.)(cqvip\.com|vipslib\.com)$/.test(host)) return "vip";
    if (/^scholar\.google\.(?:com|cat|[a-z]{2}|(?:com|co)\.[a-z]{2})$/.test(host)) return "scholar";
    if (/(?:^|[.-])(?:webvpn|libvpn|vpn|ezproxy|wengine|carsi)(?:[.-]|$)/.test(host)) {
      const proxy = (host + path).toLowerCase();
      if (/wanfangdata[.-]com[.-]cn/.test(proxy) || document.querySelector(".detailTitleCN, wf-article-list")) return "wanfang";
      if (/cqvip[.-]com|\/qikan\/article\/detail/.test(proxy) || document.querySelector(".article-main .article-title, .horizontalData-f")) return "vip";
      if (/scholar[.-]google/.test(proxy) && document.querySelector(".gs_ri, #gsc_oci_title, #gsc_a_b")) return "scholar";
    }
    return "";
  }

  const platform = academicSource();
  if (platform) {
    const brand = { cnki:"知网", wanfang: "万方", vip: "维普", scholar: "Google Scholar" }[platform];
    const reject = (message, loading = false) => ({ page_kind: "unavailable", error: brand + " · " + message, loading });
    const all = (root, sel) => Array.from(root?.querySelectorAll(sel) || []);
    const text = (node) => cleanText(node?.innerText || node?.textContent);
    const get = (root, selector) => text(root?.querySelector(selector));
    const href = (node) => resolveAbsUrl(node?.getAttribute("href") || "");
    const first = (root, selectors) => {
      for (const selector of selectors) {
        const value = get(root, selector);
        if (value) return value;
      }
      return "";
    };
    const without = (node, omit) => {
      if (!node?.cloneNode) return text(node);
      const copy = node.cloneNode(true);
      all(copy, omit).forEach(el => el.remove());
      return text(copy);
    };
    const docUrl = (raw) => {
      const url = resolveAbsUrl(raw);
      if (!url) return "";
      const u = new URL(url);
      u.hash = "";
      for (const name of [...u.searchParams.keys()]) {
        if (/auth|session|token|ticket|passw|cookie|secret|signature|^(sign|expires?|expireTime|sid|key|code|from|utm_.+)$/i.test(name)) {
          u.searchParams.delete(name);
        }
      }
      return u.href;
    };
    const doiFrom = (raw) => {
      let val = String(raw || "");
      try { val = decodeURIComponent(val); } catch { /* keep the original value */ }
      return (val.match(/\b10\.\d{4,9}\/[-._;()/:+a-z0-9]+/i)?.[0] || "").replace(/[.,;:]+$/, "");
    };
    const tidyNames = (names) => uniqueList(names.flatMap(n => splitList(n))
      .flatMap(n => n.split(/(?<=[\u3400-\u9fff]{2})\s+(?=[\u3400-\u9fff]{2})/)).map(n =>
      n.replace(/^(?:作者|著者|Authors?)\s*[:：]\s*/i, "").replace(/\s*(?:\[\d+(?:[,，]\d+)*\]|[¹²³⁴⁵⁶⁷⁸⁹*†\d])+$/g, "")
        .replace(/\s*(?:…+|\.{3}|et al\.?)$/i, "").trim()
    ).filter(n => n && n.length < 100 && !/^(?:更多|展开|收起|认领|等|et al\.?|[•·]|【.+】)$/i.test(n)));
    const pubDetails = (str) => {
      const info = cleanText(str);
      const compact = info.match(/(?:19|20)\d{2}\s*[,，]\s*(\d+)?\s*[(（](\d+)[)）]/);
      return {
        year: extractYear(info),
        volume: info.match(/(?:第\s*)?(\d+)\s*卷/)?.[1] || compact?.[1] || "",
        issue: info.match(/(?:第\s*)?([0-9]+)\s*期/)?.[1] || compact?.[2] || "",
        pages: info.replace(/\b(?:19|20)\d{2}-\d{1,2}(?:-\d{1,2})?\b/g, "")
          .match(/(?:^|[^\d])([A-Z]?\d{1,5}\s*[-–—~～]\s*[A-Z]?\d{1,5})(?=\D|$)/i)?.[1].replace(/\s/g, "") || "",
      };
    };
    const entry = (fields) => ({
      page_kind: platform + "_detail", page_label: brand + " · 文献详情", platform,
      title: "", authors: [], year: "", journal: "", keywords: [], doi: "", abstract: "",
      volume: "", issue: "", pages: "", snippet: "", url: "", pdf_url: "",
      has_pdf_btn: false, has_caj_only: false, ...fields,
    });
    function resultList(items, label = "检索结果") {
      const records = items.filter(item => item?.title);
      if (!records.length) return reject("未找到可采集的文献，请打开单篇详情或等待列表加载完成后重试。");
      return { page_kind: platform + "_list", page_label: brand + " · " + label, records };
    }
    const blocked = /\/(?:verify|captcha|login|signin|sorry|security-check)(?:\/|$)/i.test(location.pathname) ||
      /^(?:verify|login|passport)\./i.test(location.hostname) ||
      /^(?:安全验证|访问验证|人机验证|登录|请登录|Just a moment)/i.test(document.title) ||
      /需要确认您是真人操作|请完成安全验证后继续访问|our systems have detected unusual traffic|系统检测到.*异常流量/i
        .test(document.body?.innerText?.slice(0, 800) || "");
    if (blocked) return reject("当前是登录或验证页面。请在原站完成操作，进入文献页后再打开插件。");

    // Scholar renders a separate resource column. A link marked HTML, the cite control
    // or a PDF on a neighbouring row is not the selected paper's full text.
    if (platform === "scholar") {
      const pdfLink = (root, titleLink) => {
        const link = all(root, ".gs_or_ggsm a[href], #gsc_oci_title_gg a[href], .gs_ggs a[href]")
          .find(a => /\[\s*pdf\s*\]/i.test(text(a)) && href(a) && !a.matches(".gs_or_aia"));
        return href(link) || (/\.pdf(?:$|[?#])/i.test(titleLink) ? titleLink : "");
      };
      const detail = document.querySelector("#gsc_oci_title");
      if (detail && text(detail) && !detail.closest('[aria-hidden="true"],[hidden]')) {
        const values = new Map();
        for (const label of all(document, "#gsc_oci_table .gsc_oci_field")) {
          values.set(text(label).replace(/[:：]$/, "").toLowerCase(), text(label.nextElementSibling));
        }
        const field = (...keys) => keys.map(k => values.get(k)).find(Boolean) || "";
        const link = href(detail.querySelector("a[href]"));
        const pdf = pdfLink(detail.parentElement, link);
        return entry({
          title: text(detail), authors: tidyNames([field("authors","author","作者","著者")]),
          year: extractYear(field("publication date","date","发表日期","出版日期","發表日期","出版年")),
          journal: field("journal","conference","book","publication","publisher","期刊","会议","會議","图书","書籍","出版物","出版商","出版社"),
          volume: field("volume","卷","卷号","卷號"), issue: field("issue","期","期号","期號"),
          pages: field("pages","页码","頁碼","页"), doi: doiFrom(field("doi") || link),
          abstract: field("description","abstract","简介","簡介","摘要").slice(0, 16000),
          url: docUrl(link || location.href), pdf_url: pdf, has_pdf_btn: Boolean(pdf),
        });
      }
      const results = all(document, ".gs_r .gs_ri, #gs_res_ccl_mid > .gs_ri");
      if (results.length) {
        return resultList(results.map(item => {
          const row = item.closest(".gs_r") || item;
          const heading = item.querySelector(".gs_rt");
          const link = href(heading?.querySelector("a[href]"));
          const title = (get(heading, "a[href]") || text(heading))
            .replace(/^(?:\s*\[(?:引用|图书|書籍|引文|专利|citation|book|pdf|html|c|b)\]\s*)+/i, "");
          const byline = get(item, ".gs_a");
          const [authorText, publication = ""] = byline.split(/\s+[-–—]\s+/);
          const year = publication.match(/(?:^|[,，\s])((?:19|20)\d{2})\s*$/)?.[1] || "";
          const journal = year ? publication.slice(0, -4).replace(/[,，\s]+$/, "") : publication;
          const pdf = pdfLink(row, link);
          const cluster = href(item.querySelector('a[href*="cluster="]'));
          return entry({
            title, authors: tidyNames([authorText]), year, journal,
            snippet: get(item, ".gs_rs").slice(0, 2000),
            url: docUrl(link || cluster || pdf), doi: doiFrom(link), pdf_url: pdf,
            has_pdf_btn: Boolean(pdf), incomplete: /…|\.{3}|et al\./i.test(byline),
          });
        }));
      }
      const works = all(document, ".gsc_a_tr");
      if (works.length) {
        return resultList(works.map(row => {
          const link = row.querySelector(".gsc_a_at");
          const [names, journal] = all(row, ".gsc_a_t .gs_gray").map(text);
          return entry({
            title: text(link), authors: tidyNames([names]), journal: journal || "",
            year: extractYear(get(row, ".gsc_a_y")), url: docUrl(href(link)),
            incomplete: /…|\.{3}/.test(names || ""),
          });
        }), "作者主页");
      }
      return reject("请先搜索文献，或打开作者主页中的单篇文章。", true);
    }

    // The detail and search variants of the Chinese databases do not share a layout.
    const wanfang = platform === "wanfang";
    const pdfInfo = (scope, citation = "", detail = false) => {
      let pdf = resolveAbsUrl(citation);
      let hasButton = Boolean(pdf);
      const actions = all(scope, 'a,button,[role="button"],.download-pdf,.pdf-download,[data-pdf-url]');
      for (const a of actions) {
        if (detail && a.closest(".references,.reference,.recommend,.related,.related-list,.ref-list,.normal-list,.result-item,.search-item,aside,footer")) continue;
        const label = [text(a), a.getAttribute("title"), a.getAttribute("aria-label")].filter(Boolean).join(" ");
        const link = resolveAbsUrl(a.getAttribute("data-pdf-url")) || href(a) ||
          resolveAbsUrl(a.getAttribute("data-href") || a.getAttribute("data-url"));
        const explicit = /(?:PDF\s*(?:全文)?下载|下载\s*(?:全文)?PDF|^\[?PDF\]?$)/i.test(label) ||
          a.matches(".download-pdf,.pdf-download,[data-pdf-url],.btn-dlpdf,a[name=pdfDown]") ||
          (platform === "cnki" && a.matches("a.icon-download, a.icon-download-pdf") &&
           !/caj/i.test(label) && /\/download\//i.test(link));
        const file = /\.pdf(?:$|[?#])/i.test(link);
        if (!explicit && !file && !/^(?:全文下载|下载全文)$/.test(label)) continue;
        hasButton = true;
        if (!pdf && link && link !== location.href && (file || explicit) &&
            !/\/(?:login|register|verify|captcha|pay)(?:[/?#]|$)/i.test(link)) pdf = link;
      }
      return { pdf_url: pdf, has_pdf_btn: hasButton };
    };
    const titleClean = node => without(node, ".miner,.pre-view,.rt-op,.tag,.badge,.label,button,.cite-count,.title-id-hidden")
      .replace(/\s*(?:认领|被引量\s*[:：]\s*\d+|展开更多|收起)\s*$/g,"").trim();
    const namesFrom = node => {
      if (!node) return [];
      const pieces = all(node, "a, .multi-sep, .author-name, .info-line > span, :scope > span:not(.label)").filter(
        el => !el.querySelector("a, .multi-sep, .author-name, .info-line > span")
      );
      const authors = pieces.map(n => without(n, "sup, .tag, .number, .iconfont"));
      return tidyNames(authors.length ? authors : [without(node, ".label, .item, sup, em").replace(/^作者[:：]?/, "")]);
    };
    if (platform === "cnki") {
      const papers = [];
      for (const row of all(document, ".result-table-list tr, #gridTable tr, .result-table tr, .result-table-list > li")) {
        const name = row.querySelector("td.name a.fz14, .name a[href*='kcms'], a.fz14, .name a, .title a");
        if (!name || row.closest("thead,[hidden],[aria-hidden=true]")) continue;
        const title = titleClean(name);
        if (!title) continue;
        const source = first(row, [".source a", ".source", ".journal"]);
        const info = first(row, [".date", ".year", ".publish-date"]);
        const url = docUrl(href(name) || name.getAttribute("data-href") || name.getAttribute("data-url"));
        const pdf = pdfInfo(row);
        papers.push(entry({
          title, url, authors: namesFrom(row.querySelector(".author,.authors,.author-name")),
          journal:source, ...pubDetails(info), doi:doiFrom(get(row, ".doi") || url),
          snippet:first(row, [".abstract",".summary"]).replace(/^摘要\s*[:：]?/, "").slice(0, 2000),
          keywords:filterKeywords(all(row,".keywords a, .keyword a").map(text)), ...pdf,
          has_caj_only:!pdf.has_pdf_btn && Boolean(row.querySelector(".btn-dlcaj, a[title*='CAJ' i]")),
          preselected:Boolean(row.querySelector("input[type=checkbox]:checked:not(:disabled)")),
        }));
      }
      return papers.length ? resultList(papers) : reject("请等待检索结果加载完成，或打开文献详情页。", true);
    }
    const rows = all(document, wanfang
      ? ".result-list-container .normal-list, wf-article-list wf-article-item, .ivu-table-row, .result-list .perio-item, .result-item"
      : ".content-arrange > .item, .ml-ul li, .periodical-detail .el-table__row, .search-item, .list-item, .result-item, #articlelist dl, .j-d-articles li, .result-list dl, .article-list li");
    const detailSelector = wanfang ? ".detailTitleCN, .detailList, .detail-title h1" :
      ".article-title h1,.article-summary h1,.mainContainerDataList-item,.horizontalData-f";
    const detailPath = wanfang ? /\/(?:periodical|thesis|conference|patent|cstad|nstr|standard)\//i :
      /\/(?:doc\/(?:journal|degree|conference|patent|standard)|asset\/detail|qk)\/|\/qikan\/article\/detail/i;
    const isDetail = !!document.querySelector(detailSelector) || detailPath.test(location.pathname);
    if (!isDetail) {
      const rowSet = new Set(rows);
      for (const a of all(document, wanfang ? '.normal-list .title, a.title-link' :
        '.searchTitle a.title,.periodical-detail .cell > a[href*="/doc/"],a[href*="/Qikan/Article/Detail?" i]')) {
        const parent = a.closest("li,dl,tr,.search-item,.result-item,.normal-list,.search-card,.list-item,.content-arrange > .item") || a.parentElement;
        if (parent && !rows.some(r => r.contains(a))) rowSet.add(parent);
      }
      const records = [];
      const seen = new Set();
      for (const row of rowSet) {
        const titleNode = row.querySelector(wanfang ?
          ".title-link, .title a, a.title, .title, .article-title, .paper-title, h3 a" :
          '.title-name, .searchTitle a.title, a.title, dt a, h3 a, a[href*="/doc/"], a[href*="/Qikan/Article/Detail?" i]');
        const title = titleClean(titleNode);
        if (!title || seen.has(titleNode)) continue;
        seen.add(titleNode);
        const url = docUrl(href(titleNode) || href(titleNode.querySelector("a[href]")) ||
          href(titleNode.closest("a[href]")) || titleNode.getAttribute("data-href") || titleNode.getAttribute("data-url"));
        const issueRow = row.closest(".ml-ul");
        const journal = first(row, [".firstLine .hoverSource", ".periodicalName", ".journal-name", ".journal a", ".source a", ".periodical", ".from a"]) ||
          (issueRow ? get(document, ".p-info .collect-tag > span") : "");
        const info = first(row, [".firstLine > .f-c-d71", ".publishData", ".vol", ".year", ".publish-date", ".source", ".from"]) ||
          (issueRow ? get(document, ".change-y-p > span") : "");
        const details = pubDetails(info);
        if (issueRow) details.pages = get(row, ".author-name .no-wrap") || details.pages;
        // VIP also uses .author for affiliations. Never collect the institution links.
        const people = all(row, ".firstLine .authorTag .a-name");
        const authors = row.querySelector(".firstLine") && !wanfang
          ? tidyNames(people.map(el => without(el, "sup,.el-popover,.author-org")))
          : namesFrom(row.querySelector(".author-name .one-wrap, .authors, .author, .creator, .author-list, .authorName"));
        const snippet = first(row, [".abstract .abstr", ".abstract", ".summary", ".abstract-text"]).replace(/^摘要\s*[:：]?\s*/, "");
        records.push(entry({
          title, authors, ...details, journal: journal.replace(/[《》]/g,""),
          incomplete: /…|\.{3}/.test(text(row.querySelector(".authorTag,.authors,.author,.one-wrap"))),
          url, doi: doiFrom(get(row, ".doi, .doiStyle") || url), snippet,
          keywords: filterKeywords(all(row, ".keyword a,.keywords a,.subject a,.six-wrap .select_hover").map(text)),
          ...pdfInfo(row),
        }));
      }
      if (records.length) return resultList(records, document.querySelector(".ml-ul") ? "期刊目录" : "检索结果");
    }

    const labels = new Map();
    for (const label of all(document, wanfang ? ".detailList .list > .item, .detailList dt, .detail .label" :
      ".horizontalData-name, .Container-item-title, .article-detail .label, .article-summary dt, .detail .label")) {
      const key = text(label).replace(/[\s:：]/g, "");
      if (key && label.nextElementSibling && !labels.has(key)) labels.set(key, label.nextElementSibling);
    }
    const field = (...names) => names.map(n => labels.get(n)).find(Boolean);
    const ftext = (...names) => text(field(...names));
    const cite = key => firstMeta(["citation_" + key]);
    const heading = document.querySelector(wanfang ?
      ".detailTitleCN, .detail-title h1, h1.detail-title, .detail-content h1" :
      ".article-title h1, .article-summary h1, .doc-title, .mainContainer-title, .article-main h1");
    const title = titleClean(heading) || cite("title") || firstMeta(["DC.title"]) ||
      (isDetail ? first(document, ["h1", ".detailTitle .title", ".docTitle", ".doc-name"]) ||
        firstMeta(["og:title"]) || cleanText(document.title).split(/\s*[-_|｜]\s*(?:万方|维普|【维普|期刊论文|学位论文|会议论文)/)[0] : "");
    if (!title || /^(万方数据知识服务平台|维普网|安全验证|登录|注册|检索结果)/.test(title)) {
      return reject("未找到完整题录，请打开文献详情页，等正文加载后重试。", true);
    }
    const authorBlock = document.querySelector(wanfang ?
      ".author.detailTitle .itemUrl, .detailList .author .itemUrl, .creator.list .itemUrl, .detail-author, .detailList .author" :
      ".article-detail .author > span:not(.label), .article-summary .author, .doc-author, .authors") || field("作者", "著者", "研究生");
    let authors = namesFrom(authorBlock);
    if (!authors.length) authors = tidyNames(metaValues(["citation_author", "DC.creator"]));
    const pub = ftext("出处", "期刊", "刊名", "出版物", "来源");
    const info = first(document, wanfang ?
      [".publishData .item + *", ".publishData", ".thesisYear", ".meetingDate .itemUrl", ".publish-date"] :
      [".article-detail .journal .vol", ".journal .from .vol", ".publish-date"]) ||
      ftext("年，卷(期)", "年,卷(期)", "出版日期", "发表时间", "学位年度", "学位授予年度", "年份") || pub;
    const coords = pubDetails(info);
    const journalNode = wanfang ? document.querySelector(".periodicalName") ||
      document.querySelector(".mettingCorpus .itemUrl, .detailOrganization") :
      document.querySelector('.article-detail .journal .from > a,.article-summary a[href*="/asset/journal/"],.journal-name');
    const journal = text(journalNode) || cleanText(journalNode?.getAttribute("title")) ||
      pub.match(/《([^》]+)》/)?.[1] || firstMeta(["citation_journal_title","citation_dissertation_institution","citation_conference_title"]) ||
      ftext("学位授予单位", "授予单位", "会议名称", "来源期刊") || pub.replace(/\s*[,，]?\s*(?:19|20)\d{2}.*$/, "");
    const keywordBlock = field("关键词","关键字","主题词") || document.querySelector(".keyword, .keywords");
    const keyNodes = all(document, wanfang ? ".keyword .item + * a, .keyword .multi-sep, .keywords a" :
      ".article-detail .subject span a, .keywords a, .subject > span:not(.label)");
    const tokens = keyNodes.length ? keyNodes : all(keywordBlock, "a,.tag,.keyword-item");
    let keywords = filterKeywords((tokens.length ? tokens.map(text) : [text(keywordBlock)])
      .flatMap(s => splitList(s.replace(/^关键词\s*[:：]?\s*/, ""))));
    if (!keywords.length) keywords = extractMetaKeywords();
    const summaries = all(document, wanfang ? ".summary .item + *, .summary .itemUrl, .abstract .itemUrl, .abstract-text" :
      ".article-detail .abstract > span.abstract, .abstract-text, .abstract-content");
    const abstract = (summaries.map(text).sort((a,b) => b.length-a.length)[0] ||
      ftext("摘要","中文摘要","内容摘要") || cite("abstract") || firstMeta(["DC.description", "og:description"]))
      .replace(/^摘要\s*[:：]?\s*/, "").replace(/\s*(?:展开更多|展开|收起|更多)\s*$/, "").trim();
    const main = document.querySelector(wanfang ? ".periodicalContent,.detail-container,.paper-detail" :
      ".article-main,.article-summary,.doc-detail,.detail-main") || document;
    return entry({
      title, authors, journal: journal.replace(/[《》]/g, "").trim(),
      year: extractYear(firstMeta(["citation_publication_date","citation_date","DC.date"])) || coords.year,
      volume: cite("volume") || ftext("卷号") || coords.volume,
      issue: cite("issue") || ftext("期号") || coords.issue,
      pages: [cite("firstpage"),cite("lastpage")].filter(Boolean).join("-") ||
        pubDetails(ftext("页码", "页码范围", "页数") || get(document, ".pageNum .itemUrl")).pages || coords.pages,
      keywords, abstract, url: docUrl(location.href),
      doi: doiFrom(cite("doi") || ftext("DOI","doi") || get(main, ".doiStyle, .doi") || firstMeta(["DC.identifier"])),
      ...pdfInfo(main, cite("pdf_url"), true),
    });
  }

  const isCnkiVerifyPage =
    /(?:^|\.)verify\.cnki\.net$/i.test(location.hostname) ||
    (/(?:^|\.)cnki\.(?:net|com\.cn|cn)$/i.test(location.hostname) &&
      /\/(?:verify|captcha|slider)(?:\/|$|\?)/i.test(location.pathname));

  const isCnki =
    !isCnkiVerifyPage &&
    (/cnki\.net/i.test(location.hostname) ||
      /\/kcms2?\/(article\/abstract|detail)/i.test(location.pathname) ||
      Boolean(
        document.querySelector(
          ".wx-tit h1, .paperDetail .paperDetail_tt, #ChDivSummary, #pdfDown, .btn-dlpdf"
        )
      ));

  if (isCnki) {
    const journalPortal = document.querySelector(".paperDetail .paperDetail_tt");
    const rawTitle =
      cleanText(document.querySelector(".wx-tit h1")?.textContent) ||
      cleanText(journalPortal?.textContent) ||
      cleanText(document.querySelector("h1.title, .title")?.textContent) ||
      firstMeta(["citation_title", "og:title"]) ||
      cleanText(document.title).replace(/[-_]\s*中国知网.*$/i, "");

    const authorElements = journalPortal
      ? journalPortal.parentElement?.querySelector(".paperDetail_author")?.querySelectorAll("a") || []
      : document.querySelectorAll("#authorpart a, .author span a, .author a, #authorpart span");
    let authors = [];
    authorElements.forEach((el) => {
      if (el.matches?.("span") && (el.querySelector?.("a, span") || el.closest?.("a") ||
          /单位|基金|学院|大学|通讯作者|作者简介/.test(el.textContent))) return;
      const t = cleanText(el.textContent).replace(/[\d,，;；]+$/g, "").trim();
      if (t && t.length <= 24 && !/更多|展开|收起/.test(t)) {
        authors.push(t);
      }
    });
    if (!authors.length) {
      authors = metaValues(["citation_author"]);
    }
    authors = uniqueList(authors);

    const topTipParts = [];
    document.querySelectorAll(".top-tip a, .top-tip span").forEach((el) => {
      const t = cleanText(el.textContent);
      if (t) topTipParts.push(t);
    });
    const TOP_TIP_NON_JOURNAL_RE =
      /^(?:网络首发|优先出版|在线出版|知网首发|录用定稿|增强出版|数字优先|学术期刊|学位论文|博士论文|硕士论文|会议论文|报纸|年鉴|特色期刊|核心期刊|CSSCI|CSCD|北大核心|AMI|SCI|SSCI|EI|中文核心|来源|期刊|最新录用)$/i;
    const isNonJournalTopTip = (text) => {
      const s = cleanText(text).replace(/[·•|｜\[\]()（）【】]/g, "").trim();
      if (!s) return true;
      if (TOP_TIP_NON_JOURNAL_RE.test(s)) return true;
      if (/^(?:1\d{3}|20\d{2})(?:[\s\-/.年(（]\d{1,2})?/.test(s)) return true;
      return false;
    };
    const journalFromTopTip = topTipParts.find((t) => !isNonJournalTopTip(t)) || "";
    const journal =
      journalFromTopTip ||
      firstMeta(["citation_journal_title", "citation_dissertation_institution"]) ||
      (journalPortal ? cleanText(document.title) : "") ||
      "";
    const year =
      extractYear(topTipParts.join(" ")) ||
      extractYear(firstMeta(["citation_publication_date", "citation_date"])) ||
      extractYear(document.querySelector(".paperDetail_publish")?.textContent) ||
      "";

    let keywords = [];
    document.querySelectorAll(".keywords a, p.keywords a, .paperDetail_html.pd1 > .paperDetail_author > a").forEach((el) => {
      const t = cleanText(el.textContent).replace(/[;；,，]+$/g, "");
      if (t) keywords.push(t);
    });
    if (!keywords.length) {
      keywords = extractMetaKeywords(true);
    } else {
      keywords = filterKeywords(keywords);
    }

    const abstract =
      cleanText(document.querySelector("#ChDivSummary")?.textContent) ||
      cleanText(document.querySelector(".abstract-text")?.textContent) ||
      cleanText(document.querySelector(".paperDetail_html.pd1 > p")?.textContent) ||
      firstMeta(["citation_abstract", "description", "og:description"]);

    let doi = firstMeta(["citation_doi"]);
    if (!doi) {
      document.querySelectorAll(".rowtit").forEach((el) => {
        if (/DOI/i.test(el.textContent || "")) {
          const p = el.parentElement?.querySelector("p");
          if (p) doi = cleanText(p.textContent);
        }
      });
    }

    let pdfUrl = "";
    const pdfCandidates = [
      document.querySelector("#pdfDown"),
      document.querySelector('a[name="pdfDown"]'),
      document.querySelector(".btn-dlpdf a"),
      document.querySelector("a.btn-dlpdf"),
      document.querySelector(".btn-dlpdf"),
      ...Array.from(document.querySelectorAll(".operate-btn a, .down-btn a, a, button")).filter((el) =>
        /PDF\s*下载|下载\s*PDF/i.test(el.textContent || "")
      ),
    ].filter(Boolean);
    const hasPdfBtn = pdfCandidates.length > 0;
    for (const el of pdfCandidates) {
      const rawHref =
        el.getAttribute("href") ||
        el.getAttribute("data-href") ||
        el.getAttribute("data-url") ||
        "";
      const href = resolveAbsUrl(rawHref);
      if (href) {
        pdfUrl = href;
        break;
      }
    }
    if (!pdfUrl) {
      pdfUrl = resolveAbsUrl(firstMeta(["citation_pdf_url"]));
    }

    const hasCajBtn = Boolean(
      document.querySelector("#cajDown, .btn-dlcaj, a[name='cajDown']") ||
        Array.from(document.querySelectorAll(".operate-btn a, a")).some((el) =>
          /CAJ\s*下载/i.test(el.textContent || "")
        )
    );

    return {
      page_kind: "cnki_detail",
      page_label: "知网文献详情",
      title: rawTitle,
      authors,
      year,
      journal: journal.replace(/[，,;；.]+$/g, "").trim(),
      keywords,
      abstract,
      doi,
      url: location.href,
      pdf_url: pdfUrl,
      has_pdf_btn: hasPdfBtn || Boolean(pdfUrl),
      has_caj_only: !pdfUrl && !hasPdfBtn && hasCajBtn,
    };
  }

  const citTitle = firstMeta(["citation_title", "DC.title", "dc.title"]);
  if (citTitle) {
    const authors = uniqueList(metaValues(["citation_author", "DC.creator", "dc.creator"]));
    const year = extractYear(
      firstMeta(["citation_publication_date", "citation_date", "DC.date", "dc.date"])
    );
    const journal = firstMeta([
      "citation_journal_title",
      "citation_conference_title",
      "citation_arxiv_id",
      "DC.publisher",
    ]);
    const keywords = extractMetaKeywords(true);
    const abstract = firstMeta(["citation_abstract", "description", "og:description"]);
    const doi = firstMeta(["citation_doi", "DC.identifier"]);
    const pdfUrl = resolveAbsUrl(firstMeta(["citation_pdf_url"]));

    return {
      page_kind: "academic_meta",
      page_label: "学术元标签页",
      title: citTitle,
      authors,
      year,
      journal,
      keywords,
      abstract,
      doi,
      url: location.href,
      pdf_url: pdfUrl,
      has_pdf_btn: Boolean(pdfUrl),
      has_caj_only: false,
    };
  }

  const published = firstMeta(["article:published_time", "publication_date", "PubDate",
    "publishdate", "datePublished", "date"]) ||
    cleanText(document.querySelector('time[datetime]')?.getAttribute?.("datetime"));
  return {
    page_kind: "web_page",
    page_label: "普通网页",
    title: firstMeta(["og:title"]) || cleanText(document.title),
    authors: uniqueList(splitList(firstMeta(["author"]))),
    year: extractYear(published),
    published,
    journal: firstMeta(["source", "ContentSource", "og:site_name", "publisher", "application-name"]) || location.hostname,
    keywords: extractMetaKeywords(false),
    abstract: firstMeta(["description", "og:description"]),
    doi: "",
    url: location.href,
    pdf_url: "",
    has_pdf_btn: false,
    has_caj_only: false,
  };
})();
