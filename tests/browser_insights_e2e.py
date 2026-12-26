"""Actual stdio with a deterministic reply. Real model checks run separately."""

import json
import os
from pathlib import Path

from playwright.sync_api import expect

from tests.browser_menus import select_panel
from tests.browser_analysis_e2e import agent
from tests.browser_comparison_e2e import seed
from tests.browser_research_e2e import main
from tests.test_qualitative_ai import reply


def exercise(page, engine, base, requests):
    source = seed(engine)
    page.goto(base, wait_until="domcontentloaded")
    loc = page.locator

    def q(name):
        return loc('[data-qa="' + name + '"]:visible').last

    def field(name):
        return loc('.qc-dialog[open] [name="' + name + '"]').last

    def confirm():
        loc("dialog.action-dialog [value=ok]").click()

    def check():
        assert page.evaluate("""()=>[...document.querySelectorAll(
          '.qc-columns,.qa-panels,.qai-support,.qai-goals,.qai-synthesis,.qc-nav,.qc-host,.qc-main,.ev-dialog[open],.ev-dialog-body'
          )].every(e=>!e.clientWidth||e.scrollWidth<=e.clientWidth+1)""")
        assert page.evaluate("""()=>{const a=document.querySelector('#btn-open-settings'),b=document.querySelector('#btn-notifications'),s=document.querySelector('.sidebar-scroll');
          return (innerHeight<820||s.scrollHeight<=s.clientHeight+1)&&Math.abs(a.offsetWidth-b.offsetWidth)<=1&&
          [...document.querySelectorAll('dialog[open] footer')].every(e=>e.getBoundingClientRect().bottom<=innerHeight+1)}""")

    loc("#nav-evidence").click()
    loc("#ev-qa").click()
    select_panel(page, "case")
    for i, name in enumerate(["甲村", "乙村"]):
        q("new-record").click()
        field("name").fill(name)
        loc(".qc-pick-row input").nth(i).check()
        q("save-record").click()
        expect(loc(".qc-main h2")).to_have_text(name)
    select_panel(page, "ai")
    q("help").click()
    config = json.loads(field("mcp").input_value())["mcpServers"][
        "paper-rag-qualitative"
    ]
    page.keyboard.press("Escape")
    with agent(config) as ask:
        code = ask("claim_analysis_task")["connection_code"]
        q("new-record").click()
        field("question").fill("办理手续时谁在跑？")
        field("recipient").fill("测试客户端")
        expect(loc('[name="goals"]:checked')).to_have_count(0)
        for g in ("counter", "concept", "compare"):
            loc(f'[name="goals"][value="{g}"]').check()
        field("claim").fill("每次都不需要本人再去")
        q("select-items").click()
        q("preview-task").click()
        expect(loc(".ev-error").last).to_contain_text("两个案例")
        for c in loc('[name="cases"]').all():
            c.check()
        q("preview-task").click()
        expect(loc(".qc-dialog").last).to_contain_text("每次都不需要本人再去")
        field("connection").fill(code)
        q("grant").click()
        expect(q("stop")).to_be_visible()
        claim = ask("claim_analysis_task")
        task = claim["task"]
        assert set(claim["goals"]) == {"concept", "compare", "counter"}
        b = ask("get_analysis_batch", task=task)
        assert ask("submit_analysis_batch", task=task, **reply(b))["accepted"]
        refs = [
            {"unit": r["unit"], "role": "支持", "case": r["cases"][0][0], "whole": True}
            for r in b["units"]
        ]
        rows = [
            {
                "kind": "concept",
                "title": "代办过程",
                "statement": "不同环节有不同经办人",
                "limit": "不能推断净收益",
                "refs": refs,
            },
            {
                "kind": "compare",
                "title": "跑腿者的差异",
                "statement": "两村的两个环节需要区分",
                "limit": "缺同类事项对照",
                "refs": refs,
            },
            {
                "kind": "counter",
                "title": "补件反例",
                "statement": "仍有人补件",
                "limit": "次数不明",
                "refs": [dict(refs[1], role="反例")],
            },
        ]
        assert ask("finish_analysis_task", task=task, insights=rows)["finished"]
        expect(loc(".qai-result")).to_have_count(3, timeout=10000)
        loc('.qai-synthesis [name="kind"]').select_option("compare")
        expect(loc(".qai-result")).to_have_count(1)
        loc("[data-insight]").click()
        expect(loc(".qai-support mark")).to_have_count(2)
        expect(loc(".qai-support")).to_contain_text("甲村")
        expect(loc(".qai-support")).to_contain_text("乙村")
        loc(".qai-note summary").click()
        field("draft-title").fill("核对后的比较")
        for width, height in ((1360, 900), (1024, 820), (940, 820), (850, 760)):
            page.set_viewport_size({"width": width, "height": height})
            check()
            if where := os.getenv("QA_SHOTS"):
                page.screenshot(
                    path=str(Path(where) / f"insight-{width}.png"),
                    animations="disabled",
                )
        q("accept-insight").click()
        confirm()
        expect(loc("[data-note]")).to_be_visible()
        loc("[data-note]").click()
        expect(loc(".qc-main h2")).to_have_text("核对后的比较")
        expect(loc(".qc-quote")).to_have_count(2)
        select_panel(page, "ai")
        loc('[data-insight="2"]').click()
        q("undo-insight").click()
        confirm()
        expect(loc('[data-insight="2"]')).to_contain_text("已撤回")
        loc('.qai-synthesis [name="kind"]').select_option("counter")
        q("gaps").click()
        expect(loc(".qai-local")).to_contain_text("我没再去")
        expect(q("next-gap")).to_be_disabled()
        page.keyboard.press("Escape")
        loc('[data-insight="3"]').click()
        q("other-evidence").click()
        expect(loc(".qai-local")).to_contain_text("我没再去")
        q("add-proof").click()
        expect(q("add-proof")).to_have_text("取消这条补证")
        page.keyboard.press("Escape")
        expect(loc(".qv-added")).to_contain_text("研究者补证")
        q("accept-insight").click()
        confirm()
        expect(loc('[data-insight="3"]')).to_contain_text("已存为备忘")
        loc('[data-insight="3"]').click()
        q("arg-from-note").click()
        expect(loc(".qv-link")).to_have_count(2)
        page.keyboard.press("Escape")
        loc('[data-insight="3"]').click()
        q("undo-insight").click()
        confirm()
        expect(loc('[data-insight="3"]')).to_contain_text("已撤回")
        source.write_text("替换原稿。", "utf8")
        loc('[data-insight="3"]').click()
        expect(loc(".qai-support")).to_contain_text("无法核实")
        expect(q("accept-insight")).to_be_disabled()
        page.keyboard.press("Escape")
    assert not requests
    print(
        "PASS: goal permissions, case checks, linked review, edits, archive and stale source refusal at four widths"
    )


if __name__ == "__main__":
    main(exercise)
