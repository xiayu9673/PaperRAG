"""Preview, explicitly import and roll back fictional drafts without contacting an assistant."""

import json

from playwright.sync_api import expect

from tests.browser_research_e2e import main


def exercise(page, engine, base, requests):
    page.goto(base, wait_until="domcontentloaded")
    loc = page.locator
    expect(loc('#primary-project-select option[value="default"]')).to_have_count(1)
    loc("#nav-evidence").click()
    expect(loc("#ev-research")).to_be_enabled()
    loc("#ev-more-btn").click()
    loc("#ev-research").click()
    loc("#paper-name").fill("合成试点复核")
    loc("#paper-create").click()
    expect(loc("#paper-book")).to_contain_text("合成试点复核")
    panel = loc("#paper-import")
    panel.locator("summary").first.click()
    expect(panel).to_contain_text("合成试点复核")

    chosen = [
        dict(
            name="试点底稿.md",
            mimeType="text/markdown",
            buffer="## 论点\n- 试点已覆盖全部街道。[A01@校对片段7]\n## 待听\n- 复听否定词。\n".encode(),
        ),
        dict(
            name="补查底稿.md",
            mimeType="text/markdown",
            buffer=("## 分歧\n- 暂不导入 <em>原样保留</em> " + "unbroken" * 15).encode(),
        ),
    ]
    preview = loc("#paper-preview-result")
    boxes = preview.locator("[data-import-row]")
    entries = loc(".paper-list article")
    commit = loc("#paper-commit")

    def preview_drafts():
        loc("#paper-files").set_input_files(chosen)
        loc("#paper-preview").click()
        expect(boxes).to_have_count(3)
        expect(preview).to_contain_text("试点底稿.md")
        expect(preview).to_contain_text("补查底稿.md")
        expect(preview).to_contain_text("<em>原样保留</em>")
        expect(preview.locator("em")).to_have_count(0)
        expect(preview.locator(":checked")).to_have_count(0)
        expect(commit).to_be_disabled()

    def check_layout():
        assert not page.evaluate(
            """() => Array.from(document.querySelectorAll(
              ".paper-research, .paper-research .ev-dialog-body, .paper-research .paper-tools, .paper-preview-list"
            )).some(el => el.scrollWidth > el.clientWidth + 1)"""
        )
        expect(loc("#paper-close")).to_be_in_viewport()

    preview_drafts()
    for width, height in [(1280, 820), (850, 730), (520, 660)]:
        page.set_viewport_size(dict(width=width, height=height))
        check_layout()
    expect(entries).to_have_count(0)
    store = engine.studio_store
    with store._lock:
        assert store._conn.execute("SELECT count(*) FROM research_entries").fetchone()[0] == 0
    loc("#paper-select-new").click()
    expect(preview.locator(":checked")).to_have_count(3)
    loc("#paper-clear").click()
    expect(commit).to_be_disabled()
    for text in ("全部街道", "复听否定词"):
        preview.locator("article").filter(has_text=text).locator("input").check()
    with page.expect_response("**/api/evidence/research/import-commit") as response:
        commit.click()
    submitted = response.value.request.post_data_json
    assert submitted["confirmed"] is True and len(submitted["ids"]) == 2
    assert submitted["book"] == loc("#paper-book").input_value() and submitted["project"] == "default"
    assert response.value.json()["added"] == 2
    expect(entries).to_have_count(2)
    expect(loc(".paper-list")).not_to_contain_text("暂不导入")
    rejected = entries.filter(has_text="全部街道")
    expect(rejected).to_contain_text("待核对")
    rejected.locator('[id^="paper-review-"] > summary').click()
    rejected.locator('[id^="paper-reason-"]').fill("不能由试点推至所有街道")
    check_layout()
    rejected.locator('[id^="paper-rejected"]').click()
    expect(rejected).to_contain_text("已退回")

    # A repeat preview excludes both saved candidates, including the rejected one.
    if not panel.evaluate("e => e.open"):
        panel.locator("summary").first.click()
    preview_drafts()
    loc("#paper-select-new").click()
    expect(preview.locator(":checked")).to_have_count(1)
    expect(preview.locator("article").filter(has_text="暂不导入").locator("input")).to_be_checked()
    loc("#paper-clear").click()
    batches = loc("#paper-batches")
    batches.locator("summary").first.click()
    undo = batches.locator("[data-undo]")
    check = batches.locator("[data-undo-check]")
    expect(undo).to_be_disabled()
    check.check()
    expect(undo).to_be_enabled()
    check.uncheck()
    expect(undo).to_be_disabled()
    check.check()
    with page.expect_response("**/api/evidence/research/import-undo") as response:
        undo.click()
    result = response.value.json()
    assert result["removed"] == result["protected"] == 1
    expect(entries).to_have_count(1)
    expect(rejected).to_contain_text("已退回")
    expect(rejected).to_contain_text("不能由试点推至所有街道")
    expect(loc(".paper-list")).not_to_contain_text("复听否定词")
    expect(undo).to_have_count(0)
    check_layout()
    # A historic locator alone cannot confer approval. Select its current
    # source in Studio and attach the resulting evidence, without retyping it.
    engine.sync_primary()
    if not panel.evaluate("(e)=>e.open"):
        panel.locator("summary").first.click()
    loc("#paper-files").set_input_files({
        "name": "段落清单.json", "mimeType": "application/json",
        "buffer": json.dumps([dict(kind="paraphrase", title="待补依据", statement="仅试过一次。",
                       locators=[dict(kb="primary", relative_path="example.md", edition="original",
                                      basis="从0起算的片段号", range="0")])]).encode(),
    })
    loc("#paper-preview").click()
    expect(boxes).to_have_count(1)
    boxes.check()
    commit.click()
    expect(entries).to_have_count(2)
    loc(".paper-list details > summary").filter(has_text="待核线索").first.click()
    loc("#paper-lead-0-0").click()
    expect(loc("#ev-text")).to_have_value("模拟研究资料")
    loc("#ev-all").click()
    loc("#ev-save").click()
    expect(loc("#paper-added-0")).to_contain_text("模拟研究资料")
    loc("#paper-accepted0").click()
    expect(loc(".paper-list")).to_contain_text("已确认")
    loc("#paper-context-0-0").click()
    expect(loc("#paper-source-0-0 mark")).to_have_text("模拟研究资料")
    check_layout()
    loc("#paper-close").click()
    assert not requests
    print("PASS: local draft preview, selective import, repeat, protected decision, undo and narrow window")


if __name__ == "__main__":
    main(exercise)
