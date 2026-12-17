"""Automated verification tests for P1-18 ~ P1-22 (Frontend Studio & Browser Extension)."""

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
MANIFEST_JSON = ROOT_DIR / "browser_extension" / "manifest.json"
SW_JS = ROOT_DIR / "browser_extension" / "background" / "service_worker.js"
EXTRACTOR_JS = ROOT_DIR / "browser_extension" / "content" / "extractor.js"
POPUP_JS = ROOT_DIR / "browser_extension" / "popup" / "popup.js"
POPUP_HTML = ROOT_DIR / "browser_extension" / "popup" / "popup.html"

MACOS_JSC = Path("/System/Library/Frameworks/JavaScriptCore.framework/Versions/Current/Helpers/jsc")


def _find_js_runtime() -> tuple[str, str] | None:
    node = shutil.which("node")
    if node:
        return ("node", node)
    if MACOS_JSC.exists():
        return ("jsc", str(MACOS_JSC))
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
        const schemeOnly = raw.match(/^([a-zA-Z][a-zA-Z0-9+.-]*):(.*)$/);
        if (schemeOnly && !raw.startsWith('http:') && !raw.startsWith('https:')) {
          this.protocol = schemeOnly[1].toLowerCase() + ':';
          this.host = '';
          this.hostname = '';
          this.port = '';
          this.origin = 'null';
          this.pathname = schemeOnly[2];
          this.search = '';
          this.hash = '';
          this.href = raw;
          return;
        }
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
    """Execute a self-contained JS test harness using node or macOS JavaScriptCore."""
    rt = _find_js_runtime()
    if rt is None:
        pytest.skip("No JavaScript runtime (node or macOS jsc) available on this host")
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
        # JavaScriptCore provides readFile/print/drainMicrotasks; throwing exits non-zero.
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


def test_js_syntax_manifest_and_dom_ids(tmp_path: Path) -> None:
    """Validate manifest.json permissions/version, JS syntax across all 4 scripts, and DOM ID alignment."""
    from paper_rag import __version__

    manifest = json.loads(MANIFEST_JSON.read_text(encoding="utf-8"))
    assert manifest["version"] == __version__
    assert manifest["manifest_version"] == 3
    for perm in ("activeTab", "scripting", "storage", "downloads", "alarms"):
        assert perm in manifest["permissions"], f"Missing permission: {perm}"

    # Verify popup.js DOM IDs exist in popup.html
    popup_html = POPUP_HTML.read_text(encoding="utf-8")
    popup_js = POPUP_JS.read_text(encoding="utf-8")
    popup_ids = set(re.findall(r'\$\("([^"]+)"\)', popup_js))
    for dom_id in popup_ids:
        assert f'id="{dom_id}"' in popup_html, f"popup.js references missing DOM id: {dom_id}"

    # Verify key index.html DOM IDs used by P1-21 / P1-22 exist
    index_html = INDEX_HTML.read_text(encoding="utf-8")
    for dom_id in (
        "task-dock",
        "upload-inline-progress",
        "browser-breadcrumb",
        "browser-title",
        "browser-desc",
        "file-table-body",
        "file-empty-state",
        "table-count-label",
        "drawer-backdrop",
        "doc-drawer",
        "drawer-title",
        "drawer-path",
        "drawer-chunk-count",
        "drawer-badges",
        "drawer-warning",
        "drawer-oxr-bar",
        "drawer-tab-preview",
        "drawer-tab-ocr",
        "drawer-tab-chunks",
        "global-search-input",
        "global-search-results",
    ):
        assert f'id="{dom_id}"' in index_html, f"index.html missing expected DOM id: {dom_id}"

    # Validate syntax of all 4 JS files
    rt = _find_js_runtime()
    if rt is not None:
        js_files = [str(p) for p in (APP_JS, SW_JS, EXTRACTOR_JS, POPUP_JS)]
        res = _run_js_harness(
            f"""
            const files = {json.dumps(js_files)};
            const checked = [];
            for (const f of files) {{
              const src = __readText(f);
              new Function(src);
              checked.push(f);
            }}
            __out({{ ok: true, count: checked.length }});
            """,
            tmp_path,
        )
        assert res["ok"] is True
        assert res["count"] == 4


def test_p1_18_same_origin_tab_fetch_public_fallback_and_clipper_header(tmp_path: Path) -> None:
    """P1-18: Same-origin PDF uses executeScript; cross-origin fallback uses credentials:'omit'; import carries X-PaperRAG-Clipper."""
    sw_src_text = SW_JS.read_text(encoding="utf-8")
    assert 'credentials: "omit"' in sw_src_text
    assert '"X-PaperRAG-Clipper"' in sw_src_text
    assert "chrome.scripting" in sw_src_text

    res = _run_js_harness(
        f"""
        // Minimal Web APIs for JSC/Node compatibility
        if (typeof globalThis.URL === 'undefined') {{
          throw new Error('URL global required');
        }}
        const _b64Chars = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/';
        if (typeof globalThis.btoa === 'undefined') {{
          globalThis.btoa = (str) => {{
            let out = '';
            for (let i = 0; i < str.length; i += 3) {{
              const a = str.charCodeAt(i);
              const b = i + 1 < str.length ? str.charCodeAt(i + 1) : 0;
              const c = i + 2 < str.length ? str.charCodeAt(i + 2) : 0;
              const n = (a << 16) | (b << 8) | c;
              out += _b64Chars[(n >> 18) & 63] + _b64Chars[(n >> 12) & 63]
                + (i + 1 < str.length ? _b64Chars[(n >> 6) & 63] : '=')
                + (i + 2 < str.length ? _b64Chars[n & 63] : '=');
            }}
            return out;
          }};
        }}
        if (typeof globalThis.atob === 'undefined') {{
          globalThis.atob = (b64) => {{
            const s = b64.replace(/=+$/, '');
            let out = '';
            for (let i = 0; i < s.length; i += 4) {{
              const n = (_b64Chars.indexOf(s[i]) << 18)
                | (_b64Chars.indexOf(s[i + 1]) << 12)
                | ((i + 2 < s.length ? _b64Chars.indexOf(s[i + 2]) : 0) << 6)
                | (i + 3 < s.length ? _b64Chars.indexOf(s[i + 3]) : 0);
              out += String.fromCharCode((n >> 16) & 255);
              if (i + 2 < s.length) out += String.fromCharCode((n >> 8) & 255);
              if (i + 3 < s.length) out += String.fromCharCode(n & 255);
            }}
            return out;
          }};
        }}
        class MockBlob {{
          constructor(parts, opts) {{
            const arr = parts[0] instanceof Uint8Array ? parts[0] : new Uint8Array(parts[0] || []);
            this._bytes = arr;
            this.type = (opts && opts.type) || '';
          }}
          slice(start, end) {{
            return new MockBlob([this._bytes.subarray(start, end)], {{ type: this.type }});
          }}
          async arrayBuffer() {{
            return this._bytes.buffer.slice(this._bytes.byteOffset, this._bytes.byteOffset + this._bytes.byteLength);
          }}
        }}
        globalThis.Blob = MockBlob;
        class MockFormData {{
          constructor() {{ this.entries = []; }}
          append(k, v, name) {{ this.entries.push([k, v, name]); }}
        }}
        globalThis.FormData = MockFormData;
        if (typeof globalThis.TextDecoder === 'undefined') {{
          globalThis.TextDecoder = class {{
            decode(buf) {{
              const u8 = buf instanceof Uint8Array ? buf : new Uint8Array(buf);
              return String.fromCharCode.apply(null, Array.from(u8));
            }}
          }};
        }}

        const fetchLog = [];
        const executeScriptLog = [];
        const alarmsLog = [];
        const badgeLog = [];
        const pdfBytes = new Uint8Array(Array.from('%PDF-1.4\\nhello world').map((c) => c.charCodeAt(0)));

        let swFetchBehavior = 'public_pdf';
        globalThis.fetch = async (url, opts = {{}}) => {{
          fetchLog.push({{ url, opts }});
          if (String(url).startsWith('http://127.0.0.1:8765/api/clipper/import')) {{
            return {{
              ok: true,
              status: 200,
              async json() {{ return {{ ok: true, filename: 'paper.pdf', sync_queued: true }}; }},
            }};
          }}
          if (swFetchBehavior === 'cors_error') {{
            throw new TypeError('Failed to fetch');
          }}
          if (swFetchBehavior === 'public_pdf') {{
            return {{
              ok: true,
              status: 200,
              headers: {{ get: () => 'application/pdf' }},
              async blob() {{ return new MockBlob([pdfBytes], {{ type: 'application/pdf' }}); }},
              async arrayBuffer() {{ return pdfBytes.buffer; }},
            }};
          }}
          return {{ ok: false, status: 403 }};
        }};

        globalThis.chrome = {{
          action: {{
            async setBadgeText(o) {{ badgeLog.push({{ type: 'text', ...o }}); }},
            async setBadgeBackgroundColor(o) {{ badgeLog.push({{ type: 'color', ...o }}); }},
          }},
          alarms: {{
            async create(name, info) {{ alarmsLog.push({{ op: 'create', name, info }}); }},
            async clear(name) {{ alarmsLog.push({{ op: 'clear', name }}); }},
            onAlarm: {{ addListener() {{}} }},
          }},
          storage: {{
            session: {{
              _data: {{}},
              async get(keys) {{ const o = {{}}; for (const k of keys) o[k] = this._data[k]; return o; }},
              async set(obj) {{ Object.assign(this._data, obj); }},
              async remove(keys) {{ for (const k of keys) delete this._data[k]; }},
            }},
          }},
          downloads: {{
            onChanged: {{ addListener() {{}} }},
            async search() {{ return []; }},
          }},
          runtime: {{
            onMessage: {{ addListener() {{}} }},
          }},
          scripting: {{
            async executeScript({{ target, func, args }}) {{
              executeScriptLog.push({{ tabId: target.tabId, args }});
              // Run the real injected function with a mocked same-origin fetch
              const origFetch = globalThis.fetch;
              globalThis.fetch = async (u, o) => {{
                executeScriptLog[executeScriptLog.length - 1].innerFetch = {{ u, o }};
                return {{
                  ok: true,
                  status: 200,
                  headers: {{ get: () => 'application/pdf' }},
                  async arrayBuffer() {{ return pdfBytes.buffer; }},
                }};
              }};
              try {{
                const res = await func(...args);
                return [{{ result: res }}];
              }} finally {{
                globalThis.fetch = origFetch;
              }}
            }},
          }},
        }};

        eval(__readText({json.dumps(str(SW_JS))}));

        // Case A: Same-origin PDF uses executeScript and attaches X-PaperRAG-Clipper header
        const resSame = await directFetchPdfAndImport({{
          target: {{ kb: 'theory', project: '', sub_kb: '01_核心理论' }},
          metadata: {{ title: '知网测试', url: 'https://kns.cnki.net/kcms2/article/abstract', pdf_url: 'https://kns.cnki.net/kcms2/download/pdf?id=1' }},
          tabId: 42,
          pageUrl: 'https://kns.cnki.net/kcms2/article/abstract',
        }});
        const sameImportReq = fetchLog[fetchLog.length - 1];
        const swDidNotFetchSameOrigin = fetchLog.every((r) => !r.url.includes('kns.cnki.net'));

        // Case B: Cross-origin public PDF uses SW fetch with credentials:'omit'
        fetchLog.length = 0;
        const execCountBeforeCross = executeScriptLog.length;
        const resCross = await directFetchPdfAndImport({{
          target: {{ kb: 'theory', project: '', sub_kb: '' }},
          metadata: {{ title: 'arXiv Paper', url: 'https://scholar.google.com/paper', pdf_url: 'https://arxiv.org/pdf/2301.00001.pdf' }},
          tabId: 42,
          pageUrl: 'https://scholar.google.com/paper',
        }});
        const crossFetchReq = fetchLog[0];
        const crossImportReq = fetchLog[1];

        // Case C: Cross-origin CORS error gracefully prompts handover
        fetchLog.length = 0;
        swFetchBehavior = 'cors_error';
        const resCors = await directFetchPdfAndImport({{
          target: {{ kb: 'theory', project: '', sub_kb: '' }},
          metadata: {{ title: 'Blocked PDF', url: 'https://other.edu/page', pdf_url: 'https://locked.publisher.com/paper.pdf' }},
          tabId: 42,
          pageUrl: 'https://other.edu/page',
        }});

        // Case D: saveMetadataCardOnly sends X-PaperRAG-Clipper header
        fetchLog.length = 0;
        const resCard = await saveMetadataCardOnly({{
          target: {{ kb: 'theory', project: '', sub_kb: '' }},
          metadata: {{ title: 'Card Only' }},
        }});
        const cardReq = fetchLog[0];

        __out({{
          sameOk: resSame.ok,
          sameExecCalled: executeScriptLog.length === 1 && executeScriptLog[0].tabId === 42,
          sameInnerCreds: executeScriptLog[0].innerFetch.o.credentials,
          swDidNotFetchSameOrigin,
          sameClipperHeader: sameImportReq.opts.headers['X-PaperRAG-Clipper'],
          crossExecSkipped: executeScriptLog.length === execCountBeforeCross,
          crossFetchCreds: crossFetchReq.opts.credentials,
          crossClipperHeader: crossImportReq.opts.headers['X-PaperRAG-Clipper'],
          crossOk: resCross.ok,
          corsNeedsManual: resCors.needs_manual_download,
          corsHasHandoverHint: String(resCors.message || '').includes('等待页面下载并自动入库'),
          cardOk: resCard.ok,
          cardClipperHeader: cardReq.opts.headers['X-PaperRAG-Clipper'],
          noToken: [sameImportReq, crossImportReq, cardReq].every(r => !('X-PaperRAG-Token' in r.opts.headers)),
          badgeAlarmCreated: alarmsLog.some((a) => a.op === 'create' && a.name === 'paperRagClearBadge'),
        }});
        """,
        tmp_path,
    )

    assert res["sameOk"] is True
    assert res["noToken"] is True
    assert res["sameExecCalled"] is True
    assert res["sameInnerCreds"] == "include"
    assert res["swDidNotFetchSameOrigin"] is True
    assert res["sameClipperHeader"] == "1"
    assert res["crossExecSkipped"] is True
    assert res["crossFetchCreds"] == "omit"
    assert res["crossClipperHeader"] == "1"
    assert res["crossOk"] is True
    assert res["corsNeedsManual"] is True
    assert res["corsHasHandoverHint"] is True
    assert res["cardOk"] is True
    assert res["cardClipperHeader"] == "1"
    assert res["badgeAlarmCreated"] is True


def test_p1_19_handover_timestamp_domain_retention_and_alarms(tmp_path: Path) -> None:
    """P1-19: Handover guards startTime & source host, keeps HANDOVER_KEY on failure, uses chrome.alarms without setTimeout."""
    sw_src = SW_JS.read_text(encoding="utf-8")
    assert "setTimeout(" not in sw_src, "MV3 service_worker.js must use chrome.alarms instead of setTimeout"
    assert "chrome.alarms" in sw_src

    setup_js = """
        const sessionData = {};
        const alarms = new Map();
        const importCalls = [];
        const badges = [];
        let downloadItems = {};
        let importShouldFail = false;

        globalThis.fetch = async (url, opts = {}) => {
          importCalls.push({ url, headers: opts.headers, body: opts.body });
          if (importShouldFail) {
            return {
              ok: false,
              status: 503,
              async json() { return { error: '服务暂时不可用' }; },
            };
          }
          return {
            ok: true,
            status: 200,
            async json() { return { ok: true, filename: 'cnki_paper.pdf' }; },
          };
        };

        let onChangedCb = null;
        let onAlarmCb = null;
        globalThis.chrome = {
          action: {
            async setBadgeText(o) { badges.push(o.text); },
            async setBadgeBackgroundColor() {},
          },
          alarms: {
            async create(name, info) { alarms.set(name, info); },
            async clear(name) { alarms.delete(name); },
            onAlarm: { addListener(cb) { onAlarmCb = cb; } },
          },
          storage: {
            session: {
              async get(keys) {
                const o = {};
                for (const k of keys) o[k] = sessionData[k];
                return o;
              },
              async set(obj) { Object.assign(sessionData, obj); },
              async remove(keys) { for (const k of keys) delete sessionData[k]; },
            },
          },
          downloads: {
            onChanged: { addListener(cb) { onChangedCb = cb; } },
            async search({ id }) { return downloadItems[id] ? [downloadItems[id]] : []; },
          },
          runtime: { onMessage: { addListener() {} } },
        };
    """

    res = _run_js_harness(
        """
        const armed = await armHandover({
          target: { kb: 'theory', project: '', sub_kb: '01_核心理论' },
          metadata: { title: '知网文献', url: 'https://kns.cnki.net/kcms2/article/abstract?v=1' },
          pageUrl: 'https://kns.cnki.net/kcms2/article/abstract?v=1',
        });
        const armedAt = armed.handover.armedAt;
        const expireAlarmCreated = alarms.has('paperRagHandoverExpire');

        // 1. Download started 10s BEFORE armedAt -> must be ignored
        downloadItems[1] = {
          id: 1,
          filename: '/Users/demo/Downloads/old_before_arm.pdf',
          startTime: new Date(armedAt - 10000).toISOString(),
          finalUrl: 'https://kns.cnki.net/old.pdf',
        };
        await handleDownloadChanged({ id: 1, state: { current: 'complete' } });
        const ignoredOldCount = importCalls.length;

        // 2. Unrelated third-party download started AFTER armedAt -> must be ignored
        downloadItems[2] = {
          id: 2,
          filename: '/Users/demo/Downloads/bank_statement.pdf',
          startTime: new Date(armedAt + 500).toISOString(),
          finalUrl: 'https://ebank.unrelated-bank.com/statement.pdf',
          referrer: 'https://ebank.unrelated-bank.com/account',
        };
        await handleDownloadChanged({ id: 2, state: { current: 'complete' } });
        const ignoredUnrelatedCount = importCalls.length;

        // 3. Matching CNKI download, but import fails -> HANDOVER_KEY must be RETAINED
        importShouldFail = true;
        downloadItems[3] = {
          id: 3,
          filename: '/Users/demo/Downloads/cnki_paper.pdf',
          startTime: new Date(armedAt + 1000).toISOString(),
          finalUrl: 'https://bar.cnki.net/kcms/download?id=9',
        };
        await handleDownloadChanged({ id: 3, state: { current: 'complete' } });
        const keyRetainedAfterFail = Boolean(sessionData[HANDOVER_KEY]);
        const failBadge = badges[badges.length - 1];

        // A late alarm cannot hide an unacknowledged import failure.
        await handleAlarm({ name: 'paperRagClearBadge' });
        const unconfirmedBadge = badges[badges.length - 1];
        await confirmHandoverError(sessionData[HANDOVER_RESULT_KEY].finishedAt);
        const badgeRestoredToWait = badges[badges.length - 1];

        // 4. Retry matching download, import succeeds -> HANDOVER_KEY cleared, X-PaperRAG-Clipper sent
        importShouldFail = false;
        downloadItems[4] = {
          id: 4,
          filename: '/Users/demo/Downloads/cnki_paper_retry.pdf',
          startTime: new Date(armedAt + 1500).toISOString(),
          finalUrl: 'https://webvpn.example.edu.cn/https/cnki/paper.pdf',
        };
        await handleDownloadChanged({ id: 4, state: { current: 'complete' } });
        const keyClearedAfterSuccess = !sessionData[HANDOVER_KEY];
        const successBadge = badges[badges.length - 1];
        const handoverHeader = importCalls[importCalls.length - 1].headers['X-PaperRAG-Clipper'];

        // Trigger badge clear alarm after handover succeeded -> clears badge to ""
        await handleAlarm({ name: 'paperRagClearBadge' });
        const badgeAfterClear = badges[badges.length - 1];

        // 5. Expire alarm cleans up expired handover and clears badge
        await armHandover({
          target: { kb: 'theory', project: '', sub_kb: '' },
          metadata: { title: 'Expire Test', url: 'https://kns.cnki.net/test' },
        });
        sessionData[HANDOVER_KEY].expiresAt = Date.now() - 1000;
        await handleAlarm({ name: 'paperRagHandoverExpire' });
        const expiredCleared = !sessionData[HANDOVER_KEY] && badges[badges.length - 1] === '';

        __out({
          expireAlarmCreated,
          sourceHost: armed.handover.sourceHost,
          ignoredOldCount,
          ignoredUnrelatedCount,
          keyRetainedAfterFail,
          failBadge,
          unconfirmedBadge, badgeRestoredToWait,
          keyClearedAfterSuccess,
          successBadge,
          handoverHeader,
          badgeAfterClear,
          expiredCleared,
          totalImportCalls: importCalls.length,
        });
        """,
        tmp_path,
        setup_js=setup_js,
        preload_files=[SW_JS],
    )

    assert res["expireAlarmCreated"] is True
    assert res["sourceHost"] == "kns.cnki.net"
    assert res["ignoredOldCount"] == 0
    assert res["ignoredUnrelatedCount"] == 0
    assert res["keyRetainedAfterFail"] is True
    assert res["failBadge"] == "!"
    assert res["unconfirmedBadge"] == "!"
    assert res["badgeRestoredToWait"] == "等"
    assert res["keyClearedAfterSuccess"] is True
    assert res["successBadge"] == "✓"
    assert res["handoverHeader"] == "1"
    assert res["badgeAfterClear"] == ""
    assert res["expiredCleared"] is True
    assert res["totalImportCalls"] == 2


def test_p1_20_cnki_pdf_btn_vs_caj_only_and_pdf_tab_catch_fallback(tmp_path: Path) -> None:
    """P1-20: extractor.js distinguishes hasPdfBtn from pdfUrl; popup.js handles executeScript throw on PDF tabs."""
    popup_setup_js = """
        const domMap = {};
        const mkNode = (id) => {
          const classes = new Set();
          return {
            id,
            textContent: '',
            value: '',
            className: '',
            disabled: false,
            checked: true,
            dataset: {},
            classList: {
              add: (c) => classes.add(c),
              remove: (c) => classes.delete(c),
              toggle: (c, force) => (force === undefined ? (classes.has(c) ? classes.delete(c) : classes.add(c)) : (force ? classes.add(c) : classes.delete(c))),
              contains: (c) => classes.has(c),
            },
            addEventListener() {},
          };
        };
        for (const id of [
          'status-banner', 'page-kind-pill', 'pdf-detected-pill', 'caj-only-pill',
          'btn-save-snapshot', 'snapshot-note', 'date-label', 'source-label', 'open-help', 'meta-bar',
          'field-title', 'field-authors', 'field-year', 'field-journal', 'field-keywords',
          'field-target', 'field-autosync', 'btn-save-direct', 'btn-arm-handover', 'btn-save-card',
          'handover-box', 'handover-msg', 'conn-pill', 'conn-text', 'clipper-form', 'btn-cancel-handover',
        ]) {
          domMap[id] = mkNode(id);
        }
        domMap['status-banner'].classList.add('hidden');
        domMap['pdf-detected-pill'].classList.add('hidden');
        domMap['caj-only-pill'].classList.add('hidden');

        globalThis.document = {
          getElementById: (id) => domMap[id] || null,
          addEventListener: () => {},
          createElement: () => mkNode('dyn'),
        };

        let activeTab = null;
        let probePdfResult = false;
        globalThis.chrome = {
          tabs: {
            async query() { return activeTab ? [activeTab] : []; },
          },
          scripting: {
            async executeScript() {
              throw new Error('Cannot access contents of the page (built-in PDF viewer)');
            },
          },
          runtime: {
            lastError: null,
            sendMessage(msg, cb) {
              if (msg.type === 'CLIPPER_PROBE_PDF_URL') {
                cb({ ok: true, is_pdf: probePdfResult });
                return;
              }
              cb({ ok: true });
            },
          },
          storage: { local: { get: async () => ({}), set: () => {} } },
        };
    """

    res = _run_js_harness(
        f"""
        const extractorSrc = __readText({json.dumps(str(EXTRACTOR_JS))});
        const popupDoc = globalThis.document;

        function runExtractor({{ href, hostname, pathname, title, contentType, selectors }}) {{
          globalThis.location = {{ href, hostname, pathname }};
          globalThis.document = {{
            title: title || '',
            contentType: contentType || 'text/html',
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
          try {{
            return eval(extractorSrc);
          }} finally {{
            globalThis.document = popupDoc;
          }}
        }}

        const makeEl = (text, attrs = {{}}) => ({{
          textContent: text,
          getAttribute: (name) => (name in attrs ? attrs[name] : null),
          parentElement: {{ querySelector: () => null }},
        }});

        // Case A: CNKI page with JS #pdfDown (href="javascript:void(0)") + #cajDown
        const cnkiJsPdf = runExtractor({{
          href: 'https://kns.cnki.net/kcms2/article/abstract?v=abc',
          hostname: 'kns.cnki.net',
          pathname: '/kcms2/article/abstract',
          title: '基层治理创新 - 中国知网',
          selectors: {{
            '.wx-tit h1': makeEl('基层治理创新'),
            '#pdfDown': makeEl('PDF下载', {{ href: 'javascript:void(0)' }}),
            '#cajDown': makeEl('CAJ下载', {{ href: 'javascript:void(0)' }}),
          }},
        }});

        // Case B: CNKI page with ONLY #cajDown (no PDF button)
        const cnkiCajOnly = runExtractor({{
          href: 'https://kns.cnki.net/kcms2/article/abstract?v=def',
          hostname: 'kns.cnki.net',
          pathname: '/kcms2/article/abstract',
          title: '仅有CAJ的硕博论文 - 中国知网',
          selectors: {{
            '.wx-tit h1': makeEl('仅有CAJ的硕博论文'),
            '#cajDown': makeEl('CAJ下载', {{ href: 'javascript:void(0)' }}),
          }},
        }});

        // Case C: CNKI page with real direct PDF link
        const cnkiDirectPdf = runExtractor({{
          href: 'https://kns.cnki.net/kcms2/article/abstract?v=ghi',
          hostname: 'kns.cnki.net',
          pathname: '/kcms2/article/abstract',
          title: '直链文献 - 中国知网',
          selectors: {{
            '.wx-tit h1': makeEl('直链文献'),
            '#pdfDown': makeEl('PDF下载', {{ href: '/kcms2/download/pdf?id=99' }}),
            '#cajDown': makeEl('CAJ下载', {{ href: 'javascript:void(0)' }}),
          }},
        }});

        // Case D: executeScript throws on built-in PDF viewer (.pdf URL)
        activeTab = {{ id: 7, url: 'https://example.org/docs/paper_2025.pdf', title: 'paper_2025.pdf' }};
        await extractCurrentTab();
        const fallbackDotPdf = {{
          pageKind: currentExtracted.page_kind,
          pdfUrl: currentExtracted.pdf_url,
          title: domMap['field-title'].value,
          bannerHidden: domMap['status-banner'].classList.contains('hidden'),
        }};

        // Case E: executeScript throws on extensionless PDF URL (/pdf/ pattern like arXiv)
        activeTab = {{ id: 8, url: 'https://arxiv.org/pdf/2301.00001', title: '2301.00001' }};
        await extractCurrentTab();
        const fallbackArxiv = {{
          pageKind: currentExtracted.page_kind,
          pdfUrl: currentExtracted.pdf_url,
          bannerHidden: domMap['status-banner'].classList.contains('hidden'),
        }};

        // Case F: executeScript throws on opaque URL, resolved via Content-Type probe
        probePdfResult = true;
        activeTab = {{ id: 9, url: 'https://journal.example.edu/download?article=8899', title: 'Journal PDF' }};
        await extractCurrentTab();
        const fallbackProbe = {{
          pageKind: currentExtracted.page_kind,
          pdfUrl: currentExtracted.pdf_url,
          bannerHidden: domMap['status-banner'].classList.contains('hidden'),
        }};

        // Case G: applyExtractedMeta with CNKI JS PDF button does not mark CAJ-only
        domMap['status-banner'].classList.add('hidden');
        applyExtractedMeta(cnkiJsPdf);
        const uiForCnkiJsPdf = {{
          pdfPillHidden: domMap['pdf-detected-pill'].classList.contains('hidden'),
          pdfPillText: domMap['pdf-detected-pill'].textContent,
          cajPillHidden: domMap['caj-only-pill'].classList.contains('hidden'),
          bannerText: domMap['status-banner'].textContent,
        }};

        // Restricted pages must keep the connection and suppress misleading capture actions.
        const unavailable = [];
        probePdfResult = false;
        for (const [url, err] of [
          ['https://chromewebstore.google.com/detail/demo', 'must not inject'],
          ['https://microsoftedge.microsoft.com/addons/detail/demo', 'must not inject'],
          ['chrome://settings/', 'must not inject'],
          ['https://example.org/restricted', 'Blocked'],
          ['https://example.org/extension-gallery', 'The extensions gallery cannot be scripted.'],
        ]) {{
          activeTab = {{ id: 11, url }};
          let calls = 0;
          chrome.scripting.executeScript = async () => {{ calls++; throw new Error(err); }};
          await extractCurrentTab();
          unavailable.push({{
            calls, text: domMap['status-banner'].textContent,
            hidden: domMap['clipper-form'].classList.contains('hidden'),
            help: !domMap['open-help'].classList.contains('hidden'),
            status: domMap['page-kind-pill'].textContent,
          }});
        }}
        applyExtractedMeta({{ title:'公开公告', page_kind:'web_page' }});
        __out({{
          unavailable,
          resumed: !domMap['clipper-form'].classList.contains('hidden') &&
            !domMap['btn-save-snapshot'].classList.contains('hidden'),
          cnkiJsPdf: {{
            pdf_url: cnkiJsPdf.pdf_url,
            has_pdf_btn: cnkiJsPdf.has_pdf_btn,
            has_caj_only: cnkiJsPdf.has_caj_only,
          }},
          cnkiCajOnly: {{
            pdf_url: cnkiCajOnly.pdf_url,
            has_pdf_btn: cnkiCajOnly.has_pdf_btn,
            has_caj_only: cnkiCajOnly.has_caj_only,
          }},
          cnkiDirectPdf: {{
            pdf_url: cnkiDirectPdf.pdf_url,
            has_pdf_btn: cnkiDirectPdf.has_pdf_btn,
            has_caj_only: cnkiDirectPdf.has_caj_only,
          }},
          fallbackDotPdf,
          fallbackArxiv,
          fallbackProbe,
          uiForCnkiJsPdf,
        }});
        """,
        tmp_path,
        setup_js=popup_setup_js,
        preload_files=[POPUP_JS],
    )

    assert [v["calls"] for v in res["unavailable"]] == [0, 0, 0, 1, 1]
    assert all(v["hidden"] and v["help"] and v["status"] == "此页无法采集" for v in res["unavailable"])
    assert "扩展商店" in res["unavailable"][-1]["text"]
    assert "浏览器禁止" in res["unavailable"][-2]["text"]
    assert res["resumed"] is True
    assert res["cnkiJsPdf"]["pdf_url"] == ""
    assert res["cnkiJsPdf"]["has_pdf_btn"] is True
    assert res["cnkiJsPdf"]["has_caj_only"] is False

    assert res["cnkiCajOnly"]["pdf_url"] == ""
    assert res["cnkiCajOnly"]["has_pdf_btn"] is False
    assert res["cnkiCajOnly"]["has_caj_only"] is True

    assert res["cnkiDirectPdf"]["pdf_url"] == "https://kns.cnki.net/kcms2/download/pdf?id=99"
    assert res["cnkiDirectPdf"]["has_pdf_btn"] is True
    assert res["cnkiDirectPdf"]["has_caj_only"] is False

    assert res["fallbackDotPdf"]["pageKind"] == "pdf_tab"
    assert res["fallbackDotPdf"]["pdfUrl"] == "https://example.org/docs/paper_2025.pdf"
    assert res["fallbackDotPdf"]["bannerHidden"] is True

    assert res["fallbackArxiv"]["pageKind"] == "pdf_tab"
    assert res["fallbackArxiv"]["pdfUrl"] == "https://arxiv.org/pdf/2301.00001"
    assert res["fallbackArxiv"]["bannerHidden"] is True

    assert res["fallbackProbe"]["pageKind"] == "pdf_tab"
    assert res["fallbackProbe"]["pdfUrl"] == "https://journal.example.edu/download?article=8899"
    assert res["fallbackProbe"]["bannerHidden"] is True

    assert res["uiForCnkiJsPdf"]["pdfPillHidden"] is False
    assert "PDF" in res["uiForCnkiJsPdf"]["pdfPillText"]
    assert res["uiForCnkiJsPdf"]["cajPillHidden"] is True
    assert "等待页面下载并自动入库" in res["uiForCnkiJsPdf"]["bannerText"]


def _app_js_sandbox_prelude() -> str:
    """Shared lightweight DOM/browser mock for running src/paper_rag/web/app.js in JSC/Node."""
    return """
        const _els = new Map();
        const _toasts = [];
        function makeEl(id) {
          const classes = new Set();
          const listeners = new Map();
          const el = {
            id,
            textContent: '',
            _innerHTML: '',
            get innerHTML() { return this._innerHTML; },
            set innerHTML(v) { this._innerHTML = String(v); },
            value: '',
            checked: false,
            disabled: false,
            title: '',
            dataset: {},
            isConnected: true,
            classList: {
              add: (c) => classes.add(c),
              remove: (c) => classes.delete(c),
              toggle: (c, force) => (force === undefined ? (classes.has(c) ? classes.delete(c) : classes.add(c)) : (force ? classes.add(c) : classes.delete(c))),
              contains: (c) => classes.has(c),
            },
            addEventListener: (ev, fn) => {
              if (!listeners.has(ev)) listeners.set(ev, []);
              listeners.get(ev).push(fn);
            },
            dispatchEvent: (ev) => {
              const fns = listeners.get(ev) || [];
              for (const fn of fns) fn({ target: el, preventDefault() {} });
            },
            querySelector: (sel) => {
              if (sel === '#btn-task-clear' && el._innerHTML.includes('id="btn-task-clear"')) {
                return getEl('btn-task-clear');
              }
              if (sel === '#btn-task-toggle' && el._innerHTML.includes('id="btn-task-toggle"')) {
                return getEl('btn-task-toggle');
              }
              return null;
            },
            querySelectorAll: () => [],
            closest: () => null,
            appendChild: (child) => {
              if (id === 'toast-container') _toasts.push(child.textContent);
              return child;
            },
            remove: () => {},
            focus: () => {},
            scrollIntoView: () => {},
          };
          return el;
        }
        function getEl(id) {
          if (!_els.has(id)) _els.set(id, makeEl(id));
          return _els.get(id);
        }

        __setGlobal('localStorage', {
          _m: {},
          getItem(k) { return k in this._m ? this._m[k] : null; },
          setItem(k, v) { this._m[k] = String(v); },
        });
        globalThis.setTimeout = () => 1;
        globalThis.clearTimeout = () => {};
        globalThis.setInterval = () => 1;
        globalThis.clearInterval = () => {};
        globalThis.addEventListener = () => {};
        globalThis.window = globalThis;
        globalThis.document = {
          getElementById: (id) => getEl(id),
          querySelector: () => null,
          querySelectorAll: () => [],
          createElement: (tag) => makeEl('dyn-' + tag),
          addEventListener: () => {},
        };
    """


def test_p1_21_browser_and_drawer_race_conditions(tmp_path: Path) -> None:
    """P1-21: refreshBrowserView() & openDocDrawer() discard stale out-of-order responses; closeDocDrawer() prevents ghost reopen."""
    app_src = APP_JS.read_text(encoding="utf-8")
    assert "browserReqSeq" in app_src
    assert "drawerReqSeq" in app_src

    res = _run_js_harness(
        """
        state.overview = {
          theory: { sub_kbs: [
            { sub_kb: '01_子库A', description: 'A' },
            { sub_kb: '02_子库B', description: 'B' },
          ] },
          primary: { projects: [] },
          platform: { os: 'macos', file_manager: 'Finder', trash_name: '废纸篓', mod_key: '⌘' },
        };

        const pending = new Map();
        globalThis.fetch = (url) => new Promise((resolve, reject) => {
          pending.set(url, { resolve, reject });
        });

        function resolveJson(urlSubstr, payload) {
          for (const [k, d] of pending.entries()) {
            if (k.includes(urlSubstr)) {
              pending.delete(k);
              d.resolve({ ok: true, status: 200, async json() { return payload; } });
              return;
            }
          }
          throw new Error('Missing pending request for ' + urlSubstr);
        }
        function rejectReq(urlSubstr, msg) {
          for (const [k, d] of pending.entries()) {
            if (k.includes(urlSubstr)) {
              pending.delete(k);
              d.resolve({ ok: false, status: 500, async json() { return { error: msg }; } });
              return;
            }
          }
          throw new Error('Missing pending request for ' + urlSubstr);
        }

        // --- Test 1: refreshBrowserView fast switch A -> B, B resolves first then A resolves late ---
        state.activeView = 'browser';
        state.browserScope = { kb: 'theory', project: '', sub_kb: '01_子库A' };
        const pBrowserA = refreshBrowserView();

        state.browserScope = { kb: 'theory', project: '', sub_kb: '02_子库B' };
        const pBrowserB = refreshBrowserView();

        resolveJson('/api/files?kb=theory&project=&sub_kb=02_', { files: [{ relative_path: '02_子库B/doc_B.md', title: 'Doc B', filename: 'doc_B.md', extension: '.md', tags: [] }] });
        resolveJson('/api/gaps?kb=theory&project=&sub_kb=02_', { gaps: [] });
        await pBrowserB;

        // Now stale A resolves late
        resolveJson('/api/files?kb=theory&project=&sub_kb=01_', { files: [{ relative_path: '01_子库A/doc_A.md', title: 'Doc A', filename: 'doc_A.md', extension: '.md', tags: [] }] });
        resolveJson('/api/gaps?kb=theory&project=&sub_kb=01_', { gaps: [{ id: 1, title: 'Old Gap A', status: 'open' }] });
        await pBrowserA;

        const browserFilesAfterRace = state.browserFiles.map((f) => f.relative_path);
        const browserGapsAfterRace = state.browserGaps.length;

        // --- Test 2: openDocDrawer fast switch A -> B, B resolves first then A resolves late ---
        getEl('doc-drawer').classList.add('hidden');
        getEl('drawer-backdrop').classList.add('hidden');
        const pDrawA = openDocDrawer('theory', '', '01_子库A/doc_A.md');
        const pDrawB = openDocDrawer('theory', '', '02_子库B/doc_B.md');

        const mkDoc = (rel, title) => ({
          kb: 'theory', project: '', relative_path: rel, title,
          source_path: '/kb/' + rel, extension: '.md', preview_kind: 'text',
          preview_text: 'content of ' + title, chunks: [], chunk_count: 0,
          warnings: [], annotation: {},
        });

        resolveJson('doc_B.md', mkDoc('02_子库B/doc_B.md', 'Doc B'));
        await pDrawB;
        resolveJson('doc_A.md', mkDoc('01_子库A/doc_A.md', 'Doc A'));
        await pDrawA;

        const drawerRelAfterSwitch = state.drawerDoc && state.drawerDoc.relative_path;
        const drawerTitleAfterSwitch = getEl('drawer-title').textContent;

        // --- Test 3: openDocDrawer -> closeDocDrawer before resolve -> NO ghost reopen ---
        const pGhost = openDocDrawer('theory', '', '01_子库A/ghost.md');
        closeDocDrawer();
        resolveJson('ghost.md', mkDoc('01_子库A/ghost.md', 'Ghost Doc'));
        await pGhost;

        const ghostReopened = !getEl('doc-drawer').classList.contains('hidden');
        const drawerDocAfterClose = state.drawerDoc;

        // --- Test 4: Stale error after closeDocDrawer does not emit error toast ---
        _toasts.length = 0;
        const pErr = openDocDrawer('theory', '', '01_子库A/fail_stale.md');
        closeDocDrawer();
        rejectReq('fail_stale.md', 'stale failure');
        await pErr;
        const staleErrorToasts = _toasts.length;

        __out({
          browserFilesAfterRace,
          browserGapsAfterRace,
          drawerRelAfterSwitch,
          drawerTitleAfterSwitch,
          ghostReopened,
          drawerDocAfterClose,
          staleErrorToasts,
        });
        """,
        tmp_path,
        setup_js=_app_js_sandbox_prelude(),
        preload_files=[APP_JS],
    )

    assert res["browserFilesAfterRace"] == ["02_子库B/doc_B.md"]
    assert res["browserGapsAfterRace"] == 0
    assert res["drawerRelAfterSwitch"] == "02_子库B/doc_B.md"
    assert res["drawerTitleAfterSwitch"] == "Doc B"
    assert res["ghostReopened"] is False
    assert res["drawerDocAfterClose"] is None
    assert res["staleErrorToasts"] == 0


def test_p1_22_task_dock_error_card_clear_and_gsearch_author(tmp_path: Path) -> None:
    """P1-22: Failed uploads stay visible until individually dismissed; ⌘K search matches both f.author and f.author_or_role."""
    res = _run_js_harness(
        """
        // --- Part 1: Failed clientUploads task in task dock ---
        const dock = getEl('task-dock');
        dock.classList.add('hidden');
        setClientTaskState('upload-err-1', {
          kind: 'upload',
          title: '上传 1 份资料',
          stage_label: '上传失败',
          status: 'error',
          error: '网络连接中断',
          show_in_dock: true,
        });

        const visibleWithError = !dock.classList.contains('hidden');
        const errorDockHtml = dock.innerHTML;
        const showsCompletedWrongly = errorDockHtml.includes('已完成（');
        const showsFailureHeader = errorDockHtml.includes('处理失败');
        const hasDismissButton = errorDockHtml.includes('data-dismiss-problem');

        // A bulk clear never dismisses a failure.
        getEl('btn-task-clear').dispatchEvent('click');
        const hiddenAfterClear = dock.classList.contains('hidden');
        const clientUploadsSizeAfterClear = state.tasks.clientUploads.size;
        const dismissedHasErr = state.tasks.dismissed.has('upload-err-1');

        // Mixed done + error header
        state.tasks.clientUploads.clear();
        state.tasks.dismissed.clear();
        state.tasks.recent = [{
          task_id: 'sync-done-1',
          title: '导入 2 份文献',
          status: 'done',
          finished_at: new Date().toISOString(),
          show_in_dock: true,
        }];
        setClientTaskState('upload-err-2', {
          kind: 'upload',
          title: '上传 1 份资料',
          status: 'error',
          error: '格式损坏',
          show_in_dock: true,
        });
        const mixedHtml = dock.innerHTML;
        const mixedShowsBoth = mixedHtml.includes('已完成') && mixedHtml.includes('1 项失败');

        // --- Part 2: ⌘K Global Search matches PDF embedded f.author and f.author_or_role ---
        state.allFilesCache = [
          {
            kb: 'theory',
            project: '',
            sub_kb: '01_经典',
            relative_path: '01_经典/xtzg.pdf',
            filename: 'xtzg.pdf',
            title: '乡土中国',
            author: '费孝通',
            author_or_role: '',
            year_or_date: '1948',
            tags: ['社会学'],
            note: '',
          },
          {
            kb: 'primary',
            project: 'default',
            sub_kb: '01_访谈转录',
            relative_path: '01_访谈转录/ft01.md',
            filename: 'ft01.md',
            title: 'A村访谈记录',
            author: '',
            author_or_role: '村支书老张',
            year_or_date: '2026',
            tags: ['田野'],
            note: '',
          },
        ];

        getEl('global-search-input').value = '费孝通';
        renderGlobalSearchResults();
        const embeddedAuthorHits = state.gsearch.items
          .filter((it) => it.kind === 'file')
          .map((it) => ({ title: it.title, meta: it.meta }));

        getEl('global-search-input').value = '村支书老张';
        renderGlobalSearchResults();
        const roleHits = state.gsearch.items
          .filter((it) => it.kind === 'file')
          .map((it) => ({ title: it.title, meta: it.meta }));

        __out({
          visibleWithError,
          showsCompletedWrongly,
          showsFailureHeader,
          hasDismissButton,
          hiddenAfterClear,
          clientUploadsSizeAfterClear,
          dismissedHasErr,
          mixedShowsBoth,
          embeddedAuthorHits,
          roleHits,
        });
        """,
        tmp_path,
        setup_js=_app_js_sandbox_prelude(),
        preload_files=[APP_JS],
    )

    assert res["visibleWithError"] is True
    assert res["showsCompletedWrongly"] is False
    assert res["showsFailureHeader"] is True
    assert res["hasDismissButton"] is True
    assert res["hiddenAfterClear"] is False
    assert res["clientUploadsSizeAfterClear"] == 1
    assert res["dismissedHasErr"] is False
    assert res["mixedShowsBoth"] is True

    assert len(res["embeddedAuthorHits"]) == 1
    assert res["embeddedAuthorHits"][0]["title"] == "乡土中国"
    assert "费孝通" in res["embeddedAuthorHits"][0]["meta"]

    assert len(res["roleHits"]) == 1
    assert res["roleHits"][0]["title"] == "A村访谈记录"
    assert "村支书老张" in res["roleHits"][0]["meta"]
