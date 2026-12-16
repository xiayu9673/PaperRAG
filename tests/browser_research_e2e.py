"""Exercise Studio's research tools on an isolated loopback server without an AI account."""
import json
import socket
import tempfile
import threading
import time
import tomllib
from pathlib import Path

import pymupdf
import uvicorn
from playwright.sync_api import expect, sync_playwright

from paper_rag.config import load_config
from paper_rag.indexer import DualKnowledgeEngine
from paper_rag.llm_client import _service_error
from paper_rag.pdf_tools import slice_pdf_pages
from paper_rag.web_server import create_app
from tests.test_rag_pipeline import DeterministicTestEmbedder, DeterministicTestReranker, _write_test_config


def exercise_gap_checklist(page, engine):
    sub = "01_核心理论"
    engine.studio_store.save_ai_report(
        kb="theory", sub_kb=sub,
        gaps=[{"kb": "theory", "title": "历史建议", "note": "保留理由", "priority": "high"}],
    )
    submitted = []
    def record_gap(request):
        if request.method == "POST" and request.url.endswith("/api/gaps"):
            submitted.append(request.post_data_json)
    page.on("request", record_gap)
    page.locator("#nav-dashboard").click()
    page.locator("#btn-dash-add-gap").click()
    form = page.locator("#modal-gap-form")
    expect(form.locator('[name="priority"]')).to_have_count(0)
    page.locator("#mg-sub").select_option(sub)
    form.locator('[name="title"]').fill("补充综述")
    form.locator('[name="note"]').fill("手动备注")
    page.locator("#btn-add-gap-submit").click()
    dashboard = page.locator("#dash-gap-list")
    expect(dashboard).to_contain_text("手动备注")
    page.locator(f'.tree-item[data-kb="theory"][data-sub="{sub}"]').click()
    listing = page.locator("#browser-gap-list")
    expect(listing).to_contain_text("补充综述")
    expect(page.locator("#form-quick-gap select")).to_have_count(0)
    page.locator("#input-quick-gap-title").fill("核对年鉴")
    page.locator('#form-quick-gap button[type="submit"]').click()
    titles = listing.locator(".gap-title")
    expect(titles).to_have_text(["核对年鉴", "补充综述"])
    listing.locator(".gap-toggle").first.check()
    expect(titles).to_have_text(["补充综述"])
    page.locator("#chk-show-done-gaps").check()
    expect(titles).to_have_text(["补充综述", "核对年鉴"])
    page.locator("#btn-browser-ai-analyze").click()
    report = page.locator("#ai-gap-report-area")
    expect(report).to_contain_text("保留理由")
    page.locator("#btn-ai-import-gaps").click()
    expect(titles).to_have_text(["历史建议", "补充综述", "核对年鉴"])
    expect(listing).to_contain_text("AI 建议")
    expect(page.locator("#browser-gap-count")).to_have_text("2")
    assert len(submitted) == 3 and all("priority" not in item for item in submitted)
    assert not any(word in area.text_content() for area in (dashboard, listing, report)
                   for word in ("高优先", "中优先", "低优先", "优先级"))
    page.locator("#btn-modal-close").click()
    listing.locator(".done .gap-toggle").uncheck()
    expect(page.locator("#browser-gap-count")).to_have_text("3")
    listing.locator(".gap-item").filter(has_text="核对年鉴").locator(".gap-delete").click()
    expect(titles).to_have_text(["历史建议", "补充综述"])
    page.remove_listener("request", record_gap)
    print("PASS: global, quick and AI gap entry without priorities, notes, ordering, completion and deletion")


def exercise_model_recovery(page, requests):
    page.locator("#btn-open-settings").click()
    page.locator('[data-settings-tab="llm"]').click()
    page.locator("#llm-model-input").fill("unavailable-example")
    page.locator("#btn-llm-test").click()
    expect(page.locator("#llm-test-result.err")).to_contain_text("模型暂时不可用")
    page.locator("#btn-llm-save").click()
    expect(page.locator("#modal-backdrop")).to_be_hidden()

    page.locator("#file-table-body tr").first.click()
    page.locator("#btn-doc-ai-summary").click()
    expect(page.locator("#drawer-ai-summary .model-issue")).to_contain_text("模型暂时不可用")
    expect(page.locator("#drawer-ai-summary")).to_contain_text("模型模拟结果")
    page.keyboard.press("Escape")
    page.locator("#btn-browser-ai-analyze").click()
    page.locator(".ai-gap-chk").first.uncheck()
    page.locator("#ai-gap-topic").fill("水利设施的日常维护")
    run = page.locator("#btn-ai-run-analysis")
    run.click()
    issue = page.locator("#ai-gap-error")
    expect(issue).to_contain_text("当前选择的 AI 模型暂时不可用")
    expect(issue).to_contain_text("测试连接")
    expect(run).to_have_text("重试诊断")
    expect(page.locator("#ai-gap-report-area")).to_contain_text("历史建议")
    expect(page.locator(".toast.error")).to_have_count(0)
    assert all(raw not in issue.inner_text() for raw in ("HTTP", "model_not_found", "hidden-group", "503"))
    calls = len(requests)
    settings = issue.get_by_role("button", name="打开模型设置")
    settings.click()
    expect(page.locator("#llm-model-input")).to_have_value("unavailable-example")
    page.keyboard.press("Escape")
    expect(issue).to_be_visible()
    settings.click()
    page.locator("#llm-model-input").fill("working-example")
    page.locator("#btn-llm-save").click()
    expect(page.locator("#ai-gap-topic")).to_have_value("水利设施的日常维护")
    expect(page.locator(".ai-gap-chk").first).not_to_be_checked()
    expect(issue).to_be_hidden()
    assert len(requests) == calls
    run.click()
    expect(page.locator("#ai-gap-report-area")).to_contain_text("模型模拟结果")
    expect(issue).to_be_hidden()
    assert len(requests) == calls + 1
    page.locator("#btn-modal-close").click()
    print("PASS: model unavailable, preserved report and summary, settings return and explicit retry")


def exercise_reading_layout(page, engine):
    """Check actual rendered heights including long AI answers, without calling a model."""
    path = "01_核心理论/文献 0.md"
    previous = engine.studio_store.get_annotation("theory", path)["ai_summary"]
    engine.studio_store.upsert_annotation(
        kb="theory", relative_path=path,
        ai_summary="\n".join(f"- **发现 {i}** " + "整理维护记录，对照实地观察。" * 8 for i in range(10)),
    )
    page.set_viewport_size({"width": 1024, "height": 768})
    page.locator(f'#file-table-body tr[data-rel="{path}"]').click()
    toggle = page.locator("#btn-doc-ai-toggle")
    expect(toggle).to_have_attribute("aria-expanded", "false")
    body = page.locator(".drawer-body")
    before = body.bounding_box()["height"]
    toggle.click()
    expect(page.locator("#doc-ai-text")).to_be_visible()
    after = body.bounding_box()["height"]
    assert min(before, after) >= 384, (before, after)
    assert page.locator("#doc-drawer").evaluate("el => el.scrollWidth <= el.clientWidth")
    page.keyboard.press("Escape")
    engine.studio_store.upsert_annotation(kb="theory", relative_path=path, ai_summary=previous)
    page.set_viewport_size({"width": 1280, "height": 820})
    page.locator("#btn-global-search").click()
    field = page.locator("#global-search-input")
    field.fill("文献")
    assert field.evaluate("""el => el.dispatchEvent(new KeyboardEvent(
        'keydown', {key:'Enter',isComposing:true,cancelable:true,bubbles:true}))""")
    expect(field).to_be_visible()
    page.keyboard.press("Escape")
    print(f"PASS: 1024x768 preview heights {before}/{after}, IME Enter left untouched", flush=True)


def expect_clipboard(page, expected):
    # Windows' native clipboard may use CRLF. Preserve every other character,
    # including the quoting, drive separators and final newline in TOML/JSON.
    page.wait_for_function(
        r"async value => (await navigator.clipboard.readText()).replace(/\r\n/g, '\n') === value",
        arg=expected,
    )


def exercise(page, engine, base, requests):
    page.goto(base + "/#mcp", wait_until="domcontentloaded")
    cards = page.locator('[data-settings-pane="mcp"] > details')
    expect(cards.locator("summary")).to_have_text(["用自然语言接入", "手动复制配置"])
    prompt = page.locator("#mcp-prompt")
    prompt_copy = page.locator("#btn-copy-mcp-prompt")
    attach = page.locator("#mcp-include-paths")
    expect(prompt).to_be_visible()
    expect(attach).to_be_enabled()
    expect(attach).not_to_be_checked()
    copy = page.locator("#btn-copy-mcp")
    expect(copy).to_be_hidden()
    text = prompt.input_value()
    assert "个人rag知识库" in text and "MCP" in text and "12 个工具" in text
    assert "PAPER_RAG_MCP_READ_ONLY=0" in text and "PAPER_RAG_MCP_READ_ONLY=1" not in text
    assert "PAPER_RAG_CONFIG" not in text and "sync_knowledge_base" in text and "add_kb_gap" in text
    page.context.grant_permissions(["clipboard-read", "clipboard-write"], origin=base)
    prompt_copy.click()
    expect(page.get_by_text("已复制接入指令，请粘贴到助手的新对话中", exact=True)).to_be_visible()
    expect_clipboard(page, text)
    attach.check()
    extended = prompt.input_value()
    assert json.dumps(str(engine.config.config_path.resolve()), ensure_ascii=False) in extended
    assert "PAPER_RAG_MCP_READ_ONLY=0" in extended and "api_key" not in extended.lower()
    prompt_copy.click()
    expect_clipboard(page, extended)
    cards.nth(1).locator("summary").click()
    expect(copy).to_be_visible()
    expect(copy).to_be_enabled()
    preview = page.locator("#mcp-preview")
    assert tomllib.loads(preview.input_value())["mcp_servers"]["paper-rag"]["env"]["PAPER_RAG_MCP_READ_ONLY"] == "1"
    copy.click()
    expect(page.get_by_text("已复制本机 MCP 配置", exact=True)).to_be_visible()
    expect_clipboard(page, preview.input_value())
    page.locator("#mcp-mode").select_option("full")
    page.locator("#mcp-format").select_option("json")
    expect(copy).to_be_enabled()
    assert json.loads(preview.input_value())["mcpServers"]["paper-rag"]["env"]["PAPER_RAG_MCP_READ_ONLY"] == "0"
    assert prompt.input_value() == extended
    attach.uncheck()
    assert prompt.input_value() == text
    cards.nth(0).locator("summary").click()
    expect(prompt).to_be_hidden()
    expect(copy).to_be_visible()
    page.locator("#btn-modal-close").click()
    page.locator("#btn-open-settings").click()
    page.locator('[data-settings-tab="mcp"]').click()
    expect(prompt).to_be_visible()
    expect(copy).to_be_hidden()
    expect(attach).not_to_be_checked()
    assert prompt.input_value() == text
    assert not requests
    print("PASS: natural-language and manual MCP setup, defaults, path opt-in, clipboard and permissions")
    page.locator('[data-settings-tab="llm"]').click()
    provider = page.locator("#llm-provider-select")
    key = page.locator("#llm-api-key")
    for service, suffix in [("anthropic", "/v1/messages"), ("gemini", ":generateContent")]:
        provider.select_option(service)
        expect(key).to_have_value("")
        key.fill(f"synthetic-{service}")
        page.locator("#btn-llm-test").click()
        expect(page.locator("#llm-test-result.ok")).to_be_visible()
        expect(page.locator("#llm-test-result.ok")).to_contain_text("连接成功")
        assert requests[-1]["url"].endswith(suffix)
    page.locator("#btn-llm-save").click()
    expect(page.locator("#modal-backdrop")).to_be_hidden()
    page.locator('.tree-item[data-kb="theory"][data-sub="01_核心理论"]').click()
    page.locator("#btn-batch-summary").click()
    expect(page.locator("#batch-start")).to_be_disabled()
    page.locator(".batch-item input").first.check()
    expect(page.locator("#batch-start")).to_contain_text("生成 1 份")
    page.locator("#batch-all").click()
    expect(page.locator("#batch-start")).to_contain_text("生成 2 份")
    page.locator("#batch-concurrency").select_option("2")
    page.locator("#batch-start").click()
    expect(page.locator("#modal-backdrop")).to_be_hidden()
    expect(page.locator("#task-dock")).to_contain_text("已完成批量摘要")
    assert len(requests) == 4
    page.locator("#btn-batch-summary").click()
    page.locator("#batch-all").click()
    expect(page.locator("#batch-start")).to_be_disabled()
    expect(page.locator("#batch-count")).to_contain_text("跳过 2 份")
    page.keyboard.press("Escape")
    page.locator("#file-table-body tr").first.click()
    expect(page.locator("#doc-drawer")).to_contain_text("模型模拟结果")
    page.keyboard.press("Escape")
    page.locator('.tree-item[data-kb="primary"][data-sub=""]').click()
    page.locator("#btn-batch-summary").click()
    page.locator("#batch-all").click()
    expect(page.locator("#batch-start")).to_be_disabled()
    page.locator("#batch-consent").check()
    expect(page.locator("#batch-start")).to_be_enabled()
    page.locator("#batch-clear").click()
    expect(page.locator("#batch-consent")).not_to_be_checked()
    page.keyboard.press("Escape")
    assert len(requests) == 4
    print("PASS: native provider switches, connection tests, batch selection, task progress, skip existing, primary consent")
    exercise_gap_checklist(page, engine)
    assert len(requests) == 4
    exercise_reading_layout(page, engine)
    exercise_model_recovery(page, requests)
    page.locator("#nav-search").click()
    page.locator("#search-query-input").fill("灌区工程")
    page.locator("#btn-run-search").click()
    hit = page.locator(".hit-card").filter(has_text="原书页码 p.202 | PDF p.2")
    hit.get_by_text("查看原文", exact=True).click()
    expect(page.locator("#drawer-tab-preview")).to_be_visible()
    page.keyboard.press("Escape")
    hit.get_by_text("核对影印页").click()
    expect(page.locator("#drawer-title")).to_contain_text("水利志")
    expect(page.locator(".pdf-frame")).to_be_attached()
    assert page.locator(".pdf-frame").get_attribute("src").endswith("#page=2")
    page.locator("#btn-trigger-oxr").click()
    form = page.locator("#modal-oxr-form")
    expect(form.locator('[name="printed_page_start"]')).to_have_value("201")
    form.locator('[name="page_precision"]').check()
    expect(form.locator('[name="batch_pages"]')).to_be_disabled()
    print("PASS: printed-page search, original scan deep link and single-page OXR control")


def main(checks=exercise):
    with tempfile.TemporaryDirectory(prefix="pr-ai-") as temp, socket.socket() as sock:
        cfg = load_config(_write_test_config(Path(temp).resolve()))
        cfg.ensure_directories()
        engine = DualKnowledgeEngine(cfg, embedder=DeterministicTestEmbedder(),
                                     reranker=DeterministicTestReranker())
        engine.seed_theory_templates()
        (cfg.primary_dir / "default").mkdir(parents=True, exist_ok=True)
        (cfg.primary_dir / "default" / "example.md").write_text("模拟研究资料", encoding="utf-8")
        for i in range(2):
            (cfg.theory_dir / "01_核心理论" / f"文献 {i}.md").write_text(f"模拟理论文献 {i}", encoding="utf-8")
        src = Path(temp) / "志书.pdf"
        with pymupdf.open() as pdf:
            for _ in range(4):
                pdf.new_page()
            pdf.save(src)
        dest = cfg.theory_dir / "水利志.pdf"
        slice_pdf_pages(src, dest, page_start=2, page_end=4, printed_page_start=201)
        dest.with_suffix(".oxr.md").write_text(
            "# 水利志\n\n## [原书页码 p.201 | PDF p.1]\n\n第一章\n\n"
            "## [原书页码 p.202 | PDF p.2]\n\n灌区工程实施情况记录。", encoding="utf-8")
        assert not engine.sync_theory().errors
        requests = []

        def fake(**kw):
            requests.append(kw)
            time.sleep(0.1)
            if kw["model"] == "unavailable-example":
                raise _service_error(503, {"error": {
                    "code": "model_not_found",
                    "message": "No available channel for model unavailable-example under group hidden-group",
                }})
            return "模型模拟结果"

        sock.bind(("127.0.0.1", 0))
        base = f"http://127.0.0.1:{sock.getsockname()[1]}"
        app = create_app(engine=engine, llm_transport_override=fake)
        server = uvicorn.Server(uvicorn.Config(app, log_level="warning"))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            for _ in range(100):
                if server.started:
                    break
                time.sleep(0.05)
            assert server.started
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch(headless=True, channel="chromium")
                try:
                    page = browser.new_page(viewport={"width": 1280, "height": 820})
                    errors = []
                    page.on("pageerror", lambda e: errors.append(str(e)))
                    page.set_default_timeout(10000)
                    page.set_default_navigation_timeout(30000)
                    checks(page, engine, base, requests)
                    assert not errors, errors
                finally:
                    browser.close()
        finally:
            server.should_exit = True
            thread.join(10)
            engine.close()


if __name__ == "__main__":
    main()
