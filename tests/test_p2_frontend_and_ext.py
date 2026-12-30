"""Automated verification tests for P2-15 ~ P2-20 (Frontend Studio & Browser Extension)."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT_DIR = Path(__file__).resolve().parent.parent
APP_JS = ROOT_DIR / "src" / "paper_rag" / "web" / "app.js"
INDEX_HTML = ROOT_DIR / "src" / "paper_rag" / "web" / "index.html"
STYLES_CSS = ROOT_DIR / "src" / "paper_rag" / "web" / "styles.css"
SW_JS = ROOT_DIR / "browser_extension" / "background" / "service_worker.js"
EXTRACTOR_JS = ROOT_DIR / "browser_extension" / "content" / "extractor.js"
POPUP_JS = ROOT_DIR / "browser_extension" / "popup" / "popup.js"
POPUP_HTML = ROOT_DIR / "browser_extension" / "popup" / "popup.html"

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
if (typeof globalThis.URL === 'undefined') {
  globalThis.URL = class URL {
    constructor(input, base) {
      let raw = String(input || '').trim();
      const absRe = /^([a-zA-Z][a-zA-Z0-9+.-]*):\\/\\/([^/?#]*)([^?#]*)(\\?[^#]*)?(#.*)?$/;
      let m = raw.match(absRe);
      if (!m && base && !/^[a-zA-Z][a-zA-Z0-9+.-]*:/.test(raw)) {
        const bm = String(base).match(absRe);
        if (!bm) throw new TypeError('Invalid base URL: ' + base);
        if (raw.startsWith('//')) {
          raw = bm[1] + ':' + raw;
        } else if (raw.startsWith('/')) {
          raw = bm[1] + '://' + bm[2] + raw;
        } else {
          const baseDir = (bm[3] || '/').replace(/[^/]*$/, '');
          raw = bm[1] + '://' + bm[2] + baseDir + raw;
        }
        m = raw.match(absRe);
      }
      if (!m) {
        throw new TypeError('Invalid URL: ' + input);
      }
      this.protocol = m[1].toLowerCase() + ':';
      this.host = m[2];
      const hostPort = m[2].match(/^(\\[[^\\]]+\\]|[^:]+)(?::(\\d+))?$/);
      this.hostname = hostPort ? hostPort[1].toLowerCase() : m[2].toLowerCase();
      this.port = (hostPort && hostPort[2]) || '';
      this.origin = (this.protocol === 'http:' || this.protocol === 'https:') ? (this.protocol + '//' + this.host) : 'null';
      this.pathname = m[3] || '/';
      this.search = m[4] || '';
      this.hash = m[5] || '';
      this.href = this.protocol + '//' + this.host + this.pathname + this.search + this.hash;
    }
  };
}
"""


def _run_js_harness(
    script: str,
    tmp_path: Path,
    *,
    setup_js: str = "",
    preload_files: list[Path] | None = None,
) -> dict:
    rt = _find_js_runtime()
    if rt is None:
        pytest.skip("No JavaScript runtime (macOS jsc or node) available")
    kind, binary = rt
    preloaded = "\n".join(p.read_text(encoding="utf-8") for p in (preload_files or []))
    if kind == "node":
        wrapper = (
            "const fs = require('fs');\n"
            "const __readText = (p) => fs.readFileSync(p, 'utf8');\n"
            "const __out = (obj) => console.log(JSON.stringify(obj));\n"
            "const __setGlobal = (k, v) => Object.defineProperty(globalThis, k, { value: v, configurable: true, writable: true });\n"
            f"{_WEB_POLYFILL_JS}\n"
            f"{setup_js}\n"
            f"{preloaded}\n"
            "(async () => {\n"
            f"{script}\n"
            "})().then(() => process.exit(0)).catch((err) => { console.error(err && err.stack ? err.stack : String(err)); process.exit(1); });\n"
        )
    else:
        wrapper = (
            "const __readText = (p) => readFile(p);\n"
            "const __out = (obj) => print(JSON.stringify(obj));\n"
            "const __setGlobal = (k, v) => Object.defineProperty(globalThis, k, { value: v, configurable: true, writable: true });\n"
            f"{_WEB_POLYFILL_JS}\n"
            f"{setup_js}\n"
            f"{preloaded}\n"
            "var __done = false;\n"
            "var __err = null;\n"
            "(async () => {\n"
            f"{script}\n"
            "})().then(() => { __done = true; }).catch((e) => { __err = e; __done = true; });\n"
            "drainMicrotasks();\n"
            "if (__err) { throw __err; }\n"
            "if (!__done) { throw new Error('async harness did not settle'); }\n"
        )
    script_path = tmp_path / "harness.js"
    script_path.write_text(wrapper, encoding="utf-8")
    proc = subprocess.run(
        [binary, str(script_path)],
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )
    assert proc.returncode == 0, (
        f"JS harness failed (rc={proc.returncode}):\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    )
    lines = [ln.strip() for ln in proc.stdout.splitlines() if ln.strip()]
    assert lines, f"JS harness produced no JSON output. STDERR:\n{proc.stderr}"
    return json.loads(lines[-1])


def _make_app_dom_setup_js() -> str:
    """Reusable minimal DOM + Web API environment to load and execute app.js."""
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
            const e = {
              preventDefault() {},
              stopPropagation() {},
              target: node,
              currentTarget: node,
              ...evtObj,
            };
            const list = listeners[ev] || [];
            for (const fn of list) {
              await fn(e);
            }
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
            if (sel && sel.startsWith('#')) {
              const found = domMap[sel.slice(1)];
              if (found) return found;
            }
            if (node._q && node._q[sel]) return node._q[sel];
            return null;
          },
          querySelectorAll: (sel) => {
            if (node._qa && node._qa[sel]) return node._qa[sel];
            return [];
          },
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
      globalThis.setTimeout = (fn) => 1;
      globalThis.clearTimeout = () => {};
      globalThis.setInterval = () => 1;
      globalThis.clearInterval = () => {};
      globalThis.EventSource = undefined;
      globalThis.Element = function Element() {};
      globalThis.confirm = () => true;
      globalThis.prompt = () => '';
      globalThis.FormData = class FormData {
        constructor(form) {
          this._map = new Map();
          if (form && form._fields) {
            for (const [k, v] of Object.entries(form._fields)) {
              this._map.set(k, v);
            }
          }
        }
        append(k, v) { this._map.set(k, v); }
        get(k) { return this._map.has(k) ? this._map.get(k) : null; }
      };
      globalThis.window = {
        confirm: () => true,
        addEventListener: (ev, fn) => {
          if (!winListeners[ev]) winListeners[ev] = [];
          winListeners[ev].push(fn);
        },
      };
      globalThis.document = {
        getElementById: (id) => ensureNode(id),
        createElement: (tag) => makeNode('', String(tag || 'DIV').toUpperCase()),
        querySelector: (sel) => (sel.startsWith('#') ? ensureNode(sel.slice(1)) : null),
        querySelectorAll: () => [],
        addEventListener: (ev, fn) => {
          if (!docListeners[ev]) docListeners[ev] = [];
          docListeners[ev].push(fn);
        },
      };
      async function dispatchDocEvent(ev, evtObj) {
        for (const fn of (docListeners[ev] || [])) {
          await fn(evtObj);
        }
      }
      // Pre-create overlay nodes with hidden class matching index.html
      ensureNode('notification-center').classList.add('hidden');
      ensureNode('modal-backdrop').classList.add('hidden');
      ensureNode('doc-drawer').classList.add('hidden');
      ensureNode('drawer-backdrop').classList.add('hidden');
      ensureNode('global-search-backdrop').classList.add('hidden');
      ensureNode('pending-banner').classList.add('hidden');
      ensureNode('gsearch-progress-bar').classList.add('hidden');
      ensureNode('btn-sync-all').textContent = '立即增量同步双库';
      ensureNode('btn-banner-sync').textContent = '查看需检查的资料';
      ensureNode('btn-banner-sync').dataset.mode = 'warning';
      ensureNode('filter-search').value = '';
      ensureNode('filter-status').value = 'all';
      ensureNode('filter-clean-status').value = 'all';
    """


def test_p2_js_syntax_and_p2_18_css_integrity(tmp_path: Path) -> None:
    """P2-18 + syntax: all JS files parse cleanly under jsc; no undefined CSS vars or invalid CSS props."""
    css_text = STYLES_CSS.read_text(encoding="utf-8")
    app_text = APP_JS.read_text(encoding="utf-8")
    index_html = INDEX_HTML.read_text(encoding="utf-8")
    popup_html = POPUP_HTML.read_text(encoding="utf-8")
    popup_js = POPUP_JS.read_text(encoding="utf-8")

    # P2-18: illegal `title: "空子库"` removed from styles.css
    assert 'title: "空子库"' not in css_text
    assert not re.search(r"^\s*title\s*:", css_text, re.MULTILINE)

    # P2-18: undefined --surface-alt / --amber removed and all var(--...) defined in styles.css
    assert "--surface-alt" not in app_text
    assert "--amber" not in app_text
    defined_vars = set(re.findall(r"(--[a-zA-Z0-9_-]+)\s*:", css_text))
    used_in_css = set(re.findall(r"var\((--[a-zA-Z0-9_-]+)", css_text))
    used_in_app = set(re.findall(r"var\((--[a-zA-Z0-9_-]+)", app_text))
    assert not (used_in_css - defined_vars), f"Undefined CSS vars in styles.css: {used_in_css - defined_vars}"
    assert not (used_in_app - defined_vars), f"Undefined CSS vars in app.js: {used_in_app - defined_vars}"

    # index.html banner button carries default data-mode="warning" (sync uses sidebar #btn-sync-all)
    assert 'id="btn-banner-sync" data-mode="warning"' in index_html

    # Every $() id in popup.js exists in popup.html
    for dom_id in set(re.findall(r'\$\("([^"]+)"\)', popup_js)):
        assert f'id="{dom_id}"' in popup_html, f"popup.js references missing DOM id: {dom_id}"

    # Syntax check across all 4 JS files via jsc/node
    js_files = [str(p) for p in (APP_JS, SW_JS, EXTRACTOR_JS, POPUP_JS)]
    res = _run_js_harness(
        f"""
        const files = {json.dumps(js_files)};
        for (const f of files) {{
          new Function(__readText(f));
        }}
        __out({{ ok: true, count: files.length }});
        """,
        tmp_path,
    )
    assert res == {"ok": True, "count": 4}


def test_p2_15_warning_only_banner_opens_warnings_without_sync(tmp_path: Path) -> None:
    """P2-15: When pending_sync_count==0 and warning_count>0, banner jumps to warning list instead of calling /api/sync."""
    res = _run_js_harness(
        """
        const apiCalls = [];
        globalThis.fetch = async (url, opts = {}) => {
          apiCalls.push({ url, method: opts.method || 'GET' });
          if (url.startsWith('/api/files')) {
            return {
              ok: true,
              status: 200,
              json: async () => ({
                files: [
                  {
                    relative_path: 'scan.pdf',
                    title: '扫描村志',
                    filename: 'scan.pdf',
                    extension: '.pdf',
                    sync_status: 'synced',
                    has_warning: true,
                    warnings: ['疑似扫描件'],
          warning_kind: '扫描件',
                    tags: [],
                    year_or_date: '2025',
                    author: '',
                    note: '',
                  },
                ],
              }),
            };
          }
          if (url.startsWith('/api/gaps')) {
            return { ok: true, status: 200, json: async () => ({ gaps: [] }) };
          }
          if (url === '/api/sync') {
            return { ok: true, status: 200, json: async () => ({ report: {} }) };
          }
          if (url === '/api/overview') {
            return { ok: true, status: 200, json: async () => state.overview };
          }
          return { ok: true, status: 200, json: async () => ({}) };
        };

        wireEvents();

        // Case 1: Only scanning warning (pending_sync_count === 0, warning_count === 2)
        state.overview = {
          summary: { pending_sync_count: 0, warning_count: 2, theory_file_count: 1, primary_file_count: 2, open_gap_count: 0, ai_gap_count: 0 },
          embedding: { model_name: 'bge-m3' },
          reranker: { enabled: false },
          llm: { configured: false },
          platform: { os: 'macos', file_manager: 'Finder', trash_name: '废纸篓', mod_key: '⌘' },
          theory: { file_count: 1, root_file_count: 0, warning_count: 0, sub_kbs: [] },
          primary: {
            project_count: 1,
            projects: [
              { project: 'village_2026', file_count: 2, root_file_count: 0, warning_count: 2, read_only: false, sub_kbs: [] },
            ],
          },
        };
        state.selectedProject = 'village_2026';
        renderSyncBanner();

        const warnBtnText = $('btn-banner-sync').textContent;
        const warnBtnMode = $('btn-banner-sync').dataset.mode;

        await $('btn-banner-sync').dispatchEvent('click');

        const syncCalledOnWarning = apiCalls.some((c) => c.url === '/api/sync');
        const filterStatusAfterClick = $('filter-status').value;
        const activeViewAfterClick = state.activeView;
        const scopeAfterClick = { ...state.browserScope };

        // Case 2: Pending sync > 0 with warning_count === 0 -> banner stays hidden, sidebar sync button shows count and calls /api/sync
        state.overview.summary.warning_count = 0;
        state.overview.summary.pending_sync_count = 3;
        renderSyncBanner();
        const bannerHiddenOnPendingOnly = $('pending-banner').classList.contains('hidden');
        const sidebarSyncText = $('btn-sync-all').textContent;
        const sidebarHasPending = $('btn-sync-all').classList.contains('has-pending');
        await $('btn-sync-all').dispatchEvent('click');
        const syncCalledWhenPending = apiCalls.some((c) => c.url === '/api/sync');

        __out({
          warnBtnText,
          warnBtnMode,
          syncCalledOnWarning,
          filterStatusAfterClick,
          activeViewAfterClick,
          scopeAfterClick,
          bannerHiddenOnPendingOnly,
          sidebarSyncText,
          sidebarHasPending,
          syncCalledWhenPending,
        });
        """,
        tmp_path,
        setup_js=_make_app_dom_setup_js(),
        preload_files=[APP_JS],
    )
    assert res["warnBtnText"] == "查看需检查的资料"
    assert res["warnBtnMode"] == "warning"
    assert res["syncCalledOnWarning"] is False
    assert res["filterStatusAfterClick"] == "warning"
    assert res["activeViewAfterClick"] == "browser"
    assert res["scopeAfterClick"] == {"kb": "primary", "project": "village_2026", "sub_kb": ""}
    assert res["bannerHiddenOnPendingOnly"] is True
    assert res["sidebarSyncText"] == "立即增量同步双库 (3)"
    assert res["sidebarHasPending"] is True
    assert res["syncCalledWhenPending"] is True


def test_p2_16_async_guards_escape_layering_filter_reset_and_nav_history(tmp_path: Path) -> None:
    """P2-16: try/catch & double-submit guards, layered Esc close, filter reset on scope switch, navHistory cleanup."""
    res = _run_js_harness(
        """
        let gapPostCount = 0;
        let gapPostBody;
        let resolveFirstGap = null;
        let failNextAnnotation = true;

        globalThis.fetch = async (url, opts = {}) => {
          if (url === '/api/gaps' && opts.method === 'POST') {
            gapPostCount += 1;
            gapPostBody = JSON.parse(opts.body);
            await new Promise((r) => { resolveFirstGap = r; });
            return { ok: false, status: 500, json: async () => ({ user_message: '磁盘只读' }) };
          }
          if (url === '/api/annotations' && opts.method === 'PUT') {
            if (failNextAnnotation) {
              return { ok: false, status: 400, json: async () => ({ user_message: '标注格式无效' }) };
            }
            return { ok: true, status: 200, json: async () => ({ ok: true }) };
          }
          if (url.startsWith('/api/files')) {
            return { ok: true, status: 200, json: async () => ({ files: [] }) };
          }
          if (url.startsWith('/api/gaps')) {
            return { ok: true, status: 200, json: async () => ({ gaps: [] }) };
          }
          return { ok: true, status: 200, json: async () => ({}) };
        };

        state.overview = {
          summary: { pending_sync_count: 0, warning_count: 0, theory_file_count: 0, primary_file_count: 0, open_gap_count: 0, ai_gap_count: 0 },
          embedding: { model_name: 'bge-m3' },
          reranker: { enabled: false },
          llm: { configured: false },
          platform: { os: 'macos', file_manager: 'Finder', trash_name: '废纸篓', mod_key: '⌘' },
          theory: { file_count: 0, root_file_count: 0, sub_kbs: [{ sub_kb: '01_A', name: '01_A', depth: 1, file_count: 0 }] },
          primary: {
            project_count: 2,
            projects: [
              { project: 'projA', file_count: 1, root_file_count: 0, read_only: false, sub_kbs: [{ sub_kb: '01_sub', name: '01_sub', depth: 1, file_count: 1 }] },
              { project: 'projFallback', file_count: 0, root_file_count: 0, read_only: false, sub_kbs: [] },
            ],
          },
        };
        wireEvents();

        // 1. Anti-double-submit & try/catch on #form-quick-gap
        const quickSubmitBtn = makeNode('quick-submit-btn', 'BUTTON');
        $('form-quick-gap')._q = { 'button[type="submit"]': quickSubmitBtn };
        $('input-quick-gap-title').value = '缺一篇核心文献';

        const p1 = $('form-quick-gap').dispatchEvent('submit');
        // Second click while first is in flight must be ignored
        const p2 = $('form-quick-gap').dispatchEvent('submit');
        const disabledDuringQuickGap = quickSubmitBtn.disabled;
        resolveFirstGap();
        await Promise.all([p1, p2]);
        const reenabledAfterQuickGapFail = !quickSubmitBtn.disabled;
        const quickGapErrorToasted = toasts.some((t) => t.cls.includes('error') && t.text.includes('磁盘只读'));

        // 2. try/catch on #form-annotation
        state.drawerDoc = { kb: 'theory', project: '', relative_path: 'a.pdf' };
        $('btn-save-annotation').textContent = '保存标注';
        await $('form-annotation').dispatchEvent('submit');
        const annErrorToasted = toasts.some((t) => t.cls.includes('error') && t.text.includes('标注格式无效'));
        const annBtnRestored = !$('btn-save-annotation').disabled && $('btn-save-annotation').textContent === '保存标注';

        // 3. Esc layered closing: drawer open + modal open on top
        $('doc-drawer').classList.remove('hidden');
        $('drawer-backdrop').classList.remove('hidden');
        $('modal-backdrop').classList.remove('hidden');
        await dispatchDocEvent('keydown', { key: 'Escape', target: { tagName: 'BODY' }, preventDefault() {} });
        const modalClosedFirstEsc = $('modal-backdrop').classList.contains('hidden');
        const drawerStillOpenFirstEsc = !$('doc-drawer').classList.contains('hidden') && state.drawerDoc !== null;
        await dispatchDocEvent('keydown', { key: 'Escape', target: { tagName: 'BODY' }, preventDefault() {} });
        const drawerClosedSecondEsc = $('doc-drawer').classList.contains('hidden') && state.drawerDoc === null;

        // 4. Filter reset on scope switch
        $('filter-search').value = '关键概念';
        $('filter-status').value = 'pending';
        $('filter-clean-status').value = 'cleaned';
        await openBrowserScope('theory', '', '01_A');
        const filtersAfterSwitch = {
          search: $('filter-search').value,
          status: $('filter-status').value,
          clean: $('filter-clean-status').value,
        };

        // 5. Navigation history cleanup on rename & delete (sub-kb + project)
        state.navHistory = [
          { view: 'dashboard', selectedProject: 'projA', browserScope: { kb: 'theory', project: '', sub_kb: '' } },
          { view: 'browser', selectedProject: 'projA', browserScope: { kb: 'primary', project: 'projA', sub_kb: '01_sub' } },
          { view: 'browser', selectedProject: 'projA', browserScope: { kb: 'primary', project: 'projA', sub_kb: '01_sub/nested' } },
          { view: 'browser', selectedProject: 'projA', browserScope: { kb: 'theory', project: '', sub_kb: '01_A' } },
        ];
        state.navIndex = 2;

        updateNavHistoryForSubKbRename('primary', 'projA', '01_sub', '01_new');
        const afterSubRename = state.navHistory.map((h) => h.browserScope.sub_kb);

        pruneNavHistoryForSubKbDelete('primary', 'projA', '01_new');
        const afterSubDeleteLen = state.navHistory.length;
        const afterSubDeleteIndex = state.navIndex;

        // Add back a primary browser snapshot to test project rename & delete
        state.navHistory.push({ view: 'browser', selectedProject: 'projA', browserScope: { kb: 'primary', project: 'projA', sub_kb: '' } });
        state.navIndex = state.navHistory.length - 1;
        updateNavHistoryForProjectRename('projA', 'projRenamed');
        const afterProjRename = state.navHistory.map((h) => ({ view: h.view, sel: h.selectedProject, p: h.browserScope.project }));

        pruneNavHistoryForProjectDelete('projRenamed', 'projFallback');
        const afterProjDelete = state.navHistory.map((h) => ({ view: h.view, sel: h.selectedProject, p: h.browserScope.project }));
        const hasGhostProj = state.navHistory.some((h) => h.selectedProject === 'projRenamed' || h.browserScope.project === 'projRenamed');

        __out({
          gapPostCount,
          gapPostBody,
          disabledDuringQuickGap,
          reenabledAfterQuickGapFail,
          quickGapErrorToasted,
          annErrorToasted,
          annBtnRestored,
          modalClosedFirstEsc,
          drawerStillOpenFirstEsc,
          drawerClosedSecondEsc,
          filtersAfterSwitch,
          afterSubRename,
          afterSubDeleteLen,
          afterSubDeleteIndex,
          afterProjRename,
          afterProjDelete,
          hasGhostProj,
        });
        """,
        tmp_path,
        setup_js=_make_app_dom_setup_js(),
        preload_files=[APP_JS],
    )
    assert res["gapPostCount"] == 1
    assert res["gapPostBody"]["title"] == "缺一篇核心文献"
    assert "priority" not in res["gapPostBody"]
    assert res["disabledDuringQuickGap"] is True
    assert res["reenabledAfterQuickGapFail"] is True
    assert res["quickGapErrorToasted"] is True
    assert res["annErrorToasted"] is True
    assert res["annBtnRestored"] is True
    assert res["modalClosedFirstEsc"] is True
    assert res["drawerStillOpenFirstEsc"] is True
    assert res["drawerClosedSecondEsc"] is True
    assert res["filtersAfterSwitch"] == {"search": "", "status": "all", "clean": "all"}
    assert res["afterSubRename"] == ["", "01_new", "01_new/nested", "01_A"]
    assert res["afterSubDeleteLen"] == 2
    assert res["afterSubDeleteIndex"] == 0
    assert all(item["sel"] == "projRenamed" for item in res["afterProjRename"])
    assert res["hasGhostProj"] is False
    assert len(res["afterProjDelete"]) == 2
    assert res["afterProjDelete"][0]["sel"] == "projFallback"


def test_p2_17_modal_title_scope_project_gsearch_race_and_sync_isolation(tmp_path: Path) -> None:
    """P2-17: no double-escaped modal title; scoped project & friendly default name; gsearch anti-race & cache invalidation; sync button isolation."""
    app_src = APP_JS.read_text(encoding="utf-8")
    # Ensure RIS import & uploadFiles no longer mutate #btn-sync-all
    ris_section = app_src[app_src.index("function openRisImportModal"):app_src.index("function openCreateSubKbModal")]
    upload_section = app_src[app_src.index("async function uploadFiles"):app_src.index("async function ensureAllFilesLoaded")]
    assert "btn-sync-all" not in ris_section
    assert "btn-sync-all" not in upload_section

    res = _run_js_harness(
        """
        const searchResolvers = [];
        let failNextSearch = false;
        globalThis.fetch = async (url, opts = {}) => {
          if (url === '/api/search') {
            const body = JSON.parse(opts.body || '{}');
            if (failNextSearch) {
              return { ok: false, status: 500, json: async () => ({ error: '检索服务忙' }) };
            }
            return await new Promise((resolve) => {
              searchResolvers.push({ query: body.query, resolve });
            });
          }
          if (url === '/api/sync') {
            return { ok: true, status: 200, json: async () => ({ report: { theory: { added_count: 1 } } }) };
          }
          if (url === '/api/overview') {
            return { ok: true, status: 200, json: async () => state.overview };
          }
          if (url.startsWith('/api/gaps')) {
            return { ok: true, status: 200, json: async () => ({ gaps: [] }) };
          }
          return { ok: true, status: 200, json: async () => ({}) };
        };

        state.overview = {
          summary: { pending_sync_count: 1, warning_count: 0, theory_file_count: 1, primary_file_count: 2, open_gap_count: 0, ai_gap_count: 0 },
          embedding: { model_name: 'bge-m3' },
          reranker: { enabled: true },
          llm: { configured: false },
          platform: { os: 'macos', file_manager: 'Finder', trash_name: '废纸篓', mod_key: '⌘' },
          theory: { file_count: 1, root_file_count: 0, sub_kbs: [] },
          primary: {
            project_count: 3,
            projects: [
              { project: 'default', directory: '/tmp/default', file_count: 1, root_file_count: 0, read_only: false, sub_kbs: [{ sub_kb: '01_default_sub', name: '01_default_sub', depth: 1 }] },
              { project: 'A&B <field>', directory: '/tmp/ab', file_count: 1, root_file_count: 0, read_only: false, sub_kbs: [{ sub_kb: '01_ab_sub', name: '01_ab_sub', depth: 1 }] },
              { project: 'sidebar_other', directory: '/tmp/other', file_count: 0, root_file_count: 0, read_only: false, sub_kbs: [{ sub_kb: '01_other_sub', name: '01_other_sub', depth: 1 }] },
            ],
          },
        };
        state.selectedProject = 'sidebar_other';

        // 1. Rename & Delete modal titles must NOT double-escape & / < / >
        $('modal-body')._q = {
          '#modal-rename-project-form': makeNode('', 'FORM'),
          '#modal-delete-project-form': makeNode('', 'FORM'),
          '#modal-subkb-form': makeNode('', 'FORM'),
          '#modal-move-form': makeNode('', 'FORM'),
        };
        openRenameProjectModal('A&B <field>');
        const renameTitle = $('modal-title').textContent;

        openDeleteProjectModal('A&B <field>');
        const deleteTitle = $('modal-title').textContent;

        // 2. Create Sub-KB modal for 'default' must display '默认项目' and use default's sub_kbs (not sidebar_other)
        openCreateSubKbModal('primary', 'default');
        const createDefaultTitle = $('modal-title').textContent;
        const createDefaultBody = $('modal-body').innerHTML;

        // Move File modal for 'A&B <field>' must use that project's sub_kbs (not sidebar_other)
        openMoveFileModal('primary', 'A&B <field>', '01_ab_sub/note.md');
        const moveTitle = $('modal-title').textContent;
        const moveBody = $('modal-body').innerHTML;

        // 3. Global fulltext search race condition + error cleanup + cache invalidation
        state.gsearch.open = true;
        state.allFilesCache = [{ title: 'stale.pdf' }];
        $('global-search-input').value = 'old_q';
        const pOld = runGlobalFulltextSearch();
        $('global-search-input').value = 'new_q';
        const pNew = runGlobalFulltextSearch();

        // Resolve new_q FIRST, then old_q SECOND
        const newEntry = searchResolvers.find((x) => x.query === 'new_q');
        const oldEntry = searchResolvers.find((x) => x.query === 'old_q');
        newEntry.resolve({ ok: true, status: 200, json: async () => ({ hits: [{ title: 'NewHit', kb: 'theory', content: 'new', relative_path: 'n.pdf' }], count: 1, timing_ms: { total_ms: 12, embed_ms: 4, recall_ms: 8, rerank_ms: 0 } }) });
        await pNew;
        oldEntry.resolve({ ok: true, status: 200, json: async () => ({ hits: [{ title: 'OldHit', kb: 'theory', content: 'old', relative_path: 'o.pdf' }], count: 1, timing_ms: { total_ms: 99, embed_ms: 50, recall_ms: 49, rerank_ms: 0 } }) });
        await pOld;

        const gsearchQueryAfterRace = state.gsearch.fulltextQuery;
        const gsearchHitTitleAfterRace = state.gsearch.fulltextHits?.[0]?.title || '';

        // A failed search replaces progress with a persistent explanation
        failNextSearch = true;
        $('global-search-input').value = 'err_q';
        await runGlobalFulltextSearch();
        const gbarHiddenOnErr = $('gsearch-progress-bar').classList.contains('hidden');
        const gbarTextOnErr = $('gsearch-progress-bar').textContent;
        const loadingFalseOnErr = state.gsearch.loadingFulltext === false;

        // 4. Sync button isolation + cache invalidation after sync
        state.allFilesCache = [{ title: 'cached.pdf' }];
        state.gsearch.fulltextQuery = 'cached_q';
        state.gsearch.fulltextHits = [{ title: 'cached_hit' }];
        const bannerBtn = $('btn-banner-sync');
        const sidebarBtn = $('btn-sync-all');
        sidebarBtn.disabled = false;
        sidebarBtn.textContent = '立即增量同步双库';
        let sidebarClobbered = false;
        const origFetch = globalThis.fetch;
        globalThis.fetch = async (url, opts) => {
          if (url === '/api/sync') {
            if (sidebarBtn.disabled || sidebarBtn.textContent !== '立即增量同步双库') {
              sidebarClobbered = true;
            }
          }
          return origFetch(url, opts);
        };
        await runSync('all', null, { triggerBtn: bannerBtn });

        __out({
          renameTitle,
          deleteTitle,
          createDefaultTitle,
          createHasDefaultSub: createDefaultBody.includes('01_default_sub'),
          createHasSidebarSub: createDefaultBody.includes('01_other_sub'),
          moveTitle,
          moveHasAbSub: moveBody.includes('01_ab_sub'),
          moveHasSidebarSub: moveBody.includes('01_other_sub'),
          gsearchQueryAfterRace,
          gsearchHitTitleAfterRace,
          gbarHiddenOnErr,
          gbarTextOnErr,
          loadingFalseOnErr,
          sidebarClobbered,
          cacheClearedAfterSync: state.allFilesCache === null && state.gsearch.fulltextHits === null && state.gsearch.fulltextQuery === '',
        });
        """,
        tmp_path,
        setup_js=_make_app_dom_setup_js(),
        preload_files=[APP_JS],
    )
    assert res["renameTitle"] == "重命名一手资料项目（A&B <field>）"
    assert "&amp;" not in res["renameTitle"]
    assert res["deleteTitle"] == "删除一手资料项目（A&B <field>）"
    assert "&amp;" not in res["deleteTitle"]
    assert res["createDefaultTitle"] == "在「默认项目」下新建一手子库"
    assert "default" not in res["createDefaultTitle"]
    assert res["createHasDefaultSub"] is True
    assert res["createHasSidebarSub"] is False
    assert "A&B <field>" in res["moveTitle"]
    assert res["moveHasAbSub"] is True
    assert res["moveHasSidebarSub"] is False
    assert res["gsearchQueryAfterRace"] == "new_q"
    assert res["gsearchHitTitleAfterRace"] == "NewHit"
    assert res["gbarHiddenOnErr"] is False
    assert "本次检索未完成" in res["gbarTextOnErr"]
    assert res["loadingFalseOnErr"] is True
    assert res["sidebarClobbered"] is False
    assert res["cacheClearedAfterSync"] is True


def test_p2_19_extension_timeout_offline_banner_targets_and_extractor(tmp_path: Path) -> None:
    """P2-19: SW AbortController timeout; popup offline banner protection, empty primary handling & JSON target value; extractor CNKI/SEO/case-insensitive meta."""
    # Part A: service_worker.js AbortController timeout
    sw_res = _run_js_harness(
        """
        // Mock AbortController & AbortSignal.timeout for deterministic timeout test
        globalThis.AbortController = class AbortController {
          constructor() {
            this._listeners = [];
            this.signal = {
              aborted: false,
              addEventListener: (ev, fn) => { if (ev === 'abort') this._listeners.push(fn); },
              removeEventListener: (ev, fn) => { this._listeners = this._listeners.filter((f) => f !== fn); },
            };
          }
          abort() {
            this.signal.aborted = true;
            for (const fn of [...this._listeners]) fn();
          }
        };
        let timeoutTrigger = null;
        globalThis.AbortSignal = {
          timeout: (ms) => {
            const listeners = [];
            const sig = {
              aborted: false,
              ms,
              addEventListener: (ev, fn) => { if (ev === 'abort') listeners.push(fn); },
              removeEventListener: (ev, fn) => {},
            };
            timeoutTrigger = () => {
              sig.aborted = true;
              for (const fn of [...listeners]) fn();
            };
            return sig;
          },
        };
        globalThis.chrome = {
          action: { setBadgeText: async () => {}, setBadgeBackgroundColor: async () => {} },
          alarms: { create: async () => {}, clear: async () => {} },
          storage: { session: { get: async () => ({}), set: async () => {}, remove: async () => {} } },
          tabs: { query: async () => [] },
          scripting: { executeScript: async () => [] },
        };
        let sawSignal = false;
        globalThis.fetch = (url, opts = {}) => {
          sawSignal = Boolean(opts && opts.signal);
          return new Promise((_resolve, reject) => {
            opts.signal.addEventListener('abort', () => {
              const e = new Error('aborted');
              e.name = 'AbortError';
              reject(e);
            });
            timeoutTrigger();
          });
        };

        let fetchJsonErr = '';
        let fetchJsonIsTimeout = false;
        try {
          await fetchJson('/api/health', { timeoutMs: 2000 });
        } catch (err) {
          fetchJsonErr = err.message;
          fetchJsonIsTimeout = Boolean(err.isTimeout);
        }

        const directRes = await directFetchPdfAndImport({
          target: { kb: 'theory', project: '', sub_kb: '' },
          metadata: { title: 'Test', pdf_url: 'https://example.org/paper.pdf' },
        });

        __out({
          sawSignal,
          fetchJsonErr,
          fetchJsonIsTimeout,
          directNeedsManual: Boolean(directRes.needs_manual_download),
          directMsg: directRes.message || '',
        });
        """,
        tmp_path,
        preload_files=[SW_JS],
    )
    assert sw_res["sawSignal"] is True
    assert sw_res["fetchJsonIsTimeout"] is True
    assert "超时" in sw_res["fetchJsonErr"]
    assert sw_res["directNeedsManual"] is True
    assert "超时" in sw_res["directMsg"]

    # Part B: popup.js offline banner protection, empty primary projects, pipe-safe JSON values
    popup_setup = """
      const domMap = {};
      const makeEl = (id = '', tag = 'DIV') => {
        const classes = new Set();
        const children = [];
        const node = {
          id,
          tagName: tag,
          textContent: '',
          _innerHTML: '',
          get innerHTML() { return this._innerHTML; },
          set innerHTML(v) { this._innerHTML = String(v); if (v === '') this.children.length = 0; },
          value: '',
          label: '',
          className: '',
          disabled: false,
          checked: true,
          dataset: {},
          children,
          classList: {
            add: (c) => classes.add(c),
            remove: (c) => classes.delete(c),
            contains: (c) => classes.has(c),
            toggle: (c, f) => (f ? classes.add(c) : classes.delete(c)),
          },
          appendChild: (ch) => { children.push(ch); return ch; },
          addEventListener: () => {},
        };
        if (id) domMap[id] = node;
        return node;
      };
      globalThis.document = {
        getElementById: (id) => domMap[id] || makeEl(id),
        createElement: (tag) => makeEl('', String(tag).toUpperCase()),
        addEventListener: () => {},
      };
      let mockTargetsResp = { ok: false, error: 'offline' };
      globalThis.chrome = {
        runtime: {
          lastError: null,
          sendMessage: (msg, cb) => {
            if (msg.type === 'CLIPPER_GET_TARGETS') {
              cb(mockTargetsResp);
              return;
            }
            cb({ ok: true });
          },
        },
        storage: { local: { get: async () => ({}), set: () => {} } },
      };
    """
    popup_res = _run_js_harness(
        """
        // 1. Offline banner must NOT be overwritten by subsequent showBanner/hideBanner or unlocked by setBusy(false)
        await loadTargets();
        const offlineText = $('status-banner').textContent;
        showBanner('检测到页面有 PDF 按钮', 'warn');
        hideBanner();
        setBusy(false);
        const textAfterOverwriteAttempt = $('status-banner').textContent;
        const bannerStillVisible = !$('status-banner').classList.contains('hidden');
        const saveStillDisabled = $('btn-save-direct').disabled;

        // 2. Online with empty primary_projects -> hint option present & valid theory option selected
        mockTargetsResp = {
          ok: true,
          theory_sub_kbs: [{ sub_kb: '01_政策|法规/子|库' }],
          primary_projects: [],
        };
        await loadTargets();
        const emptyPrimaryGroups = $('field-target').children.map((g) => ({
          label: g.label,
          options: g.children.map((o) => ({ value: o.value, text: o.textContent, disabled: o.disabled })),
        }));
        const selectedValPipe = $('field-target').value;
        const parsedPipe = parseTargetValue(selectedValPipe);

        // 3. Primary project with empty sub_kbs -> still gets selectable project root option
        mockTargetsResp = {
          ok: true,
          theory_sub_kbs: [],
          primary_projects: [{ project: 'proj|alpha', sub_kbs: [] }],
        };
        await loadTargets();
        const primaryEmptySubOpts = $('field-target').children[1].children.map((o) => ({
          value: o.value,
          text: o.textContent,
          parsed: parseTargetValue(o.value),
        }));

        // 4. Legacy pipe string with extra '|' inside sub_kb does not truncate
        const legacyParsed = parseTargetValue('primary|proj_x|01_A|B|C');

        __out({
          offlineText,
          textAfterOverwriteAttempt,
          bannerStillVisible,
          saveStillDisabled,
          emptyPrimaryGroups,
          parsedPipe,
          primaryEmptySubOpts,
          legacyParsed,
        });
        """,
        tmp_path,
        setup_js=popup_setup,
        preload_files=[POPUP_JS],
    )
    assert "未连接到本地" in popup_res["offlineText"]
    assert popup_res["textAfterOverwriteAttempt"] == popup_res["offlineText"]
    assert popup_res["bannerStillVisible"] is True
    assert popup_res["saveStillDisabled"] is True
    assert popup_res["parsedPipe"] == {"kb": "theory", "project": "", "sub_kb": "01_政策|法规/子|库"}
    assert any(
        "暂无可写" in opt["text"] and opt["disabled"]
        for grp in popup_res["emptyPrimaryGroups"]
        for opt in grp["options"]
    )
    assert popup_res["primaryEmptySubOpts"][0]["parsed"] == {
        "kb": "primary",
        "project": "proj|alpha",
        "sub_kb": "",
    }
    assert popup_res["legacyParsed"] == {
        "kb": "primary",
        "project": "proj_x",
        "sub_kb": "01_A|B|C",
    }

    # Part C: extractor.js (verify.cnki.net exclusion, .top-tip online-first skip, SEO keyword filter, case-insensitive meta)
    ext_res = _run_js_harness(
        f"""
        const extractorSrc = __readText({json.dumps(str(EXTRACTOR_JS))});
        function runExt({{ href, hostname, pathname, title, metas = [], selectors = {{}} }}) {{
          globalThis.location = {{ href, hostname, pathname }};
          globalThis.document = {{
            title: title || '',
            contentType: 'text/html',
            body: {{ children: [], querySelector: () => null }},
            querySelector(sel) {{
              for (const k of Object.keys(selectors)) {{
                if (sel === k || sel.split(',').map((s) => s.trim()).includes(k)) {{
                  const v = selectors[k];
                  return Array.isArray(v) ? (v[0] || null) : v;
                }}
              }}
              return null;
            }},
            querySelectorAll(sel) {{
              if (sel === 'meta') return metas;
              const out = [];
              for (const k of Object.keys(selectors)) {{
                if (sel === k || sel.split(',').map((s) => s.trim()).includes(k)) {{
                  const v = selectors[k];
                  if (Array.isArray(v)) out.push(...v);
                  else if (v) out.push(v);
                }}
              }}
              return out;
            }},
          }};
          return eval(extractorSrc);
        }}

        const mkEl = (text, attrs = {{}}) => ({{
          textContent: text,
          getAttribute: (k) => (k in attrs ? attrs[k] : null),
          parentElement: {{ querySelector: () => null }},
        }});
        const mkMeta = (attrs) => ({{
          getAttribute: (k) => (k in attrs ? attrs[k] : null),
        }});

        // 1. verify.cnki.net must NOT be classified as cnki_detail
        const verifyRes = runExt({{
          href: 'https://verify.cnki.net/verify/slider?t=123',
          hostname: 'verify.cnki.net',
          pathname: '/verify/slider',
          title: '安全验证 - 中国知网',
        }});

        // 2. CNKI online-first .top-tip skips '网络首发'/'优先出版' & filters SEO keywords
        const cnkiOnlineFirst = runExt({{
          href: 'https://kns.cnki.net/kcms2/article/abstract?v=xyz',
          hostname: 'kns.cnki.net',
          pathname: '/kcms2/article/abstract',
          title: '基层治理的制度缝隙 - 中国知网',
          selectors: {{
            '.wx-tit h1': mkEl('基层治理的制度缝隙'),
            '.top-tip span': [mkEl('网络首发'), mkEl('优先出版'), mkEl('2026-03-15')],
            '.top-tip a': [mkEl('社会学研究')],
          }},
          metas: [
            mkMeta({{ name: 'Keywords', content: '中国知网, CNKI, 制度缝隙, 学术期刊, 基层治理, 论文下载' }}),
          ],
        }});

        // 3. Case-insensitive meta name/property matching + SEO keyword filtering on academic_meta
        const metaCaseRes = runExt({{
          href: 'https://journal.example.edu/article/42',
          hostname: 'journal.example.edu',
          pathname: '/article/42',
          title: 'Fallback Title',
          metas: [
            mkMeta({{ name: 'CITATION_TITLE', content: 'Institutional Gaps in Governance' }}),
            mkMeta({{ name: 'Citation_Author', content: 'Alice Zhang' }}),
            mkMeta({{ name: 'DC.Date', content: '2025-11-01' }}),
            mkMeta({{ name: 'CITATION_JOURNAL_TITLE', content: 'Journal of Governance' }}),
            mkMeta({{ property: 'OG:DESCRIPTION', content: 'Abstract from uppercase og:description' }}),
            mkMeta({{ name: 'KEYWORDS', content: 'Google Scholar, governance, 万方数据, field study' }}),
          ],
        }});

        __out({{ verifyRes, cnkiOnlineFirst, metaCaseRes }});
        """,
        tmp_path,
    )
    assert ext_res["verifyRes"]["page_kind"] != "cnki_detail"
    assert ext_res["cnkiOnlineFirst"]["page_kind"] == "cnki_detail"
    assert ext_res["cnkiOnlineFirst"]["journal"] == "社会学研究"
    assert ext_res["cnkiOnlineFirst"]["year"] == "2026"
    assert ext_res["cnkiOnlineFirst"]["keywords"] == ["制度缝隙", "基层治理"]
    assert ext_res["metaCaseRes"]["page_kind"] == "academic_meta"
    assert ext_res["metaCaseRes"]["title"] == "Institutional Gaps in Governance"
    assert ext_res["metaCaseRes"]["authors"] == ["Alice Zhang"]
    assert ext_res["metaCaseRes"]["year"] == "2025"
    assert ext_res["metaCaseRes"]["journal"] == "Journal of Governance"
    assert ext_res["metaCaseRes"]["abstract"] == "Abstract from uppercase og:description"
    assert ext_res["metaCaseRes"]["keywords"] == ["governance", "field study"]


def test_p2_20_dynamic_local_ocr_engine_and_cross_platform_trash_label(tmp_path: Path) -> None:
    """P2-20: app.js uses dynamic local_ocr_engine (no Vision OCR hardcode); extension uses platform-aware trash label."""
    app_src = APP_JS.read_text(encoding="utf-8")
    popup_html = POPUP_HTML.read_text(encoding="utf-8")

    # Static guards: no hardcoded 'Vision OCR' in app.js, no macOS-only '移入废纸篓' in popup.html
    assert "Vision OCR" not in app_src
    assert "移入废纸篓" not in popup_html
    assert "回收站 / 废纸篓" in popup_html

    # Dynamic check on app.js openDocDrawer & openLocalOcrModal
    app_res = _run_js_harness(
        """
        let previewDoc = null;
        globalThis.fetch = async (url) => {
          if (url.startsWith('/api/file/preview')) {
            return { ok: true, status: 200, json: async () => previewDoc };
          }
          return { ok: true, status: 200, json: async () => ({}) };
        };
        state.overview = {
          platform: { os: 'windows', file_manager: '资源管理器', trash_name: '回收站', mod_key: 'Ctrl+' },
          llm: { configured: false },
        };

        // Case 1: Windows RapidOCR ONNX
        previewDoc = {
          kb: 'theory',
          project: '',
          relative_path: 'scan.pdf',
          source_path: 'C:\\\\kb\\\\scan.pdf',
          filename: 'scan.pdf',
          title: '扫描件',
          extension: '.pdf',
          page_count: 10,
          warnings: ['疑似扫描件'],
          warning_kind: '扫描件',
          vision_ocr_available: true,
          local_ocr_engine: 'RapidOCR ONNX',
          chunks: [],
          chunk_count: 0,
          annotation: {},
          preview_kind: 'pdf',
          raw_url: '/api/file/raw',
        };
        await openDocDrawer('theory', '', 'scan.pdf');
        const winBarHtml = $('drawer-oxr-bar').innerHTML;

        $('modal-body')._q = { '#modal-local-ocr-form': makeNode('', 'FORM') };
        openLocalOcrModal(previewDoc);
        const winModalTitle = $('modal-title').textContent;

        // Case 2: No local_ocr_engine string on Windows -> generic '本地离线 OCR' (never 'macOS Vision')
        previewDoc.local_ocr_engine = '';
        await openDocDrawer('theory', '', 'scan.pdf');
        const genericBarHtml = $('drawer-oxr-bar').innerHTML;
        openLocalOcrModal(previewDoc);
        const genericModalTitle = $('modal-title').textContent;

        __out({ winBarHtml, winModalTitle, genericBarHtml, genericModalTitle });
        """,
        tmp_path,
        setup_js=_make_app_dom_setup_js(),
        preload_files=[APP_JS],
    )
    assert "RapidOCR ONNX" in app_res["winBarHtml"]
    assert "Vision OCR" not in app_res["winBarHtml"]
    assert "RapidOCR ONNX" in app_res["winModalTitle"]
    assert "纯本地离线 OCR" in app_res["genericBarHtml"]
    assert "Vision" not in app_res["genericBarHtml"]
    assert "macOS Vision" not in app_res["genericModalTitle"]

    # Dynamic check on popup.js getTrashLabel() & refreshHandoverBanner() across platforms
    popup_setup = """
      const domMap = {};
      const makeEl = (id = '') => {
        const classes = new Set();
        const node = {
          id,
          textContent: '',
          className: '',
          classList: {
            add: (c) => classes.add(c),
            remove: (c) => classes.delete(c),
            contains: (c) => classes.has(c),
          },
          addEventListener: () => {},
        };
        if (id) domMap[id] = node;
        return node;
      };
      globalThis.document = {
        getElementById: (id) => domMap[id] || makeEl(id),
        addEventListener: () => {},
      };
      globalThis.chrome = {
        runtime: {
          lastError: null,
          sendMessage: (msg, cb) => {
            if (msg.type === 'CLIPPER_GET_HANDOVER_STATUS') {
              cb({
                pending: null,
                lastResult: {
                  ok: true,
                  finishedAt: Date.now(),
                  result: { duplicate: true, filename: 'dup.pdf', trashed_download: 'dup.pdf' },
                },
              });
              return;
            }
            cb({ ok: true });
          },
        },
      };
    """
    ext_trash_res = _run_js_harness(
        """
        __setGlobal('navigator', { platform: 'Win32' });
        const winLabel = getTrashLabel();
        await refreshHandoverBanner();
        const winSub = $('handover-sub').textContent;
        const winDupBanner = $('status-banner').textContent;

        __setGlobal('navigator', { userAgentData: { platform: 'macOS' }, platform: 'MacIntel' });
        const macLabel = getTrashLabel();
        await refreshHandoverBanner();
        const macDupBanner = $('status-banner').textContent;

        __setGlobal('navigator', { platform: 'Linux x86_64' });
        const linuxLabel = getTrashLabel();

        __out({ winLabel, winSub, winDupBanner, macLabel, macDupBanner, linuxLabel });
        """,
        tmp_path,
        setup_js=popup_setup,
        preload_files=[POPUP_JS],
    )
    assert ext_trash_res["winLabel"] == "回收站"
    assert "移入回收站" in ext_trash_res["winSub"]
    assert "移入回收站" in ext_trash_res["winDupBanner"]
    assert "废纸篓" not in ext_trash_res["winDupBanner"]
    assert ext_trash_res["macLabel"] == "废纸篓"
    assert "移入废纸篓" in ext_trash_res["macDupBanner"]
    assert ext_trash_res["linuxLabel"] == "回收站 / 废纸篓"


def test_run_sync_deduplicates_across_buttons_and_active_tasks(tmp_path: Path) -> None:
    """Clicking sidebar sync and banner sync (or clicking while a server sync is active) only fires one /api/sync."""
    res = _run_js_harness(
        """
        let syncFetchCount = 0;
        let resolveFirstSync = null;
        const toasts = [];
        const origToast = toast;
        toast = (msg, kind) => {
          toasts.push({ msg: String(msg), kind: kind || 'info' });
          return origToast(msg, kind);
        };
        globalThis.fetch = async (url, opts = {}) => {
          if (url === '/api/sync') {
            syncFetchCount += 1;
            return await new Promise((resolve) => {
              resolveFirstSync = () => resolve({
                ok: true,
                status: 200,
                json: async () => ({ report: { theory: { added_count: 1 }, primary: { added_count: 0 } } }),
              });
            });
          }
          if (url === '/api/overview') {
            return { ok: true, status: 200, json: async () => state.overview };
          }
          if (url.startsWith('/api/gaps')) {
            return { ok: true, status: 200, json: async () => ({ gaps: [] }) };
          }
          return { ok: true, status: 200, json: async () => ({}) };
        };
        state.overview = {
          summary: { pending_sync_count: 2, warning_count: 0, theory_file_count: 1, primary_file_count: 0, open_gap_count: 0, ai_gap_count: 0 },
          embedding: { model_name: 'qwen3' },
          reranker: { enabled: false },
          llm: { configured: false },
          platform: { os: 'macos', file_manager: 'Finder', trash_name: '废纸篓', mod_key: '⌘' },
          theory: { file_count: 1, root_file_count: 0, sub_kbs: [] },
          primary: { project_count: 0, projects: [] },
        };

        const sidebarBtn = $('btn-sync-all');
        const bannerBtn = $('btn-banner-sync');
        sidebarBtn.disabled = false;
        bannerBtn.disabled = false;

        // 1. Click sidebar sync, then click banner sync while first is in flight
        const p1 = runSync('all', null, { triggerBtn: sidebarBtn });
        const secondRes = await runSync('all', null, { triggerBtn: bannerBtn });
        const countDuringInflight = syncFetchCount;

        resolveFirstSync();
        await p1;

        // 2. Even after local request finishes, if server SSE still reports an active sync task (e.g. after reload), skip duplicate
        state.tasks.active = [{
          task_id: 'sync-remote-1',
          kind: 'sync',
          status: 'running',
          stage: 'queued',
          meta: { kb: 'all', project: '' },
        }];
        const thirdRes = await runSync('all', null, { triggerBtn: sidebarBtn });
        const countAfterRemoteActive = syncFetchCount;

        __out({
          countDuringInflight,
          secondAlreadyRunning: secondRes?.already_running === true,
          thirdAlreadyRunning: thirdRes?.already_running === true,
          thirdTaskId: thirdRes?.task_id || '',
          countAfterRemoteActive,
          hasDedupToast: toasts.some((t) => t.msg.includes('无需重复')),
        });
        """,
        tmp_path,
        setup_js=_make_app_dom_setup_js(),
        preload_files=[APP_JS],
    )
    assert res["countDuringInflight"] == 1
    assert res["secondAlreadyRunning"] is True
    assert res["thirdAlreadyRunning"] is True
    assert res["thirdTaskId"] == "sync-remote-1"
    assert res["countAfterRemoteActive"] == 1
    assert res["hasDedupToast"] is True


def test_warning_banner_shows_distribution_cycles_scopes_and_toggles_batch_ocr(tmp_path: Path) -> None:
    """Warning banner displays per-scope breakdown, cycles scopes on repeat click, and shows #btn-batch-ocr contextually."""
    res = _run_js_harness(
        """
        globalThis.fetch = async (url) => {
          if (url.startsWith('/api/files')) {
            const isPrimary = url.includes('kb=primary');
            return {
              ok: true,
              status: 200,
              json: async () => ({
                files: isPrimary
                  ? [
                      {
                        kb: 'primary', project: '江村',
                        relative_path: 'book1.pdf', title: '江村书1', filename: 'book1.pdf',
                        extension: '.pdf', sync_status: 'synced', has_warning: true, warning_kind: '扫描件',
                        warnings: ['疑似扫描件'], page_count: 120, tags: [], year_or_date: '', author: '', note: '',
                      },
                      {
                        kb: 'primary', project: '江村',
                        relative_path: 'book2.pdf', title: '江村书2', filename: 'book2.pdf',
                        extension: '.pdf', sync_status: 'synced', has_warning: true, warning_kind: '扫描件',
                        warnings: ['疑似扫描件'], page_count: 80, tags: [], year_or_date: '', author: '', note: '',
                      },
                      {
                        kb: 'primary', project: '另一项目',
                        relative_path: 'book2.pdf', title: '同名异项目', filename: 'book2.pdf',
                        extension: '.pdf', sync_status: 'synced', has_warning: true, warning_kind: '扫描件',
                        warnings: ['疑似扫描件'], page_count: 80, tags: [], year_or_date: '', author: '', note: '',
                      },
                    ]
                  : [
                      {
                        relative_path: 'paper1.pdf', title: '理论扫描1', filename: 'paper1.pdf',
                        extension: '.pdf', sync_status: 'synced', has_warning: true, warning_kind: '扫描件',
                        warnings: ['疑似扫描件'], page_count: 15, tags: [], year_or_date: '', author: '', note: '',
                      },
                    ],
              }),
            };
          }
          if (url.startsWith('/api/gaps')) return { ok: true, status: 200, json: async () => ({ gaps: [] }) };
          if (url === '/api/overview') return { ok: true, status: 200, json: async () => state.overview };
          return { ok: true, status: 200, json: async () => ({}) };
        };

        state.overview = {
          summary: { pending_sync_count: 0, warning_count: 24, theory_file_count: 114, primary_file_count: 145, open_gap_count: 0, ai_gap_count: 0 },
          embedding: { model_name: 'qwen3' },
          reranker: { enabled: false },
          llm: { configured: false },
          local_ocr: { available: true, engine: 'Apple Vision', auto_enabled: true, max_pages: 30 },
          platform: { os: 'macos', file_manager: 'Finder', trash_name: '废纸篓', mod_key: '⌘' },
          theory: { file_count: 114, root_file_count: 0, warning_count: 3, sub_kbs: [] },
          primary: {
            project_count: 1,
            projects: [
              { project: '江村', file_count: 145, root_file_count: 0, warning_count: 21, read_only: false, sub_kbs: [] },
            ],
          },
        };
        renderSyncBanner();
        const bannerText = $('pending-banner-text').textContent;

        // 1st click -> opens theory warnings (3)
        await openWarningFilesView();
        const firstScope = { ...state.browserScope };
        const firstOcrBtnHidden = $('btn-batch-ocr').classList.contains('hidden');
        const firstOcrBtnText = $('btn-batch-ocr').textContent;

        // 2nd click while already in theory warning view -> cycles to 江村 warnings (21)
        await openWarningFilesView();
        const secondScope = { ...state.browserScope };
        const secondOcrBtnText = $('btn-batch-ocr').textContent;

        // When no warnings remain in browserFiles, #btn-batch-ocr hides cleanly
        state.browserFiles = [{
          relative_path: 'clean.pdf', title: '清晰文献', filename: 'clean.pdf',
          extension: '.pdf', sync_status: 'synced', has_warning: false, tags: [], year_or_date: '', author: '', note: '',
        }];
        renderFileTable();
        const ocrHiddenWhenClean = $('btn-batch-ocr').classList.contains('hidden');

        __out({
          bannerText,
          firstScope,
          firstOcrBtnHidden,
          firstOcrBtnText,
          secondScope,
          secondOcrBtnText,
          ocrHiddenWhenClean,
        });
        """,
        tmp_path,
        setup_js=_make_app_dom_setup_js(),
        preload_files=[APP_JS],
    )
    assert "理论库 3" in res["bannerText"]
    assert "江村 21" in res["bannerText"]
    assert res["firstScope"]["kb"] == "theory"
    assert res["firstOcrBtnHidden"] is False
    assert res["firstOcrBtnText"] == "批量离线 OCR（1）"
    assert res["secondScope"]["kb"] == "primary"
    assert res["secondScope"]["project"] == "江村"
    assert res["secondOcrBtnText"] == "批量离线 OCR（2）"
    assert res["ocrHiddenWhenClean"] is True
