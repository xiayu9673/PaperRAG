"""Automated verification tests for OPT-04 ~ OPT-06 (Frontend UX, overflow guard, SSE backoff, favicon & esc)."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import urllib.parse
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

ROOT_DIR = Path(__file__).resolve().parent.parent
APP_JS = ROOT_DIR / "src" / "paper_rag" / "web" / "app.js"
INDEX_HTML = ROOT_DIR / "src" / "paper_rag" / "web" / "index.html"
STYLES_CSS = ROOT_DIR / "src" / "paper_rag" / "web" / "styles.css"

MACOS_JSC = Path("/System/Library/Frameworks/JavaScriptCore.framework/Versions/A/Helpers/jsc")


def _find_js_runtime() -> tuple[str, str] | None:
    if MACOS_JSC.exists():
        return ("jsc", str(MACOS_JSC))
    node = shutil.which("node")
    if node:
        return ("node", node)
    return None


_WEB_POLYFILL_JS = """
if (typeof globalThis.URLSearchParams === 'undefined') {
  globalThis.URLSearchParams = class URLSearchParams {
    constructor(init) {
      this._entries = [];
      if (typeof init === 'string') {
        const s = init.replace(/^\\?/, '');
        if (s) {
          for (const part of s.split('&')) {
            const idx = part.indexOf('=');
            const k = decodeURIComponent(idx >= 0 ? part.slice(0, idx) : part);
            const v = decodeURIComponent(idx >= 0 ? part.slice(idx + 1) : '');
            this._entries.push([k, v]);
          }
        }
      } else if (init && typeof init === 'object') {
        for (const [k, v] of Object.entries(init)) {
          this._entries.push([String(k), String(v ?? '')]);
        }
      }
    }
    set(k, v) {
      const ks = String(k), vs = String(v ?? '');
      this._entries = this._entries.filter(([ek]) => ek !== ks);
      this._entries.push([ks, vs]);
    }
    append(k, v) { this._entries.push([String(k), String(v ?? '')]); }
    toString() {
      return this._entries.map(([k, v]) => encodeURIComponent(k) + '=' + encodeURIComponent(v)).join('&');
    }
  };
}
"""


def _make_dom_setup_js() -> str:
    return r"""
      const domMap = {};
      const docListeners = {};
      const winListeners = {};
      const toasts = [];
      const makeNode = (id = '', tagName = 'DIV') => {
        const classes = new Set();
        const listeners = {};
        const children = [];
        const attrs = {};
        const node = {
          id,
          tagName,
          textContent: '',
          innerHTML: '',
          value: '',
          checked: false,
          disabled: false,
          isConnected: true,
          style: {},
          dataset: {},
          children,
          className: '',
          classList: {
            add: (...cs) => cs.forEach((c) => classes.add(c)),
            remove: (...cs) => cs.forEach((c) => classes.delete(c)),
            contains: (c) => classes.has(c),
            toggle: (c, force) => {
              if (force === undefined) {
                if (classes.has(c)) { classes.delete(c); return false; }
                classes.add(c); return true;
              }
              if (force) classes.add(c); else classes.delete(c);
              return Boolean(force);
            },
          },
          setAttribute: (k, v) => { attrs[k] = String(v); },
          getAttribute: (k) => (k in attrs ? attrs[k] : null),
          addEventListener: (ev, fn) => {
            if (!listeners[ev]) listeners[ev] = [];
            listeners[ev].push(fn);
          },
          dispatchEvent: async (ev, evtObj = {}) => {
            const e = { preventDefault() {}, stopPropagation() {}, target: node, currentTarget: node, ...evtObj };
            for (const fn of (listeners[ev] || [])) await fn(e);
          },
          appendChild: (child) => {
            children.push(child);
            if (id === 'toast-container') toasts.push({ text: child.textContent, cls: child.className });
            return child;
          },
          remove: () => {},
          focus: () => {},
          select: () => {},
          click: () => {},
          closest: () => null,
          querySelector: (sel) => {
            if (sel && sel.startsWith('#') && domMap[sel.slice(1)]) return domMap[sel.slice(1)];
            if (node._q && node._q[sel]) return node._q[sel];
            return null;
          },
          querySelectorAll: (sel) => (node._qa && node._qa[sel] ? node._qa[sel] : []),
        };
        if (id) domMap[id] = node;
        return node;
      };
      const ensureNode = (id) => domMap[id] || makeNode(id);

      const storageMap = {};
      __setGlobal('localStorage', {
        getItem: (k) => (k in storageMap ? storageMap[k] : null),
        setItem: (k, v) => { storageMap[k] = String(v); },
        removeItem: (k) => { delete storageMap[k]; },
      });
      globalThis.setTimeout = () => 1;
      globalThis.clearTimeout = () => {};
      globalThis.setInterval = () => 1;
      globalThis.clearInterval = () => {};
      globalThis.EventSource = undefined;
      globalThis.Element = function Element() {};
      globalThis.confirm = () => true;
      globalThis.window = {
        addEventListener: (ev, fn) => {
          if (!winListeners[ev]) winListeners[ev] = [];
          winListeners[ev].push(fn);
        },
      };
      globalThis.document = {
        hidden: false,
        getElementById: (id) => ensureNode(id),
        createElement: (tag) => makeNode('', String(tag || 'DIV').toUpperCase()),
        querySelector: (sel) => (sel.startsWith('#') ? ensureNode(sel.slice(1)) : null),
        querySelectorAll: () => [],
        addEventListener: (ev, fn) => {
          if (!docListeners[ev]) docListeners[ev] = [];
          docListeners[ev].push(fn);
        },
      };
      async function dispatchDocEvent(ev, evtObj = {}) {
        for (const fn of (docListeners[ev] || [])) await fn(evtObj);
      }
      ensureNode('doc-drawer').classList.add('hidden');
      ensureNode('drawer-backdrop').classList.add('hidden');
      ensureNode('modal-backdrop').classList.add('hidden');
      ensureNode('browser-gap-count').classList.add('badge', 'badge-neutral');
      ensureNode('filter-search').value = '';
      ensureNode('filter-status').value = 'all';
      ensureNode('filter-clean-status').value = 'all';
    """


def _run_js(script: str, tmp_path: Path, *, setup_js: str = "", preload_app: bool = True) -> dict:
    rt = _find_js_runtime()
    if rt is None:
        pytest.skip("No JavaScript runtime (macOS jsc or node) available")
    kind, binary = rt
    preloaded = APP_JS.read_text(encoding="utf-8") if preload_app else ""
    if kind == "node":
        wrapper = (
            "const fs = require('fs');\n"
            "const __readText = (p) => fs.readFileSync(p, 'utf8');\n"
            "const __out = (obj) => console.log(JSON.stringify(obj));\n"
            "const __setGlobal = (k, v) => Object.defineProperty(globalThis, k, { value: v, configurable: true, writable: true });\n"
            f"{_WEB_POLYFILL_JS}\n{setup_js}\n{preloaded}\n"
            f"(async () => {{\n{script}\n}})().then(() => process.exit(0)).catch((e) => {{ console.error(e); process.exit(1); }});\n"
        )
    else:
        wrapper = (
            "const __readText = (p) => readFile(p);\n"
            "const __out = (obj) => print(JSON.stringify(obj));\n"
            "const __setGlobal = (k, v) => Object.defineProperty(globalThis, k, { value: v, configurable: true, writable: true });\n"
            f"{_WEB_POLYFILL_JS}\n{setup_js}\n{preloaded}\n"
            "var __done = false; var __err = null;\n"
            f"(async () => {{\n{script}\n}})().then(() => {{ __done = true; }}).catch((e) => {{ __err = e; __done = true; }});\n"
            "drainMicrotasks();\n"
            "if (__err) { throw __err; }\n"
            "if (!__done) { throw new Error('async harness did not settle'); }\n"
        )
    script_path = tmp_path / "opt_frontend_harness.js"
    script_path.write_text(wrapper, encoding="utf-8")
    proc = subprocess.run([binary, str(script_path)], capture_output=True, text=True, timeout=20, check=False)
    assert proc.returncode == 0, f"JS harness failed (rc={proc.returncode}):\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    lines = [ln.strip() for ln in proc.stdout.splitlines() if ln.strip()]
    assert lines, f"No JSON output from JS harness.\nSTDERR:\n{proc.stderr}"
    return json.loads(lines[-1])


def test_opt04_minimalist_copy_and_gap_badge_restraint(tmp_path: Path) -> None:
    """OPT-04 (Principles 2 & 3): neutral 0-gap badge + unified humanist copy without engineering jargon."""
    html = INDEX_HTML.read_text(encoding="utf-8")
    js = APP_JS.read_text(encoding="utf-8")

    # Principle 3: #browser-gap-count starts neutral (not warn)
    assert "input-quick-gap-priority" not in html

    # Principle 2: unified search title and removed jargon
    assert "文献与资料检索" in html
    for forbidden in ("混合检索测试台", "双库检索测试台"):
        assert forbidden not in html, f"Stale jargon in index.html: {forbidden}"
        assert forbidden not in js, f"Stale jargon in app.js: {forbidden}"
    assert "实时推送" not in js
    assert "Gap Checklist" not in js
    assert "已生成文本派生稿" not in js

    res = _run_js(
        """
        state.overview = {
          theory: { sub_kbs: [] },
          primary: { projects: [{ project: 'village_2026', file_count: 1, sub_kbs: [] }] },
          platform: { os: 'macos', file_manager: 'Finder', trash_name: '废纸篓', mod_key: '⌘' },
          llm: { configured: false },
        };
        state.selectedProject = 'village_2026';

        // 1. renderBrowserGaps: 0 open -> badge-neutral, >0 open -> badge-warn
        state.browserGaps = [];
        renderBrowserGaps();
        const zeroText = $('browser-gap-count').textContent;
        const zeroNeutral = $('browser-gap-count').classList.contains('badge-neutral');
        const zeroWarn = $('browser-gap-count').classList.contains('badge-warn');
        const zeroHidden = $('browser-gap-count').classList.contains('hidden');

        state.browserGaps = [
          { id: 1, title: '补访谈', status: 'open', priority: 'high', kb: 'theory', project: '' },
          { id: 2, title: '补综述', status: 'open', priority: 'medium', kb: 'theory', project: '' },
          { id: 3, title: '已完成', status: 'done', priority: 'low', kb: 'theory', project: '' },
        ];
        renderBrowserGaps();
        const openText = $('browser-gap-count').textContent;
        const openNeutral = $('browser-gap-count').classList.contains('badge-neutral');
        const openWarn = $('browser-gap-count').classList.contains('badge-warn');

        // 2. Nav snapshot & global search workbench title
        const navSearchDesc = describeNavSnapshot({ view: 'search' });
        const gsItems = _buildGlobalSearchItems('制度缝隙').flatItems;
        const workbenchRow = gsItems.find((i) => i.kind === 'workbench');

        // 3. Task dock running label -> '处理中'
        const taskHtml = renderTaskProgressHtml({
          task_id: 't1',
          status: 'running',
          title: '增量同步',
          elapsed_ms: 1500,
          percent: 50,
        });

        // 4. Detail drawer chunks -> '片段 #1' & OCR bar -> humanist copy with title tooltip
        globalThis.fetch = async () => ({
          ok: true,
          status: 200,
          json: async () => ({
            kb: 'theory',
            project: '',
            relative_path: '01_A/scan.pdf',
            source_path: '/kb/01_A/scan.pdf',
            filename: 'scan.pdf',
            title: '扫描村志',
            extension: '.pdf',
            page_count: 12,
            warnings: ['疑似扫描件'],
            derived_text_rel_path: '01_A/scan.oxr.md',
            oxr_derived_rel_path: '01_A/scan.oxr.md',
            preview_kind: 'pdf',
            raw_url: '/api/file/raw?kb=theory&rel_path=01_A%2Fscan.pdf',
            chunks: [
              { chunk_index: 0, location: 'p.1', section: '导论', content: '测试片段一' },
              { chunk_index: 2, location: 'p.3', section: '正文', content: '测试片段三' },
            ],
            chunk_count: 2,
            annotation: {},
          }),
        });
        await openDocDrawer('theory', '', '01_A/scan.pdf');
        const chunksHtml = $('drawer-tab-chunks').innerHTML;
        const oxrBarHtml = $('drawer-oxr-bar').innerHTML;

        // 5. PDF slice modal target location -> Chinese KB labels
        $('modal-body')._q = {
          '#btn-inspect-toc': makeNode(),
          '#modal-slice-form': makeNode('', 'FORM'),
        };
        state.browserScope = { kb: 'theory', project: '', sub_kb: '01_核心理论' };
        openPdfSliceModal();
        const sliceTheoryHtml = $('modal-body').innerHTML;

        state.browserScope = { kb: 'primary', project: 'village_2026', sub_kb: '01_访谈' };
        openPdfSliceModal();
        const slicePrimaryHtml = $('modal-body').innerHTML;

        // 6. Add global gap modal title
        $('modal-body')._q = {
          '#mg-kb': makeNode('', 'SELECT'),
          '#mg-proj': makeNode('', 'SELECT'),
          '#mg-proj-wrap': makeNode(),
          '#mg-sub': makeNode('', 'SELECT'),
          '#modal-gap-form': makeNode('', 'FORM'),
        };
        openAddGlobalGapModal();
        const gapModalTitle = $('modal-title').textContent;

        __out({
          zeroText, zeroNeutral, zeroWarn, zeroHidden,
          openText, openNeutral, openWarn,
          navSearchDesc,
          workbenchTitle: workbenchRow ? workbenchRow.title : '',
          taskHtml,
          chunksHtml,
          oxrBarHtml,
          sliceTheoryHtml,
          slicePrimaryHtml,
          gapModalTitle,
          gapModalHtml: $('modal-body').innerHTML,
          gapListHtml: $('browser-gap-list').innerHTML,
        });
        """,
        tmp_path,
        setup_js=_make_dom_setup_js(),
    )

    assert res["zeroText"] == "0"
    assert res["zeroNeutral"] is True
    assert res["zeroWarn"] is False
    assert res["zeroHidden"] is False
    assert res["openText"] == "2"
    assert res["openWarn"] is True
    assert res["openNeutral"] is False

    assert res["navSearchDesc"] == "文献与资料检索"
    assert res["workbenchTitle"] == "在「文献与资料检索」中检索「制度缝隙」"
    assert "处理中" in res["taskHtml"]
    assert "实时推送" not in res["taskHtml"]

    assert "片段 #1" in res["chunksHtml"]
    assert "片段 #3" in res["chunksHtml"]
    assert "Chunk #" not in res["chunksHtml"]

    assert "✦ 已完成文字识别（原扫描 PDF 保持只读）" in res["oxrBarHtml"]
    assert 'title="派生文本：scan.oxr.md"' in res["oxrBarHtml"]
    assert "<code>scan.oxr.md</code>" not in res["oxrBarHtml"]

    assert "<code>理论文献库 / " in res["sliceTheoryHtml"]
    assert "<code>theory" not in res["sliceTheoryHtml"]
    assert "<code>一手资料库 / " in res["slicePrimaryHtml"]
    assert "<code>primary" not in res["slicePrimaryHtml"]

    assert res["gapModalTitle"] == "记录待补资料缺口"
    assert 'name="priority"' not in res["gapModalHtml"]
    assert "补访谈" in res["gapListHtml"]
    for label in ("优先级", "高优先", "中优先", "低优先"):
        assert label not in html and label not in res["gapModalHtml"] and label not in res["gapListHtml"]


def test_opt04_loading_feedback_browser_and_drawer(tmp_path: Path) -> None:
    """OPT-04 (Principle 6): refreshBrowserView & openDocDrawer provide immediate loading feedback and guard stale races."""
    res = _run_js(
        """
        state.overview = {
          theory: { sub_kbs: [{ sub_kb: '01_A', description: 'A' }, { sub_kb: '02_B', description: 'B' }] },
          primary: { projects: [] },
          platform: { os: 'macos', file_manager: 'Finder', trash_name: '废纸篓', mod_key: '⌘' },
          llm: { configured: false },
        };
        const pending = new Map();
        globalThis.fetch = (url) => new Promise((resolve) => {
          pending.set(url, resolve);
        });
        function resolveUrl(substr, payload, ok = true) {
          for (const [k, fn] of pending.entries()) {
            if (k.includes(substr)) {
              pending.delete(k);
              fn({ ok, status: ok ? 200 : 500, json: async () => payload });
              return;
            }
          }
          throw new Error('Missing pending fetch for ' + substr);
        }

        // Part 1: refreshBrowserView loading state & stale-response guard
        state.browserScope = { kb: 'theory', project: '', sub_kb: '01_A' };
        const pA = refreshBrowserView();
        const loadingOnA = $('browser-table-wrap').classList.contains('is-loading');
        const labelOnA = $('table-count-label').textContent;

        // Switch immediately to B before A resolves
        state.browserScope = { kb: 'theory', project: '', sub_kb: '02_B' };
        const pB = refreshBrowserView();

        // Stale A finishes first -> loading class MUST remain active for B
        resolveUrl('/api/files?kb=theory&project=&sub_kb=01_', { files: [] });
        resolveUrl('/api/gaps?kb=theory&project=&sub_kb=01_', { gaps: [] });
        await pA;
        const stillLoadingAfterStaleA = $('browser-table-wrap').classList.contains('is-loading');

        // Latest B finishes -> loading class removed & count updated
        resolveUrl('/api/files?kb=theory&project=&sub_kb=02_', {
          files: [{ relative_path: '02_B/doc.pdf', title: 'Doc B', filename: 'doc.pdf', extension: '.pdf', tags: [], sync_status: 'synced' }],
        });
        resolveUrl('/api/gaps?kb=theory&project=&sub_kb=02_', { gaps: [] });
        await pB;
        const loadingAfterB = $('browser-table-wrap').classList.contains('is-loading');
        const labelAfterB = $('table-count-label').textContent;

        // Error case -> loading class still cleaned up in finally
        const pErr = refreshBrowserView();
        resolveUrl('/api/files?kb=theory&project=&sub_kb=02_', { error: 'boom' }, false);
        resolveUrl('/api/gaps?kb=theory&project=&sub_kb=02_', { gaps: [] });
        let errCaught = false;
        try { await pErr; } catch { errCaught = true; }
        const loadingAfterErr = $('browser-table-wrap').classList.contains('is-loading');

        // Part 2: openDocDrawer immediate open with filename & placeholder before response arrives
        state.drawerDoc = { title: 'STALE_OLD_DOC' };
        $('drawer-warning').classList.remove('hidden');
        $('drawer-oxr-bar').classList.remove('hidden');
        $('drawer-oxr-bar').innerHTML = 'STALE_OXR';
        $('drawer-ai-summary').innerHTML = 'STALE_SUMMARY';
        $('doc-drawer').classList.add('hidden');
        $('drawer-backdrop').classList.add('hidden');

        const pDraw = openDocDrawer('theory', '', '02_B/big_chronicle.pdf');
        const immediateOpen = !$('doc-drawer').classList.contains('hidden') && !$('drawer-backdrop').classList.contains('hidden');
        const immediateTitle = $('drawer-title').textContent;
        const immediatePreview = $('drawer-tab-preview').innerHTML;
        const immediateChunks = $('drawer-tab-chunks').innerHTML;
        const staleDocCleared = state.drawerDoc === null;
        const staleWarnHidden = $('drawer-warning').classList.contains('hidden');
        const staleOxrCleared = $('drawer-oxr-bar').innerHTML === '';
        const staleSummaryCleared = $('drawer-ai-summary').innerHTML === '';

        resolveUrl('/api/file/preview', {
          kb: 'theory', project: '', relative_path: '02_B/big_chronicle.pdf',
          source_path: '/kb/02_B/big_chronicle.pdf', filename: 'big_chronicle.pdf',
          title: '邓州市志（全本）', extension: '.pdf', preview_kind: 'pdf',
          raw_url: '/api/file/raw?id=1', chunks: [], chunk_count: 0, warnings: [], annotation: {},
        });
        await pDraw;
        const resolvedTitle = $('drawer-title').textContent;
        const resolvedHasIframe = $('drawer-tab-preview').innerHTML.includes('<iframe');

        __out({
          loadingOnA, labelOnA, stillLoadingAfterStaleA, loadingAfterB, labelAfterB, errCaught, loadingAfterErr,
          immediateOpen, immediateTitle, immediatePreview, immediateChunks,
          staleDocCleared, staleWarnHidden, staleOxrCleared, staleSummaryCleared,
          resolvedTitle, resolvedHasIframe,
        });
        """,
        tmp_path,
        setup_js=_make_dom_setup_js(),
    )

    assert res["loadingOnA"] is True
    assert res["labelOnA"] == "加载中…"
    assert res["stillLoadingAfterStaleA"] is True
    assert res["loadingAfterB"] is False
    assert res["labelAfterB"] == "1 / 1 份资料"
    assert res["errCaught"] is True
    assert res["loadingAfterErr"] is False

    assert res["immediateOpen"] is True
    assert res["immediateTitle"] == "big_chronicle.pdf"
    assert "正在加载原文与切片…" in res["immediatePreview"]
    assert "正在加载原文与切片…" in res["immediateChunks"]
    assert res["staleDocCleared"] is True
    assert res["staleWarnHidden"] is True
    assert res["staleOxrCleared"] is True
    assert res["staleSummaryCleared"] is True
    assert res["resolvedTitle"] == "邓州市志（全本）"
    assert res["resolvedHasIframe"] is True


def test_opt05_sse_backoff_and_visibility(tmp_path: Path) -> None:
    """Back off SSE and polling retries, resetting after successful reconnection."""
    res = _run_js(
        """
        let nextTimerId = 1;
        const timers = new Map();
        const scheduledLog = [];
        globalThis.setTimeout = (fn, ms) => {
          const id = nextTimerId++;
          timers.set(id, { id, fn, ms });
          scheduledLog.push({ id, ms });
          return id;
        };
        globalThis.clearTimeout = (id) => {
          timers.delete(id);
        };

        const esInstances = [];
        globalThis.EventSource = class MockEventSource {
          constructor(url) {
            this.url = url;
            this.closed = false;
            esInstances.push(this);
          }
          close() { this.closed = true; }
        };

        const fetchCalls = [];
        let tasksFail = true;
        globalThis.fetch = async (url) => {
          fetchCalls.push(url);
          if (tasksFail) {
            return { ok: false, status: 503, json: async () => ({ error: 'offline' }) };
          }
          return { ok: true, status: 200, json: async () => ({ active: [], recent: [] }) };
        };

        // 1. Start SSE and trigger 6 consecutive errors -> reconnect backoff: 2000, 4000, 8000, 16000, 30000, 30000
        initTaskStream();
        const reconnectDelays = [];
        for (let i = 0; i < 6; i++) {
          const curEs = esInstances[esInstances.length - 1];
          curEs.onerror();
          const rtId = state.tasks.reconnectTimer;
          const t = timers.get(rtId);
          reconnectDelays.push(t.ms);
          timers.delete(rtId);
          t.fn(); // fire reconnect -> creates next EventSource
        }

        // 2. Check fallback poll delays on consecutive failures -> 2000, 4000, 8000, 16000, 30000
        const pollDelays = [];
        for (let i = 0; i < 5; i++) {
          const ptId = state.tasks.pollTimer;
          const pt = timers.get(ptId);
          pollDelays.push(pt.ms);
          timers.delete(ptId);
          await pt.fn();
        }

        // 3. SSE connects (onopen) -> stops fallback poll and resets backoff attempts to 0
        const connectedEs = esInstances[esInstances.length - 1];
        connectedEs.onopen();
        const pollStoppedOnOpen = !state.tasks.pollActive && state.tasks.pollTimer === null;
        const attemptResetOnOpen = state.tasks.reconnectAttempt === 0 && state.tasks.pollAttempt === 0;

        // Disconnect again after healthy connection -> starts fresh at 2000ms
        connectedEs.onerror();
        const freshReconnectDelay = timers.get(state.tasks.reconnectTimer).ms;

        // 4. Page hidden -> pauses both pollTimer and reconnectTimer
        document.hidden = true;
        await dispatchDocEvent('visibilitychange');
        const pausedWhileHidden = state.tasks.pollTimer === null && state.tasks.reconnectTimer === null;

        // 5. Page becomes visible again -> immediately refreshes /api/tasks once & reconnects SSE immediately
        fetchCalls.length = 0;
        tasksFail = false;
        const esCountBeforeVisible = esInstances.length;
        document.hidden = false;
        await dispatchDocEvent('visibilitychange');
        const refreshedOnVisible = fetchCalls.includes('/api/tasks');
        const reconnectedOnVisible = esInstances.length === esCountBeforeVisible + 1;

        __out({
          reconnectDelays,
          pollDelays,
          pollStoppedOnOpen,
          attemptResetOnOpen,
          freshReconnectDelay,
          pausedWhileHidden,
          refreshedOnVisible,
          reconnectedOnVisible,
        });
        """,
        tmp_path,
        setup_js=_make_dom_setup_js(),
    )

    assert res["reconnectDelays"] == [2000, 4000, 8000, 16000, 30000, 30000]
    assert res["pollDelays"] == [2000, 4000, 8000, 16000, 30000]
    assert res["pollStoppedOnOpen"] is True
    assert res["attemptResetOnOpen"] is True
    assert res["freshReconnectDelay"] == 2000
    assert res["pausedWhileHidden"] is True
    assert res["refreshedOnVisible"] is True
    assert res["reconnectedOnVisible"] is True


def test_opt06_inline_svg_favicon_and_defense_in_depth_esc(tmp_path: Path) -> None:
    """OPT-06: index.html has valid inline SVG data-URI favicon; app.js escapes raw_url, confirmLabel, and tooltips."""
    html = INDEX_HTML.read_text(encoding="utf-8")
    js = APP_JS.read_text(encoding="utf-8")

    # 1. Inline SVG favicon in <head>
    head_match = re.search(r"<head>(.*?)</head>", html, re.DOTALL)
    assert head_match, "Missing <head> in index.html"
    icon_match = re.search(
        r'<link\s+rel="icon"\s+type="image/svg\+xml"\s+href="data:image/svg\+xml,([^"]+)"\s*/>',
        head_match.group(1),
    )
    assert icon_match, "Missing inline SVG data-URI <link rel='icon'> in <head>"
    raw_svg = urllib.parse.unquote(icon_match.group(1))
    root = ET.fromstring(raw_svg)
    assert root.tag.endswith("svg")
    # Reuses brand scroll palette
    for color in ("#3b668c", "#b45309", "#0f766e"):
        assert color in raw_svg

    # 2. Static checks in app.js
    assert 'src="${esc(doc.raw_url)}"' in js
    assert "${esc(confirmLabel)}" in js

    # 3. Dynamic XSS defense-in-depth checks under JSC/Node
    res = _run_js(
        """
        const payload = '"><img src=x onerror=alert(1)>';
        state.overview = {
          platform: { os: 'macos', file_manager: 'Finder', trash_name: '废纸篓' + payload, mod_key: '⌘' },
          primary: {
            projects: [
              { project: 'p1', directory: '/tmp/p1', file_count: 1, is_external_mount: false, sub_kbs: [] },
            ],
          },
          theory: { sub_kbs: [] },
          llm: { configured: false },
        };
        globalThis.fetch = async () => ({
          ok: true,
          status: 200,
          json: async () => ({
            kb: 'theory',
            project: '',
            relative_path: 'evil.pdf',
            source_path: '/kb/evil.pdf',
            filename: 'evil.pdf',
            title: '安全测试',
            extension: '.pdf',
            page_count: 1,
            warnings: [],
            derived_text_rel_path: 'dir/' + payload + '.oxr.md',
            oxr_derived_rel_path: 'dir/' + payload + '.oxr.md',
            preview_kind: 'pdf',
            raw_url: '/api/file/raw?p=' + payload,
            chunks: [],
            chunk_count: 0,
            annotation: {},
          }),
        });

        await openDocDrawer('theory', '', 'evil.pdf');
        const iframeHtml = $('drawer-tab-preview').innerHTML;
        const oxrHtml = $('drawer-oxr-bar').innerHTML;

        $('modal-body')._q = { '#modal-delete-project-form': makeNode('', 'FORM') };
        openDeleteProjectModal('p1');
        const deleteModalHtml = $('modal-body').innerHTML;

        // Syntax check of app.js itself
        new Function(__readText(""" + json.dumps(str(APP_JS)) + """));

        __out({ iframeHtml, oxrHtml, deleteModalHtml, syntaxOk: true });
        """,
        tmp_path,
        setup_js=_make_dom_setup_js(),
    )

    assert res["syntaxOk"] is True
    for html_snippet in (res["iframeHtml"], res["oxrHtml"], res["deleteModalHtml"]):
        assert "<img" not in html_snippet, f"Unescaped HTML injection detected: {html_snippet}"
        assert "&quot;&gt;&lt;img" in html_snippet


def test_policy_archives_display_and_filter_as_no_clean(tmp_path: Path) -> None:
    """Policy archives and non-interview files display '无需清洗' and do not leak into 'verified' filter."""
    res = _run_js(
        """
        state.overview = {
          platform: { os: 'macos', file_manager: 'Finder', trash_name: '废纸篓', mod_key: '⌘' },
          primary: {
            projects: [{ project: '江村', read_only: false, sub_kbs: [] }],
          },
          theory: { sub_kbs: [] },
        };
        state.browserScope = { kb: 'primary', project: '江村', sub_kb: '' };
        state.browserFiles = [
          {
            relative_path: '03_政策与档案/农文旅与园区运营/江村研学推介.pdf',
            sub_kb: '03_政策与档案/农文旅与园区运营',
            filename: '江村研学推介.pdf',
            title: '江村研学推介',
            extension: '.pdf',
            material_kind: '',
            clean_status: 'verified',
            sync_status: 'synced',
            has_warning: true,
            warning_kind: '扫描件',
            warnings: ['扫描件无文字层'],
            tags: [],
          },
          {
            relative_path: '03_政策与档案/村志.pdf',
            sub_kb: '03_政策与档案',
            filename: '村志.pdf',
            title: '村志',
            extension: '.pdf',
            material_kind: 'policy',
            clean_status: 'verified',
            sync_status: 'synced',
            has_warning: false,
            warnings: [],
            tags: [],
          },
          {
            relative_path: '02_田野笔记/观察.md',
            sub_kb: '02_田野笔记',
            filename: '观察.md',
            title: '观察',
            extension: '.md',
            material_kind: 'fieldnote',
            clean_status: 'raw',
            sync_status: 'synced',
            has_warning: false,
            warnings: [],
            tags: [],
          },
          {
            relative_path: '01_访谈转录/受访者A.docx',
            sub_kb: '01_访谈转录',
            filename: '受访者A.docx',
            title: '受访者A',
            extension: '.docx',
            material_kind: 'interview',
            clean_status: 'verified',
            sync_status: 'synced',
            has_warning: false,
            warnings: [],
            tags: [],
          },
        ];

        $('filter-clean-status').value = 'all';
        renderFileTable();
        const allHtml = $('file-table-body').innerHTML;

        $('filter-clean-status').value = 'verified';
        renderFileTable();
        const verifiedCount = $('table-count-label').textContent;
        const verifiedHtml = $('file-table-body').innerHTML;

        $('filter-clean-status').value = 'not_needed';
        renderFileTable();
        const noCleanCount = $('table-count-label').textContent;
        const noCleanHtml = $('file-table-body').innerHTML;

        __out({ allHtml, verifiedCount, verifiedHtml, noCleanCount, noCleanHtml });
        """,
        tmp_path,
        setup_js=_make_dom_setup_js(),
    )

    assert res["allHtml"].count("无需清洗") == 3
    assert res["allHtml"].count("已核验") == 1
    assert res["verifiedCount"] == "1 / 4 份资料"
    assert "受访者A" in res["verifiedHtml"]
    assert "江村研学推介" not in res["verifiedHtml"]
    assert "村志" not in res["verifiedHtml"]
    assert res["noCleanCount"] == "3 / 4 份资料"
    assert "江村研学推介" in res["noCleanHtml"]
    assert "村志" in res["noCleanHtml"]
    assert "观察" in res["noCleanHtml"]
    assert "受访者A" not in res["noCleanHtml"]


def test_browser_header_breadcrumb_never_duplicates_title(tmp_path: Path) -> None:
    """Browser header breadcrumb carries only parent context and never repeats the H1 heading."""
    res = _run_js(
        """
        state.overview = {
          platform: { os: 'macos', file_manager: 'Finder', trash_name: '废纸篓', mod_key: '⌘' },
          primary: {
            projects: [{
              project: '江村',
              read_only: false,
              sub_kbs: [
                { sub_kb: '03_政策与档案', description: '红头文件、会议纪要、统计台账与公开档案' },
                { sub_kb: '03_政策与档案/农文旅与园区运营', description: '' },
                { sub_kb: '02_田野笔记', description: '我的自定义田野备注' },
              ],
            }],
          },
          theory: { sub_kbs: [] },
        };
        const cases = [
          ['theory', '', ''],
          ['theory', '', '__root__'],
          ['theory', '', '01_核心理论'],
          ['theory', '', '01_核心理论/片区化发展'],
          ['primary', '江村', ''],
          ['primary', '江村', '__root__'],
          ['primary', '江村', '03_政策与档案'],
          ['primary', '江村', '03_政策与档案/农文旅与园区运营'],
          ['primary', '江村', '02_田野笔记'],
        ];
        globalThis.fetch = async () => ({
          ok: true,
          status: 200,
          json: async () => ({ files: [] }),
        });
        const out = [];
        for (const [kb, project, sub_kb] of cases) {
          state.browserScope = { kb, project, sub_kb };
          await refreshBrowserView({ propagate: false });
          out.push({
            key: `${kb}:${sub_kb}`,
            crumb: $('browser-breadcrumb').textContent,
            title: $('browser-title').textContent,
            desc: $('browser-desc').textContent,
          });
        }
        __out(out);
        """,
        tmp_path,
        setup_js=_make_dom_setup_js(),
    )

    assert res == [
        {"key": "theory:", "crumb": "理论文献库", "title": "全部理论文献", "desc": ""},
        {"key": "theory:__root__", "crumb": "理论文献库", "title": "未归类资料", "desc": ""},
        {"key": "theory:01_核心理论", "crumb": "理论文献库", "title": "核心理论", "desc": ""},
        {"key": "theory:01_核心理论/片区化发展", "crumb": "理论文献库 / 核心理论", "title": "片区化发展", "desc": ""},
        {"key": "primary:", "crumb": "江村", "title": "全部一手资料", "desc": ""},
        {"key": "primary:__root__", "crumb": "江村", "title": "未归类资料", "desc": ""},
        {"key": "primary:03_政策与档案", "crumb": "江村", "title": "政策与档案", "desc": ""},
        {"key": "primary:03_政策与档案/农文旅与园区运营", "crumb": "江村 / 政策与档案", "title": "农文旅与园区运营", "desc": ""},
        {"key": "primary:02_田野笔记", "crumb": "江村", "title": "田野笔记", "desc": "我的自定义田野备注"},
    ]


def test_sync_banner_waits_until_all_notification_tasks_finish(tmp_path: Path) -> None:
    """Pending sync count is surfaced on #btn-sync-all without popping a duplicate #pending-banner."""
    res = _run_js(
        """
        state.overview = {
          summary: { pending_sync_count: 2, warning_count: 0 },
          embedding: { model_name: 'qwen3' },
          reranker: { enabled: false },
          platform: { os: 'macos', file_manager: 'Finder', trash_name: '废纸篓', mod_key: '⌘' },
          primary: { projects: [] },
          theory: { sub_kbs: [] },
        };
        applyTaskSnapshot({ active: [], recent: [] });
        const hiddenWhenPendingOnly = $('pending-banner').classList.contains('hidden');
        const syncTextPending = $('btn-sync-all').textContent;
        const syncHasPending = $('btn-sync-all').classList.contains('has-pending');

        // Warning count > 0 shows top warning banner while keeping pending count on sidebar sync button
        state.overview.summary.warning_count = 1;
        state.overview.theory.warning_count = 1;
        renderSyncBanner();
        const hiddenWhenWarning = $('pending-banner').classList.contains('hidden');
        const warnBtnMode = $('btn-banner-sync').dataset.mode;

        // Pending clears -> sidebar button resets cleanly
        state.overview.summary.pending_sync_count = 0;
        state.overview.summary.warning_count = 0;
        state.overview.theory.warning_count = 0;
        renderSyncBanner();
        const syncTextClean = $('btn-sync-all').textContent;
        const hiddenWhenClean = $('pending-banner').classList.contains('hidden');

        __out({
          hiddenWhenPendingOnly,
          syncTextPending,
          syncHasPending,
          hiddenWhenWarning,
          warnBtnMode,
          syncTextClean,
          hiddenWhenClean,
        });
        """,
        tmp_path,
        setup_js=_make_dom_setup_js(),
    )

    assert res == {
        "hiddenWhenPendingOnly": True,
        "syncTextPending": "立即增量同步双库 (2)",
        "syncHasPending": True,
        "hiddenWhenWarning": False,
        "warnBtnMode": "warning",
        "syncTextClean": "立即增量同步双库",
        "hiddenWhenClean": True,
    }


def test_sidebar_subkb_collapse_expand_and_auto_expand(tmp_path: Path) -> None:
    """Sidebar sub-KBs with children default to collapsed, persist expanded state, and auto-expand ancestors on navigate."""
    res = _run_js(
        """
        state.overview = {
          theory: {
            file_count: 10,
            root_file_count: 0,
            sub_kbs: [
              { sub_kb: '01_核心理论', parent: '', name: '01_核心理论', depth: 1, file_count: 10 },
              { sub_kb: '01_核心理论/片区化发展', parent: '01_核心理论', name: '片区化发展', depth: 2, file_count: 10 },
            ],
          },
          primary: {
            projects: [
              {
                project: 'jiangcun',
                file_count: 144,
                root_file_count: 0,
                sub_kbs: [
                  { sub_kb: '01_访谈转录', parent: '', name: '01_访谈转录', depth: 1, file_count: 68 },
                  { sub_kb: '03_政策与档案', parent: '', name: '03_政策与档案', depth: 1, file_count: 69 },
                  { sub_kb: '03_政策与档案/农文旅与园区运营', parent: '03_政策与档案', name: '农文旅与园区运营', depth: 2, file_count: 12 },
                  { sub_kb: '03_政策与档案/村委综合与申报', parent: '03_政策与档案', name: '村委综合与申报', depth: 2, file_count: 31 },
                  { sub_kb: '03_政策与档案/村志与变迁史料', parent: '03_政策与档案', name: '村志与变迁史料', depth: 2, file_count: 12 },
                  { sub_kb: '03_政策与档案/江村历史与研究文献', parent: '03_政策与档案', name: '江村历史与研究文献', depth: 2, file_count: 12 },
                  { sub_kb: '03_政策与档案/村志与变迁史料/深层', parent: '03_政策与档案/村志与变迁史料', name: '深层', depth: 3, file_count: 2 },
                ],
              },
            ],
          },
        };
        state.selectedProject = 'jiangcun';
        state.activeView = 'browser';
        state.browserScope = { kb: 'primary', project: 'jiangcun', sub_kb: '' };

        // Default state: all collapsible parents start collapsed
        renderSidebar();
        const defaultHtml = $('primary-tree').innerHTML;
        const defaultParentCollapsed = defaultHtml.includes('data-toggle-sub="03_政策与档案" aria-expanded="false"');
        const leafHasNoCaret = !defaultHtml.includes('data-toggle-sub="01_访谈转录"');
        const defaultChildrenHidden = !defaultHtml.includes('data-sub="03_政策与档案/农文旅与园区运营"')
          && !defaultHtml.includes('data-sub="03_政策与档案/村志与变迁史料/深层"');
        const defaultTheoryCollapsed = !$('theory-tree').innerHTML.includes('data-sub="01_核心理论/片区化发展"');

        // Expand 政策与档案 -> depth-2 shown, depth-3 still collapsed until its own parent expands
        toggleSubKbCollapse('primary', 'jiangcun', '03_政策与档案');
        const expandedHtml = $('primary-tree').innerHTML;
        const hasParentCaretExpanded = expandedHtml.includes('data-toggle-sub="03_政策与档案" aria-expanded="true"');
        const childVisibleExpanded = expandedHtml.includes('data-sub="03_政策与档案/农文旅与园区运营"')
          && !expandedHtml.includes('data-sub="03_政策与档案/村志与变迁史料/深层"');
        const saved = JSON.parse(localStorage.getItem(EXPANDED_SUBKBS_KEY) || '[]');
        const persisted = saved.includes('primary:jiangcun:03_政策与档案');

        // Collapse again -> hidden and removed from localStorage
        toggleSubKbCollapse('primary', 'jiangcun', '03_政策与档案');
        const recollapsedHtml = $('primary-tree').innerHTML;
        const recollapsedHidden = !recollapsedHtml.includes('data-sub="03_政策与档案/农文旅与园区运营"');
        const savedAfterCollapse = JSON.parse(localStorage.getItem(EXPANDED_SUBKBS_KEY) || '[]');

        // Auto-expand all ancestors when navigating directly to a depth-3 child
        expandSubKbAncestors('primary', 'jiangcun', '03_政策与档案/村志与变迁史料/深层');
        renderSidebar();
        const reopenedHtml = $('primary-tree').innerHTML;
        const reopenedVisible = reopenedHtml.includes('data-sub="03_政策与档案/村志与变迁史料/深层"')
          && reopenedHtml.includes('data-toggle-sub="03_政策与档案" aria-expanded="true"')
          && reopenedHtml.includes('data-toggle-sub="03_政策与档案/村志与变迁史料" aria-expanded="true"');
        const savedAfterAutoExpand = JSON.parse(localStorage.getItem(EXPANDED_SUBKBS_KEY) || '[]');

        __out({
          defaultParentCollapsed,
          leafHasNoCaret,
          defaultChildrenHidden,
          defaultTheoryCollapsed,
          hasParentCaretExpanded,
          childVisibleExpanded,
          persisted,
          recollapsedHidden,
          savedAfterCollapse,
          reopenedVisible,
          savedAfterAutoExpand,
        });
        """,
        tmp_path,
        setup_js=_make_dom_setup_js(),
    )

    assert res == {
        "defaultParentCollapsed": True,
        "leafHasNoCaret": True,
        "defaultChildrenHidden": True,
        "defaultTheoryCollapsed": True,
        "hasParentCaretExpanded": True,
        "childVisibleExpanded": True,
        "persisted": True,
        "recollapsedHidden": True,
        "savedAfterCollapse": [],
        "reopenedVisible": True,
        "savedAfterAutoExpand": [
            "primary:jiangcun:03_政策与档案",
            "primary:jiangcun:03_政策与档案/村志与变迁史料",
        ],
    }


def test_drawer_fullscreen_button_merge_and_layered_escape(tmp_path: Path) -> None:
    """Drawer header merges system-open & wide toggle into fullscreen reading; Esc peels find -> fullscreen -> drawer."""
    html = INDEX_HTML.read_text(encoding="utf-8")
    assert 'id="btn-drawer-fullscreen"' in html
    assert 'id="btn-drawer-open"' not in html
    assert 'id="btn-drawer-expand"' not in html
    assert 'id="btn-inspector-open"' in html
    assert 'id="btn-inspector-reveal"' in html
    assert 'id="btn-inspector-collapse"' in html
    assert 'id="fs-esc-hint"' in html
    assert 'id="reading-note-panel"' in html
    assert 'id="ann-reading-note"' in html
    assert 'id="btn-insert-note-page"' in html
    assert 'id="reading-note-status"' in html
    assert "/assets/reader.css" in html
    assert "/assets/reader.js" in html

    # Real reader controls, layout and keyboard behavior run in browser_reader_e2e.
    # Desktop wrappers open full-screen (macOS native green-button Space) / maximized (Windows)
    macos_src = (ROOT_DIR / "scripts/PaperRAGDesktop.m").read_text(encoding="utf-8")
    win_src = (ROOT_DIR / "scripts/PaperRAGDesktop.cs").read_text(encoding="utf-8")
    assert "toggleFullScreen:" in macos_src and "enteredInitialFullScreen" in macos_src
    assert "FormWindowState.Maximized" in win_src

    res = _run_js(
        """
        wireEvents();
        let findOpen = true;
        let destroyedCount = 0;
        let lastFsState = null;
        window.PaperReader = {
          isActivePdf: () => true,
          isFindOpen: () => findOpen,
          closeFind: () => { const was = findOpen; findOpen = false; return was; },
          setFullscreenState: (fs, ins) => { lastFsState = { fs, ins }; },
          destroy: () => { destroyedCount += 1; },
          relayout: () => {},
        };

        state.drawerDoc = { kb: 'theory', project: '', relative_path: '01_A/demo.pdf', preview_kind: 'pdf', title: 'demo' };
        state.drawerActiveTab = 'preview';
        $('notification-center').classList.add('hidden');
        $('modal-backdrop').classList.add('hidden');
        $('doc-drawer').classList.remove('hidden');
        $('drawer-backdrop').classList.remove('hidden');

        // Normal PDF preview hides header fullscreen button (PDF toolbar holds it next to Find)
        syncDocFullscreenUi();
        const headerFsHiddenOnPdf = $('btn-drawer-fullscreen').classList.contains('hidden');

        // Enter fullscreen reading
        setDocFullscreen(true);
        const enteredFs = state.drawerFullscreen && $('doc-drawer').classList.contains('fullscreen');
        const escHintShownOnEnter = !$('fs-esc-hint').classList.contains('hidden');
        toggleDocInspector();
        const inspectorOpened = state.drawerInspectorOpen && $('doc-drawer').classList.contains('inspector-open');

        // Top-right collapse button inside inspector folds sidebar immediately
        $('btn-inspector-collapse').dispatchEvent('click');
        const collapsedViaBtn = !state.drawerInspectorOpen && !$('doc-drawer').classList.contains('inspector-open');
        toggleDocInspector();

        // Esc #1: closes find bar first, stays in fullscreen
        await dispatchDocEvent('keydown', { key: 'Escape', target: { tagName: 'BODY' }, preventDefault() {} });
        const afterEsc1 = { findOpen, fs: state.drawerFullscreen, drawerOpen: !$('doc-drawer').classList.contains('hidden') };

        // Esc #2: exits fullscreen & closes inspector, hides Esc hint, keeps drawer open
        await dispatchDocEvent('keydown', { key: 'Escape', target: { tagName: 'BODY' }, preventDefault() {} });
        const afterEsc2 = {
          fs: state.drawerFullscreen,
          ins: state.drawerInspectorOpen,
          drawerOpen: !$('doc-drawer').classList.contains('hidden'),
          escHintHiddenOnExit: $('fs-esc-hint').classList.contains('hidden'),
        };

        // Esc #3: closes drawer and destroys reader
        await dispatchDocEvent('keydown', { key: 'Escape', target: { tagName: 'BODY' }, preventDefault() {} });
        const afterEsc3 = { drawerClosed: $('doc-drawer').classList.contains('hidden'), destroyedCount, docCleared: state.drawerDoc === null };

        __out({ headerFsHiddenOnPdf, enteredFs, escHintShownOnEnter, inspectorOpened, collapsedViaBtn, lastFsState, afterEsc1, afterEsc2, afterEsc3 });
        """,
        tmp_path,
        setup_js=_make_dom_setup_js(),
    )

    assert res["headerFsHiddenOnPdf"] is True
    assert res["enteredFs"] is True
    assert res["escHintShownOnEnter"] is True
    assert res["inspectorOpened"] is True
    assert res["collapsedViaBtn"] is True
    assert res["afterEsc1"] == {"findOpen": False, "fs": True, "drawerOpen": True}
    assert res["afterEsc2"] == {"fs": False, "ins": False, "drawerOpen": True, "escHintHiddenOnExit": True}
    assert res["afterEsc3"] == {"drawerClosed": True, "destroyedCount": 1, "docCleared": True}


def test_fullscreen_click_outside_sidebar_collapse(tmp_path: Path) -> None:
    """Exercise Studio's outside-click handler, including drag and modal guards."""
    res = _run_js(
        """
        wireEvents();
        let outlineOpen = false;
        window.PaperReader = {
          isActivePdf: () => true,
          isOutlineOpen: () => outlineOpen,
          setOutlineOpen: (open) => { outlineOpen = Boolean(open); },
          setFullscreenState() {},
          relayout() {},
        };
        state.drawerDoc = { kb: 'theory', project: '', relative_path: '01_A/demo.pdf', preview_kind: 'pdf', title: 'demo' };
        state.drawerActiveTab = 'preview';
        $('notification-center').classList.add('hidden');
        $('modal-backdrop').classList.add('hidden');
        $('doc-drawer').classList.remove('hidden');
        $('drawer-backdrop').classList.remove('hidden');

        setDocFullscreen(true);

        setDocInspector(true);
        const mkTarget = (matchedSelectors = []) => ({
          tagName: 'DIV',
          closest: (sel) => {
            const parts = sel.split(',').map((s) => s.trim());
            return parts.some((p) => matchedSelectors.includes(p)) ? {} : null;
          },
        });

        // Click INSIDE right inspector does NOT collapse it
        const insideInspector = mkTarget(['.drawer-inspector']);
        await dispatchDocEvent('pointerdown', { target: insideInspector, clientX: 900, clientY: 300 });
        await dispatchDocEvent('click', { target: insideInspector, clientX: 900, clientY: 300, detail: 1 });
        const stayOpenInsideRight = state.drawerInspectorOpen;

        // Dragging (e.g. text selection > 5px) on reading stage does NOT collapse inspector
        const stageTarget = mkTarget(['.pr-stage']);
        await dispatchDocEvent('pointerdown', { target: stageTarget, clientX: 300, clientY: 300 });
        await dispatchDocEvent('click', { target: stageTarget, clientX: 420, clientY: 300, detail: 1 });
        const stayOpenAfterDrag = state.drawerInspectorOpen;

        // Click on reading stage outside inspector collapses right inspector
        await dispatchDocEvent('pointerdown', { target: stageTarget, clientX: 300, clientY: 300 });
        await dispatchDocEvent('click', { target: stageTarget, clientX: 301, clientY: 300, detail: 1 });
        const closedRightOnOutsideClick = !state.drawerInspectorOpen;

        // Open left outline, click inside outline stays open, click on reading stage collapses it
        window.PaperReader.setOutlineOpen(true);
        const insideOutline = mkTarget(['.pr-outline-pane']);
        await dispatchDocEvent('pointerdown', { target: insideOutline, clientX: 80, clientY: 200 });
        await dispatchDocEvent('click', { target: insideOutline, clientX: 80, clientY: 200, detail: 1 });
        const stayOpenInsideLeft = outlineOpen;

        await dispatchDocEvent('pointerdown', { target: stageTarget, clientX: 500, clientY: 300 });
        await dispatchDocEvent('click', { target: stageTarget, clientX: 500, clientY: 300, detail: 1 });
        const closedLeftOnOutsideClick = !outlineOpen;

        // Click on toggle button itself is ignored by outside-click listener (no double-toggle)
        setDocInspector(true);
        const toggleBtn = mkTarget(['[data-pr-action="inspector"]']);
        await dispatchDocEvent('pointerdown', { target: toggleBtn, clientX: 1100, clientY: 20 });
        await dispatchDocEvent('click', { target: toggleBtn, clientX: 1100, clientY: 20, detail: 1 });
        const ignoredOwnToggle = state.drawerInspectorOpen;

        // Click while a modal is open on top does NOT collapse sidebar behind modal
        $('modal-backdrop').classList.remove('hidden');
        await dispatchDocEvent('pointerdown', { target: stageTarget, clientX: 500, clientY: 300 });
        await dispatchDocEvent('click', { target: stageTarget, clientX: 500, clientY: 300, detail: 1 });
        const ignoredWhileModalOpen = state.drawerInspectorOpen;
        $('modal-backdrop').classList.add('hidden');

        __out({
          stayOpenInsideRight,
          stayOpenAfterDrag,
          closedRightOnOutsideClick,
          stayOpenInsideLeft,
          closedLeftOnOutsideClick,
          ignoredOwnToggle,
          ignoredWhileModalOpen,
        });
        """,
        tmp_path,
        setup_js=_make_dom_setup_js(),
    )

    assert res == {
        "stayOpenInsideRight": True,
        "stayOpenAfterDrag": True,
        "closedRightOnOutsideClick": True,
        "stayOpenInsideLeft": True,
        "closedLeftOnOutsideClick": True,
        "ignoredOwnToggle": True,
        "ignoredWhileModalOpen": True,
    }


def test_task_dock_orders_queued_above_running_newest_first(tmp_path: Path) -> None:
    """Notification center stacks newer queued tasks above earlier running tasks and shows cancel-queue action."""
    res = _run_js(
        (APP_JS.parent / "transcription.js").read_text(encoding="utf-8") + """
        const snapshot = {
          active: [
            {
              task_id: 'q1', kind: 'transcription', title: '整段转写 · 访谈B',
              status: 'running', stage: 'queued', stage_label: '排队等待中',
              started_at: '2026-12-23T12:01:00Z', updated_at: '2026-12-23T12:01:00Z',
              meta: { project: '江村', queued: true },
            },
            {
              task_id: 'r1', kind: 'transcription', title: '整段转写 · 访谈A',
              status: 'running', stage: 'transcription', stage_label: '千问正在转写', percent: 45,
              started_at: '2026-12-23T12:00:00Z', updated_at: '2026-12-23T12:00:10Z',
              meta: { project: '江村', queued: false },
            },
            {
              task_id: 'q2', kind: 'transcription', title: '整段转写 · 访谈C',
              status: 'running', stage: 'queued', stage_label: '排队等待中',
              started_at: '2026-12-23T12:02:00Z', updated_at: '2026-12-23T12:02:00Z',
              meta: { project: '江村', queued: true },
            },
          ],
          recent: [],
        };
        const dock = $('task-dock');
        applyTaskSnapshot(snapshot);
        const html = dock.innerHTML;
        let writes = 0;
        Object.defineProperty(dock, "innerHTML", {
          get: () => html, set: () => { writes += 1; }
        });
        applyTaskSnapshot(JSON.parse(JSON.stringify(snapshot)));
        const posA = html.indexOf('访谈A');
        const posB = html.indexOf('访谈B');
        const posC = html.indexOf('访谈C');
        __out({
          redrawsOnRepeat: writes,
          hasHeader: html.includes('1 项进行中 · 2 项排队中'),
          stackedOrder: posC > 0 && posC < posB && posB < posA,
          cancelBtnCount: (html.match(/取消排队/g) || []).length,
        });
        """,
        tmp_path,
        setup_js=_make_dom_setup_js(),
    )

    assert res == {"redrawsOnRepeat": 0, "hasHeader": True, "stackedOrder": True, "cancelBtnCount": 2}


def test_file_table_deduplicates_material_kind_badge_and_transcript_readable_preview(tmp_path: Path) -> None:
    """No duplicate '访谈转录' badge under title when folder or filename already names it; readable preview UI present."""
    res = _run_js(
        """
        state.overview = {
          platform: { os: 'macos', file_manager: 'Finder', trash_name: '废纸篓', mod_key: '⌘' },
          primary: { projects: [{ project: '江村', read_only: false, sub_kbs: [] }] },
          theory: { sub_kbs: [] },
        };
        state.browserFiles = [
          {
            relative_path: '01_访谈转录/周培泉 · 转录稿.json',
            sub_kb: '01_访谈转录',
            filename: '周培泉 · 转录稿.json',
            title: '周培泉 · 转录稿',
            extension: '.json',
            material_kind: 'interview',
            clean_status: 'raw',
            sync_status: 'synced',
            has_warning: false,
            warnings: [],
            tags: [],
          },
          {
            relative_path: '02_田野笔记/观察.md',
            sub_kb: '02_田野笔记',
            filename: '观察.md',
            title: '观察',
            extension: '.md',
            material_kind: 'fieldnote',
            clean_status: 'raw',
            sync_status: 'synced',
            has_warning: false,
            warnings: [],
            tags: [],
          },
          {
            relative_path: '03_政策与档案/村志.pdf',
            sub_kb: '03_政策与档案',
            filename: '村志.pdf',
            title: '村志',
            extension: '.pdf',
            material_kind: 'policy',
            clean_status: 'verified',
            sync_status: 'synced',
            has_warning: false,
            warnings: [],
            tags: [],
          },
          {
            relative_path: '04_反例与冲突材料/老李访谈.docx',
            sub_kb: '04_反例与冲突材料',
            filename: '老李访谈.docx',
            title: '老李访谈',
            extension: '.docx',
            material_kind: 'interview',
            clean_status: 'raw',
            sync_status: 'synced',
            has_warning: false,
            warnings: [],
            tags: [],
          },
        ];

        // 1. All-files view: '周培泉 · 转录稿' should only show '访谈转录' ONCE (in the sub_kb column, not under title)
        state.browserScope = { kb: 'primary', project: '江村', sub_kb: '' };
        renderFileTable();
        const allHtml = $('file-table-body').innerHTML;
        const rowsAll = allHtml.split('<tr ').slice(1);
        const rowZhouAll = rowsAll.find((r) => r.includes('周培泉')) || '';
        const rowNoteAll = rowsAll.find((r) => r.includes('观察')) || '';
        const rowPolicyAll = rowsAll.find((r) => r.includes('村志')) || '';
        const rowLiAll = rowsAll.find((r) => r.includes('老李访谈')) || '';

        // 2. Specific '01_访谈转录' folder view: '访谈转录' should appear ZERO times inside row
        state.browserScope = { kb: 'primary', project: '江村', sub_kb: '01_访谈转录' };
        state.browserFiles = [state.browserFiles[0]];
        renderFileTable();
        const subHtml = $('file-table-body').innerHTML;

        __out({
          zhouAllCount: (rowZhouAll.match(/>访谈转录</g) || []).length,
          noteAllCount: (rowNoteAll.match(/>田野笔记</g) || []).length,
          policyHasBadge: rowPolicyAll.includes('>政策文件<'),
          liCrossFolderHasBadge: rowLiAll.includes('>访谈转录<'),
          zhouSubCount: (subHtml.match(/>访谈转录</g) || []).length,
        });
        """,
        tmp_path,
        setup_js=_make_dom_setup_js(),
    )

    assert res == {
        "zhouAllCount": 1,
        "noteAllCount": 1,
        "policyHasBadge": True,
        "liCrossFolderHasBadge": True,
        "zhouSubCount": 0,
    }

    review_js = (APP_JS.parent / "review.js").read_text(encoding="utf-8")
    assert "attachBoundAudio" in review_js
    assert "/api/transcription/bound-audio?" in review_js
    assert "/api/transcription/bind-audio" in review_js
    assert "/api/transcription/unbind-audio" in review_js
    app_js = APP_JS.read_text(encoding="utf-8")
    assert "data-toggle-transcript-edition" not in app_js
    assert "当前展示易读整理稿" not in app_js


def test_cleaning_workbench_actions_available() -> None:
    """Check for the actions used by the menu and keyboard scenarios."""
    html = (APP_JS.parent / "index.html").read_text(encoding="utf-8")
    cleaning_sec = html.split('id="view-cleaning"', 1)[1].split("</header>", 1)[0]
    assert 'id="review-files-toggle"' not in cleaning_sec
    assert 'id="review-glossary"' in cleaning_sec
    assert 'id="review-more-btn"' in cleaning_sec
    assert 'id="review-more-menu"' in cleaning_sec
    assert 'id="review-transcribe"' in cleaning_sec
    for action in ("import", "export", "classify", "consistency", "privacy", "evaluate", "start", "history"):
        assert f'id="review-{action}"' in cleaning_sec


def test_review_and_snapshot_controls() -> None:
    """Keep the workbench actions connected and the embedded web snapshot isolated."""
    web = APP_JS.parent
    app = APP_JS.read_text(encoding="utf-8")
    html = INDEX_HTML.read_text(encoding="utf-8")
    review = (web / "review.js").read_text(encoding="utf-8")
    for action in ("rename", "delete"):
        assert f'id="btn-{action}-subkb"' in html
    assert 'data-toggle-snapshot-embed' in app and 'sandbox=""' in app
    assert "一手资料清洗 → 开始清洗" not in review


def test_browser_file_table_multi_mode_sorting(tmp_path: Path) -> None:
    """Browser table supports multi-mode sorting via dropdown and header clicks with empty values sunk to bottom and per-KB persistence."""
    html = (APP_JS.parent / "index.html").read_text(encoding="utf-8")
    assert 'id="filter-sort"' in html
    assert 'data-sort-col="title"' in html
    assert 'data-sort-col="year"' in html
    assert 'data-sort-col="author"' in html
    assert 'data-sort-col="clean"' in html
    assert 'id="th-author-label"' in html

    res = _run_js(
        """
        state.overview = {
          theory: { sub_kbs: [] },
          primary: { projects: [{ project: '江村', read_only: false, sub_kbs: [] }] },
          local_ocr: { available: true },
        };
        state.browserScope = { kb: 'theory', project: '', sub_kb: '' };
        state.browserFiles = [
          {
            relative_path: '01_核心理论/b.pdf', sub_kb: '01_核心理论', filename: 'b.pdf',
            title: '访谈10', extension: '.pdf', year_or_date: '2024-03-01', author: '张静',
            mtime: 200, sync_status: 'synced', has_warning: false, warnings: [], tags: [],
          },
          {
            relative_path: '01_核心理论/a.pdf', sub_kb: '01_核心理论', filename: 'a.pdf',
            title: '访谈2', extension: '.pdf', year_or_date: '', author: '',
            mtime: 300, sync_status: 'synced', has_warning: false, warnings: [], tags: [],
          },
          {
            relative_path: '02_议题综述/c.pdf', sub_kb: '02_议题综述', filename: 'c.pdf',
            title: 'EOD 协同', extension: '.pdf', year_or_date: '2026', author: '陈锋',
            mtime: 100, sync_status: 'synced', has_warning: false, warnings: [], tags: [],
          },
          {
            relative_path: '02_议题综述/d.pdf', sub_kb: '02_议题综述', filename: 'd.pdf',
            title: '阳澄湖治理', extension: '.pdf', year_or_date: '2024年11月', author: '王诗钠',
            mtime: 400, sync_status: 'synced', has_warning: false, warnings: [], tags: [],
          },
        ];

        const titlesFromTbody = () => {
          const html = $('file-table-body').innerHTML;
          return [...html.matchAll(/data-rel="([^"]+)"/g)].map((m) => m[1]);
        };

        setBrowserSort('year_desc');
        const yearDesc = titlesFromTbody();
        setBrowserSort('year_asc');
        const yearAsc = titlesFromTbody();
        setBrowserSort('title_asc');
        const titleAsc = titlesFromTbody();
        setBrowserSort('author_asc');
        const authorAsc = titlesFromTbody();
        setBrowserSort('mtime_desc');
        const mtimeDesc = titlesFromTbody();

        // Column toggle cycle on year: year_desc -> year_asc -> default
        setBrowserSort('default');
        toggleBrowserSortColumn('year');
        const cyc1 = state.browserSort.theory;
        toggleBrowserSortColumn('year');
        const cyc2 = state.browserSort.theory;
        toggleBrowserSortColumn('year');
        const cyc3 = state.browserSort.theory;

        // Primary KB clean_status sort puts policy/not_needed at bottom in both directions
        state.browserScope = { kb: 'primary', project: '江村', sub_kb: '' };
        state.browserFiles = [
          {
            relative_path: '03_政策与档案/policy.pdf', sub_kb: '03_政策与档案', filename: 'policy.pdf',
            title: '政策文件', extension: '.pdf', year_or_date: '2025', author: '',
            clean_status: 'verified', material_kind: 'policy', mtime: 10, sync_status: 'synced', has_warning: false, warnings: [], tags: [],
          },
          {
            relative_path: '01_访谈转录/v.json', sub_kb: '01_访谈转录', filename: 'v.json',
            title: '已核访谈', extension: '.json', year_or_date: '2025', author: '甲',
            clean_status: 'verified', material_kind: 'interview', mtime: 20, sync_status: 'synced', has_warning: false, warnings: [], tags: [],
          },
          {
            relative_path: '01_访谈转录/r.json', sub_kb: '01_访谈转录', filename: 'r.json',
            title: '未洗访谈', extension: '.json', year_or_date: '2025', author: '乙',
            clean_status: 'raw', material_kind: 'interview', mtime: 30, sync_status: 'synced', has_warning: false, warnings: [], tags: [],
          },
        ];
        setBrowserSort('clean_asc');
        const cleanAsc = titlesFromTbody();
        setBrowserSort('clean_desc');
        const cleanDesc = titlesFromTbody();
        const sortOptsHtml = $('filter-sort').innerHTML;

        __out({
          yearDesc,
          yearAsc,
          titleAsc,
          authorAsc,
          mtimeDesc,
          cycle: [cyc1, cyc2, cyc3],
          cleanAsc,
          cleanDesc,
          persisted: JSON.parse(localStorage.getItem(SAVED_SORT_KEY)),
          hasHiddenOption: sortOptsHtml.includes('class="hidden"'),
          hasCleanOptInPrimary: sortOptsHtml.includes('clean_asc'),
        });
        """,
        tmp_path,
        setup_js=_make_dom_setup_js(),
    )

    # Empty year_or_date ('01_核心理论/a.pdf') sinks to bottom in BOTH desc and asc
    assert res["yearDesc"] == [
        "02_议题综述/c.pdf",
        "02_议题综述/d.pdf",
        "01_核心理论/b.pdf",
        "01_核心理论/a.pdf",
    ]
    assert res["yearAsc"] == [
        "01_核心理论/b.pdf",
        "02_议题综述/d.pdf",
        "02_议题综述/c.pdf",
        "01_核心理论/a.pdf",
    ]
    # Natural numeric zh-CN order puts '访谈2' before '访谈10'
    assert res["titleAsc"].index("01_核心理论/a.pdf") < res["titleAsc"].index("01_核心理论/b.pdf")
    # Empty author sinks to bottom
    assert res["authorAsc"][-1] == "01_核心理论/a.pdf"
    # mtime desc: 400 -> 300 -> 200 -> 100
    assert res["mtimeDesc"] == [
        "02_议题综述/d.pdf",
        "01_核心理论/a.pdf",
        "01_核心理论/b.pdf",
        "02_议题综述/c.pdf",
    ]
    assert res["cycle"] == ["year_desc", "year_asc", "default"]
    assert res["cleanAsc"] == [
        "01_访谈转录/r.json",
        "01_访谈转录/v.json",
        "03_政策与档案/policy.pdf",
    ]
    assert res["cleanDesc"] == [
        "01_访谈转录/v.json",
        "01_访谈转录/r.json",
        "03_政策与档案/policy.pdf",
    ]
    assert res["persisted"]["primary"] == "clean_desc"
    assert res["hasHiddenOption"] is False
    assert res["hasCleanOptInPrimary"] is True


def test_fullscreen_reading_position_memory_pdf_and_text(tmp_path: Path) -> None:
    """Fullscreen reader remembers last PDF page and text scroll position across reopens while honoring explicit search hits and guarding unready loads."""
    res = _run_js(
        """
        const putCalls = [];
        let serverPos = null;
        let mountedInitialPages = [];
        let lastMountOpts = null;
        let fakeReaderState = { kind: 'pdf', page: 1, totalPages: 40, ready: true };

        window.PaperReader = {
          mountPdf(pane, doc, opts) {
            mountedInitialPages.push(opts.initialPage);
            lastMountOpts = opts;
            fakeReaderState = { kind: 'pdf', page: opts.initialPage, totalPages: 40, ready: true };
          },
          mountTextFullscreenBar() { return null; },
          cleanupTextMode() {},
          destroy() {},
          isActivePdf() { return true; },
          getReadingState() { return fakeReaderState; },
          setFullscreenState() {},
          setOutlineOpen() {},
          relayout() {},
        };

        globalThis.fetch = async (url, init) => {
          if (String(url).startsWith('/api/annotations') && init?.method === 'PUT') {
            const body = JSON.parse(init.body);
            if (init.headers["X-PaperRAG-Library"] !== "reader-test") throw Error("wrong library");
            putCalls.push({ body, keepalive: Boolean(init.keepalive) });
            if (body.reading_position && body.reading_position.page) {
              serverPos = body.reading_position;
            } else if (body.reading_position && body.reading_position.scroll) {
              serverPos = body.reading_position;
            } else if (body.reading_position && Object.keys(body.reading_position).length === 0) {
              serverPos = null;
            }
            return { ok: true, status: 200, json: async () => ({ ok: true }) };
          }
          if (String(url).startsWith('/api/file/preview')) {
            const isText = String(url).includes('notes.docx');
            const doc = isText
              ? {
                  kb: 'theory', project: '', relative_path: '01_核心理论/notes.docx',
                  filename: 'notes.docx', title: '田野笔记', extension: '.docx',
                  source_path: '/tmp/notes.docx', preview_kind: 'text',
                  preview_text: 'A\\n'.repeat(200), preview_truncated: false,
                  chunks: [], chunk_count: 0, warnings: [],
                  annotation: { reading_position: serverPos },
                }
              : {
                  kb: 'theory', project: '', relative_path: '01_核心理论/paper.pdf',
                  filename: 'paper.pdf', title: '长论文', extension: '.pdf',
                  source_path: '/tmp/paper.pdf', preview_kind: 'pdf',
                  raw_url: '/api/file/raw?kb=theory&rel_path=01_%E6%A0%B8%E5%BF%83%E7%90%86%E8%AE%BA%2Fpaper.pdf',
                  page_count: 40, chunks: [], chunk_count: 0, warnings: [],
                  annotation: { reading_position: serverPos },
                };
            return { ok: true, status: 200, json: async () => doc };
          }
          return { ok: true, status: 200, json: async () => ({ ok: true }) };
        };

        // 1. Open PDF -> enter fullscreen -> turn to page 17 -> exit fullscreen -> close
        await openDocDrawer('theory', '', '01_核心理论/paper.pdf');
        setDocFullscreen(true);
        fakeReaderState.page = 17;
        lastMountOpts.onPageChange(17, 40, '17', { ready: true, source: 'user' });
        setDocFullscreen(false);
        closeDocDrawer();

        const putAfterFsExit = putCalls.length ? putCalls[putCalls.length - 1] : null;

        // 2. Reopen PDF normally -> restores to page 17, fullscreen hint shows page 17 ONCE
        await openDocDrawer('theory', '', '01_核心理论/paper.pdf');
        setDocFullscreen(true);
        const hintFirst = $('fs-esc-hint').innerHTML;
        setDocFullscreen(false);
        setDocFullscreen(true);
        const hintSecond = $('fs-esc-hint').innerHTML;
        setDocFullscreen(false);

        // 3. Guard unready PDF load: closing while ready=false must NOT overwrite page 17 with page 1
        fakeReaderState = { kind: 'pdf', page: 1, totalPages: 0, ready: false };
        closeDocDrawer();
        const localAfterUnreadyClose = readLocalReadingPos('theory||01_核心理论/paper.pdf');

        // 4. Opening from explicit search hit (page 5) honors page 5 and does NOT overwrite saved page 17 when closed without fullscreen
        await openDocDrawer('theory', '', '01_核心理论/paper.pdf', 'preview', 5);
        closeDocDrawer();
        const localAfterHitClose = readLocalReadingPos('theory||01_核心理论/paper.pdf');

        // 5. Text/Word doc fullscreen scroll memory
        serverPos = null;
        await openDocDrawer('theory', '', '01_核心理论/notes.docx');
        const prevPane = $('drawer-tab-preview');
        prevPane.scrollHeight = 1000;
        prevPane.clientHeight = 200;
        setDocFullscreen(true);
        prevPane.scrollTop = 400; // 0.5 ratio
        setDocFullscreen(false);
        closeDocDrawer();
        const savedTextPos = readLocalReadingPos('theory||01_核心理论/notes.docx');

        prevPane.scrollTop = 0;
        await openDocDrawer('theory', '', '01_核心理论/notes.docx');
        const restoredTextScrollTop = prevPane.scrollTop;

        __out({
          mountedInitialPages,
          putPage: putAfterFsExit?.body?.reading_position?.page,
          putKeepalive: putAfterFsExit?.keepalive,
          hintFirstHasRestored: hintFirst.includes('已回到上次阅读的第 17 页'),
          hintSecondHasRestored: hintSecond.includes('已回到上次阅读的第 17 页'),
          pageAfterUnreadyClose: localAfterUnreadyClose?.page,
          pageAfterHitClose: localAfterHitClose?.page,
          savedTextScroll: savedTextPos?.scroll,
          restoredTextScrollTop,
        });
        """,
        tmp_path,
        setup_js=_make_dom_setup_js() + "document.documentElement = {dataset:{library:'reader-test'}};",
    )

    assert res == {
        "mountedInitialPages": [1, 17, 5],
        "putPage": 17,
        "putKeepalive": True,
        "hintFirstHasRestored": True,
        "hintSecondHasRestored": False,
        "pageAfterUnreadyClose": 17,
        "pageAfterHitClose": 17,
        "savedTextScroll": 0.5,
        "restoredTextScrollTop": 400,
    }


def test_deduplicated_controls_uncategorized_row_modals_and_llm_price_save(tmp_path: Path) -> None:
    """Uncategorized rows omit duplicate .act-classify, RIS/PDF slice modals inherit #chk-auto-sync, and LLM save unifies pricing save."""
    res = _run_js(
        """
        const apiCalls = [];
        globalThis.fetch = async (url, opts = {}) => {
          const body = opts.body && typeof opts.body === 'string' ? JSON.parse(opts.body) : null;
          apiCalls.push({ url, method: opts.method || 'GET', body });
          if (url === '/api/settings/llm' && (!opts.method || opts.method === 'GET')) {
            return {
              ok: true, status: 200,
              json: async () => ({
                configured: true, provider: 'deepseek', base_url: 'https://api.deepseek.com/v1',
                model: 'deepseek-chat', api_key_masked: 'sk-***',
                presets: { deepseek: { label: 'DeepSeek', base_url: 'https://api.deepseek.com/v1', model: 'deepseek-chat' } },
              }),
            };
          }
          if (url === '/api/settings/llm' && opts.method === 'PUT') {
            return {
              ok: true, status: 200,
              json: async () => ({
                ok: true,
                llm: { configured: true, provider: body.provider, base_url: body.base_url, model: body.model },
              }),
            };
          }
          if (url === '/api/overview') return { ok: true, status: 200, json: async () => state.overview };
          if (url.startsWith('/api/files')) return { ok: true, status: 200, json: async () => ({ files: state.browserFiles }) };
          if (url.startsWith('/api/gaps')) return { ok: true, status: 200, json: async () => ({ gaps: [] }) };
          return { ok: true, status: 200, json: async () => ({}) };
        };

        state.overview = {
          summary: { pending_sync_count: 0, warning_count: 0 },
          embedding: { model_name: 'qwen3' },
          reranker: { enabled: false },
          llm: { configured: true, provider: 'deepseek', base_url: 'https://api.deepseek.com/v1', model: 'deepseek-chat', api_key_masked: 'sk-***', presets: { deepseek: { label: 'DeepSeek', base_url: 'https://api.deepseek.com/v1', model: 'deepseek-chat' } } },
          platform: { os: 'macos', file_manager: 'Finder', trash_name: '废纸篓', mod_key: '⌘' },
          theory: { file_count: 0, root_file_count: 0, warning_count: 0, sub_kbs: [] },
          primary: {
            project_count: 1,
            projects: [{ project: '示例甲', file_count: 1, root_file_count: 1, warning_count: 0, read_only: false, project_ref: 'ref-1', sub_kbs: [{ sub_kb: '01_访谈转录', file_count: 0 }] }],
          },
        };
        state.selectedProject = '示例甲';
        state.browserScope = { kb: 'primary', project: '示例甲', sub_kb: '' };
        state.browserFiles = [{
          kb: 'primary', project: '示例甲', relative_path: '未归类访谈.txt', filename: '未归类访谈.txt',
          title: '未归类访谈', sub_kb: '', extension: '.txt', sync_status: 'synced',
          clean_status: 'raw', tags: [], year_or_date: '', author: '', note: '', warnings: [],
        }];
        renderFileTable();
        const tableHtml = $('file-table-body').innerHTML;

        const modalBody = $('modal-body');
        modalBody._q = {};
        const origQs = modalBody.querySelector.bind(modalBody);
        modalBody.querySelector = (sel) => {
          const hit = origQs(sel);
          if (hit) return hit;
          modalBody._q[sel] = makeNode('', sel.includes('form') ? 'FORM' : 'DIV');
          return modalBody._q[sel];
        };
        modalBody.querySelectorAll = () => [];

        // RIS & PDF slice modals inherit #chk-auto-sync and omit duplicate checkboxes
        $('chk-auto-sync').checked = false;
        openPdfSliceModal();
        const sliceHtmlUnchecked = modalBody.innerHTML;
        $('chk-auto-sync').checked = true;
        openPdfSliceModal();
        const sliceHtmlChecked = modalBody.innerHTML;

        $('chk-auto-sync').checked = true;
        openRisImportModal();
        const risHtmlChecked = modalBody.innerHTML;
        $('chk-auto-sync').checked = false;
        openRisImportModal();
        const risHtmlUnchecked = modalBody.innerHTML;

        // LLM Settings unified save: calls price commit hook after PUT /api/settings/llm; aborts if price validation fails
        const llmForm = makeNode('modal-llm-form', 'FORM');
        const provSel = makeNode('llm-provider-select', 'SELECT'); provSel.value = 'deepseek';
        const urlInput = makeNode('llm-base-url', 'INPUT'); urlInput.value = 'https://api.deepseek.com/v1';
        const modelInput = makeNode('llm-model-input', 'INPUT'); modelInput.value = 'deepseek-reasoner';
        const keyInput = makeNode('llm-api-key', 'INPUT'); keyInput.value = '';
        const testBtn = makeNode('btn-llm-test', 'BUTTON');
        const saveBtn = makeNode('btn-llm-save', 'BUTTON');
        const priceHost = makeNode('review-price-settings', 'DIV');
        let committedPrice = null;
        let syncedModel = null;
        let shouldAbort = true;
        priceHost._prepareUnifiedPriceSave = async () => shouldAbort ? { abort: true } : { shouldSave: true, input: 1.5, output: 6, currency: 'CNY' };
        priceHost._syncSavedModel = (m) => { syncedModel = m; };
        priceHost._commitUnifiedPriceSave = async (m, p) => { committedPrice = { m, p }; return { ok: true }; };
        modalBody._q = {
          '#modal-llm-form': llmForm,
          '#llm-provider-select': provSel,
          '#llm-base-url': urlInput,
          '#llm-model-input': modelInput,
          '#llm-api-key': keyInput,
          '#btn-llm-test': testBtn,
          '#btn-llm-save': saveBtn,
          '#review-price-settings': priceHost,
        };
        await openSettingsModal('llm');

        // 1) Invalid pricing aborts before PUT /api/settings/llm
        await llmForm.dispatchEvent('submit', { preventDefault() {} });
        const putsAfterAbort = apiCalls.filter((c) => c.url === '/api/settings/llm' && c.method === 'PUT').length;

        // 2) Valid pricing saves LLM then commits price with saved model identity
        shouldAbort = false;
        await llmForm.dispatchEvent('submit', { preventDefault() {} });
        const putsAfterValid = apiCalls.filter((c) => c.url === '/api/settings/llm' && c.method === 'PUT').length;

        __out({
          hasActClassify: tableHtml.includes('act-classify'),
          hasActMove: tableHtml.includes('act-move'),
          hasUncatBadge: tableHtml.includes('未归类'),
          sliceHasDuplicateAutoSync: sliceHtmlChecked.includes('name="auto_sync"'),
          sliceCheckedLabel: sliceHtmlChecked.includes('切分导入并同步'),
          sliceUncheckedLabel: sliceHtmlUnchecked.includes('切分并导入当前子库'),
          risHasDuplicateAutoSync: risHtmlChecked.includes('ris-auto-sync'),
          risCheckedLabel: risHtmlChecked.includes('导入并同步选中条目'),
          risUncheckedLabel: risHtmlUnchecked.includes('导入选中条目'),
          putsAfterAbort,
          putsAfterValid,
          syncedModelName: syncedModel?.model || '',
          committedPriceInput: committedPrice?.p?.input,
          committedPriceModel: committedPrice?.m?.model || '',
        });
        """,
        tmp_path,
        setup_js=_make_dom_setup_js(),
    )

    assert res == {
        "hasActClassify": False,
        "hasActMove": True,
        "hasUncatBadge": True,
        "sliceHasDuplicateAutoSync": False,
        "sliceCheckedLabel": True,
        "sliceUncheckedLabel": True,
        "risHasDuplicateAutoSync": False,
        "risCheckedLabel": True,
        "risUncheckedLabel": True,
        "putsAfterAbort": 0,
        "putsAfterValid": 1,
        "syncedModelName": "deepseek-reasoner",
        "committedPriceInput": 1.5,
        "committedPriceModel": "deepseek-reasoner",
    }


def test_page_ocr_one_click_confirm_and_edge_cases(tmp_path: Path) -> None:
    """Page OCR opens with pending pages pre-selected and executes 1-click OCR+save without extra popups."""
    page_ocr_src = (ROOT_DIR / "src" / "paper_rag" / "web" / "page_ocr.js").read_text(encoding="utf-8")
    setup_js = """
    globalThis.window = globalThis;
    globalThis.esc = (s) => String(s ?? '');
    globalThis.issueMessage = (e) => String(e?.message || e || 'err');
    globalThis.requestError = (j) => new Error(j?.error || 'err');
    globalThis.genTaskId = (p) => p + '-1';
    globalThis.subscribeTask = () => () => {};
    globalThis.invalidateFrontendSearchCache = () => {};
    globalThis.refreshOverview = async () => {};
    globalThis.state = { drawerDoc: null };
    globalThis.setInterval = () => 1;
    globalThis.clearInterval = () => {};
    globalThis.URL = { createObjectURL: () => 'blob:1', revokeObjectURL: () => {} };
    globalThis.Image = class { constructor() { this.alt = ''; this.src = ''; } };
    globalThis.IntersectionObserver = class {
      observe() {}
      unobserve() {}
      disconnect() {}
    };
    globalThis.fetch = async () => ({ ok: true, blob: async () => ({}) });

    function makeEl(tag, id) {
      const classes = new Set();
      const attrs = {};
      const children = [];
      const el = {
        tagName: tag.toUpperCase(),
        id: id || '',
        hidden: false,
        disabled: false,
        checked: false,
        readOnly: false,
        value: '',
        textContent: '',
        className: '',
        open: false,
        isConnected: true,
        _children: children,
        classList: {
          add: (c) => classes.add(c),
          remove: (c) => classes.delete(c),
          toggle: (c, f) => {
            const on = f === undefined ? !classes.has(c) : !!f;
            if (on) classes.add(c); else classes.delete(c);
            return on;
          },
          contains: (c) => classes.has(c),
        },
        setAttribute: (k, v) => { attrs[k] = String(v); },
        getAttribute: (k) => attrs[k] ?? null,
        scrollIntoView: () => {},
        focus: () => {},
        append: (...nodes) => { children.push(...nodes); },
        replaceChildren: (...nodes) => { children.length = 0; children.push(...nodes); },
        remove: () => { el.isConnected = false; },
        showModal: () => { el.open = true; },
        close: () => {
          el.open = false;
          if (typeof el.onclose === 'function') {
            const fn = el.onclose;
            el.onclose = null;
            fn();
          }
        },
      };
      return el;
    }

    const bodyChildren = [];
    let currentDialog = null;
    globalThis.document = {
      documentElement: { dataset: { library: 'lib-1' } },
      body: {
        append: (node) => {
          node.isConnected = true;
          bodyChildren.push(node);
          currentDialog = node;
        },
      },
      querySelector: (sel) => (sel === '.page-ocr[open]' && currentDialog?.open ? currentDialog : null),
      createElement: (tag) => {
        const node = makeEl(tag);
        if (tag === 'dialog') {
          const ids = {};
          const existingP = makeEl('p');
          for (const k of [
            'po-title','po-close','po-message','po-body','po-count','po-all','po-list',
            'po-page','po-zoom','po-image','po-existing','po-review','po-label','po-text',
            'po-advice','po-total','po-undo','po-ignore','po-recognize','po-stop','po-save','po-done',
          ]) {
            ids['#' + k] = makeEl(k === 'po-text' ? 'textarea' : 'div', k);
          }
          ids['#po-existing'].querySelector = (s) => (s === 'p' ? existingP : null);
          ids['#po-image'].querySelector = () => null;
          node.querySelector = (s) => ids[s] || null;
          Object.defineProperty(node, 'innerHTML', { set() {}, get() { return ''; } });
        } else if (tag === 'div') {
          const check = makeEl('input');
          const btn = makeEl('button');
          const small = makeEl('small');
          const thumb = makeEl('span');
          thumb.dataset = { index: '0' };
          node.querySelector = (s) => {
            if (s === 'input') return check;
            if (s === 'button') return btn;
            if (s === 'small') return small;
            if (s === '.po-thumb') return thumb;
            return null;
          };
          Object.defineProperty(node, 'innerHTML', {
            set(html) {
              const m = String(html).match(/data-index="(\\d+)"/);
              if (m) thumb.dataset.index = m[1];
            },
            get() { return ''; },
          });
        }
        return node;
      },
    };
    globalThis.$ = () => makeEl('div');
    """ + "\n" + page_ocr_src

    res = _run_js(
        """
        const toasts = [];
        globalThis.toast = (msg, kind) => toasts.push({ msg, kind });
        let confirmCalls = [];
        let confirmReturn = true;
        globalThis.confirmAction = async (title, detail) => {
          confirmCalls.push({ title, detail });
          return confirmReturn;
        };

        const doc = { kb: 'theory', project: '', relative_path: 'mix.pdf', filename: 'mix.pdf', doc_id: 1 };
        const launcher = { focus() {} };

        // Case 1: Fresh 2-page PDF -> pre-selected -> 1-click #po-save runs OCR + saves + auto-closes with 0 popups
        let calls = [];
        globalThis.api = async (_url, opts) => {
          const body = JSON.parse(opts.body);
          calls.push(body);
          if (body.action === 'open') {
            return {
              token: 't1', read_only: false, whole: false, total: 4, available: true,
              pages: [
                { page: 2, existing: '', prior: '', ignored: false, text: '', draft: null, regions: [] },
                { page: 3, existing: '', prior: '', ignored: false, text: '', draft: null, regions: [] },
              ],
            };
          }
          if (body.action === 'ocr') return { text: '第' + body.page + '页正文', regions: [] };
          if (body.action === 'save') {
            return { ok: true, remaining: 0, indexed: 2, saved: body.texts };
          }
          return { ok: true };
        };

        await window.PageOCR.open(doc, launcher);
        const d1 = currentDialog;
        const c1InitLabel = d1.querySelector('#po-save').textContent;
        const c1InitDisabled = d1.querySelector('#po-save').disabled;
        const c1RecogLabel = d1.querySelector('#po-recognize').textContent;
        await d1.querySelector('#po-save').onclick();
        const c1Closed = !d1.open;
        const c1ConfirmCount = confirmCalls.length;
        const c1Actions = calls.map((c) => c.action);
        const c1SavedPages = calls.find((c) => c.action === 'save')?.pages;
        const c1Toast = toasts[toasts.length - 1]?.msg || '';

        // Case 2: Partial OCR failure -> saves succeeded page 2, stays open on failed page 3 with error
        calls = [];
        confirmCalls = [];
        globalThis.api = async (_url, opts) => {
          const body = JSON.parse(opts.body);
          calls.push(body);
          if (body.action === 'open') {
            return {
              token: 't2', read_only: false, whole: false, total: 4, available: true,
              pages: [
                { page: 2, existing: '', prior: '', ignored: false, text: '', draft: null, regions: [] },
                { page: 3, existing: '', prior: '', ignored: false, text: '', draft: null, regions: [] },
              ],
            };
          }
          if (body.action === 'ocr') {
            if (body.page === 3) throw new Error('没有识别到文字');
            return { text: '清晰页文字', regions: [] };
          }
          if (body.action === 'save') return { ok: true, remaining: 1, indexed: 1, saved: body.texts };
          return { ok: true };
        };
        await window.PageOCR.open(doc, launcher);
        const d2 = currentDialog;
        await d2.querySelector('#po-save').onclick();
        const c2StillOpen = d2.open;
        const c2SavedPages = calls.find((c) => c.action === 'save')?.pages;
        const c2Msg = d2.querySelector('#po-message').textContent;
        const c2ConfirmCount = confirmCalls.length;
        // 1-click ignore on failed page 3 -> no popup needed (not manually edited)
        await d2.querySelector('#po-ignore').onclick();
        const c2IgnoreConfirmCount = confirmCalls.length;
        const c2AfterIgnoreCount = d2.querySelector('#po-count').textContent;
        // 1-click restore -> no popup needed
        await d2.querySelector('#po-undo').onclick();
        const c2UndoConfirmCount = confirmCalls.length;
        const c2AfterUndoCount = d2.querySelector('#po-count').textContent;
        d2.close();

        // Case 3: Batch draft on page 2 + unrecognized page 3 -> pre-selects ONLY draft page 2; 1-click saves without re-OCR
        calls = [];
        confirmCalls = [];
        globalThis.api = async (_url, opts) => {
          const body = JSON.parse(opts.body);
          calls.push(body);
          if (body.action === 'open') {
            return {
              token: 't3', read_only: false, whole: false, total: 4, available: true,
              pages: [
                { page: 2, existing: '', prior: '', ignored: false, text: '', draft: '草稿文字', regions: [] },
                { page: 3, existing: '', prior: '', ignored: false, text: '', draft: null, regions: [] },
              ],
            };
          }
          if (body.action === 'save') return { ok: true, remaining: 1, indexed: 1, saved: body.texts };
          return { ok: true };
        };
        await window.PageOCR.open(doc, launcher);
        const d3 = currentDialog;
        const c3InitLabel = d3.querySelector('#po-save').textContent;
        // Manual edit + ignore triggers guard
        d3.querySelector('#po-text').value = '手改后的文字';
        d3.querySelector('#po-text').oninput();
        confirmReturn = false;
        await d3.querySelector('#po-ignore').onclick();
        const c3EditedIgnoreGuarded = confirmCalls.length === 1;
        // Clicking #po-save saves directly without OCR or popup
        confirmCalls = [];
        await d3.querySelector('#po-save').onclick();
        const c3OcrCalls = calls.filter((c) => c.action === 'ocr').length;
        const c3SavedPages = calls.find((c) => c.action === 'save')?.pages;
        const c3SaveConfirmCount = confirmCalls.length;
        d3.close();

        // Stop must not implicitly reselect the rest when saving the completed draft.
        calls = [];
        globalThis.api = async (_url, opts) => {
          const body = JSON.parse(opts.body);
          calls.push(body);
          if (body.action === 'open') return {
            token: 't4', read_only: false, whole: false, total: 4, available: true,
            pages: [2,3].map(page=>({page,existing:'',prior:'',ignored:false,text:'',draft:null,regions:[]})),
          };
          if (body.action === 'ocr') {
            currentDialog.querySelector('#po-stop').onclick();
            return { text: '核对后保留', regions: [] };
          }
          if (body.action === 'save') return {ok:true,remaining:1,indexed:1,saved:body.texts};
          return {ok:true};
        };
        await window.PageOCR.open(doc, launcher);
        const d4=currentDialog;
        await d4.querySelector('#po-save').onclick();
        const stoppedLabel=d4.querySelector('#po-save').textContent;
        const stoppedActions=calls.map(c=>c.action);
        await d4.querySelector('#po-save').onclick();
        const afterStop=calls.map(c=>c.action);
        const stoppedPages=calls.find(c=>c.action==='save')?.pages;
        d4.close();

        // Unedited, persisted drafts are already valuable. Count affected
        // pages, not edits, and never send an ignore request on cancellation.
        calls = [];
        confirmCalls = [];
        confirmReturn = false;
        globalThis.api = async (_url, opts) => {
          const body = JSON.parse(opts.body);
          calls.push(body);
          if (body.action === 'open') return {
            token: 't5', read_only: false, whole: false, total: 4, available: true,
            pages: [2,3,4].map(page=>({
              page, existing:'',prior:'',ignored:false,text:'',regions:[],
              draft:page===2?'本机草稿':page===3?'远程草稿':null,cloud_draft:page===3,
            })),
          };
          if (body.action === 'ocr') return {text:'仅识别的本机草稿',regions:[]};
          return {ok:true,remaining:0};
        };
        await window.PageOCR.open(doc, launcher);
        const d5=currentDialog;
        const checks=d5.querySelector('#po-list')._children.map(el=>el.querySelector('input'));
        await d5.querySelector('#po-ignore').onclick();
        const onCancel={
          actions:calls.map(c=>c.action), selected:checks.map(el=>el.checked),
          text:d5.querySelector('#po-text').value,
        };
        checks[1].checked=false;
        checks[1].onchange();
        await d5.querySelector('#po-ignore').onclick();
        d5.querySelector('#po-all').onclick();
        // An edit on top of a saved draft must not count as another lost page.
        d5.querySelector('#po-text').value='人工核改';
        d5.querySelector('#po-text').oninput();
        await d5.querySelector('#po-ignore').onclick();
        await d5.querySelector('#po-recognize').onclick();
        confirmReturn=true;
        await d5.querySelector('#po-ignore').onclick();
        const discardMessages=confirmCalls.map(call=>call.detail);
        const discarded=calls.filter(c=>c.action==='ignore');
        d5.close();

        // Park the dialog during a partial save. Returning must show the
        // failed page and its retry controls instead of the old progress.
        calls=[];
        globalThis.api=async (_url,opts)=>{
          const body=JSON.parse(opts.body);
          calls.push(body.action);
          if(body.action==='open') return {
            token:'t6',read_only:false,whole:false,total:3,available:true,
            pages:[2,3].map(page=>({page,existing:'',prior:'',ignored:false,text:'',draft:null,regions:[]})),
          };
          if(body.action==='ocr'){
            if(body.page===3) throw new Error('test failure');
            return {text:'正确页面',regions:[]};
          }
          if(body.action==='save'){
            await currentDialog.querySelector('#po-done').onclick();
            return {ok:true,remaining:1,saved:body.texts};
          }
          return {ok:true};
        };
        await window.PageOCR.open(doc,launcher);
        const d6=currentDialog;
        await d6.querySelector('#po-save').onclick();
        const parked=!d6.open;
        const alert=toasts[toasts.length-1];
        await window.PageOCR.open(doc,launcher);
        const afterPark={parked,alert,actions:calls,open:d6.open,
          message:d6.querySelector('#po-message').textContent,
          retry:d6.querySelector('#po-save').textContent};
        d6.close();
        __out({
          afterPark, discardMessages, discarded, onCancel,
          stoppedLabel, stoppedActions, afterStop, stoppedPages,
          c1InitLabel,
          c1InitDisabled,
          c1RecogLabel,
          c1Closed,
          c1ConfirmCount,
          c1Actions,
          c1SavedPages,
          c1Toast,
          c2StillOpen,
          c2SavedPages,
          c2Msg,
          c2ConfirmCount,
          c2IgnoreConfirmCount,
          c2AfterIgnoreCount,
          c2UndoConfirmCount,
          c2AfterUndoCount,
          c3InitLabel,
          c3EditedIgnoreGuarded,
          c3OcrCalls,
          c3SavedPages,
          c3SaveConfirmCount,
        });
        """,
        tmp_path,
        setup_js=setup_js,
        preload_app=False,
    )

    result = res["afterPark"]
    assert result["parked"] and result["open"] and result["actions"] == ["open", "ocr", "ocr", "save"]
    assert result["alert"]["kind"] == "error" and "另有 1 页未完成" in result["message"]
    assert result["message"] == result["alert"]["msg"] and "重试并入库 1 页" in result["retry"]

    assert res["onCancel"] == {"actions": ["open"], "selected": [True, True, False], "text": "本机草稿"}
    both, local, edited, fresh = res["discardMessages"]
    assert "所选 2 页中，有 2 页" in both and "1 页云端 OXR 草稿" in both
    assert "所选 1 页中，有 1 页" in local and "云端" not in local
    assert "所选 3 页中，有 2 页" in edited
    assert "所选 3 页中，有 3 页" in fresh and "1 页云端 OXR 草稿" in fresh
    assert all("无法找回" in text for text in res["discardMessages"])
    assert res["discarded"] == [
        {"action": "ignore", "task_id": "page-1", "token": "t5", "pages": [2, 3, 4], "confirmed": True}
    ]
    assert res["stoppedLabel"] == "确认入库 1 页"
    assert res["stoppedActions"] == ["open", "ocr"]
    assert res["afterStop"] == ["open", "ocr", "save"]
    assert res["stoppedPages"] == [2]
    assert res["c1InitLabel"] == "确认补扫并入库 2 页"
    assert res["c1InitDisabled"] is False
    assert res["c1RecogLabel"] == "仅识别核对"
    assert res["c1Closed"] is True
    assert res["c1ConfirmCount"] == 0
    assert res["c1Actions"] == ["open", "ocr", "ocr", "save", "close"]
    assert res["c1SavedPages"] == [2, 3]
    assert "已补入 2 页" in res["c1Toast"]

    assert res["c2StillOpen"] is True
    assert res["c2SavedPages"] == [2]
    assert "已补入 1 页" in res["c2Msg"] and "另有 1 页未完成" in res["c2Msg"]
    assert res["c2ConfirmCount"] == 0
    assert res["c2IgnoreConfirmCount"] == 0
    assert res["c2AfterIgnoreCount"] == "待处理 0 / 2"
    assert res["c2UndoConfirmCount"] == 0
    assert res["c2AfterUndoCount"] == "待处理 1 / 2"

    assert res["c3InitLabel"] == "确认入库 1 页"
    assert res["c3EditedIgnoreGuarded"] is True
    assert res["c3OcrCalls"] == 0
    assert res["c3SavedPages"] == [2]
    assert res["c3SaveConfirmCount"] == 0
