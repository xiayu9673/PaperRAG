"""Research assertions, matrix scopes and explicit secondary review in Studio."""

import os
from pathlib import Path

import httpx
from playwright.sync_api import expect

from tests.browser_menus import select_panel
from tests.browser_research_e2e import main
from tests.test_qualitative_ai import Assistant, reply
from tests.test_qualitative_curation import Tidy, rounds, seed


def exercise(page, engine, base, requests):
    root = engine.config.primary_dir / "default"
    path = root / "甲.txt"
    original = "村名是什么？\n\n原来叫青何村。".encode()
    path.write_bytes(original)
    assert not engine.sync_primary().errors
    loc = page.locator

    def q(name):
        return loc(f'[data-qa="{name}"]')

    def tab(name):
        select_panel(page, name)

    def inp(name):
        return loc(f'dialog[open] [name="{name}"]').last

    def ok():
        loc("dialog.action-dialog [value=ok]").click()

    def esc():
        page.keyboard.press("Escape")

    def shot(label):
        for w, h in [(1360, 900), (1024, 820), (940, 820), (850, 760)]:
            page.set_viewport_size({"width": w, "height": h})
            page.mouse.move(1, 1)
            issues = page.evaluate(
                """() => [...document.querySelectorAll('#qa-workbench,.qv-board,.qc-columns,.qc-main,.qc-index,.qc-list,dialog[open],.ev-dialog-body,.qv-pick,dialog[open] footer')].filter(e=>e.clientWidth&&e.scrollWidth>e.clientWidth+3).map(e=>[e.className,e.scrollWidth,e.clientWidth])"""
            )
            assert not issues, (w, label, issues)
            if os.getenv("QA_SHOTS") and w in (1360, 850):
                page.screenshot(
                    path=str(
                        Path(os.environ["QA_SHOTS"]) / f"argument-{label}-{w}.png"
                    ),
                    animations="disabled",
                )
        page.set_viewport_size({"width": 1280, "height": 820})

    with httpx.Client(base_url=base, trust_env=False, timeout=40) as client:
        s = Tidy(client, engine.config, "default")
        rounds(s)
        _i, j, k = seed(s)
        src = s.create("旧称")
        dest = s.create("地名")
        s.assign(j, src)
        s.assign(k, dest)
        s.case("甲村", [j, k])
        s.write(
            "note",
            kind="分析",
            title="村名沿革",
            items=[k],
            body="村名发生变化。记录时间仍待查证。",
        )
        page.goto(base)
        loc("#nav-evidence").click()
        loc("#ev-qa").click()
        tab("argument")
        expect(loc(".qv-board")).to_contain_text("新建命题")
        tab("note")
        q("arg-note").click()
        q("split").first.click()
        expect(loc(".qv-point")).to_have_count(2)
        q("read").first.click()
        expect(loc(".qa-quote mark")).to_have_text("青何村")
        esc()
        loc('.qv-point [name="decision"]').first.select_option("支持")
        loc('.qv-point [name="why"]').first.fill("明确提到旧名。")
        inp("decision").select_option("需补证")
        inp("gap").fill("核对地方志")
        q("save-argument").click()
        ok()
        expect(loc("dialog .ev-error").first).to_contain_text("支持原句")
        inp("role").select_option("支持")
        shot("edit")
        q("save-argument").click()
        ok()
        expect(loc(".qv-board")).to_contain_text("核对地方志")
        shot("detail")
        q("arg-history").click()
        expect(loc("dialog")).to_contain_text("当时记录")
        esc()
        q("verify-0").click()
        inp("recipient").fill("独立核验")
        q("focus-preview").click()
        expect(loc(".qai-preview")).to_contain_text("青何村")
        expect(loc("dialog[open]").last).not_to_contain_text("核对地方志")
        q("back-form").click()
        esc()
        q("arg-output").click()
        q("preview-results").click()
        expect(loc(".qf-preview")).to_contain_text("核对地方志")
        esc()
        if loc("dialog[open]").count():
            esc()
        tab("matrix")
        q("filters").click()
        inp("intersect").select_option(dest)
        inp("range").select_option("segment")
        q("apply-query").click()
        expect(loc(".qc-host")).to_contain_text("同一发言段")
        loc(".qc-value").first.click()
        expect(loc(".qc-drill")).to_contain_text("交集依据")
        q("arg-cell-0").click()
        expect(loc(".qv-editor")).to_contain_text("来自证据矩阵")
        esc()
        tab("ai")
        q("focus").click()
        inp("purpose").select_option("分层抽查")
        expect(loc(".qv-count")).to_contain_text("筛出 1")
        q("pick-all").click()
        inp("recipient").fill("复核助手")
        shot("focus")
        q("focus-preview").click()
        expect(loc(".qai-preview")).to_contain_text("原来")
        expect(loc("dialog[open]").last).to_contain_text("原范围 3 处")
        agent = Assistant(s)
        inp("connection").fill(agent.claim())
        q("grant").click()
        expect(loc(".qv-status")).to_contain_text("选中 1 处")
        agent.task = agent.tool("claim_analysis_task")["task"]
        batch = agent.tool("get_analysis_batch")
        assert len(batch["units"]) == 1 and batch["units"][0]["text"] == "原来"
        agent.tool("submit_analysis_batch", **reply(batch))
        agent.tool("finish_analysis_task")
        q("refresh-task").click()
        expect(loc(".qv-status")).to_contain_text("1 / 1 处主句")
        q("compare-prior").click()
        expect(loc(".qt-count")).to_contain_text("可比较 1 / 3")
        q("exit").click()
        tab("argument")
        q("verify-0").click()
        inp("recipient").fill("独立命题核验")
        q("focus-preview").click()
        reviewer = Assistant(s)
        inp("connection").fill(reviewer.claim())
        q("grant").click()
        expect(loc(".qv-status")).to_contain_text("命题核验")
        reviewer.task = reviewer.tool("claim_analysis_task")["task"]
        batch = reviewer.tool("get_analysis_batch")
        reviewer.tool("submit_analysis_batch", **reply(batch))
        reviewer.tool(
            "finish_analysis_task",
            insights=[
                {
                    "kind": "verify",
                    "title": "原句核验",
                    "statement": "单独的名称不足以说明变更。",
                    "limit": "需补地名档案",
                    "refs": [{"unit": "U1", "role": "待核", "whole": True}],
                }
            ],
        )
        q("refresh-task").click()
        loc("[data-insight]").click()
        q("accept-insight").click()
        ok()
        expect(loc("[data-insight]")).to_contain_text("已存为备忘")
        loc("[data-insight]").click()
        q("arg-from-note").click()
        expect(loc(".qv-editor")).to_contain_text("需补地名档案")
        expect(loc('.qv-point [name="decision"]').first).to_have_value("待核对")
        esc()
        tab("argument")
        path.write_text("换版", "utf8")
        tab("coding")
        tab("argument")
        expect(loc(".qv-board")).to_contain_text("待重新核对")
        assert not requests
        print(
            "PASS: assertions, evidence status, snapshots, supplementary and limited review, approval scope and keyboard return at four widths"
        )


if __name__ == "__main__":
    main(exercise)
