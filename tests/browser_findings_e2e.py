"""Verify the research workflow with isolated, synthetic sources and real browser downloads."""

import csv
import os
from pathlib import Path

from docx import Document
from playwright.sync_api import expect

from tests.browser_menus import select_panel
from tests.browser_comparison_e2e import seed
from tests.browser_research_e2e import main


def exercise(page, engine, base, requests):
    src = seed(engine)
    page.goto(base, wait_until="domcontentloaded")
    loc = page.locator

    def tab(name):
        select_panel(page, name)

    def btn(name):
        return loc('[data-qa="' + name + '"]:visible').last

    def field(name):
        return loc('.qc-dialog[open] [name="' + name + '"]').first

    def shot(name):
        if where := os.getenv("QA_SHOTS"):
            page.screenshot(
                path=str(Path(where) / f"find-{name}.png"), animations="disabled"
            )

    def safe():
        errors = page.evaluate(
            """()=>[...document.querySelectorAll('.main-canvas,.view.active,.qc-nav,.qc-columns,.qc-index,.qc-main,.qp-contrast,.ev-dialog[open],.ev-dialog-body,.qf-report,.qp-claim,.qp-claim select,.qf-line')].filter(e=>e.clientWidth>0&&e.scrollWidth>e.clientWidth+1).map(e=>e.className)"""
        )
        assert not errors, errors
        assert page.evaluate("""()=>{const a=document.querySelector('#btn-open-settings'),b=document.querySelector('#btn-notifications'),s=document.querySelector('.sidebar-scroll');
          return (innerHeight<820||s.scrollHeight<=s.clientHeight+1)&&Math.abs(a.offsetWidth-b.offsetWidth)<=1&&
          [...document.querySelectorAll('.ev-dialog[open] footer')].every(e=>e.getBoundingClientRect().bottom<=innerHeight+1)}""")

    def choose(parent, all_rows):
        parent.locator('[data-qa="sources"]').click()
        if all_rows:
            btn("select-items").click()
        else:
            loc(".qc-pick-row input").first.check()
        btn("attach").click()

    loc("#nav-evidence").click()
    loc("#ev-qa").click()
    tab("case")
    btn("new-record").click()
    field("name").fill("甲村")
    btn("select-items").click()
    btn("save-record").click()
    expect(loc(".qc-main h2")).to_have_text("甲村")
    tab("event")
    btn("new-record").click()
    field("title").fill("设置代办窗口")
    field("actors").fill("代办员")
    field("cases").check()
    choose(loc(".qp-claims"), True)
    claims = loc(".qp-claim")
    claims.first.locator('[name="when"]').fill("那年雨季")
    claims.first.locator('[name="start"]').fill("2019")
    claims.last.locator('[name="start"]').fill("2020-02-30")
    btn("save-process").click()
    expect(loc(".ev-error").last).to_contain_text("时间")
    expect(field("title")).to_have_value("设置代办窗口")
    claims.last.locator('[name="start"]').fill("2020-02")
    safe()
    btn("save-process").click()
    expect(loc(".qp-when")).to_contain_text("时间有分歧")
    expect(loc(".qp-account")).to_have_count(2)
    btn("new-record").click()
    field("title").fill("追加材料")
    field("when").fill("过了一阵")
    choose(loc(".qp-claims"), False)
    btn("save-process").click()
    expect(loc(".qc-list h3")).to_have_text("时间未定")
    loc(".qc-list button").filter(has_text="设置代办窗口").click()
    expect(loc(".qp-when")).to_contain_text("2019 / 2020-02")
    btn("edit-process").click()
    field("judgment").fill("可能分别指试办和正式运行")
    btn("save-process").click()
    expect(loc(".qc-note-text")).to_contain_text("正式运行")
    btn("history").click()
    expect(loc(".qc-dialog")).to_contain_text("第 1 版")
    page.keyboard.press("Escape")
    expect(btn("history")).to_be_focused()
    loc(".qp-account .qc-quote").first.click()
    btn("source").click()
    expect(loc("#ev-back")).to_contain_text("返回事件时间线")
    loc("#ev-back").click()
    expect(loc(".qp-when")).to_contain_text("时间有分歧")
    tab("contest")
    btn("new-record").click()
    field("title").fill("为什么本人少跑")
    alts = loc(".qp-alt")
    for i, title in enumerate(["负担转移", "流程简化"]):
        a = alts.nth(i)
        a.locator('[name="alt-title"]').fill(title)
        a.locator('[name="decision"]').select_option(
            "暂予保留" if not i else "证据不足"
        )
        a.locator('[name="gap"]').fill("核对代办台账" if not i else "补看办事清单")
        if not i:
            a.locator("summary").click()
            a.locator("label").filter(has_text="设置代办窗口").locator("input").check()
        choose(a, False)
        a.locator('[name="role"]').select_option("支持" if not i else "反例")
    safe()
    btn("save-process").click()
    expect(loc(".qp-contrast article")).to_have_count(2)
    expect(loc(".qp-contrast article").last).to_contain_text("反例")
    for w, h in ((1360, 900), (1024, 820), (940, 820), (850, 760)):
        page.set_viewport_size({"width": w, "height": h})
        safe()
        shot(f"rivals-{w}")
    loc("[data-event]").click()
    expect(loc(".qp-when")).to_contain_text("时间有分歧")
    safe()
    print(
        "PASS: time disagreement, uncertain dates, invalid date retry, rival explanations, keyboard and four widths"
    )
    tab("matrix")
    expect(loc(".qc-totals")).to_contain_text("2 条摘录")
    btn("new-record").click()
    expect(loc(".qc-host")).to_contain_text("分析快照")
    btn("new-record").click()
    field("title").fill("两种解释的证据")
    expect(field("quotes")).not_to_be_checked()
    expect(field("names")).not_to_be_checked()
    loc(".qc-dialog [name=contest]").first.check()
    loc(".qc-dialog [name=event]").first.check()
    field("quotes").check()
    btn("preview-results").click()
    expect(loc(".qf-preview")).to_contain_text("2 条原句依据")
    safe()
    shot("preview")
    btn("freeze").click()
    expect(loc(".qf-layout .qf-cover")).to_contain_text("两种解释的证据")
    expect(loc(".qf-layout")).not_to_contain_text("我没再去")
    page.reload(wait_until="domcontentloaded")
    loc("#nav-evidence").click()
    loc("#ev-qa").click()
    tab("output")
    btn("replay").click()
    expect(loc(".qf-status")).to_contain_text("复算一致")
    for fmt in ("md", "csv", "docx"):
        loc('.qf-preview [name="fmt"]').select_option(fmt)
        with page.expect_download(timeout=20000) as download:
            btn("download").click()
        path = download.value.path()
        assert download.value.suggested_filename.endswith("." + fmt)
        if fmt == "docx":
            text = "\n".join(x.text for x in Document(path).paragraphs)
        else:
            text = path.read_text("utf-8-sig")
            if fmt == "csv":
                assert next(iter(csv.reader(text.splitlines())))[0] == "类别"
        assert "负担转移" in text and "我没再去" in text and "甲村" not in text
    src.write_text("换一份材料", "utf8")
    btn("download").click()
    expect(loc(".qf-preview .ev-error")).to_contain_text("重新预览")
    page.keyboard.press("Escape")
    btn("replay").click()
    expect(loc(".qf-status")).to_contain_text("复算有变化")
    expect(btn("download")).to_have_count(0)
    page.keyboard.press("Escape")
    loc("#primary-project-select").select_option("项目乙")
    expect(loc("#qa-list")).to_contain_text("打开资料原文")
    tab("output")
    expect(loc(".qc-main")).to_contain_text("先建立案例与编码")
    expect(loc(".qc-host")).not_to_contain_text("两种解释的证据")
    assert not requests
    print(
        "PASS: frozen sources, three real downloads, stale copy refusal, diff and scope switch"
    )


if __name__ == "__main__":
    main(exercise)
