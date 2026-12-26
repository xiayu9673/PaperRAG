"""Local candidate interpretation, drill-down and SVG round-trip in a synthetic project."""

import os
import xml.etree.ElementTree as ET
from pathlib import Path

import httpx
from playwright.sync_api import expect

from tests.browser_menus import select_panel
from tests.browser_research_e2e import main
from tests.test_qualitative_comparison import Fieldwork


def seed(engine, base):
    root = engine.config.primary_dir / "default"
    (root.parent / "空项目").mkdir()
    path = root / "窗口走访.txt"
    quotes = [
        "设点后，村干部给我交了申请。",
        "少去了一趟镇里。",
        "补件时我还是得去。",
        "乡里只在周一受理。",
        "我帮家里送件请了一天假。",
    ]
    path.write_text("\n\n".join(quotes), "utf8")
    assert not engine.sync_primary().errors
    with httpx.Client(base_url=base, trust_env=False, timeout=40) as client:
        s = Fieldwork(client, engine.config, "default")
        a, b, x, y, z = [s.save(path.name, q) for q in quotes]
        c, d, f, g = [
            s.create(n, state="active")
            for n in ("干部代办", "本人少跑", "需要补件", "家庭负担")
        ]
        s.assign(a, c, d)
        s.assign(b, d)
        s.assign(x, f)
        s.assign(y, f, c)
        s.assign(z, g)
        s.case("甲村", [a, b, x])
        s.case("乙村", [y, z])
        s.write(
            "process-save",
            kind="event",
            title="设点办理",
            start="2022-03",
            claims=[{"id": a}],
        )
        s.write(
            "diagram/save",
            confirmed=True,
            title="办事成本转移",
            kind="mechanism",
            edges=[
                {
                    "left": "code:" + c,
                    "right": "code:" + d,
                    "relation": "促成",
                    "decision": "有依据",
                    "why": "由干部代送",
                    "refs": [{"id": a, "role": "支持"}],
                },
                {
                    "left": "code:" + d,
                    "right": "code:" + g,
                    "relation": "调节",
                    "refs": [{"id": z, "role": "限定"}],
                },
            ],
        )
    return path, c, d


def exercise(page, engine, base, requests):
    path, _c, _d = seed(engine, base)
    loc = page.locator

    def q(k):
        return loc('[data-qa="' + k + '"]:visible').last

    def tab(k):
        select_panel(page, k)

    def field(k):
        return loc('dialog[open] [name="' + k + '"]').last

    def ok():
        loc("dialog.action-dialog [value=ok]").click()

    def esc():
        page.keyboard.press("Escape")

    def shot(name):
        for w, h in ((1360, 900), (1024, 820), (940, 820), (850, 760)):
            page.set_viewport_size({"width": w, "height": h})
            page.mouse.move(2, 2)
            bad = page.evaluate(
                """()=>[...document.querySelectorAll('#qa-workbench,.qc-host,.qc-nav,.qc-columns,.qc-scroll,.qc-main,.qc-index,.qd-figure,.ev-dialog[open],.ev-dialog-body,dialog[open] footer')].filter(e=>e.clientWidth&&e.scrollWidth>e.clientWidth+2).map(e=>[e.className,e.scrollWidth,e.clientWidth])"""
            )
            assert not bad, (name, w, bad)
            assert page.evaluate("""()=>{const a=document.querySelector('#btn-open-settings'),b=document.querySelector('#btn-notifications'),s=document.querySelector('.sidebar-scroll');
               return (innerHeight<820||s.scrollHeight<=s.clientHeight+1)&&Math.abs(a.offsetWidth-b.offsetWidth)<=1&&
               [...document.querySelectorAll('dialog[open] footer')].every(e=>e.getBoundingClientRect().bottom<=innerHeight+1)}""")
            if os.getenv("QA_SHOTS") and w in (1360, 850):
                page.screenshot(
                    path=str(Path(os.environ["QA_SHOTS"]) / f"explore-{name}-{w}.png"),
                    animations="disabled",
                )
        page.set_viewport_size({"width": 1280, "height": 820})

    def view(mode):
        loc('.qc-host [name="view"]').select_option(mode)

    def download(name):
        q(name).click()
        with page.expect_download() as result:
            ok()
        raw = result.value.path().read_bytes()
        root = ET.fromstring(raw)
        assert (
            root.tag.endswith("svg")
            and b"<script" not in raw
            and b"<foreignObject" not in raw
        )
        result.value.delete()
        return "".join(root.itertext())

    page.goto(base)
    loc("#nav-evidence").click()
    loc("#ev-qa").click()
    tab("matrix")
    q("ask").click()
    field("question").fill("对比甲村和乙村的干部代办或本人少跑，按摘录数画条形图")
    q("parse").click()
    field("save").fill("两村对照")
    shot("draft")
    q("apply-query").click()
    expect(loc(".action-dialog")).to_contain_text("干部代办")
    esc()
    expect(field("save")).to_have_value("两村对照")
    q("apply-query").click()
    ok()
    expect(loc(".qx-bar")).to_have_count(4)
    shot("bar")
    assert "案例 01" in download("download-plot")
    loc(".qx-bar").filter(has_text="干部代办").last.click()
    expect(loc(".qc-drill")).to_contain_text("村干部给我交了申请")
    q("to-grid").click()
    view("heat")
    expect(loc(".qx-heat [data-point]")).to_have_count(4)
    shot("heat")
    text = download("download-plot")
    assert "甲村" not in text and "乙村" not in text and "干部代办" in text
    view("pairs")
    expect(loc(".qx-pair")).to_have_count(1)
    loc(".qx-pair summary").click()
    expect(loc(".qx-pair .qc-quote")).to_have_count(1)
    q("from-pair-0").click()
    expect(loc(".qd-editor")).to_contain_text("核对并保存")
    expect(field("decision")).to_have_value("待核假设")
    esc()
    view("list")
    expect(loc(".qx-chart .qc-quote")).to_have_count(3)
    view("timeline")
    expect(loc(".qx-time")).to_contain_text("2022-03")
    view("matrix")
    q("ask").click()
    expect(loc(".qx-saved")).to_contain_text("两村对照")
    field("question").fill("甲村中有干部代办但没有提到本人少跑的材料")
    q("parse").click()
    q("apply-query").click()
    expect(loc("dialog .ev-error").last).to_contain_text("排除范围")
    field("neg").select_option("source")
    field("ack").check()
    q("apply-query").click()
    ok()
    expect(loc(".qc-host")).to_contain_text("尚未登记通读")
    q("reading").click()
    q("read-0").click()
    ok()
    expect(loc(".qc-host")).to_contain_text("未计入")
    tab("diagram")
    expect(loc(".qd-node")).to_have_count(3)
    shot("flow")
    # The graph is redrawn when its detail arrives. Send Enter to the live
    # edge in one locator action instead of leaving a gap after focus.
    expect(loc(".qd-reading")).to_contain_text("由干部代送")
    loc('.qd-figure [data-edge="1"]').press("Enter")
    expect(loc(".qd-reading")).to_contain_text("请了一天假")
    text = download("download-map")
    assert "办事成本转移" in text and "请了一天假" not in text
    q("edit-map").click()
    field("title").fill("家庭代办成本")
    q("add-edge").click()
    field("right").select_option("custom")
    field("right-custom").fill("通勤 <新> & 负担")
    field("relation").select_option("反馈")
    shot("editor")
    q("save-map").click()
    ok()
    expect(loc(".qd-title")).to_contain_text("家庭代办成本")
    assert "通勤 <新> & 负担" in download("download-map")
    q("history-map").click()
    expect(loc("dialog")).to_contain_text("第 1 版")
    esc()
    q("map-results").click()
    q("preview-results").click()
    expect(loc(".qf-preview")).to_contain_text("关系判断")
    esc()
    if loc("dialog[open]").count():
        esc()
    path.write_text("资料已变化。", "utf8")
    q("download-map").click()
    ok()
    expect(loc("body")).to_contain_text("依据已经变化")
    tab("coding")
    tab("diagram")
    expect(loc(".qd-board")).to_contain_text("暂停导出")
    loc("#primary-project-select").select_option("空项目")
    expect(loc("#qa-list")).to_be_visible()
    tab("diagram")
    expect(loc(".qd-board")).not_to_contain_text("家庭代办成本")
    assert not requests
    print(
        "PASS: local query, confirmation, saved conditions, negatives, coverage, linked charts, diagrams, exports and scope changes at four widths"
    )


if __name__ == "__main__":
    main(exercise)
