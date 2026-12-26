"""Codebook cleanup and cross-round review using two synthetic assistants."""

import os
from pathlib import Path

import httpx
from playwright.sync_api import expect

from tests.browser_menus import select_panel
from tests.browser_research_e2e import main
from tests.test_qualitative_curation import Tidy, rounds, seed


def exercise(page, engine, base, requests):
    root = engine.config.primary_dir / "default"
    path = root / "甲.txt"
    original = "村名是什么？\n\n原来叫青何村。".encode()
    path.write_bytes(original)
    assert not engine.sync_primary().errors
    with httpx.Client(base_url=base, trust_env=False, timeout=30) as client:
        s = Tidy(client, engine.config, "default")
        rounds(s)
        source = s.create("本人递交材料")
        dest = s.create("自己提交材料")
        name = s.create("村名")
        i, j, _ = seed(s)
        s.assign(i, source, dest)
        s.assign(j, source)
        loc = page.locator

        def q(key):
            return loc('[data-qa="' + key + '"]')

        def tab(key):
            loc('[data-tidy="' + key + '"]').click()

        def choose(key, val):
            loc('.qt-panel [name="' + key + '"]').select_option(val)

        def verify(label):
            for width, height in [(1360, 880), (1024, 820), (940, 820), (850, 760)]:
                page.set_viewport_size({"width": width, "height": height})
                page.mouse.move(1, 1)
                problems = page.evaluate(
                    """() => [...document.querySelectorAll('#qa-workbench,.qt-bar,.qt-panel,.qt-panel .qc-index,.qt-panel .qc-main,.qt-tools,.qt-panel .qc-list')].filter(x=>x.scrollWidth>x.clientWidth+2).map(x=>[x.className,x.clientWidth,x.scrollWidth])"""
                )
                assert not problems, (label, width, problems)
                if os.getenv("QA_SHOTS") and width in (1360, 850):
                    page.screenshot(
                        path=str(
                            Path(os.environ["QA_SHOTS"]) / f"tidy-{label}-{width}.png"
                        ),
                        animations="disabled",
                    )
            page.set_viewport_size({"width": 1280, "height": 820})

        page.goto(base)
        loc("#nav-evidence").click()
        loc("#ev-qa").click()
        q("tidy").click()
        expect(loc(".qt-choice")).to_have_count(3)
        choose("filter", "尚无赋码")
        expect(loc(".qt-choice")).to_have_count(1)
        choose("filter", "当前可用")
        loc(f'.qt-choice input[value="{source}"]').check()
        expect(loc(".qt-quote").first).to_be_visible()
        verify("book")
        q("combine").click()
        loc('dialog select[name="destination"]').select_option(dest)
        q("preview").click()
        ok = loc("dialog.action-dialog [value=ok]")
        expect(loc("dialog.action-dialog")).to_contain_text(
            "2 条不同摘录，其中 1 条有重合，1 处需复核"
        )
        page.keyboard.press("Escape")
        expect(ok).to_have_count(0)
        assert s.code(source)["state"] == "draft"
        q("preview").click()
        ok.click()
        expect(loc(".qt-info")).to_contain_text("已完成")
        assert s.code(dest)["pending"] == 1
        tab("log")
        q("undo").click()
        q("preview").click()
        ok.click()
        expect(loc(".qt-info")).to_contain_text("撤销整理已完成")
        assert s.code(source)["state"] == "draft"
        tab("near")
        expect(loc(".qt-panel .qt-total")).to_contain_text("3 个名称")
        q("semantic").click()
        expect(loc(".qt-info")).to_contain_text("没有联网下载")
        q("apart").click()
        q("preview").click()
        ok.click()
        expect(loc(".qt-total")).to_contain_text("已区分")
        tab("compare")
        expect(loc(".qt-count")).to_contain_text("3 / 3")
        expect(loc('.qt-panel [name="left"] option:checked')).to_contain_text("任务 2")
        expect(loc('.qt-panel [name="right"] option:checked')).to_contain_text("任务 1")
        choose("status", "引文范围不同")
        expect(loc(".qt-panes mark")).to_have_text("青何")
        choose("status", "同处异码")
        expect(loc(".qt-panes")).to_contain_text("村名记录")
        verify("compare")
        choose("decision", "同义")
        loc('.qt-panel input[name="reason"]').fill("此处均指村名")
        q("save").click()
        expect(loc(".qt-panel .qc-main")).to_contain_text("最近同义")
        q("match").click()
        expect(loc(".qt-panel .qc-main")).to_contain_text("已选 2 个名称")
        verify("map")
        q("map").click()
        loc('dialog select[name="destination"]').select_option(name)
        q("preview").click()
        ok.click()
        expect(loc(".qt-info")).to_contain_text("已完成")
        assert not s.code(name)["count"]
        tab("compare")
        expect(loc(".qt-count")).to_contain_text("归一后一致 1 / 2")
        choose("status", "依据已变")
        q("review-left-0").click()
        expect(loc("dialog .qai-target select")).to_have_value(name)
        expect(loc("dialog .qai-local mark")).to_have_text("村名")
        q("approve").click()
        ok.click()
        expect(loc("dialog[open]")).to_have_count(0)
        assert s.code(name)["count"] == 1
        choose("right", "manual")
        expect(loc(".qt-count")).to_contain_text("可比较 2 / 3")
        q("exit").click()
        select_panel(page, "ai")
        q("consistency").click()
        expect(loc(".qt-count")).to_be_visible()
        q("exit").click()
        expect(q("consistency")).to_be_visible()
        assert not requests and path.read_bytes() == original
        print(
            "PASS: arrange, undo, local fallback, same-source mapping, adjudication and approval at four sizes"
        )


if __name__ == "__main__":
    main(exercise)
