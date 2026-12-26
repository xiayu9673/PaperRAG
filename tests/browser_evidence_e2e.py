"""End-to-end local research workbench and export on synthetic sources."""

import os
from pathlib import Path

from docx import Document
from playwright.sync_api import expect

from tests.browser_menus import turn_action
from tests.browser_research_e2e import main


def exercise(page, engine, base, requests):
    root = engine.config.primary_dir / "default"
    (root / "访谈乙.txt").write_text(
        "说话人 1 00:08:06\n办低保去镇上几趟？\n说话人 2 00:08:14\n补材料又跑了两趟。", "utf8"
    )
    (root.parent / "项目二").mkdir()
    (engine.config.theory_dir / "办事规定.md").write_text(
        "# 办事规定\n\n材料齐全的，原则上一次办结。", "utf8"
    )
    engine.sync_primary()
    engine.sync_theory()
    page.context.grant_permissions(["clipboard-read", "clipboard-write"])
    page.goto(base, wait_until="domcontentloaded")
    loc = page.locator
    ev = lambda key: loc("#ev-" + key)

    def shot(name):
        if out := os.getenv("PAPER_EVIDENCE_SHOTS"):
            page.screenshot(path=str(Path(out) / (name + ".png")))

    def check_width():
        assert not page.evaluate("""()=>[...document.querySelectorAll(
        '.main-canvas,.view.active,#ev-list,#ev-detail,.ev-dialog[open],.ev-dialog-body,.drawer-tabs'
        )].some(e=>e.clientWidth>0 && e.scrollWidth>e.clientWidth+1)""")

    loc("#nav-cleaning").click()
    loc('#review-files [data-file="访谈乙.txt"]').click()
    turn = loc(".rv-turn").nth(1)
    turn.hover()
    turn_action(turn, "excerpt")
    expect(ev("text")).to_have_value("补材料又跑了两趟。")
    ev("all").click()
    ev("save").click()
    expect(ev("save")).to_have_count(0)
    loc("#nav-search").click()
    loc("#search-kb-toggle [data-kb=theory]").click()
    loc("#search-exact").fill("材料齐全")
    loc("#btn-run-search").click()
    loc(".hit-open-btn").first.click()
    loc(".matched-passage").evaluate("""e=>{const r=document.createRange();r.selectNodeContents(e);
        const mark=e.querySelector("mark");
        if(mark)r.setStartBefore(mark);
        const s=getSelection();s.removeAllRanges();s.addRange(r)}""")
    ev("excerpt").click()
    expect(ev("text")).to_have_value("材料齐全的，原则上一次办结。")
    shot("save")
    ev("save").click()
    expect(ev("save")).to_have_count(0)
    page.keyboard.press("Escape")
    loc("#nav-evidence").click()
    expect(ev("message")).to_contain_text("2 份资料 · 2 条摘录")
    ev("new").click()
    ev("title").fill("设点后，所有人最多跑一次")
    ev("commit").click()
    expect(ev("topic").locator("option")).to_have_count(3)
    loc(".ev-entry button").filter(has_text="又跑").click()
    ev("use").click()
    ev("role").select_option("反例")
    ev("reason").fill("补件经历超出了最多一次的范围。")
    ev("commit").click()
    expect(ev("detail")).to_contain_text("补件经历")
    ev("edit").click()
    ev("themes").fill("补件，往返")
    ev("memo").fill("不对外提供")
    ev("commit").click()
    expect(ev("detail")).to_contain_text("不对外提供")
    ev("topic").select_option(label="设点后，所有人最多跑一次")
    expect(ev("message")).to_contain_text("1 份资料")
    ev("topic").select_option("")
    expect(ev("message")).to_contain_text("2 份资料")
    loc(".ev-entry button").filter(has_text="一次办结").click()
    ev("use").click()
    ev("role").select_option("限定")
    ev("commit").click()
    expect(ev("detail")).to_contain_text("限定")
    loc(".ev-entry input").first.check()
    loc(".ev-entry input").last.check()
    ev("compare").click()
    ev("difference").fill("是否属于材料齐全的情形仍需核对。")
    ev("mark").click()
    expect(ev("detail")).to_contain_text("矛盾证据")
    loc(".ev-entry button").filter(has_text="又跑").click()
    ev("source").click()
    expect(loc(".ev-reading mark")).to_have_text("补材料又跑了两趟。")
    ev("back").click()
    ev("copy").click()
    page.wait_for_function("async()=> (await navigator.clipboard.readText()).includes('00:08:14')")
    for w, h in ((1360, 900), (1024, 820), (940, 820), (850, 760)):
        page.set_viewport_size({"width": w, "height": h})
        check_width()
        if w == 1360:
            shot("wide")
        if w == 850:
            shot("narrow")
            ev("list-back").click()
            expect(ev("list")).to_be_visible()
            loc(".ev-entry button").last.click()
        ev("write").click()
        expect(ev("summary")).to_contain_text("可输出 2 条")
        expect(ev("preview")).not_to_contain_text("不对外提供")
        expect(ev("preview")).not_to_contain_text("补件经历")
        check_width()
        if w == 850:
            ev("reasons").check()
            expect(ev("preview")).to_contain_text("补件经历")
            for fmt in ("md", "docx"):
                with page.expect_download() as saved:
                    ev(fmt).click()
                path = saved.value.path()
                text = (
                    path.read_text("utf8")
                    if fmt == "md"
                    else "\n".join(p.text for p in Document(path).paragraphs)
                )
                assert "补件经历" in text and "不对外提供" not in text
            shot("writing")
        page.keyboard.press("Escape")
        expect(ev("preview")).to_have_count(0)
    ev("check").click()
    expect(ev("done")).to_contain_text("待核对 0 条")
    page.keyboard.press("Escape")
    loc("#primary-project-select").select_option("项目二")
    expect(ev("message")).to_contain_text("0 份资料")
    expect(loc("#view-evidence")).not_to_contain_text("补件经历")
    assert not requests
    print(
        "PASS: interview, selected source, topics, reasons, conflict, return, copy, both exports and project isolation"
    )


if __name__ == "__main__":
    main(exercise)
