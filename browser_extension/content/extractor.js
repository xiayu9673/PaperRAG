(() => {
  const cleanText = (s) => String(s || "").replace(/\s+/g, " ").trim();

  const metaValues = (names) => {
    const out = [];
    for (const name of names) {
      document.querySelectorAll(`meta[name="${name}"], meta[property="${name}"]`).forEach((el) => {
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
      has_caj_only: false,
    };
  }

  const isCnki =
    /cnki\.net/i.test(location.hostname) ||
    /\/kcms2?\/(article\/abstract|detail)/i.test(location.pathname) ||
    Boolean(document.querySelector(".wx-tit h1, .paperDetail .paperDetail_tt, #ChDivSummary, #pdfDown, .btn-dlpdf"));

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
    const journal =
      topTipParts[0] ||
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
      keywords = splitList(firstMeta(["citation_keywords", "keywords"]));
    }
    keywords = uniqueList(keywords);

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
      ...Array.from(document.querySelectorAll(".operate-btn a, .down-btn a, a")).filter((el) =>
        /PDF\s*下载|下载\s*PDF/i.test(el.textContent || "")
      ),
    ];
    for (const el of pdfCandidates) {
      if (!el) continue;
      const href = resolveAbsUrl(el.getAttribute("href") || "");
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
      has_caj_only: !pdfUrl && hasCajBtn,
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
    const keywords = uniqueList(splitList(firstMeta(["citation_keywords", "keywords"])));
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
      has_caj_only: false,
    };
  }

  return {
    page_kind: "web_page",
    page_label: "普通网页",
    title: firstMeta(["og:title"]) || cleanText(document.title),
    authors: uniqueList(splitList(firstMeta(["author"]))),
    year: extractYear(firstMeta(["article:published_time", "date"])),
    journal: location.hostname,
    keywords: uniqueList(splitList(firstMeta(["keywords"]))),
    abstract: firstMeta(["description", "og:description"]),
    doi: "",
    url: location.href,
    pdf_url: "",
    has_caj_only: false,
  };
})();
