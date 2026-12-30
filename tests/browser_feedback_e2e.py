"""Reproduce the Studio error audit using synthetic files, a temporary KB and no cloud calls."""
from unittest.mock import patch

import httpx
import pymupdf
from playwright.sync_api import expect

from paper_rag import oxr_client, ris_importer
from paper_rag.config import set_llm_config
from tests.browser_research_e2e import main


def check_error(locator, expected):
    expect(locator).to_be_visible()
    expect(locator).to_contain_text(expected)
    text = locator.inner_text()
    for marker in ("Failed to fetch", "Traceback", "HTTP", "synthetic-private", "request_id",
                   "/private/", "/Users/", "C:\\", "model_not_found", "[Errno", "JSON"):
        assert marker not in text, text


def exercise(page, engine, base, requests):
    loc = page.locator
    folder = engine.config.config_path.parent
    sub = "01_核心理论"
    store = engine.studio_store
    set_llm_config(engine.config.config_path, provider="gemini", api_key="dummy",
                   base_url="https://example.test", model="gemini-test")
    engine.reload_config_if_changed()
    store.save_ai_report(kb="theory", sub_kb=sub, writing_advice="模拟建议",
                         gaps=[{"kb": "theory", "title": title} for title in ("建议甲", "建议乙")])
    page.goto(base, wait_until="domcontentloaded")
    loc("#btn-project-menu").click()
    loc("#btn-new-project").click()
    name = loc("#modal-proj-form input[name=project]")
    name.fill("_demo")
    loc("#btn-create-project-submit").click()
    check_error(loc("#modal-proj-form .field-issue"), "下划线")
    expect(name).to_have_value("_demo")
    expect(name).to_be_focused()
    name.fill("demo")
    expect(loc(".field-issue")).to_have_count(0)
    page.keyboard.press("Escape")

    loc("#btn-project-menu").click()
    loc("#btn-mount-project").click()
    loc("#modal-mount-form input[name=directory]").fill(str(folder / "synthetic-private"))
    loc("#modal-mount-form input[name=project]").fill("demo")
    loc("#btn-mount-project-submit").click()
    check_error(loc("#modal-mount-form .field-issue"), "选择文件夹")
    page.keyboard.press("Escape")

    loc("#btn-open-settings").click()
    loc('[data-settings-tab="llm"]').click()
    loc("#llm-model-input").fill("../no-model")
    loc("#btn-llm-test").click()
    check_error(loc("#modal-llm-form .field-issue"), "模型名称格式")
    expect(loc("#llm-model-input")).to_be_focused()
    page.keyboard.press("Escape")
    print("PASS: 1, 2, 14 — field corrections, draft preservation and focus", flush=True)

    loc(f'.tree-item[data-kb="theory"][data-sub="{sub}"]').click()
    loc("#btn-pdf-slice-import").click()
    inspect = loc("#btn-inspect-toc")
    status = loc("#slice-toc-status")
    inspect.click()
    check_error(status, "请先")
    loc("#slice-file-input").set_input_files(
        {"name": "破损.pdf", "mimeType": "application/pdf", "buffer": b"broken PDF"}
    )
    inspect.click()
    check_error(status, "阅读器")
    book = folder / "book-a.pdf"
    with pymupdf.open() as pdf:
        for _ in range(4):
            pdf.new_page()
        pdf.set_toc([[1, "第一章 河堤管理", 1], [1, "第二章 水利工程", 3]])
        pdf.save(book)
    loc("#slice-advanced summary").click()
    loc("#slice-local-path").fill(str(book))
    inspect.click()
    chapters = loc(".slice-pick-ch")
    expect(chapters).to_have_count(2)
    chapters.first.click()
    expect(loc("#slice-page-end")).to_have_value("2")
    loc("#slice-local-path").fill(str(folder / "synthetic-private.pdf"))
    inspect.click()
    check_error(status, "重新选择")
    expect(chapters).to_have_count(0)
    for control in ("#slice-page-start", "#slice-page-end", "#slice-output-name"):
        expect(loc(control)).to_have_value("")
    page.keyboard.press("Escape")
    print("PASS: 3, 4, 15 — missing or damaged PDF, stale chapter selection removed", flush=True)

    loc("#btn-browser-ai-analyze").click()
    submit = loc("#btn-ai-import-gaps")
    posts = []

    def drop_second_reply(route):
        if route.request.method == "POST":
            posts.append(route.request.post_data_json["suggestion_id"])
            if len(posts) == 2:
                # Commit succeeded, but the browser missed the response.
                assert route.fetch().status == 201
                return route.abort("failed")
        route.continue_()

    page.route("**/api/gaps", drop_second_reply)
    submit.click()
    check_error(loc(".gap-import-result"), "未确认")
    expect(loc(".ai-gap-chk:checked")).to_have_count(1)
    submit.click()
    expect(submit).to_have_text("已全部加入")
    assert len(posts) == 3 and posts[1] == posts[2] != posts[0]
    assert [g["title"] for g in store.list_gaps()] == ["建议乙", "建议甲"]
    page.unroute("**/api/gaps")
    page.keyboard.press("Escape")
    page.route("**/api/overview", lambda route: route.abort("failed"))
    toggle = loc("#browser-gap-list .gap-toggle").first
    toggle.click()
    check_error(loc("#refresh-issue"), "已标记为补齐")
    expect(toggle).to_be_checked()
    assert len(store.list_gaps(status="done")) == 1
    page.unroute("**/api/overview")
    loc("#refresh-issue button").click()
    expect(loc("#refresh-issue")).to_be_hidden()
    expect(loc("#browser-gap-count")).to_have_text("1")
    print("PASS: 11, 12 — lost acknowledgement, replay and failed refresh after a write", flush=True)

    loc("#chk-auto-sync").uncheck()
    loc("#btn-ris-import").click()
    expect(loc("#ris-auto-sync")).to_have_count(0)
    loc("#modal-ris-form details summary").click()
    loc("#ris-local-path").fill(str(folder / "synthetic-private.ris"))
    loc("#btn-ris-preview-path").click()
    check_error(loc("#ris-summary-text"), "重新选择")
    loc("#ris-file-input").set_input_files({
        "name": "test.ris", "mimeType": "text/plain",
        "buffer": "TY  - JOUR\nTI  - 甲稿\nER  - \n\nTY  - JOUR\nTI  - 乙稿\nER  - \n".encode(),
    })
    ris_submit = loc("#btn-ris-submit")
    expect(ris_submit).to_be_enabled()
    original = ris_importer.render_ris_markdown_card

    def fail_one(rec):
        if rec.title == "乙稿":
            raise OSError("synthetic-private")
        return original(rec)

    with patch.object(ris_importer, "render_ris_markdown_card", fail_one):
        ris_submit.click()
        check_error(loc("#modal-task-progress"), "未完成 1 条")
    expect(loc(".ris-item-check:checked")).to_have_count(1)
    expect(loc(".ris-item-check").last).to_be_checked()
    with page.expect_response("**/api/ris/import") as event:
        ris_submit.click()
    data = event.value.json()
    assert len(data["saved"]) == 1 and not data["skipped_duplicates"] and not data["errors"]
    expect(loc("#modal-backdrop")).to_be_hidden()
    loc("#chk-auto-sync").check()
    print("PASS: 7, 20 — RIS relocation, failure details and retry only the failed item", flush=True)

    with page.expect_response("**/api/file/upload") as event:
        loc("#file-upload-input").set_input_files([
            {"name": "测试甲.md", "mimeType": "text/markdown", "buffer": "普通文本测试".encode()},
            {"name": "测试乙.docx", "mimeType": "application/octet-stream", "buffer": b"broken docx"},
        ])
    result = event.value.json()
    assert len(result["saved"]) == 2 and len(result["feedback"]["issues"]) == 1
    expect(loc("#notification-center")).to_be_hidden()
    loc("#btn-notifications").click()
    dock = loc("#notification-center #task-dock")
    card = dock.locator(".task-card.attention").filter(has_text="已保存 2 份").first
    check_error(card, "1 份需要检查")
    expect(card).to_contain_text("1 份可检索")
    card.locator("summary").click()
    expect(card).to_contain_text("测试乙.docx")
    expect(loc(".toast.success").filter(has_text="成功导入 2 个文件")).to_have_count(0)
    loc("#btn-close-notifications").click()
    loc("#btn-sync-all").click()
    loc("#btn-notifications").click()
    check_error(dock.locator(".task-card.attention").filter(has_text="同步未完成").first, "1 份失败")
    loc("#btn-close-notifications").click()
    loc("#file-upload-input").set_input_files(
        {"name": "空白材料.txt", "mimeType": "text/plain", "buffer": b" \n "})
    row = loc("#file-table-body tr").filter(has_text="空白材料")
    expect(row).to_contain_text("内容为空")
    expect(row).not_to_contain_text("扫描件")
    print("PASS: 5, 6, 13 — partial import, failed sync and empty text recognition", flush=True)

    loc("#nav-search").click()
    loc("#search-query-input").fill("灌区工程")
    loc("#btn-run-search").click()
    loc(".hit-card").filter(has_text="原书页码 p.202 | PDF p.2").get_by_text("查看原文", exact=True).click()
    loc(".reading-actions .check-scan").click()
    loc("#btn-trigger-oxr").click()
    err = httpx.Response(503, json={"error": {"message": "synthetic-private", "request_id": "test"}})
    with patch.object(oxr_client, "OXR_RETRY_BASE_DELAY", 0), patch.object(httpx.Client, "post", return_value=err) as post:
        expect(loc('[name="retry_unavailable"]')).not_to_be_checked()
        loc("#btn-oxr-submit").click()
        check_error(loc("#modal-task-progress"), "云端暂时无法识别")
        expect(loc("#modal-task-progress")).to_contain_text("费用")
        assert post.call_count == 1
    expect(loc(".toast.error")).to_have_count(0)
    page.keyboard.press("Escape")
    page.keyboard.press("Escape")
    page.route("**/api/search", lambda r: r.abort("failed"))
    loc("#search-query-input").fill("第二次检索")
    loc("#btn-run-search").click()
    check_error(loc("#search-progress-bar"), "检索未完成")
    expect(loc(".hit-card")).to_have_count(0)
    expect(loc("#search-query-input")).to_have_value("第二次检索")
    page.unroute("**/api/search")
    loc("#nav-dashboard").click()
    page.route("**/api/overview", lambda r: r.abort("failed"))
    loc("#btn-refresh-all").click()
    check_error(loc("#refresh-issue"), "盘点没有更新")
    page.unroute("**/api/overview")
    loc("#refresh-issue button").click()
    expect(loc("#refresh-issue")).to_be_hidden()
    expect(loc(".toast.error")).to_have_count(0)
    assert not requests
    print("PASS: 8, 9, 10 — no raw upstream errors, stale matches or duplicate banners", flush=True)


if __name__ == "__main__":
    main(exercise)
