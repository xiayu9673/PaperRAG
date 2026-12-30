/* Unified offline Zotero-style PDF & fullscreen text reader for Paper RAG Studio. */
(() => {
  "use strict";

  const PDFJS_URL = "/assets/vendor/pdfjs/pdf.min.mjs";
  const PDFJS_WORKER_URL = "/assets/vendor/pdfjs/pdf.worker.min.mjs";
  const CMAPS_URL = "/assets/vendor/pdfjs/cmaps/";
  const STANDARD_FONTS_URL = "/assets/vendor/pdfjs/standard_fonts/";

  const ZOOM_STEPS = [0.5, 0.65, 0.75, 0.9, 1.0, 1.15, 1.25, 1.5, 1.75, 2.0, 2.5, 3.0];
  const EVICT_DISTANCE = 12;
  const TEXT_SIZES = [13, 14, 15, 16, 18, 20];
  let savedTextSizeIdx = 2; // 15px default in fullscreen text reading

  const ICONS = {
    back: '<svg width="14" height="14" viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="11.5 5 6.5 10 11.5 15"/><line x1="7" y1="10" x2="15.5" y2="10"/></svg>',
    outline: '<svg width="15" height="15" viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="3" y="4" width="14" height="12" rx="2"/><line x1="7.5" y1="4" x2="7.5" y2="16"/></svg>',
    inspector: '<svg width="15" height="15" viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="3" y="4" width="14" height="12" rx="2"/><line x1="12.5" y1="4" x2="12.5" y2="16"/></svg>',
    zoomOut: '<svg width="15" height="15" viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" aria-hidden="true"><circle cx="9" cy="9" r="5.5"/><line x1="6.5" y1="9" x2="11.5" y2="9"/><line x1="13.2" y1="13.2" x2="16.8" y2="16.8"/></svg>',
    zoomIn: '<svg width="15" height="15" viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" aria-hidden="true"><circle cx="9" cy="9" r="5.5"/><line x1="6.5" y1="9" x2="11.5" y2="9"/><line x1="9" y1="6.5" x2="9" y2="11.5"/><line x1="13.2" y1="13.2" x2="16.8" y2="16.8"/></svg>',
    prev: '<svg width="14" height="14" viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="12.5 5.5 7.5 10 12.5 14.5"/></svg>',
    next: '<svg width="14" height="14" viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="7.5 5.5 12.5 10 7.5 14.5"/></svg>',
    search: '<svg width="15" height="15" viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" aria-hidden="true"><circle cx="9" cy="9" r="5.5"/><line x1="13.2" y1="13.2" x2="16.8" y2="16.8"/></svg>',
    expand: '<svg width="13" height="13" viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="12 3 17 3 17 8"/><polyline points="8 17 3 17 3 12"/><line x1="17" y1="3" x2="11.5" y2="8.5"/><line x1="3" y1="17" x2="8.5" y2="11.5"/></svg>',
  };

  let pdfjsPromise = null;
  function loadPdfJs() {
    if (!pdfjsPromise) {
      pdfjsPromise = import(PDFJS_URL).then((mod) => {
        if (mod?.GlobalWorkerOptions && !mod.GlobalWorkerOptions.workerSrc) {
          mod.GlobalWorkerOptions.workerSrc = PDFJS_WORKER_URL;
        }
        return mod;
      }).catch((err) => {
        pdfjsPromise = null;
        throw err;
      });
    }
    return pdfjsPromise;
  }

  function escapeHtml(text) {
    return String(text ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  let active = null;

  function attachOverlayScrollbar(scrollEl, hostEl) {
    if (!scrollEl || !hostEl || typeof document === "undefined") {
      return { sync() {}, destroy() {} };
    }
    const track = document.createElement("div");
    track.className = "pr-vscroll is-empty";
    track.setAttribute("aria-hidden", "true");
    const thumb = document.createElement("div");
    thumb.className = "pr-vscroll-thumb";
    track.appendChild(thumb);
    hostEl.appendChild(track);

    let hideTimer = null;
    let hovering = false;
    let dragging = false;
    let dragStartY = 0;
    let dragStartScrollTop = 0;
    let dragMaxTravel = 1;
    let dragMaxScroll = 1;
    let destroyed = false;

    const scheduleHide = () => {
      if (hideTimer) clearTimeout(hideTimer);
      if (hovering || dragging) return;
      hideTimer = setTimeout(() => {
        hideTimer = null;
        if (!hovering && !dragging && !destroyed) {
          track.classList.remove("is-visible");
        }
      }, 1000);
    };

    const show = (autoHide = true) => {
      if (destroyed || track.classList.contains("is-empty")) return;
      track.classList.add("is-visible");
      if (autoHide) scheduleHide();
      else if (hideTimer) {
        clearTimeout(hideTimer);
        hideTimer = null;
      }
    };

    const sync = (reveal = false) => {
      if (destroyed) return;
      const clientH = scrollEl.clientHeight || 0;
      const scrollH = scrollEl.scrollHeight || 0;
      const trackH = track.clientHeight || Math.max(0, clientH - 8);
      if (clientH <= 0 || scrollH <= clientH + 2 || trackH <= 0) {
        track.classList.add("is-empty");
        track.classList.remove("is-visible");
        return;
      }
      track.classList.remove("is-empty");
      const maxScroll = Math.max(1, scrollH - clientH);
      const thumbH = Math.max(32, Math.min(trackH, Math.round((clientH / scrollH) * trackH)));
      const maxTravel = Math.max(0, trackH - thumbH);
      const ratio = Math.max(0, Math.min(1, (scrollEl.scrollTop || 0) / maxScroll));
      const top = Math.round(ratio * maxTravel);
      thumb.style.height = `${thumbH}px`;
      thumb.style.transform = `translateY(${top}px)`;
      if (reveal) show(true);
    };

    const onScroll = () => sync(true);
    const onEnter = () => {
      hovering = true;
      sync(false);
      show(false);
    };
    const onLeave = () => {
      hovering = false;
      scheduleHide();
    };
    const onThumbDown = (e) => {
      if (e.button !== 0) return;
      e.preventDefault();
      e.stopPropagation();
      sync(false);
      const clientH = scrollEl.clientHeight || 0;
      const scrollH = scrollEl.scrollHeight || 0;
      const trackH = track.clientHeight || Math.max(0, clientH - 8);
      const thumbH = Math.max(32, Math.min(trackH, Math.round((clientH / Math.max(1, scrollH)) * trackH)));
      dragMaxTravel = Math.max(1, trackH - thumbH);
      dragMaxScroll = Math.max(1, scrollH - clientH);
      dragStartY = e.clientY;
      dragStartScrollTop = scrollEl.scrollTop || 0;
      dragging = true;
      track.classList.add("is-dragging", "is-visible");
      thumb.setPointerCapture?.(e.pointerId);
    };
    const onThumbMove = (e) => {
      if (!dragging) return;
      const dy = e.clientY - dragStartY;
      const next = Math.max(0, Math.min(dragMaxScroll, dragStartScrollTop + (dy / dragMaxTravel) * dragMaxScroll));
      scrollEl.scrollTop = next;
    };
    const onThumbUp = (e) => {
      if (!dragging) return;
      dragging = false;
      track.classList.remove("is-dragging");
      thumb.releasePointerCapture?.(e.pointerId);
      scheduleHide();
    };
    const onTrackDown = (e) => {
      if (e.target === thumb || e.button !== 0) return;
      e.preventDefault();
      const rect = track.getBoundingClientRect();
      if (!rect.height) return;
      const ratio = Math.max(0, Math.min(1, (e.clientY - rect.top) / rect.height));
      const maxScroll = Math.max(0, (scrollEl.scrollHeight || 0) - (scrollEl.clientHeight || 0));
      scrollEl.scrollTo?.({ top: Math.round(ratio * maxScroll), behavior: "smooth" });
      show(true);
    };

    scrollEl.addEventListener("scroll", onScroll, { passive: true });
    track.addEventListener("mouseenter", onEnter);
    track.addEventListener("mouseleave", onLeave);
    track.addEventListener("pointerdown", onTrackDown);
    thumb.addEventListener("pointerdown", onThumbDown);
    thumb.addEventListener("pointermove", onThumbMove);
    thumb.addEventListener("pointerup", onThumbUp);
    thumb.addEventListener("pointercancel", onThumbUp);

    let ro = null;
    if (typeof ResizeObserver === "function") {
      ro = new ResizeObserver(() => sync(false));
      ro.observe(scrollEl);
      if (scrollEl.firstElementChild) ro.observe(scrollEl.firstElementChild);
    }
    sync(false);
    if (typeof requestAnimationFrame === "function") {
      requestAnimationFrame(() => sync(false));
    }

    return {
      sync,
      destroy() {
        destroyed = true;
        if (hideTimer) clearTimeout(hideTimer);
        scrollEl.removeEventListener("scroll", onScroll);
        track.removeEventListener("mouseenter", onEnter);
        track.removeEventListener("mouseleave", onLeave);
        track.removeEventListener("pointerdown", onTrackDown);
        thumb.removeEventListener("pointerdown", onThumbDown);
        thumb.removeEventListener("pointermove", onThumbMove);
        thumb.removeEventListener("pointerup", onThumbUp);
        thumb.removeEventListener("pointercancel", onThumbUp);
        try { ro?.disconnect(); } catch (_) {}
        track.remove();
      },
    };
  }

  function destroyActive() {
    if (!active) return;
    const prev = active;
    active = null;
    prev.destroyed = true;
    prev.vscroll?.destroy?.();
    if (prev.scrollTimer) clearTimeout(prev.scrollTimer);
    if (prev.resizeTimer) clearTimeout(prev.resizeTimer);
    if (prev.findTimer) clearTimeout(prev.findTimer);
    if (prev.io) {
      try { prev.io.disconnect(); } catch (_) {}
    }
    if (prev.ro) {
      try { prev.ro.disconnect(); } catch (_) {}
    }
    if (prev.renderTasks) {
      for (const task of prev.renderTasks.values()) {
        try { task.cancel(); } catch (_) {}
      }
      prev.renderTasks.clear();
    }
    // PDFDocumentProxy.destroy delegates to the same loading task. Close once,
    // after invalidating this view, and observe asynchronous teardown failures.
    const resource = prev.loadingTask || prev.pdfDoc;
    if (resource) {
      const release = async () => {
        // PDF.js can still be constructing its worker transport. Terminating
        // between its Ready and GetDoc messages rejects inside the worker.
        // Detach the view immediately, then release once loading settles.
        if (prev.loadingTask && !prev.pdfDoc) {
          let cutoff;
          try {
            await Promise.race([
              prev.loadingTask.promise,
              new Promise(resolve => { cutoff = setTimeout(resolve, 10000); }),
            ]);
          } catch (_) {
            // A failed load is already handled by the original viewer.
          } finally {
            clearTimeout(cutoff);
          }
        }
        await resource.destroy();
      };
      release().catch(err => console.warn("关闭上一个 PDF 时未完成资源回收", err?.name));
    }
  }

  function syncFrameSrc(ctx) {
    if (!ctx?.stageEl || !ctx.baseUrl) return;
    const page = Math.max(1, ctx.currentPage || 1);
    const full = `${ctx.baseUrl}#page=${page}`;
    ctx.stageEl.setAttribute("src", full);
    ctx.stageEl.dataset.page = String(page);
    if (ctx.fallbackFrame) {
      ctx.fallbackFrame.src = full;
    }
  }

  function updatePageUi(ctx, source = "user") {
    if (!ctx || ctx.destroyed) return;
    const total = ctx.totalPages || 0;
    const page = Math.max(1, Math.min(total || 1, ctx.currentPage || 1));
    const label = ctx.pageLabels?.[page] || String(page);
    if (ctx.pageInput && document.activeElement !== ctx.pageInput) {
      ctx.pageInput.value = total ? label : "";
    }
    if (ctx.pageMeta) {
      if (!total) {
        ctx.pageMeta.textContent = "/ —";
      } else if (label !== String(page)) {
        ctx.pageMeta.textContent = `${page} / ${total}`;
      } else {
        ctx.pageMeta.textContent = `/ ${total}`;
      }
    }
    if (ctx.prevBtn) ctx.prevBtn.disabled = !total || page <= 1;
    if (ctx.nextBtn) ctx.nextBtn.disabled = !total || page >= total;
    if (ctx.outlineItems?.length) {
      let best = ctx.anchor?.page === page ? ctx.anchor : ctx.outlineItems.find((item) => item.page === page);
      if (!best) {
        for (const item of ctx.outlineItems) {
          if (item.page < page) best = item;
        }
      }
      ctx.outlineItems.forEach((item) => {
        item.el.classList.toggle("active", item === best);
      });
    }
    ctx.opts.onPageChange?.(page, total, label, {
      ready: Boolean(ctx.initialReady && ctx.pdfDoc && total > 0),
      source,
    });
    syncFrameSrc(ctx);
  }

  function computeEffectiveScale(ctx, pageDims) {
    if (!ctx.stageEl) return 1;
    const availW = Math.max(260, ctx.stageEl.clientWidth - 44);
    const availH = Math.max(260, ctx.stageEl.clientHeight - 36);
    const baseW = pageDims?.width || ctx.defaultDims.width || 595;
    const baseH = pageDims?.height || ctx.defaultDims.height || 842;
    if (ctx.zoomMode === "fit-width") {
      return Math.max(0.4, Math.min(1.5, availW / baseW));
    }
    if (ctx.zoomMode === "fit-page") {
      return Math.max(0.4, Math.min(3.0, Math.min(availW / baseW, availH / baseH)));
    }
    return Math.max(0.4, Math.min(3.0, Number(ctx.zoomScale) || 1));
  }

  function syncZoomSelect(ctx) {
    if (!ctx.zoomSelect) return;
    if (ctx.zoomMode === "fit-width" || ctx.zoomMode === "fit-page") {
      ctx.zoomSelect.value = ctx.zoomMode;
      const custom = ctx.zoomSelect.querySelector('option[data-custom="1"]');
      if (custom) custom.remove();
      return;
    }
    const pct = Math.round((ctx.zoomScale || 1) * 100);
    const val = String(pct);
    let opt = ctx.zoomSelect.querySelector(`option[value="${val}"]`);
    const existingCustom = ctx.zoomSelect.querySelector('option[data-custom="1"]');
    if (!opt) {
      opt = existingCustom || document.createElement("option");
      opt.dataset.custom = "1";
      opt.value = val;
      opt.textContent = `${pct}%`;
      if (!opt.parentNode) ctx.zoomSelect.appendChild(opt);
    } else if (existingCustom && existingCustom !== opt) {
      existingCustom.remove();
    }
    ctx.zoomSelect.value = val;
  }

  function stepZoom(ctx, dir) {
    if (!ctx || ctx.destroyed || !ctx.pdfDoc) return;
    const cur = computeEffectiveScale(ctx, ctx.pageDims.get(ctx.currentPage));
    let target;
    if (dir > 0) {
      target = ZOOM_STEPS.find((s) => s > cur + 0.03) || ZOOM_STEPS[ZOOM_STEPS.length - 1];
    } else {
      const lower = ZOOM_STEPS.filter((s) => s < cur - 0.03);
      target = lower.length ? lower[lower.length - 1] : ZOOM_STEPS[0];
    }
    ctx.userPickedZoom = true;
    ctx.zoomMode = "custom";
    ctx.zoomScale = target;
    syncZoomSelect(ctx);
    rerenderAllSlots(ctx, true);
  }

  function sizeSlot(ctx, pageNum) {
    const slot = ctx.slots.get(pageNum);
    if (!slot) return null;
    const dims = ctx.pageDims.get(pageNum) || ctx.defaultDims;
    const scale = computeEffectiveScale(ctx, dims);
    const w = Math.max(120, Math.round(dims.width * scale));
    const h = Math.max(120, Math.round(dims.height * scale));
    slot.style.width = `${w}px`;
    slot.style.height = `${h}px`;
    slot.style.setProperty("--scale-factor", String(scale));
    return { scale, width: w, height: h };
  }

  function applyFindHighlightsOnPage(ctx, pageNum) {
    const slot = ctx.slots.get(pageNum);
    if (!slot) return;
    const textLayer = slot.querySelector(".pr-text-layer");
    if (!textLayer) return;
    // Remove previous marks by restoring cached raw text on modified spans
    textLayer.querySelectorAll("span[data-raw-text]").forEach((sp) => {
      sp.textContent = sp.dataset.rawText;
      delete sp.dataset.rawText;
    });
    const query = ctx.findQuery;
    if (!query) return;
    const qLower = query.toLowerCase();
    const activeHit = ctx.findMatches[ctx.findIndex];
    let hitOrdinalOnPage = 0;
    const spans = textLayer.querySelectorAll("span");
    for (const sp of spans) {
      const txt = sp.textContent || "";
      if (!txt) continue;
      const lower = txt.toLowerCase();
      if (!lower.includes(qLower)) continue;
      sp.dataset.rawText = txt;
      const frag = document.createDocumentFragment();
      let cursor = 0;
      let pos = lower.indexOf(qLower, cursor);
      while (pos !== -1) {
        if (pos > cursor) {
          frag.appendChild(document.createTextNode(txt.slice(cursor, pos)));
        }
        const mark = document.createElement("mark");
        mark.className = "pr-find-hit";
        if (activeHit && activeHit.page === pageNum && activeHit.ordinal === hitOrdinalOnPage) {
          mark.classList.add("current");
        }
        mark.textContent = txt.slice(pos, pos + query.length);
        frag.appendChild(mark);
        hitOrdinalOnPage += 1;
        cursor = pos + query.length;
        pos = lower.indexOf(qLower, cursor);
      }
      if (cursor < txt.length) {
        frag.appendChild(document.createTextNode(txt.slice(cursor)));
      }
      sp.textContent = "";
      sp.appendChild(frag);
    }
  }

  function evictDistantPages(ctx) {
    if (!ctx.pdfDoc || ctx.totalPages <= EVICT_DISTANCE * 2 + 4) return;
    for (const [pageNum, slot] of ctx.slots.entries()) {
      if (Math.abs(pageNum - ctx.currentPage) <= EVICT_DISTANCE) continue;
      if (slot.dataset.rendered !== "1") continue;
      const task = ctx.renderTasks.get(pageNum);
      if (task) {
        try { task.cancel(); } catch (_) {}
        ctx.renderTasks.delete(pageNum);
      }
      const canvas = slot.querySelector("canvas");
      if (canvas) {
        canvas.width = 0;
        canvas.height = 0;
        canvas.remove();
      }
      const tl = slot.querySelector(".pr-text-layer");
      if (tl) tl.replaceChildren();
      slot.dataset.rendered = "0";
      slot.dataset.renderedScale = "";
    }
  }

  async function renderPage(ctx, pageNum) {
    if (!ctx || ctx.destroyed || !ctx.pdfDoc) return;
    const slot = ctx.slots.get(pageNum);
    if (!slot) return;
    const prevTask = ctx.renderTasks.get(pageNum);
    if (prevTask) {
      try { prevTask.cancel(); } catch (_) {}
      ctx.renderTasks.delete(pageNum);
    }

    let page;
    try {
      page = await ctx.pdfDoc.getPage(pageNum);
    } catch (_) {
      return;
    }
    if (ctx.destroyed) return;

    const baseVp = page.getViewport({ scale: 1 });
    ctx.pageDims.set(pageNum, { width: baseVp.width, height: baseVp.height });
    const sized = sizeSlot(ctx, pageNum);
    if (!sized) return;

    const scaleKey = sized.scale.toFixed(4);
    if (slot.dataset.rendered === "1" && slot.dataset.renderedScale === scaleKey) {
      return;
    }

    const viewport = page.getViewport({ scale: sized.scale });
    const dpr = Math.min(window.devicePixelRatio || 1, 2);

    let canvas = slot.querySelector("canvas.pr-page-canvas");
    if (!canvas) {
      canvas = document.createElement("canvas");
      canvas.className = "pr-page-canvas";
      slot.prepend(canvas);
    }
    canvas.width = Math.max(1, Math.floor(viewport.width * dpr));
    canvas.height = Math.max(1, Math.floor(viewport.height * dpr));
    canvas.style.width = `${Math.floor(viewport.width)}px`;
    canvas.style.height = `${Math.floor(viewport.height)}px`;

    const ctx2d = canvas.getContext("2d", { alpha: false });
    if (!ctx2d) return;

    const renderTask = page.render({
      canvasContext: ctx2d,
      viewport,
      transform: dpr !== 1 ? [dpr, 0, 0, dpr, 0, 0] : null,
    });
    ctx.renderTasks.set(pageNum, renderTask);

    try {
      await renderTask.promise;
    } catch (err) {
      if (err?.name === "RenderingCancelledException") return;
      return;
    } finally {
      if (ctx.renderTasks.get(pageNum) === renderTask) {
        ctx.renderTasks.delete(pageNum);
      }
    }
    if (ctx.destroyed) return;

    slot.dataset.rendered = "1";
    slot.dataset.renderedScale = scaleKey;
    slot.classList.remove("is-loading");

    // Render selectable TextLayer aligned to the exact viewport
    const textLayerDiv = slot.querySelector(".pr-text-layer");
    if (textLayerDiv && ctx.pdfjsLib?.TextLayer) {
      textLayerDiv.replaceChildren();
      try {
        const textContent = ctx.textCache.get(pageNum) || await page.getTextContent();
        if (ctx.destroyed) return;
        ctx.textCache.set(pageNum, textContent);
        if (ctx.pdfjsLib.setLayerDimensions) {
          ctx.pdfjsLib.setLayerDimensions(textLayerDiv, viewport);
        }
        const tl = new ctx.pdfjsLib.TextLayer({
          textContentSource: textContent,
          container: textLayerDiv,
          viewport,
        });
        await tl.render();
        if (!ctx.destroyed && ctx.findQuery) {
          applyFindHighlightsOnPage(ctx, pageNum);
        }
      } catch (_) {
        // Keep canvas visible even if text layer fails on unusual fonts
      }
    }
    evictDistantPages(ctx);
  }

  function renderVisibleRange(ctx) {
    if (!ctx || ctx.destroyed || !ctx.pdfDoc) return;
    const start = Math.max(1, ctx.currentPage - 2);
    const end = Math.min(ctx.totalPages, ctx.currentPage + 2);
    for (let p = start; p <= end; p++) {
      renderPage(ctx, p);
    }
  }

  function rerenderAllSlots(ctx, keepPage) {
    if (!ctx || ctx.destroyed || !ctx.pdfDoc) return;
    const anchorPage = keepPage ? ctx.currentPage : 1;
    for (const [pageNum, slot] of ctx.slots.entries()) {
      const task = ctx.renderTasks.get(pageNum);
      if (task) {
        try { task.cancel(); } catch (_) {}
        ctx.renderTasks.delete(pageNum);
      }
      slot.dataset.rendered = "0";
      slot.dataset.renderedScale = "";
      sizeSlot(ctx, pageNum);
    }
    if (keepPage) {
      scrollToPage(ctx, anchorPage, { behavior: "auto", source: "relayout", anchor: ctx.anchor });
    }
    renderVisibleRange(ctx);
  }

  function scrollToPage(ctx, pageNum, { behavior = "auto", source = "user", anchor = null } = {}) {
    if (!ctx || ctx.destroyed) return;
    const total = ctx.totalPages || 0;
    if (!total) {
      ctx.pendingPage = pageNum;
      ctx.currentPage = Math.max(1, Number(pageNum) || 1);
      syncFrameSrc(ctx);
      return;
    }
    const target = Math.max(1, Math.min(total, Number(pageNum) || 1));
    ctx.currentPage = target;
    ctx.anchor = anchor?.page === target ? anchor : null;
    updatePageUi(ctx, source);
    const slot = ctx.slots.get(target);
    if (slot && ctx.stageEl) {
      ctx.programmaticScrollUntil = Date.now() + 350;
      const top = Math.max(0, slot.offsetTop + (ctx.anchor?.top || 0) * slot.offsetHeight - 16);
      if (typeof ctx.stageEl.scrollTo === "function") {
        ctx.stageEl.scrollTo({ top, behavior });
      } else {
        ctx.stageEl.scrollTop = top;
      }
    }
    renderVisibleRange(ctx);
  }

  function detectCurrentPageFromScroll(ctx) {
    if (!ctx || ctx.destroyed || !ctx.stageEl || !ctx.totalPages) return;
    if (Date.now() < (ctx.programmaticScrollUntil || 0)) return;
    ctx.anchor = null;
    const pivot = ctx.stageEl.scrollTop + Math.min(180, ctx.stageEl.clientHeight * 0.28);
    let bestPage = ctx.currentPage;
    let bestDist = Infinity;
    for (const [pageNum, slot] of ctx.slots.entries()) {
      const top = slot.offsetTop;
      const bottom = top + slot.offsetHeight;
      if (pivot >= top && pivot <= bottom) {
        bestPage = pageNum;
        break;
      }
      const dist = Math.abs(top - pivot);
      if (dist < bestDist) {
        bestDist = dist;
        bestPage = pageNum;
      }
    }
    if (bestPage !== ctx.currentPage) {
      ctx.currentPage = bestPage;
      updatePageUi(ctx, "user");
      renderVisibleRange(ctx);
    }
  }

  function parsePageJump(ctx, raw) {
    const val = String(raw || "").trim();
    if (!val || !ctx.totalPages) return null;
    // Match logical page label first (like Zotero's printed page box)
    if (ctx.pageLabels) {
      const low = val.toLowerCase();
      for (let p = 1; p <= ctx.totalPages; p++) {
        if (String(ctx.pageLabels[p] || "").toLowerCase() === low) {
          return p;
        }
      }
    }
    const num = Number.parseInt(val, 10);
    if (Number.isFinite(num) && num >= 1) {
      return Math.min(ctx.totalPages, num);
    }
    return null;
  }

  function layoutMessage(ctx, text, retry = false) {
    const message = document.createElement("div");
    message.className = "pr-outline-empty";
    message.setAttribute("role", "status");
    message.textContent = text;
    ctx.outlineBody.replaceChildren(message);
    if (retry) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "btn btn-xs btn-secondary";
      btn.textContent = "重新识别";
      btn.onclick = () => readLayout(ctx);
      ctx.outlineBody.append(btn);
    }
  }

  async function readLayout(ctx) {
    if (ctx.destroyed || !ctx.needsLayout || !ctx.opts.loadLayout) return;
    ctx.needsLayout = false;
    layoutMessage(ctx, "正在本机查找章节，可继续阅读…");
    try {
      const sections = await ctx.opts.loadLayout();
      if (ctx.destroyed) return;
      if (!sections?.length) {
        layoutMessage(ctx, "没有找到可靠的章节标题，可按页码或查找文字定位。");
        return;
      }
      layoutMessage(ctx, "根据版面识别，请对照原页。");
      const frag = document.createDocumentFragment();
      for (const h of sections) {
        if (!(h.page_start > 0 && h.page_start <= ctx.totalPages)) continue;
        const end = h.title_end_page > h.page_start ? h.title_end_page : null;
        frag.append(outlineItem(ctx, h.section, h.level - 1, h.page_start, h.top, end));
      }
      ctx.outlineBody.append(frag);
      updatePageUi(ctx, "outline");
    } catch (_) {
      if (ctx.destroyed) return;
      ctx.needsLayout = true;
      layoutMessage(ctx, "暂时无法识别目录。如已换稿，请同步后重新打开。", true);
    }
  }

  function outlineItem(ctx, title, depth, pageNum, top = 0, end = null) {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = `pr-toc-item pr-toc-depth-${Math.min(depth, 3)}`;
    const label = document.createElement("span");
    label.className = "pr-toc-title";
    label.textContent = (title || "未命名章节").trim();
    label.title = label.textContent;
    btn.append(label);
    if (pageNum) {
      const pg = document.createElement("span");
      pg.className = "pr-toc-page";
      const pageLabel = n => ctx.pageLabels?.[n] || String(n);
      pg.textContent = pageLabel(pageNum) + (end ? "–" + pageLabel(end) : "");
      btn.append(pg);
      const anchor = {page: pageNum, top, el: btn};
      btn.onclick = () => {
        if (ctx.root.clientWidth <= 980) setOutlineOpen(ctx, false);
        scrollToPage(ctx, pageNum, {behavior: "auto", anchor});
      };
      ctx.outlineItems.push(anchor);
    } else {
      btn.disabled = true;
    }
    return btn;
  }

  function noBookmarks(ctx) {
    ctx.needsLayout = Boolean(ctx.opts.loadLayout);
    if (ctx.outlineOpen && ctx.needsLayout) readLayout(ctx);
    else layoutMessage(ctx, "此 PDF 未包含可用的书签目录。");
  }

  async function buildOutline(ctx) {
    if (!ctx.pdfDoc || !ctx.outlineBody || !ctx.outlineBtn) return;
    let raw = null;
    try {
      raw = await ctx.pdfDoc.getOutline();
    } catch (_) {
      raw = null;
    }
    if (ctx.destroyed) return;
    if (!Array.isArray(raw) || !raw.length) {
      ctx.outlineBtn.disabled = false;
      ctx.outlineBtn.title = "展开或收起文献目录 (←)（此 PDF 无书签目录）";
      noBookmarks(ctx);
      return;
    }
    ctx.outlineBtn.disabled = false;
    ctx.outlineBtn.title = "展开或收起文献目录 (←)";
    ctx.outlineItems = [];
    const frag = document.createDocumentFragment();

    const walk = async (nodes, depth) => {
      for (const node of nodes) {
        if (ctx.destroyed) return;
        let pageNum = null;
        try {
          let dest = node.dest;
          if (typeof dest === "string") {
            dest = await ctx.pdfDoc.getDestination(dest);
          }
          if (Array.isArray(dest) && dest[0] != null) {
            const idx = Number.isInteger(dest[0]) ? dest[0] : await ctx.pdfDoc.getPageIndex(dest[0]);
            if (Number.isInteger(idx) && idx >= 0 && idx < ctx.totalPages) pageNum = idx + 1;
          }
        } catch (_) {
          pageNum = null;
        }
        frag.append(outlineItem(ctx, node.title, depth, pageNum));
        if (Array.isArray(node.items) && node.items.length && depth < 32) {
          await walk(node.items, depth + 1);
        }
      }
    };

    await walk(raw, 0);
    if (ctx.destroyed) return;
    if (!ctx.outlineItems.length) return noBookmarks(ctx);
    ctx.outlineBody.replaceChildren(frag);
    updatePageUi(ctx, "outline");
  }

  function setOutlineOpen(ctx, open) {
    if (!ctx?.outlinePane || !ctx.outlineBtn) return;
    const next = Boolean(open);
    const changed = ctx.outlineOpen !== next;
    ctx.outlineOpen = next;
    ctx.outlinePane.classList.toggle("hidden", !ctx.outlineOpen);
    ctx.outlineBtn.classList.toggle("active", ctx.outlineOpen);
    ctx.outlineBtn.setAttribute("aria-pressed", ctx.outlineOpen ? "true" : "false");
    if (changed && ctx.outlineOpen) {
      ctx.opts.onOutlineOpenChange?.(true);
      readLayout(ctx);
    }
    if (ctx.zoomMode === "fit-width" || ctx.zoomMode === "fit-page") {
      scheduleRelayout(ctx);
    }
    ctx.vscroll?.sync?.(false);
  }

  function setFindOpen(ctx, open) {
    if (!ctx?.findBar || !ctx.findBtn) return;
    ctx.findOpen = Boolean(open);
    ctx.findBar.classList.toggle("hidden", !ctx.findOpen);
    ctx.findBtn.classList.toggle("active", ctx.findOpen);
    ctx.findBtn.setAttribute("aria-pressed", ctx.findOpen ? "true" : "false");
    if (ctx.findOpen) {
      ctx.findInput?.focus();
      ctx.findInput?.select();
    } else {
      ctx.findQuery = "";
      ctx.findMatches = [];
      ctx.findIndex = -1;
      if (ctx.findCount) ctx.findCount.textContent = "";
      for (const pageNum of ctx.slots.keys()) {
        applyFindHighlightsOnPage(ctx, pageNum);
      }
    }
  }

  async function runFind(ctx, rawQuery) {
    if (!ctx || ctx.destroyed || !ctx.pdfDoc) return;
    const seq = ++ctx.findSeq;
    const query = String(rawQuery || "").trim();
    ctx.findQuery = query;
    ctx.findMatches = [];
    ctx.findIndex = -1;
    if (!query) {
      if (ctx.findCount) ctx.findCount.textContent = "";
      for (const pageNum of ctx.slots.keys()) applyFindHighlightsOnPage(ctx, pageNum);
      return;
    }
    if (ctx.findCount) ctx.findCount.textContent = "查找中…";
    const qLower = query.toLowerCase();
    let totalChars = 0;
    const matches = [];
    for (let p = 1; p <= ctx.totalPages; p++) {
      if (ctx.destroyed || seq !== ctx.findSeq) return;
      let tc = ctx.textCache.get(p);
      if (!tc) {
        try {
          const page = await ctx.pdfDoc.getPage(p);
          tc = await page.getTextContent();
          if (ctx.destroyed || seq !== ctx.findSeq) return;
          ctx.textCache.set(p, tc);
        } catch (_) {
          continue;
        }
      }
      let ordinal = 0;
      for (const item of tc.items || []) {
        const s = String(item.str || "");
        totalChars += s.trim().length;
        const low = s.toLowerCase();
        let pos = low.indexOf(qLower);
        while (pos !== -1) {
          matches.push({ page: p, ordinal });
          ordinal += 1;
          pos = low.indexOf(qLower, pos + qLower.length);
        }
      }
    }
    if (ctx.destroyed || seq !== ctx.findSeq) return;
    ctx.findMatches = matches;
    if (!matches.length) {
      if (ctx.findCount) {
        ctx.findCount.textContent = totalChars === 0
          ? "无可选文字层"
          : "0 / 0";
        ctx.findCount.title = totalChars === 0
          ? "这份 PDF 为纯扫描图片，可切换到「离线 OCR 全文」或「OXR 识别全文」查看文字"
          : "";
      }
      for (const pageNum of ctx.slots.keys()) applyFindHighlightsOnPage(ctx, pageNum);
      return;
    }
    if (ctx.findCount) ctx.findCount.title = "";
    // Prefer first match at or after currentPage
    let startIdx = matches.findIndex((m) => m.page >= ctx.currentPage);
    if (startIdx < 0) startIdx = 0;
    ctx.findIndex = startIdx;
    jumpToFindMatch(ctx);
  }

  function jumpToFindMatch(ctx, delta = 0) {
    if (!ctx?.findMatches?.length) return;
    const len = ctx.findMatches.length;
    ctx.findIndex = (ctx.findIndex + delta + len) % len;
    const hit = ctx.findMatches[ctx.findIndex];
    if (ctx.findCount) ctx.findCount.textContent = `${ctx.findIndex + 1} / ${len}`;
    scrollToPage(ctx, hit.page, { behavior: "smooth" });
    for (const [pageNum, slot] of ctx.slots.entries()) {
      if (slot.dataset.rendered === "1") applyFindHighlightsOnPage(ctx, pageNum);
    }
    // Wait for page render if target wasn't rendered yet, then center active mark
    requestAnimationFrame(() => {
      if (ctx.destroyed) return;
      const curMark = ctx.slots.get(hit.page)?.querySelector(".pr-find-hit.current");
      curMark?.scrollIntoView({ block: "center", behavior: "smooth" });
    });
  }

  function scheduleRelayout(ctx) {
    if (!ctx || ctx.destroyed) return;
    if (ctx.resizeTimer) clearTimeout(ctx.resizeTimer);
    ctx.resizeTimer = setTimeout(() => {
      if (!ctx || ctx.destroyed || !ctx.pdfDoc) return;
      if (ctx.zoomMode === "fit-width" || ctx.zoomMode === "fit-page") {
        rerenderAllSlots(ctx, true);
      }
    }, 90);
  }

  function showPdfFallbackError(ctx, err) {
    if (!ctx || ctx.destroyed || !ctx.stageEl) return;
    const msg = err?.name === "PasswordException"
      ? "这份 PDF 设有打开密码，当前暂无法在内置阅读器中直接展开。"
      : "内置 PDF 阅读器未能解析这份文件，你可以改用系统应用打开或切换原生预览。";
    ctx.stageEl.innerHTML = `
      <div class="pr-error-card">
        <strong>无法在内置阅读器中渲染此 PDF</strong>
        <p>${escapeHtml(msg)}</p>
        <div class="pr-error-actions">
          <button type="button" class="btn btn-sm btn-primary" data-pr-fallback="system">用系统打开</button>
          <button type="button" class="btn btn-sm btn-secondary" data-pr-fallback="native">改用原生预览</button>
        </div>
      </div>`;
    ctx.stageEl.querySelector('[data-pr-fallback="system"]')?.addEventListener("click", () => {
      ctx.opts.onOpenSystem?.();
    });
    ctx.stageEl.querySelector('[data-pr-fallback="native"]')?.addEventListener("click", () => {
      const url = `${ctx.baseUrl}#page=${Math.max(1, ctx.currentPage || 1)}`;
      ctx.stageEl.innerHTML = `<iframe class="pr-native-fallback" src="${escapeHtml(url)}" title="PDF 原生预览"></iframe>`;
      ctx.fallbackFrame = ctx.stageEl.querySelector("iframe");
    });
  }

  function syncToolbarMode(ctx) {
    if (!ctx?.root) return;
    const isFs = Boolean(ctx.isFullscreen);
    ctx.root.classList.toggle("is-fullscreen", isFs);
    ctx.root.querySelectorAll("[data-pr-fs-only]").forEach((el) => {
      el.classList.toggle("hidden", !isFs);
    });
    ctx.root.querySelectorAll("[data-pr-drawer-only]").forEach((el) => {
      el.classList.toggle("hidden", isFs);
    });
    if (ctx.inspectorBtn) {
      ctx.inspectorBtn.classList.toggle("active", Boolean(ctx.isInspectorOpen));
      ctx.inspectorBtn.setAttribute("aria-pressed", ctx.isInspectorOpen ? "true" : "false");
      ctx.inspectorBtn.title = ctx.isInspectorOpen ? "收起详情与标注侧栏 (→)" : "展开详情与标注侧栏 (→)";
    }
    const hideEvidence = Boolean(ctx.opts.hideEvidenceActions);
    ctx.root.querySelectorAll('[data-pr-action="excerpt"]').forEach((b) => {
      b.classList.toggle("hidden", !isFs || hideEvidence);
    });
    ctx.root.querySelectorAll('[data-pr-action="code"]').forEach((b) => {
      b.classList.toggle("hidden", !isFs || hideEvidence || !window.Qualitative);
    });
  }

  function mountPdf(pane, doc, opts = {}) {
    destroyActive();
    const baseUrl = String(doc.raw_url || "").split("#")[0];
    const hashPage = Number(String(doc.raw_url || "").split("#page=")[1]) || 0;
    const initialPage = Math.max(1, Number(opts.initialPage) || hashPage || 1);

    const root = document.createElement("div");
    root.className = "pr-reader pr-reader-pdf";
    root.innerHTML = `
      <div class="pr-toolbar" role="toolbar" aria-label="文献阅读工具栏">
        <div class="pr-tb-left">
          <button type="button" class="btn btn-xs pr-exit-btn hidden" data-pr-fs-only data-pr-action="exit-fs" title="退出全屏阅读 (Esc)">${ICONS.back}<span>退出全屏</span></button>
          <span class="pr-divider hidden" data-pr-fs-only></span>
          <button type="button" class="pr-icon-btn" data-pr-action="outline" title="文献目录大纲 (←)" aria-label="文献目录大纲" aria-pressed="false">${ICONS.outline}</button>
          <span class="pr-divider"></span>
          <button type="button" class="pr-icon-btn" data-pr-action="zoom-out" title="缩小 (⌘-)" aria-label="缩小">${ICONS.zoomOut}</button>
          <select class="pr-zoom-select" aria-label="缩放比例" title="切换缩放比例">
            <option value="fit-width" selected>适合宽度</option>
            <option value="fit-page">适合整页</option>
            <option value="50">50%</option>
            <option value="75">75%</option>
            <option value="100">100%</option>
            <option value="125">125%</option>
            <option value="150">150%</option>
            <option value="200">200%</option>
            <option value="250">250%</option>
            <option value="300">300%</option>
          </select>
          <button type="button" class="pr-icon-btn" data-pr-action="zoom-in" title="放大 (⌘+)" aria-label="放大">${ICONS.zoomIn}</button>
          <span class="pr-divider"></span>
          <button type="button" class="pr-icon-btn" data-pr-action="prev-page" title="上一页 (↑)" aria-label="上一页" disabled>${ICONS.prev}</button>
          <div class="pr-page-jump" title="输入页码后按回车跳转">
            <input type="text" inputmode="numeric" class="pr-page-input" aria-label="当前页码（可输入跳转）" value="${initialPage}" />
            <span class="pr-page-meta">/ ${doc.page_count ? escapeHtml(doc.page_count) : "—"}</span>
          </div>
          <button type="button" class="pr-icon-btn" data-pr-action="next-page" title="下一页 (↓)" aria-label="下一页" disabled>${ICONS.next}</button>
        </div>
        <div class="pr-fs-title hidden" data-pr-fs-only title="${escapeHtml(doc.title || "")}">${escapeHtml(doc.title || "")}</div>
        <div class="pr-tb-right">
          ${doc.derived_preview_text ? `<button type="button" class="btn btn-xs btn-ghost hidden" data-pr-fs-only data-pr-action="switch-ocr" title="切换到识别全文">${doc.derived_text_kind === "ocr" ? "离线 OCR 全文" : "OXR 识别全文"}</button>` : ""}
          <button type="button" class="pr-icon-btn" data-pr-action="find" title="页内查找 (⌘F)" aria-label="页内查找" aria-pressed="false">${ICONS.search}</button>
          <button type="button" class="btn btn-xs btn-secondary pr-enter-fs-btn" data-pr-drawer-only data-pr-action="enter-fs" title="进入 Zotero 风格全屏阅读">${ICONS.expand}<span>全屏阅读</span></button>
          <span class="pr-divider hidden" data-pr-fs-only></span>
          <button type="button" class="btn btn-xs btn-secondary hidden" data-pr-fs-only data-pr-action="excerpt">保存摘录</button>
          <button type="button" class="btn btn-xs btn-secondary hidden" data-pr-fs-only data-pr-action="code">编码</button>
          <span class="pr-divider hidden" data-pr-fs-only></span>
          <button type="button" class="pr-icon-btn hidden" data-pr-fs-only data-pr-action="inspector" title="展开详情与标注侧栏 (→)" aria-label="展开详情与标注侧栏" aria-pressed="false">${ICONS.inspector}</button>
        </div>
      </div>
      <div class="pr-find-bar hidden" role="search" aria-label="PDF 页内查找">
        <span class="pr-find-label">页内查找</span>
        <input type="search" class="pr-find-input" placeholder="输入关键词查找…" autocomplete="off" />
        <span class="pr-find-count" role="status"></span>
        <button type="button" class="pr-icon-btn" data-pr-find="prev" title="上一处 (Shift+Enter)" aria-label="上一处">${ICONS.prev}</button>
        <button type="button" class="pr-icon-btn" data-pr-find="next" title="下一处 (Enter)" aria-label="下一处">${ICONS.next}</button>
        <button type="button" class="pr-icon-btn" data-pr-find="close" title="关闭查找 (Esc)" aria-label="关闭查找">✕</button>
      </div>
      <div class="pr-workspace">
        <aside class="pr-outline-pane hidden" aria-label="文献目录">
          <div class="pr-outline-head">文献目录</div>
          <div class="pr-outline-body"><div class="pr-outline-empty">正在读取目录…</div></div>
        </aside>
        <div class="pr-stage pdf-frame" tabindex="-1" aria-label="PDF 正文阅读区" data-page="${initialPage}" src="${escapeHtml(baseUrl)}#page=${initialPage}">
          <div class="pr-loading">正在加载 PDF 页面…</div>
        </div>
      </div>
    `;

    pane.replaceChildren(root);

    const ctx = {
      kind: "pdf",
      destroyed: false,
      doc,
      opts,
      baseUrl,
      root,
      stageEl: root.querySelector(".pr-stage"),
      outlinePane: root.querySelector(".pr-outline-pane"),
      outlineBody: root.querySelector(".pr-outline-body"),
      outlineBtn: root.querySelector('[data-pr-action="outline"]'),
      zoomSelect: root.querySelector(".pr-zoom-select"),
      pageInput: root.querySelector(".pr-page-input"),
      pageMeta: root.querySelector(".pr-page-meta"),
      prevBtn: root.querySelector('[data-pr-action="prev-page"]'),
      nextBtn: root.querySelector('[data-pr-action="next-page"]'),
      findBtn: root.querySelector('[data-pr-action="find"]'),
      findBar: root.querySelector(".pr-find-bar"),
      findInput: root.querySelector(".pr-find-input"),
      findCount: root.querySelector(".pr-find-count"),
      inspectorBtn: root.querySelector('[data-pr-action="inspector"]'),
      isFullscreen: Boolean(opts.isFullscreen),
      isInspectorOpen: Boolean(opts.isInspectorOpen),
      outlineOpen: false,
      findOpen: false,
      findQuery: "",
      findMatches: [],
      findIndex: -1,
      findSeq: 0,
      pdfjsLib: null,
      loadingTask: null,
      pdfDoc: null,
      totalPages: 0,
      currentPage: initialPage,
      pendingPage: initialPage,
      initialReady: false,
      pageLabels: null,
      defaultDims: { width: 595, height: 842 },
      pageDims: new Map(),
      slots: new Map(),
      renderTasks: new Map(),
      textCache: new Map(),
      outlineItems: [],
      zoomMode: opts.isFullscreen && (window.innerWidth || 1360) >= 900 ? "custom" : "fit-width",
      zoomScale: 1.5,
      userPickedZoom: false,
      io: null,
      ro: null,
      scrollTimer: null,
      resizeTimer: null,
      findTimer: null,
      programmaticScrollUntil: 0,
      fallbackFrame: null,
    };
    active = ctx;
    syncZoomSelect(ctx);
    syncToolbarMode(ctx);

    // Wire toolbar controls
    root.querySelector('[data-pr-action="enter-fs"]')?.addEventListener("click", () => opts.onEnterFullscreen?.());
    root.querySelector('[data-pr-action="exit-fs"]')?.addEventListener("click", () => opts.onExitFullscreen?.());
    ctx.outlineBtn?.addEventListener("click", () => setOutlineOpen(ctx, !ctx.outlineOpen));
    root.querySelector('[data-pr-action="zoom-out"]')?.addEventListener("click", () => stepZoom(ctx, -1));
    root.querySelector('[data-pr-action="zoom-in"]')?.addEventListener("click", () => stepZoom(ctx, 1));
    ctx.zoomSelect?.addEventListener("change", () => {
      ctx.userPickedZoom = true;
      const v = ctx.zoomSelect.value;
      if (v === "fit-width" || v === "fit-page") {
        ctx.zoomMode = v;
      } else {
        ctx.zoomMode = "custom";
        ctx.zoomScale = Math.max(0.4, Math.min(3.0, Number(v) / 100 || 1));
      }
      rerenderAllSlots(ctx, true);
    });
    ctx.prevBtn?.addEventListener("click", () => scrollToPage(ctx, ctx.currentPage - 1, { behavior: "smooth" }));
    ctx.nextBtn?.addEventListener("click", () => scrollToPage(ctx, ctx.currentPage + 1, { behavior: "smooth" }));

    const commitPageJump = () => {
      const target = parsePageJump(ctx, ctx.pageInput.value);
      if (target) {
        scrollToPage(ctx, target, { behavior: "auto", source: "user" });
      } else {
        updatePageUi(ctx, "sync");
      }
    };
    ctx.pageInput?.addEventListener("focus", () => ctx.pageInput.select());
    ctx.pageInput?.addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        commitPageJump();
        ctx.pageInput.blur();
      } else if (e.key === "Escape") {
        e.stopPropagation();
        updatePageUi(ctx, "sync");
        ctx.pageInput.blur();
      }
    });
    ctx.pageInput?.addEventListener("blur", commitPageJump);

    ctx.findBtn?.addEventListener("click", () => setFindOpen(ctx, !ctx.findOpen));
    root.querySelector('[data-pr-find="close"]')?.addEventListener("click", () => setFindOpen(ctx, false));
    root.querySelector('[data-pr-find="prev"]')?.addEventListener("click", () => jumpToFindMatch(ctx, -1));
    root.querySelector('[data-pr-find="next"]')?.addEventListener("click", () => jumpToFindMatch(ctx, 1));
    ctx.findInput?.addEventListener("input", () => {
      if (ctx.findTimer) clearTimeout(ctx.findTimer);
      ctx.findTimer = setTimeout(() => runFind(ctx, ctx.findInput.value), 160);
    });
    ctx.findInput?.addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        if (ctx.findMatches.length) {
          jumpToFindMatch(ctx, e.shiftKey ? -1 : 1);
        } else {
          runFind(ctx, ctx.findInput.value);
        }
      } else if (e.key === "Escape") {
        e.preventDefault();
        e.stopPropagation();
        setFindOpen(ctx, false);
      }
    });

    // Preserve text selection on mousedown so evidence capture sees the highlighted PDF text
    const exBtn = root.querySelector('[data-pr-action="excerpt"]');
    if (exBtn) {
      exBtn.onmousedown = (e) => e.preventDefault();
      exBtn.onclick = () => opts.onCaptureExcerpt?.();
    }
    const cdBtn = root.querySelector('[data-pr-action="code"]');
    if (cdBtn) {
      cdBtn.onmousedown = (e) => e.preventDefault();
      cdBtn.onclick = () => opts.onCaptureCode?.();
    }
    root.querySelector('[data-pr-action="switch-ocr"]')?.addEventListener("click", () => opts.onSwitchTab?.("ocr"));
    ctx.inspectorBtn?.addEventListener("click", () => opts.onToggleInspector?.());

    // Scroll tracking & Ctrl/Cmd+wheel zoom
    ctx.stageEl.addEventListener("scroll", () => {
      if (ctx.scrollTimer) clearTimeout(ctx.scrollTimer);
      ctx.scrollTimer = setTimeout(() => detectCurrentPageFromScroll(ctx), 60);
    }, { passive: true });
    ctx.stageEl.addEventListener("wheel", (e) => {
      if (!e.ctrlKey && !e.metaKey) return;
      e.preventDefault();
      stepZoom(ctx, e.deltaY < 0 ? 1 : -1);
    }, { passive: false });

    ctx.vscroll = attachOverlayScrollbar(ctx.stageEl, root.querySelector(".pr-workspace"));
    if (typeof ResizeObserver === "function") {
      ctx.ro = new ResizeObserver(() => {
        scheduleRelayout(ctx);
        ctx.vscroll?.sync(false);
      });
      ctx.ro.observe(ctx.stageEl);
    }

    // Load PDF asynchronously via vendored PDF.js
    (async () => {
      try {
        const pdfjsLib = await loadPdfJs();
        if (ctx.destroyed) return;
        ctx.pdfjsLib = pdfjsLib;
        const loadingTask = pdfjsLib.getDocument({
          url: baseUrl,
          cMapUrl: CMAPS_URL,
          cMapPacked: true,
          standardFontDataUrl: STANDARD_FONTS_URL,
          useSystemFonts: true,
          verbosity: pdfjsLib.VerbosityLevel?.ERRORS ?? 0,
        });
        ctx.loadingTask = loadingTask;
        const pdfDoc = await loadingTask.promise;
        if (ctx.destroyed) return;
        ctx.pdfDoc = pdfDoc;
        ctx.totalPages = pdfDoc.numPages || 0;

        // Build Zotero-style logical page labels (PDF labels or PaperRAG printed_start_hint)
        let labels = null;
        try {
          const rawLabels = await pdfDoc.getPageLabels();
          if (ctx.destroyed) return;
          if (Array.isArray(rawLabels) && rawLabels.length === ctx.totalPages &&
              rawLabels.some((lbl, idx) => lbl && String(lbl) !== String(idx + 1))) {
            labels = {};
            for (let i = 0; i < ctx.totalPages; i++) {
              labels[i + 1] = String(rawLabels[i] || i + 1);
            }
          }
        } catch (_) {}
        if (!labels && Number.isInteger(doc.printed_start_hint) && doc.printed_start_hint > 1) {
          labels = {};
          for (let i = 1; i <= ctx.totalPages; i++) {
            labels[i] = String(doc.printed_start_hint + i - 1);
          }
        }
        ctx.pageLabels = labels;

        // Measure page 1 for initial default dimensions
        if (ctx.totalPages > 0) {
          const firstPage = await pdfDoc.getPage(1);
          if (ctx.destroyed) return;
          const vp1 = firstPage.getViewport({ scale: 1 });
          ctx.defaultDims = { width: vp1.width, height: vp1.height };
          ctx.pageDims.set(1, ctx.defaultDims);
        }

        // Build virtualized page stack
        const pagesWrap = document.createElement("div");
        pagesWrap.className = "pr-pages";
        for (let p = 1; p <= ctx.totalPages; p++) {
          const slot = document.createElement("div");
          slot.className = "pr-page-slot is-loading";
          slot.dataset.page = String(p);
          slot.dataset.rendered = "0";
          const tl = document.createElement("div");
          tl.className = "pr-text-layer textLayer";
          slot.appendChild(tl);
          ctx.slots.set(p, slot);
          sizeSlot(ctx, p);
          pagesWrap.appendChild(slot);
        }
        ctx.stageEl.replaceChildren(pagesWrap);

        if (typeof IntersectionObserver === "function") {
          ctx.io = new IntersectionObserver((entries) => {
            if (ctx.destroyed) return;
            for (const entry of entries) {
              if (!entry.isIntersecting) continue;
              const pno = Number(entry.target.dataset.page);
              if (pno) renderPage(ctx, pno);
            }
          }, { root: ctx.stageEl, rootMargin: "550px 0px" });
          for (const slot of ctx.slots.values()) ctx.io.observe(slot);
        }

        const startPage = Math.max(1, Math.min(ctx.totalPages, ctx.pendingPage || initialPage));
        ctx.initialReady = true;
        scrollToPage(ctx, startPage, { behavior: "auto", source: "init" });
        ctx.vscroll?.sync(false);
        buildOutline(ctx);
      } catch (err) {
        if (ctx.destroyed) return;
        showPdfFallbackError(ctx, err);
      }
    })();

    return root;
  }

  let textCtx = null;
  const textOrigMap = new WeakMap();

  function getTextTargetsForTab(drawerEl, tab) {
    const pane = drawerEl?.querySelector(`#drawer-tab-${tab}`);
    if (!pane) return { pane: null, pres: [] };
    if (tab === "chunks") {
      return { pane, pres: Array.from(pane.querySelectorAll(".chunk-card-body")) };
    }
    const pre = pane.querySelector(".text-preview");
    return { pane, pres: pre ? [pre] : [] };
  }

  function clearTextFindHighlights(ctx = textCtx) {
    if (!ctx) return;
    for (const pre of ctx.highlightedPres || []) {
      if (textOrigMap.has(pre)) {
        pre.textContent = textOrigMap.get(pre);
      }
    }
    ctx.highlightedPres = [];
    ctx.findMarks = [];
    ctx.findIndex = -1;
    if (ctx.findCountEl) ctx.findCountEl.textContent = "";
  }

  function extractTextOutlineFromString(text, seedItems = [], limit = 400) {
    const merged = [];
    const seenOffsets = [];
    const pushItem = (title, offset, level) => {
      const clean = String(title || "").replace(/^#{1,6}\s+/, "").trim();
      if (!clean || clean.length > 90) return;
      if (seenOffsets.some((o) => Math.abs(o - offset) <= 4)) return;
      seenOffsets.push(offset);
      merged.push({ title: clean, offset, level: Math.max(0, Math.min(2, Number(level) || 0)) });
    };

    // Server offsets count Unicode code points, DOM ranges count UTF-16 code units.
    // Walk the ordered outline once, including supplementary Chinese characters and emoji.
    let point = 0, unit = 0;
    for (const item of Array.isArray(seedItems) ? seedItems : []) {
      if (!Number.isInteger(item?.offset) || item.offset < point) continue;
      while (point < item.offset && unit < text.length) {
        unit += text.codePointAt(unit) > 0xffff ? 2 : 1;
        point++;
      }
      if (unit < text.length) pushItem(item.title, unit, item.level || 0);
      if (merged.length >= limit) break;
    }

    const lines = text.split("\n");
    let offset = 0;
    const puncEnd = /[。！？；.!?;,，]$/;
    const reMd = /^(#{1,6})\s+(.+)$/;
    const reChapter = /^(第[一二三四五六七八九十百\d]+[章节部分篇卷]\s*.*)$/;
    const reCnMajor = /^([一二三四五六七八九十]+、\s*.{1,45})$/;
    const reCnSub = /^(（[一二三四五六七八九十]+）\s*.{1,45})$/;
    const reNumSub = /^(\d+(?:\.\d+){1,2}\.?\s+[^\d\s].{1,60})$/;
    const reDate = /^(\d{4}[-/.年]\d{1,2}[-/.月]\d{1,2}日?(?:\s*[（(][^）)]{1,12}[）)])?)$/;
    const reBullet = /^([◆■●▸▶★☆❖◇]\s*.{1,45})$/;
    const rePage = /^(第\s*\d+\s*页(?:\s*[·•\-—].{0,30})?)$/;
    const reStd = /^(摘要|引言|导论|问题提出|文献综述|理论框架|研究方法|研究设计|研究发现|讨论|结语|结论|参考文献|附录|Abstract|Introduction|Literature Review|Methodology|Findings|Discussion|Conclusion|References)$/i;

    for (const raw of lines) {
      const lineLen = raw.length;
      const trimmed = raw.trim();
      if (trimmed && trimmed.length <= 80 && !puncEnd.test(trimmed)) {
        const leading = raw.indexOf(trimmed);
        const pos = offset + Math.max(0, leading);
        let m;
        if ((m = reMd.exec(trimmed))) {
          pushItem(m[2], pos, Math.min(2, m[1].length - 1));
        } else if ((m = reChapter.exec(trimmed))) {
          pushItem(m[1], pos, 0);
        } else if ((m = reCnMajor.exec(trimmed))) {
          pushItem(m[1], pos, 0);
        } else if ((m = reCnSub.exec(trimmed))) {
          pushItem(m[1], pos, 1);
        } else if ((m = reNumSub.exec(trimmed))) {
          const dots = (m[1].match(/\./g) || []).length;
          pushItem(m[1], pos, dots >= 2 ? 2 : 1);
        } else if ((m = reDate.exec(trimmed))) {
          pushItem(m[1], pos, 0);
        } else if ((m = reBullet.exec(trimmed))) {
          pushItem(m[1], pos, 1);
        } else if ((m = rePage.exec(trimmed))) {
          pushItem(m[1], pos, 0);
        } else if ((m = reStd.exec(trimmed))) {
          pushItem(m[1], pos, 0);
        }
      }
      offset += lineLen + 1;
      if (merged.length >= limit) break;
    }

    merged.sort((a, b) => a.offset - b.offset);
    return merged.slice(0, limit);
  }

  function captureTextAnchor(pane) {
    const pre = pane?.querySelector?.(".text-preview");
    if (!pre || !pane.scrollTop || typeof document.createRange !== "function") return null;
    const box = pane.getBoundingClientRect();
    const page = pre.getBoundingClientRect();
    const x = page.left + parseFloat(getComputedStyle(pre).paddingLeft) + 5;
    const y = box.top + 36;
    const caret = document.caretPositionFromPoint?.(x, y);
    const range = caret ? document.createRange() : document.caretRangeFromPoint?.(x, y);
    if (!range) return null;
    if (caret) range.setStart(caret.offsetNode, caret.offset);
    const node = range.startContainer;
    if (node.nodeType !== Node.TEXT_NODE || !pre.contains(node) || !node.length) return null;
    const index = Math.min(range.startOffset, node.length - 1);
    range.setStart(node, index);
    range.setEnd(node, index + 1);
    const inset = Math.round(range.getBoundingClientRect().top - box.top);
    if (inset < -256 || inset > 512) return null;
    // Search highlights can split a single paragraph into many text nodes.
    const walker = document.createTreeWalker(pre, NodeFilter.SHOW_TEXT);
    let offset = index, part;
    while ((part = walker.nextNode()) && part !== node) offset += part.length;
    return part && offset <= 4000000 ? {offset, inset} : null;
  }

  function scrollPreToCharOffset(pane, pre, targetOffset, inset = 24, behavior = "smooth") {
    if (!pane || !pre || typeof document.createTreeWalker !== "function") return;
    const walker = document.createTreeWalker(pre, NodeFilter.SHOW_TEXT);
    let pos = 0;
    let foundNode = null;
    let localOffset = 0;
    let node;
    while ((node = walker.nextNode())) {
      const len = node.nodeValue ? node.nodeValue.length : 0;
      if (pos + len > targetOffset) {
        foundNode = node;
        localOffset = Math.max(0, Math.min(len, targetOffset - pos));
        break;
      }
      pos += len;
    }
    if (!foundNode) return;
    const range = document.createRange();
    const endOff = Math.min(foundNode.nodeValue.length, localOffset + 1);
    range.setStart(foundNode, localOffset);
    range.setEnd(foundNode, endOff);
    const rect = range.getBoundingClientRect();
    const paneRect = pane.getBoundingClientRect();
    if (rect && paneRect) {
      const targetTop = pane.scrollTop + (rect.top - paneRect.top) - inset;
      pane.scrollTo({ top: Math.max(0, targetTop), behavior });
      return true;
    }
  }

  function buildTextOutline(ctx) {
    if (!ctx?.drawerEl || !ctx.outlineBodyEl || !ctx.outlineBtnEl) return;
    const { pane, pres } = getTextTargetsForTab(ctx.drawerEl, ctx.activeTab);
    let items = [];
    if (ctx.activeTab === "chunks" && pane) {
      const cards = Array.from(pane.querySelectorAll(".chunk-card"));
      items = cards.map((card, idx) => ({
        title: card.querySelector(".chunk-card-head strong")?.textContent?.trim() || `片段 #${idx + 1}`,
        level: 0,
        el: card,
      }));
    } else if (pres.length) {
      const pre = pres[0];
      const text = textOrigMap.has(pre) ? textOrigMap.get(pre) : (pre.textContent || "");
      const seed = ctx.activeTab === "preview" ? (ctx.doc?.preview_outline || []) : [];
      items = extractTextOutlineFromString(text, seed, ctx.doc?.preview_full ? 1200 : 400);
    }

    ctx.outlineItems = items;
    ctx.outlineBtnEl.disabled = false;
    ctx.outlineBtnEl.title = items.length
      ? `展开或收起文档目录 (←)（共 ${items.length} 节）`
      : "展开或收起文档目录 (←)（当前文档未识别到目录大纲）";

    if (!items.length) {
      ctx.outlineBodyEl.innerHTML = `<div class="pr-outline-empty">当前文档无识别到目录大纲</div>`;
      return;
    }

    ctx.outlineBodyEl.innerHTML = items
      .map(
        (it, idx) => `
          <button type="button" class="pr-toc-item" data-pr-text-toc="${idx}" style="padding-left:${10 + it.level * 14}px" title="${escapeHtml(it.title)}">
            <span class="pr-toc-title">${escapeHtml(it.title)}</span>
          </button>`
      )
      .join("");

    ctx.outlineBodyEl.querySelectorAll("[data-pr-text-toc]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const idx = Number(btn.dataset.prTextToc);
        const item = ctx.outlineItems[idx];
        if (!item) return;
        ctx.outlineBodyEl.querySelectorAll(".pr-toc-item.active").forEach((el) => el.classList.remove("active"));
        btn.classList.add("active");
        const target = getTextTargetsForTab(ctx.drawerEl, ctx.activeTab);
        if (item.el) {
          item.el.scrollIntoView({ block: "start", behavior: "smooth" });
        } else if (target.pane && target.pres[0] && typeof item.offset === "number") {
          scrollPreToCharOffset(target.pane, target.pres[0], item.offset);
        }
      });
    });
  }

  function setTextOutlineOpen(ctx, open) {
    if (!ctx?.outlinePaneEl || !ctx.outlineBtnEl) return;
    const next = Boolean(open);
    const changed = ctx.outlineOpen !== next;
    ctx.outlineOpen = next;
    ctx.outlinePaneEl.classList.toggle("hidden", !ctx.outlineOpen);
    ctx.outlineBtnEl.classList.toggle("active", ctx.outlineOpen);
    ctx.outlineBtnEl.setAttribute("aria-pressed", ctx.outlineOpen ? "true" : "false");
    if (changed && ctx.outlineOpen) {
      ctx.opts.onOutlineOpenChange?.(true);
    }
    ctx.vscroll?.sync?.(false);
  }

  function runTextFind(ctx, rawQuery) {
    if (!ctx) return;
    clearTextFindHighlights(ctx);
    const q = String(rawQuery || "").trim();
    ctx.findQuery = q;
    if (!q) return;

    const lowerQ = q.toLowerCase();
    const { pres } = getTextTargetsForTab(ctx.drawerEl, ctx.activeTab);
    const marks = [];
    const highlightedPres = [];
    const MAX_MARKS = 2000;

    for (const pre of pres) {
      if (marks.length >= MAX_MARKS) break;
      const orig = textOrigMap.has(pre) ? textOrigMap.get(pre) : (pre.textContent || "");
      if (!textOrigMap.has(pre)) textOrigMap.set(pre, orig);
      const lower = orig.toLowerCase();
      if (!lower.includes(lowerQ)) continue;

      const frag = document.createDocumentFragment();
      let cursor = 0;
      let idx = lower.indexOf(lowerQ, cursor);
      while (idx !== -1 && marks.length < MAX_MARKS) {
        if (idx > cursor) frag.appendChild(document.createTextNode(orig.slice(cursor, idx)));
        const mark = document.createElement("mark");
        mark.className = "pr-find-hit";
        mark.textContent = orig.slice(idx, idx + q.length);
        frag.appendChild(mark);
        marks.push(mark);
        cursor = idx + q.length;
        idx = lower.indexOf(lowerQ, cursor);
      }
      if (cursor < orig.length) frag.appendChild(document.createTextNode(orig.slice(cursor)));
      pre.replaceChildren(frag);
      highlightedPres.push(pre);
    }

    ctx.highlightedPres = highlightedPres;
    ctx.findMarks = marks;
    if (!marks.length) {
      if (ctx.findCountEl) ctx.findCountEl.textContent = "0 / 0";
      return;
    }
    ctx.findIndex = -1;
    jumpTextFindMatch(ctx, 1);
  }

  function jumpTextFindMatch(ctx, delta) {
    if (!ctx || !ctx.findMarks.length) return;
    const prev = ctx.findMarks[ctx.findIndex];
    if (prev) prev.classList.remove("current");
    const len = ctx.findMarks.length;
    ctx.findIndex = (ctx.findIndex + delta + len) % len;
    const cur = ctx.findMarks[ctx.findIndex];
    if (cur) {
      cur.classList.add("current");
      cur.scrollIntoView({ block: "center", behavior: "smooth" });
    }
    if (ctx.findCountEl) ctx.findCountEl.textContent = `${ctx.findIndex + 1} / ${len}`;
  }

  function setTextFindOpen(ctx, open) {
    if (!ctx?.findBarEl) return;
    ctx.findOpen = Boolean(open);
    ctx.findBarEl.classList.toggle("hidden", !ctx.findOpen);
    ctx.findBtnEl?.classList.toggle("active", ctx.findOpen);
    ctx.findBtnEl?.setAttribute("aria-pressed", ctx.findOpen ? "true" : "false");
    if (ctx.findOpen) {
      ctx.findInputEl?.focus();
      ctx.findInputEl?.select();
      if (ctx.findInputEl?.value.trim()) runTextFind(ctx, ctx.findInputEl.value);
    } else {
      if (ctx.findTimer) {
        clearTimeout(ctx.findTimer);
        ctx.findTimer = null;
      }
      clearTextFindHighlights(ctx);
      ctx.findQuery = "";
    }
  }

  function cleanupTextMode() {
    if (!textCtx) return;
    if (textCtx.findTimer) {
      clearTimeout(textCtx.findTimer);
      textCtx.findTimer = null;
    }
    textCtx.vscroll?.destroy?.();
    clearTextFindHighlights(textCtx);
    textCtx.findOpen = false;
    textCtx.outlineOpen = false;
    textCtx.chromeEl?.classList.add("hidden");
    textCtx.findBarEl?.classList.add("hidden");
    textCtx.outlinePaneEl?.classList.add("hidden");
    textCtx.findBtnEl?.classList.remove("active");
    textCtx.findBtnEl?.setAttribute("aria-pressed", "false");
    textCtx.outlineBtnEl?.classList.remove("active");
    textCtx.outlineBtnEl?.setAttribute("aria-pressed", "false");
    textCtx = null;
  }

  function mountTextFullscreenBar(drawerEl, doc, opts = {}) {
    let chrome = drawerEl.querySelector("#pr-text-fs-chrome");
    if (!chrome) {
      chrome = document.createElement("div");
      chrome.id = "pr-text-fs-chrome";
      chrome.className = "pr-text-fs-chrome hidden";
      const tabs = drawerEl.querySelector(".drawer-tabs");
      if (tabs) tabs.before(chrome);
      else drawerEl.prepend(chrome);
    }
    let outlinePane = drawerEl.querySelector("#pr-text-outline-pane");
    if (!outlinePane) {
      outlinePane = document.createElement("aside");
      outlinePane.id = "pr-text-outline-pane";
      outlinePane.className = "pr-outline-pane hidden";
      outlinePane.setAttribute("aria-label", "文档目录");
      outlinePane.innerHTML = `<div class="pr-outline-head">文档目录</div><div class="pr-outline-body"></div>`;
      const body = drawerEl.querySelector(".drawer-body");
      if (body) body.prepend(outlinePane);
    }

    const activeTab = opts.activeTab || "preview";
    const docKey = `${doc.kb || ""}|${doc.project || ""}|${doc.relative_path || ""}|${activeTab}|${doc.preview_edition || ""}|${doc.preview_full ? "full" : "part"}`;
    const hideEvidence = Boolean(opts.hideEvidenceActions);

    // Same doc & tab already mounted -> only sync stateful controls (preserve open find/outline)
    if (textCtx && textCtx.drawerEl === drawerEl && textCtx.docKey === docKey) {
      textCtx.opts = opts;
      if (textCtx.inspectorBtnEl) {
        textCtx.inspectorBtnEl.classList.toggle("active", Boolean(opts.isInspectorOpen));
        textCtx.inspectorBtnEl.setAttribute("aria-pressed", opts.isInspectorOpen ? "true" : "false");
        textCtx.inspectorBtnEl.title = opts.isInspectorOpen ? "收起详情与标注侧栏 (→)" : "展开详情与标注侧栏 (→)";
      }
      chrome.querySelector('[data-pr-tfs="excerpt"]')?.classList.toggle("hidden", hideEvidence);
      chrome.querySelector('[data-pr-tfs="code"]')?.classList.toggle("hidden", hideEvidence || !window.Qualitative);
      return chrome;
    }

    const prevFindOpen = Boolean(textCtx && textCtx.findOpen && textCtx.doc === doc);
    const prevFindQuery = prevFindOpen ? (textCtx.findInputEl?.value || "") : "";
    if (textCtx) {
      textCtx.vscroll?.destroy?.();
      clearTextFindHighlights(textCtx);
      if (textCtx.findTimer) clearTimeout(textCtx.findTimer);
    }

    const hasOcr = Boolean(doc.extension === ".pdf" && doc.derived_preview_text);
    const ocrLabel = doc.derived_text_kind === "ocr" ? "离线 OCR 全文" : "OXR 识别全文";
    chrome.innerHTML = `
      <div id="pr-text-fs-bar" class="pr-toolbar pr-text-fs-bar" role="toolbar" aria-label="全屏阅读工具栏">
        <div class="pr-tb-left">
          <button type="button" class="btn btn-xs pr-exit-btn" data-pr-tfs="exit" title="退出全屏阅读 (Esc)">${ICONS.back}<span>退出全屏</span></button>
          <span class="pr-divider"></span>
          <button type="button" class="pr-icon-btn" data-pr-tfs="outline" title="展开或收起文档目录 (←)" aria-label="文档目录大纲" aria-pressed="false">${ICONS.outline}</button>
          <span class="pr-divider"></span>
          <div class="pr-mode-pills">
            <button type="button" class="pr-pill ${activeTab === "preview" ? "active" : ""}" data-pr-tfs-tab="preview">${doc.preview_kind === "pdf" ? "PDF 原件" : "原文预览"}</button>
            ${hasOcr ? `<button type="button" class="pr-pill ${activeTab === "ocr" ? "active" : ""}" data-pr-tfs-tab="ocr">${ocrLabel}</button>` : ""}
            <button type="button" class="pr-pill ${activeTab === "chunks" ? "active" : ""}" data-pr-tfs-tab="chunks">文本切片</button>
          </div>
          <span class="pr-divider"></span>
          <button type="button" class="btn btn-xs btn-ghost" data-pr-tfs="font-dec" title="缩小正文字号 (⌘-)">A−</button>
          <button type="button" class="btn btn-xs btn-ghost" data-pr-tfs="font-inc" title="增大正文字号 (⌘+)">A+</button>
        </div>
        <div class="pr-fs-title" title="${escapeHtml(doc.title || "")}">${escapeHtml(doc.title || "")}</div>
        <div class="pr-tb-right">
          <button type="button" class="pr-icon-btn" data-pr-tfs="find" title="页内查找 (⌘F)" aria-label="页内查找" aria-pressed="false">${ICONS.search}</button>
          <span class="pr-divider"></span>
          <button type="button" class="btn btn-xs btn-secondary ${hideEvidence ? "hidden" : ""}" data-pr-tfs="excerpt">保存摘录</button>
          <button type="button" class="btn btn-xs btn-secondary ${hideEvidence || !window.Qualitative ? "hidden" : ""}" data-pr-tfs="code">编码</button>
          <span class="pr-divider"></span>
          <button type="button" class="pr-icon-btn ${opts.isInspectorOpen ? "active" : ""}" data-pr-tfs="inspector" title="${opts.isInspectorOpen ? "收起详情与标注侧栏 (→)" : "展开详情与标注侧栏 (→)"}" aria-pressed="${opts.isInspectorOpen ? "true" : "false"}">${ICONS.inspector}</button>
        </div>
      </div>
      <div id="pr-text-find-bar" class="pr-find-bar hidden" role="search" aria-label="文档页内查找">
        <span class="pr-find-label">页内查找</span>
        <input type="search" class="pr-find-input" placeholder="输入关键词查找…" autocomplete="off" />
        <span class="pr-find-count" role="status"></span>
        <button type="button" class="pr-icon-btn" data-pr-tfind="prev" title="上一处 (Shift+Enter)" aria-label="上一处">${ICONS.prev}</button>
        <button type="button" class="pr-icon-btn" data-pr-tfind="next" title="下一处 (Enter)" aria-label="下一处">${ICONS.next}</button>
        <button type="button" class="pr-icon-btn" data-pr-tfind="close" title="关闭查找 (Esc)" aria-label="关闭查找">✕</button>
      </div>
    `;

    const applyFont = () => {
      drawerEl.style.setProperty("--reader-text-size", `${TEXT_SIZES[savedTextSizeIdx]}px`);
      textCtx?.vscroll?.sync(false);
    };
    applyFont();

    const activePane = drawerEl.querySelector(`#drawer-tab-${activeTab}`);
    const drawerBody = drawerEl.querySelector(".drawer-body");
    const vscroll = attachOverlayScrollbar(activePane, drawerBody);

    const ctx = {
      drawerEl,
      doc,
      docKey,
      activeTab,
      opts,
      chromeEl: chrome,
      barEl: chrome.querySelector("#pr-text-fs-bar"),
      findBarEl: chrome.querySelector("#pr-text-find-bar"),
      findInputEl: chrome.querySelector("#pr-text-find-bar .pr-find-input"),
      findCountEl: chrome.querySelector("#pr-text-find-bar .pr-find-count"),
      findBtnEl: chrome.querySelector('[data-pr-tfs="find"]'),
      outlineBtnEl: chrome.querySelector('[data-pr-tfs="outline"]'),
      outlinePaneEl: outlinePane,
      outlineBodyEl: outlinePane.querySelector(".pr-outline-body"),
      inspectorBtnEl: chrome.querySelector('[data-pr-tfs="inspector"]'),
      findOpen: false,
      findQuery: "",
      findMarks: [],
      highlightedPres: [],
      findIndex: -1,
      findTimer: null,
      outlineOpen: false,
      outlineItems: [],
      applyFont,
      vscroll,
    };
    textCtx = ctx;
    outlinePane.classList.add("hidden");

    chrome.querySelector('[data-pr-tfs="exit"]')?.addEventListener("click", () => ctx.opts.onExitFullscreen?.());
    chrome.querySelectorAll("[data-pr-tfs-tab]").forEach((btn) => {
      btn.addEventListener("click", () => ctx.opts.onSwitchTab?.(btn.dataset.prTfsTab));
    });
    chrome.querySelector('[data-pr-tfs="font-dec"]')?.addEventListener("click", () => {
      savedTextSizeIdx = Math.max(0, savedTextSizeIdx - 1);
      applyFont();
    });
    chrome.querySelector('[data-pr-tfs="font-inc"]')?.addEventListener("click", () => {
      savedTextSizeIdx = Math.min(TEXT_SIZES.length - 1, savedTextSizeIdx + 1);
      applyFont();
    });
    ctx.outlineBtnEl?.addEventListener("click", () => setTextOutlineOpen(ctx, !ctx.outlineOpen));
    ctx.findBtnEl?.addEventListener("click", () => setTextFindOpen(ctx, !ctx.findOpen));
    chrome.querySelector('[data-pr-tfind="close"]')?.addEventListener("click", () => setTextFindOpen(ctx, false));
    chrome.querySelector('[data-pr-tfind="prev"]')?.addEventListener("click", () => jumpTextFindMatch(ctx, -1));
    chrome.querySelector('[data-pr-tfind="next"]')?.addEventListener("click", () => jumpTextFindMatch(ctx, 1));
    ctx.findInputEl?.addEventListener("input", () => {
      if (ctx.findTimer) clearTimeout(ctx.findTimer);
      ctx.findTimer = setTimeout(() => runTextFind(ctx, ctx.findInputEl.value), 120);
    });
    ctx.findInputEl?.addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        if (ctx.findMarks.length) {
          jumpTextFindMatch(ctx, e.shiftKey ? -1 : 1);
        } else {
          runTextFind(ctx, ctx.findInputEl.value);
        }
      } else if (e.key === "Escape") {
        e.preventDefault();
        e.stopPropagation();
        setTextFindOpen(ctx, false);
      }
    });

    const ex = chrome.querySelector('[data-pr-tfs="excerpt"]');
    if (ex) {
      ex.onmousedown = (e) => e.preventDefault();
      ex.onclick = () => ctx.opts.onCaptureExcerpt?.();
    }
    const cd = chrome.querySelector('[data-pr-tfs="code"]');
    if (cd) {
      cd.onmousedown = (e) => e.preventDefault();
      cd.onclick = () => ctx.opts.onCaptureCode?.();
    }
    ctx.inspectorBtnEl?.addEventListener("click", () => ctx.opts.onToggleInspector?.());

    buildTextOutline(ctx);
    if (prevFindOpen) {
      if (ctx.findInputEl) ctx.findInputEl.value = prevFindQuery;
      setTextFindOpen(ctx, true);
    }
    return chrome;
  }

  window.PaperReader = {
    mountPdf,
    captureTextAnchor,
    restoreTextAnchor(pane, pos) {
      const pre = pane?.querySelector?.(".text-preview");
      return Boolean(pre && Number.isInteger(pos.offset)
        && scrollPreToCharOffset(pane, pre, pos.offset, pos.inset, "auto"));
    },
    mountTextFullscreenBar,
    cleanupTextMode,
    destroy() {
      cleanupTextMode();
      destroyActive();
    },
    isActivePdf() {
      return Boolean(active && !active.destroyed && active.kind === "pdf");
    },
    goToPage(pageNum, options) {
      if (!active || active.destroyed || active.kind !== "pdf") return false;
      scrollToPage(active, pageNum, options || { behavior: "auto" });
      return true;
    },
    getCurrentPage() {
      if (!active || active.destroyed || active.kind !== "pdf") return 0;
      return active.currentPage || 1;
    },
    getReadingState() {
      if (active && !active.destroyed && active.kind === "pdf") {
        if (active.pdfDoc && active.totalPages > 0) {
          detectCurrentPageFromScroll(active);
        }
        return {
          kind: "pdf",
          page: Math.max(1, active.currentPage || 1),
          totalPages: active.totalPages || 0,
          ready: Boolean(active.initialReady && active.pdfDoc && active.totalPages > 0),
        };
      }
      return { kind: "none", page: 0, totalPages: 0, ready: false };
    },
    getSelectionText() {
      if (!active || active.destroyed || !active.stageEl) return "";
      const sel = window.getSelection?.();
      if (!sel || !sel.rangeCount || sel.isCollapsed) return "";
      const range = sel.getRangeAt(0);
      if (!active.stageEl.contains(range.startContainer) || !active.stageEl.contains(range.endContainer)) {
        return "";
      }
      return sel.toString();
    },
    setFullscreenState(isFs, isInspectorOpen) {
      if (!active || active.destroyed) return;
      const fsChanged = active.isFullscreen !== Boolean(isFs);
      active.isFullscreen = Boolean(isFs);
      active.isInspectorOpen = Boolean(isInspectorOpen);
      if (fsChanged && !active.userPickedZoom) {
        if (active.isFullscreen && (window.innerWidth || 1360) >= 900) {
          active.zoomMode = "custom";
          active.zoomScale = 1.5;
        } else {
          active.zoomMode = "fit-width";
        }
        syncZoomSelect(active);
      }
      syncToolbarMode(active);
      if (fsChanged && !active.isFullscreen && active.outlineOpen) {
        setOutlineOpen(active, false);
      }
      if (fsChanged && active.isFullscreen) {
        active.stageEl?.focus?.({ preventScroll: true });
      }
      if (fsChanged && active.pdfDoc) {
        rerenderAllSlots(active, true);
      } else {
        scheduleRelayout(active);
      }
      active.vscroll?.sync?.(false);
    },
    relayout() {
      if (active && !active.destroyed) scheduleRelayout(active);
    },
    isOutlineOpen() {
      if (textCtx) return Boolean(textCtx.outlineOpen);
      if (active && !active.destroyed && active.kind === "pdf") return Boolean(active.outlineOpen);
      return false;
    },
    setOutlineOpen(open) {
      if (textCtx) {
        setTextOutlineOpen(textCtx, open);
        return true;
      }
      if (active && !active.destroyed && active.kind === "pdf") {
        setOutlineOpen(active, open);
        return true;
      }
      return false;
    },
    toggleOutline() {
      if (textCtx) {
        setTextOutlineOpen(textCtx, !textCtx.outlineOpen);
        return true;
      }
      if (active && !active.destroyed && active.kind === "pdf") {
        setOutlineOpen(active, !active.outlineOpen);
        return true;
      }
      return false;
    },
    isFindOpen() {
      if (active && !active.destroyed && active.findOpen) return true;
      return Boolean(textCtx && textCtx.findOpen);
    },
    closeFind() {
      if (active && !active.destroyed && active.findOpen) {
        setFindOpen(active, false);
        return true;
      }
      if (textCtx && textCtx.findOpen) {
        setTextFindOpen(textCtx, false);
        return true;
      }
      return false;
    },
    openFind() {
      if (active && !active.destroyed && active.kind === "pdf") {
        setFindOpen(active, true);
        return true;
      }
      if (textCtx) {
        setTextFindOpen(textCtx, true);
        return true;
      }
      return false;
    },
    handleKeydown(e, { isFullscreen = false, isEditing = false } = {}) {
      const mod = e.metaKey || e.ctrlKey;
      const targetTag = (e.target && e.target.tagName ? e.target.tagName : "").toLowerCase();
      const blockNavKeys = isEditing || targetTag === "select";
      if (textCtx && isFullscreen && (!active || active.destroyed || active.kind !== "pdf" || textCtx.activeTab !== "preview")) {
        if (mod && e.key.toLowerCase() === "f") {
          e.preventDefault();
          setTextFindOpen(textCtx, true);
          return true;
        }
        if (mod && (e.key === "=" || e.key === "+")) {
          e.preventDefault();
          savedTextSizeIdx = Math.min(TEXT_SIZES.length - 1, savedTextSizeIdx + 1);
          textCtx.applyFont?.();
          return true;
        }
        if (mod && e.key === "-") {
          e.preventDefault();
          savedTextSizeIdx = Math.max(0, savedTextSizeIdx - 1);
          textCtx.applyFont?.();
          return true;
        }
        if (mod && e.key === "0") {
          e.preventDefault();
          savedTextSizeIdx = 2;
          textCtx.applyFont?.();
          return true;
        }
        if (!blockNavKeys && !mod && !e.altKey && !e.shiftKey) {
          if (e.key === "ArrowLeft") {
            e.preventDefault();
            setTextOutlineOpen(textCtx, !textCtx.outlineOpen);
            return true;
          }
          if (e.key === "ArrowRight") {
            e.preventDefault();
            textCtx.opts.onToggleInspector?.();
            return true;
          }
          if (e.key === "ArrowUp" || e.key === "PageUp" || e.key === "ArrowDown" || e.key === "PageDown") {
            e.preventDefault();
            const { pane } = getTextTargetsForTab(textCtx.drawerEl, textCtx.activeTab);
            if (pane) {
              const dir = e.key === "ArrowUp" || e.key === "PageUp" ? -1 : 1;
              const step = Math.max(180, Math.round((pane.clientHeight || 600) * 0.85)) * dir;
              if (typeof pane.scrollBy === "function") {
                pane.scrollBy({ top: step, behavior: "smooth" });
              } else {
                pane.scrollTop = Math.max(0, (pane.scrollTop || 0) + step);
              }
            }
            return true;
          }
        }
        return false;
      }
      if (!active || active.destroyed || active.kind !== "pdf") return false;
      if (mod && e.key.toLowerCase() === "f") {
        e.preventDefault();
        setFindOpen(active, true);
        return true;
      }
      if (isFullscreen && mod && (e.key === "=" || e.key === "+")) {
        e.preventDefault();
        stepZoom(active, 1);
        return true;
      }
      if (isFullscreen && mod && e.key === "-") {
        e.preventDefault();
        stepZoom(active, -1);
        return true;
      }
      if (isFullscreen && mod && e.key === "0") {
        e.preventDefault();
        active.userPickedZoom = true;
        active.zoomMode = "fit-width";
        syncZoomSelect(active);
        rerenderAllSlots(active, true);
        return true;
      }
      if (isFullscreen && !blockNavKeys && !mod && !e.altKey && !e.shiftKey) {
        if (e.key === "ArrowLeft") {
          e.preventDefault();
          setOutlineOpen(active, !active.outlineOpen);
          return true;
        }
        if (e.key === "ArrowRight") {
          e.preventDefault();
          active.opts.onToggleInspector?.();
          return true;
        }
        if (e.key === "ArrowUp" || e.key === "PageUp") {
          e.preventDefault();
          detectCurrentPageFromScroll(active);
          scrollToPage(active, active.currentPage - 1, { behavior: "smooth" });
          return true;
        }
        if (e.key === "ArrowDown" || e.key === "PageDown") {
          e.preventDefault();
          detectCurrentPageFromScroll(active);
          scrollToPage(active, active.currentPage + 1, { behavior: "smooth" });
          return true;
        }
      }
      return false;
    },
  };
})();
