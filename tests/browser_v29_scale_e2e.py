"""Real loopback checks with temporary model settings, no personal library or client."""

from __future__ import annotations

import json
import os
from pathlib import Path

from playwright.sync_api import expect

from tests.browser_menus import review_action
from tests.browser_research_e2e import main


def exercise(page, engine, base, requests):
    folder = engine.config.primary_dir / "default"
    for name in ("example.md", "另一稿.txt", "第三稿.md"):
        (folder / name).write_text("说话人 1 00:01:02\\n来自正文的不同要求。" + name, "utf8")
    assert not engine.sync_primary().errors
    loc = page.locator
    page.goto(base, wait_until="domcontentloaded")
    loc("#btn-open-settings").click()
    loc('[data-settings-tab="reranker"]').click()
    card = loc("#local-models")
    card.locator("summary").click()
    select = card.locator("select")
    expect(select).to_have_value("configured")
    expect(select).to_be_enabled()
    select.select_option("writing60")
    expect(card.locator("[role=status]")).to_contain_text("已保存")
    expect(card.locator("[data-current]")).to_contain_text("60 分钟")

    def check(area, name):
        for width in (1280, 408):
            page.set_viewport_size({"width": width, "height": 820})
            area.scroll_into_view_if_needed()
            assert area.evaluate(
                "el=>el.scrollWidth<=el.clientWidth+1 && el.closest('.modal-body').scrollWidth<=el.closest('.modal-body').clientWidth+1"
            ), (name, width)
            if destination := os.getenv("PAPER_V29_SHOTS"):
                page.screenshot(path=str(Path(destination) / f"scale-{name}-{width}.png"))

    check(card, "models")
    card.locator('[data-model-action="release"]').click()
    expect(card.locator("[role=status]")).to_contain_text("已释放")
    select.select_option("configured")
    expect(card.locator("[role=status]")).to_contain_text("已保存")
    loc('[data-settings-tab="mcp"]').click()
    loc("#mcp-check > summary").click()
    run = loc("#btn-mcp-check")
    loc("#mcp-compare summary").click()
    receipt = loc("#mcp-session-report")
    receipt.fill('{"config":"do-not-send"}')
    run.click()
    expect(loc("#mcp-check-status")).to_contain_text("只粘贴")
    receipt.fill("")
    with page.expect_response("**/api/settings/mcp/check", timeout=25000) as response:
        run.click()
    r = response.value.json()
    assert r["passed"] and not r["client_registration_checked"], r.get("code")
    info = {
        k: r[k]
        for k in (
            "service",
            "mode",
            "version",
            "tool_count",
            "tool_signature",
            "schema_signature",
            "installation",
        )
    }
    info["scope"] = "general"
    receipt.fill(
        json.dumps(
            dict(
                registration="alias",
                server=info,
                visible_count=info["tool_count"],
                missing_fields=["get_document_outline.documents"],
            )
        )
    )
    run.click()
    comparison = loc("#mcp-session-result")
    expect(comparison).to_contain_text("别名", timeout=25000)
    expect(comparison).to_contain_text("未看到的参数")
    expect(comparison).to_contain_text("get_document_outline.documents")
    check(comparison, "connections")
    loc("#mcp-check > summary").click()
    expect(receipt).to_have_value("")
    page.keyboard.press("Escape")
    page.set_viewport_size({"width": 1280, "height": 820})
    loc("#nav-cleaning").click()
    loc('#review-files [data-file="example.md"]').click()
    expect(loc(".rv-turn").first).to_contain_text("正文")
    review_action(page, "start")
    loc('[name="review-method"][value="agent"]').check()
    loc("#review-agent").select_option("workbuddy")
    loc("#review-select-all").click()
    workers = loc("#review-parallel select")
    expect(workers).to_have_value("1")
    workers.select_option("3")
    check(loc("#review-parallel"), "parallel")
    loc('[name="review-method"][value="local"]').check()
    expect(workers).to_be_hidden()
    loc('[name="review-method"][value="agent"]').check()
    with page.expect_response("**/api/review/job_preview") as preview:
        loc("#review-preview").click()
    assert preview.value.json()["parallelism"] == 3
    expect(loc(".rv-preview")).to_contain_text("最多同时 3 份")
    page.keyboard.press("Escape")
    assert not requests
    print("PASS: duration / release, same-count client report, separate file limits, no model calls")


if __name__ == "__main__":
    main(exercise)
