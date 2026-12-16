// Runs in the extension's isolated world only after an explicit snapshot click.
// Export a small presentation tree, never HTML, controls, scripts or arbitrary attributes.
(() => {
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
  const focus = document.querySelector(
    'article, [itemprop="articleBody"], #js_content, #UCAP-CONTENT, .TRS_Editor, .article-content, .article-body'
  ) || document.querySelector('main, [role="main"]') || document.body;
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
      if (el.naturalWidth === 1 || el.naturalHeight === 1) return null;
      // Drawing already-loaded pixels avoids another request and strips EXIF and original URLs.
      if (el.complete && el.naturalWidth && imageSize < 3000000) {
        try {
          const canvas = document.createElement("canvas");
          const scale = Math.min(1, 1600 / Math.max(el.naturalWidth, el.naturalHeight));
          canvas.width = Math.max(1, Math.round(el.naturalWidth * scale));
          canvas.height = Math.max(1, Math.round(el.naturalHeight * scale));
          const ctx = canvas.getContext("2d");
          ctx.fillStyle = "white";
          ctx.fillRect(0, 0, canvas.width, canvas.height);
          ctx.drawImage(el, 0, 0, canvas.width, canvas.height);
          const data = canvas.toDataURL("image/jpeg", 0.84);
          if (data.startsWith("data:image/jpeg;base64,") && imageSize + data.length <= 3000000) {
            imageSize += data.length;
            return { tag: "img", alt, data, width: Math.min(1600, el.clientWidth || canvas.width) };
          }
        } catch { /* Unavailable or cross-origin pixels stay offline as placeholders. */ }
      }
      omittedImages++;
      return { tag: "img", alt };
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
    if (!tree || textSize < 20) return fail("没有可检索的正文，未保存快照。");
    const snapshot = { tree, url: url.href, omittedImages };
    if (new Blob([JSON.stringify(snapshot)]).size > 7500000) return fail(tooBig);
    return snapshot;
  } catch (e) {
    return fail(e.message === tooBig ? tooBig : "网页读取失败，请在正文加载完成后重试。");
  }
})();
