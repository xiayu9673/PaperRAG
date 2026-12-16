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
    const m = String(raw || "").match(/\b(1\d{3}|20\d{2})\b/);
    return m ? m[1] : "";
  };

  const splitList = (raw) =>
    String(raw || "")
      .split(/[;；、,]+/)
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
    if (!raw || raw.startsWith("javascript:") || raw === "#") return "";
    try {
      return new URL(raw, location.href).href;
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
    /\.pdf(?:$|[?#])/i.test(location.href) ||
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
      ? journalPortal.parentElement.querySelector(".paperDetail_author")?.querySelectorAll("a") || []
      : document.querySelectorAll("#authorpart a, .author span a, .author a, #authorpart span");
    let authors = [];
    authorElements.forEach((el) => {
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
