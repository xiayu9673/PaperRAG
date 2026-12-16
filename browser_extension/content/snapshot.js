// Runs in the extension's isolated world only after an explicit snapshot click.
// Export a small presentation tree, never HTML, controls, scripts or arbitrary attributes.
async function captureWebPage(completeImages = false) {
  const fail = (error) => ({ error });
  if (!/^https?:$/.test(location.protocol) || document.contentType !== "text/html" ||
      !document.body || document.querySelector('input[type="password"]')) {
    return fail("此页不是可归档的公开正文页，或含登录表单。请打开文章正文后重试。");
  }
  const url = new URL(location.href);
  if (url.username || url.password) return fail("网址包含登录信息，请使用公开文章链接。");
  url.hash = "";
  for (const key of [...url.searchParams.keys()]) {
    if (/token|session|auth|cookie|passw|secret|signature|api.?key|^(sid|sign|code|ticket|key)$/i.test(key)) {
      url.searchParams.delete(key);
    }
  }
  // Let article widgets settle briefly. Never scroll or click the user's page.
  await new Promise(resolve => {
    let quiet;
    const stop = () => { observer.disconnect(); clearTimeout(quiet); clearTimeout(deadline); resolve(); };
    const observer = new MutationObserver(() => {
      clearTimeout(quiet);
      quiet = setTimeout(stop, 240);
    });
    const deadline = setTimeout(stop, 1400);
    observer.observe(document.body, { childList: true, characterData: true, subtree: true });
    quiet = setTimeout(stop, 240);
  });
  if (document.querySelector('input[type="password"]')) return fail("页面出现登录表单，未保存。请先打开公开的文章正文页。");
  const articles = document.querySelectorAll(
    'article, [itemprop="articleBody"], #js_content, #UCAP-CONTENT, .TRS_Editor, .article-content, .article-body'
  );
  const focus = (articles.length && [...articles].every(a => articles[0].contains(a)) ? articles[0] : null)
    || document.querySelector('main, [role="main"]') || document.body;
  const omit = 'script,style,template,noscript,form,input,select,textarea,button,option,output,' +
    'iframe,object,embed,canvas,svg,video,audio,dialog,link,meta,[hidden],[aria-hidden="true"],' +
    '[role="textbox"],[role="dialog"],[autocomplete],[data-private]';
  const keep = new Set(("article section main header footer aside nav div p h1 h2 h3 h4 h5 h6 " +
    "ul ol li dl dt dd figure figcaption picture table caption thead tbody tfoot tr th td " +
    "strong em b i u s mark small sub sup br hr span pre code blockquote time").split(" "));
  const props = [
    "color", "background-color", "font-size", "font-weight", "font-style", "line-height",
    "text-align", "text-indent", "letter-spacing", "white-space", "text-decoration-line",
    "padding-top", "padding-bottom", "padding-left", "padding-right",
    "margin-top", "margin-bottom", "margin-left", "margin-right", "border-bottom", "border-top",
    "display", "flex-direction", "justify-content", "align-items", "gap",
  ];
  let nodes = 0, textSize = 0, imageSize = 0, omittedImages = 0;
  const tooBig = "该页面内容过大，未保存。请打开单篇文章的独立页面。";
  const pending = [];
  const alreadySeen = new Map();
  function embed(image, width, height) {
    if (!width || !height || imageSize >= 3000000) return "";
    const canvas = document.createElement("canvas");
    const scale = Math.min(1, 1600 / Math.max(width, height));
    canvas.width = Math.max(1, Math.round(width * scale));
    canvas.height = Math.max(1, Math.round(height * scale));
    const ctx = canvas.getContext("2d");
    ctx.fillStyle = "white";
    ctx.fillRect(0, 0, canvas.width, canvas.height);
    ctx.drawImage(image, 0, 0, canvas.width, canvas.height);
    const data = canvas.toDataURL("image/jpeg", 0.84);
    return data.startsWith("data:image/jpeg;base64,") ? data : "";
  }
  function attach(node, data) {
    if (!data || imageSize + data.length > 3000000) return false;
    node.data = data;
    imageSize += data.length;
    return true;
  }
  function publicImage(raw) {
    if (!raw) return "";
    try {
      const u = new URL(raw, document.baseURI);
      if (u.username || u.password || (u.protocol !== "https:" && u.origin !== location.origin)) return "";
      if (!/^https?:$/.test(u.protocol) || u.port || /(?:^|\.)localhost\.?$|\.local\.?$|^\[|^\d+\.\d+\.\d+\.\d+$/.test(u.hostname)) return "";
      if ([...u.searchParams.keys()].some(k => /token|session|auth|cookie|passw|secret|signature|api.?key|^(sid|sign|code|ticket|key)$/i.test(k))) return "";
      u.hash = "";
      return u.href;
    } catch { return ""; }
  }
  async function loadImage(src, signal) {
    const res = await fetch(src, {
      mode: "cors", credentials: "omit", redirect: "error", referrerPolicy: "no-referrer",
      cache: "force-cache", signal,
    });
    const type = (res.headers.get("content-type") || "").split(";")[0].trim();
    if (!res.ok || !/^image\/(jpeg|png|webp|avif|gif)$/i.test(type) || !res.body) {
      await res.body?.cancel();
      return "";
    }
    const reader = res.body.getReader();
    const chunks = [];
    let size = 0;
    for (;;) {
      const {done, value} = await reader.read();
      if (done) break;
      size += value.byteLength;
      if (size > 4 * 1024 * 1024) { await reader.cancel(); return ""; }
      chunks.push(value);
    }
    const image = await createImageBitmap(new Blob(chunks, {type}));
    try { return embed(image, image.width, image.height); } finally { image.close(); }
  }
  async function completePending() {
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 6500);
    let index = 0;
    async function worker() {
      while (index < pending.length && !controller.signal.aborted && imageSize < 3000000) {
        const {node, src} = pending[index++];
        if (!alreadySeen.has(src)) {
          alreadySeen.set(src, loadImage(src, controller.signal).catch(() => ""));
        }
        if (attach(node, await alreadySeen.get(src))) omittedImages--;
      }
    }
    try { await Promise.all([worker(), worker(), worker()]); } finally { clearTimeout(timeout); }
  }
  function walk(el, depth, parentStyle) {
    if (++nodes > 14000 || depth > 60) throw new Error(tooBig);
    if (el.nodeType === Node.TEXT_NODE) {
      textSize += el.length;
      if (textSize > 500000) throw new Error(tooBig);
      return el.data;
    }
    if (el.nodeType !== Node.ELEMENT_NODE || el.matches(omit) || el.isContentEditable) return null;
    const style = getComputedStyle(el);
    if (style.display === "none" || style.visibility !== "visible" || style.opacity === "0" ||
        style.contentVisibility === "hidden" || style.webkitTextSecurity && style.webkitTextSecurity !== "none") {
      return null;
    }
    if (el.localName === "img") {
      const alt = (el.alt || "图片").slice(0, 200);
      const lazy = el.dataset.src || el.dataset.original || el.dataset.lazySrc || el.dataset.actualsrc;
      const tiny = el.naturalWidth === 1 || el.naturalHeight === 1;
      if (tiny && !lazy) return null;
      const width = el.clientWidth > 2 ? el.clientWidth : (!tiny && el.naturalWidth) || 800;
      const node = {tag: "img", alt, width: Math.min(1600, width)};
      if (!tiny && el.complete && el.naturalWidth) {
        try {
          if (attach(node, embed(el, el.naturalWidth, el.naturalHeight))) return node;
        } catch { /* Tainted canvas. An optional CORS request may recover the image. */ }
      }
      if (completeImages && pending.length < 18 && imageSize < 3000000) {
        const src = publicImage(lazy || el.currentSrc || el.src);
        if (src) pending.push({node, src});
      }
      omittedImages++;
      return node;
    }
    const tag = keep.has(el.localName) ? el.localName : style.display === "inline" ? "span" : "div";
    const children = [];
    for (const child of el.childNodes) {
      const node = walk(child, depth + 1, style);
      if (node) children.push(node);
    }
    if (!children.length && !["br", "hr"].includes(tag)) return null;
    const css = {};
    for (const prop of props) {
      const value = style.getPropertyValue(prop);
      if (value.length > 68 || /^(0px|normal|none|rgba\(0, 0, 0, 0\))$|^0px none /.test(value)) continue;
      if (parentStyle && /^(font-|color|line-height|text-|white-space|letter-spacing)/.test(prop) &&
          value === parentStyle.getPropertyValue(prop)) continue;
      css[prop] = value;
    }
    const node = { tag, css, children };
    if (el === focus) node.focus = true;
    if (tag === "th" || tag === "td") {
      node.colspan = el.colSpan;
      node.rowspan = el.rowSpan;
    }
    return node;
  }
  try {
    const tree = walk(document.body, 0, null);
    if (!tree || textSize < 20) return fail("没有读到足够的正文，未保存快照。请等待正文加载完成，或打开单篇文章后重试。");
    if (pending.length) await completePending();
    const snapshot = { tree, url: url.href, omittedImages };
    if (new Blob([JSON.stringify(snapshot)]).size > 7500000) return fail(tooBig);
    return snapshot;
  } catch (e) {
    return fail(e.message === tooBig ? tooBig : "网页读取失败，请在正文加载完成后重试。");
  }
}
