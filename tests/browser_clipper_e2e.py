"""Native Chromium / MV3 regression. Run separately from the offline pytest suite.

The temporary extension copy gets access only to intercepted test fixtures in
addition to Studio. This stands in for clicking the pinned extension (activeTab).
The real popup, service worker, injected scripts, Studio and database run unchanged
except for Studio's ephemeral port. No requests reach a publication or external API.
"""

import json
import io
import shutil
import socket
import tempfile
import threading
import time
from pathlib import Path

import uvicorn
from PIL import Image
from playwright.sync_api import expect, sync_playwright

from paper_rag.clipper import unpacked_clipper_origin
from paper_rag.config import load_config
from paper_rag.indexer import DualKnowledgeEngine
from paper_rag.web_server import create_app
from tests.test_rag_pipeline import (
    DeterministicTestEmbedder, DeterministicTestReranker, _write_test_config,
)
from tests.clipper_academic_cases import ACADEMIC_HOSTS, exercise_academic
from tests.clipper_batch_cases import CNKI, exercise_batches

NEWS = "https://news.example.test/notice"
ARTICLE = """<!doctype html><html><head><meta charset="utf-8"><title>试点村灌溉公告</title>
<meta property="og:site_name" content="金溪镇水利办">
<meta name="PubDate" content="2026-11-24 17:00"></head><body>
<article><h1 style="color:rgb(30, 60, 90);font-size:27px">试点村灌溉公告</h1>
<p>公告全文，河堤修缮试点计划将于下周启动。村民可到合作社登记。</p>
<table><tr><th>地点</th><td>柳堤村</td></tr></table>
<img data-src="https://img.example.test/lazy.jpg" alt="延迟加载图片">
<img data-src="https://img.example.test/lazy.jpg" alt="重复图片">
<img data-src="https://img.example.test/secret.jpg?token=discard-query" alt="带凭据图片">
<img data-src="https://img.example.test/denied.jpg" alt="受限图片">
<form><input value="sensitive-value"><textarea>form-private</textarea></form>
<div hidden>hidden-secret</div><div contenteditable="true">unsent-note</div>
<script>window.pageCredential = "private-script";</script>
</article></body></html>"""


def prepare_extension(root, base):
    ext = root / "extension"
    shutil.copytree(Path(__file__).resolve().parents[1] / "browser_extension", ext)
    manifest = ext / "manifest.json"
    cfg = json.loads(manifest.read_text(encoding="utf-8"))
    cfg["host_permissions"] = [base + "/*", "https://news.example.test/*", f"https://{CNKI}/*",
                               *(f"https://{host}/*" for host in ACADEMIC_HOSTS)]
    manifest.write_text(json.dumps(cfg, ensure_ascii=False), encoding="utf-8")
    for rel in ("background/service_worker.js", "popup/popup.html"):
        file = ext / rel
        file.write_text(file.read_text(encoding="utf-8").replace("http://127.0.0.1:8765", base), encoding="utf-8")
    return ext


def exercise(root, base, engine, ext):
    with sync_playwright() as pw:
        context = pw.chromium.launch_persistent_context(
            str(root / "profile"), headless=True, channel="chromium",
            args=[f"--disable-extensions-except={ext}", f"--load-extension={ext}"],
        )
        try:
            context.set_default_timeout(15000)
            context.set_default_navigation_timeout(30000)
            worker = context.service_workers[0] if context.service_workers else context.wait_for_event("serviceworker")
            actual_origin = worker.url.split("/background/")[0]
            expected_origin = unpacked_clipper_origin(ext)
            assert actual_origin == expected_origin, (actual_origin, expected_origin, ext.name)
            context.route("https://news.example.test/**", lambda route: route.fulfill(
                status=200, content_type="text/html; charset=utf-8", body=ARTICLE))
            studio = context.new_page()
            studio.goto(base + "/#clipper", wait_until="domcontentloaded")
            cards = studio.locator('[data-settings-pane="clipper"] > details')
            expect(cards.locator("summary")).to_have_text([
                "首次安装说明（Chrome / Edge 通用）",
                "Chrome / Edge 采集插件",
                "网页快照与知网采集说明",
            ])
            expect(cards.nth(0).locator("ol")).to_be_visible()
            expect(studio.locator("#btn-clipper-reveal-dir")).to_be_visible()
            guide = studio.locator(".clipper-guide")
            expect(guide.get_by_text("网页快照与知网采集说明", exact=True)).to_be_visible()
            expect(guide.locator("section").first).not_to_be_visible()
            guide.locator("summary").click()
            expect(guide.locator("section").first).to_be_visible()
            expect(guide.locator("section")).to_have_count(4)
            expect(guide).to_contain_text("万方、维普与 Google Scholar")
            expect(guide).to_contain_text("每批最多 20 篇")
            expect(guide).to_contain_text("下载离线网页")
            expect(guide).to_contain_text("只有 CAJ")
            expect(guide).to_contain_text("扩展商店")
            expect(studio.locator("#clipper-issue, #clipper-pairing")).to_have_count(0)
            expect(studio.locator("#modal-body")).not_to_contain_text("配对")
            cards.nth(0).locator("summary").click()
            expect(cards.nth(0).locator("ol")).not_to_be_visible()
            expect(studio.locator("#btn-clipper-reveal-dir")).to_be_visible()
            cards.nth(1).locator("summary").click()
            expect(studio.locator("#btn-clipper-reveal-dir")).not_to_be_visible()
            expect(guide.locator("section").first).to_be_visible()
            studio.locator("#btn-modal-close").click()
            studio.locator("#btn-open-settings").click()
            expect(cards.nth(0).locator("ol")).to_be_visible()
            expect(studio.locator("#btn-clipper-reveal-dir")).to_be_visible()
            expect(guide.locator("section").first).not_to_be_visible()
            print("PASS: Studio guide opens, collapses and covers offline snapshots, CNKI and site restrictions", flush=True)
            news = context.new_page()
            image_requests = []
            jpg = io.BytesIO()
            Image.new("RGB", (70, 42), "green").save(jpg, format="JPEG")

            def image_request(route):
                image_requests.append(route.request)
                if "denied" in route.request.url:
                    route.fulfill(status=403, body="unavailable")
                else:
                    route.fulfill(status=200, content_type="image/jpeg", body=jpg.getvalue(),
                                  headers={"Access-Control-Allow-Origin": "*"})

            context.route("https://img.example.test/**", image_request)
            news.goto(NEWS + "?id=37&token=discard-query")

            def popup():
                news.bring_to_front()
                with context.expect_page() as event:
                    worker.evaluate("""() => chrome.tabs.create({
                      url:chrome.runtime.getURL('popup/popup.html'), active:false
                    })""")
                return event.value

            panel = popup()
            expect(panel.locator("#pair-form, #pair-code")).to_have_count(0)
            expect(panel.locator("#conn-text")).to_have_text("已连接")
            expect(panel.locator("#btn-save-snapshot")).to_be_visible()
            expect(panel.locator("#field-target option").first).to_have_text("理论库 · 核心理论")
            panel.close()
            panel = popup()
            expect(panel.locator("#btn-save-snapshot")).to_be_visible()
            expect(panel.locator("#field-journal")).to_have_value("金溪镇水利办")
            expect(panel.locator("#field-year")).to_have_value("2026-11-24 17:00")
            panel.locator("#btn-save-snapshot").click()
            expect(panel.locator("#status-banner")).to_contain_text("网页快照已保存")
            files = list(engine.config.theory_dir.rglob("*.snapshot.md"))
            assert len(files) == 1
            assert not image_requests
            page = files[0].with_suffix(".html")
            for item in [files[0], page]:
                saved = item.read_text(encoding="utf-8")
                for excluded in ("private-script", "sensitive-value", "form-private", "hidden-secret",
                                 "unsent-note", "discard-query", "<script", "X-PaperRAG-Token"):
                    assert excluded not in saved
                assert "金溪镇水利办" in saved and "柳堤村" in saved and NEWS + "?id=37" in saved
            for _ in range(100):
                hits = engine.search_theory("河堤修缮", exact_phrase="河堤修缮试点", rerank=False)
                if hits:
                    break
                time.sleep(0.1)
            assert hits and hits[0].relative_path.endswith(".snapshot.md")
            print("PASS: fresh install connected directly, re-opened, captured and indexed a filtered article", flush=True)

            reader = context.new_page()
            reader.goto(base, wait_until="domcontentloaded")
            reader.locator('.tree-item[data-kb="theory"][data-sub=""]').click()
            reader.locator('#file-table-body tr[data-rel$=".snapshot.md"]').click()
            with context.expect_page() as opened:
                reader.get_by_text("查看采集时的页面", exact=True).click()
            archive = opened.value
            expect(archive.locator("article h1")).to_have_css("font-size", "27px")
            expect(archive.locator("article td")).to_have_text("柳堤村")
            assert not archive.locator("script,form,iframe,input").count()
            with reader.expect_download() as downloaded:
                reader.get_by_text("下载离线网页", exact=True).click()
            offline = root / "standalone.html"
            downloaded.value.save_as(offline)
            assert offline.read_bytes() == page.read_bytes()
            standalone = context.new_page()
            outgoing = []
            standalone.on("request", lambda req: outgoing.append(req.url) if req.url.startswith(("http:", "https:")) else None)
            standalone.route("http**://**/*", lambda route: route.abort())
            standalone.goto(offline.as_uri())
            expect(standalone).to_have_title("试点村灌溉公告")
            expect(standalone.locator(".record")).to_contain_text("金溪镇水利办")
            expect(standalone.locator(".record")).to_contain_text("2026-11-24 17:00")
            expect(standalone.locator("article p")).to_contain_text("河堤修缮试点")
            expect(standalone.locator("article td")).to_have_text("柳堤村")
            expect(standalone.locator("article h1")).to_have_css("font-size", "27px")
            assert not outgoing
            standalone.close()
            print("PASS: Studio and standalone HTML preserved source, date, text, table and layout; 0 HTTP requests", flush=True)

            panel.locator("#snapshot-images").check()
            panel.locator("#btn-save-snapshot").click()
            expect(panel.locator("#status-banner")).to_contain_text("已存 2 张图片")
            assert sorted(q.url.rsplit("/", 1)[-1] for q in image_requests) == ["denied.jpg", "lazy.jpg"]
            assert all("referer" not in q.all_headers() and "cookie" not in q.all_headers() for q in image_requests)
            enhanced = next(f for f in engine.config.theory_dir.rglob("*.snapshot.html") if f != page)
            html = enhanced.read_text(encoding="utf-8")
            assert "img.example.test" not in html and "discard-query" not in html
            assert html.count("data:image/jpeg;base64,") == 2 and "2 张图片未能离线保存" in html
            viewer = context.new_page()
            viewer.on("request", lambda req: outgoing.append(req.url) if req.url.startswith(("http:", "https:")) else None)
            viewer.goto(enhanced.as_uri())
            assert viewer.locator("img").evaluate_all("imgs => imgs.every(i => i.naturalWidth === 70)")
            assert not outgoing
            viewer.close()
            files = list(engine.config.theory_dir.rglob("*.snapshot.md"))
            assert len(files) == 2
            print("PASS: optional lazy image recovery, duplicates, blocked resources and offline playback", flush=True)

            news.locator("article").evaluate("""el => el.innerHTML = '<input type="password">'""")
            panel.locator("#btn-save-snapshot").click()
            expect(panel.locator("#status-banner")).to_contain_text("登录表单")
            expect(panel.locator("#status-banner")).to_contain_text("打开文章正文")
            news.locator("article").evaluate("el => el.textContent = 'a'.repeat(500001)")
            panel.locator("#btn-save-snapshot").click()
            expect(panel.locator("#status-banner")).to_contain_text("过大")
            expect(panel.locator("#status-banner")).to_contain_text("单篇文章")
            news.locator("article").evaluate("el => el.textContent = '短页'")
            panel.locator("#btn-save-snapshot").click()
            expect(panel.locator("#status-banner")).to_contain_text("等待正文加载完成")
            assert list(engine.config.theory_dir.rglob("*.snapshot.md")) == files
            print("PASS: restricted pages and size limits blocked further imports", flush=True)
            panel.close()
            context.route("https://news.example.test/article.pdf", lambda r: r.fulfill(status=403, body="blocked"))
            news.evaluate("""() => document.head.insertAdjacentHTML('beforeend',
                '<meta name="citation_title" content="模拟论文"><meta name="citation_pdf_url" content="/article.pdf">')""")
            panel = popup()
            panel.locator("#btn-save-direct").click()
            banner = panel.locator("#status-banner")
            expect(banner).to_contain_text("等待页面下载")
            assert not any(word in banner.inner_text() for word in ("HTTP", "403", "CORS", "同源", "登录态"))
            panel.close()
            print("PASS: feedback cases 16-19, manual download and snapshot recovery instructions", flush=True)
            exercise_academic(context, news, popup, engine)
            exercise_batches(context, news, popup, engine, worker, root)
        finally:
            context.close()


def main():
    with tempfile.TemporaryDirectory(prefix="pr-browser-") as temp, socket.socket() as sock:
        # Chromium hashes the supplied path spelling, including 8.3 aliases on
        # Windows. Load the exact canonical directory Studio shows to the user.
        root = Path(temp).resolve()
        engine = DualKnowledgeEngine(
            load_config(_write_test_config(root)), embedder=DeterministicTestEmbedder(),
            reranker=DeterministicTestReranker(),
        )
        engine.seed_theory_templates()
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        base = f"http://127.0.0.1:{port}"
        ext = prepare_extension(root, base)
        app = create_app(engine=engine, extension_dir_override=ext, downloads_dir_override=root / "downloads",
                         trash_dir_override=root / "trash")
        server = uvicorn.Server(uvicorn.Config(app, log_level="warning"))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            for _ in range(100):
                if server.started:
                    break
                time.sleep(0.05)
            assert server.started
            exercise(root, base, engine, ext)
        finally:
            server.should_exit = True
            thread.join(timeout=10)
            engine.close()


if __name__ == "__main__":
    main()
