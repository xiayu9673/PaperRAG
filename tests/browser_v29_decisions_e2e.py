"""Real Studio in a disposable project. No model or file picker."""

from __future__ import annotations

import os
from pathlib import Path
from time import perf_counter

from playwright.sync_api import expect

from paper_rag.review_core import ReviewCore
from tests.benchmark_v29_decisions import prepare
from tests.browser_menus import monitor_audio_transfers, review_action
from tests.browser_research_e2e import main
from tests.test_transcription import recording


def exercise(page, engine, base, requests):
    core = ReviewCore(engine)
    sample, scope, turns = prepare(core, project="default", blocks=75)
    original = sample.read_bytes()
    assert not engine.sync_primary().errors
    loc = page.locator
    _, unexpected = monitor_audio_transfers(page, base)

    def current():
        return core.handle("open", scope)

    def snap(name):
        if directory := os.getenv("PAPER_V29_SHOTS"):
            page.screenshot(path=str(Path(directory) / f"review-{name}.png"))

    def fits():
        assert loc(".rv-decisions").evaluate("(el)=>el.scrollWidth<=el.clientWidth+1")
        assert loc(".rv-decision-list").evaluate("(el)=>el.scrollWidth<=el.clientWidth+1")
        expect(loc(".rv-decisions [type=submit]")).to_be_in_viewport(ratio=1)

    page.set_viewport_size(dict(width=1390, height=880))
    page.goto(base, wait_until="domcontentloaded")
    loc("#nav-cleaning").click()
    loc('#review-files [data-file="综合访谈.txt"]').click()
    expect(loc("#review-toggle-queue")).to_contain_text("750")
    expect(loc("[data-decision-menu]")).to_be_enabled()
    snap("queue")
    loc("#review-audio-file").set_input_files(
        dict(name="回听.wav", mimeType="audio/wav", buffer=recording(50))
    )
    expect(loc("#review-play")).to_be_visible()
    loc("[data-decision-menu]").click()
    expect(loc("[data-whole-format]")).to_contain_text("150")
    expect(loc("[data-rule-preview]")).to_contain_text("青何村")
    expect(loc("[data-lane=conflict]")).to_contain_text("150")
    snap("overview")
    loc("[data-whole-format]").click()
    rows = loc("[data-decision-id]")
    expect(rows).to_have_count(24)
    expect(loc("[data-chosen]")).to_contain_text("150 / 150")
    expect(loc("[data-projection]").first).to_contain_text("乡亲们，到桥头 商量。")
    expect(loc(".rv-decisions .rv-diff").nth(1)).to_contain_text("2 个空格")
    rows.first.uncheck()
    expect(loc("[data-projection]").first).to_contain_text("乡亲们,到桥头 商量。")
    loc("[data-page='1']").click()
    rows.nth(3).uncheck()
    loc("[data-page='-1']").click()
    expect(rows.first).not_to_be_checked()
    expect(loc("[data-chosen]")).to_contain_text("148 / 150")
    fits()
    snap("format")
    page.keyboard.press("Escape")
    assert current()["pending"] == 750
    # A second window changes the current review after the preview.
    loc("[data-preview-format]").click()
    expect(loc(".rv-decisions")).to_contain_text("空格")
    core.handle("check", dict(scope, segment_id=turns[0]["id"], checked=True))
    loc("[data-apply-group]").click()
    expect(loc(".rv-decisions [role=alert]")).to_contain_text("未应用")
    expect(loc("[data-apply-group]")).to_be_disabled()
    with page.expect_response("**/api/review/open"):
        loc("[data-refresh-review]").click()
    expect(loc(".rv-turn").first).to_contain_text("已检查")
    assert current()["pending"] == 750
    loc("[data-decision-menu]").click()
    loc("[data-whole-format]").click()
    loc("[data-clear-picked]").click()
    expect(loc("[data-apply-group]")).to_be_disabled()
    loc("[data-select-safe]").click()
    rows.first.uncheck()
    begin = perf_counter()
    loc("[data-apply-group]").click()
    expect(loc("#review-toggle-queue")).to_contain_text("601")
    assert current()["segments"][0]["readable"] == "乡亲们,到桥头 商量。"
    print(
        "PASS: 750 proposals. 149 selected, 1 excluded. Click to readback ms",
        round((perf_counter() - begin) * 1000),
        flush=True,
    )
    loc("[data-undo-recent-decision]").click()
    loc("dialog.action-dialog [value=ok]").click()
    expect(loc("#review-toggle-queue")).to_contain_text("750")
    assert all(s["readable"] == s["original"] for s in current()["segments"])

    loc("#review-status").select_option("exact")
    expect(loc(".rv-proposal")).to_contain_text("词表精确匹配")
    loc("[data-preview-exact]").click()
    expect(loc(".rv-rule-proof")).to_contain_text("核名册")
    expect(loc("[data-select-safe]")).to_have_count(0)
    expect(loc("[data-decision-id]:checked")).to_have_count(0)
    expect(loc("[data-apply-group]")).to_be_disabled()
    loc("[data-play-proposal]").first.click()
    page.wait_for_function("""()=>{const a=document.querySelector('#review-audio');
       return !a.paused && a.currentTime>=5 && a.currentTime<8;}""")
    rows.first.focus()
    page.keyboard.press("Space")
    expect(rows.first).to_be_checked()
    loc("[data-page='1']").click()
    rows.last.check()
    expect(loc("[data-chosen]")).to_contain_text("2 / 150")
    page.set_viewport_size(dict(width=408, height=780))
    fits()
    snap("exact-narrow")
    loc("[data-apply-group]").click()
    expect(loc("#review-toggle-queue")).to_contain_text("748")
    assert current()["segments"][1]["corrected"] == "青河村修桥，青何村又修渠。"
    assert current()["segments"][2]["corrected"] == "清河村育苗。"
    assert loc("#review-audio").evaluate("a=>a.paused")
    expect(loc("[data-decision-menu]")).to_be_in_viewport()
    expect(loc("#btn-notifications")).to_be_in_viewport()
    for panel in ("#review-reader", "#review-queue"):
        assert loc(panel).evaluate("n=>n.clientWidth>300 && n.scrollWidth<=n.clientWidth+1")
        expect(loc(panel)).to_be_in_viewport(ratio=0.99)
    expect(loc("#review-queue .rv-diff")).to_contain_text("全角逗号")
    assert loc("#review-queue").evaluate("""q=>q.querySelector(".rv-diff").getBoundingClientRect().bottom <=
        q.querySelector("[data-decision=approved]").getBoundingClientRect().top""")
    snap("stack")
    loc("#review-nav-toggle").click()
    expect(loc("#primary-project-select")).to_be_visible()
    expect(loc("#review-nav-return")).to_be_focused()
    expect(loc("#view-cleaning")).to_have_js_property("inert", True)
    page.keyboard.press("Escape")
    expect(loc("#review-nav-toggle")).to_be_focused()
    expect(loc("#view-cleaning")).to_have_js_property("inert", False)
    loc("#review-nav-toggle").click()
    loc("#review-nav-return").click()
    expect(loc("#review-toggle-queue")).to_have_text("待核对 748 条")
    page.set_viewport_size(dict(width=1240, height=860))
    expect(loc("#review-nav-toggle")).to_be_hidden()
    expect(loc("#primary-project-select")).to_be_visible()
    loc("#review-status").select_option("conflict")
    expect(loc("[data-decision=approved]")).to_have_count(0)
    loc("[data-review-conflict]").click()
    expect(rows).to_have_count(2)
    expect(loc("[data-apply-group]")).to_be_disabled()
    rows.last.check()
    expect(loc("[data-impact]")).to_contain_text("同时不采用第 1 条")
    snap("conflict")
    loc("[data-apply-group]").click()
    expect(loc("#review-toggle-queue")).to_contain_text("746")
    assert current()["segments"][5]["corrected"] == "签字当天开过会。"
    loc("#review-status").select_option("rejected")
    expect(loc(".rv-proposal")).to_contain_text("未采用")
    expect(loc(".rv-proposal")).to_contain_text("本次裁决采用了「签字当天」")
    loc("#review-status").select_option("listen")
    expect(loc(".rv-proposal")).to_contain_text("待回听")
    expect(loc("#review-queue [data-listen]")).to_be_visible()
    assert loc(".rv-body mark").first.text_content() == "清河村"
    loc("#review-queue [data-listen]").click()
    page.wait_for_function("""()=>{const a=document.querySelector('#review-audio');
        return !a.paused && a.currentTime>=9 && a.currentTime<12;}""")
    loc("#review-audio").evaluate("a=>a.pause()")
    loc("#review-status").select_option("conflict")
    loc("[data-review-conflict]").click()
    rows.first.check()
    loc("[data-handwrite]").check()
    expect(loc("[data-apply-group]")).to_be_disabled()
    loc("[data-wording]").fill("核对后")
    rows.last.check()
    expect(loc("[data-wording]")).to_be_hidden()
    rows.first.check()
    expect(loc("[data-wording]")).to_have_value("核对后")
    page.set_viewport_size(dict(width=410, height=780))
    fits()
    snap("manual")
    loc("[data-apply-group]").click()
    expect(loc("#review-toggle-queue")).to_contain_text("744")
    page.set_viewport_size(dict(width=1240, height=860))
    assert current()["segments"][12]["corrected"] == "核对后开过会。"
    loc("[data-undo-recent-decision]").click()
    loc("dialog.action-dialog [value=ok]").click()
    expect(loc("#review-toggle-queue")).to_contain_text("746")
    assert current()["segments"][12]["corrected"] == "签字前开过会。"
    print(
        "PASS: exact rule opt-in, page boundary, mobile, parallel proposal resolution and listen queue",
        flush=True,
    )

    loc("#review-status").select_option("pending")
    loc("#review-kind").select_option("fact")
    loc("[data-mark-unverified]").click()
    loc(".rv-decisions textarea").fill("回查合成公告，不作正式依据")
    loc("[data-save-note]").click()
    expect(loc("#review-toggle-queue")).to_contain_text("745")
    loc("#review-status").select_option("unverified")
    expect(loc(".rv-proposal")).to_contain_text("回查合成公告")
    assert loc(".rv-proposal .rv-diff span").evaluate("n=>getComputedStyle(n).textDecorationLine") == "none"
    loc("#review-confirm").click()
    expect(loc("dialog.action-dialog")).to_contain_text("未决 746 条")
    expect(loc("dialog.action-dialog")).to_contain_text("已阅未核 1")
    snap("publication")
    loc("dialog.action-dialog [value=cancel]").click()
    assert not current()["confirmed"]
    review_action(page, "publish")
    row = loc(".rv-publish-row").filter(has_text=scope["rel_path"])
    expect(row).to_contain_text("已阅未核 1")
    expect(row.locator("input")).not_to_be_checked()
    page.keyboard.press("Escape")
    loc("#review-confirm").click()
    loc("dialog.action-dialog [value=ok]").click()
    expect(loc("#review-confirm")).to_contain_text("退回原稿", timeout=15000)
    pub = core.published("default", sample.name)
    assert "回查合成公告" not in str(pub) and "正式发文日期待查" not in str(pub)
    loc("#review-kind").select_option("")
    loc("#review-status").select_option("approved")
    loc("[data-undo-decision]").click()
    loc("dialog.action-dialog [value=ok]").click()
    expect(loc("#review-confirm")).to_contain_text("确认校对稿")
    assert current()["dirty"] and core.published("default", sample.name)["version"] == pub["version"]
    assert sample.read_bytes() == original and not requests and not unexpected
    print(
        "PASS: notes stay local, pending publication warning, selective publishing and undo after confirmation",
        flush=True,
    )

    # A broad formatting proposal must never put the old name back after a correction.
    name = "重叠样稿.txt"
    line = "青何村,河边建了桥。"
    second = sample.parent / name
    second.write_text("说话人 1 00:00:02\n" + line, "utf8")
    key = dict(project="default", rel_path=name)
    opened = core.handle("open", key)
    unit = opened["segments"][0]["id"]
    core.add_proposals(
        "default",
        name,
        opened["version"],
        [
            dict(
                segment_id=unit,
                type="format",
                target="readable",
                original=line,
                suggestion=line.replace(",", "，"),
            ),
            dict(
                segment_id=unit,
                type="entity",
                target="corrected",
                original="青何村,河边",
                suggestion="青河社区,河边",
            ),
        ],
        "agent",
    )
    page.evaluate("openReview('default','重叠样稿.txt')")
    expect(loc(".rv-proposal")).to_contain_text("格式暂缓")
    expect(loc("#review-queue [data-decision=approved]")).to_have_count(0)
    loc("[data-show-blocker]").click()
    expect(loc(".rv-proposal")).to_contain_text("青河社区")
    loc("#review-queue [data-decision=approved]").click()
    expect(loc("#review-toggle-queue")).to_contain_text("待核对 1 条")
    loc("#review-status").select_option("format")
    loc("[data-preview-format]").click()
    expect(loc("[data-projection]")).to_contain_text("青河社区，河边建了桥。")
    expect(loc(".rv-decisions")).not_to_contain_text("青何村")
    loc("[data-apply-group]").click()
    expect(loc("[data-undo-recent-decision]")).to_be_visible()
    loc('[data-view-mode="readable"]').click()
    expect(loc(".rv-body").first).to_have_text("青河社区，河边建了桥。")
    loc('[data-view-mode="corrected"]').click()
    expect(loc(".rv-body").first).to_have_text("青河社区,河边建了桥。")
    assert second.read_text("utf8").endswith(line) and not requests and not unexpected
    print("PASS: deferred group reprojected against accepted text across a length change", flush=True)


if __name__ == "__main__":
    main(exercise)
