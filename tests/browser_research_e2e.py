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
        gaps=[{"kb": "theory", "title": "历史建议", "note": "保留理由", "priority": "high",
               "sub_kb": sub + "/建议分类"}],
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
    expect(report.locator("[data-gap-target]")).to_have_text("「建议分类」未建，将归入「核心理论」")
    viewport = page.viewport_size
    for width, height in [(1360, 900), (1024, 820), (940, 820), (850, 760)]:
        page.set_viewport_size(dict(width=width, height=height))
        assert report.evaluate("el => el.scrollWidth <= el.clientWidth + 1")
    page.set_viewport_size(viewport)
    page.locator("#btn-ai-import-gaps").click()
    expect(report.locator("[data-gap-target]")).to_have_text("核心理论")
    assert not (engine.config.theory_dir / sub / "建议分类").exists()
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
    page.get_by_role("button", name="确认并诊断").click()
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
    page.get_by_role("button", name="确认并诊断").click()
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
    assert "个人rag知识库" in text and "MCP" in text and "20 个工具" in text
    assert "PAPER_RAG_MCP_READ_ONLY=0" in text and "PAPER_RAG_MCP_READ_ONLY=1" not in text
    assert "PAPER_RAG_CONFIG" not in text and "sync_knowledge_base" in text and "add_kb_gap" in text
    page.context.grant_permissions(["clipboard-read", "clipboard-write"], origin=base)
    prompt_copy.click()
    expect(page.locator("#notification-label")).to_have_text("已复制")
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
    expect(page.locator("#notification-label")).to_have_text("已复制")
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
    page.locator("#btn-notifications").click()
    messages = page.locator("#notification-center #toast-container")
    expect(messages).to_be_visible()
    expect(messages).to_contain_text("已复制接入指令，请粘贴到助手的新对话中")
    expect(messages).to_contain_text("已复制本机 MCP 配置")
    page.locator("#btn-open-settings").click()
    expect(page.locator("#notification-center")).to_be_hidden()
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
    page.locator("#btn-notifications").click()
    expect(page.locator("#notification-center #task-dock")).to_contain_text("已完成批量摘要")
    page.keyboard.press("Escape")
    expect(page.locator("#notification-center")).to_be_hidden()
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
    expect(hit.get_by_text("核对影印页")).to_have_count(0)
    hit.get_by_text("查看原文", exact=True).click()
    expect(page.locator("#drawer-tab-preview")).to_be_visible()
    expect(page.locator(".matched-passage mark")).to_contain_text("灌区工程")
    expect(page.locator(".reading-context .earlier")).to_be_hidden()
    expect(page.locator(".reading-context .later")).to_be_hidden()
    page.locator(".reading-actions .check-scan").get_by_text("核对影印页").click()
    expect(page.locator("#drawer-title")).to_contain_text("水利志")
    expect(page.locator(".pdf-frame")).to_be_attached()
    assert page.locator(".pdf-frame").get_attribute("src").endswith("#page=2")
    page.locator("#btn-trigger-oxr").click()
    form = page.locator("#modal-oxr-form")
    expect(form.locator('[name="printed_page_start"]')).to_have_value("201")
    form.locator('[name="page_precision"]').check()
    expect(form.locator('[name="batch_pages"]')).to_be_disabled()
    print("PASS: printed-page search, original scan deep link and single-page OXR control")
    page.keyboard.press("Escape")
    page.locator("#btn-drawer-close").click()
    exercise_diagnosis_and_citations(page, engine, requests)
    exercise_project_gaps(page, engine, base, requests)
    exercise_theory_maintenance(page, engine, base, requests)


def exercise_diagnosis_and_citations(page, engine, requests):
    """Browser, actual SQLite inventory and mock AI service, no user data."""
    loc = page.locator
    page.set_viewport_size({"width": 1024, "height": 768})
    folder = engine.config.primary_dir / "default"
    transcript = folder / "访谈.txt"
    repeated = "受访者：就是那条河。\n"
    transcript.write_text(repeated + ("其他记录，原文不外发。\n" * 11500) + "\n"
                          + repeated + "访谈员：水利站（补访）？\n" + "后文材料。\n" * 500, encoding="utf-8")
    assert not engine.sync_primary().errors
    loc('#search-kb-toggle [data-kb="all"]').click()
    loc("#search-query-input").fill("")
    loc("#search-exact").fill("水利站（补访）？")
    loc("#btn-run-search").click()
    loc(".hit-card").filter(has_text="水利站").first.get_by_text("查看原文", exact=True).click()
    expect(loc(".matched-passage mark")).to_have_text("水利站（补访）？")
    expect(loc(".matched-passage mark")).to_be_in_viewport()
    expect(loc(".reading-context .earlier")).to_be_visible()
    original = len(loc(".preceding").inner_text())
    loc(".earlier").click()
    page.wait_for_function("n => document.querySelector('.preceding').innerText.length > n", arg=original)
    loc(".copy-passage").click()
    page.wait_for_function(r"""async () => {
        const text = await navigator.clipboard.readText();
        return text.includes('水利站（补访）？') && text.includes('访谈.txt') && /L\d+/.test(text);
    }""")
    page.keyboard.press("Escape")
    loc("#btn-global-search").click()
    loc("#global-search-input").fill("水利站")
    loc("#btn-gsearch-fulltext").click()
    loc(".gsearch-item").filter(has_text="水利站").filter(has_text="访谈").first.click()
    expect(loc(".matched-passage mark").first).to_contain_text("水利站")
    transcript.write_text("在应用外改写过的合成测试资料。", encoding="utf-8")
    loc(".copy-passage").click()
    expect(loc(".reading-notice")).to_contain_text("重新检索")
    page.keyboard.press("Escape")
    pdf = engine.config.theory_dir / "field.pdf"
    with pymupdf.open() as doc:
        for text in ("Beginning of the first page, river commission.", "sample-page-two vertical range"):
            doc.new_page().insert_text((65, 55), text)
        doc.save(pdf)
    assert not engine.sync_theory().errors
    loc("#search-exact").fill("sample-page-two")
    loc("#btn-run-search").click()
    loc(".hit-card").filter(has_text="sample-page-two").first.get_by_text("查看原文", exact=True).click()
    expect(loc(".reading-pdf mark")).to_have_text("sample-page-two")
    assert loc(".pdf-frame").get_attribute("src").endswith("#page=2")
    page.keyboard.press("Escape")
    loc("#search-exact").fill("")
    loc("#search-query-input").fill("测试：不在原文中的同义表达")
    loc("#search-mode").select_option("semantic")
    loc('#search-kb-toggle [data-kb="theory"]').click()
    loc("#btn-run-search").click()
    expect(loc("#btn-run-search")).to_be_enabled()
    loc(".hit-card").filter(has_text="模拟理论文献").first.get_by_text("查看原文", exact=True).click()
    expect(loc(".matched-passage")).to_be_visible()
    expect(loc(".matched-passage mark")).to_have_count(0)
    page.keyboard.press("Escape")
    print("PASS: long transcript, exact/semantic highlight, both search entries, citation, stale copy and cross-page PDF")

    for i in range(100):
        name = f"题录{i:03}.txt"
        (folder / name).write_text("测试正文内容", encoding="utf-8")
        engine.studio_store.upsert_annotation(kb="primary", project="default", relative_path=name,
            ai_summary="生成过的摘要" + "文"*210, note="私人手记")
    loc("#nav-dashboard").click()
    loc("#btn-dash-ai-analyze").click()
    expect(loc("#gap-mode")).to_have_value("full")
    expect(loc("#gap-summaries")).to_be_checked()
    expect(loc("#gap-notes")).not_to_be_checked()
    loc("#ai-gap-topic").fill("合成回归")
    calls = len(requests)
    run = loc("#btn-ai-run-analysis")
    run.click()
    dialog = loc("dialog.action-dialog")
    expect(dialog).to_contain_text("汇总 1 次")
    expect(dialog).to_contain_text("已有缺口")
    expect(dialog).to_contain_text("working-example")
    expect(dialog).to_contain_text("https://")
    assert len(requests) == calls
    dialog.get_by_text("取消", exact=True).click()
    assert len(requests) == calls
    run.click()
    dialog.get_by_text("确认并诊断").click()
    expect(loc("#gap-pending")).to_contain_text("上次诊断尚未完成")
    assert len(requests) == calls + 2 and "私人手记" not in str(requests[calls:])
    loads = len(requests)
    loc("#gap-pending button").click()
    expect(dialog).to_contain_text("仅重试剩余步骤")
    assert len(requests) == loads
    dialog.get_by_text("确认重试").click()
    expect(loc("#ai-gap-report-area .gap-coverage")).to_contain_text("未完成 0 份")
    assert [str(r["messages"]) for r in requests[calls:]].count(str(requests[calls]["messages"])) == 1
    expect(loc("[data-project-for]").first).to_have_value("default")
    loc("#btn-ai-import-gaps").click()
    expect(loc(".gap-import-result")).to_contain_text("已加入")
    assert any(g["project"] == "default" for g in engine.studio_store.list_gaps(kb="primary"))
    loc("#gap-mode").select_option("quick")
    loc("#gap-notes").check()
    start = len(requests)
    run.click()
    expect(dialog).to_contain_text("调用 AI 模型 1 次")
    dialog.get_by_text("确认并诊断").click()
    expect(loc("#ai-gap-report-area .gap-coverage")).to_contain_text("快速诊断")
    assert len(requests) == start + 1 and "私人手记" in str(requests[-1])
    assert loc("#modal-ai-gap-form").evaluate("el => el.scrollWidth <= el.clientWidth + 1")
    page.keyboard.press("Escape")
    loc("#btn-notifications").click()
    finished=loc("#notification-center .task-card.done").filter(has=loc(".gap-open")).first
    expect(finished).to_contain_text("诊断完成")
    finished.locator(".gap-open").click()
    expect(loc("#notification-center")).to_be_hidden()
    expect(loc("#ai-gap-report-area .gap-coverage")).to_contain_text("快速诊断")
    assert len(requests) == start+1
    page.keyboard.press("Escape")
    print("PASS: notification center opens the completed diagnosis without a new model request",flush=True)
    print("PASS: scope, explicit preflight, interrupted analysis, confirmed retry, project routing, quick sample")


def exercise_project_gaps(page, engine, base, requests):
    """Legacy global suggestions, late responses and new drafts stay in the right project."""
    first, second = "甲项目", "乙项目"
    for name in (first, second):
        engine.seed_primary_project_templates(name)
    (engine.config.primary_dir / second / "03_政策与档案" / "乡镇年鉴").mkdir(parents=True)
    store = engine.studio_store
    store.add_gap(kb="primary", project=first, title="甲的访谈", sub_kb="01_访谈转录")
    finished = store.add_gap(kb="primary", project=first, title="甲已完成")
    store.update_gap(finished["id"], status="done")
    store.save_ai_report(kb="all", gaps=[
        {"kb": "primary", "title": "无归属的旧建议", "sub_kb": "03_政策与档案/乡镇年鉴"},
        {"kb": "primary", "project": second, "title": "模型推荐的项目", "sub_kb": "01_访谈转录"},
    ])
    prior = len(requests)
    loc = page.locator
    page.goto(base, wait_until="domcontentloaded")
    page.evaluate("localStorage.setItem('paper_rag_research_topic', '旧版全局选题')")
    select = loc("#primary-project-select")
    titles = loc("#browser-gap-list .gap-title")
    draft = loc("#input-quick-gap-title")
    count = loc("#browser-gap-count")
    select.select_option(first)
    loc('.tree-item[data-kb="primary"][data-sub=""]').click()
    expect(titles).to_have_text(["甲的访谈"])
    draft.fill("甲未发送")
    loc("#chk-show-done-gaps").check()
    expect(titles).to_have_text(["甲的访谈", "甲已完成"])
    select.select_option(second)
    expect(count).to_have_text("0")
    expect(titles).to_have_count(0)
    expect(draft).to_have_value("")
    draft.fill("乙未发送")
    loc("#btn-browser-ai-analyze").click()
    expect(loc("#ai-gap-topic")).to_have_value("")
    page.keyboard.press("Escape")

    pending = []
    page.route("**/api/gaps?kb=primary*", lambda route: pending.append(route), times=1)
    select.select_option(first)
    expect(draft).to_have_value("甲未发送")
    page.wait_for_function("document.querySelector('#browser-gap-count').textContent === '…'")
    select.select_option(second)
    expect(count).to_have_text("0")
    assert len(pending) == 1
    pending[0].continue_()
    expect(draft).to_have_value("乙未发送")
    expect(titles).to_have_count(0)
    loc("#nav-dashboard").click()
    loc("#btn-dash-ai-analyze").click()
    choices = loc("[data-project-for]")
    expect(choices).to_have_count(2)
    for i in range(2):
        expect(choices.nth(i)).to_have_value("")
    loc("#btn-ai-import-gaps").click()
    expect(loc(".gap-import-result")).to_contain_text("选择归属项目")
    assert not store.list_gaps(kb="primary", project=second)
    choices.first.select_option(second)
    expect(loc('[data-gap-target="0"]')).to_have_text("政策与档案/乡镇年鉴")
    choices.first.select_option(first)
    expect(loc('[data-gap-target="0"]')).to_contain_text("未建，将归入「政策与档案」")
    choices.last.select_option(second)
    loc("#btn-ai-import-gaps").click()
    expect(loc(".gap-import-result")).to_contain_text("已加入 2 条")
    page.keyboard.press("Escape")
    loc("#btn-dash-ai-analyze").click()
    choices.first.select_option(second)
    loc(".ai-gap-chk").last.uncheck()
    loc("#btn-ai-import-gaps").click()
    expect(loc(".ai-gap-list")).to_contain_text("已在「甲项目」")
    expect(loc(".gap-import-result")).to_contain_text("归属未变")
    page.keyboard.press("Escape")
    expect(loc("#dash-gap-list")).to_contain_text("无归属的旧建议")
    loc('.tree-item[data-kb="primary"][data-sub=""]').click()
    expect(titles).to_have_text(["模型推荐的项目"])
    expect(draft).to_have_value("乙未发送")
    select.select_option(first)
    expect(count).to_have_text("2")
    expect(titles).to_have_text(["无归属的旧建议", "甲的访谈", "甲已完成"])
    loc('.tree-item[data-kb="primary"][data-sub="03_政策与档案"]').click()
    expect(titles).to_have_text(["无归属的旧建议"])
    expect(draft).to_have_value("")
    select.select_option(second)
    expect(titles).to_have_text(["模型推荐的项目"])
    assert len(requests) == prior
    print("PASS: project-specific gaps, drafts, delayed responses and global import routing")


def exercise_theory_maintenance(page, engine, base, requests):
    """Keep an uncreated folder's gap accessible without creating a directory."""
    previous = len(requests)
    sub = "01_核心理论/拟设子库"
    store = engine.studio_store
    gap = store.add_gap(kb="theory", title="待补资料演练", sub_kb=sub, source="ai")
    page.goto(base, wait_until="domcontentloaded")
    loc = page.locator
    expect(loc("#dash-gap-list")).to_contain_text(gap["title"])
    loc("#btn-global-search").click()
    loc("#global-search-input").fill(gap["title"])
    loc(".gsearch-item").filter(has_text="理论缺口").first.click()
    expect(loc("#browser-title")).to_have_text("全部理论文献")
    expect(loc(f'#browser-gap-list [data-gap-id="{gap["id"]}"]')).to_be_in_viewport()
    assert not (engine.config.theory_dir / sub).exists()
    assert store.list_gaps(kb="theory", sub_kb=sub) == [gap]
    with pymupdf.open() as pdf:
        pdf.new_page().insert_text((72, 72), "Repeated upload fixture for a folder with examples.")
        data = pdf.tobytes()
    loc("#chk-auto-sync").uncheck()
    with page.expect_response("**/api/file/upload") as response:
        loc("#file-upload-input").set_input_files([
            {"name":f"示例{n}.pdf", "mimeType":"application/pdf", "buffer":data} for n in (1, 2)
        ])
    result = response.value.json()
    assert result["saved"] == result["skipped_duplicates"] == ["示例1.pdf"]
    expect(loc("#toast-container")).to_contain_text("同一目录已有 1 份")
    assert not (engine.config.theory_dir / "示例2.pdf").exists()
    assert len(requests) == previous
    print("PASS: missing suggested folder keeps gap reachable; repeated PDF uploaded once")


def main(checks=exercise):
    with tempfile.TemporaryDirectory(prefix="pr-ai-") as temp, socket.socket() as sock:
        cfg = load_config(_write_test_config(Path(temp).resolve()))
        cfg.ensure_directories()
        engine = DualKnowledgeEngine(cfg, embedder=DeterministicTestEmbedder(dim=1024),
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

        diagnosis_calls = 0
        def fake(**kw):
            nonlocal diagnosis_calls
            requests.append(kw)
            time.sleep(0.1)
            if kw["model"] == "unavailable-example":
                raise _service_error(503, {"error": {
                    "code": "model_not_found",
                    "message": "No available channel for model unavailable-example under group hidden-group",
                }})
            if "合成回归" in kw["messages"][1]["content"]:
                diagnosis_calls += 1
                if diagnosis_calls == 2:
                    raise _service_error(503, {})
                return '{"writing_advice":"已完成分析","gaps":[{"kb":"primary","project":"P1","title":"合成补访"}]}'
            return "模型模拟结果"

        sock.bind(("127.0.0.1", 0))
        base = f"http://127.0.0.1:{sock.getsockname()[1]}"
        app = create_app(engine=engine, llm_transport_override=fake)
        # Closing Chromium can reset a streaming connection while Windows is
        # still delivering the final event. Give requests time to drain, then
        # cancel only this fixture's abandoned connections and run ASGI shutdown.
        server = uvicorn.Server(uvicorn.Config(
            app, log_level="warning", lifespan="on", timeout_graceful_shutdown=3,
        ))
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
                    # Dispose contexts before the browser process, so event
                    # streams and downloads can close in their owning page.
                    for context in list(browser.contexts):
                        context.close()
                finally:
                    browser.close()
        finally:
            server.should_exit = True
            thread.join(20)
            assert not thread.is_alive(), "Studio fixture did not finish shutdown"
            assert server.lifespan.shutdown_event.is_set() and not server.lifespan.shutdown_failed
            engine.close()
            # Check on Windows that the corrected index is no longer open.
            corrected = cfg.index_dir / "corrected.db"
            if corrected.is_file():
                probe = corrected.with_suffix(".closed")
                corrected.rename(probe)
                probe.rename(corrected)


if __name__ == "__main__":
    main()
