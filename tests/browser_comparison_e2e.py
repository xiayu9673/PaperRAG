"""Case, memo and matrix regression against Studio on isolated synthetic data."""

import os
from pathlib import Path

from playwright.sync_api import expect

from paper_rag.evidence_routes import Evidence
from paper_rag.review_core import ReviewCore
from tests.browser_research_e2e import main


def seed(engine):
    root = engine.config.primary_dir / "default"
    (root.parent / "项目乙").mkdir()
    src = root / "窗口访谈.txt"
    text = ["我没再去，干部代办了。", "后来补交材料还得再跑。"]
    src.write_text(
        "说话人 1 00:01:23\n" + text[0] + "\n说话人 2 00:01:54\n" + text[1], "utf8"
    )
    assert not engine.sync_primary().errors
    api = Evidence(engine, ReviewCore(engine))
    info = api.handle("open", {"project": "default"})
    scope = {k: info[k] for k in ("project", "space_id", "generation")}

    def call(action, **kw):
        return api.handle(action, {**scope, **kw})

    def code(name, parent=None):
        return {
            "rev": 1,
            **call(
                "qa/create",
                serial=call("qa/book")["serial"],
                name=name,
                state="active",
                parent_id=parent,
            ),
        }

    p = code("办事往返")
    a, b = code("本人少跑", p["id"]), code("他人代办", p["id"])
    code("政策理解")
    topic = call("topics", title="减少往返")["id"]
    for i, t in enumerate(text):
        r = call(
            "prepare",
            kb="primary",
            source_project="default",
            rel_path=src.name,
            edition="original",
            hint=t,
        )
        item = call(
            "items",
            ticket=r["ticket"],
            start=r["start"],
            stop=r["stop"],
            exact=t,
            coding={
                "serial": call("qa/book")["serial"],
                "codes": [a, b] if not i else [a],
            },
        )
        call(
            "uses",
            item_id=item["id"],
            topic_id=topic,
            role="反例" if i else "支持",
            statement_rev=1,
            rev=0,
            reason="合成理由",
        )
    return src


def exercise(page, engine, base, requests):
    src = seed(engine)
    page.goto(base, wait_until="domcontentloaded")
    loc = page.locator

    def btn(key):
        return loc('[data-qa="' + key + '"]:visible')

    def tab(key):
        loc('[data-panel="' + key + '"]').click()

    def field(key):
        return loc('.qc-dialog[open] [name="' + key + '"]').last

    def shot(name):
        if where := os.getenv("QA_SHOTS"):
            page.screenshot(path=str(Path(where) / f"qc-{name}.png"))

    def safe():
        overflow = page.evaluate(
            """()=>[...document.querySelectorAll('.main-canvas,#qa-workbench,.qc-nav,.qc-host,
        .qc-main,.qc-columns,.qc-scroll,.qc-drill,.qc-evidence,.ev-dialog[open],.ev-dialog-body,.qc-matrix,.qc-pair'
        .replace(/\\s/g,''))].filter(e=>e.clientWidth>0&&e.scrollWidth>e.clientWidth+1).map(e=>e.className)""".replace(
                "\n", " "
            )
        )
        assert not overflow, overflow
        assert page.evaluate("""()=>{const a=document.querySelector('#btn-open-settings'),b=document.querySelector('#btn-notifications'),
        s=document.querySelector('.sidebar-scroll');
        return (innerHeight<820||s.scrollHeight<=s.clientHeight+1)&&Math.abs(a.offsetWidth-b.offsetWidth)<=1&&
        [...document.querySelectorAll('.ev-dialog[open] footer')].every(e=>e.getBoundingClientRect().bottom<=innerHeight)}""")

    loc("#nav-evidence").click()
    loc("#ev-qa").click()
    tab("matrix")
    expect(loc(".qc-host")).to_contain_text("先新建案例")
    btn("start").click()
    btn("new-record").click()
    field("name").fill("甲村")
    field("period").fill("设点后")
    btn("add-attr").click()
    field("attr-name").fill("区位")
    field("attr-value").fill("近")
    field("basis").fill("现场走访")
    field("relation-default").select_option("亲历")
    btn("select-items").click()
    safe()
    btn("save-record").click()
    expect(loc(".qc-properties")).to_contain_text("现场走访")
    expect(loc(".qc-main .qc-quote")).to_have_count(2)
    expect(loc(".qc-main .qc-quote").first).to_contain_text("我没再去")
    btn("new-record").click()
    field("name").fill("甲村")
    loc(".qc-pick-row input").first.check()
    btn("save-record").click()
    expect(loc(".qc-dialog .ev-error")).to_contain_text("同名案例")
    expect(field("name")).to_have_value("甲村")
    field("name").fill("乙村")
    loc(".qc-pick-row select").first.select_option("被提及")
    btn("save-record").click()
    expect(loc(".qc-main")).to_contain_text("被提及")
    btn("attach-note").click()
    field("title").fill("谁在代办")
    field("kind").select_option("反思")
    field("body").fill("还需核对办理人")
    loc(".qc-associate summary").click()
    loc(".qc-pick-row input").first.check()
    btn("save-record").click()
    expect(loc(".qc-main")).to_contain_text("还需核对办理人")
    btn("record-edit").click()
    field("body").fill("补访干部与邻居")
    btn("save-record").click()
    expect(loc(".qc-main")).to_contain_text("补访干部与邻居")
    btn("history").click()
    expect(loc(".qc-dialog")).to_contain_text("第 1 版")
    expect(loc(".qc-dialog")).to_contain_text("还需核对办理人")
    page.keyboard.press("Escape")
    expect(btn("history")).to_be_focused()
    loc(".qc-main .qc-quote").click()
    expect(btn("read-notes")).to_be_visible()
    btn("link-cases").click()
    expect(loc("[data-member]")).to_have_count(2)
    page.keyboard.press("Escape")
    page.keyboard.press("Escape")
    loc(".qc-main [data-record=case]").click()
    expect(loc(".qc-main")).to_contain_text("谁在代办")
    loc(".qc-tools summary").click()
    btn("archive").click()
    loc("dialog.action-dialog [value=ok]").click()
    loc('[name="archived"]').check()
    expect(loc(".qc-main h2")).to_have_text("乙村")
    loc(".qc-tools summary").click()
    btn("archive").click()
    loc("dialog.action-dialog [value=ok]").click()
    expect(loc(".qc-main h2")).to_have_text("乙村")
    expect(loc(".qc-list [data-pick]")).to_have_count(2)
    print(
        "PASS: case attributes, duplicate correction, multiple case links, memo versions and backlinks"
    )
    tab("matrix")
    matrix = loc(".qc-matrix")
    expect(loc(".qc-totals")).to_contain_text("2 条摘录 · 1 份资料 · 3 次赋码")
    unit = loc('[name="unit"]')
    first = loc('[data-cell][aria-label^="甲村 · 办事往返"]')
    for key, count in [
        ("items", "2"),
        ("marks", "3"),
        ("sources", "1"),
        ("presence", "有"),
    ]:
        unit.select_option(key)
        expect(first).to_have_text(count)
    unit.select_option("items")
    first.click()
    expect(loc(".qc-evidence")).to_contain_text("反例")
    expect(loc(".qc-evidence .qc-quote").first).to_contain_text("我没再去")
    btn("summarize-0").click()
    field("body").fill("本人少跑仍有补件的例外。")
    btn("save-summary").click()
    expect(loc(".qc-evidence")).to_contain_text("仍有补件")
    btn("compare").click()
    loc('[data-cell][aria-label^="乙村 · 办事往返"]').click()
    expect(loc(".qc-evidence")).to_have_count(2)
    for w, h in ((1360, 900), (1024, 820), (940, 820), (850, 760)):
        page.set_viewport_size({"width": w, "height": h})
        safe()
        shot(f"compare-{w}")
    loc(".qc-evidence .qc-quote").first.click()
    btn("source").click()
    expect(loc(".ev-reading mark")).to_be_visible()
    expect(loc("#ev-back")).to_contain_text("返回矩阵明细")
    loc("#ev-back").click()
    expect(loc(".qc-evidence")).to_have_count(2)
    btn("to-grid").click()
    unit.select_option("summary")
    expect(first).to_contain_text("仍有补件")
    unit.select_option("marks")
    for w, h in ((1360, 900), (1024, 820), (940, 820), (850, 760)):
        page.set_viewport_size({"width": w, "height": h})
        expect(matrix).to_be_visible()
        safe()
        shot(f"matrix-{w}")
    btn("filters").click()
    btn("add-filter").click()
    field("attr-is").select_option("近")
    field("role").select_option("反例")
    safe()
    btn("apply-query").click()
    expect(loc(".qc-totals")).to_contain_text("1 / 1 个案例")
    expect(first).to_have_text("1")
    btn("filters").click()
    btn("reset-query").click()
    expect(first).to_contain_text("有概括")
    print(
        "PASS: totals, conditions, source round trip, summaries and two-column contrast at four widths"
    )
    tab("note")
    loc(".qc-list button").filter(has_text="格内概括").click()
    btn("cell-view").click()
    expect(loc(".qc-evidence")).to_contain_text("仍有补件")
    btn("to-grid").click()
    src.write_text("更换过的原件", "utf8")
    btn("recalc").click()
    expect(loc(".qc-totals")).to_contain_text("0 条摘录")
    expect(first).to_contain_text("概括待核")
    first.click()
    expect(loc(".qc-evidence")).to_contain_text("依据已变")
    expect(btn("summarize-0")).to_have_count(0)
    loc("#primary-project-select").select_option("项目乙")
    expect(loc("#qa-list")).to_contain_text("打开资料原文")
    tab("note")
    expect(loc(".qc-host")).not_to_contain_text("补访干部")
    assert not requests
    print("PASS: stale summary, closed edits, project switch and no model calls")


if __name__ == "__main__":
    main(exercise)
